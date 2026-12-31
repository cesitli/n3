"""Dilim 1 akisi: cevap -> onay -> kisi secimi -> magic link + wa.me -> teklifler -> karsilastirma.

Niyet asamasi (intents.phase) cekirdekte yurur; model hangi aracin cagrilacagina karar vermez
(Sozlesmeler 2: dugmenin araca baglanmasi cekirdegin isidir).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

from app import actions, catalog
from app.agent import listing_card, options, settle, templates
from app.agent.intents import next_turn
from app.agent.journeys import journey_for
from app.agent.memory import learn
from app.cards import core_cards
from app.cards.schema import CardAnswer, CardEnvelope
from app.cards.validate import AnswerInvalid, validate_answers
from app.catalog import fetch as fetch_type
from app.config import get_settings
from app.db.pool import watch
from app.places.trades import trade_for
from app.tools.registry import ToolContext, ToolDenied, run_tool

NOT_SHARED = {"text", "photo_upload"}  # serbest metin ve fotograf saglayiciya gitmez (veri minimizasyonu)


class FlowError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


async def load_card(conn: AsyncConnection, owner_id: UUID, card_id: UUID) -> CardEnvelope:
    cur = await conn.execute(
        """SELECT payload FROM core.events
            WHERE owner_id = %s AND kind = 'card_rendered' AND payload ->> 'card_id' = %s
            ORDER BY created_at DESC LIMIT 1""",
        (owner_id, str(card_id)),
    )
    row = await cur.fetchone()
    if not row:
        raise FlowError("kart bulunamadı", 404)
    return CardEnvelope.model_validate(row["payload"])


async def load_intent(conn: AsyncConnection, intent_id: UUID) -> dict:
    cur = await conn.execute("SELECT * FROM core.intents WHERE id = %s FOR UPDATE", (intent_id,))
    watch(conn, "intents", intent_id)   # model cagrisi sirasinda baglanti birakilir; donuste yeniden denetlenir
    row = await cur.fetchone()  # RLS: baskasinin niyeti hic gorunmez
    if not row:
        raise FlowError("niyet bulunamadı", 404)
    if row["state"] in ("closed", "failed", "expired", "cancelled"):
        raise FlowError("bu talep kapanmış", 409)
    return row


async def _already_answered(conn: AsyncConnection, owner_id: UUID, card_id: UUID) -> bool:
    cur = await conn.execute(
        """SELECT 1 FROM core.events WHERE owner_id = %s AND kind = 'card_answered'
             AND payload ->> 'card_id' = %s LIMIT 1""",
        (owner_id, str(card_id)),
    )
    return await cur.fetchone() is not None


def answer_row(c, a: dict) -> dict:
    """Dogrulanmis kart cevabinin iste saklanan hali. `comp`: sorunun kendisi; is yayindayken cevap ayni soruyla
    duzenlenir (edit.py), sohbet silinse de."""
    return {
        "id": c.id, "label": c.short or c.label,
        "value": core_cards.describe_answer(c, a),
        # "Fiyatı sonra konuşalım" da karsi tarafa gorunur; "Geç" gorunmez
        "shared": c.type not in NOT_SHARED and (a["state"] == "answered" or (
            a["state"] == "skipped" and bool(getattr(c, "later_label", None)))),
        "free_text": c.type == "text" or a["state"] == "other",
        "raw": a["value"],
        "type": c.type,
        **({"decides": True} if getattr(c, "decides", False) else {}),
        "comp": c.model_dump(mode="json", by_alias=True, exclude_none=True),
    }


def shared_text(answers: list[dict], goal: str) -> str:
    """Teklif baglantisinda karsi tarafin gordugu is ozeti: yalniz paylasilan cevaplar."""
    share = [f"{a['label'][:80]}: {a['value'][:200]}" for a in answers if a.get("shared")]
    return "; ".join(share)[:280] or goal[:280]


@dataclass
class AnswerResult:
    card: CardEnvelope | None
    reply: str | None = None
    result: dict | None = None   # is sonucla kapandiysa yazilan sonuc (030)
    screen: dict | None = None   # kartin ustunde gosterilen bloklar: satistaki urunler (intents.next_turn)


async def answer_card(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None,
                      ans: CardAnswer) -> AnswerResult:
    s = get_settings()
    ttl = timedelta(hours=s.card_ttl_hours)
    card = await load_card(conn, owner_id, ans.card_id)
    intent = await load_intent(conn, card.intent_id)
    if await _already_answered(conn, owner_id, card.card_id):
        raise FlowError("bu kart zaten cevaplandı", 409)
    constraints = dict(intent["constraints"] or {})
    cur_id = constraints.get("current_card_id")
    # Sonuc kartlari (teklif secimi, "ne oldu?") isin asamasindan bagimsizdir; en son kurulan kart gecerlidir.
    closing = str(card.card_id) in (constraints.get("quotes_card_id"), constraints.get("outcome_card_id"))
    editing = str(card.card_id) == (constraints.get("edit") or {}).get("card_id")   # onayli isin bilgilerini duzenleme
    if cur_id and cur_id != str(card.card_id) and not closing and not editing:
        raise FlowError("Bu soru güncelliğini yitirdi; lütfen en son karttan devam edin.", 409)
    if card.expires_at < datetime.now(timezone.utc):
        # Sayfa 410'u gorunce isi yeniler; bayat kart POST /v1/jobs/{id}/next ile yeniden kurulur.
        raise FlowError("Bu kartın süresi doldu; yenisini hazırlıyorum.", 410)
    try:
        clean = validate_answers(card, ans)
    except AnswerInvalid as e:
        raise FlowError(str(e), 422) from e

    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id,
                      intent_id=card.intent_id, actor="user")
    await conn.execute(
        """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
           VALUES (%s,%s,'user','app','inbound','card_answered',%s)""",
        (owner_id, card.intent_id, Jsonb({"card_id": str(card.card_id), "action": ans.action, "answers": clean})),
    )

    if closing:
        return await _close_from_card(conn, owner_id, card, clean, ans.action)

    if editing:
        from app.agent import edit
        return await edit.save(conn, owner_id, role_edge_id, intent, card, clean, ans.action)

    phase = intent["phase"]

    if phase == "collect":
        # Cevaplar birikir; ayni id tekrar sorulduysa (Duzelt) son cevap gecerlidir.
        prior = list(constraints.get("answers", []))
        merged = {a["id"]: a for a in prior}
        if any(c.type == "location" and c.id in clean for c in card.components):
            # Cumleden alinmis yer, kullanici yeri kendisi secince gecersizdir
            merged = {k: a for k, a in merged.items() if not (a.get("stated") and a.get("type") == "location")}
        for c in card.components:
            if c.id in clean:
                merged[c.id] = answer_row(c, clean[c.id])
        constraints["answers"] = list(merged.values())
        # Gosterilip bos birakilan soru yeniden sorulmaz (listing_card)
        constraints["asked"] = sorted(set(constraints.get("asked") or []) | {c.id for c in card.components})[:60]
        constraints["shown"] = settle.shown(constraints, card.components)
        intent = {**intent, "constraints": constraints}
        # Secilen secenekler isin turune yazilir; sonraki kullanicilarin kartlarinda one cikar (options.py)
        await options.observe(conn, constraints, card.components, clean, prior)
        # Sorular isin turu ve isleminin sablonuna yazilir: ise yarayan one gecer, bos birakilan duser (templates.py)
        await templates.observe(conn, constraints, intent["kind"], card.components, clean)
        # Baska islerde de verilmis ayni cevaplar hafiza ONERISI olur; kullanici panelde onaylar (memory.py)
        await learn(conn, owner_id, intent["role_edge_id"], card.intent_id, constraints)
        r = await next_turn(conn, owner_id, role_edge_id, intent)
        return AnswerResult(card=r.card, reply=r.reply, screen=r.screen)

    if phase == "confirm":
        ok = ans.action == "confirm" and clean.get("ok", {}).get("value") is True
        if not ok:
            # Duzelt: model onceki cevaplari on-dolu olarak tek kartta yeniden sorar (Sozlesmeler 1.1)
            r = await next_turn(conn, owner_id, role_edge_id, intent, duzelt=True)
            return AnswerResult(card=r.card, reply=r.reply or "Peki, neyi değiştirmek istersiniz?")
        if actions.is_plan(constraints.get("route") or intent["kind"]):
            return await _start_plan(conn, owner_id, intent, constraints)
        if actions.is_record(constraints.get("route") or intent["kind"]):
            return await _finish_record(conn, owner_id, intent, constraints)
        from app import limits   # dongusel ice aktarmayi onler

        await fetch_type(conn, constraints.get("type"))
        if no := limits.no_quotes({**intent, "constraints": constraints}):
            # Bu meslekte teklif toplanmaz (107): kisi secimi ve yayin yok, is uyan sayfalari listeler
            constraints.pop("current_card_id", None)
            await _set_phase(conn, card.intent_id, "pick_providers", constraints, state="awaiting_user")
            return AnswerResult(card=None, reply=f"Özet tamam. {no['text']}")
        j = journey_for(constraints.get("route") or intent["kind"])
        nxt = core_cards.contact_pick_card(card.intent_id, card.role_scope, ttl, j)
        constraints["current_card_id"] = str(nxt.card_id)
        await _set_phase(conn, card.intent_id, "pick_providers", constraints, state="awaiting_user")
        await run_tool(ctx, "render_card", {"card": nxt})
        # Sonraki adim acikca soylenir: ana yol yayinlamak, rehberden kisi secmek istege bagli (cekirdek metni)
        side = "İlanını" if actions.is_listing(constraints.get("route") or intent["kind"]) else "Talebini"
        return AnswerResult(card=nxt, reply=f"Özet tamam. {side} platformda yayınlayabilirsin; ilgilenen ya da "
                                             "teklif veren olunca burada görürsün. İstersen rehberindeki tanıdıklarına da sorarız.")

    raise FlowError("bu aşamada kart cevabı beklenmiyor", 409)


async def _finish_record(conn: AsyncConnection, owner_id: UUID, intent: dict, constraints: dict) -> AnswerResult:
    """Belge akisi (061, 062, 064): ozet onaylaninca belgenin parcalari varsa (duzenleyen, alici, kalemler)
    once taslak gosterilir; kullanici doldurur ve keser (document_from_draft). Parcasiz belge hemen kesilir."""
    from app import documents
    from app.agent.jobs import job_title

    route = constraints.get("route") or intent["kind"]
    title = job_title(constraints, intent["goal_summary"])
    d: dict | None = None
    try:
        async with conn.transaction():
            d = await documents.draft(conn, owner_id, constraints, route, title)
    except (errors.UndefinedTable, errors.UndefinedFunction):
        d = None   # 064 kurulu degil: tarafsiz belge
    if d and d["parts"]:
        constraints.pop("current_card_id", None)
        await _set_phase(conn, intent["id"], "doc_draft", constraints, state="awaiting_user")
        return AnswerResult(card=None, reply="Son adım: bilgileri kontrol et, eksikleri yaz ve belgeyi kes.",
                            result={"draft": {**d, "intent_id": str(intent["id"])}})
    return await issue_record(conn, owner_id, intent, constraints)


async def issue_record(conn: AsyncConnection, owner_id: UUID, intent: dict, constraints: dict,
                       body=None) -> AnswerResult:
    """Belgeyi keser ve isi islemin ilk sonucuyla (or. 'Hazırlandı') kapatir. Kimseye bir sey gonderilmez;
    paylasmayi kullanici yapar. Yasal belge kesilmez. Belge tablosu kurulu degilse (062 oncesi) ozet metin."""
    from urllib.parse import quote

    from app import documents
    from app.agent import outcomes
    from app.agent.jobs import job_title
    from app.agent.plan import lines_of

    route = constraints.get("route") or intent["kind"]
    title = job_title(constraints, intent["goal_summary"])
    if not constraints.get("type") and body is not None and catalog.open_action(route):      # belgenin turu kestigi kalemden (141)
        t = next((t for i in body.items if (t := listing_card.item_type(route, i.name) or trade_for(i.name, route))), None)
        if t:
            constraints["type"] = t.key
    doc: dict | None = None
    try:
        async with conn.transaction():
            doc = await documents.issue(conn, owner_id, intent, constraints, route, title, body)
    except errors.UndefinedFunction:
        doc = None
    except documents.DocError as e:
        raise FlowError(str(e), e.status) from e
    if doc is None:
        lines = lines_of(constraints)
        text = "\n".join([title, *lines])[:900]
        doc = {"title": title, "lines": lines, "share_text": text}
    doc["wa"] = "https://wa.me/?text=" + quote(doc["share_text"] + (f"\n{doc['url']}" if doc.get("url") else ""))
    constraints.pop("current_card_id", None)
    if doc.get("id"):
        constraints["document_id"] = doc["id"]
    await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(constraints), intent["id"]))
    key = actions.close_outcome(route)
    result: dict | None = None
    if key and await outcomes.available(conn):
        try:
            result = await outcomes.close_intent(conn, owner_id, intent["id"], key)
        except outcomes.OutcomeError as e:
            raise FlowError(str(e), e.status) from e
    else:
        await conn.execute("UPDATE core.intents SET phase = 'done', state = 'closed' WHERE id = %s", (intent["id"],))
    reply = (f"{doc['title']} kesildi, numarası {doc['number']}. Yazdırabilir ya da bağlantısını paylaşabilirsin."
             if doc.get("number") else "Belgen hazır. Kopyalayıp ya da paylaşıp kullanabilirsin.")
    return AnswerResult(card=None, reply=reply,
                        result={**(result or {"outcome": key, "label": "Hazırlandı"}), "doc": doc})


async def _record_intent(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    cur = await conn.execute("SELECT * FROM core.intents WHERE id = %s AND owner_id = %s FOR UPDATE",
                             (intent_id, owner_id))
    intent = await cur.fetchone()
    if not intent:
        raise FlowError("iş bulunamadı", 404)
    if intent["phase"] != "doc_draft" or intent["state"] in ("closed", "cancelled", "failed", "expired"):
        raise FlowError("Bu işte kesilecek bir belge taslağı yok.", 409)
    return intent


async def document_draft(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    """Taslak asamasindaki isin belge taslagi (sayfa yenilenince yeniden gosterilir)."""
    from app import documents
    from app.agent.jobs import job_title

    intent = await _record_intent(conn, owner_id, intent_id)
    c = dict(intent["constraints"] or {})
    d = await documents.draft(conn, owner_id, c, c.get("route") or intent["kind"],
                              job_title(c, intent["goal_summary"]))
    return {**d, "intent_id": str(intent_id)}


async def document_from_draft(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body) -> AnswerResult:
    """Taslaktan belge kes: taraflar ve kalemler kullanicinin; hesap cekirdekte."""
    intent = await _record_intent(conn, owner_id, intent_id)
    return await issue_record(conn, owner_id, intent, dict(intent["constraints"] or {}), body)


async def _start_plan(conn: AsyncConnection, owner_id: UUID, intent: dict, constraints: dict) -> AnswerResult:
    """Planlama akisi: onaylanan ozetle katilimcilara katilim / oylama baglantisi hazirlanir (app/agent/plan.py).
    Kimseden teklif istenmez, ilan acilmaz; gondermeyi kullanici yapar, sonucu kendisi kesinlestirir."""
    from app.agent import plan
    from app.agent.jobs import job_title

    poll = await plan.start(conn, owner_id, intent, constraints, job_title(constraints, intent["goal_summary"]))
    reply = ("Katılım bağlantın hazır. Katılımcılara gönder; yanıtlar gelince sonucu kesinleştirirsin."
             if poll["url"] else "Planın hazır. Özetini katılımcılarla paylaşabilirsin.")
    return AnswerResult(card=None, reply=reply, result={"poll": poll})


async def _close_from_card(conn: AsyncConnection, owner_id: UUID, card: CardEnvelope, clean: dict,
                           action: str) -> AnswerResult:
    """Teklif secimi ya da 'ne oldu?' cevabi isi sonucla kapatir (030). Sonucu cekirdek yazar."""
    from app.agent import outcomes

    if not await outcomes.available(conn):
        raise FlowError("Sonuç kaydı henüz kurulmadı.", 409)
    pick = (clean.get("pick") or {}).get("value")
    try:
        if card.component("pick") is not None:
            if action != "confirm" or not pick:
                raise FlowError("Bir teklif seç.", 422)
            ack = (clean.get("ack") or {}).get("value") is True
            cur = await conn.execute("SELECT kind, constraints ->> 'route' AS route FROM core.intents WHERE id = %s",
                                     (card.intent_id,))
            it = await cur.fetchone() or {}
            if actions.after_steps(it.get("route") or it.get("kind")):
                # Eslesme sonrasi adimlar (035): secim isi kapatmaz; adimlar iki tarafin onayiyla ilerler.
                m = await outcomes.match_select(conn, owner_id, card.intent_id, pick, ack_unverified=ack)
                if m["state"].get("closed"):
                    return AnswerResult(card=None, reply=outcomes.done_text(m["result"]), result=m["result"])
                q = await outcomes.match_quote(conn, card.intent_id)
                return AnswerResult(card=None, reply=outcomes.match_text(m["state"], q),
                                    result={"match": m["state"], "quote": q, "link": m.get("link"), "wa": m.get("wa")})
            result = await outcomes.close_intent(
                conn, owner_id, card.intent_id, "quote_selected", quote_event_id=pick, ack_unverified=ack)
        else:
            key = (clean.get("outcome") or {}).get("value")
            if not key:
                raise FlowError("Bir sonuç seç.", 422)
            result = await outcomes.close_intent(conn, owner_id, card.intent_id, key)
    except outcomes.OutcomeError as e:
        raise FlowError(str(e), e.status) from e
    return AnswerResult(card=None, reply=outcomes.done_text(result), result=result)


async def outcome_card(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None,
                       intent_id: UUID) -> CardEnvelope:
    """'Bu is ne oldu?' karti: sozlukteki sonuclar; isin kendi kart akisini bozmaz."""
    from app.agent import outcomes

    intent = await load_intent(conn, intent_id)
    if not await outcomes.available(conn):
        raise FlowError("Sonuç kaydı henüz kurulmadı.", 409)
    cur = await conn.execute(
        "SELECT count(*) AS n FROM core.events WHERE owner_id = %s AND intent_id = %s AND kind = 'quote_submitted'",
        (owner_id, intent_id))
    has_quotes = (await cur.fetchone())["n"] > 0
    card = outcomes.outcome_card(intent_id, "personal", await outcomes.outcome_types(conn, intent["kind"]),
                                  has_quotes=has_quotes)
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent_id, actor="user")
    await run_tool(ctx, "render_card", {"card": card})
    await conn.execute(
        "UPDATE core.intents SET constraints = constraints || %s WHERE id = %s",
        (Jsonb({"outcome_card_id": str(card.card_id)}), intent["id"]))
    return card


async def _set_phase(conn: AsyncConnection, intent_id: UUID, phase: str, constraints: dict, *, state: str) -> None:
    await conn.execute(
        "UPDATE core.intents SET phase = %s, state = %s, constraints = %s WHERE id = %s",
        (phase, state, Jsonb(constraints), intent_id),
    )


async def pick_providers(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, *,
                         intent_id: UUID, contacts: list[dict], verified: bool,
                         places: list[UUID] | None = None) -> list[dict]:
    """Secilen kisiler (rehber) ve yerel isletmeler (acik veri) icin teklif istegi + magic link +
    wa.me baglantisi uretir. Sabit hatli isletmeye wa.me olmaz: arama ve kopyalanacak baglanti doner.
    Gonderim YAPILMAZ: kullanici dugmeye kendisi basar (L3, kullanici eylemi)."""
    intent = await load_intent(conn, intent_id)
    if intent["phase"] not in ("pick_providers", "awaiting_quotes"):
        raise FlowError("önce özeti onaylayın", 409)
    from app import limits

    await fetch_type(conn, (intent["constraints"] or {}).get("type"))
    if no := limits.no_quotes(intent):
        raise FlowError(no["text"], 409)

    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent_id,
                      verified=verified, actor="user", max_steps=16)
    cons = intent["constraints"] or {}
    j = journey_for(cons.get("route") or intent["kind"])
    answers = cons.get("answers", [])
    share = [{"label": a["label"][:80], "value": a["value"][:200]} for a in answers if a.get("shared")]
    text = shared_text(answers, intent["goal_summary"])

    from app.places import ask as ask_place

    try:
        picked = []
        if contacts:
            picked += await run_tool(ctx, "contact_pick", {"contacts": contacts, "purpose": j.pick_purpose})
        if places:
            picked += await run_tool(ctx, "place_pick", {"place_node_ids": places, "purpose": j.pick_purpose})
        if not picked:
            raise FlowError("en az bir kişi seçin", 422)
        req_id = await run_tool(ctx, "create_quote_request", {"share_fields": share})
        out = []
        for p in picked:
            want = "; ".join(ask_place.lines(ask_place.saved(cons, p.get("place_id"))))      # yalniz bu isletmeden istenen (13.18 g)
            link = await run_tool(ctx, "generate_magic_link", {
                "provider_node_id": p["node_id"], "quote_request_id": req_id, "shared_text": text, "route": j.key,
                **({"want": want} if want else {})})
            if p.get("mobile", True):
                wa = await run_tool(ctx, "build_wa_link", {"phone_e164": p["phone_e164"], "name": p["name"],
                                                          "link": link, "route": j.key})
                out.append({"provider_node_id": str(p["node_id"]), "name": p["name"], "wa_link": wa})
            else:
                out.append({"provider_node_id": str(p["node_id"]), "name": p["name"],
                            "tel": "tel:" + p["phone_e164"], "link": link})
    except ToolDenied as e:
        raise FlowError(str(e), 403) from e
    except ValueError as e:
        raise FlowError(str(e), 422) from e

    await conn.execute(
        "UPDATE core.intents SET phase = 'awaiting_quotes', state = 'awaiting_external' WHERE id = %s",
        (intent_id,),
    )
    return out


async def quotes_card(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent_id: UUID) -> CardEnvelope:
    cur = await conn.execute("SELECT id FROM core.intents WHERE id = %s", (intent_id,))
    if not await cur.fetchone():
        raise FlowError("niyet bulunamadı", 404)
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent_id, actor="user")
    quotes = await run_tool(ctx, "read_quotes", {})
    card = await run_tool(ctx, "compare_quotes", {"quotes": quotes})
    await run_tool(ctx, "render_card", {"card": card})
    if quotes:  # secim bu karttan yapilir (030): en son kurulan karsilastirma karti gecerlidir
        await conn.execute(
            """UPDATE core.intents SET constraints = constraints || %s
                WHERE id = %s AND state NOT IN ('closed','failed','expired','cancelled')""",
            (Jsonb({"quotes_card_id": str(card.card_id)}), intent_id))
    return card
