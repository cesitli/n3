"""DeepSeek saglayicisi (OpenAI uyumlu /chat/completions, JSON cikti modu)."""
from __future__ import annotations

import httpx

from app.config import Settings
from app.llm.base import LLMError, LLMResult


class DeepSeekProvider:
    name = "deepseek"
    tier = 3

    def __init__(self, s: Settings):
        if not s.deepseek_api_key:
            raise LLMError("N3_DEEPSEEK_API_KEY tanimli degil")
        self._s = s
        self._client = httpx.AsyncClient(
            base_url=s.deepseek_base_url.rstrip("/"),
            timeout=s.llm_timeout_s,
            headers={"Authorization": f"Bearer {s.deepseek_api_key}"},
        )

    async def complete_json(self, system: str, user: str, *, purpose: str) -> LLMResult:
        body = {
            "model": self._s.deepseek_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": 1500,
            "stream": False,
        }
        try:
            r = await self._client.post("/chat/completions", json=body)
            r.raise_for_status()
            data = r.json()
            text = data["choices"][0]["message"]["content"] or ""
        except httpx.HTTPStatusError as e:
            # Govde yazilmaz (anahtar/icerik sizmasin); durum kodu teshis icin yeterli (401: anahtar, 402: bakiye)
            raise LLMError(f"deepseek: HTTP {e.response.status_code}") from e
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            raise LLMError(f"deepseek: {type(e).__name__}") from e
        usage = data.get("usage") or {}
        tin, tout = usage.get("prompt_tokens"), usage.get("completion_tokens")
        cost = None
        if tin is not None and tout is not None:
            cost = (tin * self._s.deepseek_price_in_per_m + tout * self._s.deepseek_price_out_per_m) / 1_000_000
        return LLMResult(text=text, provider=self.name, model=data.get("model", self._s.deepseek_model),
                         input_tokens=tin, output_tokens=tout, cost_usd=cost)

    async def aclose(self) -> None:
        await self._client.aclose()
