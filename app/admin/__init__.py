"""Platform yonetimi (plan adimi G; veritabani: 017_admin.sql).

Yonetici ayri bir roldur ve kullanici verisini varsayilan olarak gormez: yalniz core.admin_* fonksiyonlariyla,
kendi yetki alaninda (trust: sikayet/kaldirma/itiraz, catalog: turler, finance: maliyet, fiyat ve kredi politikasi,
owner: yoneticiler ve denetim izi) calisir. Yoneticiler, fiyatlar ve politika: app/admin/settings.py (069). Her eylem degistirilemez denetim izine yazilir; her kararin gerekcesi zorunludur ve icerik sahibine
bildirilir. Toplu isler (bir kullanicinin tum sayfalarini kaldirma) iki ayri yoneticinin onayiyla calisir.
Model yonetici karari veremez; bu modulde model cagrilmaz.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import actions, modules
from app.agent.flow import FlowError
from app.cards.schema import _check_text
from app.catalog import clean_unit

REASONS = {"misleading": "Yanıltıcı bilgi", "fake": "Sahte / gerçek değil", "inappropriate": "Uygunsuz içerik",
           "fraud": "Dolandırıcılık şüphesi", "other": "Diğer", "appeal": "İtiraz"}
ROLE_LABELS = {"trust": "Güven ve güvenlik", "catalog": "Katalog", "finance": "Finans", "owner": "Sahip"}
ROLE_HELP = {"trust": "Şikayet, itiraz, kurum doğrulama", "catalog": "Türler, işlemler, şablonlar, veri tohumları",
             "finance": "Fiyat ve kredi politikası önerir, başkasının önerisini onaylar; maliyeti görür",
             "owner": "Yönetici ekler ve çıkarır, denetim izini görür"}
ACTIONS = {"report.remove": "Kaldırıldı", "report.dismiss": "Şikayet yerinde görülmedi", "report.restore": "İtiraz kabul, geri açıldı",
           "request.open": "Dört göz isteği açıldı", "request.execute": "Dört göz: onaylandı ve uygulandı",
           "request.reject": "Dört göz: reddedildi", "type.share": "Tür ortak listeye alındı",
           "type.archive": "Tür arşivlendi",
           "signal.activate": "Ön süzgeç sinyali açıldı", "signal.archive": "Ön süzgeç sinyali kapatıldı",
           "action.activate": "İşlem açıldı", "action.edit": "İşlem düzenlendi", "badge.accept": "Kurum doğrulaması onaylandı",
           "badge.reject": "Kurum doğrulaması reddedildi", "badge.revoke": "Kurum rozeti geri alındı", "claim.accept": "İşletme sahibine verildi",
           "claim.reject": "İşletme başvurusu reddedildi", "claim.revoke": "İşletme hesaptan geri alındı", "action.archive": "İşlem kapatıldı", "template.approve": "Şablon sorusu onaylandı", "template.archive": "Şablon sorusu kapatıldı",
           "template.add": "Şablona soru eklendi", "template.edit": "Şablon sorusu düzenlendi", "seed.activate": "Veri tohumu açıldı", "seed.archive": "Veri tohumu kapatıldı", "admin.grant": "Yönetici eklendi", "admin.revoke": "Yönetici çıkarıldı",
           "admin.update": "Yönetici yetkisi değişti", "admin.lookup": "Yönetici eklemek için kişi arandı",
           "price.propose": "Fiyat önerildi", "price.activate": "Fiyat onaylandı ve açıldı",
           "price.reject": "Fiyat önerisi reddedildi", "price.close": "Fiyat kapatıldı",
           "credit_policy.propose": "Kredi politikası önerildi", "credit_packages.propose": "Kredi paketleri önerildi",
           "credit_policy.activate": "Kredi politikası ve paketleri onaylandı ve açıldı",
           "credit_policy.reject": "Kredi politikası ya da paket önerisi reddedildi", "credit.refund": "Harcama krediye iade edildi",
           "payment_policy.propose": "Ödeme kuruluşu ayarı önerildi", "payment_policy.activate": "Ödeme kuruluşu ayarı onaylandı ve açıldı",
           "payment_policy.reject": "Ödeme kuruluşu önerisi reddedildi", "payment_policy.close": "Ödeme kuruluşu kapatıldı",
           "transfer.confirm": "Havale onaylandı, kredi yüklendi", "transfer.reject": "Havale hesaba geçmedi, sipariş kapatıldı",
           "transfer.refund_sent": "Havale iadesi gönderildi", "transfer.refund_failed": "Havale iadesi yapılamadı, kredi geri yazıldı",
           "invoice.requeue": "Fatura yeniden kesime gönderildi", "invoice.cancelled": "Fatura panelde iptal edildi olarak işaretlendi",
           "payrequest.create": "Müşteriye ödeme isteği açıldı", "payrequest.cancel": "Ödeme isteği iptal edildi",
           "gift.list": "Hediye izni verenlerin adresleri açıldı",
           "manual.propose": "Elle ödeme kaydı önerildi", "manual.approve": "Elle ödeme kaydı onaylandı, kredi yüklendi",
           "manual.reject": "Elle ödeme kaydı reddedildi",
           "feedback.decide": "Geri bildirim sonuçlandı", "gap.decide": "Yapılamayan iş için karar verildi"}


class _Reason(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("reason", "note", check_fields=False)
    @classmethod
    def _txt(cls, v: str | None) -> str | None:
        v = " ".join((v or "").split()) or None
        if v:
            _check_text(v)
        return v


class ReportIn(_Reason):
    """Kullanicinin sikayeti (ya da kaldirilan kendi sayfasi icin itiraz)."""
    target_kind: Literal["listing", "review"]
    target_id: UUID
    reason: Literal["misleading", "fake", "inappropriate", "fraud", "other", "appeal"]
    note: Annotated[str | None, Field(max_length=300)] = None

class DecideIn(_Reason):
    action: Literal["remove", "dismiss", "restore"]
    reason: Annotated[str, Field(min_length=3, max_length=300)]


class RequestIn(_Reason):
    action: Literal["user.suspend_pages"]
    target_id: UUID
    reason: Annotated[str, Field(min_length=3, max_length=300)]


class ApproveIn(BaseModel):
    accept: bool
    model_config = ConfigDict(extra="forbid")


class TypeIn(_Reason):
    action: Literal["share", "archive"]
    reason: Annotated[str | None, Field(max_length=300)] = None


class BadgeDecideIn(_Reason):
    action: Literal["accept", "reject", "revoke"]
    reason: Annotated[str, Field(min_length=3, max_length=300)]


class SignalIn(_Reason):
    action: Literal["activate", "archive"]
    reason: Annotated[str | None, Field(max_length=300)] = None


Word = Annotated[str, Field(min_length=2, max_length=40)]
_HHMM = r"^(?:[01]\d|2[0-3]):[0-5]\d$"


class SetupHours(BaseModel):
    """Bos formun gun ve saatleri; gerisi (aralik, kisi, ileri gun) kayittaki gibi kalir."""
    model_config = ConfigDict(extra="forbid")
    days: Annotated[list[Annotated[int, Field(ge=1, le=7)]], Field(min_length=1, max_length=7)]
    open: Annotated[str, Field(pattern=_HHMM)]
    close: Annotated[str, Field(pattern=_HHMM)]


class SetupEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    units: Annotated[list[Annotated[str, Field(min_length=1, max_length=12)]], Field(min_length=1, max_length=30)]
    hours: SetupHours
    module_words: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")], Annotated[list[Word], Field(max_length=40)]]
    unit_words: Annotated[dict[Annotated[str, Field(min_length=1, max_length=12)], Annotated[list[Word], Field(max_length=40)]] | None,
                          Field(max_length=30)] = None   # hangi sozcukteki kaleme hangi birim onerilir (083)


class ActionEdit(BaseModel):
    """Islem kaydinda yoneticinin degistirebildikleri (081). Akis, risk, adim ve sonuclar buradan degismez."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    choice: Annotated[str | None, Field(min_length=1, max_length=60)] = None
    words: Annotated[list[Word] | None, Field(min_length=1, max_length=40)] = None
    examples: Annotated[list[Annotated[str, Field(min_length=3, max_length=80)]] | None, Field(min_length=1, max_length=6)] = None
    setup: SetupEdit | None = None


class ActionIn(_Reason):
    action: Literal["activate", "archive", "edit"]
    seen: datetime | None = None
    edit: ActionEdit | None = None
    reason: Annotated[str | None, Field(max_length=300)] = None


class SeedIn(_Reason):
    action: Literal["activate", "archive"]
    reason: Annotated[str | None, Field(max_length=300)] = None


def _err(e: Exception) -> FlowError:
    msg = str(getattr(getattr(e, "diag", None), "message_primary", "") or "")
    if getattr(e, "sqlstate", None) == "N3A01":
        return FlowError("Öneri bu arada değişti. Güncel hâlini görüp yeniden karar ver.", 409)
    if getattr(e, "sqlstate", None) == "N3A02":
        return FlowError("Bu kişi önce telefonunu doğrulamalı; sonra yönetici yapabilirsin.", 422)
    if getattr(e, "sqlstate", None) == "N3A03":
        return FlowError("Kredi politikasında başka bir yöneticinin bekleyen önerisi var. Önce o öneri onaylansın ya da reddedilsin, sonra seninkini gönder.", 409)
    if isinstance(e, errors.InsufficientPrivilege):
        if "itirazi kaldiran" in msg:
            return FlowError("Bu sayfayı sen kaldırdın; itirazı başka bir yönetici incelemeli.", 403)
        if "kendi yetkini" in msg:
            return FlowError("Kendi yetkini değiştiremezsin; bunu başka bir sahip yetkili yapmalı.", 403)
        if "ikinci onay" in msg:
            return FlowError("İkinci onay başka bir yöneticiden gelmeli.", 403)
        if "kendi faturanin" in msg:
            return FlowError("Kendi ödemenin fatura bilgisini değiştiremezsin; bunu başka bir finans yöneticisi yapmalı. Bilgiyi değiştirmeden yeniden kesebilirsin.", 403)
        if "kendi" in msg:
            return FlowError("Kendi işinde karar veremezsin.", 403)
        return FlowError("Bu işlem için yönetici yetkin yok.", 403)
    if isinstance(e, errors.NoDataFound):
        return FlowError("Bulunamadı ya da zaten karara bağlanmış.", 404)
    if isinstance(e, errors.ProgramLimitExceeded):
        return FlowError("Bugün için şikayet sınırına ulaştın.", 429)
    if isinstance(e, errors.UniqueViolation):
        if "isletme baska hesapta" in msg:
            return FlowError("Bu işletme başka bir hesapta. Önce o hesaptan geri al.", 409)
        if "baska bir kurumda" in msg:
            return FlowError("Bu kayıt başka bir kurumda doğrulanmış; önce oradaki rozeti incele.", 409)
        if "sablon sorusu" in msg:
            return FlowError("Bu soru şablonda zaten var (kapalıysa oradan yeniden açabilirsin).", 409)
        if "fatura zaten sirada" in msg:
            return FlowError("Bu fatura zaten sırada; ödeme işçisi birkaç dakika içinde keser.", 409)
        return FlowError("Bu iş için bekleyen bir istek zaten var.", 409)
    if isinstance(e, (errors.InvalidParameterValue, errors.CheckViolation)):
        if "havale tutari" in msg:
            return FlowError("Bankada gördüğün tutar siparişin tutarıyla aynı değil. Farklı tutar geldiyse onaylama; parayı gönderene bankadan iade et ve siparişi “Gelmedi” ile kapat.", 422)
        if "kendi icerigini" in msg:
            return FlowError("Kendi içeriğini şikayet edemezsin.", 422)
        if "itiraz" in msg:
            return FlowError("İtiraz yalnız kaldırılan kendi sayfan için.", 422)
        if "bu temele gore" in msg:
            return FlowError("Bu kalem böyle fiyatlanamaz; ekrandaki seçeneklerden birini kullan.", 422)
        if "paket tek yukleme" in msg:
            return FlowError("Açık paketlerden biri “tek yüklemede en çok” sınırını aşıyor; o paket satın alınamaz.", 422)
        if "kredi paketi" in msg:
            return FlowError("Paketlerden biri geçersiz; tutarları ve maddeleri kontrol et.", 422)
        if "odeme ayari" in msg:
            return FlowError("Ödeme ayarı geçersiz; sayfayı yenileyip yeniden dene.", 422)
        if "islemin kendi sorusu" in msg:
            return FlowError("Bu soru işlemin kendi tanımında; şablondan kapatılamaz.", 422)
        if "katalog alani" in msg:
            return FlowError("Bu sorunun tanımı katalogda; buradan yalnız açılıp kapatılabilir.", 422)
        if "sablon dolu" in msg:
            return FlowError("Bu şablona en çok 20 soru ekleyebilirsin; önce birini kapat ya da düzenle.", 422)
        if msg.startswith("islem:"):
            return FlowError("İşlem kaydı bu bilgilerle geçerli değil; birimleri ve sözcükleri kontrol et.", 422)
        if "gerekce" in msg:
            return FlowError("Gerekçe yazmalısın.", 422)
        return FlowError("Bilgiler kabul edilmedi.", 422)
    raise e


async def _q(conn: AsyncConnection, sql: str, args: tuple = ()) -> list[dict]:
    try:
        async with conn.transaction():
            cur = await conn.execute(sql, args)
            return await cur.fetchall()
    except errors.UndefinedFunction as e:   # 017 kurulmamis
        raise FlowError("Yönetim henüz açılmadı.", 503) from e
    except errors.Error as e:
        raise _err(e) from e


async def _registry_match(conn: AsyncConnection, value: str | None) -> dict | None:
    """DETSIS numarasinin tohumdaki resmi kaydi (050 core.public_body_lookup); liste yoksa ya da 050 yoksa None."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.public_body_lookup(%s) AS m", (value,))
            row = await cur.fetchone()
            return row["m"] if row else None
    except errors.Error:
        return None


async def _public_list_match(conn: AsyncConnection, name: str | None) -> list[dict]:
    """Kurumun adina en cok benzeyen TUIK kamu sektoru kayitlari (049 classification, 050 classification_search);
    liste ya da 050 yoksa bos. Yalniz bilgi: yonetici resmi kayda yine kendisi bakar."""
    if not name:
        return []
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT key, code, label, score FROM core.classification_search('kamusektor', %s, 3)"
                                     " WHERE score >= 0.6", (name,))
            return [{**r, "score": float(r["score"])} for r in await cur.fetchall()]
    except errors.Error:
        return []


async def roles(conn: AsyncConnection) -> list[str]:
    """Oturumdaki kisinin yonetici alanlari (yonetici degilse ya da 017 kurulmamissa bos)."""
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.admin_me() AS r")
            return list((await cur.fetchone())["r"] or [])
    except (errors.UndefinedFunction, errors.UndefinedTable):
        return []


# ---------------------------------------------------------------------------
# Kullanici tarafi: sikayet, itiraz, kaldirma gerekcesi
# ---------------------------------------------------------------------------
async def report(conn: AsyncConnection, body: ReportIn) -> dict:
    rows = await _q(conn, "SELECT core.report_content(%s, %s, %s, %s) AS id",
                    (body.target_kind, body.target_id, body.reason, body.note))
    return {"ok": True, "id": str(rows[0]["id"])}


async def moderation(conn: AsyncConnection, listing_id: UUID | str | None) -> dict | None:
    """Sahibin kaldirilan sayfasi: gerekce ve itiraz durumu (yoksa None)."""
    if not listing_id:
        return None
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT core.my_moderation(%s) AS m", (listing_id,))
            m = (await cur.fetchone())["m"]
    except (errors.UndefinedFunction, errors.UndefinedTable):
        return None
    return {"reason": m.get("reason"), "at": m.get("at"), "appeal_open": bool(m.get("appeal_open"))} if m else None


# ---------------------------------------------------------------------------
# Yonetici tarafi
# ---------------------------------------------------------------------------
async def overview(conn: AsyncConnection) -> dict:
    """Yonetim ekrani: yetki alanlarina gore bolumler (yetkisiz bolum hic gelmez)."""
    rs = await roles(conn)
    if not rs:
        raise FlowError("Bu sayfa yalnız platform yöneticileri içindir.", 403)
    stats = (await _q(conn, "SELECT core.admin_stats() AS s"))[0]["s"]
    out: dict = {"roles": rs, "role_labels": [ROLE_LABELS[r] for r in rs], "stats": stats,
                 "reasons": REASONS}
    if "trust" in rs:
        out["reports"] = [{**r, "id": str(r["id"]), "target_id": str(r["target_id"]),
                           "target_owner": str(r["target_owner"]) if r["target_owner"] else None,
                           "reason_label": REASONS.get(r["reason"], r["reason"]),
                           "created_at": r["created_at"].isoformat()}
                          for r in await _q(conn, "SELECT * FROM core.admin_reports(50)")]
        out["requests"] = [{**q, "id": str(q["id"]), "target_id": str(q["target_id"]),
                            "created_at": q["created_at"].isoformat()}
                           for q in await _q(conn, "SELECT * FROM core.admin_pending_requests()")]
        try:
            out["badges"] = [{"id": str(b["id"]), "org_id": str(b["org_id"]), "org_name": b["org_name"],
                              "org_type": b["org_type"], "org_pending": b["org_status"] == "proposed",
                              "badge": b["badge"], "label": b["label"], "method": b["method"], "value": b["value"],
                              "registry": b["registry"], "activates": bool(b["activates"]), "status": b["status"],
                              "checked": b["checked_at"] is not None, "created_at": b["created_at"].isoformat(),
                              **({"proof_url": f"https://{b['value']}/.well-known/cesitliilanlar-dogrulama.txt"}
                                 if b["method"] == "domain" else {})}
                             for b in await _q(conn, "SELECT * FROM core.admin_badges(50)")]
            for b in out["badges"]:   # resmi listelerle eslesme (049, 050); yalniz bilgi icin
                if b["badge"] == "detsis":
                    b["registry_match"] = await _registry_match(conn, b["value"])
                if b["activates"]:   # kurumu acan rozet (kamu): adi TUIK kamu sektoru listesinde var mi
                    b["public_list"] = await _public_list_match(conn, b["org_name"])
        except FlowError as e:   # 042 kurulmamis
            if e.status != 503:
                raise
        try:
            out["sellers"] = [_seller_row(x) for x in await _q(conn, "SELECT * FROM core.admin_sellers(50)")]
        except FlowError as e:   # 114 kurulmamis
            if e.status != 503:
                raise
        try:
            out["licenses"] = [_license_row(x) for x in await _q(conn, "SELECT * FROM core.admin_licenses(50)")]
        except FlowError as e:   # 138 kurulmamis
            if e.status != 503:
                raise
        try:
            out["claims"] = [{**x, "id": str(x["id"]), "place_id": str(x["place_id"]), "created_at": x["created_at"].isoformat()}
                             for x in await _q(conn, "SELECT * FROM core.admin_claims(50)")]
        except FlowError as e:   # 103 kurulmamis
            if e.status != 503:
                raise
    if "catalog" in rs:
        out["types"] = [{**t, "created_at": t["created_at"].isoformat()}
                        for t in await _q(conn, "SELECT * FROM core.admin_types(50)")]
        try:
            out["signals"] = [{**g, "weight": float(g["weight"]), "updated_at": g["updated_at"].isoformat()}
                              for g in await _q(conn, "SELECT * FROM core.admin_signals()")]
        except FlowError as e:   # 026 kurulmamis
            if e.status != 503:
                raise
        try:
            out["actions"] = [{**{k: v for k, v in x.items() if k not in ("attrs", "edited")}, "supporters": int(x["supporters"]),
                               "updated_at": x["updated_at"].isoformat(), "edit": _editable(x)}
                              for x in await _q(conn, "SELECT * FROM core.admin_actions()")]
        except FlowError as e:   # 031 kurulmamis
            if e.status != 503:
                raise
        try:
            out["seeds"] = [{**x, "loaded_at": x["loaded_at"].isoformat() if x["loaded_at"] else None}
                            for x in await _q(conn, "SELECT * FROM core.admin_seed_sources()")]
        except FlowError as e:   # 049 kurulmamis
            if e.status != 503:
                raise
    if "catalog" in rs or "owner" in rs:
        try:   # 052: anonim ogrenme veri setinin sayilari (Bilge 1. asama); ornek metni gelmez
            L = (await _q(conn, "SELECT core.admin_learning() AS x"))[0]["x"]
            for k in L.get("kinds") or []:
                k["label"] = a.label if (a := actions.get(k["kind"])) else k["kind"]
            out["learning"] = L
        except FlowError as e:   # 052 kurulmamis
            if e.status != 503:
                raise
    if "owner" in rs:
        try:
            log = await _q(conn, "SELECT * FROM core.admin_log_view(30)")
        except FlowError as e:   # 069 kurulmamis
            if e.status != 503:
                raise
            log = await _q(conn, "SELECT * FROM core.admin_log_tail(30)")
        out["log"] = [{**x, "label": ACTIONS.get(x["action"], x["action"]), "created_at": x["created_at"].isoformat(),
                       "roles": [ROLE_LABELS.get(r, r) for r in x.get("roles") or []]} for x in log]
    return out


def _editable(x: dict) -> dict | None:
    """Yonetim formunun dolu hali: yalniz bu islemde anlamli olan alanlar (081 kurulmamissa None)."""
    a = x.get("attrs")
    if a is None:
        return None
    out: dict = {"mine": x.get("edited") or []}
    if "chat" in (x["entry"] or []):
        out |= {"choice": a.get("choice") or a.get("label"), "words": a.get("words") or []}
        if x["flow"] != "page_setup":
            out["examples"] = a.get("examples") or []
    if s := a.get("setup"):
        out["setup"] = {"units": s["units"], "hours": {k: s["hours"][k] for k in ("days", "open", "close")},
                        "module_words": [{"key": m.key, "label": m.label, "words": s["module_words"].get(m.key) or []}
                                         for m in modules.page_modules() if not m.last],
                        **({"unit_words": s["unit_words"]} if "unit_words" in s else {})}
    return out if len(out) > 1 else None


async def decide(conn: AsyncConnection, report_id: UUID, body: DecideIn) -> dict:
    rows = await _q(conn, "SELECT core.admin_decide_report(%s, %s, %s) AS st", (report_id, body.action, body.reason))
    return {"ok": True, "status": rows[0]["st"]}


async def request(conn: AsyncConnection, body: RequestIn) -> dict:
    rows = await _q(conn, "SELECT core.admin_request(%s, %s, %s) AS id", (body.action, body.target_id, body.reason))
    return {"ok": True, "id": str(rows[0]["id"])}


async def approve(conn: AsyncConnection, request_id: UUID, accept: bool) -> dict:
    rows = await _q(conn, "SELECT core.admin_approve(%s, %s) AS st", (request_id, accept))
    return {"ok": True, "status": rows[0]["st"]}


async def type_decide(conn: AsyncConnection, key: str, body: TypeIn) -> dict:
    await _q(conn, "SELECT core.admin_type_decide(%s, %s, %s)", (key, body.action, body.reason))
    return {"ok": True}


async def action_decide(conn: AsyncConnection, key: str, body: ActionIn) -> dict:
    """Islem sozlugu (031): islemi ac ya da kapat; uygulama en gec katalog yenilemesinde alir."""
    if body.action == "edit":
        await _action_edit(conn, key, body)
        return {"ok": True}
    await _q(conn, "SELECT core.admin_action_decide(%s, %s, %s)", (key, body.action, body.reason))
    return {"ok": True}


async def _action_edit(conn: AsyncConnection, key: str, body: ActionIn) -> None:
    """Yalniz gonderilen alanlar degisir (081). Sayfa kurulumunda formda olmayan ayarlar kayittaki gibi kalir."""
    if body.edit is None or body.seen is None:
        raise FlowError("Değişen bir şey yok.", 422)
    patch = body.edit.model_dump(exclude_none=True)
    for x in [patch.get("choice") or "", *(patch.get("examples") or []), *(patch.get("words") or [])]:
        try:
            _check_text(x)
        except ValueError as e:
            raise FlowError("Yazıda bağlantı ya da kod olamaz.", 422) from e
    if "setup" in patch:
        row = next((r for r in await _q(conn, "SELECT * FROM core.admin_actions()") if r["key"] == key), None)
        if row is None or row["flow"] != "page_setup":
            raise FlowError("Bu işlemin sayfa kurulumu yok.", 422)
        old, new = row["attrs"].get("setup") or actions.page_setup_seed(), patch["setup"]
        words = {k: v for k, v in new["module_words"].items() if v}
        if set(words) - {m.key for m in modules.page_modules()}:
            raise FlowError("Böyle bir sayfa özelliği yok.", 422)
        if new["hours"]["open"] >= new["hours"]["close"]:
            raise FlowError("Kapanış, açılıştan sonra olmalı.", 422)
        units = [clean_unit(u) for u in new["units"]]
        by_unit = {clean_unit(u): v for u, v in (new.get("unit_words") or {}).items() if v}
        if None in units or None in by_unit:
            raise FlowError("Birim kısa bir sözcük olmalı (örn: kg, tabak, yarım gün).", 422)
        patch["setup"] = {**old, "units": list(dict.fromkeys(units)), "module_words": words,
                          **({"unit_words": by_unit} if new.get("unit_words") is not None else {}),
                          "hours": {**old["hours"], **new["hours"], "days": sorted(set(new["hours"]["days"]))}}
    if patch:
        await _q(conn, "SELECT core.admin_action_edit(%s, %s, %s, %s)", (key, Jsonb(patch), body.seen, body.reason))


async def badge_decide(conn: AsyncConnection, badge_id: UUID, body: BadgeDecideIn) -> dict:
    """Kurum dogrulamasi: onay (gerekirse kurumu acar), red ya da etkin rozeti geri alma."""
    rows = await _q(conn, "SELECT core.admin_badge_decide(%s, %s, %s) AS st", (badge_id, body.action, body.reason))
    return {"ok": True, "status": rows[0]["st"]}


def _seller_row(x: dict) -> dict:
    """Dogrulanacak satici: resmi kayitla karsilastirilacak bilgi."""
    from app.agent.sellers import facts

    v, live = x["draft"] or x["live"], x["live"] or {}
    same = lambda k: k in live and live[k] != v.get(k)      # noqa: E731
    return {"id": str(x["owner_id"]), "status": x["status"], "live": x["live"] is not None, "title": v["title"], "rows": facts(v)["rows"],
        "changed": bool(live) and x["draft"] is not None and any(same(k) for k in v), "same_tax": x["same_tax"], "at": x["submitted_at"].isoformat()}


async def seller_decide(conn: AsyncConnection, owner_id: UUID, body: BadgeDecideIn) -> dict:
    rows = await _q(conn, "SELECT core.admin_seller_decide(%s, %s, %s) AS st", (owner_id, body.action, body.reason))
    return {"ok": True, "status": rows[0]["st"]}


class LicenseDecideIn(BadgeDecideIn):
    until: date | None = None      # onayda: belgenin resmi kayittaki son gunu


def _license_row(x: dict) -> dict:
    """Kontrol edilecek belge: numarasi, veren kurum ve (biliniyorsa) resmi sorgu adresi."""
    from app.licenses import doc_of

    return {"id": str(x["id"]), "name": x["owner_name"], "org": x["owner_kind"] == "org", "trade": x["trade"], "label": x["label"], "number": x["number"], "issuer": x["issuer"],
            "until": x["valid_until"].isoformat() if x["valid_until"] else None, "status": x["status"], "url": doc_of(x["type_key"]).get("url"),
            "same": x["same"], "at": x["created_at"].isoformat()}


async def license_decide(conn: AsyncConnection, license_id: UUID, body: LicenseDecideIn) -> dict:
    rows = await _q(conn, "SELECT core.admin_license_decide(%s, %s, %s, %s) AS st", (license_id, body.action, body.reason, body.until))
    return {"ok": True, "status": rows[0]["st"]}


async def claim_decide(conn: AsyncConnection, claim_id: UUID, body: BadgeDecideIn) -> dict:
    """Rehberdeki isletme basvurusu (103): listedeki numara arandi, kod soruldu; ver, reddet ya da geri al."""
    rows = await _q(conn, "SELECT core.admin_claim_decide(%s, %s, %s) AS st", (claim_id, body.action, body.reason))
    return {"ok": True, "status": rows[0]["st"]}


async def signal_decide(conn: AsyncConnection, key: str, body: SignalIn) -> dict:
    """On suzgec sinyalini ac ya da kapat; uygulama en gec katalog yenilemesinde alir."""
    await _q(conn, "SELECT core.admin_signal_decide(%s, %s, %s)", (key, body.action, body.reason))
    return {"ok": True}


async def seed_decide(conn: AsyncConnection, key: str, body: SeedIn) -> dict:
    """Veri tohumu (049): kaynagin onerilen kayitlarini ac ya da kaynagi butun kayitlariyla kapat."""
    rows = await _q(conn, "SELECT core.admin_seed_decide(%s, %s, %s) AS n", (key, body.action, body.reason))
    return {"ok": True, "records": rows[0]["n"]}
