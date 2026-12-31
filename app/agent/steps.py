"""Adimli is (137): hicbir kaliba uymayan is de bastan sona yurur.

Ihtiyac anlasilir, is adimlara bolunur, sistem kendi yapabildigi adimi yapar, kisinin ve baskalarinin adimlarini takip eder, bir yol
tikaninca adimlari yeniler, sonunda "ihtiyacin karsilandi mi?" diye sorar. Ilan, teklif, randevu, belge burada birer adimdir: adim o
isi baslatir (child_id), o is bitince adim da biter.

Model adimlari onerir ve yazar; cekirdek denetler: sahiplik, sira, bitmis adimin degismezligi, gercekte olmayan yola giden adim, okunmamis
kanun maddesi, uydurulmus tutar. Isi kapatmak kisinin sozudur. Sistemin yapamadigi kisim eksik olarak yazilir (gaps.py).
"""
from __future__ import annotations

import json
import logging

from datetime import date, datetime
from typing import Annotated, Any
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app import actions, gaps, law, licenses
from app.agent import prompts
from app.agent.flow import FlowError, load_intent
from app.llm.client import call_json
from app.llm.redact import redact
from app.llm.transfer import may_send

log = logging.getLogger("n3.steps")

PHASE = "steps"
WHO = {"sistem": "system", "kisi": "me", "baskasi": "other"}
_SAID = {v: k for k, v in WHO.items()}
_OVER = ("closed", "failed", "expired", "cancelled")
MAX_OPEN, MAX_ALL, MAX_RESULT = 10, 60, 8000
STEP_TOKENS, STEP_TIMEOUT = 6000, 90.0
SOURCES = ("kanun", "arama", "platform", "sayfa", "satis", "kayitlarim")
PAGE_OPEN = "Sayfanı hazırla"
LICENSE, LICENSE_OPEN = "license", "Belgemi kontrol ettir"      # ayri is acmaz: belge kartini acar, belge onaylaninca adim biter (138)
CLOSED = "“{}” işini kapattım. Yeniden istersen aynı cümleyi yazman yeter."
ASK_CLOSE = "“{}” işini kapatayım mı? Şimdiye kadar yapılanlar kaydında durur ama iş yeniden açılmaz."
NO_MODEL = "Adımları şu an çıkaramadım. Biraz sonra yeniden deneyebilirsin."


def ways() -> list[str]:
    """Bir adimin baslatabilecegi isler: talep yollari ve sayfa kurmak (adimli isin kendisi haric)."""
    from app.agent.booking import KIND

    return [*dict.fromkeys([*(k for k in actions.routes() if not actions.is_steps(k)), KIND])]


def _text(v: object, n: int) -> str | None:
    t = " ".join(str(v or "").split())
    return (t if len(t) <= n else t[: n - 1].rsplit(" ", 1)[0] + "…") or None


class StepIn(BaseModel):
    """Modelin onerdigi adim. no: var olan adimin numarasi (degisirse guncellenir, yoksa yeni adim)."""
    model_config = ConfigDict(extra="ignore")
    no: int | None = None
    ne: Annotated[str, Field(min_length=2, max_length=160)]
    nasil: Annotated[str, Field(max_length=600)] | None = None
    kim: str = "kisi"
    kime: Annotated[str, Field(max_length=80)] | None = None
    yol: str | None = None
    cumle: Annotated[str, Field(max_length=200)] | None = None
    oku: list[dict] = []
    once: list[int] = []
    son_gun: date | None = None

    @field_validator("ne", "nasil", "kime", "cumle", mode="before")
    @classmethod
    def _short(cls, v: object, info: Any) -> str | None:
        return _text(v, {"ne": 160, "nasil": 600, "kime": 80, "cumle": 200}[info.field_name])

    @field_validator("son_gun", mode="before")
    @classmethod
    def _day(cls, v: object) -> date | None:
        try:
            return date.fromisoformat(str(v)[:10]) if v else None
        except ValueError:
            return None

    @field_validator("oku", mode="before")
    @classmethod
    def _reads(cls, v: object) -> list[dict]:
        return [x for x in v if isinstance(x, dict) and x.get("kaynak") in SOURCES][:3] if isinstance(v, list) else []

    @field_validator("once", mode="before")
    @classmethod
    def _needs(cls, v: object) -> list[int]:
        return [x for x in v if type(x) is int][:20] if isinstance(v, list) else []


class PlanOut(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reply: Annotated[str, Field(max_length=900)] = ""
    hedef: Annotated[str, Field(max_length=200)] | None = None
    adimlar: list[StepIn] | None = None
    bitti: list[int] = []
    yapilamadi: list[int] = []
    baska: bool = False
    vazgec: bool = False      # kisi isin tamamini birakiyor: kapatmak cekirdegin isidir, reply kullanilmaz
    baslik: Annotated[str, Field(max_length=60)] | None = None      # is baska bir seye donustuyse yeni adi
    yasak: Annotated[str, Field(max_length=900)] | None = None
    eksik: list[str] = []

    @field_validator("baslik", mode="before")
    @classmethod
    def _name(cls, v: object) -> str | None:
        return _text(v, 60)

    @field_validator("reply", "hedef", "yasak", mode="before")
    @classmethod
    def _cut(cls, v: object, info: Any) -> str | None:
        t = str(v or "").strip()
        return t[:900 if info.field_name != "hedef" else 200] or (None if info.field_name != "reply" else "")

    @field_validator("adimlar", mode="before")
    @classmethod
    def _each(cls, v: object) -> list | None:
        """Bozuk bir adim oburlerini dusurmez."""
        if not isinstance(v, list):
            return None
        out = []
        for x in v:
            try:
                out.append(StepIn.model_validate(x))
            except ValidationError:
                continue
        return out

    @field_validator("bitti", "yapilamadi", mode="before")
    @classmethod
    def _ints(cls, v: object) -> list[int]:
        return [x for x in v if type(x) is int] if isinstance(v, list) else []

    @field_validator("eksik", mode="before")
    @classmethod
    def _names(cls, v: object) -> list[str]:
        return [t for x in v if (t := _text(x, 100))][:3] if isinstance(v, list) else []


# ---------------------------------------------------------------------------
# Kayit
# ---------------------------------------------------------------------------
async def rows(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> list[dict]:
    """Isin adimlari, baslattigi isin son haliyle. O is iyi bittiyse (sayfaysa yayina ciktiysa) adim biter, birakildiysa adim yeniden acilir."""
    from app.agent.booking import PHASE_LIVE

    cur = await conn.execute(
        """SELECT s.*, c.state AS child_state, c.phase AS child_phase, c.result AS child_result, c.constraints ->> 'title' AS child_title, c.goal_summary AS child_goal
             FROM core.job_steps s LEFT JOIN core.intents c ON c.id = s.child_id AND c.owner_id = s.owner_id
            WHERE s.owner_id = %s AND s.intent_id = %s AND s.state <> 'dropped' ORDER BY s.pos, s.id""", (owner_id, intent_id))
    out = list(await cur.fetchall())
    if any(r["route"] == LICENSE and r["state"] == "todo" for r in out) and (at := await licenses.checked_at(conn, owner_id)):
        for r in out:
            if r["route"] == LICENSE and r["state"] == "todo" and at > r["created_at"]:
                r |= {"state": "done", "result": "Belgen onaylandı", "done_by": "other", "done_at": datetime.now().astimezone()}
                await conn.execute("UPDATE core.job_steps SET state = 'done', result = %s, done_by = 'other', done_at = now() WHERE id = %s", (r["result"], r["id"]))
    for r in out:
        live = r["child_phase"] == PHASE_LIVE and r["child_state"] not in _OVER      # sayfa kapanmaz, yayina cikinca adimi biter
        if r["state"] != "todo" or not live and r["child_state"] not in _OVER:
            continue
        if live or r["child_state"] == "closed":
            said = "Sayfan yayında" if live else (r["child_result"] or {}).get("label") or "Sonuçlandı"
            r |= {"state": "done", "result": said, "done_by": "other", "done_at": datetime.now().astimezone()}
            await conn.execute("UPDATE core.job_steps SET state = 'done', result = %s, done_by = 'other', done_at = now() WHERE id = %s", (said, r["id"]))
        else:
            r |= {"child_id": None, "child_state": None}
            await conn.execute("UPDATE core.job_steps SET child_id = NULL WHERE id = %s", (r["id"],))
    return out


def ready(r: dict, all_: list[dict]) -> bool:
    """Adimin sirasi geldi mi: bekledigi adimlar bitmis (ya da listeden cikmis)."""
    open_ = {x["id"] for x in all_ if x["state"] == "todo"}
    return r["state"] == "todo" and not open_.intersection(r["needs"])


def _status(rs: list[dict]) -> str:
    if not rs:
        return "Adımları çıkarıyorum."
    left = [r for r in rs if r["state"] == "todo"]
    if not left:
        return "Bütün adımlar bitti. İhtiyacın karşılandı mı?" if rs[-1]["state"] == "done" else "Bir adım olmadı. Başka bir yol bulalım."
    now = next((r for r in left if ready(r, rs)), left[0])
    return {"system": "Şimdi bende: ", "me": "Sırada senin adımın: ", "other": "Beklenen: "}[now["who"]] + now["what"]


async def note_status(conn: AsyncConnection, intent_id: UUID, rs: list[dict], constraints: dict) -> None:
    """Is listesinde gorunen kisa durum: her satir icin adimlar yeniden okunmasin."""
    done = sum(r["state"] == "done" for r in rs)
    mine = any(ready(r, rs) and r["who"] != "system" for r in rs) or bool(rs) and not any(r["state"] == "todo" for r in rs)
    s = {"n": len(rs), "done": done, "say": _status(rs)[:200], "you": mine, "path": [[r["what"][:90], r["state"]] for r in rs][:20], **({"goal": g} if (g := (constraints.get("steps") or {}).get("goal")) else {})}
    if s != constraints.get("steps"):
        constraints["steps"] = s
        await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s", (Jsonb({"steps": s}), intent_id))


def plan_of(c: dict) -> list[dict]:
    """Is kartindaki ilerleme (jobs.plan_steps bicimi): adimlarin adi ve hali; olmayan adim yolda gorunmez."""
    path = [x for x in (c.get("steps") or {}).get("path") or [] if x[1] != "failed"]
    now = next((n for n, x in enumerate(path) if x[1] == "todo"), None)
    return [{"label": what, "status": "done" if state == "done" else "now" if n == now else "next"} for n, (what, state) in enumerate(path)]


async def _job(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    j = await load_intent(conn, intent_id)
    if j["owner_id"] != owner_id or j["phase"] != PHASE:
        raise FlowError("Bu iş adım adım yürüyen bir iş değil.", 409)
    return j


async def view(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, *, reply: str | None = None) -> dict:
    from app.agent.jobs import job_title

    j = await _job(conn, owner_id, intent_id)
    c = dict(j["constraints"] or {})
    rs = await rows(conn, owner_id, intent_id)
    await note_status(conn, intent_id, rs, c)
    names = {r["id"]: r["what"] for r in rs}
    over = {r["id"] for r in rs if r["state"] == "done"}
    items = []
    for r in rs:
        go = ready(r, rs)
        route = actions.get(r["route"])
        ops: list[dict] = []
        if r["state"] == "todo" and r["who"] == "system":
            ops = [{"id": "run", "label": "Hazırla"}] if go else []
        elif r["state"] == "todo" and r["route"] == LICENSE:
            ops = [{"id": "license", "label": LICENSE_OPEN, "primary": True}, {"id": "done", "label": "Yaptım"}] if go else []
        elif r["state"] == "todo" and route and not r["child_id"]:
            ops = [{"id": "start", "label": PAGE_OPEN if actions.is_setup(r["route"]) else route.label, "primary": True}, {"id": "done", "label": "Kendim hallettim"}] if go else []
        elif r["state"] == "todo":
            ops = [{"id": "done", "label": "Oldu" if r["who"] == "other" else "Yaptım", "primary": True}, {"id": "failed", "label": "Olmadı" if r["who"] == "other" else "Yapamadım"}] if go else []
        elif r["state"] == "done" and r["who"] == "system":
            ops = [{"id": "redo", "label": "Yeniden yaz"}]
        elif r["state"] == "done" and not r["child_id"]:
            ops = [{"id": "undo", "label": "Geri al"}]
        items.append({"id": str(r["id"]), "what": r["what"], "how": r["how"], "who": r["who"], "by": r["by_name"], "state": r["state"], "ready": go,
                      "due": r["due"].isoformat() if r["due"] else None, "result": r["result"], "links": r["links"],
                      "waits": [names[x] for x in r["needs"] if x in names and x not in over] if r["state"] == "todo" and not go else [],
                      "done_at": r["done_at"].isoformat() if r["done_at"] else None, "ops": ops,
                      **({"trade": licenses.named_in(job_title(c, j["goal_summary"]))} if r["route"] == LICENSE else {}),
                      "child": {"intent_id": str(r["child_id"]), "title": r["child_title"] or r["child_goal"]} if r["child_id"] else None})
    left = [x for x in items if x["state"] == "todo"]
    return {"intent_id": str(intent_id), "title": job_title(c, j["goal_summary"]), "goal": (c.get("steps") or {}).get("goal"), "status": _status(rs), "items": items,
            "run": next((x["id"] for x in left if x["ready"] and x["who"] == "system"), None), "planned": bool(items),
            "done": bool(items) and not left, **({"reply": reply} if reply else {})}


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
def _job_data(j: dict, rs: list[dict]) -> dict:
    from app.agent.jobs import job_title

    c = j["constraints"] or {}
    no = {r["id"]: n for n, r in enumerate(rs, 1)}
    return {"bugun": date.today().isoformat(), "is": job_title(c, j["goal_summary"]), "ilk_cumle": c.get("first_message"), "ihtiyac": (c.get("matrix") or {}).get("need"),
            "kisinin_soyledikleri": [*(c.get("said") or [])][-12:],
            "cevaplar": [{"soru": a["label"], "cevap": a["value"]} for a in c.get("answers") or [] if a.get("value")],
            "hedef": (c.get("steps") or {}).get("goal"),
            "adimlar": [{"no": no[r["id"]], "ne": r["what"], "kim": _SAID[r["who"]], **({"kime": r["by_name"]} if r["by_name"] else {}),
                         "durum": {"todo": "bekliyor", "done": "bitti", "failed": "yapilamadi"}[r["state"]], **({"baslatildi": True} if r["child_id"] and r["state"] == "todo" else {}),
                         **({"sonuc": r["result"][:700]} if r["result"] else {}), "once": [no[x] for x in r["needs"] if x in no]} for r in rs]}


async def _ask_plan(conn: AsyncConnection, owner_id: UUID, j: dict, rs: list[dict], message: str | None = None) -> PlanOut | None:
    from app.agent.memory import recall
    from app.agent.roles import model_safe_role_labels

    data = {**_job_data(j, rs), "yeni_mesaj": message, "hatirlananlar": await recall(conn, owner_id, j.get("role_edge_id")),
            "roller": await model_safe_role_labels(conn, owner_id)}
    user, err = json.dumps(data, ensure_ascii=False), None
    for attempt in range(2):
        raw, err = await call_json(conn, owner_id=owner_id, intent_id=j["id"], purpose="steps_plan", prompt_version=prompts.STEPS_VERSION, system=prompts.steps_system(),
                                   user=user if attempt == 0 else f"{user}\n\nOnceki cikti gecersizdi, duzelt: {err}", max_tokens=STEP_TOKENS, timeout_s=STEP_TIMEOUT)
        if raw is None:
            continue
        try:
            out = PlanOut.model_validate(raw)
        except ValidationError as e:
            err = str(e.errors()[:3])[:600]
            continue
        if message is None and not out.adimlar and not out.yasak:
            err = "adimlar bos olamaz"
            continue
        return out
    log.warning("adimlar cikarilamadi: %s", err)
    return None


async def _save(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, rs: list[dict], new: list[StepIn]) -> None:
    """Onerilen liste kayitla birlestirilir: bitmis ve baslatilmis adim degismez, olmayan adim izi kalsin diye durur, listeden cikan
    bekleyen adim duser. "no" var olan adimin numarasidir; yeni adim yeni numarayla gelir, "once" bu numaralara bakar."""
    from app.agent.booking import KIND, asks_page

    old = {n: r for n, r in enumerate(rs, 1)}
    fixed = {n for n, r in old.items() if r["state"] == "done" or r["child_id"]}
    routes = set(ways())
    listed = {x.no for x in new}
    ids: dict[int, UUID] = {n: r["id"] for n, r in old.items()}
    at: dict[UUID, int] = {}
    for n, r in old.items():      # modelin atladigi bitmis ya da olmamis adim basta kalir
        if n not in listed and (n in fixed or r["state"] == "failed"):
            at[r["id"]] = len(at) + 1
    wants: list[tuple[UUID, StepIn]] = []
    for x in new:
        if x.no in ids and ids[x.no] in at or len(at) >= MAX_ALL:
            continue
        if x.no in fixed:
            at[ids[x.no]] = len(at) + 1
            continue
        if len(wants) == MAX_OPEN:
            continue
        who = WHO.get(x.kim, "me")
        # Kisinin kendi adimi yalniz sayfa kurmayi baslatir; oburleri (usta, ilan, randevu) baskasini bulmaktir
        route = x.yol if x.yol in routes and (who == "other" or who == "me" and actions.is_setup(x.yol)) or x.yol == LICENSE and who == "me" else None
        if route is None and who == "me" and asks_page(x.ne):      # model yolu yazmayi atladi: adimin adi acikca sayfa istiyor
            route = KIND
        vals = (x.ne, x.nasil, who, x.kime if who == "other" else None, route, x.cumle if route else None, Jsonb(x.oku if who == "system" else []), x.son_gun)
        if x.no in old:
            sid = ids[x.no]
            await conn.execute("""UPDATE core.job_steps SET what = %s, how = %s, who = %s, by_name = %s, route = %s, say = %s, reads = %s,
                                         due = coalesce(%s, due), state = 'todo' WHERE id = %s""", (*vals, sid))
        else:
            cur = await conn.execute("""INSERT INTO core.job_steps (what, how, who, by_name, route, say, reads, due, pos, owner_id, intent_id)
                                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", (*vals, len(at) + 1, owner_id, intent_id))
            sid = (await cur.fetchone())["id"]
            if x.no is not None:
                ids[x.no] = sid
        at[sid] = len(at) + 1
        wants.append((sid, x))
    for sid, pos in at.items():
        await conn.execute("UPDATE core.job_steps SET pos = %s WHERE id = %s AND pos <> %s", (pos, sid, pos))
    for sid, x in wants:         # yalniz kendinden once gelen adim beklenir: dongu olmaz
        need = [ids[n] for n in dict.fromkeys(x.once) if n in ids and at.get(ids[n], MAX_ALL + 1) < at[sid]]
        await conn.execute("UPDATE core.job_steps SET needs = %s WHERE id = %s", (need, sid))
    if gone := [r["id"] for r in rs if r["id"] not in at]:
        await conn.execute("UPDATE core.job_steps SET state = 'dropped' WHERE id = ANY(%s)", (gone,))


async def _apply(conn: AsyncConnection, owner_id: UUID, j: dict, rs: list[dict], out: PlanOut) -> None:
    if out.adimlar:
        await _save(conn, owner_id, j["id"], rs, out.adimlar)
    c = dict(j["constraints"] or {})
    if out.hedef and out.hedef != (c.get("steps") or {}).get("goal"):
        c["steps"] = {**(c.get("steps") or {}), "goal": out.hedef}
        await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s", (Jsonb({"steps": c["steps"]}), j["id"]))
    if out.baslik:      # is baska bir seye donustu: listede ve ustte eski adiyla kalmaz
        await conn.execute("UPDATE core.intents SET goal_summary = %s, constraints = constraints || %s WHERE id = %s",
                           (out.baslik, Jsonb({"title": out.baslik}), j["id"]))
    for x in out.eksik:      # sistemin bugun kendisi yapamadigi kisim: gelistirme listesine
        await gaps.note(conn, owner_id, j["id"], "cannot", x, sensitive=bool(c.get("sensitive_flag")))


async def _reply(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str) -> None:
    await conn.execute("""INSERT INTO core.events (owner_id, intent_id, actor_kind, channel, direction, kind, payload)
                          VALUES (%s,%s,'agent','chat','outbound','chat_reply',%s)""", (owner_id, intent_id, Jsonb({"text": text})))


async def begin(conn: AsyncConnection, intent_id: UUID, kind: str, goal: str, c: dict) -> None:
    """Is adimli akisa girer. Adimlar isin ekrani acilinca cikar (plan): kisi bos ekranda beklemez."""
    c.pop("current_card_id", None)
    c["route"] = kind
    await conn.execute("UPDATE core.intents SET kind = %s, goal_summary = %s, phase = %s, state = 'awaiting_user', constraints = %s WHERE id = %s",
                       (kind, goal, PHASE, Jsonb(c), intent_id))


async def plan(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> dict:
    j = await _job(conn, owner_id, intent_id)
    rs = await rows(conn, owner_id, intent_id)
    if rs:      # iki sekme ayni anda acti
        return await view(conn, owner_id, intent_id)
    if not may_send(j["constraints"] or {}):
        raise FlowError("Bu işin bilgileri yapay zekâya gönderilmiyor; adımları buradan çıkaramıyorum.", 409)
    out = await _ask_plan(conn, owner_id, j, rs)
    if out is None:
        raise FlowError(NO_MODEL, 503)
    if out.yasak:      # zarar veren ya da kanuna aykiri: is yurumez, nedeni ve yasal yol soylenir
        from app.agent.jobs import close_job

        await _reply(conn, owner_id, intent_id, out.yasak)
        await close_job(conn, owner_id, intent_id)
        return {"intent_id": str(intent_id), "closed": True, "reply": out.yasak, "items": []}
    await _apply(conn, owner_id, j, rs, out)
    if out.reply:
        await _reply(conn, owner_id, intent_id, out.reply)
    return await view(conn, owner_id, intent_id, reply=out.reply or None)


async def _asked_close(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> bool:
    """Bu isin sohbetindeki son yanit "kapatayım mı?" sorusu muydu."""
    cur = await conn.execute("""SELECT payload ->> 'ask_close' = 'true' AS asked FROM core.events WHERE owner_id = %s AND intent_id = %s AND kind = 'chat_reply'
                                 ORDER BY created_at DESC, id DESC LIMIT 1""", (owner_id, intent_id))
    row = await cur.fetchone()
    return bool(row and row["asked"])


async def _give_up(conn: AsyncConnection, owner_id: UUID, j: dict, rs: list[dict]) -> dict:
    """Kisi isi birakti. Hicbir adimi bitmemis is hemen kapanir; ilerlemesi olan is bir kez sorulur, yine "kapat" derse kapanir."""
    from app.agent.jobs import close_job, job_title

    title = job_title(j["constraints"] or {}, j["goal_summary"])
    if any(r["state"] == "done" or r["child_id"] for r in rs) and not await _asked_close(conn, owner_id, j["id"]):
        return {"reply": ASK_CLOSE.format(title), "ask_close": True}
    await close_job(conn, owner_id, j["id"])
    return {"reply": CLOSED.format(title), "closed": True}


async def say(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, text: str) -> dict | None:
    """Isin sohbetine yazilan soz: adimlar ona gore degisir. Donus {"reply", "closed"?, "ask_close"?}; None: soz bu isle ilgili
    degil, genel sohbet yanitlar."""
    j = await _job(conn, owner_id, intent_id)
    c = dict(j["constraints"] or {})
    if not may_send(c):
        return None
    rs = await rows(conn, owner_id, intent_id)
    out = await _ask_plan(conn, owner_id, j, rs, text)
    if out is not None and out.vazgec:
        return await _give_up(conn, owner_id, j, rs)
    if out is None or out.baska or not out.reply:
        return None
    if out.yasak:
        return {"reply": out.yasak}
    said = [*(c.get("said") or []), text][-20:]
    await conn.execute("UPDATE core.intents SET constraints = constraints || %s WHERE id = %s", (Jsonb({"said": said}), intent_id))
    for n, state in [*((n, "done") for n in out.bitti), *((n, "failed") for n in out.yapilamadi)]:
        if 1 <= n <= len(rs) and rs[n - 1]["state"] != "done" and (rs[n - 1]["who"] != "system" or state == "done"):
            if rs[n - 1]["who"] == "system":      # sistemin payini kisi kendisi yapmis: adim onundur, yeniden yazilmaz
                await conn.execute("UPDATE core.job_steps SET who = 'me' WHERE id = %s", (rs[n - 1]["id"],))
                rs[n - 1]["who"] = "me"
            await _mark(conn, rs[n - 1], state)
    await _apply(conn, owner_id, {**j, "constraints": {**c, "said": said}}, rs, out)
    await view(conn, owner_id, intent_id)
    return {"reply": out.reply}


async def _mark(conn: AsyncConnection, r: dict, state: str, *, note: str | None = None) -> None:
    await conn.execute("""UPDATE core.job_steps SET state = %s, result = coalesce(%s, result), done_by = %s, done_at = CASE WHEN %s = 'done' THEN now() END WHERE id = %s""",
                       (state, note, r["who"] if state == "done" else None, state, r["id"]))
    r["state"] = state


class _StepOut(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sonuc: Annotated[str, Field(min_length=1, max_length=MAX_RESULT)]

    @field_validator("sonuc", mode="before")
    @classmethod
    def _tidy(cls, v: object) -> str:
        from app.agent.answers import tidy

        return tidy(str(v or ""))[:MAX_RESULT]


async def _write(conn: AsyncConnection, owner_id: UUID, j: dict, rs: list[dict], r: dict) -> tuple[str, list[dict]] | None:
    """Sistemin adimi: gereken kaynaklar okunur, adimin sonucu (metin, liste, hesap, arastirma) yazilir."""
    from app.agent import answers
    from app.tools.registry import ToolContext

    ctx = ToolContext(conn=conn, owner_id=owner_id, role_edge_id=j.get("role_edge_id"), intent_id=j["id"], actor="agent")
    got = [x for w in r["reads"] if (x := await answers._read(ctx, w)) is not None]
    base = _job_data(j, rs)
    for a, x in zip(base["adimlar"], rs, strict=True):
        if x["result"]:
            a["sonuc"] = x["result"][:3000]
    known = json.dumps([{"kaynak": k, **x.data} for k, x in got], ensure_ascii=False, default=str)
    data = {**base, "yapilacak": {"ne": r["what"], "nasil": r["how"]}, "okunan": json.loads(known)}
    user, err = json.dumps(data, ensure_ascii=False), None
    said = " ".join([base["ilk_cumle"] or "", *base["kisinin_soyledikleri"], *(str(a["cevap"]) for a in base["cevaplar"])])
    for attempt in range(3):
        raw, err = await call_json(conn, owner_id=owner_id, intent_id=j["id"], purpose="step_do", prompt_version=prompts.STEP_VERSION, system=prompts.STEP_SYSTEM,
                                   user=user if attempt == 0 else f"{user}\n\nOnceki cikti gecersizdi, duzelt: {err}", max_tokens=STEP_TOKENS, timeout_s=STEP_TIMEOUT)
        if raw is None:
            continue
        try:
            text = _StepOut.model_validate(raw).sonuc
        except ValidationError as e:
            err = str(e.errors()[:3])[:600]
            continue
        if law.unread(text, known + " " + said):
            if attempt == 0:      # andigi maddeler okunur, sonuc okunandan yeniden yazilir
                refs = ", ".join(f"{a} {n}" for a, n in law.cited(text))[:200]
                if refs and (x := await answers._read(ctx, {"kaynak": "kanun", "madde": refs, "ara": r["what"][:200]})) is not None:
                    got.append(x)
                    known = json.dumps([{"kaynak": k, **v.data} for k, v in got], ensure_ascii=False, default=str)
                    user = json.dumps({**data, "okunan": json.loads(known)}, ensure_ascii=False)
                err = "okunan'da olmayan kanun maddesi ya da karar yazdin; yalniz okunan'dakileri an"
                continue
            text = answers.lawful(text, known + " " + said)
        links = [{"href": i["href"], "label": i["label"]} for _, x in got for b in x.blocks if b["type"] == "links" for i in b["items"] if i.get("href")]
        cites = law.cited(text)
        links = [x for x in links if not x["href"].startswith("/kanun/") or (law.cited(x["label"].split(" · ")[0]) or [None])[0] in cites]
        return answers.sourced(text, known, said + " " + " ".join(str(a.get("sonuc") or "") for a in base["adimlar"])), links[:6]
    log.warning("adim yazilamadi: %s", err)
    return None


async def _start(conn: AsyncConnection, owner_id: UUID, j: dict, r: dict) -> dict:
    """Adimin isi (usta, ilan, randevu, plan ...) ayri is olarak acilir; bitince bu adim da biter."""
    from app.agent.jobs import attach
    from app.agent.split import create_intent

    text = r["say"] or r["what"]
    if actions.is_setup(r["route"]):      # sayfa kurulumu: kartli soru-cevap degil, kurulum formu
        from app.agent import booking

        iid = (await booking.start(conn, owner_id, j.get("role_edge_id"), redact(text)))["id"]
    else:
        iid = await create_intent(conn, owner_id, j.get("role_edge_id"), kind=r["route"], title=text[:200], text=redact(text), when=None,
                                  sensitive=bool((j["constraints"] or {}).get("sensitive_flag")), consent_model=bool((j["constraints"] or {}).get("consent_model")))
    await attach(conn, owner_id, iid, j["id"])
    await conn.execute("UPDATE core.job_steps SET child_id = %s WHERE id = %s", (iid, r["id"]))
    return {"intent_id": str(iid), "title": text}


class ActIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    op: Annotated[str, Field(pattern=r"^(plan|run|redo|done|failed|undo|start|met|unmet)$")]
    step: UUID | None = None
    note: Annotated[str, Field(max_length=600)] | None = None


UNMET = "Peki, bitmedi. Eksik kalanı bana yaz, adımları ona göre yenileyeyim."


async def act(conn: AsyncConnection, owner_id: UUID, intent_id: UUID, body: ActIn) -> dict:
    if body.op == "plan":
        return await plan(conn, owner_id, intent_id)
    j = await _job(conn, owner_id, intent_id)
    rs = await rows(conn, owner_id, intent_id)
    c = j["constraints"] or {}
    if body.op in ("met", "unmet"):
        if not rs or any(r["state"] == "todo" for r in rs):
            raise FlowError("Önce bekleyen adımları bitirelim.", 409)
        if body.op == "unmet":
            await gaps.note(conn, owner_id, intent_id, "unmet", j["goal_summary"], sensitive=bool(c.get("sensitive_flag")))
            await _reply(conn, owner_id, intent_id, UNMET)
            return await view(conn, owner_id, intent_id, reply=UNMET)
        from app.agent import outcomes

        try:
            res = await outcomes.close_intent(conn, owner_id, intent_id, actions.close_outcome(j["kind"]) or "need_met")
        except outcomes.OutcomeError as e:
            raise FlowError(str(e), e.status) from e
        return {"intent_id": str(intent_id), "closed": True, "result": res, "items": [], "reply": "Harika, ihtiyacın karşılandı. İşi tamamladım."}
    r = next((x for x in rs if x["id"] == body.step), None)
    if r is None:
        raise FlowError("Bu adım artık listede yok.", 404)
    if body.op in ("run", "redo"):
        if r["who"] != "system" or (body.op == "run" and not ready(r, rs)):
            raise FlowError("Bu adım şu an hazırlanamıyor.", 409)
        if not may_send(c):
            raise FlowError("Bu işin bilgileri yapay zekâya gönderilmiyor.", 409)
        got = await _write(conn, owner_id, j, rs, {**r, "how": f"{r['how'] or ''} Kisinin istegi: {redact(body.note)}".strip()} if body.note else r)
        if got is None:
            raise FlowError("Bu adımı şu an hazırlayamadım. Biraz sonra yeniden dene.", 503)
        await conn.execute("UPDATE core.job_steps SET state = 'done', result = %s, links = %s, done_by = 'system', done_at = now() WHERE id = %s", (got[0], Jsonb(got[1]), r["id"]))
        return await view(conn, owner_id, intent_id)
    if body.op == "undo":
        if r["state"] != "done" or r["child_id"]:
            raise FlowError("Bu adım geri alınamıyor.", 409)
        await _mark(conn, r, "todo")
        return await view(conn, owner_id, intent_id)
    if r["state"] != "todo" or r["who"] == "system" or not ready(r, rs):
        raise FlowError("Bu adımın sırası değil ya da zaten bitti.", 409)
    if body.op == "start":
        if not actions.get(r["route"]) or r["child_id"]:
            raise FlowError("Bu adım zaten başladı.", 409)
        child = await _start(conn, owner_id, j, r)
        return {**await view(conn, owner_id, intent_id), "opened": child}
    if body.op == "done":
        await _mark(conn, r, "done", note=redact(body.note) if body.note else None)
        return await view(conn, owner_id, intent_id)
    # Yapilamadi: baska bir yol aranir
    await _mark(conn, r, "failed", note=redact(body.note) if body.note else None)
    out = await _ask_plan(conn, owner_id, j, rs, f"“{r['what']}” adımı olmadı. {redact(body.note) if body.note else 'Başka bir yol bul.'}") if may_send(c) else None
    if out is not None:
        await _apply(conn, owner_id, j, rs, out)
        if out.reply:
            await _reply(conn, owner_id, intent_id, out.reply)
    return await view(conn, owner_id, intent_id, reply=out.reply if out else "Not ettim. Başka bir yol için bana yazabilirsin.")


async def is_open(conn: AsyncConnection, owner_id: UUID, intent_id: UUID) -> bool:
    cur = await conn.execute("SELECT 1 FROM core.intents WHERE id = %s AND owner_id = %s AND phase = %s AND state NOT IN ('closed','failed','expired','cancelled')",
                             (intent_id, owner_id, PHASE))
    return await cur.fetchone() is not None


async def available(conn: AsyncConnection) -> bool:
    """137 kurulu mu; degilse is eski yollarda kalir."""
    try:
        async with conn.transaction():
            await conn.execute("SELECT 1 FROM core.job_steps LIMIT 0")
        return True
    except (errors.UndefinedTable, errors.InsufficientPrivilege):
        return False


__all__ = ["PHASE", "ActIn", "act", "available", "begin", "is_open", "plan", "plan_of", "say", "view"]
