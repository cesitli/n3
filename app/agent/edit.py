"""Onaylanmis (yayindaki) isin bilgilerini duzenleme.

Kullanici ozeti onaylayip isi yayinladiktan sonra verdigi cevaplari degistirebilir: ayni sorular, verdigi
cevaplar secili olarak yeniden gosterilir; kaydedince is, yayindaki kayit ve henuz acilmamis teklif baglantilari
guncellenir. Is geri sarmaz: asamasi, gelen teklifler, baglantinin adresi, yayin suresi ve odenen ucret aynen kalir.

Kural butun tur ve islemler icin birdir: sorular isin kendi cevaplarindan gelir, burada tur ya da islem adi yazmaz.
Modele gidilmez.
"""
from __future__ import annotations

import copy
from datetime import timedelta
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter, ValidationError

from app import actions
from app.agent import match, settle
from app.agent.flow import AnswerResult, FlowError, answer_row, load_intent, shared_text
from app.cards import core_cards
from app.cards.schema import (
    CORE_ONLY,
    DISPLAY_ONLY,
    MAX_QUESTIONS,
    MAX_TEXT_FIELDS,
    CardAnswer,
    CardEnvelope,
    Component,
)
from app.cards.validate import AnswerInvalid, validate_answers
from app.config import get_settings
from app.places.tr import fold
from app.tools.registry import ToolContext, run_tool

SAVE = "save_edit"          # kartin dugme kimligi; sohbet akisi duzenleme kartini bundan tanir (timeline.py)
OWN = "kendi_cevabin"       # "Diğer" ile yazilmis cevap, kendi secenegi olarak gosterilir
_FIXED = DISPLAY_ONLY | CORE_ONLY | {"photo_upload"}
_COMP = TypeAdapter(Component)
_ANY_CARD = UUID(int=0)


def editable(kind: str, phase: str, constraints: dict) -> bool:
    """Bu isin bilgileri simdi degistirilebilir mi (ozet onaylandi, is henuz birine verilmedi)."""
    return phase in match.OPEN_PHASES and not actions.is_setup(kind) and bool(constraints.get("answers"))


async def _asked(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict[str, dict]:
    """Sorunun kendisi cevapla saklanmadan once acilmis islerde: isin kartlarindan, en son sorulan hali."""
    cur = await conn.execute(
        """SELECT c.v AS comp FROM core.events e, jsonb_array_elements(e.payload -> 'components') WITH ORDINALITY c(v, n)
            WHERE e.owner_id = %s AND e.intent_id = %s AND e.kind = 'card_rendered'
            ORDER BY e.created_at, e.id, c.n""", (owner_id, intent_id))
    return {r["comp"]["id"]: r["comp"] for r in await cur.fetchall()}


def _fits(comp, value) -> bool:
    """Deger bu soruda secili gelebilir mi: cevabin gectigi denetimden gecer."""
    try:
        card = _card(_ANY_CARD, "personal", [comp], {comp.id: value}, more=False)
        validate_answers(card, CardAnswer(card_id=card.card_id, answers={comp.id: {"value": copy.deepcopy(value)}}))
    except (AnswerInvalid, ValidationError, ValueError, TypeError, KeyError):
        return False
    return True


def question(answer: dict, asked: dict[str, dict], kind: str | None):
    """(bilesen, on-dolgu | None) ya da soru duzenlenemiyorsa None. Isin yolunu belirleyen soru duzenlenmez: yol
    degisirse is baska bir istir."""
    raw = answer.get("comp") or asked.get(answer["id"])
    if not raw or answer.get("decides"):
        return None
    try:
        comp = _COMP.validate_python(raw)
    except ValidationError:
        return None
    if comp.type in _FIXED or getattr(comp, "decides", False) or settle._route_known(comp, kind):
        return None
    value = answer.get("raw")
    if value is not None:
        return comp, (value if _fits(comp, value) else None)
    own = str(answer.get("value") or "").removeprefix("Diğer: ").strip()
    if comp.type == "single_select" and answer.get("free_text") and own not in ("", "-"):
        # Kullanicinin kendi yazdigi cevap da secili gelsin
        try:
            comp = _COMP.validate_python({**raw, "options": [*raw["options"], {"id": OWN, "label": own}]})
            return comp, OWN
        except ValidationError:
            pass    # uzun metin ya da secenek siniri: soru secimsiz gelir, cevap degismeden durur
    return comp, None


def _page(rows: list[tuple]) -> list[tuple]:
    """Bir karta sigan ilk sorular (Sozlesmeler 1.3, 1.5); kalani sonraki kartta."""
    out, texts = [], 0
    for comp, pre in rows:
        texts += comp.type == "text"
        if len(out) == MAX_QUESTIONS or texts > MAX_TEXT_FIELDS:
            break
        out.append((comp, pre))
    return out


def _card(intent_id: UUID, role_scope: str, comps: list, prefill: dict, *, more: bool) -> CardEnvelope:
    ttl = timedelta(hours=get_settings().card_ttl_hours)
    acts = [{"id": SAVE, "kind": "submit", "label": "Kaydet ve devam et" if more else "Kaydet"}]
    if more:
        acts.append({"id": "skip", "kind": "skip", "label": "Kalan sorulara geç"})
    return core_cards._env(
        intent_id, "requester", role_scope, ttl, title="Bilgilerini düzenle",
        subtitle="Değiştirmek istediğini düzelt, gerisini olduğu gibi bırak.",
        components=[c.model_dump(mode="json", by_alias=True, exclude_none=True) for c in comps],
        prefill=prefill, actions=acts)


async def _next(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent: dict, constraints: dict,
                ids: list[str] | None, scope: str, changed: list[str]) -> CardEnvelope | None:
    """Kalan sorulardan bir kart; isin kendi bekleyen kartina dokunmaz. ids None: butun cevaplar."""
    kind = constraints.get("route") or intent["kind"]
    answers = [a for a in constraints.get("answers") or [] if ids is None or a["id"] in ids]
    asked = {} if all(a.get("comp") for a in answers) else await _asked(conn, owner_id, intent["id"])
    rows = [q for a in answers if (q := question(a, asked, kind))]
    page = _page(rows)
    if not page:
        return None
    rest = [c.id for c, _ in rows[len(page):]]
    card = _card(intent["id"], scope, [c for c, _ in page], {c.id: v for c, v in page if v is not None}, more=bool(rest))
    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=role_edge_id, intent_id=intent["id"], actor="user")
    await run_tool(ctx, "render_card", {"card": card})
    constraints["edit"] = {"card_id": str(card.card_id), "rest": rest, "changed": changed}
    return card


async def start(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent_id: UUID,
                scope: str = "personal") -> CardEnvelope:
    intent = await load_intent(conn, intent_id)
    constraints = dict(intent["constraints"] or {})
    _open(intent, constraints)
    card = await _next(conn, owner_id, role_edge_id, intent, constraints, None, scope, [])
    if card is None:
        raise FlowError("Bu işte düzenlenecek bir cevap yok.", 409)
    await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(constraints), intent_id))
    return card


def _open(intent: dict, constraints: dict) -> None:
    if intent["phase"] == "fulfil":
        raise FlowError("Bu işte bir teklifle ilerliyorsun; bilgiler artık değişmez.", 409)
    if not editable(intent["kind"], intent["phase"], constraints):
        raise FlowError("Bu işin bilgileri şu an düzenlenemez.", 409)


def apply(answers: list[dict], card: CardEnvelope, clean: dict) -> tuple[list[dict], list[dict]]:
    """(yeni cevaplar, degisenler). Degismeyen cevap oldugu gibi kalir; temizlenen cevap silinir."""
    out, changed = [], []
    for a in answers:
        comp, new = card.component(a["id"]), clean.get(a["id"])
        pre = card.prefill.get(a["id"])
        if comp is None or (new is None and pre is None):
            out.append(a)
            continue
        if new is None:
            changed.append({"label": a["label"], "id": a["id"], "old": a["value"], "hidden": False})
            continue
        row = answer_row(comp, new)
        if row["value"] == a["value"] or (new["state"] == "answered" and new["value"] == pre):
            out.append(a)
            continue
        if comp.type == "single_select" and (own := next((o for o in comp.options if o.id == OWN), None)):
            row["comp"]["options"] = [o for o in row["comp"]["options"] if o["id"] != own.id]
        out.append(row)
        changed.append({"label": row["label"], "id": a["id"], "old": a["value"],
                        "hidden": bool(a.get("shared") and not row["shared"] and new["state"] == "other")})
    return out, changed


def _forget(constraints: dict, changed: list[dict]) -> None:
    """Modelin cumleden cikardigi eski bilgi, degisen cevapla celismesin."""
    keys = {x["id"] for x in changed} | {fold(x["label"]) for x in changed}
    old = {fold(str(x["old"])) for x in changed}
    constraints["facts"] = {k: v for k, v in (constraints.get("facts") or {}).items()
                            if k not in keys and fold(k.replace("_", " ")) not in keys and fold(str(v)) not in old}


def _name(x: dict) -> str:
    return x["label"].rstrip("? ")   # cumle icinde gecer


async def save(conn: AsyncConnection, owner_id: UUID, role_edge_id: UUID | None, intent: dict, card: CardEnvelope,
               clean: dict, action: str) -> AnswerResult:
    """Duzenleme kartinin cevabi (flow.answer_card denetledi)."""
    constraints = dict(intent["constraints"] or {})
    _open(intent, constraints)
    state = constraints.pop("edit")
    names, hidden = list(state.get("changed") or []), []
    listed, changed = False, []
    if action == "submit":
        answers, changed = apply(constraints["answers"], card, clean)
        names += [n for x in changed if (n := _name(x)) not in names]
        hidden = [_name(x) for x in changed if x["hidden"]]
    if changed:
        constraints["answers"] = answers
        _forget(constraints, changed)
        if any(getattr(card.component(x["id"]), "type", None) == "location" for x in changed):
            constraints.pop("place", None)   # yer yeniden secildi: onceki arama yeri gecersiz
    nxt = await _next(conn, owner_id, role_edge_id, intent, constraints, state["rest"], card.role_scope, names) \
        if state.get("rest") else None
    await conn.execute("UPDATE core.intents SET constraints = %s WHERE id = %s", (Jsonb(constraints), intent["id"]))
    if changed:
        listed = await match.refresh_listing(conn, owner_id, intent["id"])
        await _refresh_links(conn, owner_id, intent, constraints["answers"])
    reply = None
    if nxt is None or changed:
        reply = await _reply(conn, owner_id, intent, constraints, names, hidden, listed)
        await conn.execute(
            """INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
               VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""",
            (owner_id, intent["id"], Jsonb({"text": reply})))
    return AnswerResult(card=nxt, reply=reply, result={"edited": bool(names), "listed": listed})


async def _refresh_links(conn: AsyncConnection, owner_id: UUID, intent: dict, answers: list[dict]) -> None:
    """Gonderilmis ama henuz cevaplanmamis teklif baglantisini acan kisi guncel bilgiyi gorur."""
    await conn.execute(
        """UPDATE core.auth_tokens t
              SET meta = jsonb_set(t.meta, '{card,components}',
                    (SELECT jsonb_agg(CASE WHEN c.v ->> 'id' = 'job' THEN c.v || jsonb_build_object('text', left(coalesce(nullif(t.meta ->> 'want', '') || '; ', '') || %s::text, 280))
                                           ELSE c.v END ORDER BY c.n)
                       FROM jsonb_array_elements(t.meta #> '{card,components}') WITH ORDINALITY c(v, n)))
            WHERE t.owner_id = %s AND t.intent_id = %s AND t.token_type = 'magic_link' AND t.used_at IS NULL
              AND t.revoked_at IS NULL AND t.expires_at > now()
              AND jsonb_typeof(t.meta #> '{card,components}') = 'array'""",
        (shared_text(answers, intent["goal_summary"]), owner_id, intent["id"]))


async def _reply(conn: AsyncConnection, owner_id: UUID, intent: dict, constraints: dict, names: list[str],
                 hidden: list[str], listed: bool) -> str:
    if not names:
        return "Bir şey değiştirmedin; bilgilerin olduğu gibi duruyor."
    side = "ilanın da" if actions.is_listing(constraints.get("route") or intent["kind"]) else "talebin de"
    out = [f"Kaydettim: {', '.join(names)}." + (f" Yayındaki {side} güncellendi." if listed else "")]
    if hidden:
        out.append(f"Kendi yazdığın cevap ({', '.join(hidden)}) yalnız sende kalır, karşı tarafa gösterilmez.")
    cur = await conn.execute(
        "SELECT count(*) AS n FROM core.events WHERE owner_id = %s AND intent_id = %s AND kind = 'quote_submitted'",
        (owner_id, intent["id"]))
    if n := (await cur.fetchone())["n"]:
        out.append(f"Daha önce gelen {n} teklif eski bilgilere göre verildi; seçmeden önce teyit et.")
    return " ".join(out)
