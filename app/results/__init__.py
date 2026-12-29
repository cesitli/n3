"""Genel sonuc kaydi ve iki tarafli sonuc onayi (056; Anayasa 7.10 v1.9, 17.8).

Her islem (randevu, kiralama, siparis ...) cekirdekte tek bir sonuc kaydi acar. Islem zamani gelince iki taraf
ayri ayri "oldu / olmadi" der; karsi tarafin cevabini goremez. Kural: iki tarafin onayi ya da bir tarafin beyani +
hatirlatilmis karsi tarafin sure icinde itiraz etmemesi. Celiskide yonetici gerekceli karar verir.
Kod islem turu bilmez: etiketler `source` anahtarindan gelir, yeni tur yalniz cekirdekte result_open cagirir.

Gece gorevi:  python -m app.results.sweep   (gunde bir ya da saatte bir; ayni sonucu tekrar uretmez)
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from pydantic import BaseModel, ConfigDict, Field

from app.agent.flow import FlowError

# Arayuz etiketleri (secim oncelikli; kullanici yazmaz). Isletme ve musteri ayri cumle gorur.
ANSWERS = {
    "provider": [("done", "Geldi, hizmet verildi"), ("done_known", "Geldi, ama eski müşterim"),
                 ("not_done", "Gelmedi")],
    "customer": [("done", "Gittim, hizmet aldım"), ("not_done", "Gitmedim"),
                 ("not_served", "Gittim ama hizmet verilmedi")],
}
# Siparis gibi yer degistirmeyen islerde ayni cevaplarin kendi cumlesi
ANSWERS_ORDER = {
    "provider": [("done", "Teslim edildi"), ("done_known", "Teslim edildi, eski müşterim"), ("not_done", "Teslim edilmedi")],
    "customer": [("done", "Teslim aldım"), ("not_done", "Teslim almadım"), ("not_served", "Eksik ya da yanlış geldi")],
}
STATE_TR = {"open": "Cevap bekleniyor", "disputed": "İncelemede", "confirmed": "Gerçekleşti",
            "disputed_weak": "Taraflar farklı dedi", "no_show": "Gerçekleşmedi", "unconfirmed": "Doğrulanmadı",
            "void": "Geçersiz"}
SOURCE_TR = {"platform_ad": "Reklam", "platform_own": "Platform kampanyası", "owner_link": "Kendi linkin",
             "external": "Dış bağlantı", "internal": "Platform içi", "direct": "Bilinmiyor"}
SOURCE_NOUN = {"booking": "Randevu", "rental": "Kiralama", "order": "Sipariş"}
CHANNEL_TR = {"instagram": "Instagram", "facebook": "Facebook", "google": "Google", "youtube": "YouTube",
              "tiktok": "TikTok", "other": "Diğer"}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AttestIn(_In):
    answer: Literal["done", "done_known", "not_done", "not_served", "withdrawn"]
    member_id: UUID | None = None      # ekip uyesi isletme adina cevaplarken


class DisputeDecideIn(_In):
    done: bool
    reason: Annotated[str, Field(min_length=3, max_length=300)]


class CampaignIn(_In):
    sponsor_id: UUID | None = None      # bos: platformun kendi kampanyasi (olcum)
    listing_id: UUID | None = None
    channel: Literal["instagram", "facebook", "google", "youtube", "tiktok", "other"]
    label: Annotated[str, Field(min_length=1, max_length=80)]
    window_days: Annotated[int, Field(ge=1, le=30)] = 7
    starts_at: datetime | None = None
    ends_at: datetime | None = None


class CampaignSetIn(_In):
    status: Literal["active", "paused", "ended"] | None = None
    spend_try: Annotated[float | None, Field(ge=0, le=1_000_000_000)] = None
    reason: Annotated[str, Field(min_length=3, max_length=300)]


def _err(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if isinstance(e, errors.NoDataFound):
        return FlowError("Kayıt bulunamadı.", 404)
    if isinstance(e, errors.InsufficientPrivilege):
        if "kendi kaydina" in msg:
            return FlowError("Kendi kaydına karar veremezsin.", 403)
        if "izin" in msg:
            return FlowError("Bu işlem için iznin yok.", 403)
        return FlowError("Bu işlem için yönetici yetkin yok.", 403)
    if isinstance(e, errors.ObjectNotInPrerequisiteState):
        if "henuz" in msg:
            return FlowError("Henüz cevaplanamaz; zamanı gelince sorarız.", 409)
        if "geri alinamaz" in msg:
            return FlowError("Cevap yalnız ilk 10 dakika içinde geri alınabilir.", 409)
        if "cevap verildi" in msg:
            return FlowError("Bu kayda cevabını verdin.", 409)
        if "kampanya" in msg:
            return FlowError("Kampanya bu durumda onaylanamaz.", 409)
        return FlowError("Sonuç kesinleşti; artık değişmez.", 409)
    if isinstance(e, (errors.InvalidParameterValue, errors.CheckViolation)):
        if "gerekce" in msg:
            return FlowError("Gerekçe yazmalısın.", 422)
        if "sayfa" in msg:
            return FlowError("Sayfa bu işletmenin değil.", 422)
        if "tarih" in msg:
            return FlowError("Tarih aralığı geçersiz (en çok bir yıl).", 422)
        return FlowError("Bu cevap bu tarafa ait değil.", 422)
    raise e


async def _q(conn: AsyncConnection, sql: str, args: tuple = ()) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall()
    except errors.UndefinedFunction as e:   # 056 kurulmamis
        raise FlowError("Sonuç onayı henüz kurulmadı.", 503) from e
    except errors.Error as e:
        raise _err(e) from e


def answers_for(source: str, party: str) -> list[dict]:
    table = ANSWERS_ORDER if source == "order" else ANSWERS
    return [{"id": k, "label": v} for k, v in table[party]]


def source_label(cls: str | None, channel: str | None) -> str | None:
    if not cls:
        return None
    base = SOURCE_TR.get(cls, cls)
    if cls in ("platform_ad", "platform_own", "external") and channel:
        return f"{base} · {CHANNEL_TR.get(channel, channel)}"
    return base


def view_row(v: dict) -> dict:
    """Bir sonuc kaydinin tarafa gorunen hali (karsi tarafin cevabi yok)."""
    out = {"result_id": str(v["id"]), "state": v["state"], "state_label": STATE_TR.get(v["state"], v["state"]),
           "party": v["party"], "can_answer": bool(v["can_answer"]), "my_answer": v["my_answer"]}
    if v["can_answer"]:
        out["answers"] = answers_for(v["source"], v["party"])
    if v["my_answer"]:
        out["my_answer_label"] = dict((ANSWERS_ORDER if v["source"] == "order" else ANSWERS)[v["party"]]) \
            .get(v["my_answer"], v["my_answer"])
    if v["my_answer"] and v["state"] in ("open", "disputed") and v["my_answer_at"] is not None \
            and v["my_answer_at"] > datetime.now(timezone.utc) - timedelta(minutes=10):
        out["can_withdraw"] = True
    if v["party"] == "provider":
        out["source_label"] = source_label(v["cls"], v["channel"])
        out["new_customer"] = v["new_customer"]
    return out


async def views(conn: AsyncConnection, source: str, ref_ids: list) -> dict[str, dict]:
    """ref_id -> gorunum (randevu/siparis listelerini sonuc bilgisiyle zenginlestirmek icin)."""
    if not ref_ids:
        return {}
    try:
        rows = await _q(conn, "SELECT * FROM core.result_view(%s, %s::uuid[])", (source, [str(x) for x in ref_ids]))
    except FlowError as e:
        if e.status == 503:
            return {}
        raise
    return {str(r["ref_id"]): view_row(r) for r in rows}


async def pending(conn: AsyncConnection, limit: int = 20) -> list[dict]:
    rows = await _q(conn, "SELECT * FROM core.results_pending(%s)", (limit,))
    return [{"result_id": str(r["id"]), "source": r["source"], "source_label": SOURCE_NOUN.get(r["source"], "İş"),
             "ref_id": str(r["ref_id"]), "party": r["party"], "business": r["business"],
             "opens_at": r["opens_at"].isoformat() if r["opens_at"] else None,
             "due_at": r["due_at"].isoformat() if r["due_at"] else None,
             "answers": answers_for(r["source"], r["party"])} for r in rows]


async def attest(conn: AsyncConnection, result_id: UUID, body: AttestIn) -> dict:
    r = (await _q(conn, "SELECT core.result_attest(%s, %s, %s) AS x",
                  (result_id, body.answer, body.member_id)))[0]["x"]
    return {"ok": True, "state": r["state"], "state_label": STATE_TR.get(r["state"], r["state"]), "party": r["party"]}


# --- Kampanya (sponsor) --------------------------------------------------------------------------------------
async def my_campaigns(conn: AsyncConnection) -> list[dict]:
    rows = await _q(conn, """SELECT id, code, channel, label, window_days, status, starts_at, ends_at, accepted_at
                               FROM core.campaigns ORDER BY created_at DESC LIMIT 50""")
    return [{"id": str(c["id"]), "code": c["code"], "channel": c["channel"], "label": c["label"],
             "window_days": c["window_days"], "status": c["status"], "starts_at": c["starts_at"].isoformat(),
             "ends_at": c["ends_at"].isoformat() if c["ends_at"] else None,
             "accepted": c["accepted_at"] is not None} for c in rows]


async def accept_campaign(conn: AsyncConnection, campaign_id: UUID) -> dict:
    st = (await _q(conn, "SELECT core.campaign_accept(%s) AS s", (campaign_id,)))[0]["s"]
    return {"ok": True, "status": st}


# --- Yonetim ---------------------------------------------------------------------------------------------------
async def admin_section(conn: AsyncConnection, roles: list[str]) -> dict:
    """Yonetim ekranina eklenen bolumler: celiskiler (guven), kampanyalar ve son 30 gunun hunisi (maliyet)."""
    out: dict = {}
    try:
        if "trust" in roles:
            out["disputes"] = [{**d, "id": str(d["id"]), "ref_id": str(d["ref_id"]),
                                "provider_answer_label": _said(d["source"], "provider", d["provider_answer"]),
                                "customer_answer_label": _said(d["source"], "customer", d["customer_answer"]),
                                "noun": SOURCE_NOUN.get(d["source"], d["source"]),
                                "source_label": SOURCE_TR.get(d["cls"] or "", d["cls"]),
                                "opens_at": d["opens_at"].isoformat() if d["opens_at"] else None,
                                "dispute_until": d["dispute_until"].isoformat() if d["dispute_until"] else None}
                               for d in await _q(conn, "SELECT * FROM core.admin_results_disputed(50)")]
        if "finance" in roles:
            out["campaigns"] = [{**c, "id": str(c["id"]), "starts_at": c["starts_at"].isoformat(),
                                 "ends_at": c["ends_at"].isoformat() if c["ends_at"] else None,
                                 "created_at": c["created_at"].isoformat()}
                                for c in await _q(conn, "SELECT * FROM core.admin_campaigns(100)")]
            today = (datetime.now(timezone.utc) + timedelta(hours=3)).date()
            out["funnel"] = await funnel(conn, today - timedelta(days=29), today)
    except FlowError as e:   # 056 kurulmamis
        if e.status != 503:
            raise
    return out


def _said(source: str, party: str, answer: str | None) -> str | None:
    return dict((ANSWERS_ORDER if source == "order" else ANSWERS)[party]).get(answer or "")


def _rate(a: int, b: int) -> float | None:
    return round(100.0 * a / b, 1) if b else None


async def funnel(conn: AsyncConnection, d_from: date, d_to: date) -> dict:
    rows = await _q(conn, "SELECT * FROM core.admin_campaign_funnel(%s, %s)", (d_from, d_to))
    out = []
    for r in rows:
        spend = int(r["spend_kurus"]) if r["spend_kurus"] is not None else None
        x = {k: int(r[k]) for k in ("landings", "guests", "registered", "requests", "armed", "confirmed", "new_confirmed")}
        x.update({"group": r["grp"], "campaign_id": str(r["campaign_id"]) if r["campaign_id"] else None,
                  "label": r["label"], "spend_try": spend / 100 if spend is not None else None,
                  "rate_register": _rate(x["registered"], x["landings"]),
                  "rate_request": _rate(x["requests"], x["landings"]),
                  "rate_arrive": _rate(x["confirmed"], x["armed"])})
        for k in ("registered", "requests", "new_confirmed"):
            x[f"cost_per_{k}_try"] = round(spend / 100 / x[k], 2) if spend and x[k] else None
        out.append(x)
    return {"from": d_from.isoformat(), "to": d_to.isoformat(), "rows": out}


FUNNEL_COLS = ["label", "group", "landings", "guests", "registered", "requests", "armed", "confirmed", "new_confirmed",
               "spend_try", "cost_per_registered_try", "cost_per_requests_try", "cost_per_new_confirmed_try"]


def funnel_csv(f: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(FUNNEL_COLS)
    for r in f["rows"]:
        # tablo programinda formul gibi okunmasin (etiketler kullanicidan gelebilir)
        w.writerow([("'" + v) if isinstance(v, str) and v[:1] in "=+-@\t\r" else v for v in (r.get(c) for c in FUNNEL_COLS)])
    return buf.getvalue()


async def dispute_decide(conn: AsyncConnection, result_id: UUID, body: DisputeDecideIn) -> dict:
    st = (await _q(conn, "SELECT core.admin_result_decide(%s, %s, %s) AS s",
                   (result_id, body.done, body.reason.strip())))[0]["s"]
    return {"ok": True, "state": st, "state_label": STATE_TR.get(st, st)}


async def campaign_create(conn: AsyncConnection, body: CampaignIn) -> dict:
    j = (await _q(conn, "SELECT core.admin_campaign_create(%s, %s, %s, %s, %s, coalesce(%s, now()), %s) AS j",
                  (body.sponsor_id, body.listing_id, body.channel, body.label.strip(), body.window_days,
                   body.starts_at, body.ends_at)))[0]["j"]
    return {"ok": True, "id": j["id"], "code": j["code"]}


async def campaign_set(conn: AsyncConnection, campaign_id: UUID, body: CampaignSetIn) -> dict:
    spend = round(body.spend_try * 100) if body.spend_try is not None else None
    await _q(conn, "SELECT core.admin_campaign_set(%s, %s, %s, %s)", (campaign_id, body.status, spend, body.reason.strip()))
    return {"ok": True}
