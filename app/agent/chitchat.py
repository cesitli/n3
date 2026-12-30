"""Serbest sohbet (1. kademe): is acmayan mesajlarin yaniti ve dokunulacak oneriler.

Yalniz selamdan olusan ilk mesaj modele gitmez (Anayasa 16.1, katman merdiveni: once kural). Yine de yanit
sabit degildir: gunun saati, kullaniciyi bekleyen isler, gelen teklifler ve isletme sayfasinin durumu gibi
GERCEK kayitlardan kurulur. Sohbet surerken (ekranda onceki mesaj varken) her mesaj modele gider.

Oneri cipleri de veridir: seni bekleyen isler, acik isletme araclarinin eylemleri (modul kaydi) ve islem
sozlugundeki yollar (031). Koda yazili ornek cumle listesi yoktur.
"""
from __future__ import annotations

import re
import zlib
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app import actions

TZ = ZoneInfo("Europe/Istanbul")
DOOR = "Bunun için bir iş açıp senin yerine ilgilenmemi ister misin?"
DOOR_AFTER = 2                 # ekranda bu kadar issiz mesaj varken gelen yanitta (3. mesaj) bir kez sorulur
DOOR_CHIPS = ["Evet, bir iş açalım", "Sadece sohbet ediyorum"]
_WAITS = ("collect", "confirm", "pick_providers", "setup", "supply_ready")
# Ayni durumda her seferinde ayni cumle cikmasin: kapanis cumlesi gune ve mesaja gore degisir
_ASK = ("Bugün halletmemi istediğin bir şey var mı, yoksa biraz sohbet mi edelim?",
        "Bugün ne halledelim? İstersen önce biraz sohbet de edebiliriz.",
        "Aklında halletmemi istediğin bir şey var mı? Yoksa sadece sohbet mi?")


def _fold(t: str) -> str:
    return t.replace("İ", "i").replace("I", "ı").lower()


# Kriz (kendine zarar verme) belirtisi: kural katmaninda yakalanir, modele gitmez, metni kaydedilmez.
# Yanit sabittir ve kisiyi acil yardima yonlendirir; is acilmaz, oneri ve kapi aralama yoktur.
_CRISIS = re.compile(
    r"intihar|kendimi\s*(öldür|oldur|asa|as\b|kes)|kendime\s*zarar|canıma\s*kıy|canima\s*kiy|"
    r"ölmek\s*istiyorum|olmek\s*istiyorum|yaşamak\s*istemiyorum|yasamak\s*istemiyorum|"
    r"hayatıma\s*son|hayatima\s*son|yaşamanın\s*anlamı\s*yok|yasamanin\s*anlami\s*yok|"
    r"ölsem\s*daha\s*iyi|olsem\s*daha\s*iyi")
CRISIS_REPLY = ("Bunu benimle paylaştığın için teşekkür ederim; şu an çok zor bir yerde olduğun anlaşılıyor. "
                "Kendine zarar verme düşüncen varsa lütfen hemen 112 Acil Çağrı Merkezi'ni ara ya da en yakın "
                "acil servise git. Güvendiğin birine, şimdi, nasıl hissettiğini söylemen de çok iyi gelir. "
                "Yalnız değilsin.")


def crisis(text: str) -> bool:
    return bool(_CRISIS.search(_fold(text)))


def hello(text: str, now: datetime | None = None) -> str:
    """Kullanicinin selamina ayni selamla; yoksa gunun saatine gore (Turkiye saati)."""
    low = _fold(text)
    for key, say in (("günaydın", "Günaydın"), ("gunaydin", "Günaydın"), ("iyi akşam", "İyi akşamlar"),
                     ("iyi aksam", "İyi akşamlar"), ("iyi gece", "İyi geceler"), ("selam", "Selam")):
        if key in low:
            return say
    h = (now or datetime.now(TZ)).astimezone(TZ).hour
    return "Günaydın" if 5 <= h < 11 else "İyi akşamlar" if 17 <= h < 22 else "İyi geceler" if h >= 22 or h < 5 \
        else "Merhaba"


def waiting(j: dict) -> bool:
    """Is, kisinin bir adimini mi bekliyor (kart, kurulum)?"""
    return not j.get("running") and j.get("phase") in _WAITS and bool(j.get("has_card") or j.get("phase") in ("setup", "supply_ready"))


def greeting(text: str, jobs: list[dict], pages: list, *, seed: str = "", now: datetime | None = None) -> str:
    """Ilk selamin yaniti: kayitlardan (bekleyen is, teklif, sayfa). Fiyat ya da tahmin yok."""
    hi = hello(text, now)
    ask = _ASK[zlib.crc32(f"{seed}:{(now or datetime.now(TZ)).date()}".encode()) % len(_ASK)]
    quotes = sum(int(j.get("quotes") or 0) for j in jobs)
    mine = [j for j in jobs if waiting(j)]
    if quotes:
        return f"{hi}! İşlerine {quotes} teklif gelmiş; istersen birlikte bakalım. Ya da yeni bir şey söyle."
    if len(mine) == 1:
        return f"{hi}! “{mine[0]['title']}” işin seni bekliyor; oradan devam edebiliriz ya da yeni bir şey söyleyebilirsin."
    if mine:
        return f"{hi}! {len(mine)} işin seni bekliyor, en yenisi “{mine[0]['title']}”. Oradan mı devam edelim?"
    if pages:
        return f"{hi}! Sayfan açık. Bugün bakmamı istediğin bir şey var mı, randevular, siparişler ya da başka bir iş?"
    if jobs:
        return f"{hi}, tekrar hoş geldin! {ask}"
    return f"{hi}! Hoş geldin. {ask}"


def chips(jobs: list[dict], caps: set[str], used_kinds: list[str]) -> list[str]:
    """Dokunulacak oneriler: bekleyen isler (basligi yazilinca kaldigi yerden devam onerilir), isletmesi olana acik
    modullerinin eylemleri, sonra islem sozlugundeki yollar (kullanicinin daha once kullandiklari once)."""
    from app.screens.compose import starters

    out: list[str] = []
    for j in jobs:
        if j.get("phase") in _WAITS and j.get("title") and len(out) < 2:
            out.append(str(j["title"]))
    if caps:
        out += [s for s in starters(caps) if s not in out][:2]
    keys = [k for k in actions.routes() if (x := actions.get(k)) and "chat" in x.entry]
    # once kullanicinin kullandiklari; sonra her akistan (teklif, ilan, plan ...) birer tane, sonra kalanlar
    used = [k for k in used_kinds if k in keys]
    rest = [k for k in keys if k not in used]
    first, flows = [], set()
    for k in rest:
        if actions.flow(k) not in flows:
            flows.add(actions.flow(k))
            first.append(k)
    out += [actions.get(k).label for k in [*used, *first, *[k for k in rest if k not in first]]]
    seen: set[str] = set()
    return [x for x in out if not (x in seen or seen.add(x))][:4]


async def context(conn: AsyncConnection, owner_id: UUID) -> tuple[list[dict], list, set[str], list[str]]:
    """Kullanicinin suren isleri, isletme sayfalari, acik modulleri ve son kullandigi is turleri."""
    from app.agent.jobs import list_jobs
    from app.assistant import actions as assistant

    jobs = await list_jobs(conn, owner_id, limit=10)
    pages = await assistant.owner_pages(conn, owner_id)
    caps = {c for p in pages for c in p.caps}
    cur = await conn.execute(
        """SELECT kind FROM core.intents WHERE owner_id = %s AND kind <> 'offer_booking'
            GROUP BY kind ORDER BY max(created_at) DESC LIMIT 6""", (owner_id,))
    return jobs, pages, caps, [r["kind"] for r in await cur.fetchall()]
