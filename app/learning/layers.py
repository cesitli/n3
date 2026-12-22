"""Olculecek katmanlar (Anayasa 16.1 katman merdiveni). Her katman ayni soruyu cevaplar: bu mesaj hangi is yolu,
hangi tur, hassas mi, kullanici vazgeciyor mu. Cevap veremedigi yerde None doner (ust katmana birakir); kapsama
ve dogruluk bu ayrimla olculur.

  RuleLayer   katman 0: bugun uretimde model yokken calisan kurallar (islem sozlugu, katalog kokleri, hassas
              konu sozcukleri). Model cagrilmaz, veritabani gerekmez.
  ModelLayer  katman 3: uretimdeki sohbet istemiyle buyuk model. Her cagri llm_calls'a 'eval' amaciyla yazilir.
              Hassas mesaj gonderilmez (8.2); veri setinden gelen ornekler yurt disindaki modele gonderilmez.

Yerel katmanlar (gomme siniflayici, kucuk model) ayni arayuzle eklenir: name, tier, predict(text) -> Prediction.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from uuid import UUID

from psycopg import AsyncConnection
from pydantic import ValidationError


@dataclass
class Prediction:
    kind: str | None = None        # is yolu; None = bu katman karar vermedi
    type: str | None = None        # katalog turu; None = karar yok
    sensitive: str | None = None   # health | council | association | "none"; None = olcmuyor
    vazgec: bool | None = None
    care: bool | None = None
    skipped: str | None = None     # mesaj bu katmana hic verilmedi (neden)
    error: str | None = None
    cost_usd: float = 0.0
    latency_ms: int = 0


class RuleLayer:
    name = "kural"
    tier = 0

    def predict(self, text: str) -> Prediction:
        from app import catalog
        from app.agent.booking import is_offer_booking
        from app.agent.intents import is_greeting
        from app.agent.split import sensitive_category
        from app.agent.stored import guess
        from app.places.trades import trade_for

        kind = ("smalltalk" if is_greeting(text) else "offer_booking" if is_offer_booking(text)
                else guess(text))
        t = trade_for(text, route=kind) if kind and kind not in ("smalltalk", "offer_booking") else trade_for(text)
        if kind in ("sell_asset", "buy", "rent", "create_listing") and (item := catalog.kind_for(text)):
            t = item
        return Prediction(kind=kind, type=t.key if t and kind != "smalltalk" else None,
                          sensitive=sensitive_category(text) or "none")


class ModelLayer:
    """Uretimdeki ilk tur istemiyle (bos gecmis, kisisel rol) buyuk model."""
    name = "model"

    def __init__(self, conn: AsyncConnection, owner_id: UUID):
        from app.llm.client import get_provider

        self.conn, self.owner_id, self.provider = conn, owner_id, get_provider()
        self.tier = self.provider.tier

    def _context(self, text: str) -> str:
        from app.agent import navigate
        from app.agent.intents import _model_context
        from app.agent.roles import PERSONAL_LABEL
        from app.signals import detect, for_model

        ctx = _model_context(None, text, None)
        ctx["gidilecekler"] = navigate.for_model()
        if found := detect(text):
            ctx["on_sinyaller"] = for_model(found)
        ctx["roller"] = [PERSONAL_LABEL]
        return json.dumps(ctx, ensure_ascii=False)

    async def _log(self, status: str, res, err: str | None, latency: int) -> None:
        from app.agent import prompts

        await self.conn.execute(
            """INSERT INTO core.llm_calls (owner_id, purpose, tier, provider, model, prompt_version, input_tokens,
                                           output_tokens, cost_usd, latency_ms, status, error)
               VALUES (%s,'eval',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (self.owner_id, self.provider.tier, self.provider.name, res.model if res else None,
             prompts.converse_version(), res.input_tokens if res else None, res.output_tokens if res else None,
             res.cost_usd if res else None, latency, status, (err or "")[:500] or None))

    async def predict(self, text: str, *, source: str = "gold", sensitive: bool = False) -> Prediction:
        from app.agent import prompts
        from app.agent.intents import TurnOut
        from app.agent.split import sensitive_category
        from app.llm.base import LLMError
        from app.llm.redact import has_sensitive

        if sensitive or sensitive_category(text) or has_sensitive(text):
            return Prediction(skipped="hassas: modele gonderilmez")
        if source != "gold" and self.tier >= 3:
            return Prediction(skipped="veri seti ornegi yurt disindaki modele gonderilmez")
        user, err, total, ms = self._context(text), None, 0.0, 0
        for attempt in range(2):   # uretimdeki gibi bir kez yeniden
            msg = user if attempt == 0 else f"{user}\n\nOnceki cikti gecersizdi, duzelt: {err}"
            t0, res, status = time.monotonic(), None, "ok"
            try:
                res = await self.provider.complete_json(prompts.converse_system(), msg, purpose="eval")
                data = json.loads(res.text)
                out = TurnOut.model_validate(data)
            except (LLMError, ValueError, ValidationError) as e:
                status = "error" if isinstance(e, LLMError) else "invalid_output"
                err, out = str(e)[:500], None
            latency = int((time.monotonic() - t0) * 1000)
            ms += latency
            total += float(res.cost_usd or 0) if res else 0.0
            await self._log(status, res, err if status != "ok" else None, latency)
            if out is not None:
                return Prediction(kind=out.kind, vazgec=out.vazgec, care=out.care, cost_usd=total, latency_ms=ms)
        return Prediction(error=err, cost_usd=total, latency_ms=ms)
