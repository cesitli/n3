"""DeepSeek saglayicisi (OpenAI uyumlu /chat/completions, JSON cikti modu).

Dusunme modu acik kalir (saglayicinin varsayilani). Dusunme tokenleri cikti sinirina sayildigi icin sinir genis
tutulur (N3_DEEPSEEK_MAX_TOKENS); cevap yine de sinira dayanirsa (finish_reason=length) JSON yarim kalir, bu yuzden
bir kez yeniden denenir. Asiri yukte (HTTP 429 / 503) da bir kez kisa bir beklemeyle yeniden denenir.
"""
from __future__ import annotations

import asyncio
import base64
import random

import httpx

from app.config import Settings
from app.llm.base import LLMError, LLMResult

# Yeniden denenecek gecici durumlar: hesap basina eszamanli istek siniri (429), sunucu yogun (503)
_RETRY_STATUS = (429, 503)


class DeepSeekProvider:
    name = "deepseek"
    tier = 3

    def __init__(self, s: Settings):
        if not s.deepseek_api_key:
            raise LLMError("N3_DEEPSEEK_API_KEY tanimli degil")
        self._s = s
        # httpx varsayilani 100 baglantidir; dusunme modunda bir cagri saniyelerce surdugu icin isci basina
        # eszamanli cagri sayisi bunu asabilir (kuyrukta beklemek de zaman asimina sayilir).
        n = max(1, s.llm_max_connections)
        self._client = httpx.AsyncClient(
            base_url=s.deepseek_base_url.rstrip("/"),
            timeout=s.llm_timeout_s,
            limits=httpx.Limits(max_connections=n, max_keepalive_connections=min(n, 100)),
            headers={"Authorization": f"Bearer {s.deepseek_api_key}"},
        )

    async def _post(self, body: dict, timeout_s: float | None = None) -> dict:
        for attempt in (1, 2):
            try:
                r = await self._client.post("/chat/completions", json=body, timeout=timeout_s or self._s.llm_timeout_s)
                r.raise_for_status()
                return r.json()
            except httpx.HTTPStatusError as e:
                if attempt == 1 and e.response.status_code in _RETRY_STATUS:
                    await asyncio.sleep(random.uniform(0.5, 1.5))
                    continue
                # Govde yazilmaz (anahtar/icerik sizmasin); durum kodu teshis icin yeterli (401: anahtar, 402: bakiye)
                raise LLMError(f"deepseek: HTTP {e.response.status_code}") from e
            except (httpx.HTTPError, ValueError) as e:
                raise LLMError(f"deepseek: {type(e).__name__}") from e
        raise LLMError("deepseek: yeniden deneme basarisiz")  # ulasilmaz

    async def complete_json(self, system: str, user: str, *, purpose: str, image: bytes | list[bytes] | None = None,
                            max_tokens: int | None = None, timeout_s: float | None = None, think: bool = True) -> LLMResult:
        limit = max_tokens or self._s.deepseek_max_tokens
        pics = [] if image is None else [image] if isinstance(image, bytes) else image
        said: str | list[dict] = user if not pics else [
            *({"type": "image_url", "image_url": {"url": f"data:image/{'jpeg' if p[:2].hex() == 'ffd8' else 'png'};base64," + base64.b64encode(p).decode()}} for p in pics),
            {"type": "text", "text": user}]
        body = {
            "model": self._s.deepseek_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": said}],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": limit,
            "stream": False,
        }
        if not think:                        # basit esleme isleri: dusunmeden, bir saniyede cevap
            body["thinking"] = {"type": "disabled"}
        tin = tout = 0
        counted = False
        for attempt in (1, 2):
            data = await self._post(body, timeout_s)
            usage = data.get("usage") or {}
            if usage.get("prompt_tokens") is not None and usage.get("completion_tokens") is not None:
                tin += usage["prompt_tokens"]
                tout += usage["completion_tokens"]
                counted = True
            try:
                choice = data["choices"][0]
                text = choice["message"]["content"] or ""
            except (KeyError, IndexError, TypeError) as e:
                raise LLMError(f"deepseek: {type(e).__name__}") from e
            if choice.get("finish_reason") != "length":
                break
            if attempt == 2:
                # Iki kez sinira dayandi: yarim JSON dondurulmez, cagiran kural tabanli yola duser
                raise LLMError(f"deepseek: cevap {limit} token sinirinda kesildi")
        cost = None
        if counted:
            cost = (tin * self._s.deepseek_price_in_per_m + tout * self._s.deepseek_price_out_per_m) / 1_000_000
        return LLMResult(text=text, provider=self.name, model=data.get("model", self._s.deepseek_model),
                         input_tokens=tin if counted else None, output_tokens=tout if counted else None,
                         cost_usd=cost)

    async def aclose(self) -> None:
        await self._client.aclose()
