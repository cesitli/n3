"""Sistemin yapamadigi isler (136). Anayasa'nin tek kurali: zararli ya da kanuna aykiri olmayan her seyi yapabilmek icin
sistem kendini gelistirir. Neyin gelistirilecegi buradan bulunur: yapilamayan is, kisisel bilgisi cikarilmis kisa bir adla
yazilir ve kac farkli kisinin yasadigi sayilir. Sistem gece bunlari gruplar, nedenini bulur ve cozum onerir (think). Isaretler ve kararlar sozluktedir (db/seed/gaps.json), kodda yazmaz.

Kayit hicbir zaman sohbeti bozmaz: yazilamazsa gunluge dusulur, akis surer. Ogrenmeye katilmayan hesap sayilmaz.
"""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from itertools import groupby
from typing import Annotated
from uuid import UUID

from psycopg import AsyncConnection, Error, errors
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app import actions, catalog, lexicon
from app.db.pool import anon_tx, owner_tx
from app.llm.redact import has_sensitive
from app.places.tr import fold

log = logging.getLogger("n3.gaps")

MAX_LABEL = 120


@lru_cache(maxsize=1)
def book() -> dict:
    d = lexicon.seed_json("gaps.json")
    return {"special": d["special"], "limits": d["limits"], "ways": {x["key"]: x for x in d["ways"]}, "signals": {x["key"]: x for x in d["signals"]}, "statuses": {x["key"]: x for x in d["statuses"]}}


def _again() -> list[str]:
    return [k for k, x in book()["statuses"].items() if x.get("again")]


def _closed() -> list[str]:
    return [k for k, x in book()["statuses"].items() if not x["open"]]


async def note(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, signal: str, text: str | None = None, *,
               sensitive: bool = False) -> bool:
    """Yapilamayan isi yazar. text: isin adi ya da kisinin cumlesi; ad, telefon, adres gibi bilgiler cikarilir."""
    from app.privacy.anonymize import (  # app.privacy akisi ice aktarir: dongu olmasin
        known_names,
        opted_out,
        scrub,
    )

    b = book()
    try:
        async with conn.transaction():
            if await opted_out(conn, owner_id):
                return False
            label = b["signals"][signal].get("name")
            if label is None:
                raw = " ".join((text or "").split())
                if sensitive or has_sensitive(raw):
                    label = b["special"]
                else:
                    label = scrub(raw, await known_names(conn, owner_id)).strip()[:MAX_LABEL].strip()
            key = fold(label)[:MAX_LABEL].strip()
            if len(key) < 2:
                return False
            cur = await conn.execute("SELECT core.gap_add(%s, %s, %s, %s, %s) AS ok", (signal, key, label, intent_id, _again()))
            return bool((await cur.fetchone())["ok"])
    except errors.UndefinedFunction:      # 136 kurulmamis
        return False
    except Error as e:
        log.warning("eksik yazilamadi (%s): %s", signal, e)
        return False


async def expired(limit: int = 1000) -> int:
    """Gece gorevi: suresi sonucsuz dolan isler. Ad isin islemi ve turudur, kisinin yazdigi degil."""
    try:
        async with anon_tx() as conn:
            rows = await (await conn.execute("SELECT * FROM core.gaps_expired('expired', %s)", (limit,))).fetchall()
            await conn.execute("SELECT core.gaps_purge()")
    except errors.UndefinedFunction:
        return 0
    n = 0
    for owner_id, jobs in groupby(rows, key=lambda r: r["owner_id"]):
        async with owner_tx(owner_id) as conn:
            for r in jobs:
                a, t = actions.get(r["kind"]), catalog.get(r["type"]) if r["type"] else None
                name = " · ".join(x.label for x in (a, t) if x)
                n += await note(conn, owner_id, r["intent_id"], "expired", name or "Ne yapılacağı seçilmemiş iş", sensitive=r["sensitive"])
    return n


# ---------------------------------------------------------------------------
# Neden ve cozum: sistem bulur, yonetici yalniz karar verir
# ---------------------------------------------------------------------------
PURPOSE, VERSION = "gap_fix", "gaps/v1"
_SYSTEM = """Sen Çeşitli İlanlar'in (cesitliilanlar.com) gelistirme sorumlususun. Kisi ihtiyacini yazar; sistem anlar, adimlara boler, yapabildigini
kendisi yapar, gerekirse kisi, isletme ya da kurum bulur ve sonucu izler. Sana sistemin yapamadigi isler geliyor. Gorevin: ayni eksigi yasayan isleri bir
grupta toplamak, eksigin NEDENINI bulmak ve COZUMUNU yazmak. Okuyan kisi site sahibidir, yazilimci degildir: kisa ve sade yaz.

Girdi: yapabildikleri (bugun acik islemler), izne_bagli_alanlar (araciligini yalniz yetki belgesi olan yapabilir), okudugu_kaynaklar, gruplar (onceden yazilmis oneriler: no, baslik, neden, cozum, karar), eksikler (no, ad, isaret, kisi).

YALNIZCA su JSON nesnesini dondur:
{"gruplar": [{"no": <eksik onceki bir gruba aitse onun no'su | null>, "baslik": "<kisi neyi yapamadi, or. 'Fatura ödeyemiyorlar', en cok 80 karakter>",
  "neden": "<sistemde ne eksik, 1-2 cumle; tahminse 'sanırım' de>", "cozum": "<ne yapilacak, kisi icin ne degisecek, 1-3 cumle; somut>",
  "yol": "<<YOLLAR>>", "eksikler": [<eksik no'lari>]}]}

- Her eksik tam bir grupta olsun. Ayni cozumle bitecek isler ayni grupta: en az sayida, ama birbirine karismayan grup.
- Neden, istegin adini tekrar etmek degildir ("fatura odenemiyor cunku odeme yok" yazma); hangi adimin, bilginin, baglantinin ya da iznin eksik oldugunu soyle.
- Cozum "gelistirilmeli", "arastirilmali" gibi bos soz olmasin. Kanun izin istiyorsa yasal yolu yaz. Zararli ya da kanuna aykiri istegi yapmayi onerme: baslikta bunu soyle.
- Sayi, ucret, sure, sirket adi UYDURMA. Onceki grubun metnini yalniz yeni eksikler onu degistiriyorsa degistir.
"""


class _Group(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    no: int | None = None
    baslik: Annotated[str, Field(min_length=2)]
    neden: Annotated[str, Field(min_length=2)]
    cozum: Annotated[str, Field(min_length=2)]
    yol: str
    eksikler: list[int] = []


def _groups(raw: dict) -> list[_Group]:
    out = []
    for x in raw.get("gruplar") or [] if isinstance(raw.get("gruplar"), list) else []:
        try:
            out.append(_Group.model_validate(x))
        except ValidationError:
            continue
    return out


async def think(conn: AsyncConnection, owner_id: UUID) -> int:
    """Henuz incelenmemis eksikleri gruplar, nedenini ve cozumunu yazar. owner_id: katalog yoneticisi. Modele yalniz kisisel bilgisi
    cikarilmis is adlari ve sayilar gider. Donus: incelenen eksik sayisi."""
    from app.agent import answers  # answers -> ... -> gaps
    from app.llm.client import call_json

    b = book()
    lim = b["limits"]
    loose = await (await conn.execute("SELECT * FROM core.admin_gaps(true, %s)", (lim["batch"],))).fetchall()
    if len(loose) < lim["min_new"]:
        return 0
    fixes = await (await conn.execute("SELECT * FROM core.admin_gap_fixes('{}', %s)", (lim["groups"],))).fetchall()
    data = {"yapabildikleri": [a.label for a in actions.current().ordered()], "izne_bagli_alanlar": [f"{a['label']}: {a['hint']}" for a in lexicon.seed_json("action_areas.json")["areas"]],
            "okudugu_kaynaklar": [x.about() for x in answers.SOURCES.values()],
            "gruplar": [{"no": n, "baslik": f["title"], "neden": f["cause"], "cozum": f["solution"],
                         "karar": b["statuses"].get(f["status"], {}).get("label", "bekliyor")} for n, f in enumerate(fixes, 1)],
            "eksikler": [{"no": n, "ad": g["label"], "isaret": b["signals"].get(g["signal"], {}).get("label", g["signal"]), "kisi": g["people"]}
                         for n, g in enumerate(loose, 1)]}
    ways = "; ".join(f"{w['key']}: {w['about']}" for w in b["ways"].values())
    raw, err = await call_json(conn, owner_id=owner_id, intent_id=None, purpose=PURPOSE, prompt_version=VERSION, system=_SYSTEM.replace("<YOLLAR>", ways),
                               user=json.dumps(data, ensure_ascii=False), max_tokens=8000, timeout_s=120)
    if raw is None:
        log.warning("eksikler incelenemedi: %s", err)
        return 0
    seen: set[int] = set()
    for g in _groups(raw):
        mine = [n for n in dict.fromkeys(g.eksikler) if 1 <= n <= len(loose) and n not in seen]
        if not mine or g.yol not in b["ways"]:
            continue
        seen |= set(mine)
        old = fixes[g.no - 1]["id"] if g.no and 1 <= g.no <= len(fixes) else None
        await conn.execute("SELECT core.admin_gap_fix_save(%s, %s, %s, %s, %s, %s)",
                           (old, g.baslik[:160], g.neden[:600], g.cozum[:1200], g.yol, [loose[n - 1]["id"] for n in mine]))
    return len(seen)


async def nightly() -> int:
    """Gece gorevi: gunun eksikleri sabaha cozum onerisiyle hazir olur."""
    from app.llm.client import BudgetExceeded

    try:
        async with anon_tx() as conn:
            who = (await (await conn.execute("SELECT core.gaps_reader() AS id")).fetchone())["id"]
        if who is None:
            return 0
        async with owner_tx(who) as conn:
            return await think(conn, who)
    except errors.UndefinedFunction:
        return 0
    except BudgetExceeded as e:
        log.warning("eksikler incelenemedi: %s", e)
        return 0


class GapDecideIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Annotated[str, Field(max_length=40)]


async def waiting(conn: AsyncConnection) -> dict | None:
    """Yonetim ekrani: cozum onerileri, bu hafta en cok kisinin yasadigi ustte; henuz incelenmemisler ayri (136 kurulmadiysa None)."""
    b = book()
    try:
        async with conn.transaction():
            fixes = await (await conn.execute("SELECT * FROM core.admin_gap_fixes(%s, 50)", (_closed(),))).fetchall()
            loose = await (await conn.execute("SELECT * FROM core.admin_gaps(true, 50)")).fetchall()
    except errors.UndefinedFunction:
        return None
    return {"total": fixes[0]["total"] if fixes else 0,
            "statuses": [{"id": k, "label": x["label"], "act": x.get("act") or x["label"]} for k, x in b["statuses"].items()],
            "items": [{"id": str(r["id"]), "title": r["title"], "cause": r["cause"], "solution": r["solution"],
                       "way": b["ways"].get(r["way"], {}).get("label"), "status": r["status"], "status_label": b["statuses"].get(r["status"], {}).get("label"),
                       "week": r["week"], "people": r["people"], "asked": r["labels"], "last_at": r["last_at"].isoformat()} for r in fixes],
            "loose": {"total": loose[0]["total"] if loose else 0,
                      "items": [{"label": r["label"], "why": b["signals"].get(r["signal"], {}).get("label", r["signal"]), "people": r["people"]} for r in loose]}}


async def look(conn: AsyncConnection, owner_id: UUID) -> dict:
    """Yonetici geceyi beklemeden inceletir."""
    from app.agent.flow import FlowError
    from app.llm.client import BudgetExceeded

    try:
        n = await think(conn, owner_id)      # yetkiyi okudugu fonksiyon denetler
    except errors.UndefinedFunction as e:
        raise FlowError("Bu bölüm henüz kurulmadı.", 503) from e
    except errors.InsufficientPrivilege as e:
        raise FlowError("Bu işlem için yönetici yetkin yok.", 403) from e
    except BudgetExceeded as e:
        raise FlowError("Şu an inceleyemedim. Biraz sonra yeniden dene.", 503) from e
    if not n:
        raise FlowError("Şu an inceleyemedim. Biraz sonra yeniden dene.", 503)
    return {"ok": True, "looked": n}


async def decide(conn: AsyncConnection, gap_id: UUID, body: GapDecideIn) -> dict:
    from app.agent.flow import FlowError  # flow -> intents -> gaps

    if body.status not in book()["statuses"]:
        raise FlowError("Listeden bir karar seç.", 422)
    try:
        async with conn.transaction():
            await conn.execute("SELECT core.admin_gap_decide(%s, %s)", (gap_id, body.status))
    except errors.UndefinedFunction as e:
        raise FlowError("Bu bölüm henüz kurulmadı.", 503) from e
    except errors.InsufficientPrivilege as e:
        raise FlowError("Bu işlem için yönetici yetkin yok.", 403) from e
    except errors.NoDataFound as e:
        raise FlowError("Bulunamadı.", 404) from e
    return {"ok": True}
