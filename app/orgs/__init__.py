"""Tuzel kisilik: kurum kurma, uyelik ve "X adina calis" (039; tasarim belgesi: Aktor turu ve tuzel kisilik).

Isletme, kooperatif, dernek ve kurum bir `org` dugumudur ve kendi verisinin sahibidir (owner_id = org). Kisi
org'a uyelikle baglanir; rolleri (sahip, ortak, yonetici, calisan, muhasebeci, uye) ve kurum turleri sozluktedir
(db/seed/actors.json), kodda degildir.

"Hesap degistir": rolu act_as olan uye org adina calisir. Oturum kisinindir; secilen org bir cerezde durur ve her
istekte cekirdekte yeniden denetlenir (core.org_can_act). Gecerliyse istek org'un kapsaminda calisir
(app.owner_id = org) ve isi yapan kisi app.actor_id'ye yazilir (olaylara kendiliginden duser). Model uyelik
veremez: kurma, davet, kabul, cikarma ve ayrilma yalniz kisinin dokunusuyla.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.flow import FlowError
from app.config import get_settings

COOKIE = "n3_as"   # secilen kurum (yalniz kimlik; yetki her istekte cekirdekte denetlenir)


class OrgIn(BaseModel):
    type: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
    name: Annotated[str, Field(min_length=2, max_length=120)]
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return " ".join(v.split())


class OrgInviteIn(BaseModel):
    role: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
    label: Annotated[str, Field(min_length=1, max_length=40)]
    access_days: Literal[30, 90, 365] | None = None
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return " ".join(v.split())


_MESSAGES = {
    "kurumu kisi kendi adina kurar": ("Kurumu kendi hesabından kurarsın; önce kendi hesabına dön.", 403),
    "kurum turu gecersiz": ("Bu kurum türü seçilemez.", 422),
    "kurum adi 2-120 karakter olmali": ("Kurumun adı 2 ile 120 karakter arasında olmalı.", 422),
    "en cok 20 kurum kurulabilir": ("En çok 20 kurum kurabilirsin.", 409),
    "kurum adina calismiyorsun": ("Bu işlem için kurum adına çalışıyor olmalısın.", 403),
    "bu kurum adina calisma yetkin yok": ("Bu kurum adına çalışma yetkin yok.", 403),
    "uye davet etme yetkin yok": ("Üye davet etme yetkin yok.", 403),
    "rol gecersiz": ("Bu rol seçilemez.", 422),
    "kendinden yuksek rolu davet edemezsin": ("Kendi rolünden yüksek bir rolü davet edemezsin.", 403),
    "davet gecersiz": ("Davet geçersiz.", 422),
    "erisim suresi gecersiz": ("Erişim süresi geçersiz.", 422),
    "en cok 100 uye": ("Bir kurumda en çok 100 üye olabilir.", 409),
    "daveti kisi kendi adina kabul eder": ("Daveti kendi hesabınla kabul edersin; önce kendi hesabına dön.", 403),
    "davet gecersiz ya da suresi dolmus": ("Davet bulunamadı ya da süresi geçti.", 404),
    "zaten bu kurumun uyesisin": ("Zaten bu kurumun üyesisin.", 409),
    "uye bulunamadi": ("Üye bulunamadı.", 404),
    "bu uyeyi cikarma yetkin yok": ("Bu üyeyi çıkarma yetkin yok.", 403),
    "son sahip cikarilamaz; once sahipligi devret": ("Kurumun son sahibi çıkarılamaz.", 409),
    "son sahip ayrilamaz; once sahipligi devret": ("Kurumun son sahibi ayrılamaz; önce başka birini sahip yap.", 409),
    "once kendi hesabina don": ("Önce kendi hesabına dön.", 409),
    "bu kurumun uyesi degilsin": ("Bu kurumun üyesi değilsin.", 404),
    "tasima kisi kendi adina yapilir": ("Taşımayı kendi hesabından yaparsın; önce kendi hesabına dön.", 409),
    "yalniz kurumun sahibi tasiyabilir": ("İşletmeyi yalnız kurumun sahibi taşıyabilir.", 403),
    "rol bulunamadi": ("Bu rol bulunamadı ya da taşınamaz.", 404),
    "kurumda bu adda rol var": ("Kurumda bu adda bir rol zaten var.", 409),
    "dogrulamayi kisi kendi adina yapar": ("Doğrulamayı kendi hesabından yaparsın; önce kendi hesabına dön.", 409),
    "bu kurumu dogrulama yetkin yok": ("Bu kurumu doğrulama yetkin yok.", 403),
    "bu rozet bu kurum turune acik degil": ("Bu doğrulama bu kurum türüne açık değil.", 422),
    "alan adi gecersiz": ("Alan adı geçersiz ya da bu doğrulamaya uygun değil.", 422),
    "dogrulama satiri gecersiz": ("Doğrulama satırı geçersiz.", 422),
    "numara gecersiz": ("Numara geçersiz; biçimini kontrol et.", 422),
    "bu kayit baska bir kurumda dogrulanmis": ("Bu kayıt başka bir kurumda doğrulanmış.", 409),
    "cok fazla dogrulama istegi": ("Bugün çok fazla doğrulama isteği açıldı; yarın yeniden dene.", 429),
    "bu rozet icin acik bir istek var": ("Bu doğrulama için açık bir istek var.", 409),
    "istek bulunamadi": ("İstek bulunamadı.", 404),
    "subeleri yonetme yetkin yok": ("Şubeleri yönetme yetkin yok.", 403),
    "sube yeri gecersiz": ("Şubenin yeri geçersiz (en çok 60 karakter).", 422),
    "sube adi 2-60 karakter olmali": ("Şubenin adı 2 ile 60 karakter arasında olmalı.", 422),
    "bu adda sube var": ("Bu adda bir şube zaten var.", 409),
    "en cok 100 sube": ("Bir kurumda en çok 100 şube olabilir.", 409),
    "sube bulunamadi": ("Şube bulunamadı.", 404),
    "sayfa bulunamadi": ("Sayfa bulunamadı.", 404),
    "cok fazla acik davet": ("Çok fazla açık bayi daveti var; önce eskileri geri al.", 409),
    "bu kurum adina kabul yetkin yok": ("Bu kurum adına kabul etme yetkin yok (kurum etkin olmalı).", 403),
    "kurum kendi bayisi olamaz": ("Kurum kendi bayisi olamaz; başka bir kurum seç.", 422),
    "zaten bu markanin bayisisin": ("Bu kurum zaten bu markanın bayisi.", 409),
    "bag bulunamadi": ("Bağ bulunamadı.", 404),
}

BLOCKED = {
    "money": "Bu roldeki işlerde para kaydı var; şimdilik taşınamaz.",
    "empty": "Bu rolde taşınacak iş ya da sayfa yok.",
    "shared_supplier": "Bir tedarikçin hem bu sayfada hem başka bir sayfanda kayıtlı; şimdilik taşınamaz.",
}


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def invite_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/kurum-davet/{token}"


async def _call(conn: AsyncConnection, sql: str, args: tuple = ()) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []
    except errors.UndefinedFunction as e:   # 039 kurulmamis
        raise FlowError("Kurum özelliği henüz açılmadı.", 503) from e
    except errors.Error as e:
        msg = (e.diag.message_primary or "").strip()
        text, status = _MESSAGES.get(msg, ("İşlem yapılamadı.", 409))
        raise FlowError(text, status) from e


def _phone(verified: bool, what: str) -> None:
    if not verified and not get_settings().dev_allow_unverified_l2:
        from app.tools.registry import PhoneRequired

        raise FlowError(f"{what} için önce numaranı doğrula.", 403) from PhoneRequired("telefon")


# ---------------------------------------------------------------------------
# Kisi tarafi (kendi adina)
# ---------------------------------------------------------------------------
async def types(conn: AsyncConnection) -> list[dict]:
    """Kurulabilecek kurum turleri (sozlukten): ust turler, alt turleri ve onlarin alt turleri (or. kooperatif ->
    konut yapi kooperatifi; 049 veri tohumu). Ucuncu duzey yalniz secim inceltmesidir: onay ust turden gelir."""
    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label, attributes -> 'parents' ->> 0 AS parent,
                  coalesce((attributes ->> 'approval')::boolean, false) AS approval, attributes ->> 'authority' AS authority
             FROM core.nodes
            WHERE owner_id IS NULL AND kind = 'actor_type' AND status = 'active'
              AND coalesce((attributes ->> 'org')::boolean, false)
            ORDER BY coalesce((attributes ->> 'order')::int, 99), attributes ->> 'label', name""")
    rows = await cur.fetchall()
    kids: dict[str, list[dict]] = {}
    for r in rows:
        if r["parent"]:
            kids.setdefault(r["parent"], []).append(r)

    def sub(k: dict, appr: bool) -> dict:
        d = {"key": k["key"], "label": k["label"], "approval": k["approval"] or appr}
        if k["authority"]:
            d["authority"] = k["authority"]
        return d

    out = []
    for t in (r for r in rows if not r["parent"]):
        kinds = []
        for k in kids.get(t["key"], []):
            appr = k["approval"] or t["approval"]
            d = sub(k, t["approval"])
            if kids.get(k["key"]):
                d["kinds"] = [sub(x, appr) for x in kids[k["key"]]]
            kinds.append(d)
        out.append({"key": t["key"], "label": t["label"], "approval": t["approval"], "kinds": kinds})
    return out


async def roles(conn: AsyncConnection) -> list[dict]:
    cur = await conn.execute(
        """SELECT name AS key, attributes ->> 'label' AS label, attributes ->> 'help' AS help,
                  (attributes ->> 'rank')::int AS rank, attributes -> 'days' AS days,
                  coalesce((attributes ->> 'act_as')::boolean, false) AS act_as
             FROM core.nodes WHERE owner_id IS NULL AND kind = 'org_role' AND status = 'active'
            ORDER BY (attributes ->> 'rank')::int DESC, name""")
    return [dict(r) for r in await cur.fetchall()]


def _org_row(o: dict) -> dict:
    return {"id": str(o["org_id"]), "name": o["name"], "type": o["actor_type"], "type_label": o["type_label"],
            "pending": o["status"] == "proposed", "role": o["role"], "role_label": o["role_label"],
            "act_as": bool(o["act_as"]) and o["status"] == "active", "manage": bool(o["manage"]),
            "access_until": o["access_until"].isoformat() if o["access_until"] else None}


async def mine(conn: AsyncConnection) -> list[dict]:
    """Kisinin kurumlari (kisi kendi adina; org adina calisirken bos)."""
    try:
        rows = [_org_row(o) for o in await _call(conn, "SELECT * FROM core.my_orgs()")]
    except FlowError:
        return []
    for r in rows:   # etkin rozetler (042; kurulu degilse bos)
        r["badges"] = [{"key": b["key"], "label": b["label"]} for b in await public_badges(conn, r["id"])]
    return rows


async def create(conn: AsyncConnection, body: OrgIn, *, verified: bool) -> dict:
    _phone(verified, "Kurum kurmak")
    rows = await _call(conn, "SELECT core.org_create(%s, %s) AS id", (body.type, body.name))
    org_id = rows[0]["id"]
    me = next((o for o in await mine(conn) if o["id"] == str(org_id)), None)
    return {"ok": True, "org": me}


async def can_act(conn: AsyncConnection, org_id: UUID) -> str | None:
    """Kisi bu kurum adina calisabilir mi (rol anahtari ya da None)."""
    try:
        rows = await _call(conn, "SELECT core.org_can_act(%s) AS role", (org_id,))
    except FlowError:
        return None
    return rows[0]["role"] if rows else None


async def leave(conn: AsyncConnection, org_id: UUID) -> dict:
    await _call(conn, "SELECT core.org_leave(%s)", (org_id,))
    return {"ok": True}


async def peek(conn: AsyncConnection, token: str) -> dict:
    if not 20 <= len(token) <= 64:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT * FROM core.org_invite_peek(%s)", (token_hash(token),))
    if not rows:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    m = rows[0]
    return {"org": m["org_name"], "type_label": m["type_label"], "label": m["label"], "role": m["role"],
            "role_label": m["role_label"], "help": m["help"]}


async def accept(conn: AsyncConnection, token: str, *, verified: bool) -> dict:
    _phone(verified, "Kuruma katılmak")
    if not 20 <= len(token) <= 64:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT core.org_invite_accept(%s) AS id", (token_hash(token),))
    return {"ok": True, "org_id": str(rows[0]["id"])}


# ---------------------------------------------------------------------------
# Kurum adina (act_as)
# ---------------------------------------------------------------------------
async def info(conn: AsyncConnection, org_id: UUID) -> dict | None:
    """Org adina calisirken baslik bilgisi: ad, tur, durum ve benim rolum."""
    cur = await conn.execute(
        """SELECT o.name, o.status, core.actor_type_of(o.kind, o.attributes) AS type, t.attributes ->> 'label' AS type_label
             FROM core.nodes o
             LEFT JOIN core.nodes t ON t.owner_id IS NULL AND t.kind = 'actor_type'
                                   AND t.name = core.actor_type_of(o.kind, o.attributes)
            WHERE o.id = %s AND o.owner_id = %s AND o.kind = 'org'""", (org_id, org_id))
    o = await cur.fetchone()
    if o is None:
        return None
    try:
        a = (await _call(conn, "SELECT role, def FROM core.org_actor()"))[0]
    except FlowError:
        return None
    return {"id": str(org_id), "name": o["name"], "type": o["type"], "type_label": o["type_label"],
            "role": a["role"], "role_label": (a["def"] or {}).get("label"),
            "manage": bool((a["def"] or {}).get("manage")), "rank": int((a["def"] or {}).get("rank") or 0)}


async def members(conn: AsyncConnection) -> list[dict]:
    rows = await _call(conn, "SELECT * FROM core.org_members_list()")
    return [{"id": str(m["id"]), "label": m["label"], "name": m["person_name"], "role": m["role"],
             "role_label": m["role_label"], "rank": m["rank"], "status": m["status"], "me": bool(m["is_me"]),
             "access_until": m["access_until"].isoformat() if m["access_until"] else None,
             "invite_expires": m["invite_expires"].isoformat() if m["status"] == "invited" and m["invite_expires"] else None}
            for m in rows]


async def invite(conn: AsyncConnection, body: OrgInviteIn) -> dict:
    token = secrets.token_urlsafe(24)
    until = (datetime.now(timezone.utc) + timedelta(days=body.access_days)) if body.access_days else None
    rows = await _call(conn, "SELECT core.org_invite(%s, %s, %s, %s) AS id",
                       (body.role, body.label, token_hash(token), until))
    return {"id": str(rows[0]["id"]), "url": invite_url(token), "expires_days": 7}


async def revoke(conn: AsyncConnection, member_id: UUID) -> dict:
    await _call(conn, "SELECT core.org_member_revoke(%s)", (member_id,))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Isletmeyi kuruma tasima (040): kisinin rolu, isleri, sayfalari ve sayfaya bagli her kayit
# ---------------------------------------------------------------------------
async def adopt(conn: AsyncConnection, org_id: UUID, role: str, *, apply: bool) -> dict:
    """apply=False: on izleme (sayilar ve varsa engel). apply=True: tek seferlik, geri alinmaz tasima."""
    if not role or len(role) > 40:
        raise FlowError("Bu rol bulunamadı ya da taşınamaz.", 404)
    rows = await _call(conn, "SELECT core.org_adopt(%s, %s, %s) AS r", (role, org_id, apply))
    r = dict(rows[0]["r"])
    if r.get("blocked"):
        r["blocked_text"] = BLOCKED.get(r["blocked"], "Şimdilik taşınamaz.")
    return r


# ---------------------------------------------------------------------------
# Dogrulama rozetleri (042): kurumun yonetme yetkili uyesi kendi adina ister; yonetici ya da site dosyasi dogrular
# ---------------------------------------------------------------------------
class BadgeIn(BaseModel):
    badge: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")]
    value: Annotated[str, Field(min_length=1, max_length=253)]
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


BADGE_STATUS = {"draft": "Dosya bekleniyor", "pending": "İncelemede", "active": "Doğrulandı",
                "rejected": "Reddedildi", "revoked": "Geri alındı"}


def clean_domain(v: str) -> str:
    """Kullanicinin yazdigi adresten alan adi: sema, yol, kapi ve basta www. atilir."""
    v = v.strip().lower()
    for pre in ("https://", "http://"):
        v = v.removeprefix(pre)
    v = v.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].split(":", 1)[0].rstrip(".")
    v = v.removeprefix("www.")
    try:
        return v.encode("idna").decode("ascii")
    except UnicodeError:
        return v


def _badge_row(b: dict) -> dict:
    from app.orgs.domain import proof_url

    out = {"key": b["key"], "label": b["label"], "help": b["help"], "hint": b["hint"], "method": b["method"],
           "review": bool(b["review"]), "activates": bool(b["activates"]),
           "status": b["status"], "status_label": BADGE_STATUS.get(b["status"] or "", None)}
    if b["id"]:
        out.update({"id": str(b["id"]), "value": b["value"], "reason": b["reason"] if b["status"] in ("rejected", "revoked") else None})
        if b["method"] == "domain" and b["status"] == "draft":
            out.update({"proof": b["proof"], "proof_url": proof_url(b["value"])})
    return out


async def badges(conn: AsyncConnection, org_id: UUID) -> dict:
    rows = await _call(conn, "SELECT * FROM core.org_badges_list(%s)", (org_id,))
    return {"org_pending": bool(rows) and rows[0]["org_status"] == "proposed",
            "items": [_badge_row(b) for b in rows]}


async def badge_claim(conn: AsyncConnection, org_id: UUID, body: BadgeIn, *, verified: bool) -> dict:
    _phone(verified, "Kurumu doğrulamak")
    from app.orgs.domain import proof_url

    proof = "n3-dogrulama=" + secrets.token_hex(16)
    rows = await _call(conn, "SELECT method FROM core.org_badges_list(%s) WHERE key = %s", (org_id, body.badge))
    if not rows:
        raise FlowError("Bu doğrulama bu kurum türüne açık değil.", 422)
    value = clean_domain(body.value) if rows[0]["method"] == "domain" else body.value
    rid = (await _call(conn, "SELECT core.org_badge_claim(%s, %s, %s, %s) AS id",
                       (org_id, body.badge, value, proof)))[0]["id"]
    out = {"ok": True, "id": str(rid)}
    if rows[0]["method"] == "domain":
        out.update({"proof": proof, "proof_url": proof_url(value)})
    return out


async def badge_check(conn: AsyncConnection, org_id: UUID, badge_id: UUID) -> dict:
    """Domain: sitedeki dosyaya bakar; satir varsa isaretler (rozet ya da yonetici incelemesi)."""
    from app.orgs import domain

    rows = await _call(conn, "SELECT * FROM core.org_badges_list(%s) WHERE id = %s AND status = 'draft'",
                       (org_id, badge_id))
    if not rows or rows[0]["method"] != "domain":
        raise FlowError("İstek bulunamadı.", 404)
    b = rows[0]
    if not await domain.proof_found(b["value"], b["proof"]):
        return {"ok": False, "found": False, "proof_url": domain.proof_url(b["value"]),
                "text": "Dosyayı göremedik. Adresin açıldığını ve satırın aynen yazıldığını kontrol et."}
    st = (await _call(conn, "SELECT core.org_badge_checked(%s, %s) AS st", (org_id, badge_id)))[0]["st"]
    return {"ok": True, "found": True, "status": st, "status_label": BADGE_STATUS.get(st)}


async def badge_withdraw(conn: AsyncConnection, org_id: UUID, badge_id: UUID) -> dict:
    await _call(conn, "SELECT core.org_badge_withdraw(%s, %s)", (org_id, badge_id))
    return {"ok": True}


async def public_badges(conn: AsyncConnection, owner_id: UUID | str) -> list[dict]:
    """Sayfanin sahibi bir kurumsa etkin rozetleri (sicil numarasi yok, alan adi var). Kurulu degilse bos."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.org_badges_public(%s)", (owner_id,))
            return [{"key": r["key"], "label": r["label"], "shown": r["shown"], "official": bool(r["official"]),
                     "reviewed": bool(r["reviewed"])}
                    for r in await cur.fetchall()]
    except errors.Error:
        return []


# ---------------------------------------------------------------------------
# Sube (043): kurum icinde adli yer; kurumun sayfalari subelere baglanir (sayfanin ekibi, stogu, defteri subenindir)
# ---------------------------------------------------------------------------
class BranchIn(BaseModel):
    name: Annotated[str, Field(min_length=2, max_length=60)]
    city: Annotated[str, Field(max_length=60)] = ""
    district: Annotated[str, Field(max_length=60)] = ""
    neighborhood: Annotated[str, Field(max_length=60)] = ""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("name", "city", "district", "neighborhood")
    @classmethod
    def _one_line(cls, v: str) -> str:
        return " ".join(v.split())


class BranchAssignIn(BaseModel):
    branch_id: UUID | None = None
    model_config = ConfigDict(extra="forbid")


def _where(place: dict | None) -> str | None:
    p = place or {}
    return " / ".join(v for v in (p.get("city"), p.get("district"), p.get("neighborhood")) if v) or None


async def branches(conn: AsyncConnection) -> dict:
    """Kurum adina: subeler ve sayfalari (bekleyen randevu/siparis, ekip sayisi); subesiz sayfalar ayri."""
    rows = await _call(conn, "SELECT * FROM core.org_branches()")
    out: dict[str, dict] = {}
    loose: list[dict] = []
    for r in rows:
        page = None
        if r["listing_id"]:
            page = {"id": str(r["listing_id"]), "title": r["listing_title"], "live": bool(r["listing_live"]),
                    "bookings_pending": int(r["bookings_pending"]), "orders_pending": int(r["orders_pending"]),
                    "team": int(r["team"])}
        if r["branch_id"] is None:
            if page:
                loose.append(page)
            continue
        b = out.setdefault(str(r["branch_id"]), {"id": str(r["branch_id"]), "name": r["name"],
                                                 "place": r["place"] or {}, "where": _where(r["place"]), "pages": []})
        if page:
            b["pages"].append(page)
    items = sorted(out.values(), key=lambda b: b["name"].casefold())
    return {"branches": items, "unassigned": loose}


async def branch_save(conn: AsyncConnection, branch_id: UUID | None, body: BranchIn) -> dict:
    rows = await _call(conn, "SELECT core.org_branch_save(%s, %s, %s, %s, %s) AS id",
                       (branch_id, body.name, body.city, body.district, body.neighborhood))
    return {"ok": True, "id": str(rows[0]["id"])}


async def branch_archive(conn: AsyncConnection, branch_id: UUID) -> dict:
    await _call(conn, "SELECT core.org_branch_archive(%s)", (branch_id,))
    return {"ok": True}


async def branch_assign(conn: AsyncConnection, listing_id: UUID, branch_id: UUID | None) -> dict:
    await _call(conn, "SELECT core.org_branch_assign(%s, %s)", (listing_id, branch_id))
    return {"ok": True}


async def public_branch(conn: AsyncConnection, listing_id: UUID | str) -> dict | None:
    """Sayfanin subesi ve ayni kurumun obur subelerindeki yayindaki sayfalar (043 kurulu degilse None)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.branch_public(%s)", (listing_id,))
            rows = await cur.fetchall()
    except errors.Error:
        return None
    own = next((r for r in rows if r["own"]), None)
    if own is None:
        return None
    return {"name": own["branch"], "where": _where(own["place"]),
            "others": [{"listing_id": str(r["listing_id"]), "title": r["title"], "branch": r["branch"],
                        "where": _where(r["place"])} for r in rows if not r["own"]]}


# ---------------------------------------------------------------------------
# Bayi (044): iki tarafin onayiyla kurulan marka-bayi bagi; bayinin verisi bayide, izni bayinin elinde
# ---------------------------------------------------------------------------
class DealerInviteIn(BaseModel):
    label: Annotated[str, Field(min_length=1, max_length=40)]
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("label")
    @classmethod
    def _label(cls, v: str) -> str:
        return " ".join(v.split())


class LinkShareIn(BaseModel):
    sales: bool
    model_config = ConfigDict(extra="forbid")


class CatalogIn(BaseModel):
    listing_id: UUID | None = None
    model_config = ConfigDict(extra="forbid")


def dealer_invite_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/bayi-davet/{token}"


async def dealer_invite(conn: AsyncConnection, body: DealerInviteIn) -> dict:
    token = secrets.token_urlsafe(24)
    rows = await _call(conn, "SELECT core.org_dealer_invite(%s, %s) AS id", (body.label, token_hash(token)))
    return {"id": str(rows[0]["id"]), "url": dealer_invite_url(token), "expires_days": 14}


async def dealer_peek(conn: AsyncConnection, token: str) -> dict:
    if not 20 <= len(token) <= 64:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT * FROM core.org_dealer_peek(%s)", (token_hash(token),))
    if not rows:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    r = rows[0]
    mine_ = [o for o in await mine(conn) if o["manage"] and not o["pending"] and o["id"] != str(r["brand_id"])]
    return {"brand": r["brand"], "type_label": r["type_label"], "label": r["label"],
            "orgs": [{"id": o["id"], "name": o["name"], "type_label": o["type_label"]} for o in mine_]}


async def dealer_accept(conn: AsyncConnection, token: str, org_id: UUID, *, verified: bool) -> dict:
    _phone(verified, "Bayi olmak")
    if not 20 <= len(token) <= 64:
        raise FlowError("Davet bulunamadı ya da süresi geçti.", 404)
    rows = await _call(conn, "SELECT core.org_dealer_accept(%s, %s) AS id", (token_hash(token), org_id))
    return {"ok": True, "link_id": str(rows[0]["id"])}


async def links(conn: AsyncConnection, org_id: UUID) -> dict:
    """Kurum adina: marka olarak bayiler ve davetler, bayi olarak markalar; marka kataloğu secimi."""
    rows = await _call(conn, "SELECT * FROM core.org_links_list()")
    out: dict = {"dealers": [], "brands": []}
    for r in rows:
        x = {"id": str(r["id"]), "name": r["other_name"], "type_label": r["other_type"], "label": r["label"],
             "status": r["status"], "place": r["place"] or None,
             "since": r["accepted_at"].isoformat() if r["accepted_at"] else None,
             "invite_expires": r["invite_expires"].isoformat() if r["status"] == "invited" and r["invite_expires"] else None,
             "share_sales": bool((r["share"] or {}).get("sales"))}
        if r["orders_30d"] is not None:
            x["sales_30d"] = {"orders": int(r["orders_30d"]), "fulfilled": int(r["fulfilled_30d"])}
        (out["dealers"] if r["side"] == "brand" else out["brands"]).append(x)
    cur = await conn.execute(
        """SELECT o.attributes ->> 'dealer_catalog' AS cat,
                  coalesce((SELECT jsonb_agg(jsonb_build_object('id', l.id, 'title', l.name) ORDER BY l.name)
                              FROM core.nodes l WHERE l.owner_id = o.id AND l.kind = 'listing' AND l.status <> 'archived'
                               AND (l.attributes ? 'order' OR l.attributes ? 'booking')), '[]'::jsonb) AS pages
             FROM core.nodes o WHERE o.id = %s AND o.owner_id = %s""", (org_id, org_id))
    o = await cur.fetchone()
    out["catalog"] = {"listing_id": o["cat"] if o else None, "pages": (o["pages"] if o else [])[:50]}
    return out


async def link_share(conn: AsyncConnection, link_id: UUID, sales: bool) -> dict:
    await _call(conn, "SELECT core.org_link_share(%s, %s)", (link_id, sales))
    return {"ok": True}


async def link_end(conn: AsyncConnection, link_id: UUID) -> dict:
    await _call(conn, "SELECT core.org_link_end(%s)", (link_id,))
    return {"ok": True}


async def catalog_set(conn: AsyncConnection, listing_id: UUID | None) -> dict:
    await _call(conn, "SELECT core.org_dealer_catalog_set(%s)", (listing_id,))
    return {"ok": True}


async def catalog(conn: AsyncConnection, link_id: UUID) -> dict:
    rows = await _call(conn, "SELECT * FROM core.org_dealer_catalog(%s)", (link_id,))
    if not rows:
        return {"items": [], "note": "Marka henüz bir katalog açmadı."}
    r = rows[0]
    return {"brand": r["brand"], "title": r["listing_title"], "items": r["items"] or [],
            "note": "Fiyatlar markanın önerdiği fiyatlardır; kendi sayfandaki fiyatı sen belirlersin."}


async def public_dealers(conn: AsyncConnection, listing_id: UUID | str) -> dict | None:
    """Sayfanin sahibi bir markanin yetkili bayisiyse markalar; markaysa bayilerinin sayfalari (044 yoksa None)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.org_dealer_public(%s)", (listing_id,))
            rows = await cur.fetchall()
    except errors.Error:
        return None
    brands = sorted({r["name"] for r in rows if r["side"] == "brand"})
    dealers = [{"listing_id": str(r["listing_id"]), "name": r["name"], "title": r["title"], "where": r["place"] or None}
               for r in rows if r["side"] == "dealer"]
    return {"brands": brands, "dealers": dealers} if brands or dealers else None
