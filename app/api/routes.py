"""HTTP uclari (Dilim 1)."""
from __future__ import annotations

import asyncio
import difflib
import html
import json
import re
import time
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID
from xml.sax.saxutils import escape as xml_escape

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import (
    a2a,
    actions,
    admin,
    agenda,
    cashbook,
    catalog,
    credit,
    crm,
    deals,
    directory,
    equation,
    feedback,
    gaps,
    hrm,
    images,
    licenses,
    orgs,
    ratelimit,
    seo,
    promos,
    stock,
    workorders,
    workspace,
)
from app import attribution
from app.admin import invoices as admin_invoices
from app.admin import payreq as admin_payreq
from app.admin import psp as admin_psp
from app.credit import transfer as credit_transfer
from app.admin import packages as admin_packages
from app.admin import settings as admin_settings
from app.admin import templates as admin_templates
from app import documents
from app import legal
from app import packages as pkgs
from app import results
from app import scenes
from app import setup_check
from app import sponsor
from app.orgs import agent as org_agent
from app.orgs import agent_page as org_agent_page
from app import rooms
from app.rooms import work
from app import supply
from app.supply import talk as supply_talk
from app.supply import send as supply_send
from app.supply import texts as supply_texts
from app.supply import worker as supply_worker
from app import auth, profile
from app import phone as otp
from app.agent import bidding, booking, control, listing_face, listing_text, navigate, orders, outcomes, photos, plan, reviews, sellers, steps
from app.agent.flow import (FlowError, answer_card, document_draft, document_from_draft, outcome_card,
                            pick_providers, quotes_card)
from app.agent.intents import chat_turn, renew_card
from app.agent.jobs import asked_close, attach, close_job, job_detail, list_done, list_jobs, restore_job
from app.agent.match import (
    express_interest,
    match_view,
    pay_view,
    prepare_payment,
    public_listing,
    set_place,
    set_visibility,
)
from app.agent.memory import decide as decide_memory
from app.agent.outputs import job_outputs
from app.agent.panel import forget, panel
from app.agent.roles import (occupation_choices, qualification_choices, role_edge, set_occupation,
                             set_qualifications, set_role)
from app.agent.split import consent_and_create
from app.screens.blocks import GoodsId
from app.screens.compose import chat_screen
from app.agent.timeline import job_timeline
from app.cards.schema import CardAnswer, CardEnvelope
from app.cards.validate import AnswerInvalid, validate_answers
from app.config import get_settings
from app.db.pool import anon_tx, owner_tx, set_actor, set_share, set_touch
from app.identity import Principal, act_as, note_notice, resolve, start_guest
from app.llm.client import BudgetExceeded
from app.llm.client import offline as llm_offline
from app.places import areas as tr_areas
from app.places import guide
from app.places.ask import AskIn
from app.places.search import areas
from app.places.tr import IL
from app.tools.dilim1 import Contact, normalize_tr_mobile
from app.tools.registry import PhoneRequired
from app.version import RUNNING_COMMIT
from app.web import IN_WINDOW, NO_STORE_PAGE, page, render_ssr, wants_html

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Kurum adina calisirken bile yalniz kisinin kendisine ait uclar: oturum, telefon, giris ve guvenlik,
# Bilgilerim, sohbet silme ve veri tercihi, ekip uyelikleri (016), kurumlarim (039), platform yonetimi.
PERSON_ONLY = ("/v1/session/", "/v1/phone/", "/v1/me/devices", "/v1/me/profile", "/v1/me/requirements",
               "/v1/me/password", "/v1/me/two-factor", "/v1/me/chats/", "/v1/me/dataset", "/v1/invites/",
               "/v1/memberships/", "/v1/orgs", "/v1/admin")


async def principal(request: Request) -> Principal:
    set_actor(None)
    paid = request.headers.get("X-N3-Share", "")      # kisinin gorup onayladigi islem ucreti, kurus (150)
    set_share(int(paid) if paid.isdecimal() and len(paid) < 10 and request.method != "GET" else 0)
    set_touch(attribution.read(request))   # kaynak (056): yalniz izin verildiyse; cekirdek kampanyayi yeniden denetler
    p = await resolve(request.cookies.get(get_settings().session_cookie))
    if p is None:
        raise HTTPException(401, "Oturum yok veya süresi doldu.")
    # "Hesap degistir" (039): secilen kurum cerezde; yetki her istekte cekirdekte yeniden denetlenir.
    raw = request.cookies.get(orgs.COOKIE)
    if raw and not request.url.path.startswith(PERSON_ONLY):
        try:
            org_id = UUID(raw)
        except ValueError:
            org_id = None
        if org_id is not None and (a := await act_as(p, org_id)) is not None:
            set_actor(a.actor_id)
            return a
    return p


Me = Annotated[Principal, Depends(principal)]


def _flow_error(e: FlowError) -> HTTPException:
    # Telefon dogrulamasi gereken adim: arayuz bu basligi gorunce dogrulama penceresini acip istegi yineler.
    need = {"X-N3-Need": "phone"} if isinstance(e.__cause__, PhoneRequired) else None
    return HTTPException(e.status, str(e), headers=need)


@router.get("/health")
async def health() -> dict:
    # Hangi model saglayicisinin ve hangi kod surumunun calistigi gorunsun ("fake" = yapay zeka kapali).
    # Diskteki surumle (git rev-parse --short HEAD) ayni degilse surec yeniden baslatilmamistir.
    return {"ok": True, "llm": get_settings().llm_provider, "version": RUNNING_COMMIT}


# --- Oturum -----------------------------------------------------------------
class GuestIn(_In):
    privacy_notice_ack: Literal[True]  # aydinlatma metni gosterildi ve okundu (KVKK md.10)
    notice_version: str = Field(min_length=1, max_length=40)


@router.post("/v1/session/guest")
async def guest(body: GuestIn, request: Request, response: Response) -> dict:
    await ratelimit.check("guest", ratelimit.client_ip(request), get_settings().rate_guest_per_min)
    s = get_settings()
    # Gecerli oturum varken yenisi acilmaz: aydinlatma metni yenilenince ya da tarayici yerel kaydini silince uye
    # metni yeniden onaylar; hesabindan dusup misafir olmaz, telefonu yeniden sorulmaz.
    if (p := await resolve(request.cookies.get(s.session_cookie))) is not None:
        await note_notice(p.owner_id, body.notice_version)
        return {"ok": True, "level": int(p.verified)}
    token, owner = await start_guest(body.notice_version)
    await auth.tag_session(owner, token, request.headers.get("user-agent"))
    await attribution.note(owner, "guest", request)   # kazanim hunisi (056): ilk dokunus, izin varsa
    response.set_cookie(s.session_cookie, token, httponly=True, secure=s.cookie_secure, samesite="lax",
                        max_age=s.guest_ttl_days * 86400, path="/")
    return {"ok": True, "level": 0}


# --- Telefon dogrulamasi (SMS OTP) --------------------------------------------
class PhoneStartIn(_In):
    phone: str = Field(min_length=10, max_length=24)


class PhoneVerifyIn(_In):
    code: str = Field(pattern=r"^[0-9]{6}$")
    remember: bool = True   # iki asamali giriste: bu cihazda hatirla


def _phone_error(e: otp.PhoneError) -> HTTPException:
    return HTTPException(e.status, str(e))


def _session_cookie(response: Response, token: str, remember: bool = True) -> None:
    """remember=False: cerez tarayici kapaninca silinir (oturum zaten 1 gun)."""
    s = get_settings()
    response.set_cookie(s.session_cookie, token, httponly=True, secure=s.cookie_secure, samesite="lax",
                        max_age=s.verified_session_days * 86400 if remember else None, path="/")


def _keep_guest(request: Request, response: Response, me: Principal) -> None:
    """Baskasinin cihazinda giris: bu tarayicinin misafir oturumu saklanir, cikista geri gelir
    (cihaz sahibinin misafir isleri hesaba karismaz ve kaybolmaz)."""
    s = get_settings()
    tok = request.cookies.get(s.session_cookie)
    if tok and not me.verified:
        response.set_cookie(s.session_cookie + "_misafir", tok, httponly=True, secure=s.cookie_secure, samesite="lax",
                            max_age=s.guest_ttl_days * 86400, path="/")


@router.post("/v1/phone/start")
async def phone_start(body: PhoneStartIn, request: Request, me: Me) -> dict:
    try:
        return await otp.start(me.owner_id, body.phone, ratelimit.client_ip(request))
    except otp.PhoneError as e:
        raise _phone_error(e) from e


@router.post("/v1/phone/verify")
async def phone_verify(body: PhoneVerifyIn, request: Request, response: Response, me: Me) -> dict:
    """status: linked (bu hesap dogrulandi) | exists (numara baska hesapta; /v1/phone/switch ile gecilir)
    | login (iki asamali giris tamamlandi)."""
    await ratelimit.check("otp_verify", str(me.owner_id), 10)
    tok = request.cookies.get(get_settings().session_cookie, "")
    try:
        r = await otp.verify(me.owner_id, body.code, session_token=tok, remember=body.remember)
    except otp.PhoneError as e:
        raise _phone_error(e) from e
    if r["status"] == "linked":
        _session_cookie(response, tok)
        await attribution.note(me.owner_id, "registered", request)   # kayit: telefon dogrulandi (056)
    elif r["status"] == "login":
        _keep_guest(request, response, me)
        tok = r.pop("token")
        await auth.tag_session(r.pop("owner_id"), tok, request.headers.get("user-agent"))
        _session_cookie(response, tok, body.remember)
    return r


class PhoneSwitchIn(_In):
    merge: bool = True  # bu tarayicidaki misafir islerini o hesaba tasi


@router.post("/v1/phone/switch")
async def phone_switch(request: Request, response: Response, me: Me, body: PhoneSwitchIn | None = None) -> dict:
    """Kullanicinin onayiyla numaranin kayitli oldugu hesaba gecer (sifremi unuttum yolu da budur);
    merge=true ise misafir islerini de tasir, false ise misafir oturumu cikista geri gelsin diye saklanir."""
    merge = body.merge if body else True
    try:
        token, merged, needs_pw, owner = await otp.switch(
            me.owner_id, request.cookies.get(get_settings().session_cookie) if merge else None, merge=merge)
    except otp.PhoneError as e:
        raise _phone_error(e) from e
    if not merge:
        _keep_guest(request, response, me)
    await auth.tag_session(owner, token, request.headers.get("user-agent"))
    _session_cookie(response, token)
    return {"ok": True, "status": "switched", "merged": merged, "needs_password": needs_pw}


# --- Sifreyle giris / cikis (028) ---------------------------------------------
class LoginIn(_In):
    phone: str = Field(min_length=10, max_length=24)
    password: str = Field(min_length=1, max_length=128)
    remember: bool = False   # baskasinin cihazinda: isaretsiz (oturum 1 gun, tarayici kapaninca biter)


@router.post("/v1/session/login")
async def session_login(body: LoginIn, request: Request, response: Response, me: Me) -> dict:
    """Numara + sifre. status: ok (giris yapildi) | code (iki asamali: SMS kodu /v1/phone/verify ile girilir)."""
    try:
        r = await auth.login(me.owner_id, body.phone, body.password, body.remember, ratelimit.client_ip(request))
    except otp.PhoneError as e:
        raise _phone_error(e) from e
    if r["status"] == "ok":
        _keep_guest(request, response, me)
        tok = r.pop("token")
        await auth.tag_session(r.pop("owner_id"), tok, request.headers.get("user-agent"))
        _session_cookie(response, tok, body.remember)
    return r


@router.post("/v1/session/logout")
async def session_logout(request: Request, response: Response, me: Me) -> dict:
    """Bu cihazdaki oturumu kapatir. Giristen once bu tarayicida bir misafir oturumu varsa ona doner."""
    s = get_settings()
    await auth.logout(me.owner_id, request.cookies.get(s.session_cookie))
    prev = request.cookies.get(s.session_cookie + "_misafir")
    back = await resolve(prev) if prev else None
    response.delete_cookie(s.session_cookie + "_misafir", path="/")
    response.delete_cookie(orgs.COOKIE, path="/")   # kurum adina calisma (039) oturumla biter
    if back is not None and not back.verified:
        response.set_cookie(s.session_cookie, prev, httponly=True, secure=s.cookie_secure, samesite="lax",
                            max_age=s.guest_ttl_days * 86400, path="/")
        return {"ok": True, "guest": "restored"}
    response.delete_cookie(s.session_cookie, path="/")
    return {"ok": True, "guest": None}


@router.post("/v1/session/logout-others")
async def session_logout_others(request: Request, me: Me) -> dict:
    """Bu cihaz disindaki tum cihazlardan cikis (kayip telefon, acik kalan oturum)."""
    if not me.verified:
        raise HTTPException(403, "Önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    n = await auth.logout_others(me.owner_id, request.cookies.get(get_settings().session_cookie))
    return {"ok": True, "closed": n}


@router.get("/v1/me/devices")
async def me_devices(request: Request, me: Me) -> dict:
    """Hesabin acik oldugu cihazlar (oturumlar): kaba cihaz adi, ilk giris, son gorulme, bu cihaz mi."""
    if not me.verified:
        raise HTTPException(403, "Önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    return {"devices": await auth.devices(me.owner_id, request.cookies.get(get_settings().session_cookie))}


@router.post("/v1/me/devices/{session_id}/logout")
async def me_device_logout(session_id: UUID, me: Me) -> dict:
    if not me.verified:
        raise HTTPException(403, "Önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    if not await auth.logout_device(me.owner_id, session_id):
        raise HTTPException(404, "Bu cihaz bulunamadı ya da zaten çıkış yapılmış.")
    return {"ok": True}


# --- Hesap bilgileri: asamali toplama (029) -----------------------------------
async def _has_password(conn, owner_id) -> bool:
    try:
        async with conn.transaction():
            return (await auth.account(conn, owner_id))["has_password"]
    except psycopg.errors.UndefinedTable:
        return False


@router.get("/v1/me/profile")
async def me_profile(me: Me) -> dict:
    """Bilgilerim: kayitli degerler ve form icin alan tanimlari. Misafirde bos doner (bilgi tutulmaz)."""
    async with owner_tx(me.owner_id) as conn:
        fields, _ = await profile.definitions(conn)
        vals = await profile.values(conn, me.owner_id) if me.verified else {}
    return {"verified": me.verified, "values": vals, "fields": profile.public_fields(fields)}


@router.get("/v1/me/buyer")
async def me_buyer(me: Me) -> JSONResponse:
    """Satin alma kartinda sorulmayacak bilgiler: hesaptaki ad ve e-posta, son siparisin adi ve numarasi. Yalniz kendisi gorur."""
    async with owner_tx(me.owner_id) as conn:
        return JSONResponse(await deals.buyer(conn, me.owner_id, me.verified), headers=NO_STORE)


@router.get("/v1/me/seller")
async def me_seller(me: Me) -> dict:
    """Satici bilgim (7.21): unvan, vergi, iletisim ve dogrulama durumu. Yalniz hesabin kendisi gorur."""
    async with owner_tx(me.owner_id) as conn:
        return await sellers.view(conn, me.owner_id)


@router.post("/v1/me/seller")
async def me_seller_save(body: sellers.SellerIn, me: Me) -> dict:
    """Satici bilgisini kaydeder; kimlik ya da iletisim degistiyse guven yoneticisinin onayina gider."""
    await ratelimit.check("profile", str(me.owner_id), 20)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await sellers.save(conn, me.owner_id, body, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/me/licenses")
async def me_licenses(me: Me) -> dict:
    """Mesleki belgelerim (138): durumlari, sayfalarimin meslekleri, onayli hesaba ozel paketler. Yalniz hesabin kendisi gorur."""
    async with owner_tx(me.owner_id) as conn:
        return await licenses.view(conn, me.owner_id, verified=me.verified)


@router.get("/v1/me/licenses/hint")
async def me_license_hint(me: Me, trade: str = Query(min_length=2, max_length=60)) -> dict:
    """Yazilan meslekte genelde hangi belge olur: katalogdan, yoksa vekilden (yalniz oneri)."""
    await ratelimit.check("profile", str(me.owner_id), 20)
    async with owner_tx(me.owner_id) as conn:
        return await licenses.hint(conn, me.owner_id, " ".join(trade.split()))


@router.post("/v1/me/licenses")
async def me_license_claim(body: licenses.ClaimIn, me: Me) -> dict:
    """Belgeyi kontrole gonderir (ucretsiz); guven yoneticisi veren kurumun kaydina bakar."""
    await ratelimit.check("profile", str(me.owner_id), 20)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await licenses.claim(conn, me.owner_id, body, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/me/licenses/{license_id}")
async def me_license_withdraw(license_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await licenses.withdraw(conn, me.owner_id, license_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/me/profile")
async def me_profile_save(body: dict, me: Me) -> dict:
    """Alanlari kaydeder (yalniz store='profile'). Bos metin alani siler. TC/vergi no, IBAN gibi kasa alanlari
    odeme sistemi acilana kadar kabul edilmez."""
    if not me.verified:
        raise HTTPException(403, "Önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    if not isinstance(body, dict) or len(json.dumps(body)) > 8000:
        raise HTTPException(422, "Gönderilen bilgi kabul edilmedi.")
    await ratelimit.check("profile", str(me.owner_id), 20)
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"ok": True, "values": await profile.save(conn, me.owner_id, body)}
    except profile.ProfileError as e:
        raise HTTPException(e.status, str(e)) from e


@router.get("/v1/me/requirements/{key}")
async def me_requirements(key: str, me: Me) -> dict:
    """Bir gereksinim setinde (kayit, randevu, siparis, rol...) bu hesapta eksik olanlar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await profile.missing(conn, me.owner_id, key, verified=me.verified,
                                         has_password=await _has_password(conn, me.owner_id))
    except profile.ProfileError as e:
        raise HTTPException(e.status, str(e)) from e


class PasswordIn(_In):
    password: str = Field(min_length=1, max_length=128)
    current: str | None = Field(default=None, max_length=128)


@router.post("/v1/me/password")
async def me_password(body: PasswordIn, request: Request, me: Me) -> dict:
    """Sifre belirle / degistir. Degistirirken mevcut sifre ya da son 15 dk icinde SMS koduyla giris gerekir."""
    if not me.verified:
        raise HTTPException(403, "Önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    await ratelimit.check("password", str(me.owner_id), 10)
    try:
        await auth.set_password(me.owner_id, request.cookies.get(get_settings().session_cookie), body.password,
                                body.current)
    except otp.PhoneError as e:
        raise _phone_error(e) from e
    return {"ok": True}


class TwoFactorIn(_In):
    on: bool
    password: str = Field(min_length=1, max_length=128)


@router.post("/v1/me/two-factor")
async def me_two_factor(body: TwoFactorIn, me: Me) -> dict:
    """Iki asamali giris (sifre + SMS kodu) ac/kapat; sifre ister."""
    if not me.verified:
        raise HTTPException(403, "Önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    await ratelimit.check("password", str(me.owner_id), 10)
    try:
        await auth.set_two_factor(me.owner_id, body.on, body.password)
    except otp.PhoneError as e:
        raise _phone_error(e) from e
    return {"ok": True, "two_factor": body.on}


# --- Sohbet -> niyet -> kart --------------------------------------------------
class ChosenIn(_In):
    type: str = Field(pattern=r"^[a-z0-9][a-z0-9_]{1,79}$")
    journey: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")


class ChatIn(_In):
    message: str = Field(min_length=1, max_length=1000)
    # Suren bir talebe yazarak ek bilgi verilirse (kart yerine), o talebin kimligi
    intent_id: UUID | None = None
    # Benzer yarim is soruldu ve kullanici "yeni is ac" dedi: benzerlik denetimi atlanir
    new: bool = False
    # Sol seritte acikca secilen etkin rol (anahtar): yeni is bu role acilir, benzer is bu rolde aranir.
    # Yoksa (Tumu ya da secim yok) rolu model onerir, cekirdek eslestirir.
    role: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{1,39}$")
    # Ekranda bu mesajdan once gorunen, is acmamis sohbet mesaji sayisi (iki kademeli sohbet: kapi aralama ve
    # modelin onceki sohbeti gormesi yalniz kullanicinin gordugu sohbete gore)
    talk: int = Field(default=0, ge=0, le=50)
    # Bir isin sohbetinden baska bir islem baslatiliyor: o isin kimligi. Yeni is bagimsizdir, yalniz nereden
    # basladigi yazilir (parent_intent_id)
    parent: UUID | None = None
    # Kisi isi dugmeyle baslatti ("Bu işi başlat", giris sayfasinin dugmesi): cumle liste istegi sayilmaz
    start: bool = False
    # Tur ve islem dokunarak secildi (denklem, giris sayfasi): almaksa ve satista urunu varsa once urunler gelir
    chosen: ChosenIn | None = None
    # Ekranda duran liste (Results.q ve drop): "dizel olsun" gibi kisa bir ek onu daraltir
    after: str | None = Field(default=None, max_length=600)
    drop: list[Annotated[str, Field(pattern=r"^(w\d{1,3}|b\d{1,3}|place|sort)$")]] = Field(default=[], max_length=20)
    # Yazarken baktigi ekranin adresi ("/kredim", "/stok"): yalniz sozlukte aranir (navigate.here), modele adres gitmez
    at: str | None = Field(default=None, pattern=r"^/[a-z0-9/-]{0,80}$")
    # Bundan once actigi son pencere ("son pencereyi aç"); yalniz kendi isi ya da yayindaki kayit acilir
    last: UUID | None = None
    # Baktigi yayindaki kayit (urun, ilan, isletme sayfasi): "bunun kargosu var mı" ona gore anlasilir
    record: UUID | None = None


async def _offline(fn):
    """Ayni istegi model cagirmadan (kural tabanli yedek yol) yeniden calistirir."""
    tok = llm_offline.set(True)
    try:
        return await fn()
    finally:
        llm_offline.reset(tok)


def _card(c) -> dict | None:
    return c.model_dump(mode="json", by_alias=True) if c is not None else None


@router.post("/v1/chat")
async def chat(body: ChatIn, me: Me) -> dict:
    await ratelimit.check("chat", str(me.owner_id), get_settings().rate_chat_per_min)
    takes = supply.takes(body.message)
    if takes and not supply.linked(body.message):
        async with owner_tx(me.owner_id) as conn:
            takes = not await supply.has_one(conn, me.owner_id)
    if takes:
        tip = None
        # tedarikci baglantisi anahtar tasir: sohbete, kayda ve modele gitmez (13.19 g)
        async with owner_tx(me.owner_id) as conn:
            edge = await role_edge(conn, me.owner_id, body.role, me.role_edge_id) if body.role else None
            iid = await supply.start(conn, me.owner_id, edge or me.role_edge_id, body.message, chosen=edge is not None)
            busy = iid and await supply.row(conn, me.owner_id, iid)
            known = bool(busy) and busy["state"] in ("live", "paused", "setup") and supply.hidden(body.message) != body.message
            if iid and (tip := await control.role_tip(conn, me.owner_id, iid, edge)):      # isin kendi sohbetinde de durur
                await supply.told(conn, me.owner_id, iid, tip)
        if iid:
            if busy["due_at"]:
                supply_worker.kick(busy["id"])
            said = "Bu bağlantı zaten bu kataloğunda. Yeniden bağlamana gerek yok, kaldığın yerden sürüyor." if known else None
            return {"intent_id": str(iid), "card": None, "reply": " ".join(filter(None, (said, tip))) or None,
                    "suggestions": [], "notice": None, "multi": None, "screen": None, "resume": None, "closed": False, "ask_close": False, "spawned": [], "said": supply.hidden(body.message)}
    if navigate.leaves(body.message):   # "pencereyi kapat": is acilmaz, ekran kapatir
        return {"intent_id": None, "card": None, "reply": "Açık bir pencere yok.", "suggestions": [], "notice": None, "multi": None, "screen": None,
                "resume": None, "closed": False, "ask_close": False, "spawned": [], "leave": True}
    if body.intent_id and not navigate.quits(body.message):      # katalog isinin sohbeti: "telefon kılıflarını ekle" kartta isaretlenir
        async with owner_tx(me.owner_id) as conn:
            closing = navigate.agrees(body.message) and await asked_close(conn, me.owner_id, body.intent_id)      # "kapatayım mı?"ya evet: chat_turn kapatir
            heard = None if closing else await supply_talk.hear(conn, me.owner_id, body.intent_id, body.message)
        if heard:
            return {"intent_id": str(body.intent_id), "card": None, "notice": None, "multi": None, "screen": None, "resume": None,
                    "closed": False, "ask_close": False, "spawned": [], **heard}

    async def turn():
        async with owner_tx(me.owner_id) as conn:
            edge = await role_edge(conn, me.owner_id, body.role, me.role_edge_id) if body.role else None
            r = await chat_turn(conn, me.owner_id, edge or me.role_edge_id, body.message, body.intent_id,
                                force_new=body.new, role_fixed=edge is not None, talk=body.talk,
                                verified=me.verified, start=body.start, after=body.after, drop=set(body.drop), at_page=body.at, last=body.last, record=body.record,
                                chosen=(body.chosen.type, body.chosen.journey) if body.chosen else None)
            # Ozeti onaylanmis isin sohbetine yazilan yeni istek de ayri is olur: ust is o sohbetin isidir
            parent = body.parent or body.intent_id
            born = [str(r.intent_id)] if r.intent_id else [x["intent_id"] for x in (r.multi or {}).get("items") or []]
            if parent:
                for iid in born:
                    await attach(conn, me.owner_id, UUID(iid), parent)
            return r
    try:
        r = await turn()
    except BudgetExceeded as e:
        # Gunluk model hakki doldu: sohbet durmaz, ayni tur modelsiz (kural tabanli yedek yol) yeniden kurulur
        # ve kullaniciya acikca bildirilir
        r = await _offline(turn)
        if r.intent_id:   # is sayfasina gecilir: bildirim yanitla birlikte gider
            r.reply = " ".join(x for x in (str(e), r.reply) if x)
        else:
            r.notice = " ".join(x for x in (r.notice, str(e)) if x)
    if r.managed:
        await _kick_due(me)
    scr = navigate.stay(r.screen, body.at)
    if r.screen and not (scr or r.reply):
        r.reply = "Bu ekran zaten açık, yukarıda. Burada ne yapmak istediğini yaz."
    return {"intent_id": str(r.intent_id) if r.intent_id else None, "card": _card(r.card),
            "reply": r.reply, "suggestions": r.suggestions, "notice": r.notice, "multi": r.multi,
            "screen": scr, "resume": r.resume, "closed": r.closed, "ask_close": r.ask_close, "leave": r.leave, "to": r.to,
            "spawned": r.spawned}


class FindIn(_In):
    q: str = Field(min_length=1, max_length=600)
    drop: list[Annotated[str, Field(pattern=r"^(w\d{1,3}|b\d{1,3}|place|sort)$")]] = Field(default=[], max_length=20)


@router.post("/v1/search")
async def find_again(body: FindIn, me: Me) -> dict:
    """Sohbetteki listeden bir olcut cikarildi: ayni arama onsuz (app/agent/find.py). Model cagrilmaz, kayit yazilmaz."""
    from app.agent import find

    await ratelimit.check("chat", str(me.owner_id), get_settings().rate_chat_per_min)
    async with owner_tx(me.owner_id) as conn:
        b = await find.search(conn, me.owner_id, body.q, set(body.drop), strict=False)
    return {"reply": find.reply(b) if b else "Buna uyan kayıt kalmadı.", "screen": chat_screen([b]) if b else None}


class PlanIn(_In):
    accept: bool


@router.post("/v1/assistant/plans/{plan_id}")
async def assistant_plan(plan_id: UUID, body: PlanIn, me: Me) -> dict:
    """Asistanin onaya sundugu plan: kullanicinin dokunusuyla bir kez calisir ya da iptal edilir."""
    from app.assistant.actions import confirm

    try:
        async with owner_tx(me.owner_id) as conn:
            o = await confirm(conn, me.owner_id, plan_id, body.accept)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"reply": o.reply}


@router.post("/v1/cards/answer")
async def answer(body: CardAnswer, me: Me) -> dict:
    async def turn():
        async with owner_tx(me.owner_id) as conn:
            return await answer_card(conn, me.owner_id, me.role_edge_id, body)
    try:
        try:
            r = await turn()
        except BudgetExceeded as e:
            # Gunluk hak doldu: kart akisi modelsiz (sozlukteki sorular, yedek kart) surer
            r = await _offline(turn)
            r.reply = " ".join(x for x in (r.reply, str(e)) if x)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"card": _card(r.card), "reply": r.reply, "result": r.result, "screen": r.screen}


@router.get("/v1/jobs/{intent_id}/outcome")
async def job_outcome(intent_id: UUID, me: Me) -> dict:
    """'Bu is ne oldu?' karti (030): cevabi /v1/cards/answer ile gelir, is sonucla kapanir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            card = await outcome_card(conn, me.owner_id, me.role_edge_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"card": _card(card)}


@router.post("/v1/jobs/{intent_id}/edit")
async def job_edit(intent_id: UUID, me: Me) -> dict:
    """Onaylanmis (yayindaki) isin bilgilerini duzenleme karti: cevaplar secili gelir, cevabi /v1/cards/answer alir."""
    from app.agent.edit import start

    try:
        async with owner_tx(me.owner_id) as conn:
            card = await start(conn, me.owner_id, me.role_edge_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"card": _card(card)}


class ProvidersIn(_In):
    contacts: Annotated[list[Contact], Field(max_length=5)] = []
    places: Annotated[list[UUID], Field(max_length=5)] = []  # yerel isletme (acik veri) dugumleri

    @model_validator(mode="after")
    def _one_to_five(self):
        if not 1 <= len(self.contacts) + len(self.places) <= 5:
            raise ValueError("1 ile 5 arasında kişi seçin")
        return self


@router.post("/v1/intents/{intent_id}/providers")
async def providers(intent_id: UUID, body: ProvidersIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            links = await pick_providers(conn, me.owner_id, me.role_edge_id, intent_id=intent_id,
                                         contacts=[c.model_dump() for c in body.contacts], verified=me.verified,
                                         places=body.places)
    except FlowError as e:
        raise _flow_error(e) from e
    # Gonderim kullanicinin wa.me dugmesine basmasiyla olur (L3, kullanici eylemi).
    return {"links": links}


@router.get("/v1/intents/{intent_id}/quotes")
async def quotes(intent_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            card = await quotes_card(conn, me.owner_id, me.role_edge_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"card": card.model_dump(mode="json", by_alias=True)}


# --- Isler (vekil gorunumu) ---------------------------------------------------
@router.get("/v1/jobs")
async def jobs(me: Me, archived: bool = False) -> dict:
    """Kullanicinin suren isleri: baslik, durum cumlesi, ilerleme, baglanti ve teklif sayilari (L0).
    archived=true: uzun suredir dokunulmayan taslaklar (Arsiv)."""
    async with owner_tx(me.owner_id) as conn:
        out = {"jobs": await list_jobs(conn, me.owner_id, limit=50 if archived else 30, archived=archived)}
        if not archived:  # sol kenarda "Sonuclandi": son kapanan isler ve sonuclari
            out["done"] = await list_done(conn, me.owner_id)
            if told := await licenses.news(conn, me.owner_id):      # belge karari (138): ana ekranda bir kez soylenir
                out["news"] = told
    if not archived:
        # Ana ekran: "Ne yapalim?" fiilleri islem sozlugunden; ornekler islemlerin kaydindan ve tur x islemden (equation)
        out["starts"] = {"actions": actions.starts(), "examples": equation.examples(), "needs": equation.needs()}   # her acilista karisik
    # Misafir mi: arayuz giris / kayit dugmelerini her ekranda gosterir
    out["viewer"] = {"verified": me.verified}
    if me.org:   # kurum adina calisiliyor (039): arayuz ustte kimin adina calisildigini gosterir
        out["acting"] = {"id": me.org["id"], "name": me.org["name"], "role_label": me.org.get("role_label")}
    return out


@router.get("/v1/home/suggestions")
async def home_suggestions(me: Me, rol: str | None = Query(None, pattern=r"^[a-z][a-z0-9_]{1,39}$")) -> dict:
    """Ana ekran: suren islere uyan yayindaki kayitlar (kampanyasi olan isaretli; is basina en cok uc "Sponsorlu", 066).
    rol: yalniz o rolun isleri; yoksa butun roller."""
    from app.agent import suggest

    async with owner_tx(me.owner_id) as conn:
        return await suggest.home(conn, me.owner_id, role=rol)


@router.get("/v1/home/suggestions/{intent_id}")
async def home_suggestions_one(intent_id: UUID, me: Me) -> dict:
    """Tek isin onerileri: karsi tarafi henuz bilinmiyorsa simdi bulunur (ana ekran bunu beklemez)."""
    from app.agent import suggest

    async with owner_tx(me.owner_id) as conn:
        return {"group": await suggest.one(conn, me.owner_id, intent_id)}


@router.post("/v1/jobs/{intent_id}/restore")
async def job_restore(intent_id: UUID, me: Me) -> dict:
    """Arsivdeki taslagi suren islere geri alir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            await restore_job(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"ok": True}


# --- Eslesme sonrasi adimlar (035) --------------------------------------------
def _outcome_error(e: outcomes.OutcomeError) -> HTTPException:
    return HTTPException(e.status, str(e))


@router.post("/v1/jobs/{intent_id}/steps/{step}")
async def job_step(intent_id: UUID, step: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,29}$")], me: Me) -> dict:
    """Talep eden: sirasi gelen adimi onaylar. Son adimsa is iki tarafin onayiyla kapanir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            st = await outcomes.step_confirm(conn, me.owner_id, intent_id, step)
            q = await outcomes.match_quote(conn, intent_id) if not st.get("closed") else None
    except outcomes.OutcomeError as e:
        raise _outcome_error(e) from e
    return {"state": st, "reply": outcomes.match_text(st, q)}


@router.post("/v1/jobs/{intent_id}/match/link")
async def job_match_link(intent_id: UUID, me: Me) -> dict:
    """Esnafin adim baglantisini yeniler (eskisi gecersiz olur); gonderen kullanicinin kendisidir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await outcomes.match_relink(conn, intent_id)
    except outcomes.OutcomeError as e:
        raise _outcome_error(e) from e


@router.post("/v1/jobs/{intent_id}/match/leave")
async def job_match_leave(intent_id: UUID, me: Me) -> dict:
    """Eslesmeyi birak: is teklif asamasina doner, diger teklifler yerinde durur."""
    try:
        async with owner_tx(me.owner_id) as conn:
            await outcomes.match_leave(conn, intent_id, me.owner_id)
    except outcomes.OutcomeError as e:
        raise _outcome_error(e) from e
    return {"ok": True}


# --- Is sohbeti: talep edenin odalari (038) ------------------------------------
def _room_error(e: rooms.RoomError) -> HTTPException:
    if e.warn:
        return HTTPException(e.status, {"message": str(e), "warn": e.warn})
    return HTTPException(e.status, str(e))


@router.get("/v1/jobs/{intent_id}/rooms")
async def job_rooms(intent_id: UUID, me: Me) -> dict:
    """Isin konusmalari: her karsi taraf icin bir oda (son mesaj, okunmamis, teklif, baglanti acildi mi)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"rooms": await rooms.rooms(conn, intent_id)}
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.get("/v1/jobs/{intent_id}/rooms/{room}")
async def job_room(intent_id: UUID, room: UUID, me: Me) -> dict:
    """Odanin akisi (mesajlar, teklif, adimlar) ve hazir cevaplar; okunmamislar sifirlanir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await rooms.view(conn, intent_id, room)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/jobs/{intent_id}/rooms/{room}/messages")
async def job_room_post(intent_id: UUID, room: UUID, body: rooms.MessageIn, me: Me, request: Request) -> dict:
    """Mesaj yaz. Iletisim bilgisi varsa once 409 + uyari doner; `confirm_contact: true` ile gonderilir."""
    await ratelimit.check("room", str(me.owner_id), get_settings().rate_chat_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await rooms.post(conn, intent_id, room, body)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/jobs/{intent_id}/rooms/{room}/contact")
async def job_room_contact(intent_id: UUID, room: UUID, body: rooms.ContactIn, me: Me) -> dict:
    """Numarami paylas: karsi taraf ancak o da paylasinca gorur (karsilikli onay)."""
    try:
        phone = normalize_tr_mobile(body.phone)
    except ValueError as e:
        raise HTTPException(422, "Geçerli bir cep numarası yaz.") from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await rooms.contact(conn, intent_id, room, phone)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/jobs/{intent_id}/rooms/{room}/block")
async def job_room_block(intent_id: UUID, room: UUID, me: Me) -> dict:
    """Engelle: oda kapanir, acik teklif baglantisi duser, bu kisiyle suren eslesme birakilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await rooms.block(conn, intent_id, room)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/jobs/{intent_id}/rooms/{room}/report")
async def job_room_report(intent_id: UUID, room: UUID, body: rooms.ReportIn, me: Me) -> dict:
    """Sikayet: karsi tarafin mesajlarinin kopyasi yonetici kuyruguna (yalniz bunlar gorulur)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await rooms.report(conn, intent_id, room, body)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/jobs/{intent_id}/rooms/{room}/nudge")
async def job_room_nudge(intent_id: UUID, room: UUID, me: Me) -> dict:
    """Haber ver: karsi tarafa yeni oda baglantisi; WhatsApp'tan kullanici kendisi gonderir (L3)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await rooms.nudge(conn, intent_id, room)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/jobs/{intent_id}/rooms/{room}/summary")
async def job_room_summary(intent_id: UUID, room: UUID, me: Me) -> dict:
    """Vekilin ozeti: yalniz talep edene gorunur; kayittan kurulur, model yalniz izinle ve sayi uydurmadan."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await rooms.summary(conn, me.owner_id, intent_id, room)
    except rooms.RoomError as e:
        raise _room_error(e) from e


# --- Islemin icinden yazisma: siparis, randevu, kiralama (115) --------------------
@router.get("/v1/talks/{kind}/{ref}")
async def talk(kind: work.Kind, ref: UUID, me: Me) -> dict:
    """Kaydin konusmasi (yalniz iki tarafi): mesajlar, kaydin adimlari, hazir cevaplar; okunmamislar sifirlanir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.view(conn, kind, ref)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/talks/{kind}/{ref}/messages")
async def talk_post(kind: work.Kind, ref: UUID, body: rooms.MessageIn, me: Me) -> dict:
    await ratelimit.check("room", str(me.owner_id), get_settings().rate_chat_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.post(conn, kind, ref, body)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/talks/deal/{ref}/offer")
async def talk_offer(ref: UUID, body: work.OfferIn, me: Me) -> dict:
    """Kosul onerisi (gun, yer, tutar, sart); oteki taraf kabul ederse gecerli olur (147)."""
    await ratelimit.check("room", str(me.owner_id), get_settings().rate_chat_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.offer(conn, me.owner_id, ref, body)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/talks/deal/{ref}/answer")
async def talk_answer(ref: UUID, body: work.AnswerIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.answer(conn, me.owner_id, ref, body)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/talks/deal/{ref}/fail")
async def talk_fail(ref: UUID, body: work.FailIn, me: Me) -> dict:
    """"Olmadi": isin neden olmadigi, oteki tarafa sorulur (148)."""
    await ratelimit.check("room", str(me.owner_id), get_settings().rate_chat_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.fail(conn, me.owner_id, ref, body)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/talks/deal/{ref}/share")
async def talk_share(ref: UUID, body: work.ShareIn, me: Me) -> dict:
    """Islem ucretindeki payini ayirir; is tamamlaninca kesilir (149)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.share(conn, me.owner_id, ref, body)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/talks/deal/{ref}/part")
async def talk_part(ref: UUID, me: Me) -> dict:
    """Sozleri celisenler isi anlasmazlikla kapatir (148)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.part(conn, me.owner_id, ref)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/talks/deal/{ref}/step")
async def talk_step(ref: UUID, body: work.StepIn, me: Me) -> dict:
    """Siradaki adimi konusmanin icinden onaylar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.step(conn, me.owner_id, ref, body, verified=me.verified)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.post("/v1/talks/{kind}/{ref}/report")
async def talk_report(kind: work.Kind, ref: UUID, body: rooms.ReportIn, me: Me) -> dict:
    """Sikayet: karsi tarafin son mesajlarinin kopyasi yonetici kuyruguna; kayit ve adimlari surer."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await work.report(conn, kind, ref, body)
    except rooms.RoomError as e:
        raise _room_error(e) from e


@router.get("/v1/jobs/{intent_id}")
async def job(intent_id: UUID, me: Me) -> dict:
    """Is karti: bilinenler, cekirdegin kurdugu plan adimlari ve (varsa) bekleyen kart. Sonuclanmis is
    salt okunur doner (closed: true, result, denklem); sonucsuz kapanan ya da sohbeti silinen 404."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await job_detail(conn, me.owner_id, intent_id, closed_ok=True)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Tedarikci katalogu (116) ---------------------------------------------------
@router.get("/v1/jobs/{intent_id}/supply")
async def supply_view(intent_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            woke = await supply.installed(conn) and await supply.wake(conn, me.owner_id, intent_id)
            out = await supply.view(conn, me.owner_id, intent_id)
        if woke:
            supply_worker.kick(woke)
        return out
    except FlowError as e:
        raise _flow_error(e) from e


async def _kick_due(me: Me) -> None:
    """Sohbetten yonetilen isin arkada baslayan okumasi ya da yayini saatlik sirayi beklemez."""
    async with owner_tx(me.owner_id) as conn:
        due = await supply.due(conn, me.owner_id) if await supply.installed(conn) else []
    for x in due:
        supply_worker.kick(x)


@router.get("/v1/jobs/{intent_id}/control")
async def job_control(intent_id: UUID, me: Me, op: str | None = Query(None, pattern=r"^[a-z_]{1,40}$")) -> dict:
    """Isin sohbetteki karti: su anki durumu ve yapilabilecekler (app/agent/control.py). op: kartta onayi sorulacak islem."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"screen": chat_screen(await control.card(conn, me.owner_id, intent_id, ask=op))}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/control/{op}")
async def job_control_do(intent_id: UUID, op: Annotated[str, Path(pattern=r"^[a-z_]{1,40}$")], me: Me) -> dict:
    """Karttaki islem, kisinin dokunusuyla. O an gecerli degilse 409; is kapandiysa ekran bos doner."""
    await ratelimit.check("supply", str(me.owner_id), 20)
    try:
        async with owner_tx(me.owner_id) as conn:
            said, blocks = await control.run(conn, me.owner_id, intent_id, op)
    except FlowError as e:
        raise _flow_error(e) from e
    await _kick_due(me)
    return {"reply": said, "screen": chat_screen(blocks) if blocks else None}


class RoleSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]


@router.post("/v1/jobs/{intent_id}/role")
async def job_role(intent_id: UUID, body: RoleSet, me: Me) -> dict:
    """Isi kisinin baska bir rolune tasir (control.move)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            said, blocks = await control.move(conn, me.owner_id, intent_id, body.role)
    except FlowError as e:
        raise _flow_error(e) from e
    await _kick_due(me)
    return {"reply": said, "screen": chat_screen(blocks)}


class GoodsSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: Annotated[list[GoodsId], Field(min_length=1, max_length=200)]
    on: bool


@router.get("/v1/goods")
async def goods_look(me: Me, job: UUID | None = None) -> dict:
    """Kisinin katalogundaki urunler tek tek (app/supply/goods.py)."""
    async with owner_tx(me.owner_id) as conn:
        said, shown, _ = await control.goods(conn, me.owner_id, "look", "", job)
    return {"reply": said, "screen": chat_screen(shown) if shown else None}


@router.post("/v1/goods")
async def goods_set(body: GoodsSet, me: Me) -> dict:
    """Secilen urunleri satistan ceker ya da geri koyar; donus yalniz bu urunlerin yeni hali."""
    await ratelimit.check("supply", str(me.owner_id), 60)
    async with owner_tx(me.owner_id) as conn:
        said, shown = await control.goods_switch(conn, me.owner_id, [x.model_dump() for x in body.items], body.on)
    await _kick_due(me)
    return {"reply": said, "screen": chat_screen(shown) if shown else None}


async def _supply(me: Me, intent_id: UUID, change) -> dict:
    """Degisiklikten sonra dosyayi okuma ya da urunleri yazma isi varsa hemen baslar."""
    await ratelimit.check("supply", str(me.owner_id), 20)
    try:
        async with owner_tx(me.owner_id) as conn:
            there = await change(conn)
            due = await supply.due(conn, me.owner_id)      # bu katalog ve satisi devralacak oteki kataloglar
            if isinstance(there, UUID):                    # yapistirdigi baglanti baska katalogunda: bos is kapandi, ona gecilir
                return {"moved": str(there)}
            out = await supply.view(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    for x in due:
        supply_worker.kick(x)
    return out


@router.post("/v1/jobs/{intent_id}/supply/links")
async def supply_links(intent_id: UUID, body: supply.LinksIn, me: Me) -> dict:
    return await _supply(me, intent_id, lambda conn: supply.links_save(conn, me.owner_id, intent_id, body.links))


@router.post("/v1/jobs/{intent_id}/supply")
async def supply_save(intent_id: UUID, body: supply.SetupIn, me: Me) -> dict:
    return await _supply(me, intent_id, lambda conn: supply.save(conn, me.owner_id, intent_id, body))


@router.post("/v1/jobs/{intent_id}/supply/same")
async def supply_same(intent_id: UUID, body: supply.SameIn, me: Me) -> dict:
    return await _supply(me, intent_id, lambda conn: supply.answer(conn, me.owner_id, intent_id, body))


@router.post("/v1/jobs/{intent_id}/supply/check")
async def supply_check(intent_id: UUID, body: supply.SetupIn, me: Me) -> dict:
    """Kaydetmeden once: bu fiyat ve giderlerle kac urun zarar eder."""
    await ratelimit.check("supply_check", str(me.owner_id), 30)
    async with owner_tx(me.owner_id) as conn:
        try:
            return await supply.check(conn, me.owner_id, intent_id, body)
        except FlowError as e:
            raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/supply/texts")
async def supply_texts_view(intent_id: UUID, me: Me, seed: Annotated[int, Query(ge=0, le=9999)] = 0) -> dict:
    """Onay bekleyen ozgun metinlerden, turlere yayilmis ornekler."""
    async with owner_tx(me.owner_id) as conn:
        try:
            return await supply_texts.samples(conn, me.owner_id, intent_id, seed)
        except FlowError as e:
            raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/supply/texts")
async def supply_texts_ok(intent_id: UUID, body: supply_texts.TextsIn, me: Me) -> dict:
    return await _supply(me, intent_id, lambda conn: supply_texts.approve(conn, me.owner_id, intent_id, body))


@router.post("/v1/jobs/{intent_id}/supply/send")
async def supply_send_on(intent_id: UUID, body: supply_send.ConnectIn, me: Me) -> dict:
    """Tedarikci ve kargo hesabini baglar: anahtarlar denenir, sifrelenip saklanir. Anahtar cevapta donmez."""
    await ratelimit.check("supply_send", str(me.owner_id), 10)
    try:
        await supply_send.connect(me.owner_id, intent_id, body)
        async with owner_tx(me.owner_id) as conn:
            out = await supply.view(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    supply_send.kick()
    return out


@router.post("/v1/jobs/{intent_id}/supply/send/off")
async def supply_send_off(intent_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            await supply_send.disconnect(conn, me.owner_id, intent_id)
            return await supply.view(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/supply/{action}")
async def supply_act(intent_id: UUID, action: Literal["prices", "drop", "loss", "pause", "resume", "read"], me: Me) -> dict:
    return await _supply(me, intent_id, lambda conn: supply.act(conn, me.owner_id, intent_id, action))


@router.get("/v1/orders/{order_id}/supplier")
async def order_supplier(order_id: UUID, me: Me) -> dict:
    """Satici: siparisi tedarikcinin paneline girmek icin hazir bilgi."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await supply.forward(conn, me.owner_id, order_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/orders/{order_id}/supplier")
async def order_supplier_sent(order_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            await supply.sent(conn, order_id)
            await supply_send.by_hand(conn, order_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"ok": True}


@router.post("/v1/orders/{order_id}/supplier/{action}")
async def order_supplier_send(order_id: UUID, action: Literal["send", "retry"], body: supply_send.SendIn, me: Me) -> dict:
    """Satici: gordugu tutarla siparisi tedarikciye iletir (L3 onayi) ya da engel kalkinca yeniden baktirir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            await (supply_send.approve(conn, order_id, body) if action == "send" else supply_send.retry(conn, order_id, body))
    except FlowError as e:
        raise _flow_error(e) from e
    supply_send.kick(order_id)
    return {"ok": True}


# --- Plan: katilim / oylama baglantisi (033) ------------------------------------
@router.get("/v1/jobs/{intent_id}/plan")
async def plan_view(intent_id: UUID, me: Me) -> dict:
    """Isin sahibi: plan ozeti, secenekler ve gelen yanitlar (kim katiliyor, hangi secenek)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await plan.view(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/plan/link")
async def plan_relink(intent_id: UUID, me: Me) -> dict:
    """Yeni katilim baglantisi (eskisi gecersiz olur). Token yalniz bu yanitta doner."""
    await ratelimit.check("plan_link", str(me.owner_id), 10)
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"poll": await plan.relink(conn, me.owner_id, intent_id)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/plan/finalize")
async def plan_finalize(intent_id: UUID, body: plan.FinalIn, me: Me) -> dict:
    """Sonucu kesinlestir: is islemin sonucuyla kapanir (or. Plan yapildi)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"result": await plan.finalize(conn, me.owner_id, intent_id, body)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/steps")
async def job_steps(intent_id: UUID, me: Me) -> dict:
    """Adimli is (137): adimlar, kimin sirasi, sonuclar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await steps.view(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/steps")
async def job_step_act(intent_id: UUID, body: steps.ActIn, me: Me) -> dict:
    """Adimlari cikar, sistemin adimini yazdir, adimi isaretle, adimin isini baslat, ihtiyacin karsilandigini onayla."""
    if body.op in ("plan", "run", "redo", "failed"):      # model cagiran islemler
        await ratelimit.check("chat", str(me.owner_id), get_settings().rate_chat_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await steps.act(conn, me.owner_id, intent_id, body)
    except BudgetExceeded as e:
        raise HTTPException(429, str(e)) from e
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/oy/{token}")
async def plan_peek(token: Annotated[str, Path(max_length=64)], request: Request) -> dict:
    """Katilimci (oturumsuz): plan basligi, paylasilan satirlar, secenekler ve oy sayilari."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    try:
        async with anon_tx() as conn:
            return await plan.peek(conn, token)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/oy/{token}")
async def plan_vote(token: Annotated[str, Path(max_length=64)], body: plan.VoteIn, request: Request) -> dict:
    """Katilimci yaniti: katiliyorum / katilamiyorum ve (varsa) secenegi. Ayni tarayicinin son yaniti gecerli."""
    await ratelimit.check("poll", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    try:
        async with anon_tx() as conn:
            return await plan.vote(conn, token, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/timeline")
async def job_chat(intent_id: UUID, me: Me) -> dict:
    """Isin sohbet akisi: mesajlar, kart cevaplari ve kisa iz satirlari (kayitli olaylardan)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"items": await job_timeline(conn, me.owner_id, intent_id)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/outputs")
async def job_outs(intent_id: UUID, me: Me) -> dict:
    """Isin urettikleri: teklifler, baglantilar, ilan, ilgilenenler (rozet listesi)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"items": await job_outputs(conn, me.owner_id, intent_id)}
    except FlowError as e:
        raise _flow_error(e) from e


class ScreenIn(_In):
    fresh: bool = False


@router.post("/v1/jobs/{intent_id}/screen")
async def job_screen(intent_id: UUID, body: ScreenIn, me: Me) -> dict:
    """Isin canli ekrani: model isin durumuna ve gercek kayitlara bakip yerlesimi ve parcalari onerir,
    cekirdek denetler (app/screens/live.py). Durum degismedikce kayitli ekran doner."""
    from app.screens.live import compose

    await ratelimit.check("screen", str(me.owner_id), get_settings().rate_chat_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await compose(conn, me.owner_id, intent_id, fresh=body.fresh)
    except FlowError as e:
        raise _flow_error(e) from e
    except BudgetExceeded as e:
        raise HTTPException(429, str(e)) from e


@router.post("/v1/jobs/{intent_id}/split")
async def job_split(intent_id: UUID, me: Me) -> dict:
    """Birlesik isi ikiye ayirir ("arabami satip yeni araba almak" -> iki is). Yalniz kullanicinin dokunusuyla."""
    from app.agent.split import split_job

    try:
        async with owner_tx(me.owner_id) as conn:
            return await split_job(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/match")
async def job_match(intent_id: UUID, me: Me, bekle: bool = True) -> dict:
    """Kimlere soralim: gorunurluk durumu (ne gorunecek, sartlar), platform onerileri, gelen ilgiler. bekle=false: modeli beklemez."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await match_view(conn, me.owner_id, intent_id, ask=bekle)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/finds")
async def job_finds(intent_id: UUID, me: Me, bekle: bool = True) -> dict:
    """Sorular surerken de gorunen oneriler: uyan sayfalar, yayindaki kayitlar, yerel isletmeler. bekle=false: modeli beklemez."""
    from app.agent import match

    try:
        async with owner_tx(me.owner_id) as conn:
            return {"finds": await match.finds(conn, me.owner_id, intent_id, ask=bekle)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/places/{node_id}")
async def job_place_detail(intent_id: UUID, node_id: UUID, me: Me) -> dict:
    """Onerilen isletmenin acik verideki bilgileri: adres, telefon, site, yol tarifi ve gonderilmeye hazir mesaj."""
    from app.agent import match

    await ratelimit.check("place", str(me.owner_id), get_settings().rate_place_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"place": await match.place_detail(conn, me.owner_id, intent_id, node_id)}
    except FlowError as e:
        raise _flow_error(e) from e


class PlaceIn(_In):
    city: Annotated[str, Field(min_length=1, max_length=80)]
    district: Annotated[str | None, Field(max_length=80)] = None
    neighborhood: Annotated[str | None, Field(max_length=80)] = None


@router.post("/v1/jobs/{intent_id}/place")
async def job_place(intent_id: UUID, body: PlaceIn, me: Me) -> dict:
    """Isin il/ilcesi (yerel isletmeleri bu konuma gore gosterir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await set_place(conn, me.owner_id, intent_id, body.city, body.district, body.neighborhood)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/places/{node_id}/ask")
async def job_place_ask(intent_id: UUID, node_id: UUID, body: AskIn, me: Me) -> dict:
    """Bu isletmeden istenen urun, hizmet ve gun; donen hazir mesaj bunlari tasir. Platform gondermez."""
    from app.agent import match

    await ratelimit.check("place", str(me.owner_id), get_settings().rate_place_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"place": await match.place_ask(conn, me.owner_id, intent_id, node_id, body)}
    except FlowError as e:
        raise _flow_error(e) from e


class WantedIn(_In):
    place: UUID
    more: list[UUID] = Field(default=[], max_length=4)      # giris sayfasinda birlikte secilen oburleri
    ask: AskIn | None = None     # pencerede isaretlenen urun, hizmet ve gun
    tur: Annotated[str | None, Field(max_length=60)] = None     # pencerenin acildigi tur: secenekler onundur


@router.post("/v1/jobs/{intent_id}/wanted")
async def job_wanted(intent_id: UUID, body: WantedIn, me: Me) -> dict:
    """Is, rehberdeki bir isletmenin penceresinden basladi: teklif istenecekler listesinde ilk o gelir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await guide.want(conn, me.owner_id, intent_id, body.place, body.ask, body.tur, body.more)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Rehberdeki isletme (103) ---------------------------------
@router.get("/v1/guide/{node_id}")
async def guide_view(node_id: UUID, request: Request, tur: Annotated[str | None, Query(max_length=60)] = None) -> dict:
    """Rehberdeki isletmenin penceresi (oturum gerekmez): kendi yayimladigi bilgiler, turunun islemleri, puani, sahibi var mi."""
    await ratelimit.check("place", ratelimit.client_ip(request), get_settings().rate_place_per_min)
    me = None
    if request.cookies.get(get_settings().session_cookie):
        try:
            me = await principal(request)
        except (HTTPException, psycopg.Error):   # oturumu dusmus ziyaretci de gorur
            me = None
    try:
        async with (owner_tx(me.owner_id) if me else anon_tx()) as conn:
            return {"place": await guide.view(conn, node_id, tur, me.owner_id if me else None), "verified": bool(me and me.verified)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/peers/{node_id}")
async def peers_view(node_id: UUID, request: Request, tur: Annotated[str | None, Query(max_length=60)] = None) -> dict:
    """Pencerenin sagi (oturum gerekmez): ayni urun ya da hizmeti verenler ve kendi yazdiklari fiyatlar."""
    from app.agent import peers

    await ratelimit.check("place", ratelimit.client_ip(request), get_settings().rate_place_per_min)
    me = await _viewer(request)
    async with (owner_tx(me.owner_id) if me else anon_tx()) as conn:
        return await peers.of(conn, node_id, tur, me.owner_id if me else None)


class GuideClaimIn(_In):
    way: Literal["sms", "code", "review"] | None = None
    tur: Annotated[str | None, Field(max_length=60)] = None     # pencerenin acildigi tur: sayfa onunla kurulur


@router.post("/v1/guide/{node_id}/claim")
async def guide_claim(node_id: UUID, body: GuideClaimIn, request: Request, me: Me) -> dict:
    """"Isletme benim": telefonu dogrulanmis kisi (ya da kurumu) isletmeyi uzerine alir; kanit listedeki numaradir."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        return await guide.claim(me, node_id, body.way, ratelimit.client_ip(request), body.tur)
    except FlowError as e:
        raise _flow_error(e) from e


class GuideShowIn(_In):
    hidden: bool


@router.post("/v1/guide/{node_id}/hidden")
async def guide_hidden(node_id: UUID, body: GuideShowIn, me: Me) -> dict:
    """Isletmeyi ustlenen, rehber satirini gizler ya da geri acar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await guide.show(conn, node_id, body.hidden)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/places")
async def place_list(request: Request, city: str | None = None, district: str | None = None) -> dict:
    """Konum secici: tum iller; il verilirse tum ilceleri (isletme sayisiyla), ilce de verilirse mahalleleri.
    Mahalle verisi yoksa yalniz isletme bulunan ilceler doner (eski davranis). Oturumsuz ilk ziyaretci de siparis
    adresinde ilcesini listeden secer: ona herkese acik il ve ilce adlari doner, isletme sayisi donmez."""
    known: list = []
    if (me := await _viewer(request)) is not None:
        async with owner_tx(me.owner_id) as conn:
            known = await areas(conn)
    if city and district:
        d = tr_areas.canonical_district(city, district) or district
        return {"city": city, "district": d, "neighborhoods": tr_areas.neighborhoods(city, d),
                "source": tr_areas.SOURCE}
    if city:
        n = {a["district"]: a["n"] for a in known if a["city"] == city and a["district"]}
        names = tr_areas.districts(city) or sorted(n)
        extra = [d for d in n if d not in names and not tr_areas.canonical_district(city, d)]
        return {"city": city, "districts": [{"name": d, "n": n.get(d, 0)} for d in [*names, *sorted(extra)]]}
    tot: dict[str, int] = {}
    for a in known:
        tot[a["city"]] = tot.get(a["city"], 0) + a["n"]
    names = tr_areas.cities() or sorted(tot)
    return {"cities": [{"name": c, "n": tot.get(c, 0)} for c in names]}


class LocateIn(_In):
    lat: Annotated[float, Field(ge=-90, le=90)]
    lon: Annotated[float, Field(ge=-180, le=180)]


@router.post("/v1/places/locate")
async def place_locate(body: LocateIn, me: Me) -> dict:
    """Konumumu bul: tarayicinin verdigi nokta -> il / ilce / mahalle. Koordinat saklanmaz, kaydedilmez."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    hit = tr_areas.locate(body.lat, body.lon)
    if hit is None:
        raise HTTPException(404, "Bu konuma yakın bir mahalle bulamadım. Listeden seçebilirsin.")
    return {"place": {k: hit[k] for k in ("city", "district", "neighborhood")},
            "slug": {"city": directory.part(hit["city"]), "district": directory.part(hit["district"])}}      # giris sayfasinin adresi


class VisibilityIn(_In):
    on: bool
    accept_terms: bool = False
    expected_kurus: int | None = Field(default=None, gt=0, le=100_000_000)   # ekranda gorulen ucret (varsa)


@router.post("/v1/jobs/{intent_id}/visibility")
async def job_visibility(intent_id: UUID, body: VisibilityIn, me: Me) -> dict:
    """Rizayla gorunurluk: sartlar rol basina bir kez onaylanir; her an kapatilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await set_visibility(conn, me.owner_id, intent_id, on=body.on, accept_terms=body.accept_terms,
                                        expected_kurus=body.expected_kurus)
    except FlowError as e:
        raise _flow_error(e) from e


class ListingTextIn(_In):
    """op: suggest (oneri), again (onayli metni yeniden yaz), use (gorulen oneriyi onayla), write (kendi metni),
    off / on (metin olmasin / geri gelsin), answer (eksik bilgi; value yoksa gecildi), place (il, ilce)."""
    op: Literal["suggest", "again", "use", "write", "off", "on", "answer", "place"]
    text: Annotated[str, Field(max_length=1200)] = ""
    field: Annotated[str, Field(max_length=64)] = ""
    value: str | float | list[str] | None = None
    city: Annotated[str, Field(max_length=40)] = ""
    district: Annotated[str, Field(max_length=80)] | None = None


@router.post("/v1/jobs/{intent_id}/text")
async def job_text(intent_id: UUID, body: ListingTextIn, me: Me) -> dict:
    """Ilan ve talep metni: model verilen bilgilerden onerir, sahibi onaylar ya da kendi yazar."""
    if body.op in ("suggest", "again"):
        await ratelimit.check("listing_text", str(me.owner_id), 12)
    try:
        async with owner_tx(me.owner_id) as conn:
            args = (conn, me.owner_id, intent_id)
            if body.op == "use":
                return await listing_text.use(*args, body.text)
            if body.op == "write":
                return await listing_text.write(*args, body.text)
            if body.op == "answer":
                return await listing_text.answer(*args, body.field, body.value)
            if body.op == "place":
                return await listing_text.set_place(*args, body.city, body.district)
            if body.op in ("off", "on"):
                return await listing_text.turn_off(*args, body.op == "off")
            return await listing_text.suggest(*args, again=body.op == "again")
    except FlowError as e:
        raise _flow_error(e) from e


class ProductIn(_In):
    """Urun ilaninin adi (noun: listeden, own: kendi yazdigi) ya da fiyati (TL)."""
    noun: Annotated[str, Field(max_length=40)] | None = None
    own: Annotated[str, Field(max_length=200)] | None = None
    price: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None


@router.post("/v1/jobs/{intent_id}/product")
async def job_product(intent_id: UUID, body: ProductIn, me: Me) -> dict:
    """Urun ilani: ad ve fiyat yayin adiminda duzeltilir; yayindaki ilan da degisir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await listing_face.edit(conn, me.owner_id, intent_id, noun=body.noun, own=body.own, price=body.price)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/bidding")
async def job_bidding_set(intent_id: UUID, body: bidding.SetupIn, me: Me) -> dict:
    """Sureli teklif toplama (140): baslangic fiyati, en az artis, gun. Ilan yayindaysa hemen baslar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await bidding.save(conn, me.owner_id, intent_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/bidding")
async def job_bidding(intent_id: UUID, me: Me) -> dict:
    """Ilanin sahibine teklif durumu; kazanan belliyse adi ve konusmasi (yalniz sahibine)."""
    async with owner_tx(me.owner_id) as conn:
        cur = await conn.execute("SELECT constraints FROM core.intents WHERE id = %s AND owner_id = %s", (intent_id, me.owner_id))
        r = await cur.fetchone()
        v = await bidding.for_job(conn, r) if r else None
    if v is None or not v["own"]:
        raise HTTPException(404, "Bu işte teklif toplanmıyor.")
    return bidding.with_talk(v)


@router.post("/v1/jobs/{intent_id}/order")
async def job_order_setup(intent_id: UUID, body: sellers.OrderSetupIn, me: Me) -> dict:
    """Urun ilanindan siparis (13.16 d): ac, kapat, adet, teslim sekli ve kosullar. Yayindaki ilan hemen degisir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"order": await sellers.setup_save(conn, me.owner_id, intent_id, body)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/pay")
async def job_pay_view(intent_id: UUID, me: Me) -> dict:
    """Ilan ucretini odeme ekrani (076): yayinlanacak onizleme, ucret, bekleyen havale, son fatura bilgisi."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pay_view(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/pay")
async def job_pay(intent_id: UUID, body: credit.PayIn, me: Me, request: Request) -> dict:
    """Paket almadan yalniz bu isin ucretini ode; odeme gelince ilan yayina girer. `method` yoksa ozet ve odeme sekilleri
    (/v1/credit/topup ile ayni yanit). Kredi, ucret ve yayin yalniz odeme dogrulaninca yazilir."""
    await ratelimit.check("topup" if body.method else "topup_preview", str(me.owner_id), 6 if body.method else 12)

    async def prepare(conn):
        return await prepare_payment(conn, me.owner_id, intent_id, accept_terms=body.accept_visibility,
                                     expected_kurus=body.amount_kurus)
    try:
        return await credit.topup_start(me.owner_id, body, ratelimit.client_ip(request), prepare)
    except FlowError as e:
        raise _flow_error(e) from e


class InterestIn(_In):
    phone: Annotated[str, Field(min_length=7, max_length=24)] | None = None      # 147: gerekmez, cevap sitedeki konusmadan gelir
    note: Annotated[str, Field(max_length=280)] = ""
    intent_id: UUID | None = None
    consent: Literal[True]


@router.post("/v1/listings/{listing_id}/interest")
async def interest(listing_id: UUID, body: InterestIn, me: Me) -> dict:
    """Ilgileniyorum: kayit sahibine haber gider, iki taraf sitede yazisir; numara istenmez, yazilsa da gosterilmez (147)."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        phone = normalize_tr_mobile(body.phone) if body.phone else None
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await express_interest(conn, me.owner_id, listing_id, phone_e164=phone, note=body.note,
                                          intent_id=body.intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


class PlaceBidIn(_In):
    amount: int = Field(ge=1, le=bidding.MAX_TRY)
    name: Annotated[str, Field(min_length=2, max_length=60)]
    phone: Annotated[str, Field(min_length=7, max_length=24)]
    note: Annotated[str, Field(max_length=300)] | None = None
    fee_kurus: int | None = Field(default=None, ge=1)      # gorup onayladigi teklif ucreti (144)
    consent: Literal[True]


class BidStepIn(_In):
    step: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,29}$")]
    decision: Literal["confirm", "decline"]


@router.get("/v1/listings/{listing_id}/bids")
async def listing_bids(listing_id: UUID, request: Request) -> dict:
    """Sureli ilanin durumu (oturum gerekmez): en yuksek teklif, kalan sure; bakan teklif verdiyse kendi yeri."""
    await ratelimit.check("bids_view", ratelimit.client_ip(request), 60)
    p = await _viewer(request)
    try:
        async with owner_tx(p.owner_id) if p else anon_tx() as conn:
            return await bidding.public(conn, listing_id, p.owner_id if p else None)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/listings/{listing_id}/bids/all")
async def listing_bids_all(listing_id: UUID, request: Request) -> dict:
    """Teklifler tek tek: tutar ve zaman; ilan sahibine ayrica teklif verenin sirasi ve tamamladigi is sayisi. Ad ve numara yoktur."""
    await ratelimit.check("bids_view", ratelimit.client_ip(request), 60)
    p = await _viewer(request)
    try:
        async with owner_tx(p.owner_id) if p else anon_tx() as conn:
            return {"bids": await bidding.rows(conn, listing_id)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/listings/{listing_id}/bids")
async def listing_bid(listing_id: UUID, body: PlaceBidIn, me: Me) -> dict:
    """Teklif ver: numarasi dogrulanmis kisi, kosullari onaylayarak. Geri cekilmez; adi ve numarasi yalniz kazanirsa saticiya gider."""
    await ratelimit.check("bid", str(me.owner_id), 12)
    try:
        phone = normalize_tr_mobile(body.phone)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await bidding.place(conn, me.owner_id, verified=me.verified, listing_id=listing_id, amount=body.amount,
                                       name=body.name, phone_e164=phone, note=body.note, fee_kurus=body.fee_kurus)
    except FlowError as e:
        raise _flow_error(e) from e


class BidTalkedIn(BaseModel):
    called: bool = True      # False: kazanan "beni aramadi" diyor


class BidDepositIn(BaseModel):
    on: bool
    expected_kurus: int | None = Field(default=None, ge=1)      # kisi basi
    places: int | None = Field(default=None, ge=1, le=100)


@router.post("/v1/listings/{listing_id}/bids/deposit")
async def listing_bid_deposit(listing_id: UUID, body: BidDepositIn, me: Me) -> dict:
    """Ilan sahibi: guvenceli ilan. Kredisinden depozito ayirir ya da ilk teklif gelmeden vazgecer (144)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await bidding.deposit_set(conn, me.owner_id, listing_id, body.on, body.expected_kurus, body.places, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/listings/{listing_id}/bids/talked")
async def listing_bid_talked(listing_id: UUID, body: BidTalkedIn, me: Me) -> dict:
    """Ilan sahibi ya da kazanan: gorustuk. Sure bitince 3 gun icinde denmezse is cevapsizliktan kapanir (144)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await bidding.talked(conn, me.owner_id, listing_id, body.called)
    except FlowError as e:
        raise _flow_error(e) from e


class BidNextIn(BaseModel):
    on: bool = True          # False: sormayi birak


class BidOfferIn(BaseModel):
    yes: bool


@router.post("/v1/listings/{listing_id}/bids/next")
async def listing_bid_next(listing_id: UUID, body: BidNextIn, me: Me) -> dict:
    """Ilan sahibi: kazananla olmadi, siradaki en iyi teklifin sahibine sor (145)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await bidding.next_ask(conn, me.owner_id, listing_id, body.on, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/listings/{listing_id}/bids/offer")
async def listing_bid_offer(listing_id: UUID, body: BidOfferIn, me: Me) -> dict:
    """Sirasi gelen teklif sahibi: kabul ya da istemiyorum (145)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await bidding.offer_answer(conn, me.owner_id, listing_id, body.yes, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/listings/{listing_id}/bids/step")
async def listing_bid_step(listing_id: UUID, body: BidStepIn, me: Me) -> dict:
    """Kazanan: teslim aldigini onaylar ya da (onaylamadan once) vazgecer."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await bidding.confirm(conn, me.owner_id, verified=me.verified, listing_id=listing_id, step=body.step, decision=body.decision)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/listings/{listing_id}/ask")
async def listing_ask(listing_id: UUID, body: org_agent_page.AskIn, request: Request) -> dict:
    """Kurumun vekiline sor (048): oturum gerekmez. Vekil yalniz sayfada yayimli bilgiyle,
    kuralla cevaplar (model yok); soru saklanmaz, kayda konu ve sonuc gecer."""
    await ratelimit.check("ask", ratelimit.client_ip(request), get_settings().rate_link_per_min)   # sayfa gorme sayacindan ayri
    async with anon_tx() as conn:
        x = await public_listing(conn, listing_id)
        ag = await org_agent_page.page_agent(conn, listing_id) if x and x.get("business") else None
        if ag is None:
            raise HTTPException(404, "Bu sayfada vekil yok.")
        a = org_agent_page.answer(org_agent_page.public_facts(x), topic=body.topic, question=body.question,
                                  risks=ag["risks"] or {}, signals=ag["signals"] or {})
        cur = await conn.execute("SELECT core.agent_page_log(%s, %s, %s, %s) AS ok",
                                 (listing_id, a["topic"], a["outcome"], org_agent_page.DAILY_CAP))
        if not (await cur.fetchone())["ok"]:
            raise HTTPException(429, "Vekil bugün çok soru cevapladı. Sayfadaki yollarla işletmeye ulaşabilirsiniz.")
    return {"agent": ag["name"], "text": a["text"], "next": a["next"], "outcome": a["outcome"]}


@router.post("/v1/jobs/{intent_id}/close")
async def job_close(intent_id: UUID, me: Me) -> dict:
    """Isi kapatir; acik teklif baglantilari gecersiz olur. Kayitlar silinmez."""
    try:
        async with owner_tx(me.owner_id) as conn:
            await close_job(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"ok": True}


@router.post("/v1/jobs/{intent_id}/erase")
async def job_erase(intent_id: UUID, me: Me) -> dict:
    """Isin sohbetini siler; is ve kayitlari (ilan, teklif, randevu, belge) durur ve is surer (085). Henuz is dogmamis
    taslak sohbetiyle birlikte silinir (kept: false). Anonim ornek veri setine alinabilir."""
    from app import privacy

    try:
        async with owner_tx(me.owner_id) as conn:
            r = await privacy.erase_talk(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"ok": True, "events": r["events"], "kept": r["kept"]}


@router.post("/v1/jobs/{intent_id}/erase-record")
async def job_erase_record(intent_id: UUID, me: Me) -> dict:
    """Kapanmis isin kaydini siler (034): baslik, cevaplar, teklifler. Acik iste 409. Randevu, siparis, belge ve
    defter kendi kaydidir, silinmez."""
    from app import privacy

    try:
        async with owner_tx(me.owner_id) as conn:
            r = await privacy.erase_record(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"ok": True, "events": r["events"]}


@router.post("/v1/jobs/{intent_id}/next")
async def job_next(intent_id: UUID, me: Me) -> dict:
    """Karti olmayan (coklu mesajdan dogan) ya da karti bayatlamis is icin bekleyen karti (yeniden) kurar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            cur = await conn.execute(
                "SELECT * FROM core.intents WHERE id = %s AND owner_id = %s FOR UPDATE", (intent_id, me.owner_id))
            intent = await cur.fetchone()
            if not intent:
                raise FlowError("iş bulunamadı", 404)
            r = await renew_card(conn, me.owner_id, me.role_edge_id, intent)
    except FlowError as e:
        raise _flow_error(e) from e
    except BudgetExceeded as e:
        raise HTTPException(429, str(e)) from e
    return {"card": _card(r.card), "reply": r.reply, "screen": r.screen}


class ConsentIn(_In):
    category: Literal["health", "council", "association"]
    role: str = Field(min_length=1, max_length=40)  # onerilen rol adi (dinamik)
    text: str = Field(min_length=1, max_length=280)
    consent: Literal[True]  # acik riza (KVKK md.6, KVKK md.10)


@router.post("/v1/consents")
async def consent(body: ConsentIn, me: Me) -> dict:
    """Hassas parca icin acik riza (KVKK md.6): is olarak kaydedilir. Yapay zekaya yalniz aktarim
    dayanagi varsa gider (KVKK md.6 ve 9, N3_LLM_TRANSFER_BASIS); yoksa yerel kartlarla ilerler."""
    async with owner_tx(me.owner_id) as conn:
        return await consent_and_create(conn, me.owner_id, me.role_edge_id, category=body.category,
                                        role=body.role, text=body.text)


class RoleIn(_In):
    accept: bool


@router.get("/v1/roles/{key}")
async def role_detail(key: str, me: Me) -> dict:
    """Secili rolun ayrintilari (sag paneldeki Rol sekmesi). Yalniz kisinin kendi rolu; yazmaz (L0)."""
    from app.agent.panel import role

    async with owner_tx(me.owner_id) as conn:
        r = await role(conn, me.owner_id, key)
    if r is None:
        raise HTTPException(404, "rol bulunamadı")
    return {"role": r}


@router.post("/v1/roles/{key}")
async def role_decide(key: str, body: RoleIn, me: Me) -> dict:
    """Rol onerisi: 'Bu rol benim' (accept) veya 'Degil' (ret: o roldeki acik isler kapanir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            await set_role(conn, me.owner_id, key, body.accept)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return {"ok": True}


@router.post("/v1/roles/{key}/page")
async def role_page(key: str, me: Me) -> dict:
    """Rolun sayfasi ("Sayfam"): varsa onu, yoksa yenisini acar; arayuz /is/<intent_id> sayfasina gider."""
    try:
        async with owner_tx(me.owner_id) as conn:
            iid = await booking.page_for_role(conn, me.owner_id, key, me.role_edge_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"intent_id": str(iid)}


@router.get("/v1/roles/{key}/occupations")
async def role_occupations(key: str, me: Me, sector: str | None = None) -> dict:
    """Rolun meslek kolu secenekleri: rol adindan oneriler ve sektorler; ?sector= ile o sektorun meslek kollari.
    Model cagrisi yok; yalniz resmi sozluk (027, 037)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await occupation_choices(conn, me.owner_id, key, sector)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


class OccupationIn(_In):
    occupation: str | None = Field(default=None, max_length=40)


@router.post("/v1/roles/{key}/occupation")
async def role_occupation(key: str, body: OccupationIn, me: Me) -> dict:
    """Rolun meslek kolunu kullanici secer ya da kaldirir (occupation: null)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await set_occupation(conn, me.owner_id, key, body.occupation)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@router.get("/v1/roles/{key}/qualifications")
async def role_qualifications(key: str, me: Me, sector: str | None = Query(default=None, max_length=80)) -> dict:
    """Rolun resmi belge (MYK yeterlilikleri gibi) secenekleri: rol adindan oneriler ve sektorler; ?sector= o
    sektorun belgeleri. Model cagrisi yok; yalniz resmi sozluk (049, 050)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await qualification_choices(conn, me.owner_id, key, sector)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


class QualificationsIn(_In):
    keys: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=10)


@router.post("/v1/roles/{key}/qualifications")
async def role_set_qualifications(key: str, body: QualificationsIn, me: Me) -> dict:
    """Rolun belgelerini kullanici secer (beyan); bos liste hepsini kaldirir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await set_qualifications(conn, me.owner_id, key, body.keys)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


# --- Kurumlarim: tuzel kisilik ve "X adina calis" (039) --------------------------
def _org_cookie(response: Response, org_id: str | None) -> None:
    s = get_settings()
    if org_id is None:
        response.delete_cookie(orgs.COOKIE, path="/")
    else:
        response.set_cookie(orgs.COOKIE, org_id, httponly=True, secure=s.cookie_secure, samesite="lax",
                            max_age=30 * 86400, path="/")


@router.get("/v1/orgs")
async def orgs_list(request: Request, me: Me) -> dict:
    """Kurumlarim (kisi kendi adina): uyesi oldugum kurumlar, kurulabilecek turler ve su an adina calistigim."""
    async with owner_tx(me.owner_id) as conn:
        mine = await orgs.mine(conn)
        types = await orgs.types(conn)
    raw = request.cookies.get(orgs.COOKIE)
    acting = next((o["id"] for o in mine if o["id"] == raw and o["act_as"]), None)
    return {"orgs": mine, "types": types, "acting": acting}


@router.post("/v1/orgs")
async def orgs_create(body: orgs.OrgIn, me: Me) -> dict:
    """Kurum kur (isletme, kooperatif, dernek ...). Kuran sahip olur; kurum turu onay istiyorsa bekler."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.create(conn, body, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/orgs/{org_id}/act")
async def orgs_act(org_id: UUID, response: Response, me: Me) -> dict:
    """"X adina calis": bundan sonraki istekler kurumun kapsaminda (yetki her istekte yeniden denetlenir)."""
    a = await act_as(me, org_id)
    if a is None:
        raise HTTPException(403, "Bu kurum adına çalışma yetkin yok.")
    _org_cookie(response, str(org_id))
    return {"ok": True, "org": a.org}


@router.post("/v1/orgs/self")
async def orgs_self(response: Response, me: Me) -> dict:
    """Kendi hesabima don."""
    _org_cookie(response, None)
    return {"ok": True}


@router.post("/v1/orgs/{org_id}/leave")
async def orgs_leave(org_id: UUID, request: Request, response: Response, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            r = await orgs.leave(conn, org_id)
    except FlowError as e:
        raise _flow_error(e) from e
    if request.cookies.get(orgs.COOKIE) == str(org_id):
        _org_cookie(response, None)
    return r


class AdoptIn(_In):
    role: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]


@router.get("/v1/orgs/{org_id}/adopt")
async def orgs_adopt_preview(org_id: UUID, role: str, me: Me) -> dict:
    """Isletmemi kuruma tasi: on izleme (neler tasinacak, engel var mi). Hicbir sey yazmaz."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.adopt(conn, org_id, role, apply=False)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/orgs/{org_id}/adopt")
async def orgs_adopt(org_id: UUID, body: AdoptIn, me: Me) -> dict:
    """Isletmemi kuruma tasi (yalniz sahip; tek seferlik, geri alinmaz)."""
    _phone_ok = me.verified or get_settings().dev_allow_unverified_l2
    if not _phone_ok:
        raise HTTPException(403, "Önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    try:
        async with owner_tx(me.owner_id) as conn:
            r = await orgs.adopt(conn, org_id, body.role, apply=True)
    except FlowError as e:
        raise _flow_error(e) from e
    if r.get("blocked"):
        raise HTTPException(409, r["blocked_text"])
    return r


@router.get("/v1/orgs/{org_id}/badges")
async def orgs_badges(org_id: UUID, me: Me) -> dict:
    """Kurumun dogrulama rozetleri: turune acik olanlar ve her birinin son istegi (yonetme yetkili uye)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.badges(conn, org_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/orgs/{org_id}/badges")
async def orgs_badge_claim(org_id: UUID, body: orgs.BadgeIn, me: Me) -> dict:
    """Dogrulama istegi: sicil numarasi (yonetici inceler) ya da alan adi (siteye konacak satir doner)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.badge_claim(conn, org_id, body, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/orgs/{org_id}/badges/{badge_id}/check")
async def orgs_badge_check(org_id: UUID, badge_id: UUID, me: Me) -> dict:
    """Alan adi: sitedeki dogrulama dosyasina simdi bak (dakikada en cok 5)."""
    await ratelimit.check("badge_check", str(me.owner_id), 5)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.badge_check(conn, org_id, badge_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/orgs/{org_id}/badges/{badge_id}")
async def orgs_badge_withdraw(org_id: UUID, badge_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.badge_withdraw(conn, org_id, badge_id)
    except FlowError as e:
        raise _flow_error(e) from e


class OrgJoinIn(_In):
    token: Annotated[str, Field(min_length=20, max_length=64)]


class DealerJoinIn(_In):
    token: Annotated[str, Field(min_length=20, max_length=64)]
    org_id: UUID | None = None


@router.post("/v1/orgs/dealer-invites/peek")
async def orgs_dealer_peek(body: DealerJoinIn, me: Me) -> dict:
    """Bayi daveti: hangi marka ve hangi kurumlarimla kabul edebilirim."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.dealer_peek(conn, body.token)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/orgs/dealer-invites/accept")
async def orgs_dealer_accept(body: DealerJoinIn, me: Me) -> dict:
    if body.org_id is None:
        raise HTTPException(422, "Hangi kurumunla bayi olacağını seç.")
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.dealer_accept(conn, body.token, body.org_id, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/orgs/invites/peek")
async def orgs_invite_peek(body: OrgJoinIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.peek(conn, body.token)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/orgs/invites/accept")
async def orgs_invite_accept(body: OrgJoinIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.accept(conn, body.token, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


def _acting(me: Principal) -> None:
    if me.org is None:
        raise HTTPException(409, "Bu işlem için kurum adına çalışıyor olmalısın.")


@router.get("/v1/org")
async def org_view(me: Me) -> dict:
    """Adina calistigim kurum: bilgi, uyeler ve davet edebilecegim roller."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            members = await orgs.members(conn)
            roles = await orgs.roles(conn)
    except FlowError as e:
        raise _flow_error(e) from e
    rank = me.org.get("rank", 0)
    invitable = [r for r in roles if me.org.get("manage") and r["rank"] <= rank
                 and (r["key"] != "sahip" or me.org.get("role") == "sahip")]
    for m in members:
        m["can_revoke"] = bool(me.org.get("manage")) and not m["me"] and m["rank"] <= rank \
            and (m["role"] != "sahip" or me.org.get("role") == "sahip")
    return {"org": me.org, "members": members, "roles": invitable}


@router.post("/v1/org/members")
async def org_invite(body: orgs.OrgInviteIn, me: Me) -> dict:
    """Kurum adina: kisi davet et (tek kullanimlik baglanti, 7 gun). Baglantiyi davet eden kendisi paylasir."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.invite(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/org/members/{member_id}")
async def org_revoke(member_id: UUID, me: Me) -> dict:
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.revoke(conn, member_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/org/branches")
async def org_branches(me: Me) -> dict:
    """Kurum adina: subeler, her subenin sayfalari ve subesiz sayfalar."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return {**await orgs.branches(conn), "manage": bool(me.org.get("manage"))}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/org/branches")
async def org_branch_create(body: orgs.BranchIn, me: Me) -> dict:
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.branch_save(conn, None, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.put("/v1/org/branches/{branch_id}")
async def org_branch_update(branch_id: UUID, body: orgs.BranchIn, me: Me) -> dict:
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.branch_save(conn, branch_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/org/branches/{branch_id}")
async def org_branch_archive(branch_id: UUID, me: Me) -> dict:
    """Subeyi kapat: sayfalari subesiz kalir, kayit silinmez."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.branch_archive(conn, branch_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/org/pages/{listing_id}/branch")
async def org_page_branch(listing_id: UUID, body: orgs.BranchAssignIn, me: Me) -> dict:
    """Sayfayi subeye bagla ya da subeden cikar (branch_id: null)."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.branch_assign(conn, listing_id, body.branch_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/org/links")
async def org_links(me: Me) -> dict:
    """Kurum adina: bayilerim (marka olarak), markalarim (bayi olarak) ve bayilere acik katalog."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return {**await orgs.links(conn, me.owner_id), "manage": bool(me.org.get("manage"))}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/org/dealers")
async def org_dealer_invite(body: orgs.DealerInviteIn, me: Me) -> dict:
    """Marka: bayi daveti (tek kullanimlik baglanti, 14 gun). Baglantiyi marka kendisi paylasir."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.dealer_invite(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/org/links/{link_id}/share")
async def org_link_share(link_id: UUID, body: orgs.LinkShareIn, me: Me) -> dict:
    """Bayi: markanin gorecegi (satis ozeti) izni."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.link_share(conn, link_id, body.sales)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/org/links/{link_id}")
async def org_link_end(link_id: UUID, me: Me) -> dict:
    """Bagi bitir (iki taraf da) ya da acik daveti geri al (marka)."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.link_end(conn, link_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/org/links/{link_id}/catalog")
async def org_link_catalog(link_id: UUID, me: Me) -> dict:
    """Bayi: markanin katalogu (urun ve markanin onerdigi fiyat)."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.catalog(conn, link_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.put("/v1/org/dealer-catalog")
async def org_dealer_catalog(body: orgs.CatalogIn, me: Me) -> dict:
    """Marka: bayilere acilan katalog sayfasi (null: kapat)."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orgs.catalog_set(conn, body.listing_id)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Kurumun AI vekili (046): taslak ve oneri hazirlar; gonderen ve onaylayan uyedir --------------
@router.get("/v1/org/agent")
async def org_agent_view(me: Me) -> dict:
    """Kurum adina: vekil, acik isleri, yetki gecmisi ve son kullanimlar."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return {**await org_agent.view(conn, me.owner_id, org_name=me.org.get("name") or "Kurum"),
                    "manage": bool(me.org.get("manage"))}
    except FlowError as e:
        raise _flow_error(e) from e


@router.put("/v1/org/agent")
async def org_agent_save(body: org_agent.AgentIn, me: Me) -> dict:
    """Vekili kur ya da yetkisini degistir (yeni yetki belgesi surumu). Yalniz yonetme yetkili uye."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await org_agent.save(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/org/agent/inbox")
async def org_agent_inbox(me: Me) -> dict:
    """Gelenler: vekilin her kayit icin onerisi ve taslagi."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await org_agent.inbox(conn, me.owner_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/org/agent/drafts/{draft_id}")
async def org_agent_use(draft_id: UUID, body: org_agent.DraftUseIn, me: Me) -> dict:
    """Uyenin dokunusu: onayla / reddet (L3) / WhatsApp'tan gonder / kapat. Kim yaptigi kayda gecer."""
    _acting(me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await org_agent.use(conn, me.owner_id, draft_id, body, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Panel (kullanicinin kendi verisi) -----------------------------------------
@router.get("/v1/me")
async def me_panel(me: Me) -> dict:
    """Kullanici paneli: seviye, roller, is sayilari, hatirlananlar, bugunku model kullanimi (L0)."""
    async with owner_tx(me.owner_id) as conn:
        return await panel(conn, me.owner_id, me.role_edge_id, me.verified, org=me.org)


@router.get("/v1/me/tools")
async def me_tools(me: Me) -> dict:
    """Sol kenardaki Araclar: yalniz verisi olan isletme araclari, adres ve bekleyen sayisiyla (L0).
    Kurum adina calisirken kurumun araclari (owner_id kurumdur)."""
    from app.agent.panel import more, tools

    async with owner_tx(me.owner_id) as conn:
        ready = await tools(conn, me.owner_id)
        return {"tools": ready, "more": await more(conn, me.owner_id, ready)}      # more: henuz kullanilmayan araclar


class MemoryIn(_In):
    accept: bool


@router.post("/v1/me/memories/{memory_id}")
async def me_memory_decide(memory_id: UUID, body: MemoryIn, me: Me) -> dict:
    """Hafiza onerisi: "Doğru, hatırla" (accept) ya da "Hayır" (bir daha onerilmez)."""
    async with owner_tx(me.owner_id) as conn:
        if not await decide_memory(conn, me.owner_id, memory_id, body.accept):
            raise HTTPException(404, "kayıt bulunamadı")
    return {"ok": True}


@router.delete("/v1/me/memories/{memory_id}")
async def me_forget(memory_id: UUID, me: Me) -> dict:
    """Kullanici istedigi hafizayi siler (KVKK md.11)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            await forget(conn, me.owner_id, memory_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"ok": True}


@router.post("/v1/me/chats/erase")
async def me_chats_erase(me: Me) -> dict:
    """Tum sohbet gecmisi: ise baglanmamis sohbet ve islerin sohbetleri silinir (KVKK md.11). Isler, ilanlar,
    teklifler ve oteki kayitlar durur (085)."""
    from app import privacy

    try:
        async with owner_tx(me.owner_id) as conn:
            return await privacy.erase_all(conn, me.owner_id)
    except FlowError as e:
        raise _flow_error(e) from e


class DatasetIn(_In):
    contribute: bool


@router.post("/v1/me/dataset")
async def me_dataset(body: DatasetIn, me: Me) -> dict:
    """Sohbetlerin ve is sonuclarinin kisisel bilgisiz kopyasi ogrenmeye katilsin mi (varsayilan: evet)."""
    from app import privacy

    async with owner_tx(me.owner_id) as conn:
        await privacy.set_contribution(conn, me.owner_id, body.contribute)
    return {"ok": True, "contribute": body.contribute}


# --- Randevu sayfasi (isletme) ve randevu istekleri (musteri) -----------------
@router.get("/v1/jobs/{intent_id}/booking")
async def booking_get(intent_id: UUID, me: Me) -> dict:
    """Isletmenin randevu sayfasi: kurulum formu (kayitli ya da on-dolu), yayin durumu, gelen istekler."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.owner_view(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


class BookingSetupIn(_In):
    setup: dict
    publish: bool = False
    accept_terms: bool = False
    # yayindaki sayfada: degisiklik taslaga yazilir, canli sayfa "Yayina al"a kadar degismez
    draft: bool = False
    # ekranda gorulup onaylanan ucretler: {fiyat kalemi: kurus} (082)
    fees: Annotated[dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")], Annotated[int, Field(gt=0, le=100_000_000)]],
                    Field(max_length=4)] = {}


def _setup_or_422(raw: dict) -> booking.Setup:
    try:
        return booking.Setup.model_validate(raw)
    except ValueError as e:
        errs = getattr(e, "errors", list)()
        msg = "; ".join(dict.fromkeys(booking.setup_error(x, raw) for x in errs[:3])) or str(e)
        raise HTTPException(422, msg) from e


@router.post("/v1/jobs/{intent_id}/booking")
async def booking_save(intent_id: UUID, body: BookingSetupIn, me: Me) -> dict:
    setup = _setup_or_422(body.setup)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.save(conn, me.owner_id, intent_id, setup, publish=body.publish,
                                      accept_terms=body.accept_terms, draft=body.draft, expected=body.fees)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/booking/fees")
async def booking_fees(intent_id: UUID, me: Me, type: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{1,63}$")] = None) -> dict:
    """Yayin adimindaki ucretler (sayfa ve randevu formu), formda secili ture gore."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.quote_fees(conn, me.owner_id, intent_id, type)
    except FlowError as e:
        raise _flow_error(e) from e


class OpenFormIn(_In):
    expected_kurus: int | None = Field(default=None, gt=0, le=100_000_000)


@router.post("/v1/jobs/{intent_id}/booking/form")
async def booking_open_form(intent_id: UUID, body: OpenFormIn, me: Me) -> dict:
    """Yayindaki sayfanin randevu formunu acar; ucreti varsa krediden duser (082)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.open_form(conn, me.owner_id, intent_id, body.expected_kurus)
    except FlowError as e:
        raise _flow_error(e) from e


class RenewIn(OpenFormIn):
    accept_terms: bool = False      # biten sayfa yeni sartlarla acilir


@router.post("/v1/jobs/{intent_id}/booking/renew")
async def booking_renew(intent_id: UUID, body: RenewIn, me: Me) -> dict:
    """Sayfanin yayin suresini uzatir; suresi bittiyse ayni adreste yeniden acar (084)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.renew(conn, me.owner_id, intent_id, body.expected_kurus, accept_terms=body.accept_terms)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/booking/discard")
async def booking_discard(intent_id: UUID, me: Me) -> dict:
    """Yayindaki sayfanin bekleyen taslagini atar (canli sayfa zaten degismemisti)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.discard(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


class BookingPreviewIn(_In):
    setup: dict


@router.post("/v1/jobs/{intent_id}/booking/preview")
async def booking_preview(intent_id: UUID, body: BookingPreviewIn, me: Me) -> dict:
    """Musterinin gorecegi sayfa, formdaki (kaydedilmemis) haliyle. Hicbir sey yazilmaz."""
    setup = _setup_or_422(body.setup)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.preview(conn, me.owner_id, intent_id, setup)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/booking/image")
async def booking_image(intent_id: UUID, request: Request, me: Me, kind: Literal[images.KINDS]) -> dict:  # type: ignore[valid-type]
    """Sayfa gorseli yukler (086). Govde JPEG'in kendisidir; tarayici kirpip kucultur, cekirdek yapisini denetler ve ust
    verisini atar. Kaydedilip yayina girene kadar yalniz sahibi gorur."""
    data = await _jpeg_body(request, me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.add_image(conn, intent_id, kind, data)
    except FlowError as e:
        raise _flow_error(e) from e


async def _jpeg_body(request: Request, me: Principal) -> bytes:
    """Yuklenen gorselin govdesi: tur ve boy siniri, hiz siniri. Yapisi app/images.py'de denetlenir."""
    await ratelimit.check("image", str(me.owner_id), get_settings().rate_image_per_min)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "image/jpeg":
        raise HTTPException(415, images.BAD)
    data = bytearray()
    async for part in request.stream():   # boyu bildirilmemis govde de sinirda kesilir
        data += part
        if len(data) > images.MAX_BYTES:
            raise HTTPException(413, "Görsel çok büyük.")
    return bytes(data)


@router.get("/v1/jobs/{intent_id}/photos")
async def job_photos(intent_id: UUID, me: Me) -> dict:
    """Ilanin ya da talebin resimleri (093): kimlikleri sirasiyla, ilki kapak."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await photos.view(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/photos")
async def job_photo_add(intent_id: UUID, request: Request, me: Me) -> dict:
    """Ise bir resim ekler; govde JPEG'in kendisidir. Konum gibi ust veri saklanmadan atilir. Is yayindaysa ilanda
    hemen gorunur, degilse yalniz sahibi gorur."""
    data = await _jpeg_body(request, me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await photos.add(conn, me.owner_id, intent_id, data)
    except FlowError as e:
        raise _flow_error(e) from e


class PhotosIn(_In):
    ids: Annotated[list[UUID], Field(max_length=photos.MAX_PHOTOS)]


@router.put("/v1/jobs/{intent_id}/photos")
async def job_photos_set(intent_id: UUID, body: PhotosIn, me: Me) -> dict:
    """Resimlerin sirasi; listede olmayan silinir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await photos.arrange(conn, me.owner_id, intent_id, body.ids)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/gorsel/{name}.jpg", include_in_schema=False)
async def page_image(name: str, request: Request) -> Response:
    """Sayfa gorseli ve ilan resmi: yayindaki kayitta kullanilani herkes, digerini yalniz sahibi acar. Adres yalniz
    kimlik ya da <ne oldugu>-<kimlik>; ad degisince eski adres de acilir."""
    if (image_id := images.parse_name(name)) is None:
        raise HTTPException(404, "Görsel bulunamadı.")
    head = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"}
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT core.page_image(%s) AS body", (image_id,))
        body = (await cur.fetchone())["body"]
    if body is not None:   # bir saat: sayfa kaldirilinca gorsel de kisa surede kapanir
        return Response(bytes(body), media_type="image/jpeg", headers={**head, "Cache-Control": "public, max-age=3600"})
    if (viewer := await _viewer(request)) is not None:
        async with owner_tx(viewer.owner_id) as conn:
            cur = await conn.execute("SELECT body FROM core.page_images WHERE id = %s AND owner_id = %s", (image_id, viewer.owner_id))
            if row := await cur.fetchone():
                return Response(bytes(row["body"]), media_type="image/jpeg", headers={**head, "Cache-Control": "private, no-store"})
    raise HTTPException(404, "Görsel bulunamadı.")


@router.get("/sahne/{scene_id}.svg", include_in_schema=False)
async def scene_picture(scene_id: UUID, duran: bool = False) -> Response:
    """Ilan sahnesi (088): tur x islem cizimi; kisisel veri icermez, herkese acik. duran: hareketsiz hali."""
    async with anon_tx() as conn:
        body = await scenes.svg(conn, scene_id, moving=not duran)
    if body is None:
        raise HTTPException(404, "Görsel bulunamadı.")
    return Response(body, media_type="image/svg+xml", headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'",
        "Cache-Control": "public, max-age=3600"})   # bir saat: kapatilan sahne kisa surede kaybolur


class SeoSuggestIn(_In):
    setup: dict


@router.post("/v1/jobs/{intent_id}/booking/seo")
async def booking_seo(intent_id: UUID, body: SeoSuggestIn, me: Me) -> dict:
    """Arama basligi ve aciklamasi onerisi (formdaki kaydedilmemis sayfa uzerinden; hicbir sey yazilmaz)."""
    try:
        setup = booking.Setup.model_validate({**body.setup, "seo_title": None, "seo_description": None})
    except ValueError as e:
        raise HTTPException(422, "Önce sayfanın adını, türünü, sunduklarını ve konumunu doldur.") from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.seo_suggest(conn, me.owner_id, intent_id, setup)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/booking/intro")
async def booking_intro(intent_id: UUID, body: SeoSuggestIn, me: Me) -> dict:
    """Sayfanin tanitim yazisi onerisi (formdaki kaydedilmemis sayfa uzerinden; hicbir sey yazilmaz)."""
    await ratelimit.check("listing_text", str(me.owner_id), 12)
    try:
        setup = booking.Setup.model_validate({**body.setup, "intro": None, "seo_title": None, "seo_description": None})
    except ValueError as e:
        raise HTTPException(422, "Önce sayfanın adını, türünü, sunduklarını ve konumunu doldur.") from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.intro_suggest(conn, me.owner_id, intent_id, setup)
    except FlowError as e:
        raise _flow_error(e) from e


class ItemKindIn(_In):
    name: Annotated[str, Field(min_length=2, max_length=40)]


@router.post("/v1/jobs/{intent_id}/booking/kind")
async def booking_item_kind(intent_id: UUID, body: ItemKindIn, me: Me) -> dict:
    """Sayfadaki bir kalemin turu ve alanlari (045): katalogdan, yoksa model kurar. Hicbir kalem yazilmaz."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.item_kind(conn, me.owner_id, intent_id, body.name)
    except FlowError as e:
        raise _flow_error(e) from e


class PageTypeIn(_In):
    name: Annotated[str, Field(max_length=80)] = ""
    intro: Annotated[str, Field(max_length=300)] = ""
    own: Annotated[str, Field(max_length=40)] = ""     # isletmenin kendi yazdigi tur adi
    items: Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=30)] = []   # sayfada sunulanlar


@router.post("/v1/jobs/{intent_id}/booking/types")
async def booking_types(intent_id: UUID, body: PageTypeIn, me: Me) -> dict:
    """Sayfanin adina ve tanitimina gore isletme turu onerileri (katalogdan; uyan yoksa model tanimlar)."""
    await ratelimit.check("page_type", str(me.owner_id), get_settings().rate_chat_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.type_suggest(conn, me.owner_id, intent_id, body.name, body.intro, body.own,
                                              body.items)
    except FlowError as e:
        raise _flow_error(e) from e


class SearchIn(_In):
    on: bool


@router.post("/v1/jobs/{intent_id}/booking/search")
async def booking_search(intent_id: UUID, body: SearchIn, me: Me) -> dict:
    """Arama motorlarinda gorunsun mu (13.13): yayindaki sayfada tek dokunusla ac/kapat."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.set_search(conn, me.owner_id, intent_id, body.on)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/booking/off")
async def booking_off(intent_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.unpublish(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/booking/convert")
async def booking_convert(intent_id: UUID, me: Me) -> dict:
    """Talep olarak acilmis "randevu verecegim" isini randevu sayfasina cevirir (kullanici istegiyle)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            await booking.convert(conn, me.owner_id, intent_id)
            return {"ok": True}
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/listings/{listing_id}/slots")
async def booking_slots(listing_id: UUID, request: Request, services: str, day: str | None = None,
                        resource: str | None = None, extras: str = "", party: Annotated[int, Query(ge=1, le=booking.MAX_SEATS)] = 1) -> dict:
    """Musaitlik (oturum gerekmez): secilen hizmet(ler)in suresine gore gunler ve saatler. Kim aldi gorunmez."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    names = [x for x in (n.strip() for n in services.split("|")) if x][:5]
    try:
        d = date.fromisoformat(day) if day else None
    except ValueError as e:
        raise HTTPException(422, "tarih geçersiz") from e
    try:
        async with anon_tx() as conn:
            return await booking.availability(conn, listing_id, names, d, resource or None, extras=_names(extras), party=party)
    except FlowError as e:
        raise _flow_error(e) from e


def _names(v: str) -> list[str]:
    return [x for x in (n.strip() for n in v.split("|")) if x][:5]


@router.get("/v1/listings/{listing_id}/repeat")
async def booking_repeat(listing_id: UUID, request: Request, services: str, day: date, time: Annotated[str, Query(pattern=r"^\d{2}:\d{2}$")],
                         every: int, count: int, resource: str | None = None, extras: str = "",
                         party: Annotated[int, Query(ge=1, le=booking.MAX_SEATS)] = 1) -> dict:
    """Duzenli randevu: ayni saat sonraki haftalarda bos mu (oturum gerekmez)."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    try:
        async with anon_tx() as conn:
            return await booking.repeat_view(conn, listing_id, _names(services), day, time, every, count, resource=resource or None,
                                             extras=_names(extras), party=party)
    except FlowError as e:
        raise _flow_error(e) from e


class AnswerIn(_In):
    q: Annotated[str, Field(min_length=1, max_length=80)]
    a: Annotated[str, Field(max_length=120)]


class RepeatIn(_In):
    """Duzenli randevu: kac gunde bir, toplam kac randevu."""
    every: Literal[booking.REPEAT_EVERY]  # type: ignore[valid-type]
    count: Annotated[int, Field(ge=2, le=12)]


class BookIn(_In):
    services: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(min_length=1, max_length=5)]
    day: date
    time: Annotated[str, Field(pattern=r"^\d{2}:\d{2}$")]
    name: Annotated[str, Field(min_length=2, max_length=60)]
    phone: Annotated[str, Field(min_length=7, max_length=24)]
    note: Annotated[str, Field(max_length=280)] = ""
    intent_id: UUID | None = None
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None   # ekipten secilen; yoksa farketmez
    answers: Annotated[list[AnswerIn], Field(max_length=5)] = []   # isletmenin sorularinin cevaplari (104)
    party: Annotated[int, Field(ge=1, le=booking.MAX_SEATS)] = 1   # grup hizmetinde kac kisi (105)
    extras: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=5)] = []
    repeat: RepeatIn | None = None
    consent: Literal[True]


@router.post("/v1/listings/{listing_id}/book")
async def booking_request(listing_id: UUID, body: BookIn, me: Me) -> dict:
    """Randevu istegi: ad ve numara yalniz isletmeye gider; isletme onaylayana kadar saat tutulur."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        phone = normalize_tr_mobile(body.phone)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.request(conn, me.owner_id, verified=me.verified, listing_id=listing_id,
                                         services=body.services, day=body.day, hhmm=body.time, name=body.name,
                                         phone_e164=phone, note=body.note, intent_id=body.intent_id,
                                         resource=body.resource, answers=[a.model_dump() for a in body.answers],
                                         party=body.party, extras=body.extras, repeat=body.repeat.model_dump() if body.repeat else None)
    except FlowError as e:
        raise _flow_error(e) from e


class WaitIn(_In):
    services: Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(min_length=1, max_length=5)]
    day: date
    name: Annotated[str, Field(min_length=2, max_length=60)]
    phone: Annotated[str, Field(min_length=7, max_length=24)]
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None
    party: Annotated[int, Field(ge=1, le=booking.MAX_SEATS)] = 1
    consent: Literal[True]


@router.post("/v1/listings/{listing_id}/wait")
async def booking_wait(listing_id: UUID, body: WaitIn, me: Me) -> dict:
    """Dolu gune bekleme listesi: ad ve numara yalniz isletmeye gider."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        phone = normalize_tr_mobile(body.phone)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.join_wait(conn, me.owner_id, verified=me.verified, listing_id=listing_id, services=body.services, day=body.day,
                                           name=body.name, phone_e164=phone, resource=body.resource, party=body.party)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/waits/{wait_id}")
async def booking_wait_leave(wait_id: UUID, me: Me) -> dict:
    """Musteri siradan cikar ya da isletme listeden cikarir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.leave_wait(conn, me.owner_id, wait_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/listings/{listing_id}/rental")
async def rental_days(listing_id: UUID, request: Request, item: str) -> dict:
    """Kiralik bir sey icin bos gunler (oturum gerekmez). Kim kiraladi gorunmez."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    try:
        async with anon_tx() as conn:
            return await booking.rental_days(conn, listing_id, item.strip()[:40])
    except FlowError as e:
        raise _flow_error(e) from e


class RentIn(_In):
    item: Annotated[str, Field(min_length=1, max_length=40)]
    date_from: date
    date_to: date
    name: Annotated[str, Field(min_length=2, max_length=60)]
    phone: Annotated[str, Field(min_length=7, max_length=24)]
    note: Annotated[str, Field(max_length=280)] = ""
    intent_id: UUID | None = None
    consent: Literal[True]


@router.post("/v1/listings/{listing_id}/rent")
async def rental_request(listing_id: UUID, body: RentIn, me: Me) -> dict:
    """Kiralama istegi: ad ve numara yalniz isletmeye gider; isletme onaylayana kadar gunler tutulur."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        phone = normalize_tr_mobile(body.phone)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.rent(conn, me.owner_id, verified=me.verified, listing_id=listing_id,
                                      item=body.item, date_from=body.date_from, date_to=body.date_to,
                                      name=body.name, phone_e164=phone, note=body.note, intent_id=body.intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


class DecideIn(_In):
    accept: bool


@router.post("/v1/bookings/{booking_id}/decide")
async def booking_decide(booking_id: UUID, body: DecideIn, me: Me, series: bool = False) -> dict:
    """Isletme: randevuyu onayla (L3, kullanicinin acik dokunusu) ya da reddet. series: duzenli randevunun hepsi."""
    try:
        async with owner_tx(me.owner_id) as conn:
            if series:
                return await booking.decide_series(conn, me.owner_id, booking_id, accept=body.accept, verified=me.verified)
            return await booking.decide(conn, me.owner_id, booking_id, accept=body.accept, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/bookings/{booking_id}/cancel")
async def booking_cancel(booking_id: UUID, me: Me, series: bool = False) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            if series:
                return await booking.cancel_series(conn, me.owner_id, booking_id)
            return await booking.cancel(conn, me.owner_id, booking_id)
    except FlowError as e:
        raise _flow_error(e) from e


class DepositPaidIn(_In):
    paid: bool


@router.post("/v1/bookings/{booking_id}/deposit")
async def booking_deposit(booking_id: UUID, body: DepositPaidIn, me: Me) -> dict:
    """Isletme: kapora hesabima geldi (platform odemeyi gormez, isareti parayi alan koyar)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.deposit_paid(conn, me.owner_id, booking_id, body.paid)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Saat degistirme ve takvim (104) ---------------------------------------------
ResKey = Annotated[str | None, Query(pattern=r"^[a-z0-9_]{1,40}$")]


@router.get("/v1/bookings/{booking_id}/slots")
async def booking_move_slots(booking_id: UUID, me: Me, day: date | None = None, resource: ResKey = None) -> dict:
    """Musteri saatini degistirirken secebilecegi gunler ve saatler (kendi saati bos sayilir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.move_slots(conn, me.owner_id, booking_id, day, resource)
    except FlowError as e:
        raise _flow_error(e) from e


class MoveIn(_In):
    day: date
    time: Annotated[str, Field(pattern=r"^\d{2}:\d{2}$")]
    resource: Annotated[str | None, Field(pattern=r"^[a-z0-9_]{1,40}$")] = None


@router.post("/v1/bookings/{booking_id}/move")
async def booking_move(booking_id: UUID, body: MoveIn, me: Me) -> dict:
    """Isletme: saati hemen degistirir. Musteri: yeni saati ister; isletme onaylayana kadar eski randevusu durur."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await booking.move(conn, me.owner_id, booking_id, day=body.day, hhmm=body.time, resource=body.resource, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


ICS = "text/calendar; charset=utf-8"


@router.get("/v1/bookings/{booking_id}/takvim.ics")
async def booking_ics(booking_id: UUID, me: Me) -> Response:
    """Tek randevu, takvime eklemek icin (hatirlatmasiyla)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            _, text = await agenda.one(conn, me.owner_id, booking_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return Response(text, media_type=ICS, headers={"Content-Disposition": 'attachment; filename="randevu.ics"', "Cache-Control": "no-store"})


@router.get("/takvim/{token}.ics", include_in_schema=False)
async def calendar_feed(token: str, request: Request) -> Response:
    """Isletmenin takvim uygulamasinin okudugu adres (oturumsuz; anahtar adreste, numara hic yok)."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    text = None
    if re.fullmatch(r"[A-Za-z0-9_-]{40,60}", token):
        async with anon_tx() as conn:
            text = await agenda.feed(conn, token)
    if text is None:
        raise HTTPException(404, "Bu takvim bağlantısı kapatılmış.")
    return Response(text, media_type=ICS, headers={"Cache-Control": "private, max-age=600", "X-Robots-Tag": "noindex"})


@router.get("/v1/calendar")
async def calendar_view(me: Me, start: date, end: date, listing_id: UUID | None = None) -> dict:
    """Isletmenin randevu takvimi: araliktaki kayitlar, sayfanin saatleri ve ozet sayilar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await agenda.view(conn, me.owner_id, start, end, listing_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/calendar")
async def calendar_add(body: agenda.AddIn, me: Me) -> dict:
    """Isletme kendi takvimine elle randevu yazar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await agenda.add(conn, me.owner_id, body, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


class CalendarLinkIn(_In):
    listing_id: UUID
    on: bool = True
    names: bool = False   # musterinin adi da takvime gitsin mi (numara hicbir zaman gitmez)


@router.post("/v1/calendar/link")
async def calendar_link(body: CalendarLinkIn, me: Me) -> dict:
    """Google, Apple ya da Outlook takvimine baglanacak adres. Yenisi eskisini kapatir; adres bir kez gosterilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            if not body.on:
                return await agenda.link_off(conn, me.owner_id, body.listing_id)
            return await agenda.link_new(conn, me.owner_id, body.listing_id, names=body.names)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/bookings")
async def bookings_mine(me: Me) -> dict:
    async with owner_tx(me.owner_id) as conn:
        return {"bookings": await booking.my_bookings(conn, me.owner_id),
                "requests": await booking.business_bookings(conn, me.owner_id, None),
                "waits": await booking.waits(conn, me.owner_id),
                "orders": await orders.my_orders(conn, me.owner_id)}


# --- Isletme alani: uyelik ve izinler (016) -----------------------------------
@router.get("/v1/jobs/{intent_id}/team")
async def team_view(intent_id: UUID, me: Me) -> dict:
    """Sahip: sayfanin ekibi (uyeler, roller, izinler)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workspace.team(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/team")
async def team_invite(intent_id: UUID, body: workspace.MemberIn, me: Me) -> dict:
    """Sahip: davet baglantisi uretir (tek kullanimlik, 7 gun). Baglantiyi sahip kendisi paylasir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workspace.invite(conn, me.owner_id, intent_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.patch("/v1/members/{member_id}")
async def team_update(member_id: UUID, body: workspace.MemberIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workspace.update(conn, me.owner_id, member_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/members/{member_id}")
async def team_revoke(member_id: UUID, me: Me) -> dict:
    """Sahip cikarir ya da uye kendisi ayrilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workspace.revoke(conn, me.owner_id, member_id)
    except FlowError as e:
        raise _flow_error(e) from e


class JoinIn(_In):
    token: Annotated[str, Field(min_length=20, max_length=64)]


@router.post("/v1/invites/peek")
async def invite_peek(body: JoinIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workspace.peek(conn, body.token)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/invites/accept")
async def invite_accept(body: JoinIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workspace.accept(conn, me.owner_id, body.token, verified=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/memberships/{member_id}")
async def membership_view(member_id: UUID, me: Me) -> dict:
    """Uye: calistigi isletmenin izinli bolumleri."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workspace.member_view(conn, me.owner_id, member_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/memberships/{member_id}/bookings/{booking_id}/decide")
async def membership_decide(member_id: UUID, booking_id: UUID, body: DecideIn, me: Me) -> dict:
    """Uye (booking.write): randevuyu onayla ya da reddet. Kural sahibinkiyle ayni (core.decide_booking_as)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workspace.member_decide(conn, me.owner_id, member_id, booking_id, accept=body.accept)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Musteri defteri (018) ---------------------------------------------------
@router.get("/v1/customers")
async def customers_list(me: Me, q: Annotated[str | None, Query(max_length=40)] = None, due: bool = False) -> dict:
    async with owner_tx(me.owner_id) as conn:
        return {"customers": await crm.customers(conn, me.owner_id, q, due_only=due),
                "tag_suggestions": list(crm.TAG_SUGGESTIONS)}


@router.get("/v1/customers/{customer_id}")
async def customer_view(customer_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await crm.customer(conn, me.owner_id, customer_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.put("/v1/customers/{customer_id}")
async def customer_save(customer_id: UUID, body: crm.NoteIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await crm.save(conn, me.owner_id, customer_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/customers/{customer_id}")
async def customer_forget(customer_id: UUID, me: Me) -> dict:
    """KVKK: defterden cikar (not, etiket, takip silinir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await crm.forget(conn, me.owner_id, customer_id)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Izin ve calisma plani (019) ---------------------------------------------
@router.get("/v1/leaves")
async def leaves_view(me: Me, start: date | None = None) -> dict:
    """Sahip: sayfa basina haftalik plan, bekleyen istekler, yaklasan izinler."""
    async with owner_tx(me.owner_id) as conn:
        return await hrm.overview(conn, me.owner_id, start)


@router.post("/v1/leaves")
async def leave_add(body: hrm.LeaveIn, me: Me) -> dict:
    """Sahip: ekipten birine izin ya da isletmeye kapali gun (onayli; o gunler musteriye kapanir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await hrm.add(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/leaves/{leave_id}/decide")
async def leave_decide(leave_id: UUID, body: DecideIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await hrm.decide(conn, me.owner_id, leave_id, accept=body.accept)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/leaves/{leave_id}")
async def leave_cancel(leave_id: UUID, me: Me) -> dict:
    """Sahip ya da isteyen calisan geri ceker."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await hrm.cancel(conn, me.owner_id, leave_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/memberships/{member_id}/leaves")
async def membership_leave_request(member_id: UUID, body: hrm.RequestIn, me: Me) -> dict:
    """Calisan (ekipte bir kisiye bagli): izin ister; sahip ya da IK izinli uye onaylar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await hrm.member_request(conn, me.owner_id, member_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/memberships/{member_id}/leaves/{leave_id}/decide")
async def membership_leave_decide(member_id: UUID, leave_id: UUID, body: DecideIn, me: Me) -> dict:
    """Uye (hrm.write): izin istegini onaylar ya da reddeder (kendi istegini degil)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await hrm.member_decide(conn, me.owner_id, member_id, leave_id, accept=body.accept)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Stok ve tedarik (020) ---------------------------------------------------
@router.get("/v1/sponsored")
async def sponsored_view(me: Me) -> dict:
    """Sahip: sponsorlu yer gun fiyati (aciksa), yayindaki kayitlari, kredisi, sponsorluklari ve sayilari (066)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await sponsor.overview(conn, me.owner_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/sponsored")
async def sponsored_buy(body: sponsor.BuyIn, me: Me) -> dict:
    """Gun satin al (onayli harcama; gun fiyati ekranda gosterilenle ayni olmali, degistiyse 409)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await sponsor.buy(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


class SeenIn(_In):
    ids: Annotated[list[UUID], Field(min_length=1, max_length=sponsor.PER_LIST)]


@router.post("/v1/sponsored/seen")
async def sponsored_seen(body: SeenIn, me: Me) -> dict:
    """Ekrana gelen sponsorlu kayitlarin gosterimi sayilir (kisiye baglanmaz; sahibininki haric)."""
    async with owner_tx(me.owner_id) as conn:
        await sponsor.seen(conn, [str(i) for i in body.ids])
    return {"ok": True}


@router.post("/v1/sponsored/{sponsorship_id}/click")
async def sponsored_click(sponsorship_id: UUID, me: Me) -> dict:
    """Sponsorlu oneriye tiklama sayilir (kisiye baglanmaz); kaydin adresi doner."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await sponsor.click(conn, sponsorship_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/promos")
async def promos_view(me: Me) -> dict:
    """Sahip: kampanyalar (getirisiyle), fiyatli sayfalar ve kalemleri (063)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await promos.overview(conn, me.owner_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/promos")
async def promos_create(body: promos.PromoIn, me: Me) -> dict:
    """Kampanya ac: sayfa, yuzde ya da tutar, kalemler (bos: hepsi), sure."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await promos.create(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/promos/{promo_id}")
async def promos_set(promo_id: UUID, body: promos.PromoSetIn, me: Me) -> dict:
    """Kampanyayi duraklat, surdur ya da bitir (bitmis kampanya degismez)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await promos.set_state(conn, me.owner_id, promo_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/stock")
async def stock_view(me: Me) -> dict:
    """Sahip: kalemler, az kalanlar, son hareketler, tedarikciler."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.overview(conn, me.owner_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/stock/moves")
async def stock_move(body: stock.MoveIn, me: Me) -> dict:
    """Mal geldi, fire ya da sayim. Hareket yalniz eklenir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.move(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/stock/transfers")
async def stock_transfer(body: stock.TransferIn, me: Me) -> dict:
    """Yerler arasi transfer: kaynagin stogu hemen duser; hedef teslim alinca artar (060)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.transfer(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/stock/depots")
async def stock_depot_add(body: stock.DepotIn, me: Me) -> dict:
    """Depo ekle: musteriye gorunmeyen stok yeri (060)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.add_depot(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/stock/depots/{depot_id}/archive")
async def stock_depot_archive(depot_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.archive_depot(conn, me.owner_id, depot_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/stock/depots/{depot_id}/moves")
async def stock_depot_move(depot_id: UUID, body: stock.DepotMoveIn, me: Me) -> dict:
    """Depoda mal geldi, fire ya da sayim. Hareket yalniz eklenir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.depot_move(conn, me.owner_id, depot_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.put("/v1/stock/depots/{depot_id}/items")
async def stock_depot_item(depot_id: UUID, body: stock.DepotItemIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.set_depot_item(conn, me.owner_id, depot_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


class TransferCloseIn(_In):
    receive: bool   # true: teslim alindi; false: geri al (mal kaynaga doner)


@router.post("/v1/stock/transfers/{transfer_id}/close")
async def stock_transfer_close(transfer_id: UUID, body: TransferCloseIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.close_transfer(conn, me.owner_id, transfer_id, receive=body.receive)
    except FlowError as e:
        raise _flow_error(e) from e


@router.put("/v1/stock/items")
async def stock_item(body: stock.ItemIn, me: Me) -> dict:
    """Kalem ayari: az kalan siniri ve tedarikcisi."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.set_item(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/suppliers")
async def supplier_add(body: stock.SupplierIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.add_supplier(conn, me.owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/suppliers/{supplier_id}")
async def supplier_archive(supplier_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await stock.archive_supplier(conn, me.owner_id, supplier_id)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Gelir-gider defteri (022) -------------------------------------------------
# Sahip ve izinli uye ayni uclari kullanir: listing_id verilirse erisimi veritabani denetler (core.cash_access);
# verilmezse sahibin ilk isletme sayfasi.
async def _cash_listing(conn, owner_id: UUID, listing_id: UUID | None) -> UUID:
    return listing_id if listing_id is not None else (await cashbook.listing_for(conn, owner_id, None))["id"]


@router.get("/v1/cashbook")
async def cashbook_view(me: Me, listing_id: UUID | None = None, month: str | None = Query(None, max_length=7)) -> dict:
    """Sahip: aylik gelir, gider, net; kategoriler, kayitlar ve deftere yazilabilecek isler."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await cashbook.overview(conn, me.owner_id, listing_id, month)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/cashbook/entries")
async def cashbook_add(body: cashbook.EntryIn, me: Me) -> dict:
    """Elle kayit: tutar ve tarih isletmenin yazdigi. Kayit yalniz eklenir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await cashbook.add(conn, await _cash_listing(conn, me.owner_id, body.listing_id), body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/cashbook/record")
async def cashbook_record(body: cashbook.RecordIn, me: Me) -> dict:
    """Deftere yaz: teslim edilen siparis, gecmis randevu, mal gelisi. Tutari cekirdek isin kendisinden okur."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await cashbook.record(conn, await _cash_listing(conn, me.owner_id, body.listing_id), body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/cashbook/entries/{entry_id}/reverse")
async def cashbook_reverse(entry_id: UUID, me: Me) -> dict:
    """Duzeltme: ters kayit (kayit silinmez)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await cashbook.reverse(conn, entry_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/cashbook/export")
async def cashbook_export(me: Me, listing_id: UUID | None = None, month: str | None = Query(None, max_length=7)) -> Response:
    """Donem dokumu (CSV, noktali virgul ayracli): mali musavire verilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            body, name = await cashbook.export_csv(conn, await _cash_listing(conn, me.owner_id, listing_id), month)
    except FlowError as e:
        raise _flow_error(e) from e
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


# --- Hizmet kredisi (055) ------------------------------------------
# Genel bir "harca" ucu yoktur: harcama, kullanicinin onayladigi isin kendi ucunda credit.charge ile yapilir.
@router.get("/v1/credit")
async def credit_view(me: Me, paket: int | None = Query(None, ge=1, le=100_000_000)) -> dict:
    """Kredim: bakiye, partiler, paket haklari, acik blokajlar, hareketler, odemeler, tanitim yetkileri ve fiyatlar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit.overview(conn, paket)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/credit/statement")
async def credit_statement(me: Me, before: datetime | None = None, limit: int = Query(50, ge=1, le=200)) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"items": await credit.statement(conn, before, limit)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/credit/topup")
async def credit_topup(body: credit.TopupIn, me: Me, request: Request) -> dict:
    """Kredi yukle. `method` yoksa ozet ve acik odeme sekilleri; varsa odeme kaydini acar ve kurulusun formunun adresini
    dondurur. Kredi yalniz imzali bildirimle yazilir."""
    await ratelimit.check("topup" if body.method else "topup_preview", str(me.owner_id), 6 if body.method else 12)
    try:
        return await credit.topup_start(me.owner_id, body, ratelimit.client_ip(request))
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/credit/requests/{request_id}/pay")
async def credit_request_pay(request_id: UUID, body: credit.TopupIn, me: Me, request: Request) -> dict:
    """Yoneticinin gonderdigi odeme istegini ode (134): tutar istekten gelir, gerisi kredi yuklemeyle ayni."""
    await ratelimit.check("topup" if body.method else "topup_preview", str(me.owner_id), 6 if body.method else 12)
    try:
        return await credit.topup_start(me.owner_id, body, ratelimit.client_ip(request), request=request_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/credit/gift")
async def credit_gift(me: Me) -> dict:
    """Hediye izni sorulabilir mi, verilmis mi (odeme formu sorar). Izin odemeyle birlikte verilir (`gift_ok`)."""
    async with owner_tx(me.owner_id) as conn:
        return await credit.gift_consents.mine(conn)


@router.delete("/v1/credit/gift")
async def credit_gift_end(me: Me) -> dict:
    """Hediye izninden vazgec: kayitli ad, telefon ve adres silinir."""
    async with owner_tx(me.owner_id) as conn:
        return await credit.gift_consents.end(conn)


@router.get("/v1/credit/payments/{merchant_oid}")
async def credit_payment(me: Me, merchant_oid: str = Path(pattern=r"^[A-Za-z0-9]{8,64}$")) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit.payment_status(conn, merchant_oid)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/credit/payments/{merchant_oid}/havale")
async def credit_transfer_mark(body: credit_transfer.MarkIn, me: Me, merchant_oid: str = Path(pattern=r"^[A-Za-z0-9]{8,64}$")) -> dict:
    """Bekleyen havale siparisi: "gonderdim" ya da "vazgectim". Kredi yazmaz; onu finans yoneticisinin onayi yazar."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit_transfer.mark(conn, merchant_oid, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/credit/payments/{merchant_oid}/fatura")
async def credit_invoice(me: Me, merchant_oid: str = Path(pattern=r"^[A-Za-z0-9]{8,64}$")):
    """Kesilmis faturanin PDF'i: entegratorun baglantisina yonlendirir (yalniz odemenin sahibi)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            link = await credit.invoice_link(conn, merchant_oid)
    except FlowError as e:
        raise _flow_error(e) from e
    return RedirectResponse(link, status_code=303)


@router.post("/v1/credit/lots/{lot_id}/refund")
async def credit_refund(lot_id: UUID, me: Me) -> dict:
    """Kullanilmamis kredinin karta iadesi (iade penceresi ve aylik sinir cekirdekte)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit.refund_request(conn, lot_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/credit/mandates")
async def credit_mandate_set(body: credit.MandateIn, me: Me) -> dict:
    """Kalici onay (L3): kalemin kural surumu ve aylik butce. Kural degisirse yeniden onay gerekir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit.mandate_set(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/credit/mandates/{price_key}")
async def credit_mandate_end(me: Me, price_key: str = Path(pattern=r"^[a-z][a-z0-9_]{1,39}$")) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit.mandate_end(conn, price_key)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/payments/callback/{psp}", include_in_schema=False)
async def payment_callback(request: Request, psp: str = Path(pattern=r"^[a-z][a-z0-9_]{1,19}$")) -> Response:
    """Odeme kurulusunun bildirimi (oturumsuz). Dogrulanamazsa hicbir sey yazilmaz. Sunucudan gelen bildirime duz
    metin yanit; kullanicinin tarayicisiyla gelen sonuca (iyzico) donus sayfasina yonlendirme."""
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    browser = credit.browser_callback(psp)
    try:
        cb = await credit.handle_callback(psp, form, request.headers)
    except credit.CallbackRejected as e:
        if browser:
            return RedirectResponse("/odeme-sonuc/dogrulanamadi", status_code=303, headers=NO_STORE)
        return Response(str(e), status_code=e.status, media_type="text/plain", headers=NO_STORE)
    if browser:
        return RedirectResponse(f"/odeme-sonuc/{cb.merchant_oid}", status_code=303, headers=NO_STORE)
    return Response(cb.ack, media_type="text/plain", headers=NO_STORE)


# Deneme odeme sayfasi (yalniz N3_PSP=fake): gercek kurulus sayfasi yerine. Bildirimi sunucu imzalar ve
# ayni bildirim ucundan gecirir; kredi yazma yolu gercekle aynidir.
def _fake_adapter():
    if (get_settings().psp or "").lower() != "fake":
        raise HTTPException(404, "Bulunamadı.")
    from app.payments.fake import FakeAdapter
    ad = credit.payments.adapter("fake")
    assert isinstance(ad, FakeAdapter)
    return ad


@router.get("/odeme/deneme/{merchant_oid}", include_in_schema=False)
async def fake_checkout(me: Me, merchant_oid: str = Path(pattern=r"^[A-Za-z0-9]{8,64}$")) -> Response:
    _fake_adapter()
    try:
        async with owner_tx(me.owner_id) as conn:
            st = await deals.status(conn, merchant_oid) or await credit.payment_status(conn, merchant_oid)
    except FlowError as e:
        raise _flow_error(e) from e
    oid = html.escape(merchant_oid)
    body = (f"<!doctype html><html lang=tr><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>Deneme ödeme</title><body style='font-family:system-ui;max-width:28rem;margin:3rem auto;padding:1rem'>"
            f"<h1>Deneme ödeme sayfası</h1><p>Bu gerçek bir ödeme değildir (geliştirme ortamı).</p>"
            f"<p>Tutar: <b>{html.escape(st['amount'])}</b> · Durum: {html.escape(st['status_label'])}</p>"
            f"<form method=post><button name=status value=success>Ödendi</button> "
            f"<button name=status value=failed>Ödeme başarısız</button></form>"
            f"<p><a href='/odeme-sonuc/{oid}'>Vazgeç</a></p></body></html>")
    return Response(body, media_type="text/html; charset=utf-8", headers=NO_STORE)


@router.post("/odeme/deneme/{merchant_oid}", include_in_schema=False)
async def fake_checkout_post(me: Me, request: Request,
                             merchant_oid: str = Path(pattern=r"^[A-Za-z0-9]{8,64}$")) -> Response:
    ad = _fake_adapter()
    status = (await request.form()).get("status")
    if status not in ("success", "failed"):
        raise HTTPException(400, "Geçersiz istek.")
    try:
        async with owner_tx(me.owner_id) as conn:   # yalniz kendi odemesi (RLS)
            row = await (await conn.execute("SELECT amount_kurus FROM core.payments WHERE merchant_oid = %s",
                                            (merchant_oid,))).fetchone() or await deals.status(conn, merchant_oid)
    except psycopg.Error as e:
        raise HTTPException(400, "Geçersiz istek.") from e
    if not row:
        raise HTTPException(404, "Ödeme bulunamadı.")
    try:
        await credit.handle_callback("fake", ad.signed_form(merchant_oid, status, row["amount_kurus"]), {})
    except credit.CallbackRejected as e:
        raise HTTPException(e.status, str(e)) from e
    return RedirectResponse(f"/odeme-sonuc/{merchant_oid}", status_code=303)


@router.get("/v1/memberships/{member_id}/cashbook")
async def membership_cashbook(member_id: UUID, me: Me, month: str | None = Query(None, max_length=7)) -> dict:
    """Uye (cashbook.read / cashbook.write): isletmenin defteri, secilen ay."""
    try:
        async with owner_tx(me.owner_id) as conn:
            mine = {m["id"]: m for m in await workspace.memberships(conn, me.owner_id)}
            m = mine.get(str(member_id))
            v = await cashbook.member_book(conn, m, month) if m else None
            if v is None:
                raise FlowError("Bu işletmenin defterini görme iznin yok.", 403)
            return {**v, "listing_id": m["listing_id"], "business": m["business"]}
    except FlowError as e:
        raise _flow_error(e) from e


# --- Is emri (024) ---------------------------------------------------------------
# Sahip ve izinli uye ayni uclari kullanir; erisimi veritabani denetler (core.wo_scope).
@router.get("/v1/workorders")
async def workorders_view(me: Me, listing_id: UUID | None = None, closed: bool = False) -> dict:
    """Sahip: acik is emirleri (teslim gunune gore) ya da son 60 gunun kapananlari."""
    try:
        async with owner_tx(me.owner_id) as conn:
            if listing_id is not None and not any(p["id"] == listing_id for p in await cashbook.pages(conn, me.owner_id)):
                return {"board": await workorders.board(conn, listing_id, closed=closed)}   # izinli uye
            return await workorders.overview(conn, me.owner_id, listing_id, closed=closed)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/workorders")
async def workorder_create(body: workorders.OrderIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workorders.create(conn, await _cash_listing(conn, me.owner_id, body.listing_id), body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/workorders/{order_id}")
async def workorder_detail(order_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workorders.detail(conn, order_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.put("/v1/workorders/{order_id}")
async def workorder_update(order_id: UUID, body: workorders.OrderIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workorders.update(conn, order_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/workorders/{order_id}/status")
async def workorder_status(order_id: UUID, body: workorders.StatusIn, me: Me) -> dict:
    """Durum gecisi; teslim edilen is gelir-gider defterine aday olur."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workorders.set_status(conn, order_id, body.status)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/workorders/{order_id}/link")
async def workorder_link(order_id: UUID, me: Me) -> dict:
    """Musteri durum baglantisi (platform gondermez; isletme paylasir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await workorders.link(conn, order_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/memberships/{member_id}/workorders")
async def membership_workorders(member_id: UUID, me: Me, closed: bool = False) -> dict:
    """Uye (workorder.read / workorder.write): isletmenin is emirleri (kisiye bagliysa yalniz kendisininkiler)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            mine = {m["id"]: m for m in await workspace.memberships(conn, me.owner_id)}
            m = mine.get(str(member_id))
            v = await workorders.member_board(conn, m, closed=closed) if m else None
            if v is None:
                raise FlowError("Bu işletmenin iş emirlerini görme iznin yok.", 403)
            return {**v, "business": m["business"]}
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/ie/{token}")
async def workorder_peek(token: Annotated[str, Path(max_length=64)], request: Request) -> dict:
    """Musteri (oturumsuz): isin durumu, kalemleri ve tutari."""
    try:
        async with anon_tx() as conn:
            return await workorders.peek(conn, token)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/ie/{token}/approve")
async def workorder_approve(token: Annotated[str, Path(max_length=64)], body: workorders.ApproveIn) -> dict:
    """Musteri onayi: gordugu tutara bagli."""
    try:
        async with anon_tx() as conn:
            return await workorders.approve(conn, token, body)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Belgeler (062) -------------------------------------------------------------
# Belge akisindaki islerin sonucu. Kesilen belge degismez; yalniz iptal edilir.
class VoidIn(BaseModel):
    reason: Annotated[str | None, Field(max_length=120)] = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


@router.get("/v1/documents")
async def documents_view(me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await documents.overview(conn, me.owner_id)
    except FlowError as e:
        raise _flow_error(e) from e
    except psycopg.errors.UndefinedTable:
        return {"documents": []}


@router.get("/v1/documents/{doc_id}")
async def document_view(doc_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await documents.get(conn, doc_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/documents/{doc_id}/void")
async def document_void(doc_id: UUID, body: VoidIn, me: Me) -> dict:
    """Iptal: belge silinmez, 'iptal' olarak gorunur; geri alinamaz."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await documents.void(conn, doc_id, body.reason or None)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/documents/{doc_id}/link")
async def document_link(doc_id: UUID, me: Me) -> dict:
    """Yeni okuma baglantisi (eskisi gecersiz olur). Platform gondermez; sahibi paylasir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await documents.relink(conn, doc_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/jobs/{intent_id}/document-draft")
async def document_draft_view(intent_id: UUID, me: Me) -> dict:
    """Belge taslagi (064): taraflar, kalemler, sayfadaki fiyatli kalemler. Hesap kesilirken cekirdekte."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await document_draft(conn, me.owner_id, intent_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/jobs/{intent_id}/document")
async def document_issue(intent_id: UUID, body: documents.DraftIn, me: Me) -> dict:
    """Taslaktan belge kes; is sonucla kapanir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            r = await document_from_draft(conn, me.owner_id, intent_id, body)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"card": None, "reply": r.reply, "result": r.result}


@router.get("/v1/b/{token}")
async def document_peek(token: Annotated[str, Path(max_length=64)]) -> dict:
    """Baglantiyla okuma (oturumsuz). Sahibin kimligi donmez."""
    try:
        async with anon_tx() as conn:
            return await documents.peek(conn, token)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Abonelik ve paket (025) -----------------------------------------------------
# Sahip ve izinli uye ayni uclari kullanir; erisimi veritabani denetler (core.listing_access).
@router.get("/v1/packages")
async def packages_view(me: Me, listing_id: UUID | None = None) -> dict:
    """Sahip: paket tanimlari ve satilan paketler (gecerliler once)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.overview(conn, me.owner_id, listing_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/packages/plans")
async def package_plan_add(body: pkgs.PlanIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.plan_put(conn, await _cash_listing(conn, me.owner_id, body.listing_id), body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.put("/v1/packages/plans/{plan_id}")
async def package_plan_edit(plan_id: UUID, body: pkgs.PlanIn, me: Me) -> dict:
    """Tanimi degistirir; satilmis paketler degismez."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.plan_put(conn, await _cash_listing(conn, me.owner_id, body.listing_id), body, plan_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.delete("/v1/packages/plans/{plan_id}")
async def package_plan_archive(plan_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.plan_archive(conn, plan_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/packages")
async def package_sell(body: pkgs.SellIn, me: Me) -> dict:
    """Satis: tutar varsa gelir-gider defterine aday olur."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.sell(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/packages/{package_id}/use")
async def package_use(package_id: UUID, body: pkgs.UseIn, me: Me) -> dict:
    """Bir hak duser (kullanim defteri yalniz eklenir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.use(conn, package_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/packages/uses/{use_id}/undo")
async def package_unuse(use_id: UUID, me: Me) -> dict:
    """Yanlis kullanimi geri alir (ters kayit, bir kez)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.unuse(conn, use_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/packages/{package_id}/uses")
async def package_uses(package_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"uses": await pkgs.uses(conn, package_id)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/packages/{package_id}/renew")
async def package_renew(package_id: UUID, me: Me) -> dict:
    """Abonelik yenileme: oncekinin bittigi gunun ertesinden yeni satis."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.renew(conn, package_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/packages/{package_id}/cancel")
async def package_cancel(package_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.cancel(conn, package_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/packages/{package_id}/link")
async def package_link(package_id: UUID, me: Me) -> dict:
    """Musteri durum baglantisi (platform gondermez; isletme paylasir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await pkgs.link(conn, package_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/memberships/{member_id}/packages")
async def membership_packages(member_id: UUID, me: Me) -> dict:
    """Uye (package.read / package.write): isletmenin paketleri."""
    try:
        async with owner_tx(me.owner_id) as conn:
            mine = {m["id"]: m for m in await workspace.memberships(conn, me.owner_id)}
            m = mine.get(str(member_id))
            v = await pkgs.member_board(conn, m) if m else None
            if v is None:
                raise FlowError("Bu işletmenin paketlerini görme iznin yok.", 403)
            return {**v, "business": m["business"]}
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/pk/{token}")
async def package_peek(token: Annotated[str, Path(max_length=64)]) -> dict:
    """Musteri (oturumsuz): kalan hak, bitis gunu, kullanim gunleri."""
    try:
        async with anon_tx() as conn:
            return await pkgs.peek(conn, token)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Ajanlara acik yuz (A2A, plan adimi J) ------------------------------------
A2A_MAX_BODY = 16_384


@router.get("/.well-known/agent-card.json", include_in_schema=False)
@router.get("/a2a")
async def a2a_platform_card() -> dict:
    """Platformun ajan karti: isletme sayfalarinin kartlarina nasil ulasilir."""
    return a2a.platform_card()


@router.get("/a2a/is/{listing_id}/.well-known/agent-card.json")
async def a2a_card(listing_id: UUID, request: Request) -> dict:
    """Isletme sayfasinin ajan karti (yetenekler sayfada acik modullerden). Oturum gerekmez."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    try:
        async with anon_tx() as conn:
            return a2a.card(await a2a._listing(conn, listing_id))
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/a2a/is/{listing_id}")
async def a2a_rpc(listing_id: UUID, request: Request) -> dict:
    """JSON-RPC 2.0 message/send. Yalniz veri parcasi; baglayici is yapilmaz, insanin baglantisi doner."""
    await ratelimit.check("a2a", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    raw = await request.body()
    if len(raw) > A2A_MAX_BODY:
        return a2a._err(None, a2a.INVALID_REQUEST, "İstek çok büyük")
    try:
        body = json.loads(raw)
    except ValueError:
        return a2a._err(None, a2a.PARSE_ERROR, "JSON çözülemedi")
    async with anon_tx() as conn:
        return await a2a.handle(conn, listing_id, body)


# --- Sikayet ve platform yonetimi (017) --------------------------------------
@router.post("/v1/reports")
async def report_content(body: admin.ReportIn, me: Me) -> dict:
    """Sayfa ya da yorum sikayeti; kaldirilan kendi sayfasi icin itiraz. Numara dogrulamasi gerekir."""
    if not me.verified:
        raise HTTPException(403, "Şikayet için önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.report(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Suren ise sonradan gelen karsilik (129) --------------------------------
class NewsSeenIn(_In):
    key: str = Field(min_length=3, max_length=120, pattern=r"^[a-z_]+(:[A-Za-z0-9_:\-]*)?$")
    stamp: str = Field(min_length=1, max_length=80)


@router.get("/v1/haberler")
async def notices(me: Me) -> dict:
    """Gorulmemis haberler: karsi tarafin yaptiklari, yaklasan ve dolan sureler (app/news.py). open: sayfa acikken yine sorulur."""
    from app import news

    async with owner_tx(me.owner_id) as conn:
        return await news.news(conn, me.owner_id)


@router.post("/v1/haberler/seen")
async def notices_seen(body: NewsSeenIn, me: Me) -> dict:
    from app import news

    try:
        async with owner_tx(me.owner_id) as conn:
            await news.mark(conn, me.owner_id, body.key, body.stamp)
    except ValueError as e:
        raise HTTPException(422, "Haber bulunamadı.") from e
    return {"ok": True}


class PushIn(_In):
    endpoint: str = Field(min_length=20, max_length=1000, pattern=r"^https://")


@router.get("/v1/bildirim")
async def push_state(me: Me) -> dict:
    """Site kapaliyken bildirim acilabiliyor mu (142): sitenin herkese acik anahtari, kurulmadiysa null."""
    from app import push

    async with owner_tx(me.person_id) as conn:
        return await push.state(conn)


@router.post("/v1/bildirim")
async def push_open(body: PushIn, me: Me) -> dict:
    """Bu cihazda bildirim acildi. Kurum adina calisirken de kisinin kendi hesabina yazilir."""
    from app import push

    try:
        async with owner_tx(me.person_id) as conn:
            await push.open_(conn, me.person_id, body.endpoint)
    except FlowError as e:
        raise _flow_error(e) from e
    return {"ok": True}


@router.post("/v1/bildirim/kapat")
async def push_close(body: PushIn) -> dict:
    """Cihazin adresini yalniz o cihaz bilir; oturumu kapanmis olsa da kapatabilir."""
    from app import push

    async with anon_tx() as conn:
        await push.close(conn, body.endpoint)
    return {"ok": True}


@router.post("/v1/bildirim/yeni")
async def push_fresh(body: PushIn, me: Me) -> dict:
    """Durtulen cihazin gosterecegi haberler (sw.js)."""
    from app import push

    async with owner_tx(me.person_id) as conn:
        return {"news": await push.fresh(conn, me.person_id, body.endpoint)}


@router.get("/v1/news")
async def news_list(me: Me) -> dict:
    """Ana ekran: islerine uyan yeni kayitlar; guven yoneticisine ayrica karar bekleyen geri bildirim sayisi."""
    from app.meaning import news

    async with owner_tx(me.owner_id) as conn:
        n = await news.feedback_waiting(conn)
        return {"news": await news.fresh(conn, me.owner_id), **({"feedback": n} if n else {})}


@router.post("/v1/jobs/{intent_id}/news/seen")
async def news_seen(intent_id: UUID, me: Me) -> dict:
    from app.meaning import news

    async with owner_tx(me.owner_id) as conn:
        return {"ok": bool(await news.seen(conn, intent_id))}


# --- Ekran goruntulu geri bildirim (128) ------------------------------------
@router.get("/v1/feedback")
async def feedback_mine(me: Me) -> dict:
    """Secilebilecek nedenler, kisinin son bildirimleri ve sonuclari."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await feedback.mine(conn)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/feedback")
async def feedback_add(body: feedback.FeedbackIn, me: Me) -> dict:
    """Gordugunu bildirir (misafir de). Ekranin resmi ayri istekle eklenir; resim gitmezse bildirim yine durur."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await feedback.add(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/feedback/{feedback_id}/shot")
async def feedback_shot(feedback_id: UUID, request: Request, me: Me) -> dict:
    """Ekranin resmi; govde JPEG'in kendisidir. Yalniz guven yoneticisi acar."""
    data = await _jpeg_body(request, me)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await feedback.add_shot(conn, feedback_id, data)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/feedback/{feedback_id}/seen")
async def feedback_seen(feedback_id: UUID, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await feedback.seen(conn, feedback_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/admin/feedback/{feedback_id}/shot.jpg")
async def admin_feedback_shot(feedback_id: UUID, me: Me) -> Response:
    try:
        async with owner_tx(me.owner_id) as conn:
            body = await feedback.shot(conn, feedback_id)
    except FlowError as e:
        raise _flow_error(e) from e
    return Response(body, media_type="image/jpeg", headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'",
                                                            "Cache-Control": "private, no-store"})


@router.post("/v1/admin/feedback/{feedback_id}")
async def admin_feedback_decide(feedback_id: UUID, body: feedback.FeedbackDecideIn, me: Me) -> dict:
    """Bildirimi sonuca baglar; sonuc ve yazilan cevap gonderene gosterilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await feedback.decide(conn, feedback_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Kaynak izni ve sonuc onayi (056) ---------------------------------------------------------------------
class AttributionConsentIn(_In):
    accept: bool
    query: Annotated[str, Field(max_length=2000)] = ""   # izin verilen sayfanin adres sorgusu (location.search)
    referrer: Annotated[str, Field(max_length=2000)] = ""   # sayfaya gelinen adres (document.referrer); yalniz etiketi kalir


@router.post("/v1/attribution/consent")
async def attribution_consent(body: AttributionConsentIn, request: Request, response: Response) -> dict:
    """Izin seridi: "Kabul et" kaynak cerezlerini yazar; "Reddet" yalniz tercihi hatirlar (oturum gerekmez)."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    attribution.set_consent(response, body.accept)
    if body.accept and (t := attribution.touch_from(body.query.lstrip("?"), body.referrer or None,
                                                    attribution.own_host())):
        attribution.write(response, t, first_exists=attribution.verify(request.cookies.get(attribution.FIRST)) is not None)
    return {"ok": True, "consent": body.accept}


@router.get("/v1/results/pending")
async def results_pending(me: Me) -> dict:
    """Cevabimi bekleyen sonuclar (isletme ya da musteri olarak)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"items": await results.pending(conn)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/results/{result_id}/attest")
async def results_attest(result_id: UUID, body: results.AttestIn, me: Me) -> dict:
    """Oldu / olmadi (L3: kullanicinin kendi dokunusu). Ekip uyesi isletme adina member_id ile cevaplar."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await results.attest(conn, result_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/campaigns")
async def campaigns_mine(me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return {"campaigns": await results.my_campaigns(conn)}
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/campaigns/{campaign_id}/accept")
async def campaigns_accept(campaign_id: UUID, me: Me) -> dict:
    """Sponsor kampanya sartlarini onaylar (L3). Tanitim ucretinin kredi yetkisi 055 ile buna eklenir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await results.accept_campaign(conn, campaign_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/results/{result_id}/decide")
async def admin_result_decide(result_id: UUID, body: results.DisputeDecideIn, me: Me) -> dict:
    """Celiskili sonuc: guven yoneticisi gerekceli karar verir; iki tarafa bildirilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await results.dispute_decide(conn, result_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/campaigns")
async def admin_campaign_create(body: results.CampaignIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await results.campaign_create(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/campaigns/{campaign_id}")
async def admin_campaign_set(campaign_id: UUID, body: results.CampaignSetIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await results.campaign_set(conn, campaign_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/admin/funnel")
async def admin_funnel(me: Me, date_from: Annotated[date, Query(alias="from")],
                       date_to: Annotated[date, Query(alias="to")], format: Literal["json", "csv"] = "json"):
    """Kampanya hunisi (yalniz sayilar). format=csv: tablo programi icin."""
    try:
        async with owner_tx(me.owner_id) as conn:
            f = await results.funnel(conn, date_from, date_to)
    except FlowError as e:
        raise _flow_error(e) from e
    if format == "csv":
        return Response(results.funnel_csv(f), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="huni-{f["from"]}-{f["to"]}.csv"',
                                 **NO_STORE})
    return f


@router.get("/v1/admin/whoami")
async def admin_whoami(me: Me) -> dict:
    """Kendi hesap kimligin (ilk yoneticiyi veritabanindan eklerken gerekir); yalniz dogrulanmis hesapta."""
    if not me.verified:
        raise HTTPException(403, "Önce numaranı doğrula.", headers={"X-N3-Need": "phone"})
    return {"id": str(me.owner_id)}


@router.get("/v1/admin")
async def admin_overview(me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            out = await admin.overview(conn)
            if "trust" in out["roles"] and (f := await feedback.waiting(conn)) is not None:
                out["feedback"] = f                                        # 128: ekran goruntulu geri bildirimler
            out.update(await results.admin_section(conn, out["roles"]))   # 056: celiskiler, kampanyalar, huni
            out["settings_waiting"] = await admin_settings.waiting(conn)   # 069: onayimi bekleyen fiyat/politika/odeme ayari
            if "catalog" in out["roles"]:
                out["templates_waiting"] = await admin_templates.waiting(conn)   # 080: yalniz yoneticinin acabilecegi sorular
                if (g := await gaps.waiting(conn)) is not None:
                    out["gaps"] = g                                        # 136: sistemin yapamadigi isler
            if "owner" in out["roles"]:   # canliya cikip da kurulmadigi icin sessizce gizlenen ozellikler
                out["setup"] = {"missing": await setup_check.missing(conn), "switches": setup_check.switches()}
            return out
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/gaps/look")
async def admin_gaps_look(me: Me) -> dict:
    """Henuz incelenmemis eksikleri sistem simdi gruplar, nedenini ve cozumunu yazar (gece kendiliginden de yapilir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await gaps.look(conn, me.owner_id)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/gaps/{gap_id}")
async def admin_gap(gap_id: UUID, body: gaps.GapDecideIn, me: Me) -> dict:
    """Yapilamayan is (136): katalog yoneticisi yapilacak, artik yapiliyor, zararli ya da eksik degil der."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await gaps.decide(conn, gap_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/reports/{report_id}/decide")
async def admin_decide(report_id: UUID, body: admin.DecideIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.decide(conn, report_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/badges/{badge_id}")
async def admin_badge(badge_id: UUID, body: admin.BadgeDecideIn, me: Me) -> dict:
    """Kurum dogrulamasi (042): guven yoneticisi onaylar, reddeder ya da geri alir; gerekce zorunlu."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.badge_decide(conn, badge_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/sellers/{owner_id}")
async def admin_seller(owner_id: UUID, body: admin.BadgeDecideIn, me: Me) -> dict:
    """Satici bilgisi (114): guven yoneticisi dogrular, reddeder ya da geri alir; gerekce zorunlu."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.seller_decide(conn, owner_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/licenses/{license_id}")
async def admin_license(license_id: UUID, body: admin.LicenseDecideIn, me: Me) -> dict:
    """Mesleki belge (138): guven yoneticisi veren kurumun kaydina bakip onaylar, reddeder ya da geri alir; gerekce zorunlu."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.license_decide(conn, license_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/claims/{claim_id}")
async def admin_claim(claim_id: UUID, body: admin.BadgeDecideIn, me: Me) -> dict:
    """Rehberdeki isletmeyi ustlenme basvurusu (103): guven yoneticisi karar verir; gerekce zorunlu."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.claim_decide(conn, claim_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/requests")
async def admin_request(body: admin.RequestIn, me: Me) -> dict:
    """Dort goz: toplu is istegi (baska bir yonetici onaylayinca calisir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.request(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/requests/{request_id}")
async def admin_approve(request_id: UUID, body: admin.ApproveIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.approve(conn, request_id, body.accept)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/types/{key}")
async def admin_type(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,39}$")], body: admin.TypeIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.type_decide(conn, key, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/actions/{key}")
async def admin_action(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,39}$")], body: admin.ActionIn, me: Me) -> dict:
    """Islem sozlugu (031): katalog yoneticisi islemi acar ya da kapatir (para/hukuk/saglik yalniz bu yolla)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.action_decide(conn, key, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/seeds/{key}")
async def admin_seed(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,39}$")], body: admin.SeedIn, me: Me) -> dict:
    """Veri tohumu (049): katalog yoneticisi kaynagin onerilenlerini acar ya da kaynagi kapatir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.seed_decide(conn, key, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/signals/{key}")
async def admin_signal(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,39}$")], body: admin.SignalIn, me: Me) -> dict:
    """On suzgec sinyali (026): katalog yoneticisi acar ya da kapatir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin.signal_decide(conn, key, body)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Yonetim: sablonlar (080) --------------------------------------------------
@router.get("/v1/admin/templates")
async def admin_templates_view(me: Me, show: admin_templates.Show = "all", q: Annotated[str | None, Query(max_length=60)] = None,
                               offset: Annotated[int, Query(ge=0, le=10_000)] = 0) -> dict:
    """Tur x islem sablonlari (catalog): sayilar, karar bekleyenler once."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_templates.overview(conn, show, q, offset)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/admin/templates/questions")
async def admin_template_questions(me: Me, action: Annotated[str, Query(pattern=r"^[a-z][a-z0-9_]{1,39}$")],
                                   type_key: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{1,39}$")] = None) -> dict:
    """Bir sablonun sorulari ve kac kisinin yanitladigi."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_templates.questions(conn, type_key, action)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/admin/templates/types")
async def admin_template_types(me: Me, q: Annotated[str, Query(min_length=2, max_length=60)]) -> dict:
    """Yeni soru icin tur arama."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_templates.types(conn, q)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/templates")
async def admin_template_add(body: admin_templates.AddIn, me: Me) -> dict:
    """Sablona soru ekle: hemen herkese acilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_templates.add(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/templates/{question_id}")
async def admin_template_change(question_id: UUID, body: admin_templates.ChangeIn, me: Me) -> dict:
    """Soruyu onayla, duzenle ya da kapat."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_templates.change(conn, question_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Yonetim: kullanicilar ve ayarlar (069) -----------------------------------
@router.get("/v1/admin/settings")
async def admin_settings_view(me: Me) -> dict:
    """Yoneticiler (owner), fiyatlar ve kredi politikasi (finance), bekleyen oneriler."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_settings.overview(conn)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/people/lookup")
async def admin_people_lookup(body: admin_settings.LookupIn, me: Me) -> dict:
    """Tam numara ya da hesap kimligiyle tek kisi (owner). Her arama denetim izine yazilir."""
    await ratelimit.check("admin_lookup", str(me.owner_id), 10)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_settings.lookup(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/people/{node_id}/roles")
async def admin_people_roles(node_id: UUID, body: admin_settings.RolesIn, me: Me) -> dict:
    """Yonetici ekle, rollerini degistir; bos liste yoneticiligi kaldirir (owner; kendine uygulanmaz)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_settings.set_roles(conn, node_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/prices/{key}/propose")
async def admin_price_propose(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,39}$")],
                              body: admin_settings.PriceProposeIn, me: Me) -> dict:
    """Fiyat onerisi (055): baska bir finans yoneticisi onaylayinca acilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_settings.price_propose(conn, key, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/prices/{key}/decide")
async def admin_price_decide(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,39}$")],
                             body: admin_settings.SettingDecideIn, me: Me) -> dict:
    """Bekleyen fiyat onerisini onayla ya da reddet; oneren kendi onerisine karar veremez."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_settings.decide(conn, "price", key, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/prices/{key}/close")
async def admin_price_close(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,39}$")],
                            body: admin_settings.CloseIn, me: Me) -> dict:
    """Acik fiyati kapat: yeni ucret alinmaz (tek finans yoneticisi yeter)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_settings.price_close(conn, key, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/credit-policy/propose")
async def admin_policy_propose(body: admin_settings.PolicyProposeIn, me: Me) -> dict:
    """Kredi politikasi onerisi."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_settings.policy_propose(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/credit-packages/propose")
async def admin_packages_propose(body: admin_packages.PackagesProposeIn, me: Me) -> dict:
    """Kredi paketleri onerisi (075): tutar, sira, aciklama, acik/kapali. Karari credit-policy/decide verir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_packages.propose(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/credit-policy/decide")
async def admin_policy_decide(body: admin_settings.SettingDecideIn, me: Me) -> dict:
    """Bekleyen politika onerisini onayla ya da reddet."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_settings.decide(conn, "credit_policy", "default", body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/payments/propose")
async def admin_payments_propose(body: admin_psp.PaymentProposeIn, me: Me) -> dict:
    """Odeme kurulusu ayari onerisi (073): asil, yedek, acik/kapali, test modu, odeme sekilleri."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_psp.propose(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/payments/decide")
async def admin_payments_decide(body: admin_settings.SettingDecideIn, me: Me) -> dict:
    """Bekleyen odeme ayari onerisini onayla ya da reddet; oneren kendi onerisine karar veremez."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_psp.decide(conn, body.seen, body.accept, body.reason)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/payments/{key}/close")
async def admin_payments_close(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,19}$")],
                               body: admin_settings.CloseIn, me: Me) -> dict:
    """Acik kurulusu hemen kapat (tek finans yoneticisi yeter); baslamis odemelerin sonucu ve iadesi surer."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_psp.close(conn, key, body.reason)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/payments/{key}/check")
async def admin_payments_check(key: Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,19}$")], me: Me) -> dict:
    """Kurulusun anahtarlarini sina (finance). Odeme ve siparis olusmaz; veritabani islemi disaridaki cagridan once biter."""
    await ratelimit.check("admin_psp_check", str(me.owner_id), 10)
    try:
        async with owner_tx(me.owner_id) as conn:
            await admin_psp.need_finance(conn)
        return await admin_psp.check(key)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/transfers/{payment_id}/decide")
async def admin_transfer_decide(payment_id: UUID, body: credit_transfer.DecideIn, me: Me) -> dict:
    """Bekleyen havale (074): para hesaba gecti (kredi yuklenir) ya da gelmedi (siparis kapanir). Kendi siparisi olmaz."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit_transfer.decide(conn, payment_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/transfers/refunds/{op_id}")
async def admin_transfer_refund(op_id: UUID, body: credit_transfer.RefundIn, me: Me) -> dict:
    """Havaleyle yuklenen kredinin iadesi: bankadan gonderildi ya da yapilamadi (kredi geri yazilir)."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit_transfer.refund(conn, op_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/invoices/{payment_id}/requeue")
async def admin_invoice_requeue(payment_id: UUID, body: admin_invoices.RequeueIn, me: Me) -> dict:
    """Kesilemeyen ya da panelde iptal edilen faturayi yeniden siraya koy (finance); istenirse fatura bilgisi duzeltilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_invoices.requeue(conn, payment_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/invoices/{payment_id}/cancelled")
async def admin_invoice_cancelled(payment_id: UUID, body: admin_invoices.CancelledIn, me: Me) -> dict:
    """Entegrator panelinde iptal edilen faturayi burada da iptal yaz (finance). Entegratore bir sey gonderilmez."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_invoices.cancelled(conn, payment_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/admin/invoices/{payment_id}/pdf")
async def admin_invoice_pdf(payment_id: UUID, me: Me):
    """Kesilmis faturanin PDF'i (finance): entegratorun baglantisina yonlendirir. Veritabani islemi once biter."""
    await ratelimit.check("admin_invoice_pdf", str(me.owner_id), 30)
    try:
        async with owner_tx(me.owner_id) as conn:
            ref = await admin_invoices.pdf_ref(conn, payment_id)
        link = await admin_invoices.pdf_link(ref)
    except FlowError as e:
        raise _flow_error(e) from e
    return RedirectResponse(link, status_code=303)


@router.get("/v1/admin/gifts")
async def admin_gifts(me: Me) -> dict:
    """Hediye izni veren musterilerin adi, telefonu ve adresi (finance). Her acilis denetim izine yazilir."""
    await ratelimit.check("admin_gifts", str(me.owner_id), 30)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await credit.gift_consents.admin_list(conn)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/pay-requests")
async def admin_pay_request_create(body: admin_payreq.CreateIn, me: Me) -> dict:
    """Musteriye odeme istegi (finance, 134): numaranin ozeti, tutar, aciklama. Baglantiyi yonetici iletir."""
    await ratelimit.check("admin_pay_request", str(me.owner_id), 30)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_payreq.create(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/pay-requests/{request_id}/cancel")
async def admin_pay_request_cancel(request_id: UUID, body: admin_payreq.CancelIn, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_payreq.cancel(conn, request_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/manual-payments")
async def admin_manual_propose(body: admin_payreq.ManualIn, me: Me) -> dict:
    """Elle odeme kaydi onerisi (finance, 134): nakit ya da bankaya dogrudan gelen para. Baska biri onaylar."""
    await ratelimit.check("admin_pay_request", str(me.owner_id), 30)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_payreq.propose(conn, body)
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/admin/manual-payments/{request_id}/decide")
async def admin_manual_decide(request_id: UUID, body: admin_payreq.DecideIn, me: Me) -> dict:
    """Elle odeme kaydina ikinci finans yoneticisinin karari: onayda kredi yazilir, fatura isi acilir."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await admin_payreq.decide(conn, request_id, body)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Dogrulanmis yorum (013) -------------------------------------------------
class ReviewBody(_In):
    source: Literal["booking", "order", "match"]
    source_id: UUID
    rating: Annotated[int, Field(ge=1, le=5)]
    note: Annotated[str, Field(max_length=200)] = ""


@router.post("/v1/reviews")
async def review_leave(body: ReviewBody, me: Me) -> dict:
    """Yalniz tamamlanmis randevu, teslim edilmis siparis ya da iki tarafca onaylanmis is icin, bir kez."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        async with owner_tx(me.owner_id) as conn:
            return await reviews.leave(conn, me.owner_id, body.source, body.source_id, body.rating, body.note)
    except FlowError as e:
        raise _flow_error(e) from e


class ReplyBody(_In):
    reply: Annotated[str, Field(min_length=1, max_length=200)]


@router.post("/v1/reviews/{review_id}/reply")
async def review_reply(review_id: UUID, body: ReplyBody, me: Me) -> dict:
    try:
        async with owner_tx(me.owner_id) as conn:
            return await reviews.reply(conn, me.owner_id, review_id, body.reply)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Siparis istegi (012) ----------------------------------------------------
class OrderItemBody(_In):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    qty: Annotated[int, Field(ge=1, le=999)]


class OrderAddressBody(_In):
    line: Annotated[str, Field(min_length=1, max_length=300)]
    city: Annotated[str, Field(min_length=2, max_length=40)]
    district: Annotated[str, Field(min_length=2, max_length=60)]


class OrderBody(_In):
    items: Annotated[list[OrderItemBody], Field(min_length=1, max_length=20)]
    delivery: Literal["pickup", "delivery", "cargo"]
    name: Annotated[str, Field(min_length=2, max_length=60)]
    phone: Annotated[str, Field(min_length=7, max_length=24)]
    note: Annotated[str, Field(max_length=280)] = ""
    address: OrderAddressBody | None = None   # yalniz adres isteyen teslim seklinde (order.delivery[].needs_address)
    intent_id: UUID | None = None
    consent: Literal[True]


@router.post("/v1/listings/{listing_id}/order")
async def order_request(listing_id: UUID, body: OrderBody, me: Me) -> dict:
    """Siparis istegi: ad ve numara yalniz isletmeye gider; isletme onaylayana kadar adet tutulur.
    Adres sifreli saklanir, isletme onayladiktan sonra gorur (KVKK)."""
    await ratelimit.check("link", str(me.owner_id), get_settings().rate_link_per_min)
    try:
        phone = normalize_tr_mobile(body.phone)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orders.request(conn, me.owner_id, verified=me.verified, listing_id=listing_id,
                                        items=[i.model_dump() for i in body.items], delivery=body.delivery,
                                        name=body.name, phone_e164=phone, note=body.note, intent_id=body.intent_id,
                                        address=body.address.model_dump() if body.address else None)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/listings/{listing_id}/buy")
async def listing_buy_view(listing_id: UUID, request: Request) -> JSONResponse:
    """Satin alma karti (oturum gerekmez): urun, fiyat, secenekler, teslim sekilleri, satici ve kosullar. Satisa kapaliysa 409."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    try:
        async with anon_tx() as conn:
            return JSONResponse(await deals.view(conn, listing_id), headers={**NO_STORE, "X-Robots-Tag": "noindex"})
    except FlowError as e:
        raise _flow_error(e) from e


@router.post("/v1/listings/{listing_id}/buy")
async def listing_buy(listing_id: UUID, body: deals.BuyIn, me: Me, request: Request) -> dict:
    """Kartla satin al: siparisi ve odemeyi acar, kurulusun formunun adresini dondurur. Siparis yalniz odeme gecince kesinlesir."""
    await ratelimit.check("topup", str(me.owner_id), 6)
    try:
        return await deals.buy(me.owner_id, listing_id, body, ratelimit.client_ip(request), keep=me.verified)
    except FlowError as e:
        raise _flow_error(e) from e


@router.get("/v1/deals/{ref}")
async def deal_status(me: Me, ref: str = Path(pattern=r"^[A-Za-z0-9]{8,64}$")) -> dict:
    """Islem odemesinin durumu (yalniz odeyen). Durum yalniz kurulusun bildiriminden gelir."""
    async with owner_tx(me.owner_id) as conn:
        st = await deals.status(conn, ref)
    if st is None:
        raise HTTPException(404, "Ödeme bulunamadı.")
    return st


@router.post("/v1/orders/{order_id}/address")
async def order_address(order_id: UUID, me: Me) -> JSONResponse:
    """Siparisin acik adresi. Alici her zaman, isletme onayladiktan sonra; isletmenin her acisi kayda gecer (POST bu yuzden)."""
    await ratelimit.check("order_address", str(me.owner_id), 60)
    try:
        async with owner_tx(me.owner_id) as conn:
            return JSONResponse(await orders.open_address(conn, order_id), headers=NO_STORE)
    except FlowError as e:
        raise _flow_error(e) from e


class OrderActIn(_In):
    action: Literal["accept", "decline", "fulfill", "cancel", "shipped", "withdraw", "return", "return_drop",
                    "return_reject", "return_done"]
    note: Annotated[str, Field(max_length=280)] = ""
    carrier: Annotated[str, Field(max_length=40)] = ""
    tracking: Annotated[str, Field(max_length=60)] = ""


@router.post("/v1/orders/{order_id}")
async def order_act(order_id: UUID, body: OrderActIn, me: Me) -> dict:
    """Isletme: onayla (L3) / reddet / teslim edildi / kargoda / iade; alici: cayma ve iade; iki taraf: iptal."""
    try:
        async with owner_tx(me.owner_id) as conn:
            return await orders.act(conn, me.owner_id, order_id, body.action, verified=me.verified, note=body.note,
                                    carrier=body.carrier, tracking=body.tracking)
    except FlowError as e:
        raise _flow_error(e) from e


# --- Yayindaki kayit: herkese acik yuz (/is/<id>) ------------------------------
async def _viewer(request: Request) -> Principal | None:
    try:
        return await resolve(request.cookies.get(get_settings().session_cookie))
    except psycopg.Error:  # oturum cozulemese de herkese acik yuz acilir
        return None


async def _listing(listing_id: UUID, viewer: Principal | None) -> dict | None:
    if viewer is not None:
        async with owner_tx(viewer.owner_id) as conn:
            return await public_listing(conn, listing_id, viewer.owner_id, ended=True)
    async with anon_tx() as conn:  # RLS: yalniz visibility='public' dugumler gorunur
        return await public_listing(conn, listing_id, ended=True)


@router.get("/v1/modules")
async def modules_list() -> dict:
    """Kayitli moduller: ne yapar, kimin icin, hangi araclarla (oturum gerekmez; veri icermez)."""
    from app import modules

    return {"modules": modules.manifest()}


@router.get("/v1/listings/{listing_id}")
async def listing_public(listing_id: UUID, request: Request) -> dict:
    """Yayindaki kayit (oturum gerekmez). Kimlik/iletisim yok; yalniz sahibinin onayladigi alanlar."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    item = await _listing(listing_id, await _viewer(request))
    if item is None:
        raise HTTPException(404, "Bu kayıt artık yayında değil.")
    return {"listing": item}


async def _by_short(short: str, item: str) -> UUID | None:
    """Okunur adresteki (item) kisa kimlikten kayit kimligi (yalniz yayindaki herkese acik kayitlar). Kisa kimlik kaydin
    milisaniyesidir: toplu yayinda ayni anda acilan ilanlar onu paylasir, o zaman adresteki ada uyan secilir."""
    lo, hi = seo.id_range(short)
    async with anon_tx() as conn:
        cur = await conn.execute(
            """SELECT id, name FROM core.nodes WHERE id BETWEEN %s AND %s AND kind = 'listing' AND visibility = 'public'
                  AND (status = 'active' OR attributes ? 'bid') ORDER BY id LIMIT 100""", (lo, hi))
        rows = await cur.fetchall()
    said = item.removesuffix(short).rstrip("-")
    return max(rows, key=lambda r: difflib.SequenceMatcher(None, seo.slugify(r["name"]), said).ratio())["id"] if rows else None


async def _ended_target(lid: UUID) -> str | None:
    """Aramaya acik yayinlanmis ama suresi bitmis/kapanmis ilan ya da talep: turunun ve yerinin giris sayfasi.
    Isletme sayfasi bunun disindadir (kendi bitis sayfasi var)."""
    try:
        async with anon_tx() as conn:
            cur = await conn.execute(
                """SELECT attributes FROM core.nodes WHERE id = %s AND kind = 'listing' AND visibility = 'public'""",
                (lid,))
            r = await cur.fetchone()
    except psycopg.Error:
        return None
    a = (r or {}).get("attributes") or {}
    if not r or seo.is_business(a) or not a.get("search_terms") or a.get("unlisted"):
        return None
    area = a.get("area") or {}
    t = next((k for k in catalog.path(a.get("type")) if directory.resolve(directory.part(area.get("city")), None,
                                                                          directory.part(k))), None)
    if not area.get("city") or t is None:
        return None
    return directory.path(area["city"], area.get("district"), t)


async def _bid_over(lid: UUID, request: Request) -> bool:
    try:
        return (p := await _viewer(request)) is not None and ((await _listing(lid, p)) or {}).get("ended") is True
    except psycopg.Error:
        return False


def _gone_page() -> Response:
    return page("index.html", IN_WINDOW, meta={"title": "Bu sayfa yayında değil"}, status=404)


@router.get("/is/{item_id}", include_in_schema=False)
async def item_page(item_id: str, request: Request):
    """Is sayfasi (yol tabanli adres). Yayindaki bir kayitsa baslik/ozet (Open Graph), sayfanin duz HTML hali ve
    (sahibi onay verdiyse) yapilandirilmis veri sunucuda yazilir. Isletme sayfasinin adresi okunur:
    /is/<ad>-<ilce>-<il>-<kisa-id>; eski /is/<kimlik> adresi oraya kalici yonlenir. Sahibin kendi is sayfasi
    (niyet kimligi) genel kalir ve dizine acilmaz."""
    try:
        lid = UUID(item_id)
    except ValueError:
        lid = None
    short = None if lid else seo.parse_path(item_id)
    if lid is None and short is None:
        return _gone_page()
    item = None
    try:
        if short:
            lid = await _by_short(short, item_id)
        if lid is not None:
            item = await _listing(lid, None)
    except psycopg.Error:  # veritabani yoksa da sayfa acilir (onizlemesiz)
        item = None
    if item is None and lid is not None and await _bid_over(lid, request):      # biten sureli ilan (140): sonucu yalniz taraflari gorur
        return page("index.html", IN_WINDOW, meta={"title": "Teklif sonucu"}, robots="noindex", head=f'<meta name="n3-listing" content="{lid}">')
    if item is None and lid is not None and (to := await _ended_target(lid)):
        return RedirectResponse(to, status_code=301)   # suresi biten ilan/talep: arama trafigi giris sayfasina
    if short and item is None:
        return _gone_page()
    if item is None:
        return page("index.html", IN_WINDOW, meta={})
    path = item["url"][len(seo.base()):]
    if path != f"/is/{item_id}":   # eski ya da ad degismis adres: kalici yonlendirme (sorgu korunur)
        q = request.url.query
        return RedirectResponse(path + (f"?{q}" if q else ""), status_code=301)
    what = "İlan" if item.get("side") == "supply" else "Talep"
    facts = " · ".join(f"{f['label']}: {f['value']}" for f in item["fields"][:4])
    tail = ". İlgileniyorsan aç, sahibine haber ver."
    if item.get("booking"):
        what, tail = "Randevu", ". Hizmetini ve saatini seç, randevu iste."
    if item.get("ended"):
        what, tail = "İşletme sayfası", ". Bu sayfanın yayın süresi doldu."
    meta = {"title": item["title"], "url": item["url"],
            "description": " · ".join(x for x in (what, facts) if x) + tail}
    if pics := seo.photos(item):   # paylasim onizlemesi: ilk resim; isletmede kapak, logo ya da ilk kalem gorseli
        meta |= {"image": seo.base() + pics[0]["src"], "image_alt": pics[0]["alt"]}
    head = f'<meta name="n3-listing" content="{item["listing_id"]}">'
    robots = "noindex"
    if item.get("indexable") and item.get("business"):
        meta |= {"title": seo.title(item), "description": seo.description(item)}
        head += f'\n<script type="application/ld+json">{seo.json_ld(item)}</script>'
        robots = "index, follow"
    elif item.get("indexable") and not item.get("ended"):   # ilan/talep (13.13 v1.25)
        meta |= {"title": seo.listing_title(item), "description": seo.listing_description(item)}
        head += f'\n<script type="application/ld+json">{seo.listing_json_ld(item)}</script>'
        if way := next((b["crumbs"] for b in (item.get("screen") or {}).get("head") or [] if b.get("crumbs")), None):
            head += f'\n<script type="application/ld+json">{directory.crumb_ld(way)}</script>'
        robots = "index, follow"
    body = render_ssr(item.get("screen") or {})
    biz = item.get("business") or {}
    p, tkey = biz.get("place") or item.get("area") or {}, (item.get("schema") or {}).get("key") or item.get("type")
    t = catalog.get(tkey) if tkey else None
    if robots.startswith("index") and body and 'class="crumb"' not in body and p.get("city") and p.get("district") and t:
        crumb = (f'<p class="crumb"><a href="{directory.path(p["city"], p["district"], t.key)}">'
                 f'{html.escape(p["district"])} {html.escape(biz.get("type_label") or t.label)}</a></p>')
        body = body.replace('<article id="ssr" class="ssr">', '<article id="ssr" class="ssr">' + crumb, 1)
    return page("index.html", IN_WINDOW, meta=meta, robots=robots, head=head, body=body)


async def _sitemap_urls() -> list[str]:
    """Site haritasi (13.13): ana sayfa, giris sayfalari, arama onayli isletme sayfalari ve aramaya acik
    yayindaki ilan/talepler; resimleri image:image ile. Kayit sayisinda sinir yoktur (harita parcalanir): kayitlar
    parca parca okunur, ilandan yalniz adresine ve resmine gereken alanlar alinir."""
    pages: list[str] = []
    dirs: list[str] = []
    try:
        async with anon_tx() as conn:
            dirs = await directory.sitemap_paths(conn)
            async with conn.cursor(name="site_haritasi") as cur:
                await cur.execute(
                    """SELECT id, name, updated_at, CASE WHEN attributes ->> 'kind' = %(kind)s THEN attributes ELSE
                              jsonb_strip_nulls(jsonb_build_object('kind', attributes -> 'kind', 'type', attributes -> 'type', 'area', attributes -> 'area',
                                  'title', attributes -> 'title', 'photos', attributes -> 'photos', 'search', attributes -> 'search',
                                  'search_terms', attributes -> 'search_terms')) END AS attributes
                         FROM core.nodes
                        WHERE kind = 'listing' AND visibility = 'public' AND status = 'active'
                          AND (attributes ->> 'kind' = %(kind)s AND attributes ->> 'search' = 'true' OR attributes ? 'search_terms')
                          AND NOT attributes ? 'unlisted'
                          AND (attributes ->> 'expires_at')::timestamptz > now()
                        ORDER BY updated_at DESC""", {"kind": seo.BUSINESS})
                while rows := await cur.fetchmany(500):
                    pages += [_sitemap_url(r) for r in rows if seo.indexable(r["attributes"])]
                    await asyncio.sleep(0)     # on binlerce kayitta site beklemesin
    except psycopg.Error:
        pages, dirs = [], []
    urls = [f"<url><loc>{xml_escape(seo.base() + '/')}</loc></url>"]
    urls += [f"<url><loc>{xml_escape(seo.base() + '/' + slug)}</loc></url>" for slug in legal.PAGES]
    urls += [f"<url><loc>{xml_escape(seo.base() + p)}</loc></url>" for p in dirs]
    return urls + pages


def _sitemap_url(r: dict) -> str:
    a = r["attributes"] or {}
    pics = seo.photo_urls({"photos": a.get("photos"), "title": r["name"] or "", "business": a})
    return (f"<url><loc>{xml_escape(seo.url_for(r['id'], r['name'], a))}</loc>"
            f"<lastmod>{r['updated_at'].date().isoformat()}</lastmod>"
            + "".join(f"<image:image><image:loc>{xml_escape(u)}</image:loc></image:image>" for u in pics) + "</url>")


SITEMAP_CHUNK = 40000   # Google: bir haritada en cok 50.000 adres
_SITEMAP: tuple[float, list[str]] | None = None


_SITEMAP_LOCK = asyncio.Lock()


async def _sitemap_cached() -> list[str]:
    """15 dakikada bir kurulur (N3_SITEMAP_SECONDS); ayni anda gelen istekler tek kurulumu bekler."""
    global _SITEMAP
    async with _SITEMAP_LOCK:
        if _SITEMAP and time.monotonic() - _SITEMAP[0] < get_settings().sitemap_seconds:
            return _SITEMAP[1]
        urls = await _sitemap_urls()
        _SITEMAP = (time.monotonic(), urls)
        return urls


def _urlset(urls: list[str]) -> Response:
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">' + "".join(urls) + "</urlset>")
    return Response(body, media_type="application/xml", headers={"Cache-Control": "public, max-age=900"})


@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap() -> Response:
    """Site haritasi (13.13). 40.000 adresi asarsa harita dizini olur: /sitemap/1.xml, /sitemap/2.xml ...
    Harita ve parcalari ayni kurulumu 15 dk kullanir."""
    urls = await _sitemap_cached()
    if len(urls) <= SITEMAP_CHUNK:
        return _urlset(urls)
    n = (len(urls) + SITEMAP_CHUNK - 1) // SITEMAP_CHUNK
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<sitemap><loc>{xml_escape(seo.base())}/sitemap/{k}.xml</loc></sitemap>" for k in range(1, n + 1))
            + "</sitemapindex>")
    return Response(body, media_type="application/xml", headers={"Cache-Control": "public, max-age=900"})


@router.get("/sitemap/{n}.xml", include_in_schema=False)
async def sitemap_part(n: int) -> Response:
    urls = await _sitemap_cached()
    part = urls[(n - 1) * SITEMAP_CHUNK: n * SITEMAP_CHUNK] if n >= 1 else []
    if not part:
        raise HTTPException(404)
    return _urlset(part)


# --- Magic link (saglayici yuzu) ---------------------------------------------
_BAD_LINK = HTTPException(404, "Bağlantı geçersiz veya süresi dolmuş.", headers=NO_STORE)


async def _peek(token: str) -> CardEnvelope:
    if len(token) > 200:
        raise _BAD_LINK
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT o_card FROM core.peek_link(%s)", (token,))
        row = await cur.fetchone()
    if not row or not row["o_card"]:
        raise _BAD_LINK
    return CardEnvelope.model_validate(row["o_card"])


async def _match_peek(token: str) -> dict | None:
    """Eslesme baglantisi (035): esnafin gordugu adimlar. Teklif baglantisi degilse None."""
    if len(token) > 200:
        return None
    try:
        async with anon_tx() as conn:
            cur = await conn.execute("SELECT core.step_link_peek(%s) AS r", (token,))
            return (await cur.fetchone())["r"]
    except (psycopg.errors.InvalidAuthorizationSpecification, psycopg.errors.UndefinedFunction):
        return None


async def _room_peek(token: str) -> dict | None:
    """Is sohbeti (038): baglantinin actigi oda. Oda acmayan baglantida None."""
    if len(token) > 200:
        return None
    try:
        async with anon_tx() as conn:
            return await rooms.link_view(conn, token)
    except rooms.RoomError:
        return None


@router.get("/q/{token}")
async def link_view(token: str, request: Request, response: Response):
    """Goruntuleme token'i TUKETMEZ (onizleme botlari linki harcayamaz).
    Tarayicidan acilirsa esnaf sayfasi doner; sayfa ayni adresten JSON'u ceker.
    Donus: `room` (is sohbeti, 038), teklif verilebiliyorsa `card`, eslesme baglantisiysa `match` (035)."""
    if wants_html(request.headers.get("accept")):
        return page("esnaf.html", NO_STORE_PAGE)
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    out: dict = {}
    try:
        out["card"] = (await _peek(token)).model_dump(mode="json", by_alias=True)
    except HTTPException:
        pass
    room = await _room_peek(token)
    if room is not None:
        out["room"] = room
        if "card" not in out and room.get("can_quote"):
            async with anon_tx() as conn:
                c = await rooms.link_card(conn, token)
            if c:
                out["card"] = CardEnvelope.model_validate(c).model_dump(mode="json", by_alias=True)
    m = await _match_peek(token)
    if m is not None:
        out["match"] = m
    if not out:
        raise _BAD_LINK
    response.headers.update(NO_STORE)
    return out


class StepIn(_In):
    step: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,29}$")]
    decision: Literal["confirm", "decline"]


_STEP_MSG = {
    "adim: sirasi degil": ("Önce önceki adım tamamlanmalı.", 409),
    "adim: bu taraf onaylamaz": ("Bu adımı karşı taraf onaylar.", 403),
    "adim: is bu asamada degil": ("Bu iş artık bu adımda değil.", 409),
    "adim: onaylanan eslesme reddedilemez": ("Onaylanan eşleşme artık reddedilemez.", 409),
}


@router.post("/q/{token}/step")
async def link_step(token: str, body: StepIn, request: Request, response: Response) -> dict:
    """Esnaf: sirasi gelen adimi onaylar ya da (ilk adim onaylanmadan) eslesmeyi reddeder.
    Adim baglantisi (035) ya da ayni kisinin oda baglantisi (038) olabilir."""
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    if len(token) > 200:
        raise _BAD_LINK
    try:
        async with anon_tx() as conn:
            cur = await conn.execute("SELECT core.step_link_confirm(%s, %s, %s) AS r", (token, body.step, body.decision))
            r = (await cur.fetchone())["r"]
    except psycopg.errors.InvalidAuthorizationSpecification:
        try:
            async with anon_tx() as conn:
                r = await rooms.link_step(conn, token, body.step, body.decision)
        except rooms.RoomError as e:
            raise HTTPException(e.status, str(e), headers=NO_STORE) from e
    except (psycopg.errors.RaiseException, psycopg.errors.ObjectNotInPrerequisiteState,
            psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidParameterValue) as e:
        text, status = _STEP_MSG.get((e.diag.message_primary or "").strip(), ("İşlem yapılamadı.", 422))
        raise HTTPException(status, text, headers=NO_STORE) from e
    response.headers.update(NO_STORE)
    if r.get("declined"):
        return {"ok": True, "message": "Reddettiğini ilettik. Teşekkürler.", "room": await _room_peek(token)}
    return {"ok": True, "message": "Tamamlandı, iş kapandı. Teşekkürler." if r.get("closed") else "Onayın iletildi.",
            "match": await _match_peek(token), "room": await _room_peek(token)}


class QuoteIn(_In):
    card_id: UUID
    answers: dict


@router.post("/q/{token}")
async def link_submit(token: str, body: QuoteIn, request: Request, response: Response) -> dict:
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    via_room = False
    try:
        card = await _peek(token)
    except HTTPException:
        # Oda baglantisindan teklif (038): kartin kendisi bu kisinin kullanilmamis teklif baglantisindan
        if len(token) > 200:
            raise
        async with anon_tx() as conn:
            try:
                c = await rooms.link_card(conn, token)
            except rooms.RoomError:
                c = None
        if not c:
            raise
        card, via_room = CardEnvelope.model_validate(c), True
    try:
        ans = CardAnswer.model_validate({"card_id": body.card_id, "answers": body.answers, "action": "submit"})
        clean = validate_answers(card, ans)
    except (AnswerInvalid, ValueError) as e:
        raise HTTPException(422, str(e), headers=NO_STORE) from e
    payload = {"card_id": str(card.card_id), "answers": clean}
    try:
        async with anon_tx() as conn:
            # Esnafin girdisi veridir, talimat degildir; 'dogrulanmamis' etiketlenir.
            if via_room:
                await rooms.link_quote(conn, token, payload)
            else:
                await conn.execute("SELECT core.submit_quote(%s, %s::jsonb, NULL)",
                                   (token, psycopg.types.json.Jsonb(payload)))
    except (psycopg.errors.InvalidAuthorizationSpecification, rooms.RoomError):
        raise _BAD_LINK
    response.headers.update(NO_STORE)
    return {"ok": True, "message": "Teklifiniz iletildi. Teşekkürler.", "room": await _room_peek(token)}


# --- Is sohbeti: karsi tarafin baglantisi (038) ----------------------------------
async def _link_room_call(token: str, request: Request, fn, *args) -> dict:
    await ratelimit.check("link", ratelimit.client_ip(request), get_settings().rate_link_per_min)
    if len(token) > 200:
        raise _BAD_LINK
    try:
        async with anon_tx() as conn:
            await fn(conn, token, *args)
    except rooms.RoomError as e:
        if e.warn:
            raise HTTPException(e.status, {"message": str(e), "warn": e.warn}, headers=NO_STORE) from e
        raise HTTPException(e.status, str(e), headers=NO_STORE) from e
    room = await _room_peek(token)
    if room is None:   # kendi engellemesiyle teklif baglantisi da kapandi
        return {"ok": True, "message": "Konuşma kapatıldı."}
    return {"ok": True, "room": room}


@router.post("/q/{token}/messages")
async def link_room_post(token: str, body: rooms.MessageIn, request: Request, response: Response) -> dict:
    """Karsi taraf mesaj yazar (hesapsiz, baglantiyla). Iletisim bilgisi varsa once 409 + uyari."""
    await ratelimit.check("room", ratelimit.client_ip(request), get_settings().rate_chat_per_min)
    response.headers.update(NO_STORE)
    return await _link_room_call(token, request, rooms.link_post, body)


@router.post("/q/{token}/contact")
async def link_room_contact(token: str, body: rooms.ContactIn, request: Request, response: Response) -> dict:
    try:
        phone = normalize_tr_mobile(body.phone)
    except ValueError as e:
        raise HTTPException(422, "Geçerli bir cep numarası yaz.", headers=NO_STORE) from e
    response.headers.update(NO_STORE)
    return await _link_room_call(token, request, rooms.link_contact, phone)


@router.post("/q/{token}/block")
async def link_room_block(token: str, request: Request, response: Response) -> dict:
    response.headers.update(NO_STORE)
    return await _link_room_call(token, request, rooms.link_block)


@router.post("/q/{token}/report")
async def link_room_report(token: str, body: rooms.ReportIn, request: Request, response: Response) -> dict:
    response.headers.update(NO_STORE)
    return await _link_room_call(token, request, rooms.link_report, body)


@router.get("/v1/equation")
async def equation_rows() -> dict:
    """N3 denkleminin satirlari (sozlukten): aktor turleri, turler, islemler ve sonuclari."""
    try:
        async with anon_tx() as conn:
            return await equation.screen(conn)
    except psycopg.Error:
        return await equation.rows(None)


@router.get("/v1/equation/live")
async def equation_live(me: Me, rol: str | None = Query(None, pattern=r"^[a-z][a-z0-9_]{1,39}$"), ad: str | None = Query(None, max_length=80),
                        sor: bool = False) -> dict:
    """Denklemin bu kisiye ve role gore one cikan (tur, islem) ciftleri; rol yoksa butun roller, ad: sozlukten secilen rol. sor: modele de sorulur
    (gunde bir, rol basina); hak dolduysa eldekiler doner."""
    async with owner_tx(me.owner_id) as conn:
        try:
            return await equation.live(conn, me.owner_id, rol, name=ad, ask=sor)
        except BudgetExceeded:
            return await equation.live(conn, me.owner_id, rol, name=ad)


@router.get("/v1/equation/guess")
async def equation_guess(request: Request, text: str = Query("", max_length=300)) -> dict:
    """Yazarken canli ipucu: model cagrilmaz, metin kaydedilmez; yalniz oneri (karar chat_turn'undur)."""
    await ratelimit.check("guess", ratelimit.client_ip(request), get_settings().rate_link_per_min * 4)
    return equation.guess(text)


async def _landing(il: str, ilce: str | None, tur: str):
    """Giris sayfasi (13.13): tur ve konum hazir, is tek dokunusla baslar. Kayit olmasa da acilir;
    ilce sayfasi kayit yoksa dizine girmez (directory.indexable)."""
    if not all(len(x) <= 60 for x in (il, ilce or "", tur)) or (r := directory.resolve(il, ilce, tur)) is None:
        return page("index.html", meta={"title": "Sayfa bulunamadı"}, status=404)
    city, district, t = r
    try:
        async with anon_tx() as conn:
            d = await directory.page_data(conn, city, district, t)
    except psycopg.Error:      # gecici: 404 denirse Google var olan sayfayi dizinden siler, 503'te sonra yeniden gelir
        return page("index.html", {"Retry-After": "120", **NO_STORE}, meta={"title": "Sayfa şu an açılamadı"}, status=503, marks={
            HOME_SLOT: '<article id="ssr" class="ssr"><h1>Sayfa şu an açılamadı</h1><p>Birkaç dakika sonra yeniden dene.</p></article>'})
    meta = {"title": directory.title(d), "description": directory.description(d), "url": seo.base() + d["path"]}
    head = f'<script type="application/ld+json">{directory.json_ld(d)}</script>'
    return page("index.html", meta=meta, robots="index, follow" if directory.indexable(d) else "noindex, follow",
                head=head, marks={HOME_SLOT: directory.render(d)})


@router.get("/{il}/{ilce}/{tur}", include_in_schema=False)
async def directory_page(il: str, ilce: str, tur: str):
    """Ilce giris sayfasi: /samsun/ilkadim/elektrik. Ilce yerine semt ya da yanlis ad yazan adres dogrusuna gider."""
    if all(len(x) <= 60 for x in (il, ilce, tur)) and directory.resolve(il, None, tur) and not directory.resolve(il, ilce, tur):
        to = directory.moved(il, ilce, tur)
        if to is None:
            try:
                async with anon_tx() as conn:
                    to = await directory.moved_guide(conn, il, ilce, tur)
            except psycopg.Error:      # rehber okunamadi: adres 404 kalir
                to = None
        if to:
            return RedirectResponse(to, status_code=301)
    return await _landing(il, ilce, tur)


# Iki parcali adres (/samsun/elektrik) baska sayfalarin adresleriyle cakismasin diye en son eklenir (main.py).
tail_router = APIRouter()
# Giris sayfalarinin icerigi ana ekranin icinde, denklemin altinda durur (uygulamanin ustune tasmaz).
HOME_SLOT = "<!--home-intro-->"


@tail_router.get("/turkiye/{tur}", include_in_schema=False)
async def country_hub(tur: str):
    """Turun ulke sayfasi: /turkiye/elektrik. Il belirtmeyen arama icin; 81 ilin giris sayfasina baglanir."""
    t = next((x for x in directory.page_types() if directory.part(x.key) == tur), None) if len(tur) <= 60 else None
    if t is None:
        raise HTTPException(404)
    return page("index.html", meta={"title": directory.country_title(t), "url": seo.base() + directory.country_path(t.key),
                                    "description": directory.country_description(t)},
                robots="noindex, follow" if t.pages == "content" else "index, follow",   # sozluk turu (111): icerik il/ilcede
                marks={HOME_SLOT: directory.render_country(t)})


@tail_router.get("/{il}/{tur}", include_in_schema=False)
async def city_page(il: str, tur: str):
    """Il giris sayfasi: /samsun/elektrik. Uymayan adres genel 404'e duser (/v1/... JSON kalir)."""
    if len(il) > 60 or len(tur) > 60 or directory.resolve(il, None, tur) is None:
        raise HTTPException(404)
    return await _landing(il, None, tur)


@tail_router.get("/{il}", include_in_schema=False)
async def city_hub(il: str):
    """Il sayfasi: /samsun. Denklemin konumu hazir hali: turler o ilin giris sayfalarina, ilceler listelenir."""
    if to := directory.OLD_PATHS.get(il):
        return RedirectResponse(to, status_code=301)
    city = next((c for c in IL.values() if directory.part(c) == il), None) if len(il) <= 40 else None
    if city is None:
        raise HTTPException(404)
    try:
        async with anon_tx() as conn:
            now = await directory.city_data(conn, city)
    except psycopg.Error:      # veritabani yoksa da sayfa acilir
        now = {}
    return page("index.html", meta={"title": f"{city}: " + equation.title(), "url": f"{seo.base()}/{il}",
                                    "description": f"{city} ve ilçelerinde iş başlat: tür ve konum hazır gelir."},
                robots="noindex, follow", marks={HOME_SLOT: directory.render_city(city, now)})   # gecis sayfasi: 81 benzer sayfa dizine girmez
