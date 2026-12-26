"""Gizli metni sifreli saklama (Anayasa 8.7): AES-256-GCM, veritabani yalniz sifreli degeri gorur.

Anahtar N3_SEAL_KEY'den turetilir (en az 32 karakter); yazilmamissa N3_HMAC_KEY'den. Degerin ilk bayti hangisi
oldugunu soyler: sonradan N3_SEAL_KEY eklenince eski kayitlar da acilir. Baglam (aad) degeri kaydina baglar:
bir siparisin sifreli adresi baska siparise tasinirsa acilmaz.
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache

from app.config import get_settings

log = logging.getLogger("n3.seal")
_FROM_HMAC, _FROM_SEAL = 1, 2
_NONCE = 12


class SealError(Exception):
    """Deger acilamadi: anahtar degismis ya da kayit bozuk."""


def _secret(version: int) -> str:
    s = get_settings()
    return s.seal_key if version == _FROM_SEAL else s.hmac_key if version == _FROM_HMAC else ""


@lru_cache(maxsize=4)
def _cipher(secret: str):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return AESGCM(HKDF(algorithm=SHA256(), length=32, salt=None, info=b"n3/seal/v1").derive(secret.encode()))


def _version() -> int:
    return _FROM_SEAL if get_settings().seal_key else _FROM_HMAC


@lru_cache(maxsize=1)
def _installed() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        log.error("cryptography kurulu degil (pip install -e .): sifreli saklama kapali")
        return False
    return True


def ready() -> bool:
    """Sifreleme kullanilabilir mi. Degilse gizli bilgi hic sorulmaz; acik metin olarak saklanmaz."""
    return len(_secret(_version())) >= 32 and _installed()


def seal(text: str, context: str) -> bytes:
    if not ready():
        raise SealError("sifreleme anahtari yok")
    v, nonce = _version(), os.urandom(_NONCE)
    return bytes([v]) + nonce + _cipher(_secret(v)).encrypt(nonce, text.encode("utf-8"), context.encode())


def unseal(value: bytes, context: str) -> str:
    from cryptography.exceptions import InvalidTag

    value = bytes(value)
    secret = _secret(value[0]) if len(value) > _NONCE + 1 else ""
    if len(secret) < 32:
        raise SealError("anahtar yok")
    try:
        return _cipher(secret).decrypt(value[1:_NONCE + 1], value[_NONCE + 1:], context.encode()).decode("utf-8")
    except InvalidTag as e:
        raise SealError("deger acilamadi") from e
