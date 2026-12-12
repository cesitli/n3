"""Hassas isler icin yerel (modelsiz) kartlar (Anayasa 8.2, 16.1 katman 0).

Riza verilmis ozel nitelikli islerde metin dis modele gitmez. Konu burada kuralla taninir ve
o konuya uygun somut secenekli kart cekirdekte kurulur. Kart yine CardEnvelope dogrulamasindan gecer.
"""
from __future__ import annotations

import re

from app.cards.schema import ModelCardDraft

_WHEN = {"type": "single_select", "id": "when", "label": "Ne zaman?", "required": True, "allow_other": False,
         "options": [{"id": "today", "label": "Bugün"}, {"id": "this_week", "label": "Bu hafta"},
                     {"id": "flexible", "label": "Acelem yok"}]}
_AREA = {"type": "location", "id": "area", "label": "Nerede?", "required": True, "radius_options": [5, 10, 25]}


def _sel(id_: str, label: str, opts: list[str], required: bool = True) -> dict:
    return {"type": "single_select", "id": id_, "label": label, "required": required, "allow_other": True,
            "options": [{"id": f"o{i}", "label": o} for i, o in enumerate(opts)]}


_TOPICS: list[tuple[re.Pattern, dict]] = [
    (re.compile(r"\b(diş|dişçi|disci|ortodont)", re.IGNORECASE), {
        "title": "Diş kliniği için birkaç soru",
        "components": [
            _sel("who", "Kimin için?", ["Kendim", "Çocuğum", "Eşim", "Başka biri"]),
            _sel("need", "Ne gerekiyor?", ["Kontrol ve temizlik", "Ağrı / acil", "Dolgu", "Tel (ortodonti)",
                                          "Diş çekimi", "Kanal tedavisi"]),
            _WHEN, _AREA]}),
    (re.compile(r"\b(göz|goz|gözlük|gozluk)", re.IGNORECASE), {
        "title": "Göz muayenesi için birkaç soru",
        "components": [_sel("who", "Kimin için?", ["Kendim", "Çocuğum", "Eşim", "Başka biri"]),
                       _sel("need", "Ne gerekiyor?", ["Kontrol", "Gözlük / lens", "Ağrı / kızarıklık"]),
                       _WHEN, _AREA]}),
    (re.compile(r"\b(meclis|muhtar|milletvekil|siyasi|etüd|etüt|etud)", re.IGNORECASE), {
        "title": "Bu iş için birkaç soru",
        "components": [_sel("need", "Ne lazım?", ["Belge inceleme desteği", "Yol etüdü / mühendislik",
                                                 "Hukuki görüş", "Toplantı organizasyonu"]),
                       _WHEN, _AREA]}),
    (re.compile(r"\b(dernek|vakıf|vakif|yardım|yardim|kermes)", re.IGNORECASE), {
        "title": "Organizasyon için birkaç soru",
        "components": [_sel("need", "Ne tür bir organizasyon?", ["Gıda yardımı", "Giyim yardımı", "Eğitim bursu",
                                                                "Kermes / etkinlik"]),
                       {"type": "range", "id": "people", "label": "Kaç kişiye ulaşılacak?", "required": False,
                        "min": 10, "max": 1000, "step": 10, "unit": "kişi"},
                       _WHEN, _AREA]}),
]

_HEALTH_GENERIC = {
    "title": "Doğru yere yönlendirmem için birkaç soru",
    "components": [_sel("who", "Kimin için?", ["Kendim", "Çocuğum", "Eşim", "Başka biri"]),
                   _sel("field", "Hangi alanda?", ["Diş", "Göz", "Çocuk doktoru", "Fizik tedavi", "Psikolog",
                                                  "Genel muayene"]),
                   _WHEN, _AREA]}

LOCAL_REPLY = "Bu konuyu yapay zekâya göndermeden, birkaç seçenekle ilerliyoruz."


def local_draft(text: str) -> ModelCardDraft:
    body = next((b for rx, b in _TOPICS if rx.search(text or "")), _HEALTH_GENERIC)
    return ModelCardDraft.model_validate(
        {**body, "actions": [{"id": "next", "kind": "submit", "label": "Devam"}]})
