"""Sayfa gorselleri (086) ve ilan resimleri (093): JPEG yapisini denetler, ust veriyi atar.

Tarayici gorseli kirpar, kucultur ve JPEG olarak gonderir; ama gelen dosyaya guvenilmez. Burada dosya parcalarina ayrilir
ve yalniz goruntu icin gerekenler yeniden yazilir: EXIF (konum, cihaz, tarih), XMP, yorum ve dosya sonuna eklenen her sey
atilir. Goruntu acilmaz (decode edilmez); olcu ve boyut sinirlari vardir. Ek kutuphane gerekmez.
"""
from __future__ import annotations

import re
from uuid import UUID

KINDS = ("logo", "cover", "item")
MAX_BYTES = 400 * 1024          # core.page_images ile ayni
MAX_SIDE, MIN_SIDE = 1600, 32
ID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
BAD = "Görsel okunamadı. JPEG, PNG ya da WebP bir görsel seç."

_SOF = {0xC0, 0xC1, 0xC2}       # baseline, extended, progressive (tarayicilarin cizdigi)
_KEEP = _SOF | {0xC4, 0xDB, 0xDD, 0xDA}   # Huffman, nicemleme, yeniden baslatma araligi, tarama


# Adres: /gorsel/<ne oldugu>-<kimlik>.jpg. Kaydi bulan yalniz sondaki kimliktir; bastaki sozcukler arama motoru icindir (13.13).
PATH_PATTERN = rf"^/gorsel/(?:[a-z0-9]+-)*{ID_PATTERN[1:-1]}\.jpg$"
_NAMED = re.compile(rf"(?:[a-z0-9]+-)*({ID_PATTERN[1:-1]})")


def path(image_id: str, slug: str = "") -> str:
    return f"/gorsel/{slug + '-' if slug else ''}{image_id}.jpg"


def parse_name(name: str) -> UUID | None:
    """Adresteki dosya adindan (uzantisiz) gorsel kimligi; uymuyorsa None."""
    m = _NAMED.fullmatch(name)
    return UUID(m.group(1)) if m else None


def clean_jpeg(data: bytes) -> bytes:
    """Denetlenmis, ust verisiz JPEG. Yapisi bozuksa, cok buyukse ya da JPEG degilse ValueError."""
    if len(data) > MAX_BYTES:
        raise ValueError("Görsel çok büyük.")
    if data[:2] != b"\xff\xd8":
        raise ValueError(BAD)
    out, i, n, size, scans = bytearray(b"\xff\xd8"), 2, len(data), None, 0
    while True:
        while i + 1 < n and data[i] == 0xFF and data[i + 1] == 0xFF:   # dolgu
            i += 1
        if i + 1 >= n or data[i] != 0xFF:
            raise ValueError(BAD)
        m = data[i + 1]
        if m == 0xD9:   # son: arkasina eklenen her sey atilir
            break
        if i + 4 > n:
            raise ValueError(BAD)
        end = i + 2 + int.from_bytes(data[i + 2:i + 4], "big")
        if end < i + 4 or end > n:
            raise ValueError(BAD)
        seg = data[i:end]
        if m in _SOF:
            if size or len(seg) < 10:
                raise ValueError(BAD)
            size = (int.from_bytes(seg[7:9], "big"), int.from_bytes(seg[5:7], "big"))
            if not all(MIN_SIDE <= x <= MAX_SIDE for x in size):
                raise ValueError("Görselin ölçüsü uygun değil.")
        elif m not in _KEEP and not 0xE0 <= m <= 0xEF and m != 0xFE:
            raise ValueError(BAD)
        # Adobe isareti renk donusumunu soyler (12 bayt); baska hicbir APPn ve yorum kalmaz
        if m in _KEEP:
            out += seg
        elif m == 0xEE and seg[4:9] == b"Adobe" and len(seg) >= 16:
            out += b"\xff\xee\x00\x0e" + seg[4:16]
        i = end
        if m == 0xDA:
            if not size:
                raise ValueError(BAD)
            scans += 1
            start = i
            while i + 1 < n and not (data[i] == 0xFF and data[i + 1] != 0 and not 0xD0 <= data[i + 1] <= 0xD7):
                i += 1
            if i + 1 >= n:
                raise ValueError(BAD)
            out += data[start:i]
    if not scans:
        raise ValueError(BAD)
    return bytes(out + b"\xff\xd9")
