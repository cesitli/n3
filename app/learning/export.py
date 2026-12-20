"""Anonim veri setini disari yazar (Anayasa 16.3). Uygulama rolleri veri setini okuyamaz; bu komut yonetici
baglantisiyla (veritabani sahibi ya da postgres) calisir ve depo disina yazar.

  sudo -u postgres python -m app.learning.export --database-url 'postgresql:///n3_dev?port=5436' \\
       --out /var/lib/n3/learning/2026-12

Cikti (klasor 0700, dosyalar 0600):
  classify_train.jsonl  is ornekleri: metin, yol, tur, sonuc, confirmed (egitim)
  classify_eval.jsonl   ayni bicim + id; yalniz confirmed kayitlarin yolu etikettir. evaluate --set ile olculur
  chat_train.jsonl / chat_eval.jsonl   isten bagimsiz sohbet ciftleri
  manifest.json         sayilar, ornek surumleri, altin kume izi, tarih

Ayni metin iki kumede bulunmaz; altin kumedeki (evals/) metinler egitime hic girmez (dataset.separate).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from app.learning import dataset
from app.learning.evalset import DEFAULT_SET, ROOT, digest, load, valid_kinds


def build(rows: list[dict]) -> dict:
    """rows: [{split, month, sample}] -> {dosya adi: kayitlar, "manifest": ...}"""
    cls, chat, versions = [], [], Counter()
    for r in rows:
        c, p = dataset.records(r["sample"], r["split"], r.get("month"))
        cls += c
        chat += p
        versions[str((r["sample"] or {}).get("v"))] += 1
    held = {dataset.norm(e.text) for e in load(DEFAULT_SET)}
    c_tr, c_ev, c_stat = dataset.separate(cls, held)
    h_tr, h_ev, h_stat = dataset.separate(chat, held)
    kinds = valid_kinds()
    for i, r in enumerate(c_ev, 1):
        r["id"], r["source"] = f"d{i:05d}", "dataset"
        if not r.get("confirmed") or r.get("kind") not in kinds:
            r.pop("kind", None)
    return {
        "classify_train.jsonl": c_tr, "classify_eval.jsonl": c_ev, "chat_train.jsonl": h_tr, "chat_eval.jsonl": h_ev,
        "manifest": {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "samples": len(rows),
            "sample_versions": dict(versions), "gold_set": DEFAULT_SET.name, "gold_digest": digest(DEFAULT_SET),
            "classify": {"train": len(c_tr), "eval": len(c_ev), "confirmed_train": sum(bool(r.get("confirmed")) for r in c_tr),
                         **c_stat, "kinds_train": dict(Counter(r.get("kind") for r in c_tr if r.get("confirmed")))},
            "chat": {"train": len(h_tr), "eval": len(h_ev), **h_stat},
        },
    }


def write(out: Path, files: dict) -> None:
    out = out.resolve()
    if out == ROOT or ROOT in out.parents:
        raise SystemExit("veri seti depo icine yazilmaz (yanlislikla commit edilmesin); --out depo disinda olmali")
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    for name, rows in files.items():
        p = out / ("manifest.json" if name == "manifest" else name)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if name == "manifest":
                json.dump(rows, f, ensure_ascii=False, indent=1)
            else:
                f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Anonim veri setini egitim/degerlendirme dosyalari olarak yazar")
    ap.add_argument("--database-url", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(a.database_url, row_factory=dict_row) as c:
        rows = c.execute("""SELECT split, to_char(month, 'YYYY-MM') AS month, sample
                              FROM core.learning_samples ORDER BY id""").fetchall()
    files = build(rows)
    write(Path(a.out), files)
    m = files["manifest"]
    print(f"{m['samples']} örnek -> sınıflama {m['classify']['train']} eğitim / {m['classify']['eval']} değerlendirme, "
          f"sohbet {m['chat']['train']} / {m['chat']['eval']} ({a.out})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
