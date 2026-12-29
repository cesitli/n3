"""Metni vektore ceviren model: multilingual-e5-large'in kucultulmus hali (ONNX, MIT lisansi). Sunucuda calisir, metin disari gitmez.

  python -m app.meaning.model      # dosyalari indirir (550 MB, bir kez) ve modeli bu makinede dener

Bellek yaklasik 1,2 GB; yalniz arka plan gorevi yukler, site surecleri yuklemez. Baska bir modele gecmek icin NAME, dosyalar ve
onekler degisir; eski vektorler kendiliginden yeniden yazilir (core.listing_vectors_reset).
"""
from __future__ import annotations

import hashlib
import logging
import os
import sys
import time
from pathlib import Path

import httpx

from app.config import get_settings

log = logging.getLogger("n3.meaning")

NAME, SIZE = "e5-large-q8/1", 1024
_BASE = "https://huggingface.co/intfloat/multilingual-e5-large/resolve/3d7cfbdacd47fdda877c5cd8a79fbcc4f2a574f3/onnx/"
FILES = {"model_qint8_avx512_vnni.onnx": "46f5d13dba7ade0160c67d346087d870162950882be17ff9319f873cf6fedff1",
         "tokenizer.json": "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626"}
NEED, LISTING = "query: ", "passage: "      # modelin egitildigi onekler
TOKENS = 512               # modelin okuyabildigi en uzun metin; aciklamanin tamami (127)


def folder() -> Path:
    return Path(get_settings().meaning_dir).expanduser()


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def ready() -> bool:
    return all((folder() / f).exists() for f in FILES)


def download() -> None:
    folder().mkdir(parents=True, exist_ok=True)
    for name, sha in FILES.items():
        to = folder() / name
        if to.exists() and _sha(to) == sha:
            continue
        part = to.with_suffix(".indiriliyor")
        with httpx.stream("GET", _BASE + name, follow_redirects=True, timeout=60) as r:
            r.raise_for_status()
            with part.open("wb") as f:
                for b in r.iter_bytes(1 << 20):
                    f.write(b)
        if _sha(part) != sha:
            part.unlink()
            raise RuntimeError(f"{name}: indirilen dosya bozuk, yeniden deneyin")
        os.replace(part, to)


class Encoder:
    def __init__(self, threads: int = 1):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np = np
        self.tok = Tokenizer.from_file(str(folder() / "tokenizer.json"))
        self.tok.enable_truncation(TOKENS)
        o = ort.SessionOptions()
        o.intra_op_num_threads = threads          # iki islemcili sunucuda biri siteye kalsin
        o.inter_op_num_threads = 1
        self.run = ort.InferenceSession(str(folder() / "model_qint8_avx512_vnni.onnx"), o, providers=["CPUExecutionProvider"]).run

    def vector(self, text: str) -> list[float]:
        ids = self.np.array([self.tok.encode(text).ids], dtype=self.np.int64)
        v = self.run(None, {"input_ids": ids, "attention_mask": self.np.ones_like(ids)})[0][0].mean(0)
        return (v / self.np.linalg.norm(v)).tolist()


def literal(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.5f}" for x in v) + "]"


# Makine denemesi: kucultulmus model bazi eski islemcilerde yanlis sayi uretebilir. Her ihtiyacin karsiligi kendi satirindadir.
_PAIRS = (("evi taşıyacağız, eşyamız çok", "Evden eve nakliyat"), ("kapıda kaldım anahtar içeride", "Çilingir, kilit değiştirme"),
          ("kedim yemek yemiyor", "Veteriner kliniği"), ("telefonumun ekranı kırıldı", "Cep telefonu tamiri"), ("dişim ağrıyor", "Diş hekimi, dolgu"))


def self_test(e: Encoder) -> bool:
    need, offer = [e.vector(NEED + a) for a, _ in _PAIRS], [e.vector(LISTING + b) for _, b in _PAIRS]
    best = [max(range(len(offer)), key=lambda j: sum(x * y for x, y in zip(n, offer[j], strict=True))) for n in need]
    return best == list(range(len(_PAIRS)))


def main() -> int:
    download()
    e, t = Encoder(), time.monotonic()
    ok = self_test(e)
    ms = (time.monotonic() - t) * 1000 / (2 * len(_PAIRS))
    print(f"Model hazır: {folder()}\nBir cümle: {ms:.0f} ms\nDeneme: {'geçti' if ok else 'GEÇMEDİ, bu işlemcide yanlış sonuç veriyor; görevi başlatmayın'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
