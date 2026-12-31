"""Sohbet turu: kisa dogal yanit + kucuk soru karti (dogrulama + bir yeniden deneme + yedek kart).

Her tur TEK model cagrisidir. Model niyet turunu, yaniti ve sonraki kucuk karti
ONERIR; niyetin asamasi, tur siniri, ozet/onay ve kisi secimi cekirdekte kalir.
"""
from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID, uuid4

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app import actions, gaps, law, modules, signals
from app.agent import answers, listing_card, options, prompts, replylearn, settle, stored, templates, wordlearn
from app.agent import chitchat
from app.agent import actionbuild
from app.agent.general import about_someone, follows_up, general_question, points_back
from app.agent.journeys import ANSWER, CHAT_ONLY, NEW_ACTION, OFFER_BOOKING, is_local, journey_for, kinds, routes
from app.agent.local_cards import LOCAL_REPLY, local_draft
from app.agent.memory import place_from, recall
from app.agent.roles import model_safe_role_labels, resolve_role
from app.agent.split import (
    MIN_SEGMENTS,
    about_animal,
    asks,
    clean_title,
    create_intent,
    is_list,
    is_multi,
    multi_reply,
    own_practice,
    sensitive_category,
    single_pending,
    split_message,
)
from app.agent.typebuild import build_type
from app.agent.typebuild import find as find_type
from app.agent.typebuild import use as use_type
from app.agent.wants import MAX_PICKS, Pick
from app.cards import core_cards
from app.cards.schema import CardEnvelope, ModelCardDraft, Provenance, _check_text
from app.cards.validate import (
    CardInvalid,
    build_envelope,
    parse_model_draft,
)
from app.catalog import get as catalog_type
from app.catalog import open_action
from app.config import get_settings
from app.db.pool import watch
from app.llm.client import call_json, get_provider
from app.llm.redact import has_sensitive, redact
from app.llm.transfer import may_send
from app.places.tr import fold
from app.places.trades import trade_for
from app.tools.registry import ToolContext, run_tool

log = logging.getLogger("n3.agent")

# Yalniz selamlasmadan olusan mesaj: model yanit veremezse kayitlardan kurulan yedek selamla karsilanir.
_GREET = set("""merhaba merhabalar meraba mrb mrhb selam selamlar slm sa as selamün selamun selamünaleyküm aleyküm aleykum
aleykümselam günaydın gunaydin iyi günler gunler akşamlar aksamlar geceler hayırlı hayirli hey alo naber nbr nasılsın
nasilsin nasılsınız nasilsiniz kolay gelsin teşekkürler tesekkurler teşekkür tesekkur ederim sağol sagol sağolun
sagolun hocam abi abla kardeşim kardesim""".split())  # noqa: SIM905
# Iki kademeli sohbet (chitchat.py): is acmayan mesajlar birikince bir kez kapi aralanir
CHAT_DOOR = chitchat.DOOR
CHAT_DOOR_AFTER = chitchat.DOOR_AFTER
CHAT_DOOR_SUGGESTIONS = chitchat.DOOR_CHIPS
SENSITIVE_NOTICE = ("Bu bilgi özel nitelikli olabilir; bu iş için rıza vermediğin için yapay zekâya gönderilmedi. "
                    "Seçeneklerle devam edebilirsin.")
CONSENT_REPLY = "Bu konu özel nitelikli bilgi içeriyor. Onayın olmadan kaydetmedim; aşağıdan karar verebilirsin."
EDIT_REPLY = "Verdiğin bilgileri açtım. Değiştirmek istediğini düzelt ve kaydet."
EDIT_GONE = "Bu işte bir teklifle ilerliyorsun; bilgiler artık değişmez. İstersen yeni bir talep açabiliriz."
EDIT_OPEN = "Bu işi açıyorum; bilgilerini oradan değiştirebilirsin."
DUPLICATE_REPLY = "Bu iş zaten açık, kaldığımız yerden devam ediyoruz."
MANAGE = "manage"   # isletmesini sohbetle yonetiyor (modul eylemleri, app/assistant)
OFFER_BOOKING_REPLY = ("Anladım, müşterilerinin sana ulaşabileceği bir işletme sayfası kuralım. Sunduklarını, "
                       "çalışma saatlerini ve konumunu seç; randevu ve teklif isteğini açıp kapatabilirsin. "
                       "Yayınlayınca bağlantıyı paylaşırsın, gelen istekleri sen yanıtlarsın.")


def _words(text: str) -> list[str]:
    t = text.replace("İ", "i").replace("I", "ı").lower()
    return "".join(ch if ch.isalnum() else " " for ch in t).split()


def is_greeting(text: str) -> bool:
    words = _words(text)
    return 0 < len(words) <= 6 and all(w in _GREET for w in words)


MAX_ROUNDS = 4  # Sozlesmeler 1.5: bir niyette en cok 4 tur
FALLBACK_REPLY = "Tam anlayamadım, birkaç seçenekle ilerleyelim."
DONE_REPLY = "Teşekkürler, gereken bilgileri topladık. Bir göz atın:"
NEW_ACTION_WAIT_REPLY = ("Bu işlemi platforma eklenmek üzere kaydettim; önce bir yönetici bakacak. "
                         "Şimdilik aşağıdakilerden biriyle ilerleyebiliriz.")
UNROUTED_REPLY = ("Bunu yürütebileceğim işlerden birine bağlayamadım. Aşağıdakilerden biri mi? "
                  "Hiçbiri değilse bu işi kapatabilirsin; burada yapamadığım bir şey için kimseye teklif göndermem.")
PLACE_REPLY = "Son bir şey: iş nerede? İl ve ilçe yeter, açık adres sormam."
PLAN_REPLY = "Planı birlikte kuralım."
STEP_ROUNDS = 1     # adimli iste once en cok bir soru karti; kalanini adimlar ve sohbet toplar (137)
STEPS_REPLY = "Bunu birlikte adım adım çözelim."
DOC_FORM_REPLY = "Belgenin bilgilerini aşağıdaki formda doldur; hesabı ben yaparım, kesince numaralanır."
SIMILAR_REPLY = "Devam eden “{title}” işin var, oradan devam edelim mi?"
LIVE_PAGE_REPLY = "“{title}” sayfan zaten yayında. Oraya mı gidelim, yeni bir işe mi başlayalım?"
ROLE_SIMILAR_REPLY = "Bu rolde devam eden “{title}” işin var, oradan devam edelim mi?"


class OfferOut(BaseModel):
    """offer_booking: modelin anladigi sayfa yetenekleri ve sunulanlar (fiyat yok; isletme yazar)."""
    model_config = ConfigDict(extra="ignore")
    capabilities: list[str] = []
    items: list[str] = []

    @field_validator("capabilities")
    @classmethod
    def _caps(cls, v: list[str]) -> list[str]:
        return [c for c in dict.fromkeys(v) if c in modules.page_keys()]

    @field_validator("items")
    @classmethod
    def _items(cls, v: list[str]) -> list[str]:
        out = []
        for x in v:
            x = " ".join(str(x).split())
            if not 2 <= len(x) <= 40 or len(out) >= 8:
                continue
            try:
                _check_text(x)
            except ValueError:
                continue
            # kisisel bilgi ve fiyat sunulan adina girmez (fiyati yalniz isletme yazar)
            if redact(x) == x and not re.search(r"\d+\s*(tl|₺|lira)", x, re.IGNORECASE):
                out.append(x)
        return out


class AlsoOut(BaseModel):
    """Ayni ilk cumledeki baska bir bagimsiz is (or. 'bisikletimi satip telefon alacagim' -> telefon almak)."""
    model_config = ConfigDict(extra="ignore")
    kind: str
    title: Annotated[str, Field(min_length=1, max_length=60)]
    object: Annotated[str, Field(max_length=40)] | None = None
    action: Annotated[str, Field(max_length=30)] | None = None
    need: Annotated[str, Field(max_length=80)] | None = None

    @field_validator("title", "object", "action", "need")
    @classmethod
    def _plain(cls, v: str | None) -> str | None:
        return _check_text(" ".join(v.split())) if v else v


class TurnOut(BaseModel):
    """Modelin bir sohbet turu icin onerisi."""
    model_config = ConfigDict(extra="ignore")
    reply: Annotated[str, Field(min_length=1, max_length=answers.MAX_REPLY)]
    kind: str
    goal_summary: Annotated[str, Field(max_length=2000)] = ""
    facts: dict[str, str | int | float | bool] = {}
    ready: bool = False
    suggestions: Annotated[list[Annotated[str, Field(min_length=1, max_length=60)]], Field(max_length=4)] = []
    card: dict | None = None
    # Matris (Varlik x Rol x Nesne x Eylem): model onerir, cekirdek normalize eder (roles.py)
    role: str | None = None
    object: str | None = None
    action: str | None = None
    need: str | None = None
    offer: OfferOut | None = None
    steps: Annotated[list[dict], Field(max_length=5)] = []   # manage: modul eylemleri (cekirdek dogrular)
    # Ilk cumlede birden cok bagimsiz is: bu tur ilk is icindir, digerleri ayri is olarak acilir
    title: Annotated[str, Field(max_length=60)] | None = None
    also: Annotated[list[AlsoOut], Field(max_length=3)] = []
    # smalltalk: kullanici duygusunu paylasiyor (sikkin, uzgun, yorgun, stresli). Cekirdek o an is acmayi
    # onermez ve is onerisi cipi koymaz.
    care: bool = False
    # Kullanici acik islerinden birine donmek istiyor: girdideki "acik_isler" sira numarasi (cekirdek dogrular)
    devam: Annotated[int, Field(ge=1, le=20)] | None = None
    # devam ile birlikte: o isin durumu ("durum") ya da su an yapilabilecek islemi (control.py); cekirdek dogrular
    yap: Annotated[str, Field(max_length=40)] | None = None
    # yap tek tek urunlerle ilgiliyse kullanicinin andigi urunun adi; urunu cekirdek kisinin kendi katalogunda bulur
    urun: Annotated[str, Field(max_length=120)] | None = None
    # Az once sorulan islem onayina yaziyla "evet" dedi; sorunun gercekten soruldugunu cekirdek kayittan dogrular
    onay: bool = False
    # Baktigi kaydin sayfasindaki bolum ("satın alayım", "sahibine sorayım"): ekran o bolumu acar (onrecord.py)
    bolum: Annotated[str, Field(max_length=40)] | None = None
    # devam ile birlikte: kullanici o isin bilgilerini degistirmek istiyor (duzenleme formu acilir)
    duzenle: bool = False
    # Kullanici onerilen ya da suren isi istemiyor ("etmeyelim", "vazgectim"): is acilmaz, akis birakilir
    vazgec: bool = False
    # kind = answer: cevaptan once okunacak kaynaklar (answers.SOURCES); cekirdek okur, cevap okunandan yazilir
    oku: Annotated[list[dict], Field(max_length=answers.MAX_READS)] = []
    # Satin alinacak ya da bakilacak bir urun var: girdideki "satistaki_turler"den uyanlar; urunu cekirdek bulur (shelf.py)
    raflar: Annotated[list[Pick], Field(max_length=MAX_PICKS)] = []
    # Aranan urunun isini gorecek hizmetler ("halı yıkama makinesi" -> "halı yıkama"); turu cekirdek katalogdan bulur
    hizmet: Annotated[list[str], Field(max_length=3)] = []
    # Kullanici bir yerini gormek istiyor ("islerim", "hesabim"): girdideki "gidilecekler" anahtari
    git: Annotated[str, Field(max_length=40)] | None = None
    # kind = new_action: sozlukte olmayan islemin tanimi (ad, akis, sorular, risk); cekirdek denetler (061)
    yeni_islem: dict | None = None
    # Istenen isin bu sitenin bugun yapamadigi kismi, genel adiyla: gelistirilecekler listesine girer (gaps.py)
    eksik: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _nulls(cls, d):
        """Model bos alani null yazabilir ("vazgec": null): varsayilani olan alanda null, alanin yoklugu sayilir.
        Yoksa butun tur gecersiz olur ve kullanici modelin yerine yedek karti gorur."""
        if isinstance(d, dict):
            if isinstance(d.get("reply"), str):
                d = {**d, "reply": answers.tidy(d["reply"])}
            if d.get("suggestions") is not None:
                d = {**d, "suggestions": answers.chips(d["suggestions"])}
            if not isinstance(d.get("eksik"), str):      # kayit icindir: bicimi bozuksa tur gecersiz olmasin
                d = {**d, "eksik": None}
            if isinstance(d.get("oku"), list):
                d = {**d, "oku": [x for x in d["oku"] if isinstance(x, dict)][:answers.MAX_READS]}
            if d.get("raflar") is not None:     # bozuk bir raf butun turu dusurmez
                d = {**d, "raflar": [x for x in d["raflar"] if isinstance(x, dict) and isinstance(x.get("tur"), str)][:MAX_PICKS]
                     if isinstance(d["raflar"], list) else []}
            if d.get("hizmet") is not None:
                d = {**d, "hizmet": [x[:60] for x in d["hizmet"] if isinstance(x, str) and x.strip()][:3] if isinstance(d["hizmet"], list) else []}
            return {k: v for k, v in d.items() if v is not None or cls.model_fields.get(k) is None
                    or cls.model_fields[k].default is None}
        return d

    @field_validator("role", "object", "action", "need")
    @classmethod
    def _short(cls, v: str | None) -> str | None:
        v = " ".join(str(v).split())[:80] if v else None
        return _check_text(v) if v else None

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        allowed = kinds()
        if v not in allowed and not actions.is_proposed(v):   # onerilen islem: isin kendi turu (advance denetler)
            raise ValueError(f"kind su degerlerden biri olmali: {sorted(allowed)}")
        return v

    @field_validator("reply")
    @classmethod
    def _reply(cls, v: str) -> str:
        return _check_text(v)

    @field_validator("suggestions")
    @classmethod
    def _sugg(cls, v: list[str]) -> list[str]:
        for x in v:
            _check_text(x)
        return v


@dataclass
class Turn:
    out: TurnOut
    draft: ModelCardDraft | None


KEEP_HINT = " Sana uyan yoksa aşağıdan devam et; isteğini satanlar görsün."      # urunler gorundu, is acik kaliyor
CLOSE_HINT = " Bu işi kapatmak için aşağıdan seç."      # vazgecti ama baska bir sey de istedi: kapatmayi kendisi onaylar


@dataclass
class ChatResult:
    intent_id: UUID | None
    card: CardEnvelope | None
    reply: str | None = None
    notice: str | None = None
    suggestions: list[str] = field(default_factory=list)
    multi: dict | None = None  # tek mesajda birden cok is (split.py)
    screen: dict | None = None  # sohbete konan bloklar (ekran zarfi, place="chat")
    resume: dict | None = None  # benzer yarim is var: {"intent_id", "title"}; yeni is acilmadi (kullanici secer)
    closed: bool = False        # kullanici vazgecti, henuz bos olan is kapatildi (sayfa ana ekrana doner)
    to: str | None = None       # bakilan kaydin sayfasinda acilacak bolum
    leave: bool = False         # yayindaki iste "kapat": yalniz pencere kapanir, is surer
    ask_close: bool = False     # kullanici vazgecti ama iste ilerleme var: kapatmayi kullanici onaylar
    # Suren isin sohbetinden baslayan baska islemler: [{"intent_id", "title"}]; suren is oldugu gibi kalir
    spawned: list[dict] = field(default_factory=list)
    managed: bool = False       # sohbetten bir is yonetildi: arkada baslayan okuma ya da yayin varsa hemen calisir


# ---------------------------------------------------------------------------
# Model cagrisi
# ---------------------------------------------------------------------------
async def _converse(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, ctx: dict, *,
                    need_card: bool, bar: dict[str, str] | None = None, seen: dict | None = None) -> Turn | None:
    """bar: bu turda secilemeyen turler ve nedeni (modele hata olarak doner). seen: isin kayitlari; butun sorulari
    zaten bilinen kart modele bir kez geri verilir, yine yeni soru yoksa bilgi tamam sayilir (advance)."""
    from app import limits

    if job := limits.quoteless(f"{ctx.get('ilk_cumle') or ''} {ctx.get('yeni_mesaj') or ''}"):      # meslek kisiti (107)
        ctx = {**ctx, "teklif_yok": job}
    user = json.dumps(ctx, ensure_ascii=False)
    err: str | None = None
    stale: Turn | None = None
    for attempt in range(2):  # bir kez yeniden dene
        msg = user if attempt == 0 else f"{user}\n\nOnceki cikti gecersizdi, duzelt: {err}"
        data, err = await call_json(
            conn, owner_id=owner_id, intent_id=intent_id, purpose="converse",
            prompt_version=prompts.converse_version(), system=prompts.converse_system(), user=msg,
        )
        if data is None:
            continue
        try:
            out = TurnOut.model_validate(data)
            draft = None
            if bar and out.kind in bar:
                raise CardInvalid(bar[out.kind])
            if out.kind in (OFFER_BOOKING, MANAGE):
                out.card, out.ready = None, False  # kart yok: kurulum formunu cekirdek gosterir
            elif out.also and ctx.get("yeni_mesaj") and not _undecided(ctx.get("niyet")) and out.kind == ctx["niyet"]:
                out.card, out.ready = None, False  # suren isten baska bir islem basliyor: bu isin karti yerinde kalir
            elif out.kind not in CHAT_ONLY:
                if out.card is not None and (not out.ready or need_card):
                    draft = parse_model_draft(out.card)
                    out.ready = out.ready and not need_card
                elif actions.is_steps(out.kind):
                    out.ready = True         # soracagi yoksa adimlara gecilir: gereksiz soru zorlanmaz
                elif (not out.ready or need_card) and not ((out.raflar or out.hizmet) and ctx.get("satistaki_turler") and _buys(out.kind)):
                    raise CardInvalid("card zorunlu: en az bir soru sor (ready=false)")
            turn = Turn(out=out, draft=draft)
            if attempt == 0 and not out.raflar and _buys(out.kind) and (near := _on_shelf(ctx, out)):
                stale = turn             # model bazen rafi yazmayi unutup soru soruyor: kararini bir kez daha sorulur, yine modelindir
                raise CardInvalid(f"raflar bos ama satistaki_turler'de {near} var. Istenen buradaysa raflar'i doldur, card = null; "
                                  "degilse raflar = [] kalsin ve karti yine ver")
            if attempt == 0 and out.kind == "unclear" and ctx.get("niyet") is None and _bare_name(ctx.get("ilk_cumle")):
                stale = turn             # "Atlet": almak mi satmak mi diye sormadan once olani gorur; karar yine modelindir
                raise CardInvalid("yalniz bir seyin adi yazildi, unclear degil answer: ne yapacagini sorma. satistaki_turler'de onu karsilayan "
                                  "varsa raflar'i doldur, yoksa oku = [arama]; almak, satmak gibi yollar suggestions'a, card = null")
            if stale is None and draft is not None and seen is not None \
                    and settle.settle(draft, seen, out.kind, out.facts)[0] is None:
                stale = turn
                raise CardInvalid("kartin butun sorulari zaten cevaplandi ya da gosterildi (cevaplar): yeni bir soru "
                                  "sor; gereken bilgi tamamsa ready=true, card=null")
            return await _missing(conn, owner_id, intent_id, turn)
        except (ValidationError, CardInvalid) as e:
            err = str(e)[:1000] if isinstance(e, CardInvalid) else str(e.errors()[:5])[:1000]
            await conn.execute(
                """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                   VALUES (%s,%s,'system','app','internal','card_invalid',%s)""",
                (owner_id, intent_id, Jsonb({"error": err, "attempt": attempt})),
            )
    if stale is not None:
        return await _missing(conn, owner_id, intent_id, stale)
    log.warning("model turu kullanilamadi, yedek yola dusuldu (saglayici=%s): %s", get_provider().name, err)
    await gaps.note(conn, owner_id, intent_id, "no_model")
    return None


async def _missing(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, turn: Turn) -> Turn:
    """Modelin "bunu bugun yapamiyoruz" dedigi is gelistirilecekler listesine yazilir."""
    if turn.out.eksik:
        await gaps.note(conn, owner_id, intent_id, "cannot", turn.out.eksik)
    return turn


def _bare_name(text: str | None) -> bool:
    """Yalniz bir seyin adi mi yazildi ("Atlet", "Casio saat"): ne bir islem ne de yapilacak bir is soyleniyor."""
    from app.agent.wants import acts, tokens

    toks = tokens(text)
    return 0 < len(toks) <= 3 and actions.guess(text or "") is None and not any(acts(t) for t in toks)


def _on_shelf(ctx: dict, out: TurnOut) -> list[str]:
    """Satistaki turlerden, kisinin ya da modelin sozunde adi gecenler: karar degil, modele yeniden sorma nedeni."""
    from app.agent.find import _in
    from app.agent.wants import tokens

    said = [t for x in (ctx.get("ilk_cumle"), ctx.get("yeni_mesaj"), out.reply, out.goal_summary) if x for t in tokens(x)]
    return [k for k in ctx.get("satistaki_turler") or [] if any(_in(said, w) for w in tokens(k) if w != "ve")][:4]


def _model_context(intent: dict | None, first: str, new_msg: str | None, *, duzelt: bool = False,
                   remembered: list[str] | None = None, known: list[dict] | None = None,
                   template: dict | None = None) -> dict:
    c = (intent or {}).get("constraints") or {}
    answers = []
    for a in c.get("answers", []):
        v = a["value"]
        if a.get("free_text"):  # serbest metin: maskele; ozel nitelikliyse riza + dayanak yoksa gonderme (8.2)
            v = redact(v) if (c.get("sensitive_flag") and may_send(c)) or not has_sensitive(v) or about_animal(v) else "[gizli]"
        answers.append({"id": a["id"], "soru": a["label"], "cevap": v})
    return {
        "ilk_cumle": first,
        "yeni_mesaj": new_msg,
        "tur": int(c.get("round", 0)) + 1,
        "en_cok_tur": MAX_ROUNDS,
        "niyet": (intent or {}).get("kind"),
        "bilinenler": c.get("facts", {}),
        "cevaplar": answers,
        "duzelt": duzelt,
        # Kullanicinin panelde onayladigi bilgiler (memory.py): tekrar sorulmaz, prefill ile kullanilir
        "hatirlananlar": remembered or [],
        # Bu turde baska kullanicilarin en sik sectigi degerler (options.py); bos ise anahtar gitmez
        **({"secenekler": known} if known else {}),
        # Bu tur ve islemde sorulup ise yarayan sorular (templates.py); bos ise anahtar gitmez
        **({"sablon": template} if template else {}),
        # Is baska bir isin sohbetinden acilirken satista arandi, bulunamadi
        **({"satista_yok": c["no_stock"]} if c.get("no_stock") else {}),
        # Sorulari islem sozlugunde olan isler (or. plan: Kimlerle? Saat kacta?); bos ise anahtar gitmez
        **({"adimlar": steps} if (steps := _model_steps((intent or {}).get("kind"), intent is None)) else {}),
        # Satilan / sunulan seyin turune ait sorular (tur katalogu); bos ise anahtar gitmez
        **({"alanlar": fields} if (fields := _model_fields(intent, c, first)) else {}),
    }


async def _learned(conn: AsyncConnection, kind: str | None, c: dict) -> dict:
    """Modelin gorecegi ogrenilmis kayitlar: sablon ve (sablonda olmayan sorular icin) sik secilen degerler."""
    known = await options.known(conn, c)
    items = await templates.load(conn, kind, c.get("type"))
    qs = templates.for_model(items, c, kind, known)
    t = catalog_type(c.get("type"))
    ids = {q["id"] for q in qs} | templates.skip(items)
    return {"known": [k for k in known if k["id"] not in ids],
            "template": {"islem": kind, **({"tur": t.label} if t else {}), "sorular": qs} if qs else None}


async def _first_learned(conn: AsyncConnection, text: str, hint: wordlearn.Hint | None = None) -> dict:
    """Ilk mesajda tur ve islem henuz secilmedi: ucuz katmanin tahminiyle sablon da gider, model uyarsa kullanir.
    hint: kuralin bulamadigini benzer sozlerle anlatilip sonuclanan isler soyler (wordlearn)."""
    k = local_kind(text) or _hinted(hint)
    t = (listing_card.item_type(k, text) or await find_type(conn, text, k) or _hinted_type(hint, k)) if k and actions.is_typed(k) else None
    return (await _learned(conn, k, {"first_message": text, "type": t.key if t else None})) if k else {}


def _model_fields(intent: dict | None, c: dict, first: str) -> dict:
    """Turun alanlari modele: isin turu belliyse onun, ilk turda cumledeki nesneden (islem henuz secilmedi)."""
    if intent is None or intent.get("kind") not in routes():
        t = next((x for k in routes() if (x := listing_card.item_type(k, first)) is not None), None)
    else:
        t = catalog_type(c.get("type")) if listing_card.applies(intent["kind"]) else None
    fields = listing_card.model_fields(t.key, c.get("answers", [])) if t else []
    return {"tur": t.label, "sorular": fields} if fields else {}


def _model_steps(kind: str | None, first: bool) -> dict:
    """Islem sozlugundeki sorular: ilk turda tum yollar icin, sonra yalniz isin kendi turu icin."""
    keys = routes() if first else ((kind,) if kind else ())
    return {k: [{"id": q["id"], "soru": q["label"], **({"tur": _TUR[q["measure"]]} if q.get("measure") in _TUR else {})}
                for q in qs] for k in keys if (qs := actions.questions(k))}


# Adimin olcusu modele "tur" olarak gider (belge akisi, 062): kart bileseni buna gore kurulur
_TUR = {"money": "tutar", "qty": "adet", "rate_add": "oran", "rate_sub": "oran", "included": "dahil", "date": "tarih",
        "recipient": "alici", "item": "kalem"}


def _steps_draft(kind: str, answers: list[dict], asked: list[str] | None = None) -> ModelCardDraft | None:
    """Model yokken sorulari sozlukte olan isin yedek karti: siradaki sorulmamis soru (tek soru, kisa metin)."""
    if listing_card.applies(kind):
        return None   # satan / sunan taraf: sorular tek kartta (listing_card.details_draft)
    done = {a["id"] for a in answers} | set(asked or [])
    q = next((x for x in actions.questions(kind) if x["id"] not in done), None)
    if q is None:
        return None
    return ModelCardDraft.model_validate({
        "title": q["label"], "subtitle": "Kısaca yaz; bilmiyorsan boş bırakabilirsin.",
        "components": [{"type": "text", "id": q["id"], "label": q["label"], "required": False, "max_len": 120}],
        "actions": [{"id": "next", "kind": "submit", "label": "Devam"}],
    })


def local_kind(text: str) -> str | None:
    """Model yokken acik bir istegin yolu ucuz katmanda (islem sozlugundeki kokler, tur katalogu) bulunur:
    "Evimi boyatmak istiyorum" -> get_service. Bulunamazsa None ve yalniz o zaman yol sorulur."""
    k = stored.guess(text)
    return k if k in routes() else None


def _hinted(hint: wordlearn.Hint | None) -> str | None:
    """Ogrenilen ipucunun islemi; sayfa kurma gibi yolu ayri olan islemler ipucuyla acilmaz."""
    return hint.action if hint and hint.action in routes() else None


def _hinted_type(hint: wordlearn.Hint | None, kind: str | None):
    """Ogrenilen ipucunun turu, ayni islem icinse."""
    t = catalog_type(hint.type) if hint and hint.type and hint.action == kind else None
    return t if t and (not t.routes or t.allows(kind)) else None


def _undecided(kind: str | None) -> bool:
    from app.agent.jobs import undecided

    return kind != OFFER_BOOKING and undecided(kind)


def place_from_text(text: str, remembered: list[str]) -> dict | None:
    """Randevu sayfasi formunun on-dolgusu: cumlede gecen il/ilce, yoksa onayli hafizadaki konum."""
    from app.places import areas as tr_areas
    from app.places.search import resolve_place

    known = [{"city": c, "district": d, "n": 1} for c in tr_areas.cities() for d in tr_areas.districts(c)]
    p = resolve_place(text, known) if known else None
    if p:
        return {"city": p["city"], "district": p.get("district")}
    m = place_from(remembered)
    return {"city": m["area_id"], "district": m.get("district")} if m else None


def place_of(answers: list[dict]) -> dict | None:
    """Cevaplardaki konum (location bileseni): {"area_id", "district"?, "radius"}."""
    for a in answers:
        raw = a.get("raw")
        if isinstance(raw, dict) and raw.get("area_id"):
            return raw
    return None


def needs_place(kind: str, answers: list[dict]) -> bool:
    """Yerel hizmette il + ilce olmadan ozete gecilmez (uygun usta aranamaz, usta fiyat veremez)."""
    p = place_of(answers)
    return is_local(kind) and not (p and p.get("district"))


# ---------------------------------------------------------------------------
# Ilerletme: modelin onerisine gore sonraki kart (cekirdek karar verir)
# ---------------------------------------------------------------------------
def _about(c: dict, kind: str) -> str | None:
    """Islemin uzerinden yurudugu urun ya da hizmet: modelin soyledigi konu; yoksa isin nesnesi (islemin ya da belgenin adi degilse)."""
    if c.get("subject"):
        return str(c["subject"])
    a, obj = actions.get(kind), " ".join(str((c.get("matrix") or {}).get("object") or "").split())
    named = f" {fold(' '.join((a.label, a.doc or '', *a.words)))} " if a else " "
    return obj if obj and f" {fold(obj)}" not in named else None


async def _ensure_type(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, kind: str, c: dict,
                       goal: str) -> None:
    """Isin turu (constraints.type). Katalogda uyan tur varsa o (model cagrilmaz); yoksa modelin adlandirdigi
    nesneden tur o anda kurulur ve bu iste hemen kullanilir (yerel isletme, randevu sayfasi eslesmesi)."""
    m = c.get("matrix") or {}
    if not actions.is_typed(kind) or c.get("sensitive_flag") or c.get("type"):
        return
    if open_action(kind):
        # Her ture acik islem (141): tur, islemin adindan ya da cumlenin geri kalanindan degil konusundan bulunur ("kombi
        # bakımı için fatura kesmek" -> kombi bakimi). Konu henuz bilinmiyorsa cevap gelince yeniden bakilir.
        what = _about(c, kind)
        if what and (t := listing_card.item_type(kind, what) or trade_for(what, kind) or await build_type(
                conn, owner_id, intent_id, what, hint=what, route=kind)):
            await use_type(conn, t.key)
            c["type"] = t.key
        return
    text = " ".join(str(x) for x in (c.get("first_message"), goal, m.get("object"), m.get("need")) if x)
    t = listing_card.item_type(kind, m.get("object"), c.get("first_message"), goal) or trade_for(text, kind)
    if t:
        await use_type(conn, t.key)
    elif m.get("object"):
        t = await build_type(conn, owner_id, intent_id, text, hint=str(m["object"]), route=kind)
    if t:
        c["type"] = t.key


async def _divided(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, text: str) -> ChatResult | None:
    """Mesaji islere ayirir (split.py). Hepsi tek is cikarsa None: mesaj bolunmeden surer."""
    out = await split_message(conn, owner_id, role_edge_id, text)
    if out is None:
        return None
    if not out["items"] and len(out["pending"]) == 1:
        return ChatResult(intent_id=None, card=None, reply=CONSENT_REPLY, multi=out)    # tek hassas istek: tek cumle gibi
    return ChatResult(intent_id=None, card=None, reply=multi_reply(out), multi=out)


async def _split_off(conn: AsyncConnection, owner_id: UUID, intent: dict, turn: Turn, c: dict) -> str | None:
    """Ilk cumledeki diger bagimsiz isleri ayri is olarak acar (model onerir, cekirdek acar).
    Bu is yalniz kendi konusuyla kalir: basligi modelin verdigi kisa basliktir. Donus: kullaniciya bir cumle."""
    extra = [a for a in turn.out.also if a.kind in routes()][:3]
    if not extra or c.get("source_text") or c.get("split_from"):
        return None
    from app.agent.jobs import similar_open

    titles = []
    for a in extra:
        if await similar_open(conn, owner_id, a.title) is not None:
            continue  # ayni is zaten yarim duruyor: kopyasi acilmaz
        iid = await create_intent(conn, owner_id, intent.get("role_edge_id"), kind=a.kind, title=a.title,
                                  text=redact(a.title), when=None, sensitive=False,
                                  matrix={"object": a.object, "action": a.action, "need": a.need})
        await conn.execute(
            "UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
            (Jsonb({"split_from": str(intent["id"])}), iid, owner_id))
        titles.append(a.title)
    if not titles:
        return None
    if turn.out.title:
        c["title"] = turn.out.title
    c["split_into"] = len(titles)
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'agent','app','internal','message_split',%s)""",
        (owner_id, intent["id"], Jsonb({"created": len(titles), "from": "converse"})))
    return ("“" + "”, “".join(titles) + "” için ayrı " + ("bir iş" if len(titles) == 1 else "işler")
            + " açtım; sol listede.")


async def _spawn(conn: AsyncConnection, owner_id: UUID, intent: dict, turn: Turn, text: str) -> list[dict]:
    """Suren isin sohbetinde baska, bagimsiz bir islem istendi: ayri is olarak acilir (model onerir, cekirdek acar).
    Suren is degismez; yeni isin asamalari arayuzde acilir pencerede ilerler. Ayni is zaten aciksa kopyasi acilmaz."""
    from app.agent.jobs import attach, similar_open

    out: list[dict] = []
    extra = [a for a in turn.out.also if a.kind in routes()][:3]
    for a in extra:
        sim = await similar_open(conn, owner_id, a.title)
        if sim is not None:
            if sim["intent_id"] != str(intent["id"]):
                out.append({"intent_id": sim["intent_id"], "title": sim["title"], "existing": True})
            continue
        iid = await create_intent(conn, owner_id, intent.get("role_edge_id"), kind=a.kind, title=a.title,
                                  text=redact(a.title), when=None, sensitive=False,
                                  matrix={"object": a.object, "action": a.action, "need": a.need})
        if len(extra) == 1:   # mesajin tamami bu isi anlatiyor: soylenenler modele gider, yeniden sorulmaz
            await conn.execute(
                "UPDATE core.intents SET constraints = constraints || %s WHERE id = %s AND owner_id = %s",
                (Jsonb({"title": a.title, "first_message": a.title if turn.out.vazgec else text,       # "iptal" suren ise soylendi
                        **({"no_stock": list(dict.fromkeys(x for p in turn.out.raflar for x in p.ad))[:4] or [a.title]} if _buys(a.kind) and turn.out.raflar else {})}),
                 iid, owner_id))
        await attach(conn, owner_id, iid, intent["id"])
        out.append({"intent_id": str(iid), "title": a.title})
    return out


async def _to_page(conn: AsyncConnection, owner_id: UUID, intent: dict, c: dict, turn: Turn | None,
                   remembered: list[str]) -> ChatResult:
    """Suren iste kullanicinin kendi isini sundugu anlasildi: ayni is sayfa kurulumuna gecer (kart yok, form acilir).
    Sundugu seyi ve yerini daha once yazdiysa forma o girer; yeniden sorulmaz."""
    from app.agent import booking   # dongusel ice aktarma: booking -> flow -> intents

    out = turn.out if turn is not None and turn.out.kind == OFFER_BOOKING else None
    offer = out.offer if out else None
    await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(c), intent["id"]))
    text = " ".join([c.get("first_message") or "", *(c.get("said") or [])])
    await booking.convert(conn, owner_id, intent["id"], place=place_from_text(text, remembered),
                          caps=offer.capabilities if offer else None, items=offer.items if offer else None,
                          hint=(out.object if out else None) or (c.get("matrix") or {}).get("object"),
                          ask_model=may_send(c))
    reply = out.reply if out else OFFER_BOOKING_REPLY
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""", (owner_id, intent["id"], Jsonb({"text": reply})))
    return ChatResult(intent_id=intent["id"], card=None, reply=reply)


def _pick(turn: Turn | None, answers: list[dict], said: str | None) -> str | None:
    """Kullanicinin yolu: yol sorusuna verdigi cevap; model yokken yazdigi mesaj acikca bir islemi soyluyorsa o."""
    return stored.picked(answers) or (stored.guess(said) if said and turn is None else None)


def _wants_page(kind: str, turn: Turn | None, answers: list[dict], *, said: str | None) -> bool:
    """Is sayfa kurulumuna gecsin mi: yolu belli olmayan iste model ya da kullanicinin yol secimi bunu soyluyorsa;
    yolu belli iste yalniz kullanici yeni bir mesaj yazdiysa (kart cevabi isin yolunu degistirmez)."""
    offers = turn is not None and turn.out.kind == OFFER_BOOKING
    if not _undecided(kind):
        return offers and bool(said) and kind != OFFER_BOOKING
    if turn is not None and turn.out.kind in routes():
        return False
    return offers or actions.is_setup(_pick(turn, answers, said))


async def advance(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent: dict,
                  turn: Turn | None, *, allow_confirm: bool = True, said: str | None = None) -> ChatResult:
    """said: bu tur kart cevabi degilse kullanicinin ise yazdigi yeni mesaj."""
    s = get_settings()
    ttl = timedelta(hours=s.card_ttl_hours)
    intent_id = intent["id"]
    c = dict(intent["constraints"] or {})
    answers = c.get("answers", [])
    kind = intent["kind"]
    goal = intent["goal_summary"]

    if turn is not None and actions.is_proposed(turn.out.kind) and turn.out.kind != kind:
        turn.out.kind = "unclear"   # onerilen islem yalniz o islemde olan iste kullanilir (061)
    if turn is not None and turn.out.kind == NEW_ACTION:
        # Sozlukte olmayan islem: model tanimladi, cekirdek denetler; bu is tanimla hemen yurur (actionbuild.py)
        got = await actionbuild.need(conn, owner_id, intent_id, turn.out.yeni_islem,
                                     sensitive=bool(c.get("sensitive_flag")))
        turn.out.kind = got.key or "unclear"
        if got.key is None:
            await conn.execute(
                """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                   VALUES (%s,%s,'system','app','internal','action_need_refused',%s)""",
                (owner_id, intent_id, Jsonb({"reason": got.reason, "status": got.status})))
            if (solve := actions.steps_kind()) and may_send(c):      # kaliba uymayan is geri cevrilmez, adim adim yurur (137)
                turn.out.kind = solve
                if got.waiting:          # sorular bekleyen isleme aitti; eksik oneride modelin sorusu kalir
                    turn.draft, turn.out.reply = None, ""
            else:
                await gaps.note(conn, owner_id, intent_id, "refused", str((turn.out.yeni_islem or {}).get("label") or goal),
                                sensitive=bool(c.get("sensitive_flag")))
            if got.waiting and turn.out.kind == "unclear":   # oneri kaydedildi, yonetici onayi bekleniyor: yol secimi cekirdek kartiyla
                turn.draft, turn.out.reply = None, got.reply or NEW_ACTION_WAIT_REPLY
            # Degilse modelin karti (cogu zaman "ne yapmak istiyorsun?") kalir: is netlesince model yeniden onerir
        else:
            c["new_action"] = {"key": got.key, "status": got.status}
            if got.subject:
                c["subject"] = got.subject
            from app import limits

            if not c.get("type") and (t := limits.counterpart_type(got.key)):
                c["type"] = t      # karsi taraf kisitli bir meslekse (107) islem de o meslegin kurallarina girer
            if got.doc:   # belge akisi: belgenin adi ve hangi cevabin tutar / adet / oran oldugu (062)
                c["doc_spec"] = got.doc
    if kind == NEW_ACTION:
        kind = "unknown"
    remembered = await recall(conn, owner_id, intent.get("role_edge_id"))
    if _wants_page(kind, turn, answers, said=said):
        return await _to_page(conn, owner_id, intent, c, turn, remembered)
    if turn is not None:
        if turn.out.kind not in ("unclear", OFFER_BOOKING) and turn.out.kind not in CHAT_ONLY:
            kind = turn.out.kind
        if turn.out.goal_summary.strip():
            goal = turn.out.goal_summary.strip()[:2000]
        # Modelin "biliyorum" dedigi, kullanicinin yazdiginda ya da sectiginde gecmiyorsa bilgi degil tahmindir:
        # modele bilinen diye geri gitmez, yalniz sorunun on-dolgusu olabilir (settle.py)
        c["facts"], c["guesses"] = settle.split_facts(
            {**c.get("guesses", {}), **c.get("facts", {}), **turn.out.facts}, c, remembered)
    if kind not in routes() and kind != OFFER_BOOKING and not actions.is_proposed(kind):
        # Yol sorusunda kullanicinin acikca sectigi islem isin turu olur; model yokken de, model yolu bulamadiginda
        # da (secim kullanicinindir, cekirdek dogrular)
        pick = _pick(turn, answers, said)
        if pick in routes():
            kind = pick

    rounds = int(c.get("round", 0))
    if turn is not None and rounds == 0 and may_send(c):
        m = {k: getattr(turn.out, k) for k in ("object", "action", "need") if getattr(turn.out, k)}
        split_off = await _split_off(conn, owner_id, intent, turn, c)
        if split_off:
            turn.out.reply = (turn.out.reply.rstrip() + " " + split_off)[:400]
        if m:
            c["matrix"] = {**c.get("matrix", {}), **m}
            await _ensure_type(conn, owner_id, intent_id, kind, c, goal)
        # Yalniz tek cumleyle acilan islerde (coklu mesajdan doganlarin rolu zaten belirlendi)
        # Rol sol seritte acikca secildiyse (role_fixed) model rolu degistirmez (rol izolasyonu, 2.3)
        if turn.out.role and not c.get("source_text") and not c.get("role_fixed") \
                and intent.get("role_edge_id") == role_edge_id:
            # Rol sabit degil: model adlandirir, cekirdek eslestirir veya 'proposed' acar
            r = await resolve_role(conn, owner_id, turn.out.role, personal_edge=role_edge_id)
            if r["edge_id"] != intent.get("role_edge_id"):
                await conn.execute("UPDATE core.intents SET role_edge_id = %s WHERE id = %s",
                                   (r["edge_id"], intent_id))

    elif turn is not None and open_action(kind) and not c.get("type") and turn.out.object and may_send(c):
        c["matrix"] = {**(c.get("matrix") or {}), "object": turn.out.object}      # konu sonraki turda soylendi (141)
        await _ensure_type(conn, owner_id, intent_id, kind, c, goal)

    if await _doc_form(conn, intent_id, kind, c):
        # Belgesi taraflar / kalemler tasiyan islem (065): soru-cevap ve ozet karti yok; ayrintili form ilk ekran.
        # Modelin kurdugu kart da, "hazirladim, onayliyor musun?" cumlesi de gosterilmez; cumle cekirdekten.
        await conn.execute(
            "UPDATE core.intents SET kind = %s, goal_summary = %s, phase = 'doc_draft', state = 'awaiting_user', "
            "constraints = %s WHERE id = %s", (kind, goal, Jsonb(c), intent_id))
        await conn.execute(
            """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""",
            (owner_id, intent_id, Jsonb({"text": DOC_FORM_REPLY})))
        return ChatResult(intent_id=intent_id, card=None, reply=DOC_FORM_REPLY)

    if actions.is_steps(kind) and (turn is None or turn.draft is None or turn.out.ready or rounds >= STEP_ROUNDS):
        from app.agent import steps as stepwise

        if await stepwise.available(conn):
            if turn is not None and (m := {k: getattr(turn.out, k) for k in ("object", "action", "need") if getattr(turn.out, k)}):
                c["matrix"] = {**c.get("matrix", {}), **m}
            await stepwise.begin(conn, intent_id, kind, goal, c)
            said_ = (turn.out.reply if turn is not None and turn.draft is None else "") or STEPS_REPLY      # kartin cumlesi soru vaat eder
            await _log_reply(conn, owner_id, intent_id, said_)
            return ChatResult(intent_id=intent_id, card=None, reply=said_)
    if not c.get("type") and not c.get("sensitive_flag") and (
            t := listing_card.item_type(kind, (c.get("matrix") or {}).get("object"), c.get("first_message"), goal)):
        await use_type(conn, t.key)   # model nesneyi adlandirmasa da satilan seyin turu katalogdan
        c["type"] = t.key
    facts = {**(c.get("guesses") or {}), **(c.get("facts") or {})}
    if turn is None and actions.is_typed(kind) and not c.get("type") and not c.get("sensitive_flag") \
            and (t := await find_type(conn, settle.said(c), kind)
                 or _hinted_type(wordlearn.sure(await wordlearn.hints(conn, settle.said(c))), kind)):
        await use_type(conn, t.key)   # model yokken de is turune baglanir: sablonu ve yerel isletmeleri gelir
        c["type"] = t.key
    items = await templates.load(conn, kind, c.get("type"))   # isin tur x islem sablonu
    # Kisisel bilgi / ozel nitelikli konu soran soru karttan cikar (rizali hassas iste konu zaten odur)
    draft = turn.draft if turn is not None else None
    if draft is not None and not c.get("sensitive_flag"):
        draft = templates.guard(draft, kind, c.get("type"))
    if draft is not None:
        draft = listing_card.fit(_local_place(draft, kind, _stated_place(c, remembered)), kind, c.get("type"))
        draft = templates.drop(templates.canon(draft, items), items, kind)
    if draft is not None:
        if turn.out.kind == "unclear" and kind not in routes():
            draft = _decisive(draft)
        if not allow_confirm:   # "Düzelt": her sey, cumleden alinan cevaplar da yeniden sorulur
            draft = settle.reopen(draft, answers)
        else:
            draft, stated = settle.settle(draft, c, kind, facts)
            answers = [*answers, *stated]
            turn.out.ready = turn.out.ready or draft is None
    # Satan / sunan taraf: modelin sormadigi alanlar ve tutar ozetten once bir kez, tek kartta
    redo = set(c.get("details_ids") or []) if c.get("details_redo") else set()
    details = None if c.get("details_asked") or not allow_confirm else listing_card.details_draft(
        kind, c.get("type"), [a for a in answers if a["id"] not in redo],
        {**facts, **{a["id"]: a.get("raw") for a in answers if a["id"] in redo}},
        set(c.get("asked") or []) - redo, templates.skip(items))
    # Model yokken sozlukteki sorular (or. plan: Kimlerle? Saat kacta?) bitmeden, yolu belli iste de en az bir soru
    # karti gosterilmeden ozete gecilmez
    asked = set(c.get("asked") or [])
    steps = _steps_draft(kind, answers, c.get("asked"))
    bare = details is None and not _undecided(kind) and not asked - {settle.ROUTE_ID} - {
        a["id"] for a in answers if a.get("decides")}
    asking = turn is None and rounds < MAX_ROUNDS and (steps is not None or bare)
    # Butun sorular gorulup bos birakildiysa ayni kart yeniden gosterilmez: eldekiyle ozete gecilir
    go_confirm = allow_confirm and (bool(answers) or bool(asked)) and not asking and (
        rounds >= MAX_ROUNDS or (turn is not None and turn.out.ready) or (turn is None and rounds >= 1)
        or bool(c.get("details_asked")))
    reply = turn.out.reply if turn else None
    if go_confirm and needs_place(kind, answers) and not c.get("redo") \
            and (p := settle.stated_place(c, exact=True)) is not None:
        # Il ve ilceyi kullanici zaten yazdi: yeniden sorulmaz, ozette gorunur ve oradan duzeltilir
        answers = [*(a for a in answers if a["id"] != core_cards.LOCATION_ID),
                   settle.answer(core_cards.location_card(intent_id, "personal", ttl).components[0], p)]
    c["answers"] = answers

    if go_confirm and needs_place(kind, answers):
        # Cekirdek karti: il + ilce. On-dolgu: yarim cevap (yalniz il), ilk cumlede yazdigi yer ya da onayli hafiza.
        pre = place_of(answers) or _stated_place(c, remembered)
        pre = {k: v for k, v in (pre or {}).items() if k in ("area_id", "district", "radius")}
        if pre.get("radius") not in (5, 10, 20, 50):
            pre.pop("radius", None)
        card = core_cards.location_card(intent_id, "personal", ttl, pre or None)
        phase, state = "collect", "active"
        if turn is None or not turn.out.ready:   # model hazir dediyse gecis cumlesi onundur
            reply = PLACE_REPLY
    elif go_confirm and _undecided(kind):
        # Is sozlukteki hicbir yola baglanmadi (or. "fatura kesmek"): varsayilan ticari yol ("ustalardan teklif
        # iste") ozete konmaz. Kullanici yolu secer; hicbiri degilse isi kapatir (is acik kalmaz).
        card = build_envelope(stored.route_draft("", _subject(c), must=True), intent_id=intent_id,
                              audience="requester", role_scope="personal", provenance=Provenance(source="core"), ttl=ttl)
        phase, state = "collect", "active"
        reply = UNROUTED_REPLY
    elif go_confirm and details is not None:
        card = build_envelope(details, intent_id=intent_id, audience="requester", role_scope="personal",
                              provenance=Provenance(source="core"), ttl=ttl)
        _details_shown(c, details)
        phase, state = "collect", "active"
        reply = listing_card.DETAILS_REPLY
    elif go_confirm:
        j = journey_for(kind)
        c["route"] = kind if actions.is_proposed(kind) else j.key   # onerilen islem: akisi islemin kendisinden
        from app import fees   # fees, sohbet akisini (flow) yukler; flow bu modulu

        # Ucretli adim varsa tutari onaydan once ozette gorunur (072)
        fee = fees.summary_row(await fees.quote(conn, kind, c))
        rows = (_summary(answers) or _goal_row(goal)) + ([fee] if fee else [])
        from app import limits

        closed = limits.no_quotes({"kind": kind, "constraints": c, "goal_summary": goal}) is not None      # teklif toplanmayan meslek (107)
        card = core_cards.confirm_card(intent_id, "personal", rows, ttl, j, solo=actions.is_record(kind), closed=closed)
        phase, state = "confirm", "awaiting_user"
        if turn is None or not turn.out.ready:
            reply = DONE_REPLY
    else:
        if draft is not None:
            prov = Provenance(source="model", model=get_provider().name, prompt_version=prompts.converse_version())
        else:
            if c.get("sensitive_flag") and rounds == 0:
                # Riza verilmis hassas is, aktarim dayanagi yok: konu yerelde taninir (KVKK md.6 ve 9)
                draft, prov = local_draft(c.get("first_message") or goal), Provenance(source="core")
                reply = reply or LOCAL_REPLY
            elif details is not None:
                draft, prov = details, Provenance(source="fallback")
                _details_shown(c, details)
                reply = reply or f"{actions.get(kind).label} için birkaç seçenekle ilerleyelim."
            elif steps is not None:
                draft, prov = steps, Provenance(source="fallback")
                reply = reply or PLAN_REPLY
            elif not _undecided(kind) and actions.get(kind):
                # Yolu belli (model ya da ucuz katman buldu): yol yeniden sorulmaz, kayitli sorular gelir
                draft, prov = await stored.question_draft(conn, kind, c, items), Provenance(source="fallback")
                reply = reply or f"{actions.get(kind).label} için birkaç seçenekle ilerleyelim."
            else:
                draft, prov = (stored.route_draft(c.get("first_message") or goal, _subject(c)),
                               Provenance(source="fallback"))
                if turn is not None:     # model yanit verdi ama ne istendigi cikmadi (yanit hic yoksa _converse yazar)
                    await gaps.note(conn, owner_id, intent_id, "not_understood", c.get("first_message") or goal,
                                    sensitive=bool(c.get("sensitive_flag")))
            reply = reply or FALLBACK_REPLY
            log.warning("yedek kart gosterildi (niyet=%s)", intent_id)
        card = build_envelope(draft, intent_id=intent_id, audience="requester", role_scope="personal",
                              provenance=prov, ttl=ttl)
        c["round"] = rounds + 1
        phase, state = "collect", "active"

    c["current_card_id"] = str(card.card_id)
    await conn.execute(
        "UPDATE core.intents SET kind = %s, goal_summary = %s, phase = %s, state = %s, constraints = %s WHERE id = %s",
        (kind, goal, phase, state, Jsonb(c), intent_id),
    )
    if reply:
        await conn.execute(
            """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""",
            (owner_id, intent_id, Jsonb({"text": reply})),
        )
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent_id, actor="agent")
    await run_tool(ctx, "render_card", {"card": card})
    return ChatResult(intent_id=intent_id, card=card, reply=reply)


def _details_shown(c: dict, draft: ModelCardDraft) -> None:
    c["details_asked"], c["details_ids"] = True, [x.id for x in draft.components]
    c.pop("details_redo", None)


async def _doc_form(conn: AsyncConnection, intent_id: UUID, kind: str, c: dict) -> bool:
    """Is dogrudan belge formuna gecer mi (065). Belge tablolari kurulu degilse (064 oncesi) eski yol: sorular,
    ozet, onay. c yerinde guncellenir (yol, bekleyen kart)."""
    from app import documents

    if not documents.direct(kind, c):
        return False
    try:
        async with conn.transaction():
            await conn.execute("SELECT 1 FROM core.doc_issuers LIMIT 0")
    except (errors.UndefinedTable, errors.InsufficientPrivilege):
        return False
    c["route"] = kind
    c.pop("current_card_id", None)
    return True


def _decisive(draft: ModelCardDraft) -> ModelCardDraft:
    """Tur belli degilken modelin kartindaki ilk tek secim, isin yolunu belirleyen sorudur (satmak mi, almak mi,
    tamir mi?): zorunlu olur, "Bilmiyorum" / "Gec" kacislari kalkar (Sozlesmeler 1.4 istisnasi)."""
    comps, done = [], False
    for c in draft.components:
        if not done and c.type == "single_select":
            c = type(c).model_validate({**c.model_dump(), "decides": True})
            done = True
        comps.append(c)
    return draft.model_copy(update={"components": comps}) if done else draft


def _stated_place(c: dict, remembered: list[str]) -> dict | None:
    """Konum kartinin on-dolgusu: isi acan cumlede gecen il/ilce ("Samsun İlkadım"), yoksa onayli hafizadaki konum."""
    p = place_from_text(c.get("first_message") or "", remembered)
    return {"area_id": p["city"], **({"district": p["district"]} if p.get("district") else {})} if p else None


def _local_place(draft: ModelCardDraft, kind: str, place: dict | None) -> ModelCardDraft:
    """Yerel hizmette modelin konum sorusu da il + ilce ister; bilinen konum varsa on-dolu gelir."""
    if not is_local(kind) or not any(c.type == "location" for c in draft.components):
        return draft
    comps = [c.model_copy(update={"require_district": True, "required": True}) if c.type == "location" else c
             for c in draft.components]
    prefill = dict(draft.prefill)
    if place:
        for c in comps:
            if c.type == "location" and c.id not in prefill:
                prefill[c.id] = place
    return draft.model_copy(update={"components": comps, "prefill": prefill})


def _subject(c: dict) -> str | None:
    """Yol kartinin basligi, kullanicinin kendi sozunden: modelin adlandirdigi nesne cumlede geciyorsa o, yoksa kisa
    ilk cumlenin kendisi ("Nail art")."""
    o, first = (c.get("matrix") or {}).get("object"), c.get("first_message") or ""
    if o and settle.backed(o, settle.said(c)):
        return clean_title(o, 40)
    return clean_title(first) if 0 < len(first.split()) <= 3 else None


def _goal_row(goal: str) -> list[dict]:
    """Hic cevap yoksa (butun sorular gecildi) ozette isin kendisi gorunur; kimseye gitmez."""
    return [{"id": "goal", "label": "İstek", "value": goal[:200], "shared": False}]


def _summary(answers: list[dict]) -> list[dict]:
    """Ozet satirlari. Isin yolunu belirleyen cevap ("ne yapmak istiyorsun: Fatura kesmek") baska cevap varsa
    yazilmaz: is zaten o yolda, baslik onu soyler."""
    from app.agent.jobs import nice_value

    answers = [a for a in answers if a.get("type") != "photo_upload"]   # resimler yayin adiminda kendisi gorunur (photos.py)
    rest = [a for a in answers if not a.get("decides")] or answers
    return [{"id": a["id"], "label": a["label"], "value": nice_value(a["value"]), "shared": a["shared"]} for a in rest]


# ---------------------------------------------------------------------------
# Giris: sohbet mesaji
# ---------------------------------------------------------------------------
async def _open_intent(conn: AsyncConnection, intent_id: UUID) -> dict | None:
    cur = await conn.execute("SELECT * FROM core.intents WHERE id = %s FOR UPDATE", (intent_id,))
    row = await cur.fetchone()  # RLS: baskasinin niyeti gorunmez
    if row and row["phase"] == "collect" and row["state"] == "active":
        # Model cagrisi sirasinda baglanti birakilir; donuste yeniden denetlenir. Yalniz bu turda yazilacak is izlenir: katalog isini
        # arkadaki isci de gunceller, orada yazilan soz bu yuzden geri cevrilmez
        watch(conn, "intents", intent_id)
        return row
    return None


async def _to_edit(conn: AsyncConnection, owner_id: UUID, job: dict, text: str) -> ChatResult:
    """Kullanici suren isinin bilgilerini degistirmek istiyor: form acilir; acilamayan iste nedeni soylenir."""
    from app.agent.edit import editable

    cur = await conn.execute("SELECT kind, phase, constraints FROM core.intents WHERE id = %s", (job["intent_id"],))
    r = await cur.fetchone()
    can = bool(r) and editable(r["kind"], r["phase"], r["constraints"] or {})
    reply = EDIT_REPLY if can else EDIT_GONE if r and r["phase"] == "fulfil" else EDIT_OPEN
    await _log_message(conn, owner_id, UUID(job["intent_id"]), text)
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""",
        (owner_id, job["intent_id"], Jsonb({"text": reply})))
    return ChatResult(intent_id=None, card=None, reply=reply,
                      resume={"intent_id": job["intent_id"], "title": job["title"], "role": job["role"], "go": True,
                              "edit": can})


_role: ContextVar[UUID | None] = ContextVar("n3_chat_role", default=None)      # bu mesaj hangi rolde yazildi (chat_turn)


def _role_mark(intent_id: UUID | None) -> dict:
    """Issiz sohbette rol olaya yazilir: baska rolun sohbeti baglam olmaz. Isin rolu isin kendisindedir."""
    return {"role": str(r)} if intent_id is None and (r := _role.get()) else {}


async def _log_message(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, text: str) -> None:
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','chat','inbound','chat_message',%s)""",
        (owner_id, intent_id, Jsonb({"text": text, **_role_mark(intent_id)})),  # maskelenmis metin saklanir
    )


async def _log_reply(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None, text: str,
                     extra: dict | None = None) -> None:
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""",
        (owner_id, intent_id, Jsonb({"text": text, **_role_mark(intent_id), **(extra or {})})))


async def _talk_at(conn: AsyncConnection, owner_id: UUID, intent_id: UUID | None) -> tuple[UUID | None, bool]:
    """Bilgi toplama asamasini gecmis isin sohbeti (sayfa kurulumu, yayindaki ilan, belge, plan): yazilan ve yanit o
    sohbette durur, yenileyince kaybolmaz. Ikinci deger: o sohbet modele baglam olabilir mi (hassas iste olamaz, 8.2)."""
    if intent_id is None:
        return None, False
    cur = await conn.execute(
        """SELECT id, constraints FROM core.intents
            WHERE id = %s AND owner_id = %s AND state NOT IN ('closed','failed','expired','cancelled')""", (intent_id, owner_id))
    row = await cur.fetchone()
    return (row["id"], not (row["constraints"] or {}).get("sensitive_flag")) if row else (None, False)


def _no_intent(turn: Turn) -> bool:
    """Model 'unclear' dedi ama ortada bir nesne yok (or. "selam kanka naber", "fikrim yok"): bu bir is degildir; kayit
    acilmaz. Kartta sorulacak secenekler sohbette oneri olur. Nesnesi olan belirsiz istek acilir ve ne yapilacagi sorulur."""
    return turn.out.kind == "unclear" and not turn.out.object


def _offered(turn: Turn) -> list[str]:
    """Acilmayan isin kartindaki ilk secim sorusunun secenekleri; dokununca o cumle gonderilir."""
    q = next((c for c in turn.draft.components if getattr(c, "options", None)), None) if turn.draft else None
    return [o.label for o in q.options][:4] if q else []


async def _recent_chat(conn: AsyncConnection, owner_id: UUID, n: int) -> list[dict]:
    """Ekranda gorunen sohbet: onceki issiz mesajlar ve verilen yanitlar (eskiden yeniye; n mesaj, en cok 4 mesaj +
    yanitlari). Yalniz son is acilisindan sonrakiler ve son 30 dakika. Kayitli metin zaten maskelidir; ozel
    nitelikli tek mesajlar ve kriz mesajlari hic kaydedilmez."""
    if n <= 0:
        return []
    cur = await conn.execute(
        """SELECT kind, payload ->> 'text' AS t FROM core.events e
            WHERE e.owner_id = %(me)s AND e.intent_id IS NULL AND e.kind IN ('chat_message', 'chat_reply')
              AND e.created_at > now() - interval '30 minutes'
              AND e.created_at > coalesce((SELECT max(i.created_at) FROM core.intents i WHERE i.owner_id = %(me)s),
                                          '-infinity'::timestamptz)
            ORDER BY e.created_at DESC, e.id DESC LIMIT %(n)s""",
        {"me": owner_id, "n": 2 * min(n, 4)},
    )
    return [{"kim": "kullanici" if r["kind"] == "chat_message" else "asistan", "metin": r["t"]}
            for r in reversed(await cur.fetchall()) if r["t"]]


PAST_DAYS = 30             # issiz sohbet zaten bu kadar saklanir (loose_chat_retention_days)
PAST_MESSAGES, PAST_JOBS, PAST_CHARS = 8, 3, 240


def _when(at: datetime) -> str:
    n = (datetime.now(chitchat.TZ).date() - at.astimezone(chitchat.TZ).date()).days
    return "bugün" if n <= 0 else "dün" if n == 1 else f"{n} gün önce"


async def _past(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, shown: int) -> dict:
    """Kisinin daha onceki sohbetleri ve son sonuclanan isleri: yeni acilan ekranda da vekil onu taniyarak konusur.
    shown: ekrandaki sohbetten sayilan mesajlar (onceki_sohbet'te). Yalniz ayni rol; rolu yazilmamis eski mesaj ancak
    kisinin tek rolu varsa. Ozel nitelikli konu gecen soru cevabiyla birlikte disarida kalir (KVKK md.6 ve 9); silinen
    sohbetin olayi zaten yoktur."""
    cur = await conn.execute(
        """SELECT kind, payload ->> 'text' AS t, created_at FROM core.events e
            WHERE e.owner_id = %(me)s AND e.intent_id IS NULL AND e.kind IN ('chat_message', 'chat_reply')
              AND e.created_at > now() - make_interval(days => %(days)s) AND coalesce(e.payload ->> 'text', '') <> ''
              AND (e.payload ->> 'role' = %(role)s OR NOT e.payload ? 'role'
                   AND (SELECT count(*) FROM core.edges d WHERE d.owner_id = %(me)s AND d.role = 'holds_role') < 2)
            ORDER BY e.created_at DESC, e.id DESC OFFSET %(shown)s LIMIT %(n)s""",
        {"me": owner_id, "role": str(role_edge_id) if role_edge_id else None, "days": PAST_DAYS, "shown": shown, "n": 3 * PAST_MESSAGES})
    turns: list[list[dict]] = []                     # soru ve cevaplari bir arada: biri hassassa ikisi de gitmez
    for m in reversed(await cur.fetchall()):
        if m["kind"] == "chat_message" or not turns:
            turns.append([])
        turns[-1].append(m)
    clean = [m for t in turns if t[0]["kind"] == "chat_message" and not any(sensitive_category(m["t"]) for m in t) for m in t]
    talk = [{"kim": "kullanici" if m["kind"] == "chat_message" else "asistan", "metin": m["t"][:PAST_CHARS], "ne_zaman": _when(m["created_at"])}
            for m in clean[-PAST_MESSAGES:]]
    from app.agent.jobs import list_done

    done = [{"baslik": j["title"], "sonuc": j["label"], "ne_zaman": _when(datetime.fromisoformat(j["at"]))}
            for j in await list_done(conn, owner_id, limit=PAST_JOBS, role_edge_id=role_edge_id, for_model=True)
            if not sensitive_category(j["title"])]
    return {**({"sohbet": talk} if talk else {}), **({"sonuclanan_isler": done} if done else {})}


def _unlinked(prior: list[dict], text: str) -> list[dict]:
    """Genel bir saglik / dernek sorusu yalniz devam sorusuna baglam olur. Kisi kendinden ya da birinden soz ediyorsa
    ("bende de var") ya da baska bir is istiyorsa o soru baglamdan cikar: ikisi birlikte kisinin saglik bilgisi
    olurdu ve modele rizasiz giderdi (KVKK md.6 ve 9)."""
    if follows_up(text):
        return prior
    # Kisisel cumlede yanitlara da bakilir: soru pencerenin disinda kalmis, yalniz devami gorunuyor olabilir
    own = about_someone(text)
    at = next((n for n, m in enumerate(prior)
               if (own or m["kim"] == "kullanici") and sensitive_category(m["metin"])), None)
    if at is None:
        return prior
    while at and prior[at]["kim"] == "asistan":      # yanitin sorusu da gider
        at -= 1
    return prior[:at]                                # sonrasi da o konunun devamidir


async def _chitchat(conn: AsyncConnection, owner_id: UUID, text: str, reply: str | None,
                    suggestions: list[str] | None, *, talk: int, care: bool = False, at: UUID | None = None,
                    learn: dict | None = None) -> ChatResult:
    """1. kademe: is kaydi yok, Pano ve kart yok. talk: ekranda bu mesajdan once gorunen issiz mesaj sayisi;
    sohbet uzarsa (CHAT_DOOR_AFTER) bir kez kapi aralanir: konusulanda bir is varsa teklifi model kendi cumlesiyle
    yapar (kapi_arala); model yanit veremediyse kalip cumle eklenir. care: kullanici duygusunu paylasiyor; o an is
    onerisi ve kapi aralama yok, yalniz sohbet. Oneriler modelden ya da kayitlardan (chitchat.chips)."""
    await _log_message(conn, owner_id, at, text)
    if talk == CHAT_DOOR_AFTER and not care and not (reply or "").strip():
        reply, suggestions = CHAT_DOOR, CHAT_DOOR_SUGGESTIONS
    elif care:
        suggestions = suggestions or []
    elif not (reply or "").strip() or (talk == 0 and len(suggestions or []) < 2):
        # Acilis ya da model yaniti yok: selam ve oneriler kayitlardan. Sohbet surerken modelin onerileri
        # (bos olsa bile) kalir; araya is cipi sokulmaz.
        jobs, pages, caps, used = await chitchat.context(conn, owner_id)
        reply = reply or chitchat.greeting(text, jobs, pages, seed=str(owner_id))
        suggestions = suggestions if suggestions and len(suggestions) >= 2 else chitchat.chips(jobs, caps, used)
    reply = (reply or "").strip()
    # Yanit da sohbetin parcasidir: sonraki turda model ne dedigini gorur, ayni seyi tekrarlamaz
    await _log_reply(conn, owner_id, at, reply, learn)
    return ChatResult(intent_id=None, card=None, reply=reply, suggestions=(suggestions or [])[:4])


def _buys(kind: str | None) -> bool:
    """Almak: karsi taraftan bir sey isteyen, yerinde yapilmayan, gun ayirtmayan ve satistaki bir turun yolu olan islem
    (sozluklerden). "Bijuteri dükkanı devralmak" da ister ama hicbir urunun yolu degildir: ona urun cikmaz."""
    from app.agent import shelf

    a = actions.get(kind)
    return bool(a and a.side == "demand" and a.flow == "quote" and not a.local and not actions.hold(kind) and shelf.sold_by(kind))


async def _goods(conn: AsyncConnection, owner_id: UUID, turn: Turn | None, text: str, held: dict | None,
                 after: str | None) -> tuple[dict, str, list[str]] | None:
    """(liste, soz, oneriler): niyet almaksa satistaki urunler; aranan yoksa muadili (urun ya da hizmet). held: cumlesinin tamami anlasilmadan bulunan liste; model
    yanit veremediyse gosterilir, verdiyse yalniz niyet ona uyuyorsa. Satan, tamir ettiren, kaybeden kisiye urun cikmaz."""
    from app.agent import find, shelf

    if turn is None:
        return (held, find.reply(held), []) if held else None
    o = turn.out
    if o.vazgec or o.devam or o.duzenle or o.also or o.git:
        return None
    a = actions.get(o.kind)
    picked = await shelf.show(conn, owner_id, o.raflar, text, after) if o.raflar and _buys(o.kind) else None
    if picked is not None and o.hizmet and not (picked["items"] or picked["near"]):
        picked["services"] = shelf.services(o.hizmet, text)
    if picked and picked["items"]:                                # modelin sectigi raf, adin baska yazilislarini da bilir
        return picked, shelf.reply(picked), [p.tur for p in o.raflar][:4] if len(o.raflar) > 1 else []
    if held and held["side"] == "supply" and a and a.side == "demand" and a.flow == "quote" and (not a.local or local_kind(text) == o.kind) \
            and (held := await shelf.only_same(conn, owner_id, text, held)) is not None and (held["items"] or held["near"] or not picked):
        return held, find.reply(held) if held["items"] or held["near"] else shelf.reply(held), []
    looks = o.kind == ANSWER and all(x.get("kaynak") == "arama" for x in o.oku)       # yalniz seyin adi ya da hediye fikri
    if o.hizmet and picked is None and _buys(o.kind):
        return (b, shelf.reply(b), []) if (b := shelf.only_services(o.hizmet, text)) else None
    if not o.raflar or not (_buys(o.kind) or looks):
        return None
    b = picked if _buys(o.kind) else await shelf.show(conn, owner_id, o.raflar, text, after)
    if b is None:
        return None
    names = [p.tur for p in o.raflar] if len(o.raflar) > 1 else []
    if looks and not o.oku and b["items"]:                        # fikir sordu: cevabi durur, urunler altinda
        return b, _own_words(turn, text, []).reply, names[:4]
    return b, shelf.reply(b), names[:4]


async def _shown(conn: AsyncConnection, owner_id: UUID, text: str, reply: str | None, scr: dict | None,
                 dest: dict, intent_id: UUID | None = None) -> ChatResult:
    """Gezinme: istenen yerin bloklari sohbete konur. Sohbetin parcasidir; model sonraki turda ne gosterildigini gorur.
    intent_id: istek bir isin sohbetinden geldi; o is ve bekleyen karti oldugu gibi kalir."""
    if intent_id is not None:       # isin sohbeti yenilenince yeniden cizilir: yanit orada okunan bir cumledir
        reply = reply or f"{dest['label']} burada."
    await _log_message(conn, owner_id, intent_id, text)
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""",
        (owner_id, intent_id, Jsonb({"text": reply or f"[{dest['label']} gösterildi]", "nav": dest["key"], **_role_mark(intent_id)})))
    return ChatResult(intent_id=intent_id, card=None, reply=reply, screen=scr)


def _read_law(turn: Turn) -> None:
    """Model okumadan bir kanun maddesi andiysa (numara yanlis olabilir) madde okunur, cevap okunandan yazilir."""
    if turn.out.kind in CHAT_ONLY and not turn.out.oku and (refs := law.cited(turn.out.reply)):
        turn.out.oku = [{"kaynak": "kanun", "ara": turn.out.reply[:200], "madde": ", ".join(f"{a} {n}" for a, n in refs)[:200]}]


def _own_words(turn: Turn, text: str, prior: list[dict], known: str = "") -> answers.Answer:
    """Modelin kaynak istemeden verdigi cevap; kendi fiyat tahmini varsa o cumle duser. known: baktigi sayfada yazanlar."""
    said = " ".join([text, *(m["metin"] for m in prior if m["kim"] == "kullanici")])
    return answers.Answer(answers.sourced(turn.out.reply, known, said), turn.out.suggestions)


async def _answered(conn: AsyncConnection, owner_id: UUID, text: str, a: answers.Answer, at: UUID | None = None) -> ChatResult:
    """Soruya verilen cevap: is kaydi, kart ve is cipi yok. Sohbetin parcasidir; sonraki soru onun devami olabilir.
    at: soru bu isin sohbetinde soruldu (_talk_at)."""
    from app.screens.compose import chat_screen

    await _log_message(conn, owner_id, at, text)
    await _log_reply(conn, owner_id, at, a.reply)
    return ChatResult(intent_id=None, card=None, reply=a.reply, suggestions=a.suggestions, screen=chat_screen(a.blocks))


async def _job_chat(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, now: str) -> list[dict]:
    """Bu isin sohbetindeki son konusma (eskiden yeniye, en cok 6): "peki kaç olmalı?" gibi devam sorulari icin."""
    cur = await conn.execute(
        """SELECT kind, payload ->> 'text' AS t FROM core.events
            WHERE owner_id = %s AND intent_id = %s AND kind IN ('chat_message', 'chat_reply')
            ORDER BY created_at DESC, id DESC LIMIT 7""", (owner_id, intent_id))
    rows = [r for r in await cur.fetchall() if r["t"]]
    if rows and rows[0]["kind"] == "chat_message" and rows[0]["t"] == now:   # simdi yazdigi: yeni_mesaj olarak gidiyor
        rows = rows[1:]
    return [{"kim": "kullanici" if r["kind"] == "chat_message" else "asistan", "metin": r["t"]} for r in reversed(rows[:6])]


ASK_WAITS = timedelta(minutes=15)      # sorulan onaya yaziyla verilen "evet" bu kadar gecerli
WHICH_REPLY = "Hangi işini kastettiğini seçer misin?"
NONE_REPLY = "Şu an bunu yapabileceğim bir işini bulamadım."
TAP_REPLY = "Bu geri alınamaz, o yüzden düğmeye dokunarak onaylaman gerekiyor."


async def _asked(conn: AsyncConnection, owner_id: UUID) -> dict | None:
    """Asistanin son soyledigi bir islem onayi miydi: {"job", "op"}. Araya baska bir yanit girdiyse onay gecersizdir."""
    cur = await conn.execute(
        """SELECT payload -> 'confirm' AS c, created_at > now() - %s AS fresh FROM core.events
            WHERE owner_id = %s AND kind = 'chat_reply' ORDER BY created_at DESC, id DESC LIMIT 1""", (ASK_WAITS, owner_id))
    r = await cur.fetchone()
    return r["c"] if r and r["fresh"] else None


async def _catalog_says(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str) -> dict | None:
    """"Kârı yüzde 50 yap", "termosları da sat": soz katalogun formunda isaretlenir (supply/talk.py), onay yine kisinindir."""
    from app.supply import talk

    return await talk.hear(conn, owner_id, intent_id, text)


async def _reopen(conn: AsyncConnection, owner_id: UUID, here: UUID | None, last: UUID | None) -> ChatResult:
    """"Son pencereyi aç": ekranin soyledigi son kayit (kisinin isi ya da yayindaki bir kayit), yoksa en son ilerleyen isi. Model beklenmez."""
    from app.agent.jobs import CLOSED, job_title

    cur = await conn.execute("""SELECT id, constraints AS c, goal_summary FROM core.intents WHERE owner_id = %(me)s AND id IS DISTINCT FROM %(here)s
                                   AND (id = %(last)s OR state <> ALL(%(closed)s)) ORDER BY id IS NOT DISTINCT FROM %(last)s DESC, updated_at DESC LIMIT 1""",
                             {"me": owner_id, "here": here, "last": last, "closed": list(CLOSED)})
    r = await cur.fetchone()
    if last and last != here and (r is None or r["id"] != last):
        cur = await conn.execute("SELECT name FROM core.nodes WHERE id = %s AND kind = 'listing' AND status = 'active' AND visibility = 'public'", (last,))
        if n := await cur.fetchone():
            return ChatResult(intent_id=None, card=None, reply=f"“{n['name']}” sayfasını açıyorum.", resume={"intent_id": str(last), "title": n["name"], "go": True, "record": True})
    if r is None:
        return ChatResult(intent_id=here, card=None, reply="Açabileceğim başka bir pencere yok. Ne yapmak istediğini yaz, birlikte başlayalım.")
    title = job_title(r["c"] or {}, r["goal_summary"])
    return ChatResult(intent_id=None, card=None, reply=f"“{title}” penceresini açıyorum.", resume={"intent_id": str(r["id"]), "title": title, "go": True})


async def _dropped(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str, *, sure: bool = False, doubt: bool = False, logged: bool = False,
                   ask: bool = True) -> ChatResult | None:
    """Kisi icinde oldugu isi birakti: kapatmak da, ne oldugunu soylemek de cekirdegindir (jobs.give_up). None: is yok
    ya da (ask kapaliyken) once sorulmasi gereken bir is."""
    from app.agent.jobs import give_up

    if (r := await give_up(conn, owner_id, intent_id, sure=sure, doubt=doubt)) is None or r.get("ask_close") and not ask:
        return None
    shut = bool(r.get("closed"))
    if not logged:
        await _log_message(conn, owner_id, intent_id, text)
    await _log_reply(conn, owner_id, intent_id, r["reply"], None if shut else {"ask_close": True})
    return ChatResult(intent_id=None if shut else intent_id, card=None, reply=r["reply"], closed=shut, ask_close=not shut)


async def _manage_job(conn: AsyncConnection, owner_id: UUID, turn: Turn | None, jobs: list[dict], text: str, at: UUID | None, here: str | None = None) -> ChatResult | None:
    """Kisi kendi isini sordu ya da yonetiyor (control.py): isin karti ve yapilabilecekler sohbete gelir. Yanit cekirdegindir;
    model yalniz isi ve islemi secer. Baska bir is istendiyse None."""
    from app import supply
    from app.agent import control, navigate
    from app.agent.flow import FlowError
    from app.screens.compose import chat_screen

    if turn is None:        # model yanit veremedi: katalogunu soran kisi yine durumunu gorur
        n = next((n for n, j in enumerate(jobs, 1) if j["catalog"]), None) if supply.asks(text) else None
        if n is None:
            return None
        turn = Turn(TurnOut(reply="…", kind="smalltalk", devam=n, yap=control.STATUS), None)
    if turn.out.duzenle:
        return None
    if not turn.out.yap and turn.out.devam and (turn.out.oku or turn.out.git):
        turn.out.yap = control.STATUS       # tek bir isini soruyor: liste ya da duz yazi yerine o isin karti
    key, had = turn.out.yap, await _asked(conn, owner_id) if turn.out.onay else None
    if had:
        key = had["op"]
    if not key:
        return None
    do = next((c["goods"] for c in control.controls() if c["key"] == key and c.get("goods")), None)
    if do and any(c["key"] == key for x in jobs if x["catalog"] and not x["sensitive"]["job"] for c in control.allowed(x)):
        if had and had.get("items"):
            said, blocks = await control.goods_switch(conn, owner_id, had["items"], do == "on")
            wait = []
        else:
            said, blocks, wait = await control.goods(conn, owner_id, do, turn.out.urun or "")
        await _log_message(conn, owner_id, at, text)
        await _log_reply(conn, owner_id, at, said, {"confirm": {"op": key, "items": wait}} if wait else {})
        return ChatResult(intent_id=at, card=None, reply=said, screen=chat_screen(blocks) if blocks else None, managed=True)
    j = next((x for x in jobs if x["intent_id"] == had.get("job")), None) if had else jobs[turn.out.devam - 1] if turn.out.devam and turn.out.devam <= len(jobs) else None
    fits = [x for x in jobs if not x["sensitive"]["job"] and any(c["key"] == key for c in control.allowed(x))]
    if j is None and not turn.out.devam and key != control.STATUS and fits:
        j = next((x for x in fits if x["intent_id"] == here), fits[0] if len(fits) == 1 else None)
        if j is None:
            await _log_message(conn, owner_id, at, text)
            await _log_reply(conn, owner_id, at, WHICH_REPLY)
            return ChatResult(intent_id=at, card=None, reply=WHICH_REPLY, screen=chat_screen(
                [{"type": "links", "id": "nav_jobs", "items": navigate.job_items(fits, key)}]))
    if j is None and key in {c["key"] for c in control.controls()}:      # istenen isleme uyan isi yok: yapilmis gibi soylenmez
        await _log_message(conn, owner_id, at, text)
        await _log_reply(conn, owner_id, at, NONE_REPLY)
        return ChatResult(intent_id=at, card=None, reply=NONE_REPLY, screen=chat_screen(
            [{"type": "links", "id": "nav_jobs", "items": navigate.job_items(jobs)}]) if jobs else None)
    if j is None or j["sensitive"]["job"]:
        return None
    iid, extra, go = UUID(j["intent_id"]), {}, None
    try:
        if key != control.STATUS and key not in {c["key"] for c in control.allowed(j)}:
            key = control.STATUS       # model o iste olmayan bir islem yazdi: durumu ve yapilabilecekler gorunur
        if key == control.STATUS:
            blocks = await control.card(conn, owner_id, iid)
            said = f"“{j['title']}”: {blocks[0]['status']}"
        else:
            _, c, ask = await control.find(conn, owner_id, iid, key)
            if c.get("role"):          # rolu soylediyse tasinir (geri tasinabilir), soylemediyse kartta secer
                if to := await control.role_said(conn, owner_id, j, turn.out.role or ""):
                    said, blocks = await control.move(conn, owner_id, iid, to)
                else:
                    blocks = await control.card(conn, owner_id, iid, ask=key)
                    said = f"“{j['title']}” hangi rolüne taşınsın?" if blocks[0]["ask"] else "Bu işi taşıyabileceğin başka bir rolün yok. Sol taraftaki rollerinden yeni bir rol ekleyebilirsin."
            elif c.get("open"):
                blocks, said = await control.card(conn, owner_id, iid), f"“{j['title']}” için açıyorum: {c['label']}."
                go = {"intent_id": j["intent_id"], "title": j["title"], "role": j["role"], "go": True}
                if j["catalog"]:       # soyledigi formda isaretli gelir; bir sey secmediyse form bos acilir
                    heard = await _catalog_says(conn, owner_id, iid, text)
                    said, go = heard["reply"] if heard else said, {**go, "pick": heard["pick"] if heard else {}}
            elif ask and not (had and not c.get("final")):
                blocks, said = await control.card(conn, owner_id, iid, ask=key), TAP_REPLY if had else ask
                extra = {"confirm": {"job": j["intent_id"], "op": key}}
            else:
                said, blocks = await control.run(conn, owner_id, iid, key)
    except FlowError as e:
        said, blocks = str(e), []
    await _log_message(conn, owner_id, at, text)
    await _log_reply(conn, owner_id, at, said, extra)
    return ChatResult(intent_id=at, card=None, reply=said, screen=None if go else chat_screen(blocks), resume=go, managed=True)


async def chat_turn(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, message: str,
                    intent_id: UUID | None = None, *, force_new: bool = False,
                    role_fixed: bool = False, talk: int = 0, verified: bool = False,
                    start: bool = False, after: str | None = None, drop: set[str] | None = None,
                    chosen: tuple[str, str] | None = None, at_page: str | None = None, last: UUID | None = None, record: UUID | None = None) -> ChatResult:
    """role_fixed: kullanici sol seritte rolu acikca secti; yeni is o role acilir (model rol degistirmez) ve
    benzer yarim is yalniz o rolde aranir. talk: ekranda bu mesajdan once gorunen issiz (sohbet) mesaj sayisi.
    start: isi kisi dugmeyle baslatti, cumle arama sayilmaz. after, drop: ekrandaki liste (find.narrow).
    chosen: (tur, islem) dokunarak secildi; almaksa ve satista urunu varsa is yerine urunler gelir.
    record: baktigi yayindaki kayit (urun, ilan, isletme sayfasi); "bunu", "fiyatı ne" ona gore anlasilir (onrecord.py).
    last: bundan once actigi son pencerenin kaydi ("son pencereyi aç"). at_page: yazarken baktigi ekranin adresi (Kredim, Stok ...); "burada" ve eksik istekler ona gore anlasilir."""
    s = get_settings()
    _role.set(role_edge_id)
    if chitchat.crisis(message):
        # Kriz belirtisi (kendine zarar): modele gitmez, metni kaydedilmez, is acilmaz; acil yardima yonlendirilir
        return ChatResult(intent_id=intent_id if intent_id else None, card=None, reply=chitchat.CRISIS_REPLY)
    text = redact(message.strip())[:1000]
    # Ozel nitelikli veri: rizasiz kaydedilmez; modele yalniz riza + aktarim dayanagiyla gider (KVKK md.6 ve 9)
    # Saglik isletmesinin sahibi kendi isini sunuyorsa bu onun saglik bilgisi degildir (split.own_practice)
    own = own_practice(text)
    sensitive = not own and sensitive_category(text) is not None  # saglik, siyasi gorev, dernek
    # Kimseyi anlatmayan bilgi sorusu ("dernek nasıl kurulur") kisisel veri degildir: yalniz cevaplanir, ondan is acilmaz
    general = sensitive and general_question(text)

    from app.agent import navigate

    if intent_id and not (force_new or start or chosen):
        from app.agent.jobs import KEPT_SAID, asked_close, on_view

        if navigate.shuts(text) and not await asked_close(conn, owner_id, intent_id) and (name := await on_view(conn, owner_id, intent_id)):
            return ChatResult(intent_id=intent_id, card=None, reply=KEPT_SAID.format(name), leave=True)
        # "İptal", "bu işi kapat" ya da sorulan "kapatayım mı?"ya evet: hangi is olursa olsun ayni yol, model beklenmez
        if (navigate.quits(text) or navigate.agrees(text) and await asked_close(conn, owner_id, intent_id)) \
                and (r := await _dropped(conn, owner_id, intent_id, text, sure=True)) is not None:
            return r
        if (rest := navigate.instead(text)) and await _open_intent(conn, intent_id) is None and (r := await _dropped(conn, owner_id, intent_id, text, sure=True, ask=False)) is not None:
            # "iptal, tıraş olmak istiyorum": bu is kapanir, yeni istek kendi basina ele alinir (bilgi toplayan iste asagida)
            new = await chat_turn(conn, owner_id, role_edge_id, rest, role_fixed=role_fixed, verified=verified, at_page=at_page)
            new.reply = " ".join(x for x in (r.reply, new.reply) if x)
            return new
    if not (force_new or start or chosen) and navigate.reopens(text):
        return await _reopen(conn, owner_id, intent_id or record, last)
    from app.agent import onrecord

    if record and intent_id is None and navigate.shuts(text):
        return ChatResult(intent_id=None, card=None, reply="Kapattım.", leave=True)
    rec = None if intent_id or force_new or start or chosen or sensitive else await onrecord.load(conn, owner_id, record)
    # Suren bir talebe ek bilgi mi? (kullanici kart yerine yazmayi secti)
    intent = await _open_intent(conn, intent_id) if intent_id else None
    if intent is not None:
        if not sensitive and (mine := await navigate.my_jobs(conn, owner_id, text)) is not None:
            # Islerini isin icinden de sorar ("yayındaki işlerim"): liste bu sohbete konur, model cagrilmaz
            dest, said, scr = mine
            return await _shown(conn, owner_id, text, said, scr, dest, intent["id"])
        await _log_message(conn, owner_id, intent["id"], text)
        c = intent["constraints"] or {}
        if not may_send(c) or (sensitive and not general and not c.get("sensitive_flag") and get_provider().tier >= 3):
            # riza/aktarim dayanagi yok: yazilan bilgi modele gitmez, suren kart yerinde kalir (8.2)
            return ChatResult(intent_id=intent["id"], card=None, notice=SENSITIVE_NOTICE)
        c = settle.note(c, text)
        intent = {**intent, "constraints": c}
        ctx = _model_context(intent, c.get("first_message", ""), text,
                             remembered=await recall(conn, owner_id, intent.get("role_edge_id")),
                             **await _learned(conn, intent["kind"], c))
        talked = await _job_chat(conn, owner_id, intent["id"], text)
        if not c.get("sensitive_flag"):      # rizali iste konu zaten aciktir
            talked = _unlinked(talked, text)
        if talked:
            ctx["onceki_sohbet"] = talked
        from app.agent import shelf

        if not (sensitive or c.get("sensitive_flag") or _buys(intent["kind"])) and (goods := await shelf.for_model(conn)):
            ctx["satistaki_turler"] = goods      # isin icinden baska bir urun de sorulabilir: once satistakine bakilir
        from app.agent import control
        from app.agent.jobs import model_rows

        mine = [] if sensitive or c.get("sensitive_flag") else await control.jobs_for(conn, owner_id, text, str(intent["id"]))
        ctx.update(control.for_model(model_rows(mine), str(intent["id"])))
        if mine:
            ctx["roller"] = await model_safe_role_labels(conn, owner_id)
        turn = None
        if (page := navigate.page_of(text)) is None:
            turn = await _converse(conn, owner_id, intent["id"], ctx, need_card=not c.get("answers"),
                                   bar=_BAR_MANAGE, seen=c)
        if turn is not None and turn.out.yap == "kapat" and mine and turn.out.devam in (None, 1 + next((n for n, j in enumerate(mine) if j["intent_id"] == str(intent["id"])), -1)):
            turn.out.vazgec = True      # icinde oldugu isi kapatmak istiyor: asagidaki vazgecme yolu
        elif (r := await _manage_job(conn, owner_id, turn, mine, text, None, str(intent["id"]))) is not None:
            r.intent_id = intent["id"]
            return r
        if turn is not None and turn.out.raflar and "satistaki_turler" in ctx and (not turn.out.also or any(_buys(a.kind) for a in turn.out.also)):
            found = await shelf.show(conn, owner_id, turn.out.raflar, text)
            if found is not None:
                # Istedigi urun satista: yeni is acilmaz, urunler bu sohbete konur. Suren is durur; vazgectiyse kapatmayi kendisi onaylar
                from app.screens.compose import chat_screen

                if turn.out.also:
                    found = {**found, "q": turn.out.also[0].title, "start": turn.out.also[0].title}
                said = shelf.reply(found) + (CLOSE_HINT if turn.out.vazgec else "")
                await _log_reply(conn, owner_id, intent["id"], said)
                return ChatResult(intent_id=intent["id"], card=None, reply=said, screen=chat_screen([found]), ask_close=turn.out.vazgec)
        if page is not None or turn is not None and turn.out.kind in CHAT_ONLY and not turn.out.vazgec and not turn.out.also:
            # Soru ya da konu disi soz: cevaplanir, isin yolu, turu ve bekleyen karti oldugu gibi kalir
            from app.agent.jobs import job_title
            from app.screens.compose import chat_screen

            if page is None:
                _read_law(turn)
            wants = [{"kaynak": "sayfa", "sayfa": page}] if page is not None else turn.out.oku
            a = await answers.respond(conn, owner_id, intent.get("role_edge_id"), text, wants, prior=talked,
                                      remembered=ctx["hatirlananlar"], intent_id=intent["id"],
                                      about=answers.job_fields(intent["kind"], job_title(c, intent["goal_summary"]))) \
                if wants else _own_words(turn, text, talked)
            await conn.execute(
                """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                   VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""",
                (owner_id, intent["id"], Jsonb({"text": a.reply})))
            return ChatResult(intent_id=intent["id"], card=None, reply=a.reply, suggestions=a.suggestions,
                              screen=chat_screen(a.blocks))
        if general and not c.get("sensitive_flag"):
            # Cevap yazilamadi: konu ise islenmez, suren kart yerinde kalir
            return ChatResult(intent_id=intent["id"], card=None, notice=SENSITIVE_NOTICE)
        kids = await _spawn(conn, owner_id, intent, turn, text) \
            if turn is not None and turn.out.also and not sensitive and not _undecided(intent["kind"]) else []
        if turn is not None and turn.out.vazgec and not kids:
            # Kullanici bu isi istemiyor: akis birakilir. Bos (cevapsiz) is kapatilir; ilerlemesi olani kapatmak
            # geri alinamaz, kullanici onaylar.
            if (r := await _dropped(conn, owner_id, intent["id"], text, logged=True)) is not None:
                return r
        if kids:
            from app.agent.jobs import give_up

            # "iptal, tıraş olmak istiyorum": birakma sozu acik, kaybedecegi bir sey yoksa eski is de kapanir; yoksa kapatmak sorulur
            shut = bool(turn.out.vazgec and navigate.instead(text) and ((await give_up(conn, owner_id, intent["id"], sure=True)) or {}).get("closed"))
            said = (turn.out.reply or "").strip() + (CLOSE_HINT if turn.out.vazgec and not shut else "")
            # Baska bir islem istendi: o ayri is olarak basladi; bu isin yolu, cevaplari ve bekleyen karti degismez
            await conn.execute(
                """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                   VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""",
                (owner_id, intent["id"], Jsonb({"text": said})))
            return ChatResult(intent_id=intent["id"], card=None, reply=said, spawned=kids, ask_close=turn.out.vazgec and not shut)
        return await advance(conn, owner_id, role_edge_id, intent, turn, said=text)

    # Cumleyle arama ("sadece mavi renkli bmw 500000 e kadar"): uyan yayindaki kayitlar sohbette siralanir, is acilmaz.
    # Virgullu cumle de tek aramadir, bu yuzden cok isli mesaj ayrimindan once bakilir; hassas mesajda aranmaz.
    # Olcutler cekirdekte cikar, model cagrilmaz. Uyan yoksa cumle asagida bugunku gibi is olur.
    from app.agent import (
        booking,  # dongusel ice aktarmayi onler (booking -> flow -> intents)
    )
    empty, held = False, None
    at, open_talk = await _talk_at(conn, owner_id, intent_id)
    if at is not None and not (force_new or start or chosen):
        from app.agent import steps as stepwise

        if await stepwise.is_open(conn, owner_id, at) and (not sensitive or not open_talk):
            # Adimli isin sohbeti: soz adimlari degistirir (yaptim, olmadi, sunu da ekle). Isle ilgisizse asagida genel sohbet yanitlar
            if (said_ := await stepwise.say(conn, owner_id, at, text)) is not None:
                shut, ask = bool(said_.get("closed")), bool(said_.get("ask_close"))
                await _log_message(conn, owner_id, at, text)
                await _log_reply(conn, owner_id, at, said_["reply"], {"ask_close": True} if ask else None)
                return ChatResult(intent_id=None if shut else at, card=None, reply=said_["reply"], closed=shut, ask_close=ask)
    page_key = None if force_new or start or sensitive else navigate.page_of(text)
    if page_key is not None:
        # Site sayfasinin adini yazdi ("hakkımızda"): sayfa okunur, icerigiyle cevaplanir; dugmesi altinda durur
        a = await answers.respond(conn, owner_id, role_edge_id, text, [{"kaynak": "sayfa", "sayfa": page_key}],
                                  prior=await _recent_chat(conn, owner_id, talk))
        return await _answered(conn, owner_id, text, a, at)
    if chosen and not (force_new or sensitive):
        # Turu ve islemi kisi dokunarak secti: niyet belli, model beklenmez. Uyan urun yoksa asagida is olur
        from app.agent import shelf
        from app.screens.compose import chat_screen

        picks = await shelf.under(conn, chosen[0])
        if picks and _buys(chosen[1]) and (b := await shelf.show(conn, owner_id, picks, text)) is not None:
            r = await _shown(conn, owner_id, text, shelf.reply(b), chat_screen([b]), {"key": "find", "label": "Liste"}, at)
            r.suggestions = [p.tur for p in picks][:4] if len(picks) > 1 else []
            return r
    if not (force_new or start or sensitive) and (mine := await navigate.find_jobs(conn, owner_id, text)) is not None:
        # Kendi islerini durumuyla ya da adiyla soruyor ("beni bekleyen işler", "boya işimi bul"): ayri arama yok
        dest, said, scr = mine
        return await _shown(conn, owner_id, text, said, scr, dest, at)
    if not (force_new or start or sensitive or navigate.match(text) or navigate.quits(text)):      # "kapat" urun aramasi degildir
        from app.agent import find
        from app.screens.compose import chat_screen

        hit, empty, sure = await find.look(conn, owner_id, text)
        if hit is None and after:
            hit = await find.narrow(conn, owner_id, redact(after), text, drop)
        if hit is not None and (not sure or rec):      # bir kayda bakarken "kırmızısı var mı" o kaydi soruyor olabilir
            held, hit = hit, None      # cumlede anlasilmayan bir sozcuk var: niyeti once model okur (_wants_goods)
        if hit is not None and (scr := chat_screen([hit])) is not None:
            return await _shown(conn, owner_id, text, find.reply(hit), scr, {"key": "find", "label": "Liste"}, at)

    if is_multi(text) and not general and (sensitive or is_list(text)):
        # Hassas ya da uzun is listesi: once yerelde bolunur, hassas parcalar modele gitmez ve kaydedilmez (split.py).
        # Tam metin bu yuzden chat_message olarak da kaydedilmez. Digerlerinde kac is oldugunu asagida model soyler.
        if (r := await _divided(conn, owner_id, role_edge_id, text)) is not None:
            return r

    if sensitive and not general:
        # Tek cumlelik hassas mesaj: once acik riza (KVKK md.6); kaydedilmez, modele gitmez.
        return ChatResult(intent_id=None, card=None, reply=CONSENT_REPLY, multi=single_pending(text))

    from app.agent import control
    from app.agent.jobs import model_rows

    if (dest := navigate.match(text)) is not None:
        # Kisa ve acik gezinme istegi ("islerim", "hesabimi goster"): model cagrilmaz, bloklar sohbete konur
        scr = await navigate.screen(conn, owner_id, role_edge_id, verified, dest, text if dest.get("source") in ("credit", "license") else "")
        if scr is not None:
            return await _shown(conn, owner_id, text, None, scr, dest, at)

    # Isletme sahibi mi (randevu/siparis/teklif almak isteyen)? Karar modelindir; kural yalniz model yokken yedek.
    page = own or booking.asks_page(text)
    offer = page or booking.is_offer_booking(text) or actions.is_setup(stored.guess(text))

    remembered = await recall(conn, owner_id, role_edge_id)
    learned = [] if sensitive else await wordlearn.hints(conn, text)
    hint = wordlearn.sure(learned)
    mctx = _model_context(None, text, None, remembered=remembered, **await _first_learned(conn, text, hint))
    if learned:
        mctx["ogrenilen"] = wordlearn.for_model(learned)
    if at is None and not sensitive and (good := await replylearn.examples(conn, text)):
        mctx["iyi_giden_yanitlar"] = good
    # Iki kademeli sohbet: is acmamis son mesajlar baglamdir; niyet onlarla birlikte dogabilir ("evet, ac")
    if at is not None:      # bir isin sohbeti: baglam o sohbettir; hassas sozler baska bir konuya tasinmaz
        recent = [m for m in await _job_chat(conn, owner_id, at, text) if sensitive_category(m["metin"]) is None] if open_talk else []
    else:
        recent = await _recent_chat(conn, owner_id, talk)
    prior = _unlinked(recent, text)
    if len(prior) < len(recent) and points_back(text):
        # "bende bunların hepsi var": saglik sorusuna baglanan kisisel soz. Baglamsiz anlasilmaz, baglamla kisinin
        # saglik bilgisidir; tek cumlelik hassas mesaj gibi once riza istenir.
        topic = next((k for m in recent if (k := sensitive_category(m["metin"]))), None)
        return ChatResult(intent_id=None, card=None, reply=CONSENT_REPLY, multi=single_pending(text, topic))
    # Bu isi doguran sohbette kullanicinin yazdiklari da dayanaktir (settle.py); asistanin yanitlari degil
    spoken = [m["metin"] for m in prior if m["kim"] == "kullanici"] if at is None else []
    if prior:
        mctx["onceki_sohbet"] = prior
    past = await _past(conn, owner_id, role_edge_id, len(recent) if at is None else 0)
    if past:
        mctx["gecmis"] = past
    if talk == CHAT_DOOR_AFTER:
        # Sohbet uzadi: konusulanda yurutulecek bir is varsa model onu is olarak acmayi bir kez teklif eder
        mctx["kapi_arala"] = True
    # Selam, "devam edelim" ve ayni isi yeniden isteme dahil her mesaji model yanitlar: suren isleri gorur,
    # anmaya ya da oraya donmeye kendisi karar verir (sabit karsilama ya da yonlendirme yok).
    mctx["gidilecekler"] = navigate.for_model()
    screen_now = navigate.here(at_page)
    if rec:
        screen_now = onrecord.for_model(rec)
    if screen_now:
        mctx["bulundugu_ekran"] = screen_now
    here = str(intent_id) if intent_id else None   # onaylanmis bir isin sayfasindan yaziyor
    if rec and rec.job and not rec.goods:
        here = rec.job           # kendi ilani ya da sayfasi: o kaydin isi
    seen_last = rec.job if rec and rec.job else str(last) if last else None
    open_jobs = await control.jobs_for(conn, owner_id, "" if sensitive else text, here, seen_last)
    mctx.update(control.for_model(model_rows(open_jobs), here, seen_last))
    # Katman 0: modelsiz Turkce kelime ipuclari; karar degil, modele ipucu ve olcum kaydi
    found = signals.detect(text)
    if found:
        mctx["on_sinyaller"] = signals.for_model(found)
    mctx["roller"] = await model_safe_role_labels(conn, owner_id)
    from app.agent import shelf

    if not (force_new or start or sensitive) and (goods := await shelf.for_model(conn)):
        mctx["satistaki_turler"] = goods
    from app.assistant import actions as assistant

    # Isletmesi olan kullanicida model, acik modullerin eylemlerini de gorur (sohbetle yonetim)
    pages = await assistant.owner_pages(conn, owner_id)
    if pages:
        mctx["eylemler"] = assistant.model_actions(pages)
        mctx["sunulanlar"] = sorted({i for p in pages for i in p.items})[:60]
        mctx.update(assistant.model_calendar(pages))   # izin eylemi icin: bugunun tarihi ve ekipteki kisiler
    turn = await _converse(conn, owner_id, None, mctx, need_card=True,
                           seen={"first_message": text, "said": spoken})
    if at is None and prior and turn is not None and not turn.out.vazgec:
        await replylearn.worked(conn, owner_id, text)      # kisi surdurdu: onceki yanit ise yaramis
    if rec and turn is not None and turn.out.bolum in rec.parts:
        await _log_message(conn, owner_id, None, text)
        a = _own_words(turn, text, prior, onrecord.known(rec))
        await _log_reply(conn, owner_id, None, a.reply)
        return ChatResult(intent_id=None, card=None, reply=a.reply, to=turn.out.bolum)
    if rec and rec.goods and turn is not None and turn.out.yap and not turn.out.urun:
        turn.out.urun = rec.title
    if replylearn.objects(text) and (before := [m["metin"] for m in prior if m["kim"] == "kullanici"]):
        await gaps.note(conn, owner_id, at, "wrong", before[-1])      # "yanlış anladın": yanlis giden, bir onceki istektir
    if at is not None and turn is not None and turn.out.vazgec and not turn.out.also and not turn.out.raflar:
        # Sayfa kurma, ilan, belge, plan ...: "caydım" kapatmadir, "şimdilik kalsın" degildir; hangisi oldugunu kisi soyler
        if (r := await _dropped(conn, owner_id, at, text, doubt=True)) is not None:
            return r
    if not (force_new or start or sensitive) and (r := await _manage_job(conn, owner_id, turn, open_jobs, text, at, here)) is not None:
        return r
    asked = [text] if general else [m["metin"] for m in prior if m["kim"] == "kullanici" and sensitive_category(m["metin"])]
    if asked and (turn is None or turn.out.kind not in CHAT_ONLY):
        # Hassas konudan is, riza olmadan dogmaz (KVKK md.6): genel soru cevaplanir, istek rizaya gider
        return ChatResult(intent_id=None, card=None, reply=CONSENT_REPLY, multi=single_pending(asked[-1]))
    if turn is not None and turn.out.kind not in (OFFER_BOOKING, ANSWER) and not turn.out.vazgec and (
            page or turn.out.kind == NEW_ACTION and booking.asks_page(str((turn.out.yeni_islem or {}).get("label") or ""))):
        # Acik sayfa kurma istegi: model onu yeni bir islem (belge) ya da belirsiz sansa da sayfa kurulumu acilir
        turn.out.kind, turn.out.git, turn.out.reply = OFFER_BOOKING, None, OFFER_BOOKING_REPLY

    if is_multi(text) and not sensitive and (asks(text) >= MIN_SEGMENTS if turn is None else
                                             len(turn.out.also) >= 2 and not (turn.out.vazgec or turn.out.devam)):
        # Model mesajda en az uc bagimsiz is gordu (model yoksa en az uc istek sayildi): hepsi rolleriyle ayri acilir
        if (r := await _divided(conn, owner_id, role_edge_id, text)) is not None:
            return r

    if turn is not None and turn.out.kind == MANAGE and pages and turn.out.steps:
        await _log_message(conn, owner_id, at, text)
        o = await assistant.handle(conn, owner_id, pages, turn.out.steps)
        from app.screens.compose import chat_screen

        if at is not None:
            await _log_reply(conn, owner_id, at, o.reply)
        return ChatResult(intent_id=None, card=None, reply=o.reply, screen=chat_screen(o.blocks))

    if not (force_new or start or sensitive) and (at is None or open_talk) and (
            found_goods := await _goods(conn, owner_id, turn, text, held, redact(after) if after else None)) is not None:
        # Niyeti almak: once hemen alabilecegi urunler gorunur; is, kisi "Bu aramayla iş başlat" derse acilir
        from app.screens.compose import chat_screen

        block, said, more = found_goods
        r = await _shown(conn, owner_id, text, said, chat_screen([block]), {"key": "find", "label": "Liste"}, at)
        r.suggestions = more
        return r
    if turn is not None and (turn.out.raflar or turn.out.hizmet) and not turn.out.oku and turn.draft is None and (_buys(turn.out.kind) or turn.out.kind == ANSWER):
        # Model urun gosterilecek sandi, satista uyani yok: is acilacaksa ilk sorusu, fikirse olmayan urunu anlatmayan cevabi istenir
        mctx.pop("satistaki_turler", None)
        empty = empty or _buys(turn.out.kind)
        mctx["satista_yok"] = list(dict.fromkeys(x for p in turn.out.raflar for x in p.ad))[:4] or True
        turn = await _converse(conn, owner_id, None, mctx, need_card=True, seen={"first_message": text, "said": spoken}) or turn

    if turn is None and not offer and is_greeting(text):
        # Model yanit veremedi (gunluk hak, saglayici hatasi): selam kisinin kendi kayitlarindan kurulur. Baskasina
        # verilmis bir yanit kullanilmaz, kisinin gecmisini bilmez (proje sahibi, 2026-12-28)
        return await _chitchat(conn, owner_id, text, None, None, talk=talk, at=at)

    if turn is not None:
        _read_law(turn)
    if turn is not None and turn.out.kind in CHAT_ONLY and turn.out.oku:
        # Soru: istenen kaynaklar okunur, cevap okunandan yazilir. Is acilmaz; cevap sonuctur (Sozlesmeler 1.11)
        dest = navigate.by_key(turn.out.git)
        scr = await navigate.screen(conn, owner_id, role_edge_id, verified, dest, text) if dest else None
        a = await answers.respond(conn, owner_id, role_edge_id, text, turn.out.oku, prior=prior, past=past, remembered=remembered, place=screen_now,
                                  shown=": ".join(filter(None, (dest["label"], dest.get("about")))) if scr else None)
        have = {b["id"] for b in a.blocks}          # okunan kaynak ayni blogu zaten getirmis olabilir
        a.blocks += [b for b in (scr or {}).get("blocks") or [] if b["id"] not in have]
        return await _answered(conn, owner_id, text, a, at)

    if turn is not None and (dest := navigate.by_key(turn.out.git)) is not None:
        # Kullanici bir yerini gormek istiyor (model secti): bloklar sohbete konur; gosterecek bir sey yoksa
        # modelin yaniti sohbet olarak kalir
        scr = await navigate.screen(conn, owner_id, role_edge_id, verified, dest, text)
        if scr is not None:
            return await _shown(conn, owner_id, text, turn.out.reply, scr, dest, at)
        # Orada gosterilecek bir sey yok (or. modul kapali): "aciyorum" denmez, neden bos oldugu kayitlardan soylenir
        a = await answers.respond(conn, owner_id, role_edge_id, text, [{"kaynak": "kayitlarim"}, {"kaynak": "platform"}],
                                  prior=prior, remembered=remembered, shown=f"{dest['label']}: şu an gösterilecek bir şey yok")
        return await _answered(conn, owner_id, text, a, at)

    if turn is not None and turn.out.kind == ANSWER and not turn.out.vazgec and not turn.out.devam and not turn.out.duzenle:
        return await _answered(conn, owner_id, text, _own_words(turn, text, prior, onrecord.known(rec)), at)

    if turn is not None and turn.out.duzenle and not turn.out.devam:
        # Hangi is oldugu soylenmedi: bakilan is
        turn.out.devam = next((n for n, j in enumerate(open_jobs, 1) if j["intent_id"] == here), None)
    if turn is not None and turn.out.devam and turn.out.devam <= len(open_jobs):
        # Kullanici suren islerinden birine donmek istiyor (model secti, cekirdek listeden dogruladi)
        j = open_jobs[turn.out.devam - 1]
        if turn.out.duzenle:
            return await _to_edit(conn, owner_id, j, text)
        await _log_message(conn, owner_id, at, text)
        if at is not None:
            await _log_reply(conn, owner_id, at, turn.out.reply)
        return ChatResult(intent_id=None, card=None, reply=turn.out.reply,
                          resume={"intent_id": j["intent_id"], "title": j["title"], "role": j["role"], "go": True})

    if turn is not None and (turn.out.kind in CHAT_ONLY or _no_intent(turn) or turn.out.vazgec):
        # 1. kademe (serbest sohbet): talep kaydi acilmaz, Pano ve kart yok; yalniz kisa dogal yanit.
        # Vazgecme ("etmeyelim") de sohbettir: is acilmaz, kapi aralanmaz, is cipi konmaz.
        own = [m["metin"] for m in [*prior, *past.get("sohbet", [])] if m["kim"] == "kullanici"] \
            + [j["baslik"] for j in past.get("sonuclanan_isler", [])] + [j["title"] for j in open_jobs] + remembered
        learn = await replylearn.mark(conn, owner_id, text, turn.out.reply, own) \
            if at is None and turn.out.kind == "smalltalk" and not general else None
        return await _chitchat(conn, owner_id, text, turn.out.reply, turn.out.suggestions or _offered(turn), talk=talk,
                               care=turn.out.care or turn.out.vazgec, at=at, learn=learn)

    offering = turn.out.kind == OFFER_BOOKING if turn is not None else offer
    reply = turn.out.reply if turn is not None else None
    if not force_new:
        # Ayni istek zaten aciksa yeni is acilmaz; kaldigi yerden devam edilir. "Randevu verecegim" ise yalniz
        # randevu sayfasi isiyle eslesir. Model suren isleri gordu; bu yalniz cift gonderime karsi cekirdek korumasi.
        cur = await conn.execute(
            """SELECT id, phase, constraints, goal_summary FROM core.intents
                WHERE owner_id = %s AND lower(constraints ->> 'first_message') = lower(%s)
                  AND state NOT IN ('closed','failed','expired','cancelled') AND ttl_expires_at > now()
                  AND (NOT %s OR kind = %s)
                ORDER BY updated_at DESC LIMIT 1""",
            (owner_id, text, offering, OFFER_BOOKING),
        )
        dup = await cur.fetchone()
        if dup and dup["phase"] == booking.PHASE_LIVE:
            # O cumleyle kurulan sayfa zaten yayinda: istek yeni olabilir ("Nail art" bu kez yaptirmak icin). Kullanici
            # yayindaki sayfaya sorulmadan goturulmez; sayfasina gitmeyi ya da yeni ise baslamayi kendisi secer.
            from app.agent.jobs import job_title

            await _log_message(conn, owner_id, at, text)
            c = dup["constraints"] or {}
            title = (c.get("booking") or {}).get("business_name") or job_title(c, dup["goal_summary"])
            return ChatResult(intent_id=None, card=None, reply=LIVE_PAGE_REPLY.format(title=title),
                              resume={"intent_id": str(dup["id"]), "title": title, "role": None, "page": True})
        if dup:
            # Ayni cumle ust uste gonderildiyse (cift dokunma, geri donup yeniden) sohbete ikinci kez yazilmaz
            cur = await conn.execute(
                """SELECT payload ->> 'text' AS t FROM core.events
                    WHERE owner_id = %s AND intent_id = %s AND kind IN ('chat_message', 'card_answered')
                    ORDER BY created_at DESC, id DESC LIMIT 1""", (owner_id, dup["id"]))
            last = await cur.fetchone()
            if last is None or (last["t"] or "").strip().lower() != text.strip().lower():
                await _log_message(conn, owner_id, dup["id"], text)
            # Bekleyen kart bayatsa (suresi dolmus / model yokken verilmis yedek kart) burada yenilenir
            card = None
            cur = await conn.execute("SELECT * FROM core.intents WHERE id = %s FOR UPDATE", (dup["id"],))
            watch(conn, "intents", dup["id"])
            row = await cur.fetchone()
            if row is not None:
                from app.agent.flow import FlowError
                try:
                    card = (await renew_card(conn, owner_id, role_edge_id, row)).card
                except FlowError:
                    card = None  # taze kart zaten bekliyor; sayfa onu is kartindan gosterir
            return ChatResult(intent_id=dup["id"], card=card, reply=reply or DUPLICATE_REPLY)

    if offering:
        # Kullanici kendi isini sunuyor (randevu / siparis / teklif): talep degil, isletme sayfasi kurulumu.
        # Yetenekleri ve sunulanlari model onerir; isletme formda degistirir, fiyati yalniz kendisi yazar.
        o = turn.out.offer if turn is not None else None
        row = await booking.start(conn, owner_id, role_edge_id, text, place_from_text(text, remembered),
                                  caps=o.capabilities if o else None, items=o.items if o else None,
                                  hint=turn.out.object if turn is not None else None)
        await _log_message(conn, owner_id, row["id"], text)
        return ChatResult(intent_id=row["id"], card=None, reply=reply or OFFER_BOOKING_REPLY)

    if not force_new:
        # Model suren isleri gordu ama yeni is dedi; benzer baslikta yarim is varsa cekirdek yine sorar
        # (kopya is acilmaz; kullanici "oradan devam" ya da "yeni is" secer).
        from app.agent.jobs import similar_open

        sim = await similar_open(conn, owner_id, text, role_edge_id=role_edge_id, any_role=not role_fixed)
        if sim is not None:
            await _log_message(conn, owner_id, at, text)
            msg = ROLE_SIMILAR_REPLY if role_fixed else SIMILAR_REPLY
            return ChatResult(intent_id=None, card=None, reply=msg.format(title=sim["title"]), resume=sim)

    # Model yoksa (gunluk hak doldu, hata) acik istegin yolu ucuz katmanda bulunur
    kind = turn.out.kind if turn and turn.out.kind != "unclear" else \
        (local_kind(text) or _hinted(hint) or "unknown") if turn is None else "unknown"
    goal = (turn.out.goal_summary.strip() if turn else "") or text[:200] or "Belirsiz talep"
    cur = await conn.execute(
        """INSERT INTO core.intents (owner_id, role_edge_id, kind, state, phase, goal_summary, constraints, ttl_expires_at)
           VALUES (%s,%s,%s,'active','collect',%s,%s,%s) RETURNING *""",
        (owner_id, role_edge_id, kind, goal[:2000],
         Jsonb({"facts": {}, "sensitive_flag": False, "first_message": text, "answers": [], "round": 0,
                **({"said": spoken} if spoken else {}),
                **({"signals": signals.for_record(found)} if found else {}),
                **({"role_fixed": True} if role_fixed else {}),
                # 2. kademe: niyet onceki sohbetle dogduysa baslik modelin kisa basligi ("Evet, ac" degil)
                **({"title": turn.out.title[:80]} if turn and turn.out.title and not turn.out.also else {})}),
         datetime.now(timezone.utc) + timedelta(days=s.intent_ttl_days)),
    )
    intent = await cur.fetchone()
    await _log_message(conn, owner_id, intent["id"], text)
    await wordlearn.observe(conn, owner_id, intent["id"], " ".join([*spoken, text]))
    out = await advance(conn, owner_id, role_edge_id, intent, turn)
    if empty and (actions.get(kind) is None or actions.get(kind).side == "demand"):
        out.notice = " ".join(x for x in (find.EMPTY, out.notice) if x)
    return out


_BAR_MANAGE = {MANAGE: "suren bir isin icindeyiz: kind manage olamaz, bu isin islemini yaz"}


def _card_bar(kind: str) -> dict[str, str]:
    """Kart cevabindan sonra secilemeyen turler: cevap sohbet degildir ve yolu belli isin yolunu degistirmez."""
    job = "kullanici karttaki soruyu cevapladi: isi surdur, "
    return {**_BAR_MANAGE, **{k: job + f"kind {k} olamaz" for k in CHAT_ONLY},
            **({} if _undecided(kind) else {OFFER_BOOKING: job + f"kind {kind} olmali"})}


async def next_turn(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent: dict, *,
                    duzelt: bool = False) -> ChatResult:
    """Kart cevabindan sonra: model sonraki kucuk karti veya 'hazir' onerir."""
    c = intent["constraints"] or {}
    if duzelt and c.get("details_asked"):
        # Ozetten once sorulan ayrintilar (fiyat, turun alanlari) on-dolu olarak bir kez daha gosterilir
        c = {**c, "details_asked": False, "details_redo": True}
        intent = {**intent, "constraints": c}
    if duzelt:
        c = {**c, "redo": True}   # duzeltilen iste cumleden cevap alinmaz: kullanici her soruyu kendisi yanitlar
        intent = {**intent, "constraints": c}
    turn, found = None, None
    setup = not duzelt and _undecided(intent["kind"]) and actions.is_setup(stored.picked(c.get("answers", [])))
    # Ne yapacagini bu kartta secti ("Atlet" -> Almak): soru sormadan once satistakine bakilir, sohbetin ilk mesajindaki gibi
    choosing = not duzelt and _undecided(intent["kind"]) and bool(c.get("answers")) and not c.get("sensitive_flag")
    # Tur siniri cevaplanan sorular icindir; hic cevap yoksa (or. yedek kart tekrar tekrar verildiyse)
    # model yine cagrilir, yoksa is sonsuza dek yedek kartta kalir.
    if (int(c.get("round", 0)) < MAX_ROUNDS and not c.get("details_asked")) or duzelt or not c.get("answers"):
        if may_send(c) and not setup:   # kullanici sayfa kurmayi secti: form acilir, modele sorulacak bir sey yok
            ctx = _model_context(intent, c.get("first_message", ""), None, duzelt=duzelt,
                                 remembered=await recall(conn, owner_id, intent.get("role_edge_id")),
                                 **await _learned(conn, intent["kind"], c))
            from app.agent import shelf

            if choosing and (goods := await shelf.for_model(conn)):
                ctx["satistaki_turler"] = goods
            # Henuz cevap yoksa (or. yedek kartin yerine) model mutlaka konuya uygun bir kart kurmali
            turn = await _converse(conn, owner_id, intent["id"], ctx, need_card=duzelt or not c.get("answers"),
                                   bar=_card_bar(intent["kind"]), seen=None if duzelt else c)
            if turn is not None and duzelt:
                turn.out.ready = False
            if turn is not None and "satistaki_turler" in ctx and _buys(turn.out.kind) and (turn.out.raflar or turn.out.hizmet):
                first = redact(c.get("first_message") or intent["goal_summary"] or "")
                found = await _goods(conn, owner_id, turn, first, None, None)
                if found is not None:        # urunler gorunur, is acik kalir: uyan yoksa sorularla surer
                    turn.out.reply, turn.out.ready = found[1] + KEEP_HINT, False
                elif turn.draft is None:     # model urun gosterilecek sandi, satista yok: isin sorusu istenir
                    ctx.pop("satistaki_turler")
                    ctx["satista_yok"] = list(dict.fromkeys(x for p in turn.out.raflar for x in p.ad))[:4] or True
                    turn = await _converse(conn, owner_id, intent["id"], ctx, need_card=True, bar=_card_bar(intent["kind"]), seen=c) or turn
    if duzelt and turn is None:
        # model yoksa duzeltme: cevaplari sifirla, bastan (yedek kartla) sor
        intent = {**intent, "constraints": {**c, "answers": [], "asked": [], "shown": [], "round": 0,
                                               "details_asked": False}}
    r = await advance(conn, owner_id, role_edge_id, intent, turn, allow_confirm=not duzelt)
    if found is not None and r.card is not None:
        from app.screens.compose import chat_screen

        r.screen = chat_screen([{**found[0], "start": ""}])      # is zaten acik: listeden ikinci bir is baslatilmaz
    return r


async def renew_card(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent: dict) -> ChatResult:
    """Isin bekleyen karti yoksa ya da bayatsa (suresi dolmus / yedek kart) yenisini kurar.

    - collect: cevap varsa ve kart yalniz suresi dolduysa ayni kart yeni kimlik ve sureyle yeniden verilir;
      kart yedek karttiysa veya hic yoksa model sonraki karti kurar.
    - confirm / pick_providers: ayni cekirdek karti yeni kimlik ve sureyle yeniden verir (model yok).
    """
    from app.agent.flow import FlowError, load_card
    from app.agent.jobs import LIVE_CARD_PHASES, card_is_stale

    if intent["phase"] not in LIVE_CARD_PHASES or intent["state"] not in ("active", "awaiting_user"):
        raise FlowError("bu iş için yeni soru yok", 409)
    c = dict(intent["constraints"] or {})
    card = None
    if c.get("current_card_id"):
        try:
            card = await load_card(conn, owner_id, UUID(c["current_card_id"]))
        except (FlowError, ValueError):
            card = None
    if card is not None and not card_is_stale(card, intent["phase"]):
        raise FlowError("bu işin bekleyen bir sorusu var", 409)

    if intent["phase"] == "collect" and (card is None or card.provenance.source == "fallback"):
        return await next_turn(conn, owner_id, intent["role_edge_id"], intent)
    if card is None:
        raise FlowError("bu iş için yeni soru yok", 409)

    ttl = timedelta(hours=get_settings().card_ttl_hours)
    fresh = card.model_copy(update={"card_id": uuid4(), "expires_at": datetime.now(timezone.utc) + ttl})
    c["current_card_id"] = str(fresh.card_id)
    await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(c), intent["id"]))
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent["id"], actor="agent")
    await run_tool(ctx, "render_card", {"card": fresh})
    return ChatResult(intent_id=intent["id"], card=fresh, reply=None)
