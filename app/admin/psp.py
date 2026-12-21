"""Yonetim: odeme kuruluslari (veritabani: 073_payment_settings.sql; sozluk: db/seed/payments.json).

- Ayar (asil, yedek, acik/kapali, test modu, odeme sekilleri) veridir; bir finans yoneticisi onerir, baskasi onaylar.
  Acik kurulusu kapatmak tek kisiyle olur.
- Gizli anahtarlar .env'de kalir. Ekrana degerleri hic gitmez; yalniz hangi ayarin tanimli ya da eksik oldugu.
- Baglanti denemesi kurulusa olmayan bir siparisi sorar: para ve siparis olusmaz, yalniz anahtarlar sinanir.
- Dogrudan havale (074): "transfer" bolumu sirketin banka hesabidir; ayni oneri ve onay kurali gecerlidir.
- Odeme adimi ayari core.payment_settings() ile okur; onayli ayar yoksa .env (N3_PSP) gecerlidir.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from typing import Annotated

import httpx
from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import payments
from app.admin import _q, _Reason, roles as my_roles
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.config import get_settings

log = logging.getLogger("n3.admin.psp")
Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,19}$")]
# Kurulus basina .env ayarlari (gizli degerler; ekranda yalniz adi ve tanimli olup olmadigi)
ENV_KEYS = {"paytr": ("paytr_merchant_id", "paytr_merchant_key", "paytr_merchant_salt"),
            "iyzico": ("iyzico_api_key", "iyzico_secret_key")}


class ProviderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: Annotated[bool, Field(strict=True)]
    test_mode: Annotated[bool, Field(strict=True)]
    methods: Annotated[list[Key], Field(max_length=10)]


class TransferIn(BaseModel):
    """Sirketin havale hesabi. qr: hesabin bankasinin verdigi karekodun goruntusu (tarayicida kucuk PNG'ye cevrilir)."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    enabled: Annotated[bool, Field(strict=True)]
    iban: Annotated[str, Field(max_length=60)]
    holder: Annotated[str, Field(max_length=140)]
    bank: Annotated[str, Field(max_length=80)]
    wait_days: Annotated[int, Field(strict=True)]
    qr: Annotated[str | None, Field(max_length=90_000)] = None

    @field_validator("iban")
    @classmethod
    def _iban(cls, v: str) -> str:
        return re.sub(r"[\s.\-]", "", v).upper()

    @field_validator("holder", "bank")
    @classmethod
    def _txt(cls, v: str) -> str:
        v = " ".join(v.split())
        if v:
            _check_text(v)
        return v


class PaymentRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    primary: Key
    backup: Key | None
    providers: Annotated[dict[Key, ProviderIn], Field(min_length=1, max_length=20)]
    transfer: TransferIn | None = None


class PaymentProposeIn(_Reason):
    rules: PaymentRules
    reason: Annotated[str, Field(min_length=3, max_length=300)]


def supported(key: str) -> tuple[str, ...]:
    """Adaptorun bugun calistirabildigi odeme sekilleri (sozlukte daha fazlasi yazili olabilir)."""
    return tuple(getattr(payments, "CAPABILITIES", {}).get(key, ("card",) if key in payments.NAMES else ()))


def env_test(key: str) -> bool | None:
    """Ortami .env'nin belirledigi kurulusta test ortami mi (iyzico: adres ve anahtar); digerlerinde None."""
    return "sandbox" in get_settings().iyzico_base_url.lower() if key == "iyzico" else None


def env_rules(catalog: dict) -> dict:
    """Onayli ayar yokken gecerli olan .env secimi, ayni bicimde. Oneri formu da bununla acilir."""
    s = get_settings()
    psp = (s.psp or "off").lower()
    keys = sorted(catalog["providers"], key=lambda k: (k != psp, payments.NAMES.index(k) if k in payments.NAMES else 99, k))
    return {"primary": keys[0], "backup": keys[1] if len(keys) > 1 else None,
            "providers": {k: {"enabled": k == psp, "test_mode": s.psp_test_mode if env_test(k) is None else env_test(k),
                              "methods": ["card"]} for k in keys}}


def problems(key: str, label: str, p: dict) -> list[str]:
    """Bu ayarla odeme alinmasini engelleyen eksikler."""
    s = get_settings()
    out = []
    if key not in payments.NAMES or key not in ENV_KEYS:
        return [f"{label} için kod bağlantısı henüz yok."]
    if missing := [k for k in ENV_KEYS[key] if not getattr(s, k)]:
        out.append("Sunucudaki .env dosyasında eksik: " + ", ".join("N3_" + k.upper() for k in missing) + ".")
    test = env_test(key)
    if test is not None and test != p["test_mode"]:
        out.append(f"Sunucudaki adres {'deneme (sandbox)' if test else 'canlı'} ortamı gösteriyor, ayar ise "
                   f"{'test' if p['test_mode'] else 'canlı'}. İkisi aynı olmalı (N3_IYZICO_BASE_URL ve anahtarlar).")
    return out


def server_note() -> str | None:
    """Kurulustan bagimsiz eksik: odeme sonucunu yazan veritabani baglantisi (n3_payments)."""
    if get_settings().payments_database_url:
        return None
    return "Sunucuda ödeme sonucunu yazan bağlantı tanımlı değil (N3_PAYMENTS_DATABASE_URL). Tanımlanana kadar ödeme alınsa bile kredi yüklenmez."


def _role(rules: dict, key: str) -> str | None:
    return "primary" if rules["primary"] == key else "backup" if rules["backup"] == key else None


def _state(key: str, rules: dict, bad: list[str]) -> dict:
    p, role = rules["providers"].get(key), _role(rules, key)
    if not p or not p["enabled"] or not role:
        return {"level": "off", "label": "Kapalı"}
    if bad:
        return {"level": "bad", "label": "Açık ama hazır değil"}
    if p["test_mode"]:
        return {"level": "test", "label": "Test modunda"}
    return {"level": "ok", "label": "Açık" if role == "primary" else "Yedekte hazır"}


def iban_ok(iban: str) -> bool:
    """TR IBAN bicimi ve saglamasi (ISO 13616)."""
    return bool(re.fullmatch(r"TR[0-9]{24}", iban)) and int(iban[4:] + "2927" + iban[2:4]) % 97 == 1


def rows(rules: dict, cat: dict, base: dict | None = None) -> list[dict]:
    """Kuralin okunur satirlari; base verilirse degisen satirda eski deger de gelir."""
    name = lambda k: cat["providers"].get(k, {}).get("label", k) if k else "yok"      # noqa: E731

    def one(r: dict) -> dict[str, str]:
        out = {"Asıl kuruluş": name(r["primary"]), "Yedek kuruluş": name(r["backup"])}
        for k in cat["providers"]:
            p = r["providers"].get(k)
            out[name(k)] = "kapalı" if not p or not p["enabled"] else " · ".join(
                ["açık", "test modu" if p["test_mode"] else "canlı", *(cat["methods"].get(m, {}).get("label", m) for m in p["methods"])])
        if t := r.get("transfer"):
            from app.credit.transfer import iban_text
            out |= {"Doğrudan havale": "açık" if t["enabled"] else "kapalı", "Alıcı": t["holder"], "IBAN": iban_text(t["iban"]), "Banka": t["bank"],
                    "Havale bekleme süresi": f"{t['wait_days']} gün",
                    "Banka karekodu": "var" if t.get("qr") else "yok"}
        return out

    now, old = one(rules), one(base) if base else {}
    if base and (rules.get("transfer") or {}).get("qr") and (base.get("transfer") or {}).get("qr") not in (None, rules["transfer"]["qr"]):
        now["Banka karekodu"] = "değişti"
    return [{"label": k, "value": v, **({"before": old.get(k, "yok")} if base and old.get(k) != v else {})} for k, v in now.items()]


def warnings(rules: dict, cat: dict) -> list[str]:
    """Onerene ve onaylayana gosterilen uyarilar (kural gecerlidir ama sonucu bilinmeli)."""
    on = {k: p for k, p in rules["providers"].items() if p["enabled"]}
    label = {k: v["label"] for k, v in cat["providers"].items()}
    transfer = bool((rules.get("transfer") or {}).get("enabled"))
    out = [] if on or transfer else ["Bütün kuruluşlar ve havale kapalı: kimse kredi yükleyemez."]
    if transfer:
        out.append("Havaleler bu hesaba gelir. IBAN'ın ve alıcı adının şirketin banka hesabıyla aynı olduğunu bankadan denetle.")
        if not any("card" in p["methods"] for p in on.values()):
            out.append("Hiçbir kuruluşta kart açık değil: müşteriye yalnız havale görünür.")
    if on and (note := server_note()):
        out.append(note)
    for k, p in on.items():
        if p["test_mode"]:
            out.append(f"{label.get(k, k)} test modunda: para çekilmez ama kredi yüklenir. Bu yüzden yalnız yöneticiler ödeme yapabilir.")
        out += [f"{label.get(k, k)}: {x}" for x in problems(k, label.get(k, k), p)]
    return out


async def view(conn: AsyncConnection) -> dict | None:
    """Ekranin odeme bolumu (finance). 073 kurulmamissa None: bolum hic gorunmez."""
    if not (await _q(conn, "SELECT to_regprocedure('core.admin_payment_settings()') IS NOT NULL AS ok"))[0]["ok"]:
        return None
    s = (await _q(conn, "SELECT core.admin_payment_settings() AS s"))[0]["s"]
    cat, cfg = s["catalog"], get_settings()
    rules = s["rules"] if s["active"] else env_rules(cat)
    base = cfg.public_base_url.rstrip("/")
    providers = []
    for k in sorted(cat["providers"], key=lambda k: ({"primary": 0, "backup": 1}.get(_role(rules, k), 2), k)):
        c, p = cat["providers"][k], rules["providers"].get(k) or {"enabled": False, "test_mode": False, "methods": []}
        bad, act = problems(k, c["label"], p), s["activity"].get(k) or {}
        can = supported(k)
        providers.append({
            "key": k, "label": c["label"], "role": _role(rules, k), "state": _state(k, rules, [*bad, *filter(None, [server_note()])]), "problems": bad,
            "keys": [{"name": "N3_" + e.upper(), "set": bool(getattr(cfg, e))} for e in ENV_KEYS.get(k, ())],
            "methods": [{"id": m, "label": cat["methods"][m]["label"], "ready": m in can} for m in c["methods"]],
            "env_test": env_test(k), "callback_url": f"{base}/v1/payments/callback/{k}",
            "last_paid_at": act.get("last_paid_at"), "paid": act.get("paid", 0), "failed": act.get("failed", 0)})
    pend = s["pending"]
    return {"active": s["active"], "version": s["version"], "fake": (cfg.psp or "").lower() == "fake", "rules": rules,
            "rows": rows(rules, cat), "providers": providers, "note": server_note(),
            "transfer": await _transfer(conn, rules),
            "pending": pend and {"seen": pend["at"], "at": pend["at"], "by": pend.get("by_name") or "Adı yazılmamış yönetici",
                                 "mine": bool(pend["mine"]), "reason": pend.get("reason"), "rules": pend["rules"],
                                 "rows": rows(pend["rules"], cat, rules), "warnings": warnings(pend["rules"], cat)}}


async def _transfer(conn: AsyncConnection, rules: dict) -> dict | None:
    """Dogrudan havale bolumu: bekleyen havaleler ve iadeler, form icin onerilen alici adi. 074 kurulmamissa None."""
    if not (await _q(conn, "SELECT to_regprocedure('core.admin_transfers()') IS NOT NULL AS ok"))[0]["ok"]:
        return None
    from app.credit.transfer import waiting
    from app.legal import company
    return {"open": bool((rules.get("transfer") or {}).get("enabled")), "holder": company().get("unvan") or "", **await waiting(conn)}


def _check_transfer(t: TransferIn) -> None:
    if not iban_ok(t.iban):
        raise FlowError("IBAN hatalı: TR ile başlayan 26 haneyi bankadaki gibi yaz.", 422)
    if len(t.holder) < 2 or len(t.bank) < 2:
        raise FlowError("Alıcı adını (şirket unvanı) ve banka adını yaz.", 422)
    if not 1 <= t.wait_days <= 14:
        raise FlowError("Havale bekleme süresi 1 ile 14 gün arasında olmalı.", 422)
    if t.qr is not None:
        head, _, data = t.qr.partition(",")
        try:
            ok = head == "data:image/png;base64" and base64.b64decode(data, validate=True).startswith(b"\x89PNG\r\n\x1a\n")
        except (binascii.Error, ValueError):
            ok = False
        if not ok:
            raise FlowError("Karekod görüntüsü okunamadı; PNG ya da JPG bir görsel seç.", 422)


def check_rules(r: PaymentRules) -> dict:
    """Cekirdek de denetler; burada neyin neden olmadigi soylenir."""
    if r.backup == r.primary:
        raise FlowError("Asıl ve yedek kuruluş aynı olamaz.", 422)
    for k, p in r.providers.items():
        if not p.enabled:
            continue
        if k not in (r.primary, r.backup):
            raise FlowError("Açık kuruluş asıl ya da yedek olarak seçilmeli.", 422)
        if not p.methods:
            raise FlowError("Açık kuruluşta en az bir ödeme şekli seç.", 422)
        if set(p.methods) - set(supported(k)):
            raise FlowError("Seçtiğin ödeme şekli bu kuruluşta henüz çalışmıyor.", 422)
    if r.transfer:
        _check_transfer(r.transfer)
    out = r.model_dump()
    if r.transfer is None:
        del out["transfer"]
    return out


async def propose(conn: AsyncConnection, body: PaymentProposeIn) -> dict:
    await _q(conn, "SELECT core.admin_payment_propose(%s::jsonb, %s)", (json.dumps(check_rules(body.rules)), body.reason))
    return {"ok": True}


async def decide(conn: AsyncConnection, seen: str, accept: bool, reason: str | None) -> dict:
    return {"ok": True, "status": (await _q(conn, "SELECT core.admin_payment_decide(%s, %s, %s) AS st", (seen, accept, reason)))[0]["st"]}


async def close(conn: AsyncConnection, key: str, reason: str) -> dict:
    await _q(conn, "SELECT core.admin_payment_close(%s, %s)", (key, reason))
    return {"ok": True}


async def need_finance(conn: AsyncConnection) -> None:
    if "finance" not in await my_roles(conn):
        raise FlowError("Bu işlem için yönetici yetkin yok.", 403)


async def check(key: str, client: httpx.AsyncClient | None = None) -> dict:
    """Baglantiyi sina: rastgele (var olmayan) siparis sorulur. Anahtar kabul edildiyse kurulus "boyle odeme yok" der.
    ok: anahtarlar kabul edildi; degilse text nedenini soyler. Kurulusun yaniti gunluge kisaltilarak yazilir."""
    s = get_settings()
    if key not in ENV_KEYS:
        raise FlowError("Bu kuruluş için bağlantı denemesi yok.", 404)
    if not payments.configured(key):
        return {"ok": False, "text": "Anahtarlar sunucuda tanımlı değil; deneme yapılamadı."}
    oid = payments.new_merchant_oid()
    own = client or httpx.AsyncClient(timeout=15.0)
    try:
        if key == "paytr":
            from app.payments.paytr import _sign
            r = await own.post(s.paytr_base_url.rstrip("/") + "/odeme/durum-sorgu", data={
                "merchant_id": s.paytr_merchant_id, "merchant_oid": oid,
                "paytr_token": _sign(s.paytr_merchant_key, s.paytr_merchant_id + oid + s.paytr_merchant_salt)})
            d = r.json()
            code, msg = str(d.get("err_no") or ""), str(d.get("err_msg") or "")
            good = d.get("status") == "success" or code == "004"        # 004: bu siparisle basarili odeme yok
        else:
            from app.payments.iyzico import auth_headers
            path = "/payment/detail"
            body = json.dumps({"locale": "tr", "paymentConversationId": oid}, separators=(",", ":"))
            r = await own.post(s.iyzico_base_url.rstrip("/") + path, content=body.encode(),
                               headers=auth_headers(s.iyzico_api_key, s.iyzico_secret_key, path, body))
            d = r.json()
            code, msg = str(d.get("errorCode") or ""), str(d.get("errorMessage") or "")
            # 1000-1009: imza, anahtar ya da yetki hatasi (docs.iyzico.com, hata kodlari). 5xxx: odeme kaydi yok.
            good = d.get("status") == "success" or code.startswith("5")
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        log.warning("odeme kurulusu baglanti denemesi psp=%s: %s", key, type(e).__name__)
        return {"ok": False, "text": "Kuruluşa ulaşılamadı ya da beklenmeyen yanıt geldi. Biraz sonra yeniden dene."}
    finally:
        if client is None:
            await own.aclose()
    if good:
        return {"ok": True, "text": "Bağlantı çalışıyor, anahtarlar kabul edildi."}
    log.warning("odeme kurulusu baglanti denemesi psp=%s kod=%s %s", key, code, msg[:200])
    return {"ok": False, "text": f"Kuruluş isteği kabul etmedi: {msg[:200] or 'neden bildirilmedi'}" + (f" (kod {code})" if code else "")}
