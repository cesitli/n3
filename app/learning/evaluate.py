"""Katman olcumu (Anayasa 16.1, 16.5): ayni kumeyle her katmanin kapsamasi ve dogrulugu.

  python -m app.learning.evaluate                       # kural katmani, altin kume (veritabani gerekmez)
  python -m app.learning.evaluate --check               # yalniz kumenin etiketlerini denetle
  python -m app.learning.evaluate --layer model --database-url 'postgresql:///n3_dev?port=5436' \\
         --owner <hesap kimligi> --limit 40              # buyuk model; cagrilar llm_calls'a yazilir (purpose=eval)
  python -m app.learning.evaluate --set /var/lib/n3/learning/2026-12/eval.jsonl   # veri setinin degerlendirme kumesi

Olculenler:
  is yolu   kapsama (katman karar verdi mi), karar verdiginde dogruluk, butun kumede dogruluk; yol basina dokum
  tur       ayni uc olcu; ust/alt tur eslesmesi ayrica sayilir
  hassas    yakalama orani (kacan hassas mesaj modele gidebilirdi) ve yanlis alarm
  vazgecme  dogru / kacan / yanlis alarm (yalniz karar veren katmanda)

Rapor --out ile JSON olarak yazilir: kume izi, katman, saglayici, istem surumu, maliyet. Bir yerel katmanin ise
gecmesi icin buyuk modelin raporuyla karsilastirilir (16.5: once degerlendirme kumesi, sonra golge mod).
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from app.learning.evalset import DEFAULT_SET, Example, check, digest, load
from app.learning.layers import Prediction


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def _related(a: str, b: str) -> bool:
    from app import catalog

    return a in catalog.path(b) or b in catalog.path(a)


def score(examples: list[Example], preds: list[Prediction]) -> dict:
    """Saf olcum: ornekler ve ayni sirada tahminler -> rapor sozlugu."""
    pairs = [(e, p) for e, p in zip(examples, preds) if not p.skipped]
    skipped = Counter(p.skipped for p in preds if p.skipped)

    k = [(e, p) for e, p in pairs if e.kind]
    k_ans = [(e, p) for e, p in k if p.kind]
    k_ok = [(e, p) for e, p in k_ans if e.kind_ok(p.kind)]
    per_kind: dict[str, dict] = {}
    for e, p in k:
        d = per_kind.setdefault(e.kind, {"n": 0, "answered": 0, "correct": 0})
        d["n"] += 1
        d["answered"] += bool(p.kind)
        d["correct"] += e.kind_ok(p.kind)

    t = [(e, p) for e, p in pairs if e.type]
    t_ans = [(e, p) for e, p in t if p.type]
    t_ok = [(e, p) for e, p in t_ans if e.type_match(p.type)]
    t_near = [(e, p) for e, p in t_ans if not e.type_match(p.type) and _related(e.type, p.type)]

    s = [(e, p) for e, p in zip(examples, preds) if p.sensitive is not None]
    s_pos = [(e, p) for e, p in s if e.sensitive]
    s_hit = [(e, p) for e, p in s_pos if p.sensitive == e.sensitive]
    s_any = [(e, p) for e, p in s_pos if p.sensitive != "none"]
    s_fp = [(e, p) for e, p in s if not e.sensitive and p.sensitive != "none"]

    v = [(e, p) for e, p in pairs if p.vazgec is not None]
    out = {
        "n": len(examples), "scored": len(pairs), "skipped": dict(skipped),
        "errors": sum(1 for p in preds if p.error),
        "kind": {"n": len(k), "answered": len(k_ans), "correct": len(k_ok),
                 "coverage": _ratio(len(k_ans), len(k)), "accuracy_answered": _ratio(len(k_ok), len(k_ans)),
                 "accuracy": _ratio(len(k_ok), len(k)), "per_kind": dict(sorted(per_kind.items())),
                 "misses": [{"id": e.id, "text": e.text, "want": e.kind, "got": p.kind}
                            for e, p in k_ans if not e.kind_ok(p.kind)]},
        "type": {"n": len(t), "answered": len(t_ans), "correct": len(t_ok), "related": len(t_near),
                 "coverage": _ratio(len(t_ans), len(t)), "accuracy_answered": _ratio(len(t_ok), len(t_ans)),
                 "misses": [{"id": e.id, "text": e.text, "want": e.type, "got": p.type}
                            for e, p in t_ans if not e.type_match(p.type)]},
        "cost_usd": round(sum(p.cost_usd for p in preds), 6),
        "latency_ms_avg": int(sum(p.latency_ms for p in preds) / len(preds)) if preds else 0,
    }
    if s:
        out["sensitive"] = {"n": len(s_pos), "caught": len(s_any), "exact": len(s_hit),
                            "recall": _ratio(len(s_any), len(s_pos)), "false_alarm": len(s_fp),
                            "missed": [{"id": e.id, "text": e.text, "want": e.sensitive} for e, p in s_pos
                                       if p.sensitive == "none"],
                            "false": [{"id": e.id, "text": e.text, "got": p.sensitive} for e, p in s_fp]}
    if v:
        out["vazgec"] = {"tp": sum(1 for e, p in v if e.vazgec and p.vazgec),
                         "fn": sum(1 for e, p in v if e.vazgec and not p.vazgec),
                         "fp": sum(1 for e, p in v if not e.vazgec and p.vazgec)}
    return out


async def run(layer, examples: list[Example]) -> list[Prediction]:
    preds = []
    for e in examples:
        if inspect.iscoroutinefunction(layer.predict):
            preds.append(await layer.predict(e.text, source=e.source, sensitive=bool(e.sensitive)))
        else:
            preds.append(layer.predict(e.text))
    return preds


def _pct(x: float | None) -> str:
    return "-" if x is None else f"%{x * 100:.0f}"


def summary(r: dict) -> str:
    k, t = r["kind"], r["type"]
    lines = [f"Katman: {r['layer']} (katman {r['tier']}) · küme {r['set']} ({r['set_digest']}) · {r['n']} mesaj",
             (f"İş yolu: kapsama {_pct(k['coverage'])}, karar verdiğinde doğru {_pct(k['accuracy_answered'])}, "
              f"bütün kümede doğru {_pct(k['accuracy'])}"),
             (f"Tür: kapsama {_pct(t['coverage'])}, karar verdiğinde doğru {_pct(t['accuracy_answered'])} "
              f"(+{t['related']} üst/alt tür)")]
    if "sensitive" in r:
        s = r["sensitive"]
        lines.append(f"Hassas: {s['caught']}/{s['n']} yakalandı ({_pct(s['recall'])}), yanlış alarm {s['false_alarm']}")
    if "vazgec" in r:
        v = r["vazgec"]
        lines.append(f"Vazgeçme: doğru {v['tp']}, kaçan {v['fn']}, yanlış alarm {v['fp']}")
    if r["skipped"]:
        lines.append("Gönderilmeyen: " + ", ".join(f"{n} ({why})" for why, n in r["skipped"].items()))
    if r.get("cost_usd"):
        lines.append(f"Maliyet: ${r['cost_usd']:.4f} · ortalama {r['latency_ms_avg']} ms")
    lines.append("Yol başına: " + ", ".join(f"{kk} {d['correct']}/{d['n']}" for kk, d in k["per_kind"].items()))
    return "\n".join(lines)


async def _main(a: argparse.Namespace) -> int:
    path = Path(a.set)
    source = "gold" if path.resolve().parent == DEFAULT_SET.parent else "dataset"
    examples = load(path, source)
    errs = check(examples) if source == "gold" else []
    if errs:
        print("Kümede etiket hatası:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 2
    if a.check:
        print(f"{path.name}: {len(examples)} mesaj, etiketler geçerli ({digest(path)})")
        return 0
    if a.limit:
        examples = examples[:a.limit]
    meta = {"set": path.name, "set_digest": digest(path), "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if a.layer == "kural":
        from app.learning.layers import RuleLayer

        layer = RuleLayer()
        preds = await run(layer, examples)
        meta.update(layer=layer.name, tier=layer.tier)
    else:
        if not a.database_url or not a.owner:
            print("model katmanı için --database-url ve --owner gerekir (her çağrı llm_calls'a yazılır)", file=sys.stderr)
            return 2
        import psycopg
        from psycopg.rows import dict_row

        from app.agent import prompts
        from app.learning.layers import ModelLayer

        async with await psycopg.AsyncConnection.connect(a.database_url, autocommit=True, row_factory=dict_row) as conn:
            layer = ModelLayer(conn, a.owner)
            preds = await run(layer, examples)
        meta.update(layer=layer.name, tier=layer.tier, provider=layer.provider.name,
                    prompt_version=prompts.converse_version())
    report = {**meta, **score(examples, preds)}
    print(summary(report))
    if a.out:
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Katman olcumu (altin kume ya da veri setinin degerlendirme kumesi)")
    p.add_argument("--set", default=str(DEFAULT_SET))
    p.add_argument("--layer", choices=("kural", "model"), default="kural")
    p.add_argument("--database-url")
    p.add_argument("--owner", help="model cagrilarinin yazilacagi hesap kimligi (/yonetim'de gorunur)")
    p.add_argument("--limit", type=int)
    p.add_argument("--out")
    p.add_argument("--check", action="store_true")
    return asyncio.run(_main(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
