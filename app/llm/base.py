"""LLM soyutlamasi (Anayasa 16.7): tum model cagrilari bu arayuzden gecer."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    raw: dict = field(default_factory=dict)


class LLMError(Exception):
    pass


class LLMProvider(Protocol):
    name: str
    tier: int  # Anayasa 16.1 katman merdiveni (0 kural ... 3 buyuk model)

    async def complete_json(self, system: str, user: str, *, purpose: str) -> LLMResult:
        """JSON nesnesi donduren tamamlama."""
        ...
