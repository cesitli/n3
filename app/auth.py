"""Sifreyle giris (028_password_login.sql). Numara bir kez SMS ile dogrulanir, sonra numara + sifre.

- Sifre scrypt ile ozetlenir (standart kutuphane); acik sifre saklanmaz, gunluge yazilmaz.
- Yanlis sifre 5 kez denenirse hesap 15 dakika kilitlenir (veritabaninda); IP basina dakikada sinir (surec ici).
- Iki asamali giris acik hesapta sifre dogruysa SMS kodu gider; kod dogrulaninca oturum acilir (core.login_2fa).
  Bu hesaplarda yalniz SMS koduyla giris (sifremi unuttum yolu) kapalidir.
- Sifremi unuttum: SMS koduyla giris (phone.switch) yapilir; boyle acilan oturum 15 dakika icinde eski sifreyi
  sormadan yeni sifre belirleyebilir.
- "Beni hatirla" isaretli degilse oturum 1 gun surer ve cerez tarayici kapaninca silinir.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
from datetime import timedelta
from uuid import UUID

from app import phone, ratelimit
from app.config import get_settings
from app.db.pool import anon_tx, owner_tx
from app.tools.dilim1 import normalize_tr_mobile, phone_hmac

_N, _R, _P = 2 ** 14, 8, 1
PW_MIN, PW_MAX = 8, 128
SHORT_SESSION = timedelta(days=1)


class AuthError(phone.PhoneError):
    pass


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(_N, _R, _P, base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def check_password(pw: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(base64.b64decode(dk)))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


_DUMMY: str | None = None


def _dummy() -> str:
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_urlsafe(12))
    return _DUMMY


def _check_new(pw: str) -> None:
    if not PW_MIN <= len(pw) <= PW_MAX:
        raise AuthError(f"Şifre en az {PW_MIN} karakter olmalı.", 422)
    if len(set(pw)) < 3:
        raise AuthError("Bu şifre çok kolay tahmin edilir. Başka bir şifre seç.", 422)


def session_ttl(remember: bool) -> timedelta:
    return timedelta(days=get_settings().verified_session_days) if remember else SHORT_SESSION


async def has_password(phone_hex: str) -> bool:
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT o_pw_hash FROM core.login_lookup(%s)", (bytes.fromhex(phone_hex),))
        row = await cur.fetchone()
    return bool(row and row["o_pw_hash"])


async def two_factor_for(phone_hex: str) -> bool:
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT o_two_factor FROM core.login_lookup(%s)", (bytes.fromhex(phone_hex),))
        row = await cur.fetchone()
    return bool(row and row["o_two_factor"])


async def login(guest_owner: UUID, raw_phone: str, password: str, remember: bool, ip: str) -> dict:
    """{status: 'ok', token} ya da iki asamada {status: 'code', masked, ...} (kod bu tarayiciya baglidir)."""
    await ratelimit.check("login_ip", ip, 10)
    wrong = AuthError("Numara ya da şifre yanlış.", 401)
    try:
        e164 = normalize_tr_mobile(raw_phone)
    except ValueError:
        raise wrong from None
    h = phone_hmac(e164)
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT * FROM core.login_lookup(%s)", (h,))
        acc = await cur.fetchone()
    if acc is None or not acc["o_pw_hash"]:
        await asyncio.to_thread(check_password, password, _dummy())  # sure farki hesap varligini sizdirmasin
        raise wrong
    if acc["o_locked"]:
        raise AuthError("Çok fazla yanlış deneme. 15 dakika sonra tekrar dene ya da SMS koduyla gir.", 429)
    ok = await asyncio.to_thread(check_password, password, acc["o_pw_hash"])
    token = secrets.token_urlsafe(32)
    direct = ok and not acc["o_two_factor"]
    async with anon_tx() as conn:
        cur = await conn.execute("SELECT core.login_result(%s, %s, %s, %s) AS ok",
                                 (acc["o_owner_id"], ok, hashlib.sha256(token.encode()).digest() if direct else None,
                                  session_ttl(remember)))
        res = (await cur.fetchone())["ok"]
    if not ok or not res:
        raise wrong
    if direct:
        return {"status": "ok", "token": token, "owner_id": acc["o_owner_id"]}
    r = await phone.start(guest_owner, e164, ip, login_for=acc["o_owner_id"])
    return {"status": "code", **r}


async def set_password(owner_id: UUID, token: str | None, new: str, current: str | None) -> None:
    _check_new(new)
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute("SELECT pw_hash FROM core.credentials WHERE owner_id = %s FOR UPDATE", (owner_id,))
        row = await cur.fetchone()
        if row:
            fresh = await conn.execute(
                """SELECT 1 FROM core.auth_tokens
                    WHERE owner_id = %s AND token_type = 'session' AND token_hash = %s
                      AND (meta ->> 'otp_at')::timestamptz > now() - interval '15 minutes'""",
                (owner_id, hashlib.sha256((token or "").encode()).digest()))
            if await fresh.fetchone() is None:
                if not current or not await asyncio.to_thread(check_password, current, row["pw_hash"]):
                    raise AuthError("Mevcut şifren yanlış. Unuttuysan çıkış yapıp SMS koduyla gir.", 403)
        h = await asyncio.to_thread(hash_password, new)
        await conn.execute(
            """INSERT INTO core.credentials (owner_id, pw_hash) VALUES (%s, %s)
               ON CONFLICT (owner_id) DO UPDATE SET pw_hash = EXCLUDED.pw_hash, failed = 0, locked_until = NULL,
                                                   updated_at = now()""",
            (owner_id, h))
        await conn.execute(
            """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s, 'user', 'app', 'inbound', 'password_set', '{}'::jsonb)""", (owner_id,))


async def set_two_factor(owner_id: UUID, on: bool, password: str) -> None:
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute("SELECT pw_hash FROM core.credentials WHERE owner_id = %s FOR UPDATE", (owner_id,))
        row = await cur.fetchone()
        if row is None:
            raise AuthError("Önce bir şifre belirle.", 409)
        if not await asyncio.to_thread(check_password, password, row["pw_hash"]):
            raise AuthError("Şifren yanlış.", 403)
        await conn.execute("UPDATE core.credentials SET two_factor = %s, updated_at = now() WHERE owner_id = %s",
                           (on, owner_id))
        await conn.execute(
            """INSERT INTO core.events (owner_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s, 'user', 'app', 'inbound', 'two_factor_set', %s::jsonb)""",
            (owner_id, '{"on": %s}' % ("true" if on else "false")))


async def account(conn, owner_id: UUID) -> dict:
    cur = await conn.execute("SELECT two_factor FROM core.credentials WHERE owner_id = %s", (owner_id,))
    row = await cur.fetchone()
    cur = await conn.execute(
        """SELECT count(*) AS n FROM core.auth_tokens
            WHERE owner_id = %s AND token_type = 'session' AND revoked_at IS NULL AND expires_at > now()""",
        (owner_id,))
    return {"has_password": row is not None, "two_factor": bool(row and row["two_factor"]),
            "sessions": int((await cur.fetchone())["n"])}


async def logout_others(owner_id: UUID, token: str | None) -> int:
    """Bu cihaz disindaki tum oturumlari kapatir."""
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute(
            """UPDATE core.auth_tokens SET revoked_at = now()
                WHERE owner_id = %s AND token_type = 'session' AND revoked_at IS NULL AND token_hash <> %s""",
            (owner_id, hashlib.sha256((token or "").encode()).digest()))
        return cur.rowcount


async def logout(owner_id: UUID, token: str | None) -> None:
    if not token:
        return
    async with owner_tx(owner_id) as conn:
        await conn.execute(
            "UPDATE core.auth_tokens SET revoked_at = now() WHERE owner_id = %s AND token_type = 'session' AND token_hash = %s",
            (owner_id, hashlib.sha256(token.encode()).digest()))


# ---------------------------------------------------------------------------
# Cihazlar: her oturum bir cihazdir. Yalniz kaba etiket tutulur ("iPhone · Safari"); tam tarayici
# kimligi ve IP saklanmaz (KVKK: gerektigi kadar veri).
# ---------------------------------------------------------------------------
def device_label(ua: str | None) -> str:
    u = (ua or "").lower()
    os_ = ("iPhone" if "iphone" in u else "iPad" if "ipad" in u else "Android" if "android" in u
           else "Windows" if "windows" in u else "Mac" if "macintosh" in u or "mac os" in u
           else "Linux" if "linux" in u else "Bilinmeyen cihaz")
    br = ("Samsung Internet" if "samsungbrowser" in u else "Edge" if "edg/" in u else "Opera" if "opr/" in u
          else "Firefox" if "firefox" in u or "fxios" in u else "Chrome" if "chrome" in u or "crios" in u
          else "Safari" if "safari" in u else None)
    return f"{os_} · {br}" if br else os_


async def tag_session(owner_id: UUID, token: str, ua: str | None) -> None:
    async with owner_tx(owner_id) as conn:
        await conn.execute(
            """UPDATE core.auth_tokens SET meta = meta || jsonb_build_object('device', %s::text)
                WHERE owner_id = %s AND token_type = 'session' AND token_hash = %s""",
            (device_label(ua), owner_id, hashlib.sha256(token.encode()).digest()))


async def devices(owner_id: UUID, token: str | None) -> list[dict]:
    me = hashlib.sha256((token or "").encode()).digest()
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute(
            """SELECT id, meta ->> 'device' AS device, created_at, coalesce(last_seen_at, created_at) AS seen,
                      expires_at, token_hash = %s AS current
                 FROM core.auth_tokens
                WHERE owner_id = %s AND token_type = 'session' AND revoked_at IS NULL AND expires_at > now()
                ORDER BY current DESC, seen DESC LIMIT 50""",
            (me, owner_id))
        rows = await cur.fetchall()
    return [{"id": str(r["id"]), "device": r["device"] or "Bilinmeyen cihaz", "since": r["created_at"].isoformat(),
             "seen": r["seen"].isoformat(), "current": r["current"],
             "remembered": (r["expires_at"] - r["created_at"]) > SHORT_SESSION + timedelta(hours=1)} for r in rows]


async def logout_device(owner_id: UUID, session_id: UUID) -> bool:
    async with owner_tx(owner_id) as conn:
        cur = await conn.execute(
            """UPDATE core.auth_tokens SET revoked_at = now()
                WHERE owner_id = %s AND id = %s AND token_type = 'session' AND revoked_at IS NULL""",
            (owner_id, session_id))
        return cur.rowcount > 0
