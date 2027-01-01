"""Tek giris noktasi: butce kontrolu + cagri + llm_calls kaydi."""
from __future__ import annotations

import json
import logging
import time
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from app.config import get_settings
from app.db.pool import detached
from app.llm.base import LLMError, LLMProvider
from app.llm.fake import FakeProvider

log = logging.getLogger("n3.llm")
_provider: LLMProvider | None = None


class BudgetExceeded(Exception):
    pass


BUDGET_NOTICE = ("Bugünkü yapay zekâ kullanım hakkın doldu; yarına kadar seçeneklerle ve kayıtlarınla devam "
                 "ediyorum, sohbet yanıtlarım daha kısa olacak.")
# Bu istekte model cagrilmaz (gunluk hak doldu): sohbet ve kart akisi kural tabanli yedek yoldan yurur
offline: ContextVar[bool] = ContextVar("n3_llm_offline", default=False)


# Sistemin kendi basina yaptigi arka plan cagrilari (ekran kurma, SEO metni, baglanti denemesi, ilan sahnesi,
# ilan metni onerisi).
# Kullanicinin "gunluk model kullanimi"ndan sayilmaz; kendi ayri tavanlari vardir ve tavan dolunca
# kural tabanli yola dusulur (kullaniciya hata gosterilmez).
BACKGROUND_PURPOSES: tuple[str, ...] = ("gap_fix", "screen", "seo_text", "check", "scene", "listing_text", "type_places",
                                       "counterpart", "license_hint", "catalog_types", "supply_text", "supply_look", "match", "equation")


def get_provider() -> LLMProvider:
    global _provider
    if _provider is None:
        s = get_settings()
        if s.llm_provider == "deepseek":
            from app.llm.deepseek import DeepSeekProvider
            _provider = DeepSeekProvider(s)
        elif s.llm_provider == "fake":
            _provider = FakeProvider()
        else:
            raise LLMError(f"bilinmeyen saglayici: {s.llm_provider}")
        if _provider.tier == 0:
            log.warning("LLM saglayicisi '%s': yapay zeka KAPALI, kural tabanli cevaplar uretilir "
                        "(.env icinde N3_LLM_PROVIDER=deepseek ve N3_DEEPSEEK_API_KEY ayarlayin)", _provider.name)
        else:
            log.info("LLM saglayicisi: %s", _provider.name)
    return _provider


def set_provider(p: LLMProvider | None) -> None:
    """Testler icin."""
    global _provider
    _provider = p


async def user_calls_today(conn: AsyncConnection, owner_id: UUID) -> int:
    """Kullanicinin kendi istegiyle yapilan (arka plan olmayan) son 24 saatteki model cagrisi sayisi."""
    cur = await conn.execute(
        """SELECT count(*) AS n FROM core.llm_calls
            WHERE owner_id = %s AND created_at > now() - interval '1 day' AND purpose <> ALL(%s)""",
        (owner_id, list(BACKGROUND_PURPOSES)),
    )
    return int((await cur.fetchone())["n"])


async def daily_limit(conn: AsyncConnection, owner_id: UUID) -> int:
    """Kullanicinin 24 saatlik model cagrisi siniri; 0 = sinirsiz. Sinirsiz listede (.env) > yonetici >
    telefonu dogrulanmis hesap > misafir."""
    s = get_settings()
    if str(owner_id) in {x.strip() for x in s.llm_unlimited_owners.split(",") if x.strip()}:
        return 0
    from app.admin import roles as admin_roles  # dongusel ice aktarmayi onler

    if await admin_roles(conn):
        return s.admin_daily_llm_calls
    cur = await conn.execute(
        "SELECT 1 FROM core.identities WHERE owner_id = %s AND kind = 'phone' AND verified_at IS NOT NULL LIMIT 1",
        (owner_id,))
    return s.verified_daily_llm_calls if await cur.fetchone() else s.guest_daily_llm_calls


async def check_budget(conn: AsyncConnection, owner_id: UUID, purpose: str | None = None) -> None:
    s = get_settings()
    if purpose == "scene":
        return      # sahne kisinin degil turundur, ilan sahibinin payindan dusmez; tavani scene_daily_max (088, scene_claim)
    if purpose in BACKGROUND_PURPOSES:
        cur = await conn.execute(
            """SELECT count(*) AS n FROM core.llm_calls
                WHERE owner_id = %s AND created_at > now() - interval '1 day' AND purpose = %s""",
            (owner_id, purpose),
        )
        cap = {"listing_text": s.listing_text_daily_llm_calls, "supply_text": s.supply_text_daily_llm_calls, "supply_look": s.supply_look_daily_llm_calls,
               "match": s.match_daily_llm_calls}.get(purpose, s.background_daily_llm_calls)
        if (await cur.fetchone())["n"] >= cap:
            raise BudgetExceeded("Arka plan model siniri doldu; kural tabanli yola dusulur.")
        return
    limit = await daily_limit(conn, owner_id)
    if limit and await user_calls_today(conn, owner_id) >= limit:
        # Sessizce degil, acikca bildirilir; sohbet kural tabanli yola duser (routes.chat)
        raise BudgetExceeded(BUDGET_NOTICE)


async def call_json(
    conn: AsyncConnection,
    *,
    owner_id: UUID,
    intent_id: UUID | None,
    purpose: str,
    prompt_version: str,
    system: str,
    user: str,
    **options: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    """Modeli cagirir, JSON nesnesi dondurur. Her cagri llm_calls'a yazilir. options: image, max_tokens, timeout_s (base.py).
    Donus: (veri, hata). Ham girdi/cikti (io) varsayilan olarak SAKLANMAZ."""
    if offline.get():
        return None, "model bu istekte kapali (gunluk hak doldu)"
    await check_budget(conn, owner_id, purpose)
    p = get_provider()
    t0 = time.monotonic()
    data: dict | None = None
    err: str | None = None
    status = "ok"
    res = None
    try:
        # Model cevap verirken veritabani baglantisi havuza doner (app/db/pool.py: detached); butce denetimi
        # yukarida, ayni islemde yapildi, boylece hak dolunca istek eskisi gibi tamamen geri alinir.
        res = await detached(conn, lambda: p.complete_json(system, user, purpose=purpose, **options))
        try:
            # Nesneden sonra yazilan fazlalik ve metin icindeki ham satir sonu cevabi gecersiz kilmaz
            data, _ = json.JSONDecoder(strict=False).raw_decode(res.text.strip())
            if not isinstance(data, dict):
                raise ValueError("nesne degil")
        except ValueError as e:
            status, err, data = "invalid_output", f"json: {e}", None
    except LLMError as e:
        status, err = "error", str(e)
    latency = int((time.monotonic() - t0) * 1000)
    if status != "ok":
        log.warning("LLM cagrisi basarisiz: saglayici=%s amac=%s durum=%s hata=%s sure_ms=%s",
                    p.name, purpose, status, err, latency)
    await conn.execute(
        """INSERT INTO core.llm_calls (owner_id, intent_id, purpose, tier, provider, model, prompt_version,
                                       input_tokens, output_tokens, cost_usd, latency_ms, status, error)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (owner_id, intent_id, purpose, p.tier, p.name, res.model if res else None, prompt_version,
         res.input_tokens if res else None, res.output_tokens if res else None,
         res.cost_usd if res else None, latency, status, err),
    )
    return data, err

