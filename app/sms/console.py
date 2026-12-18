"""Gelistirme saglayicisi: SMS gondermez, metni gunluge yazar. Canlida kullanmayin."""
from __future__ import annotations

import logging
import secrets

log = logging.getLogger("n3.sms")


class ConsoleSms:
    name = "console"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []  # testler son mesaji buradan okur

    async def send(self, to_e164: str, text: str) -> str:
        self.sent.append((to_e164, text))
        del self.sent[:-50]
        log.warning("SMS (console) %s***%s: %s", to_e164[:5], to_e164[-2:], text)
        return "console-" + secrets.token_hex(4)
