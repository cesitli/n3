"""Belge: belge akisindaki isin sonucu (062; flow = 'record').

Onaylanan cevaplardan numarali, kalici bir belge kesilir. Hangi cevabin tutar, adet ya da oran oldugunu islemin
sorusu soyler (adimin `measure`'u; eski tanimlarda modelin bu isteki onerisi ya da kart bileseninin birimi).
Hesabi cekirdek yapar (core.doc_calc); model hesap yapmaz, tutar tahmin etmez. Hicbir belge turu (fatura,
makbuz, dilekce ...) burada adiyla gecmez.

Kesilen belge degismez; yalniz iptal edilir. Sahibi isterse okuma baglantisi acar ve kendisi paylasir.
Yasal belge degildir: para ya da hukuk riskli islemde belgeye bu not yazilir.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import actions
from app.agent.flow import FlowError
from app.config import get_settings
from app.places.tr import fold

TZ = ZoneInfo("Europe/Istanbul")
CALC = ("money", "qty", "rate_add", "rate_sub")
PARTS = ("issuer", "recipient", "items")
PARTY_KEYS = ("name", "tax_office", "tax_id", "address", "phone", "email")
# Para birimi: (ad, alt birim). Kur kullanicinin yazdigidir; model kur tahmin etmez (065).
CURRENCIES = {"TRY": ("Türk lirası", "kuruş"), "USD": ("ABD doları", "sent"), "EUR": ("avro", "sent"),
              "GBP": ("İngiliz sterlini", "peni")}
# Taslakta kalem tablosuna, taraflara ya da oran kutusuna giden sorular; geri kalanlar formda alan olarak sorulur
_IN_FORM = {"money", "qty", "item", "recipient", "rate_add", "included"}
LEGAL_NOTE = "Bilgi amaçlıdır; resmî bir belge yerine geçmez."
_SKIP = {None, "", "Geçildi", "Bilmiyorum"}
_NUM = re.compile(r"-?\d[\d.,]*")


DocError = FlowError   # API ayni hata bicimini kullanir (mesaj + durum kodu)


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def link_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/b/{token}"


def number_of(year: int, seq: int) -> str:
    return f"{year}/{seq:04d}"


def tl(kurus: int | None, currency: str = "TRY") -> str | None:
    if kurus is None:
        return None
    sign = "-" if kurus < 0 else ""
    lira, k = divmod(abs(int(kurus)), 100)
    whole = f"{lira:,}".replace(",", ".")
    return f"{sign}{whole}{',' + format(k, '02d') if k else ''} {'TL' if currency == 'TRY' else currency}"


_ONES = ("", "bir", "iki", "üç", "dört", "beş", "altı", "yedi", "sekiz", "dokuz")
_TENS = ("", "on", "yirmi", "otuz", "kırk", "elli", "altmış", "yetmiş", "seksen", "doksan")
_GROUPS = ("", "bin", "milyon", "milyar", "trilyon")


def _say3(n: int) -> list[str]:
    h, t, o = n // 100, n // 10 % 10, n % 10
    out = ([] if h == 0 else ["yüz"] if h == 1 else [_ONES[h], "yüz"])
    return out + [x for x in (_TENS[t], _ONES[o]) if x]


def say_number(n: int) -> str:
    """Sayinin yazisi: 11400 -> "on bir bin dört yüz" ("bir bin" denmez)."""
    if n == 0:
        return "sıfır"
    words: list[str] = []
    g = 0
    while n > 0 and g < len(_GROUPS):
        n, part = divmod(n, 1000)
        if part:
            w = [] if (g == 1 and part == 1) else _say3(part)
            words = w + ([_GROUPS[g]] if _GROUPS[g] else []) + words
        g += 1
    return " ".join(words)


def in_words(kurus: int | None, currency: str = "TRY") -> str | None:
    """Yaziyla tutar: "Yalnız on bir bin dört yüz Türk lirası elli kuruş". Hesaptan turer, saklanmaz."""
    if kurus is None or kurus < 0:
        return None
    main, sub = CURRENCIES.get(currency, (currency, "kuruş"))
    whole, k = divmod(int(kurus), 100)
    return f"Yalnız {say_number(whole)} {main}" + (f" {say_number(k)} {sub}" if k else "")


def parse_number(v) -> float | None:
    """Kullanicinin yazdigi sayi: 1500 | 1.500 | 1.500,50 | 1500.5 | %20 | 20 TL | 5 bin. Okunamazsa None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str):
        return None
    t = fold(v)
    m = _NUM.search(v.replace(" ", ""))
    if not m:
        return None
    s = m.group(0).rstrip(".,")
    if "," in s and "." in s:            # 1.500,50
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:                       # 1,5 | 1,500 (binlik)
        head, _, tail = s.rpartition(",")
        s = s.replace(",", "") if len(tail) == 3 and head.replace(",", "").isdigit() else s.replace(",", ".")
    elif s.count(".") > 1 or (s.count(".") == 1 and len(s.rpartition(".")[2]) == 3):
        s = s.replace(".", "")           # 1.500 | 1.500.000
    try:
        n = float(Decimal(s))
    except InvalidOperation:
        return None
    if re.search(r"\d\s*bin\b", t):
        n *= 1000
    elif re.search(r"\d\s*milyon\b", t):
        n *= 1_000_000
    return n


_TAIL_Q = re.compile(r"\s+(ne kadar|ne olsun|nedir|ne|kaç|kac|hangisi|mı|mi|mu|mü)$", re.IGNORECASE)
_PCT = re.compile(r"^(%\s*\d+([.,]\d+)?|\d+([.,]\d+)?\s*%)$")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_HEAD_Q = re.compile(r"^(kaç|kac)\s+", re.IGNORECASE)


def label_of(q: str) -> str:
    """Soru belgede alan adi olur: "Birim fiyat ne kadar?" -> "Birim fiyat", "Kaç adet?" -> "Adet"."""
    t = str(q or "").strip().rstrip("?").strip()
    for _ in range(2):
        t = _TAIL_Q.sub("", t).strip()
    t = _HEAD_Q.sub("", t).strip()
    return (t[:1].upper() + t[1:])[:60] if t else "Bilgi"


def _yes(v: str) -> bool | None:
    f = fold(v)
    if any(w in f for w in ("hayir", "haric", "degil", "yok")):
        return False
    if any(w in f for w in ("evet", "dahil", "icinde", "var")):
        return True
    return None


def _measure_of(a: dict, measures: dict) -> str | None:
    """Cevabin olcusu: islemin sorusu > kart bileseninin birimi (number: 'TL' tutar, '%' oran)."""
    m = measures.get(a.get("id"))
    if m:
        return m
    v = str(a.get("value") or "").strip()
    if _PCT.match(v):        # "%20", "20 %": yuzde -> eklenen oran (tanimda olcu yoksa)
        return "rate_add"
    if "dahil" in fold(str(a.get("label") or "")) and _yes(v) is not None:
        return "included"
    if a.get("type") == "number":
        v = str(a.get("value") or "")
        if v.endswith((" TL", " ₺", " TRY", " lira")):
            return "money"
        if v.endswith("%"):
            return "rate_add"
    return None


_GUESS = ((re.compile(r"\b(tutar|fiyat|ücret|ucret|bedel)"), "money"), (re.compile(r"\b(kaç adet|miktar)"), "qty"),
          (re.compile(r"\bdahil\b"), "included"), (re.compile(r"\boran"), "rate_add"),
          (re.compile(r"^(kime|alıcı|alici|müşteri|musteri)\b"), "recipient"))


def _guess_measure(label: str | None) -> str | None:
    """Olcusu yazilmamis eski tanimin sorusu (062 oncesi): sorunun kendi sozcuklerinden. Yalniz olcu kelimeleri;
    hicbir belge turunun adi gecmez. Yeni tanimlarda olcuyu model yazar, cekirdek denetler."""
    t = str(label or "").strip().lower()
    return next((m for rx, m in _GUESS if rx.search(t)), None)


def spec_of(kind: str | None, constraints: dict) -> dict:
    """Belgenin adi ve olculer: isin kaydi (doc_spec, 062) > islemin tanimi."""
    a = actions.get(kind)
    spec = dict(constraints.get("doc_spec") or {})
    measures = {s["id"]: s.get("measure") or _guess_measure(s.get("label")) for s in (a.steps if a else ())
                if s.get("id") and str(s.get("label") or "").rstrip().endswith("?")}
    measures = {k: v for k, v in measures.items() if v}
    measures.update(spec.get("measures") or {})
    return {"name": spec.get("name") or (a.doc if a else None), "measures": measures,
            "risk": a.risk if a else "normal", "parts": spec.get("parts") or (list(a.doc_parts) if a else [])}


def parts_of(spec: dict, amounts: list[dict]) -> list[str]:
    """Belgenin parcalari: islemin soyledigi; eski tanimda tutar varsa uc parca, yoksa iki taraf."""
    parts = [p for p in spec.get("parts") or [] if p in PARTS]
    if parts:
        return parts
    money = any(x["m"] == "money" for x in amounts) or "money" in (spec.get("measures") or {}).values()
    return list(PARTS) if money else ["issuer", "recipient"]


def direct(kind: str | None, constraints: dict) -> bool:
    """Belge dogrudan formla doldurulur mu: islem belgenin parcalarini (taraflar, kalemler) ya da bir tutar
    sorusunu tanimliyorsa evet. O zaman soru-cevap ve ozet karti yok; ayrintili form ilk ekrandir (065)."""
    if not actions.is_record(kind):
        return False
    spec = spec_of(kind, constraints)
    return bool([p for p in spec.get("parts") or [] if p in PARTS]) or "money" in spec["measures"].values()


def asks_of(kind: str | None, constraints: dict, spec: dict) -> list[dict]:
    """Islemin formda alan olarak sorulan sorulari (tarih, metin, dusulen oran): kalem / taraf / oran kutusuna
    gitmeyenler. Cevabi olan on-dolu gelir."""
    got = {a.get("id"): a for a in constraints.get("answers", [])}
    out = []
    for q in actions.questions(kind):
        m = spec["measures"].get(q["id"]) or q.get("measure")
        if m in _IN_FORM:
            continue
        a = got.get(q["id"]) or {}
        v = a.get("value")
        v = "" if v in _SKIP or str(v).startswith("Diğer: -") else str(v)
        if m == "date" and v and (d := re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", v)):
            v = f"{d[3]}-{d[2]}-{d[1]}"
        out.append({"id": q["id"], "label": label_of(q["label"]), "kind": {"date": "date", "rate_sub": "rate"}.get(m, "text"),
                    "value": v[:300]})
    return out[:10]


def compose(constraints: dict, spec: dict, extra: dict | None = None) -> tuple[list[dict], list[dict], bool]:
    """Cevaplardan belge alanlari ve hesap kalemleri. Hesaba giren cevap alan olarak tekrar yazilmaz.
    extra verilirse alicinin adi ('recipient') ve kalemin adi ('item') oraya yazilir; parcalar varken alan olmaz."""
    fields, amounts, included = [], [], False
    measures = spec.get("measures") or {}
    answers = constraints.get("answers", [])
    rest = [a for a in answers if not a.get("decides")]   # yol secimi ("ne yapalim?") belgenin bilgisi degil
    for a in rest:
        value = a.get("value")
        if value in _SKIP or str(value).startswith("Diğer: -"):
            continue
        label = label_of(a.get("label"))
        m = _measure_of(a, measures)
        if m in ("recipient", "item") and extra is not None:
            extra.setdefault(m, str(value)[:120])
            if m == "item" or "recipient" in (extra.get("parts") or ()):
                continue
        if m in CALC:
            raw = a.get("raw") if a.get("type") == "number" else value
            n = parse_number(raw)
            if n is not None and len(amounts) < 8:
                amounts.append({"label": label, "m": m, "v": n})
                # tek secenekte oran ve "dahil mi" birlikte ("KDV %20 dahil"): dahil bilgisi de alinir
                f = fold(str(value))
                if m == "rate_add" and ("dahil" in f or "haric" in f):
                    included = "dahil" in f and "haric" not in f
                continue
            f = fold(str(value))
            if m == "rate_add" and ("dahil" in f or "haric" in f):   # sayisiz oran cevabi: "KDV hariç"
                included = "dahil" in f and "haric" not in f
                if extra is not None and "items" in (extra.get("parts") or ()):
                    continue
        elif m == "included":
            yes = _yes(str(value))
            if yes is not None:
                included = yes
                if extra is not None and "items" in (extra.get("parts") or ()):
                    continue   # kalem taslaginda "dahil" kutusu var; alan olarak tekrar yazilmaz
                fields.append({"label": label[:80], "value": "Evet" if yes else "Hayır"})
                continue
        text = str(value)
        if (d := _ISO.match(text)) and (m == "date" or a.get("type") in ("date", "date_range")):
            text = f"{d[3]}.{d[2]}.{d[1]}"
        if len(fields) < 12:
            fields.append({"label": label[:80], "value": text[:300]})
    return fields, amounts, included


def title_of(spec: dict, fallback: str) -> str:
    name = " ".join(str(spec.get("name") or "").split())
    return (name or fallback or "Belge")[:80]


def _rate_name(q: str) -> str | None:
    """"KDV oranı?" -> "KDV", "KDV dahil mi?" -> "KDV"."""
    t = label_of(q)
    for _ in range(3):
        t = re.sub(r"\s+(oranı|orani|oran|yüzdesi|yuzdesi|dahil|hariç|haric)$", "", t, flags=re.IGNORECASE).strip()
    return t[:30] or None


def rate_label(constraints: dict, spec: dict, kind: str | None = None) -> str | None:
    """Kalem oran sutununun adi: eklenen oran sorusundan ("KDV oranı?" -> "KDV"); cevap yoksa islemin sorusundan."""
    for a in constraints.get("answers", []):
        raw = a.get("raw") if a.get("type") == "number" else a.get("value")
        if _measure_of(a, spec.get("measures") or {}) == "rate_add" and parse_number(raw) is not None:
            return _rate_name(a.get("label"))
    for q in actions.questions(kind) if kind else ():
        if (spec.get("measures") or {}).get(q["id"], q.get("measure")) == "rate_add":
            return _rate_name(q["label"])
    return None


def with_answers(kind: str | None, constraints: dict, spec: dict, given: dict[str, str]) -> dict:
    """Formda yazilan cevaplar isin cevaplarina eklenir (ayni soru yeniden yazildiysa formdaki gecerlidir).
    Yalniz islemin formda sordugu sorular kabul edilir."""
    asks = {a["id"]: a for a in asks_of(kind, constraints, spec)}
    qs = {q["id"]: q for q in actions.questions(kind)}
    merged = {a.get("id"): a for a in constraints.get("answers", [])}
    for k, v in given.items():
        v = " ".join(str(v).split())
        if k not in asks:
            continue
        if not v:
            merged.pop(k, None)
            continue
        kind_ = asks[k]["kind"]
        merged[k] = {"id": k, "label": qs[k]["label"], "value": v, "raw": v,
                     "type": "date" if kind_ == "date" else "text"}
    return {**constraints, "answers": list(merged.values())}


class PartyIn(BaseModel):
    name: Annotated[str, Field(max_length=120)] = ""
    tax_office: Annotated[str, Field(max_length=60)] = ""
    tax_id: Annotated[str, Field(max_length=11)] = ""
    address: Annotated[str, Field(max_length=300)] = ""
    phone: Annotated[str, Field(max_length=20)] = ""
    email: Annotated[str, Field(max_length=120)] = ""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    def clean(self) -> dict:
        return {k: v for k, v in self.model_dump().items() if v}


class ItemIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    qty: Annotated[float, Field(gt=0, le=1_000_000)] = 1
    unit: Annotated[str, Field(max_length=12)] = ""
    price: Annotated[float, Field(ge=0, le=100_000_000)]
    rate: Annotated[float | None, Field(ge=0, le=100)] = None
    discount: Annotated[float, Field(ge=0, le=100)] = 0     # iskonto, yuzde (065)
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class FieldIn(BaseModel):
    label: Annotated[str, Field(min_length=1, max_length=80)]
    value: Annotated[str, Field(min_length=1, max_length=300)]
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DraftIn(BaseModel):
    """Taslaktan belge: taraflar, kalemler ve ayrintilar kullanicinin yazdigi / sectigi; hesap cekirdekte."""
    issuer: PartyIn | None = None
    recipient: PartyIn | None = None
    items: Annotated[list[ItemIn], Field(max_length=50)] = []
    save_issuer: bool = True
    included: bool | None = None   # fiyatlara oran dahil mi (bos: cevaptaki)
    # 065: islemin formdaki sorularinin cevaplari (soru id -> deger), kullanicinin ekledigi alanlar, ayrintilar
    answers: Annotated[dict[str, Annotated[str, Field(max_length=300)]], Field(max_length=10)] = {}
    fields: Annotated[list[FieldIn], Field(max_length=6)] = []
    rate_label: Annotated[str | None, Field(max_length=30)] = None
    withhold: Annotated[float | None, Field(ge=0, le=100)] = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] = "TRY"
    fx_rate: Annotated[float | None, Field(gt=0, le=1_000_000)] = None
    issued_on: date | None = None
    due_on: date | None = None
    remarks: Annotated[str, Field(max_length=500)] = ""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    def opts(self) -> dict:
        o = {"currency": self.currency, "fx_rate": self.fx_rate, "issued_on": self.issued_on and self.issued_on.isoformat(),
             "due_on": self.due_on and self.due_on.isoformat(), "remarks": self.remarks or None,
             "withhold": self.withhold or None}
        return {k: v for k, v in o.items() if v is not None}


async def draft(conn: AsyncConnection, owner_id: UUID, constraints: dict, kind: str, fallback_title: str) -> dict:
    """Kesmeden once belgenin taslagi: parcalar, onceden dolu taraflar ve kalemler, sayfadaki fiyatli kalemler."""
    spec = spec_of(kind, constraints)
    extra: dict = {}
    fields, amounts, included = compose(constraints, spec, extra)
    parts = parts_of(spec, amounts)
    extra["parts"] = parts
    fields, amounts, included = compose(constraints, spec, extra)
    asks = asks_of(kind, constraints, spec)
    asked = {a["id"] for a in asks}
    if asked:   # formda ayrica sorulan sorunun cevabi sabit alan olarak tekrar gosterilmez
        rest = {**constraints, "answers": [a for a in constraints.get("answers", []) if a.get("id") not in asked]}
        fields = compose(rest, spec, dict(extra))[0]
    out: dict = {"title": title_of(spec, fallback_title), "parts": parts, "fields": fields, "included": included,
                 "asks": asks, "today": datetime.now(TZ).date().isoformat(), "currencies": list(CURRENCIES),
                 "rate_label": rate_label(constraints, spec, kind) or "Vergi",
                 "rate": next((x["v"] for x in amounts if x["m"] == "rate_add"), None),
                 "note": LEGAL_NOTE if spec["risk"] in ("money", "legal") else None}
    if "issuer" in parts:
        cur = await conn.execute("SELECT issuer FROM core.doc_issuers WHERE owner_id = %s", (owner_id,))
        r = await cur.fetchone()
        out["issuer"] = dict(r["issuer"]) if r else {}
        out["issuer_saved"] = r is not None
    if "recipient" in parts:
        out["recipient"] = {"name": extra["recipient"]} if extra.get("recipient") else {}
    if "items" in parts:
        money = sum(x["v"] for x in amounts if x["m"] == "money")
        qty = 1.0
        for x in amounts:
            if x["m"] == "qty":
                qty *= x["v"]
        out["items"] = [{"name": extra.get("item") or "", "qty": qty, "unit": "", "price": money}] if money else []
        from app import promos
        out["offerings"] = [{"name": i["name"], "price": i["price_try"], "page": p["name"]}
                            for p in await promos.pages(conn, owner_id) for i in p["items"] if i["price_try"]][:40]
    if "issuer" in parts and not out["issuer"].get("name"):
        from app import promos
        pg = await promos.pages(conn, owner_id)
        if pg:
            out["issuer"]["name"] = pg[0]["name"]
    return out


async def issue(conn: AsyncConnection, owner_id: UUID, intent: dict, constraints: dict, kind: str,
                fallback_title: str, body: DraftIn | None = None) -> dict:
    """Belgeyi kes (ayni is icin ikinci cagri ilk belgeyi dondurur) ve okuma baglantisi ac. body: taslaktan
    gelen taraflar ve kalemler (yoksa yalniz cevaplardan)."""
    spec = spec_of(kind, constraints)
    if body is not None and body.answers:
        constraints = with_answers(kind, constraints, spec, body.answers)
    if body is not None and body.currency not in CURRENCIES:
        raise DocError("Para birimi desteklenmiyor.", 422)
    extra: dict = {}
    _, amounts0, _ = compose(constraints, spec, extra)
    extra["parts"] = parts_of(spec, amounts0) if body is not None else []
    fields, amounts, included = compose(constraints, spec, extra)
    if body is not None:
        fields = (fields + [f.model_dump() for f in body.fields])[:16]
    if body is not None and body.included is not None:
        included = body.included
    note = LEGAL_NOTE if spec["risk"] in ("money", "legal") else None
    issuer = body.issuer.clean() if body and body.issuer else None
    recipient = body.recipient.clean() if body and body.recipient else None
    items = [{"name": i.name, "qty": i.qty, "unit": i.unit, "price": i.price, "rate": i.rate,
              **({"discount": i.discount} if i.discount else {})} for i in (body.items if body else [])]
    rl = (body.rate_label if body and body.rate_label else None) or rate_label(constraints, spec, kind)
    args = (intent["id"], kind, title_of(spec, fallback_title), Jsonb(fields), Jsonb(amounts), included, note,
            Jsonb(issuer) if issuer else None, Jsonb(recipient) if recipient else None, Jsonb(items),
            rl, bool(body and body.save_issuer))
    opts = body.opts() if body is not None else {}
    try:
        try:
            async with conn.transaction():
                cur = await conn.execute(
                    "SELECT core.doc_issue(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) AS id", (*args, Jsonb(opts)))
                doc_id = (await cur.fetchone())["id"]
        except errors.UndefinedFunction:   # 065 kurulu degil: ayrintisiz belge
            async with conn.transaction():
                cur = await conn.execute("SELECT core.doc_issue(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) AS id",
                                         args)
                doc_id = (await cur.fetchone())["id"]
    except (errors.InvalidParameterValue, errors.RaiseException) as e:
        raise DocError(str(e).split("\n")[0][:200], 422) from e
    token = secrets.token_urlsafe(24)
    await conn.execute("SELECT core.doc_link(%s, %s)", (doc_id, token_hash(token)))
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'system','app','internal','document_issued',%s)""",
        (owner_id, intent["id"], Jsonb({"document_id": str(doc_id), "action": kind})))
    d = await get(conn, doc_id)
    return {**d, "url": link_url(token)}


def view(r: dict) -> dict:
    """Belgenin gosterimi (sahip ve baglanti ayni bicimi gorur)."""
    cur = r.get("currency") or "TRY"
    calc = [{"label": c["label"], **({"amount": tl(c["kurus"], cur)} if "kurus" in c else {}),
             **({"qty": c["qty"]} if "qty" in c else {}), **({"sum": True} if c.get("sum") else {})}
            for c in r.get("calc") or []]
    made = r.get("issued_on") or r["created_at"].astimezone(TZ).date()
    items = [{"name": i["name"], "qty": i["qty"], "unit": i.get("unit"), "price": tl(i["price_kurus"], cur),
              "rate": i.get("rate"), "amount": tl(i["net_kurus"], cur),
              **({"discount": i["discount"]} if i.get("discount") else {})} for i in r.get("items") or []]
    fx = r.get("fx_rate")
    out = {"title": r["title"], "number": number_of(r["year"], r["seq"]), "fields": r["fields"], "calc": calc,
           "total": tl(r["total_kurus"], cur), "total_kurus": r["total_kurus"], "note": r.get("note"),
           "date": made.strftime("%d.%m.%Y"), "voided": r.get("voided_at") is not None,
           "issuer": r.get("issuer"), "recipient": r.get("recipient"), "items": items,
           "currency": cur, "words": in_words(r["total_kurus"], cur) if r.get("total_kurus") is not None else None,
           "due": r["due_on"].strftime("%d.%m.%Y") if r.get("due_on") else None, "remarks": r.get("remarks")}
    if fx and r.get("total_kurus") is not None:
        out["fx"] = {"rate": f"{float(fx):g}".replace(".", ","),
                     "total": tl(int(Decimal(r["total_kurus"]) * Decimal(fx)), "TRY")}
    out["share_text"] = share_text(out)
    return out


def _q(n) -> str:
    return (f"{n:g}" if isinstance(n, float) else str(n)).replace(".", ",")


def share_text(d: dict) -> str:
    lines = [f"{d['title']} · No {d['number']} · {d['date']}"]
    for k, t in (("issuer", "Düzenleyen"), ("recipient", "Alıcı")):
        if d.get(k):
            lines.append(f"{t}: " + ", ".join(str(d[k][x]) for x in PARTY_KEYS if d[k].get(x)))
    lines += [f"{f['label']}: {f['value']}" for f in d["fields"]]
    lines += [f"{_q(i['qty'])} {i.get('unit') or 'x'} {i['name']}" + (f" (iskonto %{_q(i['discount'])})" if i.get("discount") else "")
              + f": {i['amount']}" for i in d.get("items") or []]
    lines += [f"{c['label']}: {c.get('amount') or c.get('qty')}" for c in d["calc"]
              if c.get("amount") or c.get("qty")]
    if d.get("words") and d.get("items"):
        lines.append(d["words"])
    if d.get("due"):
        lines.append(f"Vade: {d['due']}")
    if d.get("remarks"):
        lines.append(d["remarks"])
    if d.get("voided"):
        lines.append("İPTAL EDİLDİ")
    return "\n".join(lines)[:1500]


async def get(conn: AsyncConnection, doc_id: UUID) -> dict:
    cur = await conn.execute("SELECT * FROM core.documents WHERE id = %s", (doc_id,))
    r = await cur.fetchone()
    if r is None:
        raise DocError("Belge bulunamadı.", 404)
    return {"id": str(r["id"]), "intent_id": str(r["intent_id"]) if r["intent_id"] else None,
            "linked": r["token_hash"] is not None, "void_reason": r["void_reason"], **view(r)}


async def overview(conn: AsyncConnection, owner_id: UUID) -> dict:
    cur = await conn.execute(
        "SELECT * FROM core.documents WHERE owner_id = %s ORDER BY created_at DESC LIMIT 200", (owner_id,))
    rows = await cur.fetchall()
    return {"documents": [{"id": str(r["id"]), "intent_id": str(r["intent_id"]) if r["intent_id"] else None,
                           "linked": r["token_hash"] is not None, **view(r)} for r in rows]}


async def summary(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Panel ve araclar: belgesi olan kisi 'Belgelerim'i gorur."""
    cur = await conn.execute(
        """SELECT count(*) AS n, count(*) FILTER (WHERE created_at > now() - interval '30 days') AS recent
             FROM core.documents WHERE owner_id = %s""", (owner_id,))
    r = await cur.fetchone()
    return {"count": r["n"], "recent": r["recent"]} if r and r["n"] else None


async def void(conn: AsyncConnection, doc_id: UUID, reason: str | None) -> dict:
    try:
        await conn.execute("SELECT core.doc_void(%s, %s)", (doc_id, reason))
    except errors.NoDataFound as e:
        raise DocError("Belge bulunamadı.", 404) from e
    except (errors.InvalidParameterValue, errors.RaiseException) as e:
        raise DocError(str(e).split("\n")[0][:200], 422) from e
    return await get(conn, doc_id)


async def relink(conn: AsyncConnection, doc_id: UUID) -> dict:
    """Yeni okuma baglantisi; eskisi gecersiz olur."""
    token = secrets.token_urlsafe(24)
    try:
        await conn.execute("SELECT core.doc_link(%s, %s)", (doc_id, token_hash(token)))
    except errors.NoDataFound as e:
        raise DocError("Belge bulunamadı.", 404) from e
    return {**await get(conn, doc_id), "url": link_url(token)}


async def peek(conn: AsyncConnection, token: str) -> dict:
    if not 20 <= len(token) <= 64:
        raise DocError("Belge bulunamadı.", 404)
    cur = await conn.execute("SELECT * FROM core.doc_peek(%s)", (token_hash(token),))
    r = await cur.fetchone()
    if r is None:
        raise DocError("Belge bulunamadı ya da bağlantı yenilendi.", 404)
    return view(r)
