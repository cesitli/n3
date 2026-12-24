"""Telefon dogrulamasi: SMS ile tek kullanimlik kod (Anayasa 15.3-15.6, Sozlesmeler `verify_phone`).

Akis:
  1. start : numara +90 cep numarasina normalize edilir, 6 haneli kod uretilir, yalniz HMAC'i saklanir,
             SMS saglayicisi metni iletir. Hiz siniri: IP, numara, hesap (gunluk) ve yeniden gonderme araligi.
  2. verify: en son kod, sureli ve en cok N deneme. Dogruysa core.link_phone numarayi hesaba baglar.
             Numara baska bir hesaba aitse hicbir sey degismez; kullaniciya o hesaba gecmek isteyip
             istemedigi sorulur (Anayasa 15.5: birlestirme yalniz onayla).
  3. switch: kullanici onaylarsa o hesaba yeni oturum acilir. merge=True ise bu tarayicidaki misafir isleri
             (talepler, gecmis, hafiza, teklif baglantilari, randevular) o hesaba tasinir (008_merge_guest.sql).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta
from urllib.parse import urlparse
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from app import ratelimit
from app.config import get_settings
from app.db.pool import owner_tx
from app.sms import SmsError, get_sms_provider
from app.tools.dilim1 import normalize_tr_mobile, phone_hmac

log = logging.getLogger("n3.phone")


class PhoneError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def _code_mac(owner_id: UUID, phone_hex: str, code: str) -> str:
    key = get_settings().hmac_key.encode()
    return hmac.new(key, f"otp:{owner_id}:{phone_hex}:{code}".encode(), hashlib.sha256).hexdigest()


def _masked(e164: str) -> str:
    return f"0{e164[3:6]} *** ** {e164[-2:]}"


def place_text(code: str) -> str:
    """Rehberdeki isletmenin cebine giden kod (103): alan kisi neye izin verdigini bilsin. ASCII."""
    b = get_settings().sms_brand
    return f"{b}: isletmenizi rehberde uzerine almak icin kod: {code}. Bu istegi siz yapmadiysaniz kodu kimseye vermeyin."


def sms_text(code: str) -> str:
    """Netgsm OTP hatti Turkce karakter kabul etmez: metin ASCII. Son satir tarayicinin
    kodu kendiliginden doldurmasi icindir (WebOTP: "@alan-adi #kod")."""
    s = get_settings()
    host = urlparse(s.public_base_url).hostname or s.sms_brand
    return f"{s.sms_brand} dogrulama kodunuz: {code}. Kimseyle paylasmayin.\n\n@{host} #{code}"


async def _is_verified(conn, owner_id: UUID) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM core.identities WHERE owner_id = %s AND kind = 'phone' AND verified_at IS NOT NULL LIMIT 1",
        (owner_id,))
    return await cur.fetchone() is not None


async def start(owner_id: UUID, raw_phone: str, ip: str, login_for: UUID | None = None, place: UUID | None = None) -> dict:
    """login_for: iki asamali giriste kodun ait oldugu hesap (kod bu tarayicinin misafir oturumuna baglanir).
    place: kod, rehberdeki isletmenin kendi cebine gider; numara hesaba baglanmaz, yalniz ustlenmeye kanittir (103)."""
    s = get_settings()
    provider = get_sms_provider()
    if provider is None:
        raise PhoneError("Telefon doğrulaması henüz açık değil.", 503)
    try:
        e164 = normalize_tr_mobile(raw_phone)
    except ValueError:
        raise PhoneError("Geçerli bir cep numarası yaz (05xx xxx xx xx).", 422) from None
    ph = phone_hmac(e164).hex()
    await ratelimit.check("otp_ip", ip, s.rate_otp_per_min)
    await ratelimit.check("otp_phone", ph, s.rate_otp_phone_per_hour, window_s=3600)

    remote = getattr(provider, "remote_code", False)   # kodu saglayici uretir ve dogrular (Twilio Verify)
    code = f"{secrets.randbelow(10 ** 6):06d}"
    async with owner_tx(owner_id) as conn:
        if login_for is None and place is None and await _is_verified(conn, owner_id):
            raise PhoneError("Telefonun zaten doğrulanmış.", 409)
        cur = await conn.execute(
            """SELECT count(*) AS n,
                      extract(epoch FROM now() - max(created_at) FILTER (WHERE used_at IS NULL OR NOT %s))::int AS since
                 FROM core.auth_tokens
                WHERE owner_id = %s AND token_type = 'otp' AND created_at > now() - interval '1 day'""",
            (place is not None, owner_id))
        row = await cur.fetchone()
        if row["n"] >= s.otp_daily_per_owner:
            raise PhoneError("Bugün için kod sınırına ulaştın. Yarın tekrar dene.", 429)
        if row["since"] is not None and row["since"] < s.otp_resend_s:
            raise PhoneError(f"Yeni kod için {s.otp_resend_s - row['since']} saniye bekle.", 429)
        # Onceki kodlar gecersiz: her zaman yalniz en son kod calisir.
        await conn.execute(
            """UPDATE core.auth_tokens SET revoked_at = now()
                WHERE owner_id = %s AND token_type = 'otp' AND used_at IS NULL AND revoked_at IS NULL""",
            (owner_id,))
        cur = await conn.execute(
            """INSERT INTO core.auth_tokens (owner_id, token_hash, token_type, meta, max_attempts, expires_at)
               VALUES (%s, %s, 'otp', %s, %s, now() + %s) RETURNING id""",
            (owner_id, hashlib.sha256(secrets.token_bytes(32)).digest(),
             Jsonb({"phone": ph, **({"remote": True} if remote else {"code": _code_mac(owner_id, ph, code)}),
                    **({"login": str(login_for)} if login_for else {}), **({"place": str(place)} if place else {})}),
             s.otp_max_attempts, timedelta(seconds=s.otp_ttl_s)))
        otp_id = (await cur.fetchone())["id"]

    # Platform geneli gunluk SMS tavani (masraf ve kotuye kullanim; N3_SMS_DAILY_MAX). Dolunca kod gitmez.
    if not await ratelimit.allow("sms_day", "all", s.sms_daily_max, window_s=86400):
        log.error("gunluk SMS tavani (%s) doldu; kod gonderilmedi", s.sms_daily_max)
        async with owner_tx(owner_id) as conn:
            await conn.execute("UPDATE core.auth_tokens SET revoked_at = now() WHERE id = %s", (otp_id,))
        raise PhoneError("SMS şu an gönderilemedi. Biraz sonra tekrar dene.", 503)

    # SMS islem disinda gider: saglayici yavaslarsa veritabani baglantisi tutulmaz.
    try:
        ref = await provider.send(e164, place_text(code) if place else sms_text(code))
    except SmsError as e:
        log.error("OTP SMS gonderilemedi (%s): %s", provider.name, e)
        async with owner_tx(owner_id) as conn:
            await conn.execute("UPDATE core.auth_tokens SET revoked_at = now() WHERE id = %s", (otp_id,))
        raise PhoneError("SMS şu an gönderilemedi. Biraz sonra tekrar dene.", 502) from None

    async with owner_tx(owner_id) as conn:
        if remote:
            await conn.execute("UPDATE core.auth_tokens SET meta = meta || %s WHERE id = %s",
                               (Jsonb({"ref": ref}), otp_id))
        await conn.execute(
            """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload, external_ref_id)
               VALUES (%s, 'system', 'sms', 'outbound', 'otp_sent', %s, %s)""",
            (owner_id, Jsonb({"provider": provider.name}), f"{provider.name}:{ref}" if ref else None))
    return {"ok": True, "masked": _masked(e164), "ttl_s": s.otp_ttl_s, "resend_s": s.otp_resend_s}


async def _remote_check(owner_id: UUID, code: str):
    """Kodu saglayici tutuyorsa (Twilio Verify) kontrolu veritabani islemi DISINDA yapar.
    Doner: (auth_tokens.id, True/False/None) ya da None (yerel kod)."""
    provider = get_sms_provider()
    if not getattr(provider, "remote_code", False):
        return None
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute(
            """SELECT id, meta, attempts, max_attempts FROM core.auth_tokens
                WHERE owner_id = %s AND token_type = 'otp' AND used_at IS NULL AND revoked_at IS NULL
                  AND expires_at > now()
                ORDER BY created_at DESC LIMIT 1""",
            (owner_id,))
        row = await cur.fetchone()
    if row is None or not row["meta"].get("ref") or row["attempts"] >= row["max_attempts"]:
        return None
    try:
        return row["id"], await provider.check(row["meta"]["ref"], code)
    except SmsError as e:
        log.error("OTP kontrolu yapilamadi (%s): %s", provider.name, e)
        raise PhoneError("Kod şu an kontrol edilemedi. Biraz sonra tekrar dene.", 502) from None


async def verify(owner_id: UUID, code: str, session_token: str | None = None, remember: bool = True) -> dict:
    """Kodu dener. Yanlis deneme islemle birlikte yazilir (hata firlatmadan once islem kapanir).
    status: linked (bu hesap dogrulandi) | exists (numara baska hesapta) | login (iki asamali giris tamam; token doner)."""
    from app import auth

    s = get_settings()
    fail: PhoneError | None = None
    status = None
    token = None
    remote = await _remote_check(owner_id, code)   # (kod kaydi, sonuc) ya da None
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute(
            """SELECT id, meta, attempts, max_attempts FROM core.auth_tokens
                WHERE owner_id = %s AND token_type = 'otp' AND used_at IS NULL AND revoked_at IS NULL
                  AND expires_at > now()
                ORDER BY created_at DESC LIMIT 1 FOR UPDATE""",
            (owner_id,))
        row = await cur.fetchone()
        if row is None:
            raise PhoneError("Kodun süresi doldu. Yeni kod iste.", 410)
        ph = row["meta"]["phone"]
        if row["meta"].get("remote"):
            if remote is None or remote[0] != row["id"] or remote[1] is None:
                await conn.execute("UPDATE core.auth_tokens SET revoked_at = now() WHERE id = %s", (row["id"],))
                fail = PhoneError("Kodun süresi doldu. Yeni kod iste.", 410)
                ok = None
            else:
                ok = remote[1]
        else:
            ok = hmac.compare_digest(_code_mac(owner_id, ph, code), row["meta"]["code"])
        if ok is None:
            pass
        elif not ok:
            left = row["max_attempts"] - row["attempts"] - 1
            await conn.execute(
                "UPDATE core.auth_tokens SET attempts = attempts + 1, revoked_at = CASE WHEN %s THEN now() END WHERE id = %s",
                (left <= 0, row["id"]))
            fail = (PhoneError("Çok fazla yanlış deneme. Yeni kod iste.", 429) if left <= 0
                    else PhoneError(f"Kod yanlış. {left} deneme hakkın kaldı.", 400))
        else:
            await conn.execute("UPDATE core.auth_tokens SET used_at = now(), attempts = attempts + 1 WHERE id = %s",
                               (row["id"],))
            if row["meta"].get("place"):   # isletmenin numarasi: hesaba baglanmaz, core.guide_claim kullanir
                return {"ok": True, "status": "place"}
            if row["meta"].get("login"):   # iki asamali girisin ikinci adimi
                token = secrets.token_urlsafe(32)
                cur = await conn.execute("SELECT core.login_2fa(%s, %s) AS acc",
                                         (hashlib.sha256(token.encode()).digest(), auth.session_ttl(remember)))
                acc = (await cur.fetchone())["acc"]
                return {"ok": True, "status": "login", "token": token, "owner_id": acc}
            try:
                cur = await conn.execute("SELECT o_status FROM core.link_phone(%s, false, NULL::bytea, %s)",
                                         (bytes.fromhex(ph), timedelta(days=s.verified_session_days)))
            except psycopg.errors.UniqueViolation:
                raise PhoneError("Hesabında başka bir doğrulanmış numara var.", 409) from None
            status = (await cur.fetchone())["o_status"]
            if status == "linked" and session_token:
                # SMS ile yeni dogrulanan oturum 15 dk icinde eski sifre sormadan sifre belirleyebilir
                await conn.execute(
                    """UPDATE core.auth_tokens SET meta = meta || jsonb_build_object('otp_at', now())
                        WHERE owner_id = %s AND token_type = 'session' AND token_hash = %s""",
                    (owner_id, hashlib.sha256(session_token.encode()).digest()))
    if fail:
        raise fail
    out = {"ok": True, "status": status}
    if status == "linked":
        out["needs_password"] = not await auth.has_password(ph)
    return out


async def switch(owner_id: UUID, old_token: str | None, merge: bool = True) -> tuple[str, dict | None, bool, UUID]:
    """Numara baska hesaba aitse, kullanici onayiyla o hesaba yeni oturum.
    (yeni ham token, tasima ozeti, hesapta sifre yok mu). Sifremi unuttum yolu da budur."""
    from app import auth

    s = get_settings()
    token = secrets.token_urlsafe(32)
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute(
            """SELECT meta ->> 'phone' AS ph FROM core.auth_tokens
                WHERE owner_id = %s AND token_type = 'otp' AND revoked_at IS NULL AND NOT meta ? 'place'
                  AND used_at > now() - interval '10 minutes'
                ORDER BY used_at DESC LIMIT 1""",
            (owner_id,))
        row = await cur.fetchone()
        if row is None:
            raise PhoneError("Doğrulamanın süresi doldu. Yeniden kod iste.", 410)
        if await auth.two_factor_for(row["ph"]):
            raise PhoneError("Bu hesapta iki aşamalı giriş açık. Numaran ve şifrenle giriş yap.", 403)
        cur = await conn.execute(
            "SELECT o_status, o_owner_id, o_merge FROM core.link_phone(%s, true, %s, %s, %s)",
            (bytes.fromhex(row["ph"]), hashlib.sha256(token.encode()).digest(),
             timedelta(days=s.verified_session_days), merge))
        res = await cur.fetchone()
        if res["o_status"] != "switched":
            raise PhoneError("Bu numara zaten bu hesapta.", 409)
        if old_token:  # bu tarayicinin misafir oturumu kapanir (veri silinmez)
            await conn.execute(
                "UPDATE core.auth_tokens SET revoked_at = now() WHERE owner_id = %s AND token_type = 'session' AND token_hash = %s",
                (owner_id, hashlib.sha256(old_token.encode()).digest()))
    async with owner_tx(res["o_owner_id"]) as conn:   # 15 dk icinde eski sifre sormadan yeni sifre
        await conn.execute(
            """UPDATE core.auth_tokens SET meta = meta || jsonb_build_object('otp_at', now())
                WHERE owner_id = %s AND token_type = 'session' AND token_hash = %s""",
            (res["o_owner_id"], hashlib.sha256(token.encode()).digest()))
    return token, res["o_merge"], not await auth.has_password(row["ph"]), res["o_owner_id"]
