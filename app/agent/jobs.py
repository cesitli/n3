"""Isler (vekil gorunumu): kullanicinin talepleri, her birinin "is karti" ve plani.

Plan adimlari ve durumlari cekirdekte, niyetin asamasindan (phase) ve kayitlardan TURETILIR;
model plan kurmaz, adimi tamamlandi saymaz. Bu modul yalniz okur (L0).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from uuid import UUID

from psycopg import AsyncConnection

from app import actions, limits
from app.agent.flow import FlowError, load_card
from app.agent.journeys import OFFER_BOOKING, journey_for, routes
from app.agent.roles import display
from app.cards.schema import CardEnvelope
from app.config import get_settings
from app.llm.client import get_provider
from app.llm.transfer import may_send, special_data_allowed

CLOSED = ("closed", "failed", "expired", "cancelled")
LIVE_CARD_PHASES = ("collect", "confirm", "pick_providers")
OPEN_WAIT_PHASES = ("awaiting_quotes", "gathering")   # bitmemis, karsi tarafin yanitini bekleyen isler
# Taslak: ozeti henuz onaylanmamis is. draft_ttl_hours boyunca dokunulmazsa Arsiv'de sayilir (kayit degismez,
# yalniz listeden cikar). Ise donmek (acmak, cevaplamak, Geri al) updated_at'i yeniler ve is geri gelir.
DRAFT_PHASES = ("collect", "confirm")
# Hic ilerletilmemis taslak (tek cevabi yok) ana listeyi sisirmesin: empty_draft_minutes sonra Arsiv'e duser.
_ARCHIVED = """((i.phase = ANY(%(drafts)s) AND i.updated_at < now() - make_interval(hours => %(draft_h)s))
  OR (i.phase = 'collect' AND coalesce(i.constraints -> 'answers', '[]'::jsonb) = '[]'::jsonb
      AND i.updated_at < now() - make_interval(mins => %(empty_m)s)))"""


# Kapanis ani: sonuca yazilan tarih. updated_at sonradan degisebilir (or. sohbeti silinince, 085).
_DONE_AT = "coalesce((i.result ->> 'at')::timestamptz, i.updated_at)"


def card_is_stale(card: CardEnvelope, phase: str) -> bool:
    """Bekleyen kart yenilenmeli mi: suresi dolmus (cevap reddedilir) ya da model o an yokken
    gosterilmis yedek kart ("Ne yapmak istiyorsunuz?") ve model artik calisiyor."""
    if card.expires_at <= datetime.now(timezone.utc):
        return True
    return phase == "collect" and card.provenance.source == "fallback" and get_provider().name != "fake"


# Isin ilani. Cevrim once biter (OFFSET 0): satir guvenliginde "n.id = (… ->> …)::uuid" anahtar indeksini kullanamaz,
# butun dugumler ya da sahibin butun ilanlari okunur; 1,8 milyon dugumde her sayfa icin 1,8 saniye suruyordu.
LISTING_ID = "(SELECT (i.constraints ->> 'listing_id')::uuid AS id OFFSET 0)"
_COUNTS = f"""
  (SELECT count(*) FROM core.auth_tokens t
    WHERE t.owner_id = i.owner_id AND t.intent_id = i.id AND t.token_type = 'magic_link'
      AND 'submit_quote' = ANY (t.scopes)) AS links,   -- adim (035) ve oda (038) baglantilari teklif istegi degildir
  (SELECT count(*) FROM core.events e
    WHERE e.owner_id = i.owner_id AND e.intent_id = i.id AND e.kind = 'quote_submitted') AS quotes,
  (SELECT count(*) FROM core.events e
    WHERE e.owner_id = i.owner_id AND e.intent_id = i.id AND e.kind = 'booking_requested') AS booking_requests,
  (SELECT count(*) FROM core.events e
    WHERE e.owner_id = i.owner_id AND e.intent_id = i.id AND e.kind = 'interest_received') AS interests,
  CASE WHEN i.phase = 'booking_live' THEN (SELECT (n.attributes ->> 'expires_at')::timestamptz
    FROM {LISTING_ID} l JOIN core.nodes n ON n.id = l.id
    WHERE n.owner_id = i.owner_id AND n.status = 'active') END AS page_until,
  CASE WHEN i.constraints ? 'listing_id' THEN EXISTS (SELECT 1 FROM {LISTING_ID} l JOIN core.nodes n ON n.id = l.id
    WHERE n.owner_id = i.owner_id AND n.status = 'active' AND coalesce((n.attributes ->> 'expires_at')::timestamptz > now(), true)) END AS on_air,
  CASE WHEN i.phase = 'fulfil' THEN core.match_view(i.id) END AS match_state
"""

_ROLE = """
  (SELECT r.name FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
    WHERE e.id = i.role_edge_id AND e.owner_id = i.owner_id) AS role_name,
  (SELECT r.attributes ->> 'label' FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
    WHERE e.id = i.role_edge_id AND e.owner_id = i.owner_id) AS role_label,
  (SELECT coalesce((r.attributes ->> 'sensitive')::boolean, false) FROM core.edges e JOIN core.nodes r ON r.id = e.target_id
    WHERE e.id = i.role_edge_id AND e.owner_id = i.owner_id) AS role_sensitive
"""

# Asama -> kullaniciya gorunen durum cumlesi (vekilin agzindan)
_STATUS = {
    "collect": "Birkaç bilgi eksik, seninle tamamlıyorum.",
    "confirm": "Hazır. Özete bir bakıp onaylaman yeterli.",
    "pick_providers": "Özet hazır. Talebini yayınla; istersen tanıdıklarına da sor.",
    "awaiting_quotes": "Bağlantılar hazır. Teklifleri bekliyorum.",
    "setup": "Sayfanı kurmamız gerekiyor.",
    "booking_live": "Sayfan yayında.",
}


PAGE_LIVE = "booking_live"
PAGE_RESULT = "Sayfan yayında"


PAGE_ENDED = "Sayfanın yayın süresi doldu. Yenilersen iletişim bilgilerin ve formların yeniden açılır."


def page_renew(until: datetime | None) -> dict | None:
    """Sayfanin suresi doldu mu, dolmasina az mi kaldi; baska zamanda None."""
    from app.agent.booking import RENEW_DAYS

    left = until - datetime.now(timezone.utc) if until else None
    if left is None or left.days >= RENEW_DAYS:
        return None
    return {"ended": left.total_seconds() <= 0, "days_left": max(0, left.days)}


def _page_caps(cons: dict) -> list[str]:
    return (cons.get("booking") or cons.get("booking_draft") or {}).get("capabilities") or []


CLOSED_STATUS = "Uygun sayfalara bak; birinden randevu iste."
UNDECIDED_STATUS = "Ne yapmak istediğini netleştirelim."
UNDECIDED_NOTE = "Niyetin netleştiğinde önizleme ve adımlar burada oluşacak."


def undecided(kind: str | None) -> bool:
    """Isin turu henuz belli degil (model 'unclear' dedi ya da yedek yol: kind='unknown'). Bu durumda plan
    adimi ve onizleme uretilmez; varsayilan ticari yol ("... teklif iste") varsayilmaz. Kullanici ne yapmak
    istedigini secince tur yazilir ve Pano o turun adimlariyla dolar."""
    if not kind or kind in ("unknown", "unclear"):
        return True
    if kind in routes() or kind == OFFER_BOOKING:
        return False
    from app.catalog import (
        current,  # eski is turleri: metni katalogda olan yol hala gecerli
    )

    return kind not in current().journeys and actions.journey_key(kind) is None


def _route(kind: str | None) -> str:
    """Isin yolu: etkin bir talep yoluysa kendisi; degilse (eski/kontrol turu) yol metninin anahtari."""
    return kind if kind and (kind in routes() or actions.is_proposed(kind)) else journey_for(kind).key


def catalog_plan(kind: str, phase: str | None) -> list[dict]:
    """Tedarikci katalogunun adimlari islemin kaydindan (116): urunler okununca ilki, yayina girince hepsi bitmistir."""
    steps = actions.get(kind).steps
    at = {"supply_ready": 1, "supply_live": len(steps)}.get(phase or "", 0)
    return [{"label": s["label"], "status": "done" if n < at else "now" if n == at else "next"} for n, s in enumerate(steps)]


def booking_plan(phase: str | None, pending: int, caps: list[str] | None = None) -> list[dict]:
    """Sayfa plani (isletme, kisi ya da rol). caps: sayfada acik yetenekler; saatler yalniz randevu varsa anilir."""
    live = phase == PAGE_LIVE
    what = "sundukların, çalışma saatleri, konum" if "booking" in (caps or []) else "sundukların, konum"
    steps = [
        ("İsteğini anladım: sana buradan ulaşılsın", True, False),
        (f"Sayfanı kur: {what}", live, not live),
        ("Yayınla ve bağlantını paylaş", live, False),
        (f"{pending} randevu isteği onayını bekliyor" if pending else "Gelen istekleri yanıtla", False, live),
    ]
    return [{"label": label, "status": "done" if done else ("now" if now else "next")} for label, done, now in steps]


def listing_plan(phase: str | None, listed: bool, interests: int, links: int, quotes: int,
                 paid: dict | None = None, free: bool = False) -> list[dict]:
    """Satan/sunan icin plan: ana yol ilan. Tanidiklara teklif baglantisi isteğe bağlı bir yan yol.
    paid: islemin ucretli adimi (actions.paid_step), yayindan once; free: kalemin fiyati acik degil ya da hesabin ucretsiz hakki var (090)."""
    order = ["collect", "confirm", "pick_providers", "awaiting_quotes"]
    at = order.index(phase) if phase in order else 0
    out_ = listed or links > 0
    got = interests + quotes
    due = bool(paid) and not free
    short = (paid or {}).get("short") or (paid or {}).get("label")
    fee = [] if not paid else [(f"{short}: şu an ücretsiz" if free else short if listed else paid["label"],
                                listed or (free and at >= 2), due and at >= 2 and not out_)]
    if fee and links > 0 and not listed:
        fee = []   # yalniz tanidiklara gonderildi: ilan yok, ucret de yok
    steps = [
        ("İsteğini anladım", True, False),
        ("Eksik bilgileri tamamlayalım", at > 0, at == 0),
        ("Özeti onayla", at > 1, at == 1),
        *fee,
        ("İlanını yayınla (istersen tanıdıklarına da gönder)", out_, at >= 2 and not out_ and not due),
        (f"{got} ilgi ve teklif geldi, değerlendir" if got else "İlgilenenleri ve teklifleri değerlendir",
         False, out_),
    ]
    return [{"label": label, "status": "done" if done else ("now" if now else "next")} for label, done, now in steps]


def steps_plan(route: str, phase: str | None, answered: set[str], *, linked: bool = False) -> list[dict]:
    """Planlama akisi: adimlar islem sozlugunden, teklif ve ilan adimi yok.
    Sorulan adimlar (etiketi '?' ile biter: Kimlerle? Tarih / saat? ...) tek adimda toplanir: "Detayları netleştir".
    Ozet onaylaninca (asama 'gathering') karsi tarafin onayli adimi (katilimcilara sor) baglanti kurulduysa
    tamamdir; son adim (sonucu kesinlestir) kullanicidadir ve onunla is kapanir."""
    x = actions.get(route)
    steps = list(x.steps) if x else []
    qs = [s for s in steps if str(s.get("label") or "").rstrip().endswith("?")]
    rest = [s for s in steps if s not in qs]
    asked = phase not in (None, "collect") or (bool(qs) and all(q.get("id") in answered for q in qs))
    out = [("İsteğini anladım", True)]
    if qs:
        out.append(("Detayları netleştir", asked))
    gathering = phase == "gathering"
    for s in rest:
        if s.get("confirm") in ("counterpart", "both"):
            out.append((str(s.get("label") or s.get("id")), gathering and linked))
        else:
            out.append((str(s.get("label") or s.get("id")), False))
    res, now = [], False
    for label, done in out:
        st = "done" if done else ("next" if now else "now")
        now = now or st == "now"
        res.append({"label": label, "status": st})
    return res


def plan_steps(phase: str | None, links: int, quotes: int, route: str, *, listed: bool = False,
               interests: int = 0, answered: set[str] | None = None, linked: bool = False,
               free: bool = False, closed: bool = False) -> list[dict]:
    """Vekilin plani. status: done | now | next. Tamamen cekirdek kurali. free: ucretli adimin fiyati acik degil.
    closed: teklif toplanmayan meslek (107); isin sonraki adimi bir sayfadan randevu istemektir."""
    if actions.solo(route):
        return steps_plan(route, phase, answered or set(), linked=linked)
    if closed:
        n = ("collect", "confirm").index(phase) if phase in ("collect", "confirm") else 2
        return [{"label": x, "status": "done" if i <= n else "now" if i == n + 1 else "next"}
                for i, x in enumerate(("İsteğini anladım", "Eksik bilgileri tamamlayalım", "Özeti onayla",
                                       "Listeden birini seç, sayfasından randevu iste"))]
    if actions.is_listing(route):
        return listing_plan(phase, listed, interests, links, quotes, actions.paid_step(route), free)
    who = actions.counterpart(route)   # islem sozlugunden: "ustalardan", "işletmelerden" ...
    order = ["collect", "confirm", "pick_providers", "awaiting_quotes"]
    at = order.index(phase) if phase in order else 0
    out_ = links > 0 or listed   # talep yayinda ya da rehberden bir kisiye baglanti gitti
    steps = [
        ("İsteğini anladım", True, False),
        ("Eksik bilgileri tamamlayalım", at > 0, at == 0),
        ("Özeti onayla", at > 1, at == 1),
        (f"Talebini yayınla ya da rehberindeki {who} teklif iste", out_, at >= 2 and not out_),
        ("Gelen ilgi ve teklifleri değerlendir", False, out_),
    ]
    out = [{"label": label, "status": "done" if done else ("now" if now else "next")}
           for label, done, now in steps]
    if quotes:
        out[-1]["label"] = f"{quotes} teklif geldi, önerimi onayla"
    elif interests:
        out[-1]["label"] = f"{interests} kişi ilgilendi, değerlendir"
    return out


def match_plan(state: dict | None, quote: dict | None) -> list[dict]:
    """Eslesme sonrasi plan (035): onceki adimlar tamam, sonra islemin `after` adimlari sirayla.
    Her adimda kimin onayi beklendigi yazilir; etiketler islem sozlugunden (veride, kodda degil)."""
    who = (quote or {}).get("provider") or "Karşı taraf"
    out = [{"label": "İsteğini anladım", "status": "done"},
           {"label": f"{who} ile devam etmeye karar verdin", "status": "done"}]
    cur = (state or {}).get("current")
    for s in (state or {}).get("steps", []):
        st = "done" if s["done"] else ("now" if s["id"] == cur else "next")
        label = s["label"]
        if st == "now" and (wait := waiting(s, who)):
            label += " (onay bekleniyor: " + ", ".join(wait) + ")"
        out.append({"label": label, "status": st})
    return out


def waiting(step: dict, who: str) -> list[str]:
    """Adimda onayi beklenen taraflar: "sen" ve/veya karsi tarafin adi."""
    out = []
    if step["confirm"] in ("self", "both") and not step["requester"]:
        out.append("sen")
    if step["confirm"] in ("counterpart", "both") and not step["provider"]:
        out.append(who)
    return out


def match_status(state: dict | None, quote: dict | None) -> str:
    who = (quote or {}).get("provider") or "Karşı taraf"
    cur = next((s for s in (state or {}).get("steps", []) if s["id"] == (state or {}).get("current")), None)
    if not cur:
        return f"{who} ile devam ediyorsun."
    if cur["confirm"] in ("self", "both") and not cur["requester"]:
        return f"{who} ile devam ediyorsun. \"{cur['label']}\" adımı senin onayını bekliyor."
    return f"{who} ile devam ediyorsun. \"{cur['label']}\" için onay bekleniyor: {who}."


def status_line(phase: str | None, links: int, quotes: int, *, route: str = "", listed: bool = False,
                interests: int = 0, fee_waiting: bool = False) -> str:
    if quotes:
        return f"{quotes} teklif geldi."
    if actions.is_catalog(route):
        return {"supply_live": "Kataloğun yayında.", "supply_ready": "Ürünler okundu. Ne satacağını ve fiyatını seçmen kaldı.",
                "setup": "Tedarikçinin ürün bağlantısını bekliyorum. Yapıştırdıysan ürünler okunuyor."}.get(phase or "", "Tedarikçinin ürünlerini birlikte ekliyoruz.")
    if actions.is_plan(route):
        return {"collect": "Planı birlikte kuruyoruz.", "confirm": "Plan hazır. Bir bakıp onaylaman yeterli.",
                "gathering": "Katılımcıların yanıtı bekleniyor; sonucu sen kesinleştirirsin."}.get(
            phase or "", "Plan üzerinde çalışıyorum.")
    if actions.is_record(route):
        return {"collect": "Bilgileri birlikte topluyoruz.", "confirm": "Belge hazır. Bir bakıp onaylaman yeterli.",
                "doc_draft": "Taslak hazır. Eksik bilgileri yazıp belgeyi kesmen yeterli."}.get(
            phase or "", "Belge üzerinde çalışıyorum.")
    if actions.is_listing(route) and phase in ("pick_providers", "awaiting_quotes"):
        if interests:
            return f"{interests} kişi ilanınla ilgilendi."
        if listed:
            return "İlanın yayında. İlgilenenleri bekliyorum."
        if fee_waiting:
            return "Havalen bekleniyor. Onaylanınca ilanın yayına girer."
        return "Hazır. İlanını yayınlaman yeterli."
    if phase in ("pick_providers", "awaiting_quotes"):
        if interests:
            return f"{interests} kişi talebinle ilgilendi."
        if listed:
            return "Talebin yayında. İlgilenen ya da teklif gelince burada görünür."
    if phase == "awaiting_quotes" and links:
        return f"{links} bağlantı hazırlandı. Teklifleri bekliyorum."
    if phase == "setup" and fee_waiting:
        return "Havalen bekleniyor. Onaylanınca sayfan yayına girer."
    return _STATUS.get(phase or "", "Üzerinde çalışıyorum.")


def _progress(steps: list[dict]) -> int:
    if not steps:
        return 0
    done = sum(1 for s in steps if s["status"] == "done")
    return round(100 * done / len(steps))


def _norm(v: object) -> str:
    return " ".join(str(v).casefold().replace("ı", "i").split())


def nice_value(v: object) -> str:
    """Gorunen deger: uzun sayilar binlik noktali ("2100000 - 2400000 TL" -> "2.100.000 - 2.400.000 TL").
    4 haneli sayilar (yil gibi) olduklari gibi kalir."""
    return re.sub(r"(?<![\d.,])\d{5,}(?![\d,])", lambda m: f"{int(m.group(0)):,}".replace(",", "."), str(v))


def _known(constraints: dict) -> list[dict]:
    """Is kartinda gorunen bilgiler: kullanicinin cevaplari (+ modelin cumleden anladiklari, oneri olarak).
    Modelin anladigi bir bilgi cevaplarda ya da basliktaki cumlede zaten varsa tekrar gosterilmez."""
    out = []
    said = [_norm(constraints.get("first_message") or "")]
    for a in constraints.get("answers", []) or []:
        if a.get("value") in (None, "") or a.get("type") == "photo_upload":   # resimlerin kendisi gorunur (photos.py)
            continue
        said.append(_norm(a.get("label", "")) + " " + _norm(a["value"]))
        out.append({"label": str(a.get("label", ""))[:80], "value": nice_value(a["value"])[:200],
                    "shared": bool(a.get("shared")), "source": "answer"})
    blob = " | ".join(said)

    def dup(v: object) -> bool:
        n = _norm(v)
        if not n:
            return True
        if n in blob or n[:5] in blob:  # "araba" ~ "arabami", "satmak" ~ "satmak istiyorum"
            return True
        digits = re.sub(r"\D", "", n)  # 220000 ~ "220000 km"
        return bool(digits) and digits in re.sub(r"\D", " ", blob).split()

    names = {"object": "Nesne", "action": "Eylem", "need": "İhtiyaç"}
    for k, v in (constraints.get("matrix") or {}).items():
        if k in names and v and not dup(v):
            out.append({"label": names[k], "value": str(v)[:200], "shared": False, "source": "understood"})
    for k, v in list((constraints.get("facts") or {}).items())[:8]:
        if isinstance(v, bool) or v in ("", None) or dup(v):
            continue
        out.append({"label": str(k).replace("_", " ").capitalize()[:80], "value": str(v)[:200],
                    "shared": False, "source": "understood"})
    return out


def job_title(constraints: dict, goal_summary: str) -> str:
    """Kullaniciya gorunen baslik: kullanicinin kendi cumlesi (maskelenmis), modelin ic ozeti degil."""
    t = " ".join(str(constraints.get("title") or constraints.get("first_message") or goal_summary or "").split())
    if len(t) > 60:
        t = t[:59].rsplit(" ", 1)[0] + "…"
    if not t:
        return "İsimsiz iş"
    first = "İ" if t[0] == "i" else ("I" if t[0] == "ı" else t[0].upper())
    return first + t[1:]


async def close_job(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    """Isi kapatir (kullanici eylemi, geri alinamaz ama veri silinmez). Acik baglantilar iptal edilir.
    030 kuruluysa "Vazgectim" sonucuyla kapanir (sonuc kaydi + olay); degilse eski yol."""
    from app.agent import outcomes  # dongusel ice aktarmayi onler

    if await outcomes.available(conn):
        try:
            await outcomes.close_intent(conn, owner_id, intent_id, outcomes.GAVE_UP)
        except outcomes.OutcomeError as e:
            raise FlowError("iş bulunamadı", 404) if e.status in (404, 409) else FlowError(str(e), e.status) from e
        return
    cur = await conn.execute(
        """UPDATE core.intents SET state = 'cancelled'
            WHERE id = %s AND owner_id = %s AND state NOT IN ('closed','failed','expired','cancelled')
           RETURNING id""",
        (intent_id, owner_id),
    )
    if not await cur.fetchone():
        raise FlowError("iş bulunamadı", 404)
    await conn.execute(
        """UPDATE core.auth_tokens SET revoked_at = now()
            WHERE owner_id = %s AND intent_id = %s AND token_type = 'magic_link'
              AND used_at IS NULL AND revoked_at IS NULL""",
        (owner_id, intent_id),
    )
    from app.agent.match import archive_for_intent  # dongusel ice aktarmayi onler

    await archive_for_intent(conn, owner_id, intent_id)  # gorunurluk de kalkar (13.11)
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','app','inbound','intent_cancelled','{}'::jsonb)""",
        (owner_id, intent_id),
    )


CLOSED_SAID = "“{}” işini kapattım. Yeniden istersen aynı cümleyi yazman yeter."
ASK_CLOSE = "“{}” işini kapatayım mı? {}Şimdiye kadar yapılanlar kaydında durur ama iş yeniden açılmaz. Kapatmazsan kaldığın yerde bekler."
KEPT_SAID = "Pencereyi kapattım. “{}” yayında kalıyor. İşin kendisini kapatmak istersen içine “iptal” yaz."
_LIGHT = ("collect", "confirm", "setup", "steps", "pick_providers")      # bu asamalarda baskasina giden ya da yazilmis bir sey olmayabilir


async def asked_close(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> bool:
    """Bu isin sohbetindeki son yanit "kapatayım mı?" sorusu muydu."""
    cur = await conn.execute("""SELECT payload ->> 'ask_close' = 'true' OR payload -> 'confirm' ->> 'op' = 'kapat' AND payload -> 'confirm' ->> 'job' = %s AS asked
                                  FROM core.events WHERE owner_id = %s AND intent_id = %s AND kind = 'chat_reply'
                                 ORDER BY created_at DESC, id DESC LIMIT 1""", (str(intent_id), owner_id, intent_id))
    row = await cur.fetchone()
    return bool(row and row["asked"])


async def give_up(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, sure: bool = False, doubt: bool = False) -> dict | None:
    """Kisi isi birakti: hangi turden ve asamada olursa olsun ayni kural. Kaybedecegi ya da baskasina giden bir sey yoksa is hemen
    kapanir; varsa (yayin, teklif, biten adim, yazilmis belge) bir kez sorulur, yine soylerse kapanir. sure: sozu acik ("iptal"),
    verdigi birkac cevap icin sorulmaz. doubt: sozu model yorumladi ("şimdilik kalsın" da olabilir), hep sorulur.
    Donus {"reply", "closed" | "ask_close"}; None: is yok."""
    cur = await conn.execute(
        f"""SELECT i.phase, i.constraints AS c, i.goal_summary, {_COUNTS}
              FROM core.intents i WHERE i.id = %(id)s AND i.owner_id = %(me)s AND i.state <> ALL(%(closed)s)""",
        {"id": intent_id, "me": owner_id, "closed": list(CLOSED)})
    r = await cur.fetchone()
    if r is None:
        return None
    from app.supply import state

    goods = await state.of(conn, owner_id, [str(intent_id)])
    c = r["c"] or {}
    title = job_title(c, r["goal_summary"])
    held = doubt or goods or r["phase"] not in _LIGHT or c.get("listing_id") or r["links"] or r["quotes"] or c.get("answers") and not sure
    if not held and r["phase"] == "steps":
        cur = await conn.execute("SELECT 1 FROM core.job_steps WHERE owner_id = %s AND intent_id = %s AND (state = 'done' OR child_id IS NOT NULL) LIMIT 1", (owner_id, intent_id))
        held = await cur.fetchone()
    if held and (doubt or not await asked_close(conn, owner_id, intent_id)):
        also = "Satıştaki ürünlerin de kalkar. " if goods else "Yayındaki kaydın da kalkar. " if r["on_air"] else ""
        from app.agent import bidding
        v = await bidding.view(conn, UUID(c["listing_id"])) if c.get("bid") and c.get("listing_id") else None
        if v and v.get("bids") and v["status"] in ("open", "won"):      # teklif toplayan vazgecerse ne olacagini once duyar (146)
            also += ("Kazanana yazdıysan yalnız onun, yazmadıysan hepsinin teklif ücreti döner; " if v["status"] == "won" else "Teklif verenlerin ücreti döner; ") + \
                "teklif aldıktan sonra vazgeçtiğin sonraki ilanlarında görünür. "
        return {"reply": ASK_CLOSE.format(title, also), "ask_close": True}
    await close_job(conn, owner_id, intent_id)
    return {"reply": CLOSED_SAID.format(title), "closed": True}


async def on_view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> str | None:
    """Yayinda olan (sayfa, ilan, satistaki katalog) isin adi; degilse None. Orada tek basina "kapat" pencereyi kapatir."""
    from app.supply import state

    cur = await conn.execute(f"SELECT i.phase, i.constraints AS c, i.goal_summary, {_COUNTS} FROM core.intents i WHERE i.id = %s AND i.owner_id = %s AND i.state <> ALL(%s)",
                             (intent_id, owner_id, list(CLOSED)))
    r = await cur.fetchone()
    if r is None:
        return None
    f = (await state.of(conn, owner_id, [str(intent_id)])).get(str(intent_id))
    return job_title(r["c"] or {}, r["goal_summary"]) if r["on_air"] or f and f["state"] == "live" else None


def _on_air(r: dict) -> bool:
    """Isin kaydi su an yayinda mi: yayindan kaldirilan ya da suresi dolan ilan yayinda sayilmaz."""
    has = bool((r["constraints"] or {}).get("listing_id"))
    return has and (r["kind"] == "offer_booking" or r.get("on_air") is not False)


async def _with_bids(conn: AsyncConnection, jobs: list[dict], rows: list[dict]) -> list[dict]:
    """Teklif toplayan ilanin (140) durumu: kac teklif geldi, en yuksegi. jobs: islerin satirlari, rows: gorunen ozetleri."""
    from app.agent import bidding

    for r, j in zip(jobs, rows, strict=True):
        if j["listed"] and bidding.on(r) and (v := await bidding.for_job(conn, r)) and (line := bidding.owner_line(v)):
            j |= {"status": line, "bids": v["bids"], **({"best_bid": v["top"]} if v.get("top") else {}), "bidding": v}
        elif not j["listed"] and r["phase"] == "awaiting_quotes" and bidding.on(r) and (v := await bidding.for_job(conn, r)) and (line := bidding.next_line(v)):
            j |= {"status": line, "bid_over": True}      # kazananla olmadi (145): "teklifleri bekliyorum" dogru olmaz
    return rows


async def _with_catalogs(conn: AsyncConnection, owner_id: UUID, rows: list[dict]) -> list[dict]:
    """Tedarikci katalogu olan isin durumu, dosyanin ve urunlerin su anki durumudur (app/supply/state.py)."""
    from app.supply import state

    feeds = await state.of(conn, owner_id, [j["intent_id"] for j in rows if j["catalog"]])
    for j in rows:
        if f := feeds.get(j["intent_id"]):
            j |= {"status": state.say(f, f["stats"].get("live")), "running": state.busy(f), "feed": sorted(state.flags(f)), "tell": state.tells(f)}
    return rows


def _summary_row(r: dict) -> dict:
    cons = r["constraints"] or {}
    route = cons.get("route") or r["kind"]
    links, quotes = int(r["links"]), int(r["quotes"])
    renew = None
    if r["kind"] == "offer_booking":
        n = int(r.get("booking_requests") or 0)
        steps = booking_plan(r["phase"], 0, _page_caps(cons))
        if renew := page_renew(r.get("page_until")):
            renew["name"] = (cons.get("booking") or {}).get("business_name")
        status = PAGE_ENDED if renew and renew["ended"] else status_line(r["phase"], 0, 0) + (
            f" Süresi {renew['days_left']} gün sonra bitiyor." if renew and renew["days_left"] else " Süresi bugün bitiyor." if renew else "") + (
            f" {n} randevu isteği geldi." if n else "")
    elif actions.is_catalog(r["kind"]):
        steps, status = catalog_plan(r["kind"], r["phase"]), status_line(r["phase"], 0, 0, route=r["kind"])
    elif r["phase"] == "steps":      # adimli is (137): durum isin kendi adimlarindan
        s = cons.get("steps") or {}
        from app.agent.steps import plan_of

        steps, status = plan_of(cons), s.get("say") or "Adımları çıkarıyorum."
    elif undecided(route):
        steps, status = [], UNDECIDED_STATUS
    elif r["phase"] == "fulfil" and cons.get("match"):
        steps = match_plan(r.get("match_state"), cons["match"].get("quote"))
        status = match_status(r.get("match_state"), cons["match"].get("quote"))
    else:
        key, listed, ints = _route(route), _on_air(r), int(r.get("interests") or 0)
        steps = plan_steps(r["phase"], links, quotes, key, listed=listed, interests=ints, answered=_answered(cons),
                           linked=bool(cons.get("poll")), free=bool(r.get("step_free")))
        status = status_line(r["phase"], links, quotes, route=key, listed=listed, interests=ints,
                             fee_waiting=bool(r.get("fee_waiting")))
        if not listed and not links and limits.no_quotes(r):      # teklif toplanmayan meslek (107)
            steps = plan_steps(r["phase"], links, quotes, key, closed=True)
            status = CLOSED_STATUS if r["phase"] == "pick_providers" else status
    return {"intent_id": str(r["id"]), "title": job_title(cons, r["goal_summary"]), "phase": r["phase"],
            "status": status, "progress": _progress(steps),
            "links": links, "quotes": quotes, "updated_at": r["updated_at"].isoformat(),
            "role": display(r.get("role_name"), r.get("role_label")), "when": cons.get("when"),
            "role_key": r.get("role_name") or "personal",
            "sensitive": {"job": not may_send(cons), "role": bool(r.get("role_sensitive")) and not special_data_allowed()},
            "matrix": cons.get("matrix") or {},
            "page_renew": renew,       # sayfanin suresi doldu ya da dolmak uzere (084)
            "supply": actions.is_listing(_route(route)) if r["kind"] != "offer_booking" else False,
            "planning": actions.solo(_route(route)) if r["kind"] != "offer_booking" else False,
            "undecided": r["kind"] != "offer_booking" and undecided(route),
            "catalog": actions.is_catalog(r["kind"]),      # tedarikci katalogu (116): kendi ekrani acilir
            "your_turn": r["phase"] == "steps" and bool((cons.get("steps") or {}).get("you")),
            "listed": _on_air(r), "page": r["kind"] == "offer_booking",
            "has_card": bool(cons.get("current_card_id")), "archived": bool(r.get("archived")),
            # Eslesme sonrasi adimlar (035): kimle, hangi adimda, kimin onayi bekleniyor
            "match": ({"quote": cons["match"].get("quote"), **(r.get("match_state") or {})}
                      if r["phase"] == "fulfil" and cons.get("match") else None),
            # Isin urettikleri (teklif, baglanti, ilan, ilgilenen): rozet sayisi; ayrinti /v1/jobs/{id}/outputs
            "outputs": quotes + links + int(r.get("interests") or 0) + (1 if cons.get("listing_id") else 0)
                       + (1 if cons.get("document_id") else 0)}


def _answered(cons: dict) -> set[str]:
    return {str(a.get("id")) for a in cons.get("answers") or [] if a.get("value") not in (None, "")}


def _draft_params() -> dict:
    s = get_settings()
    return {"drafts": list(DRAFT_PHASES), "draft_h": s.draft_ttl_hours, "empty_m": s.empty_draft_minutes}


def model_rows(jobs: list[dict]) -> list[tuple[int, dict]]:
    """Modele adi verilebilecek isler (liste sirasi, is). Rizasi ya da aktarim dayanagi olmayan is modele hic gitmez,
    hassas rolun adi yazilmaz (KVKK md.6 ve 9)."""
    return [(n, {**j, "role": None if j["sensitive"]["role"] else j["role"]})
            for n, j in enumerate(jobs, 1) if not j["sensitive"]["job"]]


def job_groups(j: dict) -> set[str]:
    """Isin listelerdeki yeri: you (kisiyi bekliyor), ready (teklif geldi), run (calisiyor), live (yayinda, suruyor).
    Sira ekrandaki rozetle aynidir (chat.js jobState). Teklif gelmis ilan hala yayindadir: ikisinde de sayilir.
    answers: karsi taraftan yanit bekleniyor."""
    phase, renew = j["phase"], j.get("page_renew") or {}
    if j.get("running") and phase != "supply_live":      # saatlik yenileme sürerken katalog yayindadir
        return {"run"}
    if phase == "fulfil":
        return {"live"}
    out = {"live"} if j.get("listed") and phase in ("pick_providers", "awaiting_quotes") else set()
    if j.get("quotes"):
        return out | {"ready"}
    if out:
        return out | {"answers"}
    if j.get("planning") and phase == "gathering":
        return {"live", "answers"}
    if phase == "steps":
        return {"you"} if j.get("your_turn") else {"run"}
    if phase in ("collect", "confirm", "pick_providers", "setup", "doc_draft") or renew.get("ended"):
        return {"you"}
    if phase == "booking_live":
        return {"live"}
    return {"run", "answers"} if phase == "awaiting_quotes" else {"run"}


async def list_jobs(conn: AsyncConnection, owner_id: UUID, limit: int = 10, *, archived: bool = False) -> list[dict]:
    """Suren isler; archived=True ise Arsiv (uzun suredir dokunulmayan taslaklar)."""
    cur = await conn.execute(
        f"""SELECT i.id, i.kind, i.phase, i.goal_summary, i.constraints, i.updated_at, {_ARCHIVED} AS archived,
                   {_ROLE}, {_COUNTS}
              FROM core.intents i
             WHERE i.owner_id = %(me)s AND i.state <> ALL(%(closed)s) AND i.ttl_expires_at > now()
               AND {_ARCHIVED} = %(archived)s
             ORDER BY coalesce((i.constraints ->> 'priority')::int, 9), i.updated_at DESC
             LIMIT %(lim)s""",
        {"me": owner_id, "closed": list(CLOSED), "archived": archived, "lim": limit, **_draft_params()},
    )
    rows = await _mark_free(conn, await cur.fetchall())
    out = await _with_bids(conn, rows, [_summary_row(r) for r in rows])
    return await _with_catalogs(conn, owner_id, [{k: v for k, v in j.items() if k != "bidding"} for j in out])


async def attach(conn: AsyncConnection, owner_id: UUID, child: UUID, parent: UUID) -> bool:
    """Bir sohbetten baslayan islem (ust is -> alt is). Bag yalniz bilgidir: iki is de kendi basina yasar, birinin
    kapanmasi ya da silinmesi otekini etkilemez. Yalniz simdi acilan is baglanir (zaten suren bir ise donulduyse o
    bu sohbetten baslamamistir); ust is kullanicinin kendi isi ve alt isten eski olmali (dongu olmaz)."""
    cur = await conn.execute(
        """UPDATE core.intents c SET parent_intent_id = p.id
             FROM core.intents p
            WHERE c.id = %s AND c.owner_id = %s AND c.parent_intent_id IS NULL
              AND c.created_at > now() - interval '3 minutes'
              AND p.id = %s AND p.owner_id = c.owner_id AND p.id < c.id
           RETURNING c.id""", (child, owner_id, parent))
    return await cur.fetchone() is not None


async def family(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Bu sohbetten baslayan islemler (children: baslik, durum, asama) ve bu isi baslatan is (parent)."""
    cur = await conn.execute(
        f"""SELECT i.id, i.kind, i.phase, i.state, i.goal_summary, i.constraints, i.result, i.updated_at,
                   {_ARCHIVED} AS archived, {_ROLE}, {_COUNTS}
              FROM core.intents i
             WHERE i.owner_id = %(me)s AND i.parent_intent_id = %(id)s
               AND NOT coalesce((i.constraints ->> 'erased')::boolean, false)
               AND (i.state <> ALL(%(closed)s) OR i.result ? 'outcome')
             ORDER BY i.id LIMIT 20""",
        {"me": owner_id, "id": intent_id, "closed": list(CLOSED), **_draft_params()})
    kids = []
    for r in await _mark_free(conn, await cur.fetchall()):
        row, res = _summary_row(r), r["result"] or {}
        over = r["state"] in CLOSED
        kids.append({**{k: row[k] for k in ("intent_id", "title", "phase", "status", "progress", "quotes", "listed",
                                            "supply", "planning", "undecided", "page_renew")},
                     **({"closed": True, "status": res.get("label") or "Sonuçlandı", "progress": 100,
                         "result": {"label": res.get("label") or "Sonuçlandı", "matched": bool(res.get("matched"))}}
                        if over else {})})
    cur = await conn.execute(
        """SELECT p.id, p.goal_summary, p.constraints FROM core.intents i
             JOIN core.intents p ON p.id = i.parent_intent_id AND p.owner_id = i.owner_id
            WHERE i.id = %s AND i.owner_id = %s AND NOT coalesce((p.constraints ->> 'erased')::boolean, false)""",
        (intent_id, owner_id))
    p = await cur.fetchone()
    return {"children": kids,
            "parent": {"intent_id": str(p["id"]), "title": job_title(p["constraints"] or {}, p["goal_summary"])} if p else None}


async def _mark_free(conn: AsyncConnection, rows: list[dict]) -> list[dict]:
    """Ucretli adimi olan islerde kalemin fiyati acik degilse adim planda "şu an ücretsiz" gorunur (072)."""
    from app import fees

    out, seen = [], {}                      # ayni islem ve tur icin fiyat bir kez okunur
    for r in rows:
        c = r["constraints"] or {}
        k = (c.get("route") or r["kind"], c.get("type"))
        if actions.paid_step(k[0]) and k not in seen:
            seen[k] = (await fees.quote(conn, k[0], c))["amount_kurus"] is None
        out.append({**r, "step_free": seen.get(k, False)})
    paying = [r["id"] for r in rows if (r["constraints"] or {}).get("on_payment")]      # odeme baslatilmis isler
    waiting_fee = await fees.waiting_for(conn, paying) if paying else set()
    for r in out:
        r["fee_waiting"] = str(r["id"]) in waiting_fee
    return out


async def list_done(conn: AsyncConnection, owner_id: UUID, limit: int = 8, days: int = 60, *,
                    role_edge_id: UUID | None = None, for_model: bool = False) -> list[dict]:
    """Son sonuclanan isler (denklemin "= Sonuc" tarafi): baslik ve sonucun sozlukteki adi.
    Sonuc yalniz core.close_intent ile yazilir (030); sonucsuz kapananlar (eski yol) listede yoktur.
    for_model: yalniz bu rolun, ozel nitelikli olmayan isleri (KVKK md.6 ve 9)."""
    cur = await conn.execute(
        f"""SELECT i.id, i.goal_summary, i.constraints, i.result, {_DONE_AT} AS done_at
             FROM core.intents i
            WHERE i.owner_id = %(me)s AND i.state = ANY(%(closed)s) AND i.result ? 'outcome'
              AND NOT coalesce((i.constraints ->> 'erased')::boolean, false)   -- kaydi silinen is listede yok
              AND {_DONE_AT} > now() - make_interval(days => %(days)s)
              AND (NOT %(model)s OR i.role_edge_id IS NOT DISTINCT FROM %(role)s::uuid
                                AND NOT coalesce((i.constraints ->> 'sensitive_flag')::boolean, false))
            ORDER BY done_at DESC
            LIMIT %(lim)s""",
        {"me": owner_id, "closed": list(CLOSED), "days": days, "lim": limit, "model": for_model, "role": role_edge_id},
    )
    out = []
    for r in await cur.fetchall():
        res = r["result"] or {}
        out.append({"intent_id": str(r["id"]), "title": job_title(r["constraints"] or {}, r["goal_summary"]),
                    "outcome": res.get("outcome"), "label": res.get("label") or "Sonuçlandı",
                    "matched": bool(res.get("matched")), "at": r["done_at"].isoformat()})
    return out


async def equation(conn: AsyncConnection, r: dict, route: str) -> dict:
    """Isin denklemi (Rol x Tur x Islem = Sonuc): adlar sozluklerden gelir (islem sozlugu, katalog, sonuc
    sozlugu); kodda sektor ya da islem adi yoktur. Aktor istemcide bilinir (kim olarak calisildigi)."""
    from app import catalog
    from app.agent.outcomes import outcome_types

    cons = r["constraints"] or {}
    # isletme sayfasinda tur, sayfanin kendi turudur (kurulumdan)
    t = catalog.get(cons.get("type") or (cons.get("booking") or cons.get("booking_draft") or {}).get("business_type"))
    known = route != "unknown"
    try:
        outs = list(dict.fromkeys(o["label"] for o in await outcome_types(conn, route) if o["label"])) if known else []
    except Exception:  # noqa: BLE001  sozluk yoksa denklem yine cizilir, yalniz sonuc listesi bos kalir
        outs = []
    # Sayfa kurulumu yayinla sonuclanir; is acik kalir (istekler buraya duser) ama sonucu bellidir
    a, page = actions.get(route), {}
    if a and a.flow == "page_setup":
        live = r.get("phase") == PAGE_LIVE
        done = a.result or PAGE_RESULT
        outs, page = ([] if live else [done, *outs]), ({"result": done} if live else {})
    return {"role": display(r.get("role_name"), r.get("role_label")),
            "type": t.label if t else None,
            # onerilen islem (061) de adiyla gorunur (sozluk listesinde yok, isin kendisinde var)
            "action": (actions.labels().get(route) or (a.label if a else None)) if known else None,
            "outcomes": outs, **page}


def _chat_state(cons: dict, work: bool) -> dict:
    """Islem sohbetten bagimsiz (085). work: sohbet silinince is durur mu; talk_erased: sohbeti silinmis mi."""
    return {"work": work, "talk_erased": bool(cons.get("talk_erased_at"))}


async def closed_detail(conn: AsyncConnection, r: dict) -> dict:
    """Sonuclanmis is: salt okunur ozet (baslik, sonuc, denklem). Kart, plan ve yazma yoktur. Sonucsuz kapanan
    (eski yol) ya da kaydi silinen is bulunmaz sayilir."""
    cons, res = r["constraints"] or {}, r.get("result") or {}
    if "outcome" not in res or cons.get("erased"):
        raise FlowError("iş bulunamadı", 404)
    kind = cons.get("route") or r["kind"]
    route = "offer_booking" if r["kind"] == "offer_booking" else "unknown" if undecided(kind) else _route(kind)
    label = res.get("label") or "Sonuçlandı"
    from app.privacy import has_work  # dongusel ice aktarmayi onler

    eq = await equation(conn, r, route)
    rv = None
    if res.get("matched"):
        from app.agent import reviews

        rv = await reviews.for_job(conn, r["id"], await reviews.reviewed(conn, r["owner_id"]))
    return {"intent_id": str(r["id"]), "title": job_title(cons, r["goal_summary"]), "closed": True, **({"review": rv} if rv else {}),
            "phase": r["phase"], "route": route, "role": eq["role"], "role_key": r.get("role_name") or "personal",
            "updated_at": r["updated_at"].isoformat(), "plan": [], "card": None, "known": [],
            "result": {"outcome": res.get("outcome"), "label": label, "matched": bool(res.get("matched")),
                       "at": res.get("at") or r["updated_at"].isoformat()},
            **_chat_state(cons, await has_work(conn, r["id"])), **await family(conn, r["owner_id"], r["id"]), "equation": {**eq, "result": label}}


async def count_archived(conn: AsyncConnection, owner_id: UUID) -> int:
    cur = await conn.execute(
        f"""SELECT count(*) AS n FROM core.intents i
             WHERE i.owner_id = %(me)s AND i.state <> ALL(%(closed)s) AND i.ttl_expires_at > now() AND {_ARCHIVED}""",
        {"me": owner_id, "closed": list(CLOSED), **_draft_params()},
    )
    return int((await cur.fetchone())["n"])


# Istek bildiren dolgu sozcukleri (sadelestirilmis): basligin konusunu degistirmez
_FILLER = set("istiyorum istiyoruz istiyom isterim lazim gerek gerekiyor bir icin benim ben ve de da".split())


def _fold(text: str) -> str:
    """Karsilastirma anahtari: kucuk harf, Turkce harfler sadelestirilir, noktalama atilir."""
    t = str(text or "").replace("İ", "i").replace("I", "ı").lower()
    t = t.translate(str.maketrans("ıiğüşöçâîû", "iigusocaiu"))
    return " ".join("".join(ch if ch.isalnum() else " " for ch in t).split())


def similar_titles(a: str, b: str) -> bool:
    """Iki is basligi ayni isi mi anlatiyor: sadelestirilmis metin ayni ya da sozcuk kokleri (ilk 5 harf)
    buyuk olcude ortak ("Arkadaşlarla yarın akşam takılmak" ~ "arkadaşlarımla yarın akşam takılacağım").
    Farkli gun/zaman ("bu akşam" / "yarın akşam") ayri is sayilir."""
    fa, fb = (" ".join(w for w in _fold(x).split() if w not in _FILLER) for x in (a, b))
    if not fa or not fb:
        return False
    if fa == fb:
        return True
    ka, kb = {w[:5] for w in fa.split()}, {w[:5] for w in fb.split()}
    common = ka & kb
    return len(common) >= 2 and len(common) / len(ka | kb) >= 0.75


async def similar_open(conn: AsyncConnection, owner_id: UUID, text: str, *, role_edge_id: UUID | None = None,
                       any_role: bool = True) -> dict | None:
    """Benzer baslikta bitmemis is (seni bekleyen asamalar + yanit bekleyenler: teklif, katilim).
    any_role=False ise yalniz ayni roldeki isler. Donus: {"intent_id", "title", "role"} | None."""
    cur = await conn.execute(
        f"""SELECT i.id, i.role_edge_id, i.goal_summary, i.constraints, {_ROLE}
              FROM core.intents i
             WHERE i.owner_id = %(me)s AND i.state <> ALL(%(closed)s) AND i.ttl_expires_at > now()
               AND i.phase = ANY(%(phases)s) AND i.kind <> 'offer_booking'
             ORDER BY i.updated_at DESC LIMIT 80""",
        {"me": owner_id, "closed": list(CLOSED), "phases": [*LIVE_CARD_PHASES, *OPEN_WAIT_PHASES]},
    )
    for r in await cur.fetchall():
        if not any_role and r["role_edge_id"] != role_edge_id:
            continue
        cons = r["constraints"] or {}
        title = job_title(cons, r["goal_summary"])
        if similar_titles(text, title) or similar_titles(text, cons.get("first_message") or ""):
            return {"intent_id": str(r["id"]), "title": title,
                    "role": display(r.get("role_name"), r.get("role_label"))}
    return None


async def restore_job(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> None:
    """Arsivdeki taslagi geri alir: dokunmak (updated_at) yeterli."""
    cur = await conn.execute(
        """UPDATE core.intents SET constraints = constraints || jsonb_build_object('restored_at', now())
            WHERE id = %s AND owner_id = %s AND state NOT IN ('closed','failed','expired','cancelled')
           RETURNING id""",
        (intent_id, owner_id),
    )
    if not await cur.fetchone():
        raise FlowError("iş bulunamadı", 404)


async def job_detail(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, closed_ok: bool = False) -> dict:
    """closed_ok: sonuclanmis is salt okunur ozetiyle doner (is sayfasi); yoksa kapali is bulunmaz sayilir."""
    cur = await conn.execute(
        f"""SELECT i.id, i.owner_id, i.kind, i.phase, i.state, i.goal_summary, i.constraints, i.result, i.updated_at,
                   {_ARCHIVED} AS archived, {_ROLE}, {_COUNTS}
              FROM core.intents i
             WHERE i.id = %(id)s AND i.owner_id = %(me)s""",
        {"id": intent_id, "me": owner_id, **_draft_params()},
    )
    r = await cur.fetchone()  # RLS: baskasinin niyeti hic gorunmez
    if not r:
        raise FlowError("iş bulunamadı", 404)
    if r["state"] in CLOSED:
        if not closed_ok:
            raise FlowError("iş bulunamadı", 404)
        return await closed_detail(conn, r)
    r = (await _mark_free(conn, [r]))[0]
    cons = r["constraints"] or {}
    open_kind = cons.get("route") or r["kind"]
    unsure = r["kind"] != "offer_booking" and undecided(open_kind)
    route = "unknown" if unsure else _route(open_kind)
    links, quotes = int(r["links"]), int(r["quotes"])
    steps = [] if unsure else plan_steps(
        r["phase"], links, quotes, route, listed=_on_air(r),
        interests=int(r.get("interests") or 0), answered=_answered(cons), linked=bool(cons.get("poll")),
        free=bool(r.get("step_free")),
        closed=limits.no_quotes(r) is not None and not cons.get("listing_id") and not links)
    if r["phase"] == "steps":
        from app.agent.steps import plan_of

        steps = plan_of(cons)
    if r["phase"] == "fulfil" and cons.get("match"):
        steps = match_plan(r.get("match_state"), cons["match"].get("quote"))
    if r["kind"] == "offer_booking":
        from app.agent.booking import KIND, business_bookings

        route = KIND
        lid = cons.get("listing_id")
        pending = [b for b in await business_bookings(conn, owner_id, UUID(lid)) if b["status"] == "pending"] if lid else []
        steps = booking_plan(r["phase"], len(pending), _page_caps(cons))

    if actions.is_catalog(r["kind"]):      # tedarikci katalogu (116): adimlari islemin kaydindadir
        steps = catalog_plan(r["kind"], r["phase"])

    card, stale = None, False
    cid = cons.get("current_card_id")
    if r["phase"] in LIVE_CARD_PHASES and cid:
        try:
            env = await load_card(conn, owner_id, UUID(cid))
        except (FlowError, ValueError):
            env = None
        if env is not None and card_is_stale(env, r["phase"]):
            stale = True  # sayfa POST /v1/jobs/{id}/next ile yenisini ister
        elif env is not None:
            card = env.model_dump(mode="json", by_alias=True)

    from app.agent.booking import suggests_offer
    from app.agent.edit import editable
    from app.privacy import has_work  # dongusel ice aktarmayi onler

    known = _known(cons) if r["kind"] != "offer_booking" else []
    row = (await _with_catalogs(conn, owner_id, await _with_bids(conn, [r], [_summary_row(r)])))[0]
    if (bid := row.get("bidding")) and steps:      # teklif toplanirken sahibinin yapacagi bir sey yok: kazanani sure belirler (140)
        steps[-1]["label"] = f"Teklifler geliyor, süre bitince en {'düşük' if bid.get('best') == 'low' else 'yüksek'} teklif kazanır"
    return {**row, "route": route, "known": known, "plan": steps, "progress": _progress(steps),
            "card": card, "card_stale": stale, "suggest_offer_booking": suggests_offer(r),
            "editable": editable(r["kind"], r["phase"], cons),   # onayli bilgiler degistirilebilir (edit.py)
            **_chat_state(cons, await has_work(conn, intent_id)), **await family(conn, owner_id, intent_id),
            "equation": await equation(conn, r, route)}
