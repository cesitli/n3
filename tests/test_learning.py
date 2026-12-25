"""Yerel model 1. asama (052, app/learning): altin kume, katman olcumu, anonim veri setinin disa aktarimi.

Altin kume gecerli etiketlerle durur; kural katmani hicbir hassas mesaji kacirmaz. Model katmani hassas
mesaji ve veri setinden gelen ornegi yurt disindaki modele gondermez; her cagrisi llm_calls'a yazilir.
Egitim ve degerlendirme kumeleri ayrik kalir: ayni metin iki kumede ve altin kumedeki metin egitimde bulunmaz.
"""
import json
import stat
from pathlib import Path

import pytest

from app.learning import dataset, evaluate, export
from app.learning.evalset import DEFAULT_SET, Example, check, load
from app.learning.layers import ModelLayer, Prediction, RuleLayer


def test_gold_set_valid_and_covers_every_route():
    from app.actions import routes

    ex = load()
    assert len(ex) >= 140 and check(ex) == []
    kinds = {e.kind for e in ex}
    assert set(routes()) <= kinds and {"offer_booking", "smalltalk", "unclear"} <= kinds
    assert sum(1 for e in ex if e.sensitive) >= 10 and any(e.vazgec for e in ex) and any(e.care for e in ex)


def test_check_catches_bad_labels():
    bad = [Example("a", "x", kind="yok_boyle"), Example("a", "y", kind="buy", type="yok_tur"),
           Example("b", "X ", kind="buy", sensitive="din")]
    errs = check(bad)
    assert any("bilinmeyen yol" in e for e in errs) and any("katalogda olmayan" in e for e in errs)
    assert any("kimlik yineleniyor" in e for e in errs) and any("hassas" in e for e in errs)
    assert any("ayni metin" in e for e in errs)


async def test_rule_layer_baseline():
    ex = load()
    r = evaluate.score(ex, await evaluate.run(RuleLayer(), ex))
    assert r["sensitive"]["recall"] == 1.0 and r["sensitive"]["missed"] == []   # hassas mesaj modele kacmaz
    assert r["sensitive"]["false"] == []                                          # is alani hassas sayilmaz
    assert r["kind"]["accuracy_answered"] >= 0.8 and r["type"]["accuracy_answered"] >= 0.85
    assert "Katman" in evaluate.summary({**r, "layer": "kural", "tier": 0, "set": "x", "set_digest": "y"})


def test_score_rules():
    ex = [Example("1", "a", kind="get_service", also_ok=("booking",), type="berber"),
          Example("2", "b", kind="buy", type="boya"),
          Example("3", "c", kind="smalltalk", vazgec=True),
          Example("4", "d", kind="get_service", sensitive="health")]
    preds = [Prediction(kind="booking", type="kuafor"), Prediction(kind=None, type="boya"),
             Prediction(kind="smalltalk", vazgec=False), Prediction(skipped="hassas")]
    r = evaluate.score(ex, preds)
    assert r["scored"] == 3 and r["skipped"] == {"hassas": 1}
    assert (r["kind"]["n"], r["kind"]["answered"], r["kind"]["correct"]) == (3, 2, 2)   # also_ok kabul
    assert r["type"]["correct"] == 1 and r["type"]["related"] == 1                       # berber ~ kuafor
    assert r["vazgec"] == {"tp": 0, "fn": 1, "fp": 0} and "sensitive" not in r


class _Res:
    def __init__(self, text):
        self.text, self.model, self.input_tokens, self.output_tokens, self.cost_usd = text, "m", 10, 5, 0.001


class _Provider:
    name, tier = "stub", 3

    def __init__(self, outs):
        self.outs, self.seen = list(outs), []

    async def complete_json(self, system, user, *, purpose):
        self.seen.append(user)
        return _Res(self.outs.pop(0))


class _Conn:
    def __init__(self):
        self.rows = []

    async def execute(self, sql, args):
        self.rows.append(args)


async def test_model_layer_privacy_and_logging():
    conn, p = _Conn(), _Provider(["{bozuk", json.dumps({"reply": "Tamam.", "kind": "smalltalk", "vazgec": True})])
    layer = ModelLayer(conn, "00000000-0000-0000-0000-000000000001")
    layer.provider, layer.tier = p, 3
    assert (await layer.predict("dişçiye gitmem lazım")).skipped          # hassas: gonderilmez
    assert (await layer.predict("ev boyatmak", source="dataset")).skipped  # veri seti: yurt disina gitmez
    assert p.seen == [] and conn.rows == []
    out = await layer.predict("boşver gerek yok")
    assert out.kind == "smalltalk" and out.vazgec is True and out.cost_usd == pytest.approx(0.002)
    assert len(p.seen) == 2 and "duzelt" in p.seen[1]                    # bozuk cikti bir kez yeniden
    assert [r[-2] for r in conn.rows] == ["invalid_output", "ok"]         # her cagri kayitli


def test_dataset_records_and_split():
    job = {"v": 1, "scope": "job", "kind": "get_service", "type": "boya", "state": "closed", "outcome": "agreed_offline",
           "dialog": [{"r": "u", "t": "Evimi boyatmak istiyorum"}, {"r": "a", "t": "Kaç oda?"}]}
    c, p = dataset.records(job, "train", "2026-12")
    assert p == [] and c == [{"split": "train", "month": "2026-12", "text": "Evimi boyatmak istiyorum", "kind": "get_service",
                              "type": "boya", "outcome": "agreed_offline", "state": "closed", "confirmed": True, "rounds": 0}]
    chat = {"v": 1, "scope": "chat", "dialog": [{"r": "u", "t": "selam"}, {"r": "a", "t": "Merhaba!"}, {"r": "u", "t": "x"}]}
    assert dataset.records(chat, "eval") == ([], [{"split": "eval", "text": "selam", "reply": "Merhaba!"}])
    assert dataset.records({"scope": "job", "dialog": []}, "train") == ([], [])

    rows = [{"split": "train", "text": "Kombi bozuldu"}, {"split": "train", "text": "kombi  bozuldu"},
            {"split": "eval", "text": "KOMBİ BOZULDU"}, {"split": "train", "text": "Evimi boyatmak istiyorum"},
            {"split": "train", "text": "Merhaba"}, {"split": "train", "text": "Merhaba"}]
    tr, ev, st = dataset.separate(rows, held_out={dataset.norm("merhaba")})
    assert [r["text"] for r in ev] == ["KOMBİ BOZULDU"]
    assert [(r["text"], r["n"]) for r in tr] == [("Evimi boyatmak istiyorum", 1)]
    assert st == {"leak_dropped": 4}


def test_export_build_and_write(tmp_path):
    def s(kind, state, text):
        return {"v": 1, "scope": "job", "kind": kind, "state": state, "dialog": [{"r": "u", "t": text}]}

    rows = [{"split": "train", "month": "2026-11", "sample": s("get_service", "closed", "kombi bakımı lazım")},
            {"split": "eval", "month": "2026-11", "sample": s("buy", "closed", "telefon arıyorum")},
            {"split": "eval", "month": "2026-12", "sample": s("rent", "cancelled", "karavan kiralık")},
            {"split": "train", "month": "2026-12", "sample": s("get_service", "closed", "Evimi boyatmak istiyorum")}]
    files = export.build(rows)
    assert [r["text"] for r in files["classify_train.jsonl"]] == ["kombi bakımı lazım"]   # altin kumedeki metin dustu
    ev = files["classify_eval.jsonl"]
    assert [(r["id"], r.get("kind")) for r in ev] == [("d00001", "buy"), ("d00002", None)]   # onaysiz: etiket yok
    assert files["manifest"]["classify"]["leak_dropped"] == 1 and files["manifest"]["samples"] == 4

    with pytest.raises(SystemExit):
        export.write(Path(DEFAULT_SET).parent / "x", files)    # depo icine yazilmaz
    out = tmp_path / "ds"
    export.write(out, files)
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    assert stat.S_IMODE((out / "classify_eval.jsonl").stat().st_mode) == 0o600
    got = load(out / "classify_eval.jsonl", "dataset")      # evaluate --set ile olculebilir
    assert got[0].kind == "buy" and got[0].source == "dataset"


def test_cli_check(capsys):
    assert evaluate.main(["--check"]) == 0 and "etiketler geçerli" in capsys.readouterr().out
    assert evaluate.main(["--layer", "model"]) == 2    # model katmani: veritabani ve hesap olmadan calismaz
