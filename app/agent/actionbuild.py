"""Sozlukte olmayan islemi o anda kurmak (061; model onerir, cekirdek denetler).

Islem listesi bir sinir degildir: kullanici sozlukte olmayan somut bir is istediginde ("fatura kesmek", "dilekce
yazmak", "aidat toplamak") model islemi bir JSON kaydi olarak onerir. Cekirdek yalniz kaydin bicimine bakar:

  - ad (mastar, kisa), modele giden tek satirlik tanim, kullaniciya sorulacak 1-6 soru,
  - sonucun nasil uretilecegi: var olan dort akistan biri (quote: kisilerden teklif toplanir, listing: ilan,
    plan: katilim / oylama, record: ozet belge hazirlanir). Akislar cekirdektedir; islemler veride.
  - sonuc: isin basariyla nasil bittigi ("Aidat toplandı"). Sonuc turu (030) akisindir; bu yalniz adidir (108).
  - tur: her islem bir urun ya da hizmet turune baglanir (typed). benzer: hangi islemin turlerini kullandigi (like, 140); yoksa
    butun turlere aciktir. konu: islemin uzerinden yurudugu urun ya da hizmet; isin turu bundan bulunur (141).
  - risk (normal | money | legal | health). Ozel nitelikli alan (health) islem olarak acilmaz (KVKK md.6 ve 9).
  - kapali alan (db/seed/action_areas.json: ise alim, bagis toplama): kaydedilir, yurumez; hukuki gorusu bekler.

Anahtar modelden alinmaz, addan turetilir ("Fatura kesmek" -> fatura_kesmek): ayni islem iki kez acilmaz.
Ayni anlamda baska adli bir islem varsa ("aidat almak" / "aidat toplamak") yenisi acilmaz, o kullanilir (same).
Kayit `core.action_need` ile onerilir ve oneren kullanicinin isi hemen yurur; para ve hukuk islemleri de proje
sahibine sorulmadan, ayni kurallarla (108). 5 farkli kullanici isteyince islem herkese acilir. Modelin
kurdugu islemde ucret ya da deftere yazan adim olmaz: ucretli yollar yalniz tohumdaki islemlerdedir.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import actions, lexicon
from app.agent import prompts
from app.cards.schema import _check_text
from app.llm.client import call_json
from app.llm.redact import has_sensitive, redact
from app.places.tr import fold

log = logging.getLogger("n3.actions")

FLOWS = ("quote", "listing", "plan", "record")
RISKS = ("normal", "money", "legal", "health")
MAX_QUESTIONS = 6
MAX_KNOWN = 80           # ayni anlamda islem aranirken modele gosterilen en cok kayit
# Akisin soru olmayan adimlari (karsi tarafin onayi, kapanis) tohumdaki ornek islemden alinir; belge akisinin
# tek adimi kapanistir.
_TAIL_FROM = {"quote": "get_service", "listing": "create_listing", "plan": "plan_event"}
_RECORD_TAIL = ({"id": "close", "primitive": "advance", "confirm": "self", "label": "Belgeyi hazırla"},)
_RECORD_OUTCOMES = ("prepared", "gave_up")
_DOC_VERB = re.compile(r"\s+\S+m[ae]k$")
_HINT_BAD = re.compile(r"[^0-9A-Za-z ,.;:/()'\"!?+-]")
# Belge akisinda sorunun cevabi belgede nasil kullanilir (062; hesabi cekirdek yapar, core.doc_calc).
# Modelin yazdigi "tur" -> adimin measure'u. Oranin yonu: "ekle" (KDV gibi) ya da "dus" (stopaj, indirim gibi).
MEASURES = {"metin": "text", "secim": "text", "tutar": "money", "adet": "qty", "oran": "rate_add",
            "dahil": "included", "tarih": "date", "alici": "recipient", "kalem": "item"}
# Belgenin parcalari (064): modelin yazdigi -> kayit
PARTS = {"duzenleyen": "issuer", "alici": "recipient", "kalemler": "items"}


@dataclass(frozen=True)
class Need:
    key: str | None          # isin artik kullandigi islem; None: bu iste yurumez
    status: str | None = None  # active | proposed | archived (veritabaninin cevabi)
    reason: str | None = None  # yurumediyse kisa neden (kayit icin)
    waiting: bool = False      # oneri kaydedildi, yonetici onayi bekleniyor
    subject: str | None = None  # islemin uzerinden yurudugu urun ya da hizmet (141)
    reply: str | None = None   # kapali alan: kullaniciya soylenecek (action_areas.json)
    doc: dict | None = None    # belge akisi: {"name": belgenin adi, "measures": {soru id: measure}} (062)


@dataclass(frozen=True)
class Area:
    key: str
    label: str
    hint: str
    words: tuple[str, ...]
    reply: str


def _areas() -> tuple[Area, ...]:
    return tuple(Area(a["key"], a["label"], a["hint"], tuple(fold(w) for w in a["words"]), a["reply"])
                 for a in lexicon.seed_json("action_areas.json")["areas"])


AREAS = _areas()


def area_of(proposal: dict, label: str, hint: str) -> Area | None:
    """Kendiliginden acilmayan alan: modelin isaretledigi ya da adinda / taniminda koku gecen (ikisinden biri yeter).
    Belge akisi yalniz kullanicinin kendi bilgisini ozetler, baskasina bir sey gitmez: alan kurali ona islemez."""
    told = str(proposal.get("alan") or "")
    text = f" {fold(label)} {fold(hint)}"
    return next((a for a in AREAS if a.key == told or any(f" {w}" in text for w in a.words)), None)


def _result(raw: object) -> str | None:
    """Basarili kapanisin adi: kisa, rakamsiz, iletisimsiz; uygun degilse akisin kendi sonuc adi kullanilir."""
    t = " ".join(str(raw or "").split()).rstrip(".")
    if not 3 <= len(t) <= 40 or re.search(r"[0-9@/<>]", t):
        return None
    try:
        t = _check_text(t)
    except ValueError:
        return None
    return t[:1].replace("i", "İ").upper() + t[1:]


def key_of(label: str) -> str | None:
    k = fold(label).replace(" ", "_")[:40].strip("_")
    return k if re.fullmatch(r"[a-z][a-z0-9_]{1,39}", k or "") else None


def _id(text: str, n: int) -> str:
    k = fold(text).replace(" ", "_")[:29].strip("_")
    return k if re.fullmatch(r"[a-z][a-z0-9_]{1,29}", k or "") else f"soru_{n}"


def _measure(q: dict) -> str | None:
    m = MEASURES.get(fold(str(q.get("tur") or "")).strip())
    if m == "rate_add" and fold(str(q.get("yon") or "")).strip() in ("dus", "eksi", "cikar"):
        return "rate_sub"
    return m


def _questions(raw, *, record: bool = False) -> list[dict]:
    out, seen = [], set()
    for i, q in enumerate(raw if isinstance(raw, list) else [], 1):
        if isinstance(q, str):
            q = {"soru": q}
        if not isinstance(q, dict):
            continue
        label = " ".join(str(q.get("soru") or q.get("label") or "").split())[:60]
        if len(label) < 3:
            continue
        if not label.endswith("?"):
            label = (label[:59].rstrip(" .") + "?")
        qid = _id(str(q.get("id") or label), i)
        while qid in seen:
            qid = f"{qid[:26]}_{i}"
        seen.add(qid)
        step = {"id": qid, "primitive": "advance", "confirm": "self", "label": _check_text(label)}
        if record and (m := _measure(q)):
            step["measure"] = m
        out.append(step)
        if len(out) == MAX_QUESTIONS:
            break
    return out


def build(proposal: dict | None) -> tuple[str, dict] | str:
    """Modelin onerisinden islem kaydi. Donus (anahtar, nitelikler) ya da reddin kisa nedeni."""
    if not isinstance(proposal, dict):
        return "oneri yok"
    try:
        label = _check_text(" ".join(str(proposal.get("label") or "").split())[:60])
    except ValueError:
        return "ad gecersiz"
    key = key_of(label)
    flow = str(proposal.get("akis") or proposal.get("flow") or "")
    risk = str(proposal.get("risk") or "normal")
    if not key or len(label) < 3:
        return "ad gecersiz"
    if flow not in FLOWS:
        return "akis gecersiz"
    if risk not in RISKS:
        risk = "legal"   # bilinmeyen risk: en temkinlisi gibi (yonetici onayi), sonra denetlenir
    if risk == "health" or has_sensitive(label):
        return "ozel nitelikli alan"
    if redact(label) != label:
        return "ad kisisel bilgi iceriyor"
    qs = _questions(proposal.get("sorular") or proposal.get("questions"), record=flow == "record")
    if not qs:
        return "soru yok"
    hint = " ".join(_HINT_BAD.sub(" ", fold(str(proposal.get("tanim") or label))).split())[:300]
    if len(hint) < 3:
        hint = fold(label)
    if flow == "record":
        tail, outs, base = _RECORD_TAIL, _RECORD_OUTCOMES, None
    else:
        base = actions.get(_TAIL_FROM[flow])
        # sorular isleme ozeldir; ucret adimi (deftere yazan) yalniz tohumdaki islemlerindir
        tail = tuple(s for s in (base.steps if base else ()) if not str(s.get("label") or "").rstrip().endswith("?")
                     and s.get("primitive") != "ledger")
        outs = base.outcomes if base and base.outcomes else ("gave_up",)
    ids = {q["id"] for q in qs}
    steps = qs + [dict(s) for s in tail if s.get("id") not in ids]
    attrs = {"label": label, "side": "supply" if flow == "listing" else "demand", "entry": ["chat"], "flow": flow,
             "hint": hint, "steps": steps, "outcomes": list(outs), "risk": risk, "order": 900}
    if done := _result(proposal.get("sonuc")):
        attrs["result"] = done
    if flow != "record" and (area := area_of(proposal, label, hint)):
        attrs["area"] = area.key
    if flow == "record":
        name = " ".join(str(proposal.get("belge") or "").split())[:40]
        try:
            if len(name) >= 2:
                attrs["doc"] = _check_text(name)
        except ValueError:
            pass
        raw = proposal.get("belge_bolumleri")
        if "result" not in attrs and (done := _result(f"{attrs.get('doc') or _DOC_VERB.sub('', label)} hazırlandı")):
            attrs["result"] = done      # "Fatura kesmek" -> "Fatura hazırlandı" (109 eski kayitlara ayni adi yazar)
        parts = [PARTS[k] for k in (fold(str(x)).strip() for x in (raw if isinstance(raw, list) else [])) if k in PARTS]
        if parts:
            attrs["doc_parts"] = list(dict.fromkeys(parts))
    if flow == "quote" and proposal.get("yerinde") is True:
        attrs["local"] = True
    who = " ".join(str(proposal.get("karsi") or "").split())[:40]
    if flow in ("quote", "listing", "plan") and len(who) >= 2:
        try:
            attrs["counterpart"] = _check_text(who)
        except ValueError:
            pass
    if base and base.counterpart and "counterpart" not in attrs:
        attrs["counterpart"] = "kişilerden"      # tohumdaki ornegin karsi tarafi ("ustalardan", "alıcılardan") bu isleme uymaz
    # Her islem bir urun ya da hizmet turune baglanir (141). Benzedigi islem biliniyorsa onun turleri, degilse butun turler.
    attrs["typed"] = True
    like = str(proposal.get("benzer") or "")
    if flow in ("quote", "listing") and like in actions.models():
        attrs["like"] = like
    if base and base.after and flow == "quote":
        attrs["after"] = [dict(a) for a in base.after]
    return key, attrs


def runs_for_proposer(status: str, attrs: dict) -> bool:
    """Oneren kullanicinin isi bu tanimla hemen yurur mu? Acik islem her zaman. Onerilen islem de, para ve hukuk dahil
    (108); yalniz saglik ve kapali alan (ise alim, bagis) yonetici onayini bekler. Kapatilan islem yurumez."""
    if status == "active":
        return True
    return status == "proposed" and attrs.get("risk") != "health" and not attrs.get("area")


async def _known(conn: AsyncConnection) -> dict[str, dict]:
    """Ayni anlam aranacak islemler: henuz herkese acilmamis oneriler (en yenisi once), sonra acik islemler."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT name, attributes FROM core.action_proposals()")
            out = {r["name"]: r["attributes"] or {} for r in await cur.fetchall()}
    except (errors.UndefinedFunction, errors.InsufficientPrivilege):
        out = {}
    return out | {a.key: {"label": a.label, "hint": a.hint} for a in actions.current().ordered() if a.route}


async def same(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, key: str, attrs: dict) -> str | None:
    """Ayni anlamda baska adli islem varsa onun anahtari. Model yalniz listeden numara secer; cevap yoksa yeni islem acilir."""
    known = await _known(conn)
    if key in known:
        return key
    if not known:
        return None
    words = set(key.split("_")) | set(str(attrs.get("hint") or "").split())
    rows = sorted(known.items(), key=lambda kv: -len(words & (set(kv[0].split("_")) | set(fold(str(kv[1].get("hint") or "")).split()))))[:MAX_KNOWN]
    msg = json.dumps({"yeni": {"ad": attrs["label"], "tanim": attrs["hint"], "sonuc": attrs.get("result")},
                      "var": [{"no": n, "ad": a.get("label"), "tanim": a.get("hint"), **({"sonuc": a["result"]} if a.get("result") else {})}
                              for n, (_, a) in enumerate(rows, 1)]}, ensure_ascii=False)
    data, _err = await call_json(conn, owner_id=owner_id, intent_id=intent_id, purpose="action_same",
                                 prompt_version=prompts.SAME_ACTION_VERSION, system=prompts.SAME_ACTION_SYSTEM, user=msg)
    n = (data or {}).get("ayni")
    return rows[n - 1][0] if type(n) is int and 1 <= n <= len(rows) else None


def doc_spec(stored: dict, built: dict | None) -> dict | None:
    """Belge akisinin bu iste kullanacagi belge adi ve olculer. Kayitli tanim once gelir; onerilmis eski tanimda
    (062'den once) olcu yoksa modelin bu isteki onerisindeki olculer kullanilir (model kendi id'leriyle sorabilir)."""
    if stored.get("flow") != "record":
        return None
    measures = {s["id"]: s["measure"] for s in (built or {}).get("steps", []) if s.get("measure")}
    measures.update({s["id"]: s["measure"] for s in stored.get("steps", []) if s.get("measure")})
    return {"name": stored.get("doc") or (built or {}).get("doc"), "measures": measures,
            "parts": list(stored.get("doc_parts") or (built or {}).get("doc_parts") or [])}


async def need(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, proposal: dict | None, *,
               sensitive: bool = False) -> Need:
    """Isin ihtiyac duydugu islemi kur ya da var olani kullan. Hata akisi bozmaz (Need(key=None))."""
    if sensitive:
        return Need(None, reason="ozel nitelikli is")
    said = " ".join(str((proposal or {}).get("konu") or "").split())[:60] or None if isinstance(proposal, dict) else None
    b = build(proposal)
    if isinstance(b, str):
        return Need(None, reason=b)
    key, attrs = b
    if key not in actions.current().items and (twin := await same(conn, owner_id, intent_id, key, attrs)) and twin != key:
        await conn.execute(
            """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s,%s,'system','app','internal','action_same',%s)""",
            (owner_id, intent_id, Jsonb({"asked": key, "used": twin})))
        key = twin
    if key in actions.current().items:   # zaten acik (model listedeki islemi yeniden tanimladi)
        a = actions.get(key)
        known = {"flow": a.flow, "doc": a.doc, "doc_parts": list(a.doc_parts), "steps": list(a.steps)} if a else {}
        return Need(key, status="active", doc=doc_spec(known, attrs), subject=said)
    async def ask(a: dict) -> dict | None:
        async with conn.transaction():
            return await (await conn.execute("SELECT * FROM core.action_need(%s, %s)", (key, Jsonb(a)))).fetchone()

    try:
        try:
            row = await ask(attrs)
        except errors.InvalidParameterValue as e:
            if "bilinmeyen alan" not in str(e) or "area" in attrs:
                raise
            row = await ask({k: v for k, v in attrs.items() if k not in ("result", "like", "typed")})      # 108 ya da 140 kurulu degil
    except (errors.UndefinedFunction, errors.InsufficientPrivilege) as e:
        log.warning("islem onerisi kaydedilemedi (061 kurulu degil?): %s", e)
        return Need(None, reason="sozluk kapali")
    except (errors.InvalidParameterValue, errors.ProgramLimitExceeded, errors.RaiseException) as e:
        log.info("islem onerisi reddedildi (%s): %s", key, e)
        return Need(None, reason=str(e).split("\n")[0][:200])
    status = row["status"] if row else None
    stored = (row["attributes"] if row else None) or attrs
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'system','app','internal','action_need',%s)""",
        (owner_id, intent_id, Jsonb({"key": key, "status": status, "flow": stored.get("flow"),
                                     "risk": stored.get("risk")})))
    if not status or not runs_for_proposer(status, stored):
        area = next((a for a in AREAS if a.key == stored.get("area")), None)
        return Need(None, status=status, reason="yonetici onayi bekleniyor" if status == "proposed" else "kapali",
                    waiting=status == "proposed", reply=area.reply if area else None)
    if actions.adopt(key, stored) is None:
        return Need(None, status=status, reason="kayit okunamadi")
    return Need(key, status=status, doc=doc_spec(stored, attrs), subject=said)
