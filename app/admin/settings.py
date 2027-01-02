"""Yonetim: kullanicilar ve ayarlar (veritabani: 069_admin_settings.sql; kurallar 017 ve 055'te).

- Yoneticiler (owner): listele, tam numara ya da hesap kimligiyle tek kisi bul, rollerini ayarla, cikar. Ada gore
  arama ve kullanici listesi yoktur; kimse kendi yetkisini degistiremez.
- Fiyatlar ve kredi politikasi (finance): oner, baska bir finans yoneticisi olarak onayla ya da reddet, fiyati kapat.
  Kalemler sozlukten gelir (sahipsiz `price` dugumleri); burada kalem adi gecmez.
- Odeme kuruluslari (finance) app/admin/psp.py'de, kredi paketleri app/admin/packages.py'dedir; ekrana buradan eklenir.
- Her islem cekirdekte denetlenir ve denetim izine yazilir. Model bu modulde cagrilmaz.
"""
from __future__ import annotations

import json
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from app import actions, catalog
from app.admin import invoices as admin_invoices, packages, payreq, psp
from app.admin import ROLE_HELP, ROLE_LABELS, _q, _Reason, roles as my_roles
from app.agent.flow import FlowError
from app.cashbook import tl
from app.credit import rule_text
from app.results import SOURCE_NOUN
from app.tools.dilim1 import normalize_tr_mobile, phone_hmac

MAX_KURUS = 10_000_000
Kurus = Annotated[int, Field(strict=True, ge=1, le=MAX_KURUS)]
Why = Annotated[str, Field(min_length=3, max_length=300)]
Role = Literal["trust", "catalog", "finance", "owner"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Yoneticiler -------------------------------------------------------------
class LookupIn(_In):
    """Telefon ya da hesap kimligi (tam eslesme). Govdede gelir: numara adrese ve erisim gunlugune dusmez."""
    query: Annotated[str, Field(min_length=3, max_length=60)]


class RolesIn(_Reason):
    roles: Annotated[list[Role], Field(max_length=4)]    # bos: yoneticiligi kaldir
    reason: Why


# --- Fiyat kurali (cekirdekteki core.credit_rule_valid ile ayni bicim) --------
class _Rule(_In):
    """free_first (090): her hesap bu kalemden ilk X ucreti odemez; yazilmazsa ucretsiz hak yoktur."""
    free_first: Annotated[int, Field(strict=True, ge=1, le=1000)] | None = None

    @model_serializer(mode="wrap")
    def _plain(self, nxt):
        return {k: v for k, v in nxt(self).items() if k != "free_first" or v is not None}


class FixedRule(_Rule):
    kind: Literal["fixed"]
    amount_kurus: Kurus


class PercentRule(_Rule):
    kind: Literal["percent"]
    bps: Annotated[int, Field(strict=True, ge=1, le=10_000)]
    min_kurus: Kurus
    max_kurus: Kurus

    @model_validator(mode="after")
    def _order(self):
        if self.min_kurus > self.max_kurus:
            raise ValueError("alt sinir ust sinirdan buyuk olamaz")
        return self


class ByKeyRule(_Rule):
    kind: Literal["by_key"]
    field: Literal["type_key", "source", "resource"]
    amounts: Annotated[dict[Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.:-]{0,79}$")], Kurus],
                       Field(min_length=1, max_length=500)]
    default_kurus: Kurus | None


class PriceProposeIn(_Reason):
    rule: Annotated[FixedRule | PercentRule | ByKeyRule, Field(discriminator="kind")]
    reason: Why


class CloseIn(_Reason):
    reason: Why


class SettingDecideIn(_Reason):
    accept: bool
    seen: Annotated[str, Field(min_length=10, max_length=60)]    # ekranda gorulen onerinin zamani
    reason: Annotated[str | None, Field(max_length=300)] = None


# --- Kredi politikasi --------------------------------------------------------
Limit = Annotated[int, Field(strict=True, ge=100, le=10_000_000_000)]


class PolicyRules(_In):
    """Paketler disindaki kosullar; paketler ayri bolumde duzenlenir (app/admin/packages.py)."""
    max_topup_kurus: Annotated[int, Field(strict=True, ge=100, le=100_000_000)]
    daily_topup_kurus: Limit
    monthly_topup_kurus: Limit
    max_balance_kurus: Limit
    refund_window_days: Annotated[int, Field(strict=True, ge=0, le=3650)]
    refunds_per_month: Annotated[int, Field(strict=True, ge=0, le=100)]
    lot_valid_days: Annotated[int, Field(strict=True, ge=30, le=3650)] | None
    vat_rate: Annotated[float, Field(ge=0, lt=1)]
    terms_version: Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[\w .:-]+$")]
    payment_ttl_minutes: Annotated[int, Field(strict=True, ge=5, le=1440)]
    hold_default_hours: Annotated[int, Field(strict=True, ge=1, le=2160)]


class PolicyProposeIn(_Reason):
    rules: PolicyRules
    reason: Why


# Politika alanlari: ekran formu ve fark listesini buradan cizer (birim: degerin nasil yazilip gosterilecegi).
POLICY_FIELDS: tuple[dict, ...] = (
    {"key": "max_topup_kurus", "label": "Tek yüklemede en çok", "unit": "tl"},
    {"key": "daily_topup_kurus", "label": "Günde en çok yükleme", "unit": "tl"},
    {"key": "monthly_topup_kurus", "label": "Ayda en çok yükleme", "unit": "tl"},
    {"key": "max_balance_kurus", "label": "Hesapta en çok bakiye", "unit": "tl"},
    {"key": "refund_window_days", "label": "Karta iade süresi", "unit": "gün", "help": "Yüklemeden sonra kaç gün."},
    {"key": "refunds_per_month", "label": "Ayda en çok karta iade", "unit": "kez"},
    {"key": "lot_valid_days", "label": "Kredinin geçerlilik süresi", "unit": "gün", "empty": "süresiz", "help": "Boş bırakırsan süresiz."},
    {"key": "vat_rate", "label": "KDV oranı", "unit": "%"},
    {"key": "payment_ttl_minutes", "label": "Ödeme sayfası açık kalma süresi", "unit": "dakika"},
    {"key": "hold_default_hours", "label": "Ayrılan kredi en çok beklesin", "unit": "saat"},
    {"key": "terms_version", "label": "Yasal metin sürümü", "unit": "text", "help": "Yasal sayfalarda görünen sürüm adı."},
)


def _show(f: dict, v) -> str:
    if v is None:
        return f.get("empty", "yok")
    if f["unit"] == "tl":
        return tl(int(v))
    if f["unit"] == "%":
        return "%" + f"{round(float(v) * 100, 2):g}".replace(".", ",")
    return str(v) if f["unit"] == "text" else f"{v} {f['unit']}"


def policy_rows(rules: dict | None, base: dict | None = None) -> list[dict]:
    """Politikanin okunur satirlari; base verilirse degisen satirlarda eski deger de gelir."""
    out = []
    for f in POLICY_FIELDS:
        v = (rules or {}).get(f["key"])
        row = {"label": f["label"], "value": _show(f, v)}
        if base is not None and base.get(f["key"]) != v:
            row["before"] = _show(f, base.get(f["key"]))
        out.append(row)
    return out


def policy_change(rules: dict, base: dict | None, units: dict | None = None) -> dict:
    """Bekleyen onerinin basligi ve satirlari. Politika acikken yalniz degisen parca gelir: paketler, kosullar ya da ikisi."""
    pk = base is None or packages.changed(rules, base)
    rest = policy_rows(rules, base)
    lim = base is None or any("before" in r for r in rest)
    title = "Kredi paketleri" if pk and not lim else "Kredi politikası" if not pk else "Kredi paketleri ve politikası"
    return {"title": title, "rows": (packages.rows(rules, base, units) if pk else []) + (rest if lim or not pk else [])}


def check_policy(r: PolicyRules) -> dict:
    """Alanlar arasi kurallar: cekirdek de denetler, burada hangi alanin neden olmadigi soylenir."""
    if r.daily_topup_kurus < r.max_topup_kurus:
        raise FlowError("Günlük sınır, tek yükleme sınırından küçük olamaz.", 422)
    if r.monthly_topup_kurus < r.daily_topup_kurus:
        raise FlowError("Aylık sınır, günlük sınırdan küçük olamaz.", 422)
    if r.max_balance_kurus < r.max_topup_kurus:
        raise FlowError("En çok bakiye, tek yükleme sınırından küçük olamaz.", 422)
    out = r.model_dump()
    out["vat_rate"] = round(out["vat_rate"], 4)
    return out


# --- Okuma -------------------------------------------------------------------
_TR = {c: i for i, c in enumerate("0123456789abcçdefgğhıijklmnoöpqrsştuüvwxyz")}


def _cap(label: str) -> str:
    """Ilk harf buyuk (Turkce): "ilaçlama" -> "İlaçlama"."""
    return {"i": "İ", "ı": "I"}.get(label[:1], label[:1].upper()) + label[1:]


def _low(label: str) -> str:
    return label.replace("İ", "i").replace("I", "ı").lower()


def _order(label: str) -> list[int]:
    return [_TR.get(c, -1) for c in _low(label)]


def type_options() -> list[dict]:
    """Turler en ust turune gore gruplu, Turkce sirali. Ust ture yazilan tutar altindakilere de gecer (070); ustuyle
    ayni adi tasiyan alt tur ayrica listelenmez."""
    types = catalog.current().types
    up = {k: [u for u in catalog.path(k)[1:] if u in types] for k in types}
    shown = {k for k, t in types.items() if all(_low(types[u].label) != _low(t.label) for u in up[k])}
    parents = {u for k in shown for u in up[k]}
    out = []
    for k in shown:
        root = types[next((u for u in up[k] if not types[u].parents), k)]
        out.append({"key": k, "label": _cap(types[k].label) + (" (alt türleriyle)" if k in parents else ""),
                    "group": _cap(root.label), "root": root.key == k})
    out.sort(key=lambda o: (_order(o["group"]), not o["root"], _order(o["label"]), o["key"]))
    return out[:500]


def _key_options(field: str) -> list[dict]:
    if field == "type_key":
        return type_options()
    return [{"key": k, "label": v} for k, v in SOURCE_NOUN.items()] if field == "source" else []


def _bases(basis: list[str] | None) -> tuple[list[str], list[str]]:
    """Kalemin sozlukteki temeline gore: secilebilen kural bicimleri ve anahtar alanlari (temel yazilmamissa hepsi)."""
    fields = [f for f in ("type_key", "source", "resource") if basis is None or f in basis]
    return ["fixed", *(["percent"] if basis is None or "value" in basis else []), *(["by_key"] if fields else [])], fields


def _amounts(rule: dict) -> list[tuple[str, int | None]]:
    """Anahtara gore fiyatin satirlari (ad, kurus), secenek sirasiyla; sonda listede olmayanlar."""
    opts = [o for o in _key_options(rule["field"]) if o["key"] in rule["amounts"]]
    rest = sorted(set(rule["amounts"]) - {o["key"] for o in opts})
    types = catalog.current().types if rule["field"] == "type_key" else {}
    opts += [{"key": k, "label": _cap(types[k].label) if k in types else k} for k in rest]
    d = rule.get("default_kurus")
    return [(o["label"], int(rule["amounts"][o["key"]])) for o in opts] + [("Listede olmayanlar", int(d) if d is not None else None)]


def _step(key: str) -> bool:
    """Kalem bir adimin ucreti mi (yayin, teklif): fiyati olmayan turde adim ucretsizdir, ilk X ucretsiz olabilir."""
    return key in actions.bid_fees() or actions.priced_step(key) is not None


def rule_view(rule: dict | None, step: bool = False) -> dict | None:
    """Kuralin okunur hali. step: kalem bir islemin ucretli adiminda; fiyati olmayan turde adim ucretsizdir (app/fees.py),
    oteki kalemler o ture satilmaz. Anahtara gore fiyatta onaylayan her tutari gorsun diye satirlar tek tek gelir."""
    if not rule:
        return None
    out: dict = {"text": rule_text(rule), "rows": []}
    if rule.get("kind") == "by_key":
        out["rows"] = [{"label": label, "value": tl(k) if k is not None else "ücretsiz" if step else "satışa kapalı"}
                       for label, k in _amounts(rule)]
        if n := rule.get("free_first"):
            out["rows"].append({"label": "Her hesaba ücretsiz", "value": f"ilk {n} yayın"})
    return out


def _pending(p: dict | None, what: str, **view) -> dict | None:
    if not p:
        return None
    return {"seen": p["at"], "at": p["at"], "by": p.get("by_name") or "Adı yazılmamış yönetici", "mine": bool(p["mine"]),
            "reason": p.get("reason"), what: p[what], **view}


async def waiting(conn: AsyncConnection) -> int:
    """Onayimi bekleyen fiyat ve politika onerisi (069 kurulmamissa 0)."""
    try:
        return int((await _q(conn, "SELECT core.admin_settings_waiting() AS n"))[0]["n"])
    except FlowError:
        return 0


async def overview(conn: AsyncConnection) -> dict:
    """Ekran: owner yoneticileri, finance fiyat ve politikayi gorur; yetkisiz bolum hic gelmez."""
    rs = await my_roles(conn)
    if not {"owner", "finance"} & set(rs):
        raise FlowError("Bu sayfa yönetici ve finans yetkisi olanlar içindir.", 403)
    out: dict = {"roles": rs}
    if "owner" in rs:
        out["admins"] = [_person(r) for r in await _q(conn, "SELECT * FROM core.admin_list()")]
        out["role_options"] = [{"id": k, "label": v, "help": ROLE_HELP[k]} for k, v in ROLE_LABELS.items()]
    if "finance" in rs:
        s = (await _q(conn, "SELECT core.admin_settings() AS s"))[0]["s"]
        out["finance_admins"] = s["finance_admins"]
        out["prices"] = [{**{k: p[k] for k in ("key", "label", "description", "active", "version", "mandate", "rule")},
                          **dict(zip(("kinds", "rule_fields"), _bases(p.get("basis")))),
                          "free_quota": _step(p["key"]), "free_bid": p["key"] in actions.bid_fees(),      # yalniz islemin ucretli adiminda (090) ve teklif ucretinde (144)
                          "now": rule_view(p["rule"], _step(p["key"])) if p["active"] else None,
                          "pending": _pending(p["pending"], "rule", view=rule_view((p["pending"] or {}).get("rule"), _step(p["key"])))}
                         for p in s["prices"]]
        out["rule_fields"] = [{"id": "type_key", "label": "Türe göre", "options": _key_options("type_key")},
                              {"id": "source", "label": "İşleme göre", "options": _key_options("source")},
                              {"id": "resource", "label": "Kişi ya da kaynağa göre", "options": []}]
        if pol := s["policy"]:
            base = pol["rules"] if pol["active"] else None
            units = await packages.units(conn)
            out["policy"] = {"active": pol["active"], "version": pol["version"], "rules": pol["rules"],
                             "rows": policy_rows(pol["rules"]), "fields": list(POLICY_FIELDS),
                             "pending": _pending(pol["pending"], "rules", **policy_change(pol["pending"]["rules"], base, units)) if pol["pending"] else None}
            out["packages"] = await packages.view(conn, pol, s["prices"], units, _amounts)
        if pay := await psp.view(conn):
            out["payments"] = pay
        if inv := await admin_invoices.view(conn):
            out["invoices"] = inv
        if pr := await payreq.view(conn):
            out["pay_requests"] = pr
    return out


def _person(r: dict) -> dict:
    return {"id": str(r["id"]), "name": r["name"], "roles": r["roles"], "role_labels": [ROLE_LABELS[x] for x in r["roles"]],
            "mine": r["mine"]}


# --- Yazma -------------------------------------------------------------------
async def lookup(conn: AsyncConnection, body: LookupIn) -> dict:
    q = body.query.strip()
    phone = node = None
    try:
        node = UUID(q)
    except ValueError:
        try:
            phone = phone_hmac(normalize_tr_mobile(q))
        except ValueError as e:
            raise FlowError("Tam cep numarasını (05…) ya da hesap kimliğini yaz.", 422) from e
    rows = await _q(conn, "SELECT * FROM core.admin_lookup(%s, %s)", (phone, node))
    return {"person": {**_person(rows[0]), "eligible": rows[0]["eligible"]} if rows else None}


async def set_roles(conn: AsyncConnection, node_id: UUID, body: RolesIn) -> dict:
    rows = await _q(conn, "SELECT core.admin_set_roles(%s, %s, %s) AS st", (node_id, list(body.roles), body.reason))
    return {"ok": True, "status": rows[0]["st"]}


async def price_propose(conn: AsyncConnection, key: str, body: PriceProposeIn) -> dict:
    rule = body.rule.model_dump()
    if "free_first" in rule and not _step(key):
        raise FlowError("Bu kalemde ücretsiz hak verilemez; yalnız yayın ve teklif ücretinde olur.", 422)
    await _q(conn, "SELECT core.admin_price_propose(%s, %s::jsonb, %s)", (key, json.dumps(rule), body.reason))
    return {"ok": True}


async def price_close(conn: AsyncConnection, key: str, body: CloseIn) -> dict:
    await _q(conn, "SELECT core.admin_price_close(%s, %s)", (key, body.reason))
    return {"ok": True}


async def policy_propose(conn: AsyncConnection, body: PolicyProposeIn) -> dict:
    await _q(conn, "SELECT core.admin_credit_policy_part(%s::jsonb, %s)", (json.dumps(check_policy(body.rules)), body.reason))
    return {"ok": True}


async def decide(conn: AsyncConnection, kind: Literal["price", "credit_policy"], key: str, body: SettingDecideIn) -> dict:
    rows = await _q(conn, "SELECT core.admin_setting_decide(%s, %s, %s, %s, %s) AS st",
                    (kind, key, body.seen, body.accept, body.reason))
    return {"ok": True, "status": rows[0]["st"]}
