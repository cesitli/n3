"""Sozlukte olmayan islemi o anda kurmak (061; model onerir, cekirdek denetler; Anayasa 1.1, 1.2).

Islem listesi bir sinir degildir: kullanici sozlukte olmayan somut bir is istediginde ("fatura kesmek", "dilekce
yazmak", "aidat toplamak") model islemi bir JSON kaydi olarak onerir. Cekirdek yalniz kaydin bicimine bakar:

  - ad (mastar, kisa), modele giden tek satirlik tanim, kullaniciya sorulacak 1-6 soru,
  - sonucun nasil uretilecegi: var olan dort akistan biri (quote: kisilerden teklif toplanir, listing: ilan,
    plan: katilim / oylama, record: ozet belge hazirlanir). Akislar cekirdektedir; islemler veride.
  - risk (normal | money | legal | health). Ozel nitelikli alan (health) islem olarak acilmaz (Anayasa 8.2).

Anahtar modelden alinmaz, addan turetilir ("Fatura kesmek" -> fatura_kesmek): ayni islem iki kez acilmaz.
Kayit `core.action_need` ile onerilir (031 kurallari; kanit esigi ve yonetici onayi aynen gecerli) ve oneren
kullanicinin isi kayitli tanimla hemen yurur. Baskasina karsi taraf olarak giden akis (quote, listing) para ya da
hukuk riskliyse yonetici onayina kadar yurumez: oneri kaydedilir, kullaniciya durum soylenir.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import actions
from app.cards.schema import _check_text
from app.llm.redact import has_sensitive
from app.places.tr import fold

log = logging.getLogger("n3.actions")

FLOWS = ("quote", "listing", "plan", "record")
RISKS = ("normal", "money", "legal", "health")
MAX_QUESTIONS = 6
# Akisin soru olmayan adimlari (karsi tarafin onayi, kapanis) tohumdaki ornek islemden alinir; belge akisinin
# tek adimi kapanistir.
_TAIL_FROM = {"quote": "get_service", "listing": "create_listing", "plan": "plan_event"}
_RECORD_TAIL = ({"id": "close", "primitive": "advance", "confirm": "self", "label": "Belgeyi hazırla"},)
_RECORD_OUTCOMES = ("prepared", "gave_up")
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
    doc: dict | None = None    # belge akisi: {"name": belgenin adi, "measures": {soru id: measure}} (062)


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
        tail = tuple(s for s in (base.steps if base else ()) if not str(s.get("label") or "").rstrip().endswith("?"))
        outs = base.outcomes if base and base.outcomes else ("gave_up",)
    ids = {q["id"] for q in qs}
    steps = qs + [dict(s) for s in tail if s.get("id") not in ids]
    attrs = {"label": label, "side": "supply" if flow == "listing" else "demand", "entry": ["chat"], "flow": flow,
             "hint": hint, "steps": steps, "outcomes": list(outs), "risk": risk, "order": 900}
    if flow == "record":
        name = " ".join(str(proposal.get("belge") or "").split())[:40]
        try:
            if len(name) >= 2:
                attrs["doc"] = _check_text(name)
        except ValueError:
            pass
        raw = proposal.get("belge_bolumleri")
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
    elif base and base.counterpart:
        attrs["counterpart"] = base.counterpart
    if base and base.after and flow == "quote":
        attrs["after"] = [dict(a) for a in base.after]
    return key, attrs


def runs_for_proposer(status: str, attrs: dict) -> bool:
    """Oneren kullanicinin isi bu tanimla hemen yurur mu? Acik islem her zaman. Onerilen islem: karsi tarafa giden
    akis (teklif, ilan) para / hukuk riskliyse yonetici onayina kadar yurumez; plan ve belge yalniz kullanicinin
    kendi bilgisini toplar ve ozetler, her zaman yurur."""
    if status == "active":
        return True
    if status != "proposed":
        return False
    return attrs.get("flow") in ("plan", "record") or attrs.get("risk") == "normal"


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
    b = build(proposal)
    if isinstance(b, str):
        return Need(None, reason=b)
    key, attrs = b
    if key in actions.current().items:   # zaten acik (model listedeki islemi yeniden tanimladi)
        a = actions.get(key)
        known = {"flow": a.flow, "doc": a.doc, "doc_parts": list(a.doc_parts), "steps": list(a.steps)} if a else {}
        return Need(key, status="active", doc=doc_spec(known, attrs))
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT * FROM core.action_need(%s, %s)", (key, Jsonb(attrs)))
            row = await cur.fetchone()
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
        return Need(None, status=status, reason="yonetici onayi bekleniyor" if status == "proposed" else "kapali",
                    waiting=status == "proposed")
    if actions.adopt(key, stored) is None:
        return Need(None, status=status, reason="kayit okunamadi")
    return Need(key, status=status, doc=doc_spec(stored, attrs))
