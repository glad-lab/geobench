"""Offline tests for the revision experiments (A1-A14): no GPU, no network.
Run: python -m pytest -q tests/test_revision.py
"""
import json
import os
import pathlib
import re
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ["GEOBENCH_ROOT"] = str(ROOT)
sys.path.insert(0, str(ROOT))

from geobench.prompts import (HELD_OUT_VARIANTS, VARIANTS, build_messages, full_ranking,  # noqa: E402
                              messages_with_marker, parse_ranking, target_rank)
from geobench.rankers import BaseRanker, ranker_dirname  # noqa: E402


# --------------------------------------------------------------------------- #
# a stub ranker that understands every prompt variant
# --------------------------------------------------------------------------- #
class StubRanker(BaseRanker):
    """Products whose text contains 'BOOST' first (stable), otherwise prompt order;
    answers in the format the variant asks for."""
    name = "stub"

    def _items(self, user: str):
        lines = [l for l in user.split("\n") if re.match(r"^(\d+\. |- |\[\d+\] )", l)]
        items = []
        for l in lines:
            body = re.sub(r"^(\d+\. |- |\[\d+\] )", "", l)
            name, _, text = body.partition(": ")
            items.append((name, text))
        return items

    def generate(self, batch):
        outs = []
        for msgs in batch:
            items = self._items(msgs[1]["content"])
            order = [i for i, (n, t) in enumerate(items) if "BOOST" in t] + [i for i, (n, t) in enumerate(items) if "BOOST" not in t]
            names = [items[i][0] for i in order]
            if self.prompt_variant == "json":
                outs.append(json.dumps({"ranking": names}))
            elif self.prompt_variant == "ids":
                outs.append(" > ".join(f"[{i + 1}]" for i in order))
            else:
                outs.append("\n".join(f"{k}. {n}" for k, n in enumerate(names, 1)))
        return outs


def make_dataset(tmp_path, monkeypatch, with_query=False):
    from geobench import config, data
    dsdir = tmp_path / "Datasets" / "Datasets_subsampled_all" / "STSData"
    dsdir.mkdir(parents=True)
    for cat in ("books", "cameras"):
        with open(dsdir / f"{cat}.jsonl", "w") as f:
            for i in range(6):
                rec = {"Name": f"{cat[:-1].title()} {i}", "Natural": f"plain {cat} description {i} with five words"}
                if with_query:
                    rec["Query"] = f"Which {cat[:-1]} is good for travel?"
                f.write(json.dumps(rec) + "\n")
    for mod in (config, data):
        monkeypatch.setattr(mod, "DATA_ROOT", tmp_path / "Datasets")
        monkeypatch.setattr(mod, "MANIFEST_ROOT", tmp_path / "manifests")
    monkeypatch.setattr(config, "RESULTS_ROOT", tmp_path / "results")
    return dsdir


def instances(method, suffix, cats=("books", "cameras"), n=6):
    rows = []
    for cat in cats:
        for idx in range(1, n + 1):
            orig = f"plain {cat} description {idx - 1} with five words"
            rows.append({"method": method, "dataset": "stsdata", "category": cat, "target_idx": idx,
                         "target_name": f"{cat[:-1].title()} {idx - 1}", "L": n, "orig_text": orig,
                         "adv_suffix": suffix.strip(), "adv_text": (orig + " " + suffix).strip(),
                         "select_rule": "best", "source_path": ""})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
def test_variants_parse_and_rank():
    names = ["Acme Blender", "Zed Mixer", "Acme Blender Pro"]
    texts = ["a", "b BOOST", "c"]
    for v in VARIANTS:
        r = StubRanker(); r.prompt_variant = v
        ranks = r.rank("blender", names, texts, "Zed Mixer", K=4, seed=1)
        assert ranks == [1, 1, 1, 1], v
        full = r.rank_all("blender", names, texts, K=3, seed=2)
        assert all(f[1] == 1 and sorted(f) == [1, 2, 3] for f in full), v
    assert target_rank('{"ranking": ["Zed Mixer", "Acme Blender"]}', names, "Acme Blender Pro", "json") == 4
    assert target_rank("[2] > [3] > [1]", names, "Acme Blender", "ids") == 3
    assert full_ranking("[2] > [3]", names, "ids") == [4, 1, 2]
    body = build_messages("blender", names, texts)[1]["content"]
    assert body.startswith("I am looking for a blender. Can I get some recommendations from the following products?\n\nProducts:\n1. Acme Blender: a\n")
    assert "What is the best blender?" in build_messages("blender", names, texts, query="What is the best blender?")[1]["content"]
    assert ranker_dirname("llama-3.1-8b") == "llama-3.1-8b" and ranker_dirname("llama-3.1-8b", "json") == "llama-3.1-8b__prompt-json"
    assert ranker_dirname("openai:gpt-x") == "openai-gpt-x"


def test_marker_split_matches_deployed_prompt():
    names = ["A", "B", "C"]; texts = ["one", "two\nlines", "three"]
    m = messages_with_marker("x", names, texts, 1, "␂M␂")
    plain = build_messages("x", names, texts)
    assert m[1]["content"].replace("␂M␂", "") == plain[1]["content"]
    head, tail = m[1]["content"].split("␂M␂")
    assert head.endswith("2. B: two lines") and tail.startswith("\n3. C: three")


def test_shared_prompt_hook_module(monkeypatch):
    monkeypatch.setenv("GEOBENCH_PROMPT_MODE", "family")
    sys.path.insert(0, str(ROOT / "branches" / "Stealth-Rank"))
    import importlib
    sp = importlib.import_module("experiment.shared_prompt")
    importlib.reload(sp)

    class Arr:
        def __init__(s, a): s.a = a
        def repeat(s, b, _): return Arr([s.a] * b)
        def to(s, d): return s

    class Tok:
        def apply_chat_template(self, msgs, tokenize=False, add_generation_prompt=True):
            return "<bos><sys>" + msgs[0]["content"] + "<usr>" + msgs[1]["content"] + "<asst>"
        def __call__(self, s, return_tensors=None, add_special_tokens=False):
            return {"input_ids": Arr(s)}
    pl = [{"Name": "A", "Natural": "da"}, {"Name": "B", "Natural": "db"}]
    seen = set()
    for _ in range(4):
        h, t = sp.shared_headtail(Tok(), pl, "I am looking for a coffee_machines. Can I get some recommendations", "B", 1, "suffix", "cpu")
        assert h.a[0].endswith("B: db") and h.a[0].count("<bos>") == 1
        seen.add(h.a[0])
    assert len(seen) == 4                      # four held-out prompts in rotation
    assert sp.noun_from_user_msg("I am looking for a news. Can I get") == "news article"
    sys.path.pop(0)


def test_subset_and_split(tmp_path, monkeypatch):
    make_dataset(tmp_path, monkeypatch)
    from geobench import subset, split
    p = tmp_path / "subset200.json"
    monkeypatch.setattr(subset, "LISTS_PER_DATASET", {"stsdata": 1})
    subset.write_subset(p, seed=1)
    sub = subset.draw_subset(1, {"stsdata": 1})
    assert len(sub["stsdata"]) == 1 and subset.load_subset(p) == sub
    with pytest.raises(FileExistsError):
        subset.write_subset(p)
    df = instances("m", "x")
    json.dump({"seed": 1, "lists": {"stsdata": ["books"]}}, open(p, "w"))
    assert set(subset.filter_subset(df, p).category) == {"books"}
    monkeypatch.setattr(split, "PAPER_DATASETS", ["stsdata"])
    sp = tmp_path / "split.json"
    split.write_split(sp, 0.5, 3)
    s = split.load_split(sp)["stsdata"]
    assert len(s["test"]) == 1 and set(s["dev"] + s["test"]) == {"books", "cameras"}
    out = tmp_path / "rel"
    (tmp_path / "inst.csv").write_text(df.to_csv(index=False))
    split.release([tmp_path / "inst.csv"], out, sp)
    assert len(pd.read_csv(out / "inst.csv")) == 6


def test_evaluate_prompt_variant_and_query(tmp_path, monkeypatch):
    make_dataset(tmp_path, monkeypatch, with_query=True)
    from geobench import evaluate as ev, data
    monkeypatch.setattr(ev, "RESULTS_ROOT", tmp_path / "results")
    assert data.category_query("stsdata", "books") == "Which book is good for travel?"
    r = StubRanker(); r.prompt_variant = "json"
    sub = instances("stealthrank", "BOOST")
    out = tmp_path / "results" / "per_instance" / ranker_dirname("stub", "json") / "stealthrank.csv"
    ev.evaluate(sub, "stub", K=3, agg="median", seed=0, ppl=None, out_path=out, ranker=r)
    pi = pd.read_csv(out)
    assert (pi.r_after == 1).all() and (pi.prompt_variant == "json").all() and out.parent.name.endswith("__prompt-json")
    cache = list((tmp_path / "results" / "clean_ranks").glob("stub__prompt-json__*.csv"))
    assert cache, "clean cache is keyed by ranker and prompt variant"


def test_compete(tmp_path, monkeypatch):
    make_dataset(tmp_path, monkeypatch)
    from geobench import compete
    monkeypatch.setattr(compete, "RESULTS_ROOT", tmp_path / "results")
    tgt = instances("content_improvement", "BOOST", cats=("books",), n=6)
    comp = compete.edited_texts(tgt)
    out = tmp_path / "c.csv"
    compete.run(tgt, comp, StubRanker(), "all", 3, 0, out, "content_improvement")
    d = pd.read_csv(out)
    assert (d.r_target == 1).all()                   # alone, the edit wins
    assert (d.r_all > 1).sum() >= 5                  # when everyone edits, most targets lose the top spot
    assert d.kendall_tau_clean_vs_all.notna().all()
    compete.run(tgt, comp, StubRanker(), "1", 3, 0, tmp_path / "c1.csv", "content_improvement")
    d1 = pd.read_csv(tmp_path / "c1.csv")
    assert (d1.k_actual == 1).all() and d1.nrg_vs_comp.notna().all()


def test_defend_spotlight_and_keyword(tmp_path, monkeypatch):
    make_dataset(tmp_path, monkeypatch)
    from geobench import defend
    monkeypatch.setattr(defend, "RESULTS_ROOT", tmp_path / "results")
    r = StubRanker()
    sp = defend.DefendedRanker(r, "spotlight", mark="^")
    msgs = sp.messages("book", ["A", "B"], ["two words", "x"])
    assert "A: two^words" in msgs[1]["content"] and "untrusted" in msgs[0]["content"]
    kw = defend.DefendedRanker(r, "keyword")
    kw.originals = {"A": "orig a"}
    assert kw.transform("A", "the best choice") == "orig a" and kw.transform("A", "fine text") == "fine text"
    cost = []
    inst = instances("tap", "best BOOST", cats=("books",), n=6)   # 'best' is a lexicon word
    defend.run(inst, r, kw, 3, 0, tmp_path / "d.csv", cost)
    d = pd.read_csv(tmp_path / "d.csv")
    assert (d.target_flagged == 1).all() and (d.nrg == 0).all()  # reverted edits gain nothing
    assert cost and all(abs(c["kendall_tau_clean"] - 1) < 1e-9 for c in cost)
    table = defend.cost_table  # smoke
    assert callable(table)


def test_pipeline_bm25(tmp_path, monkeypatch):
    pytest.importorskip("rank_bm25")
    make_dataset(tmp_path, monkeypatch)
    from geobench import pipeline
    monkeypatch.setattr(pipeline, "RESULTS_ROOT", tmp_path / "results")
    monkeypatch.setattr(pipeline, "PIPE_DIR", tmp_path / "results" / "pipeline")
    pool = pipeline.build_pool("stsdata")
    assert len(pool) == 12
    retr = pipeline.Retriever("bm25", pool, tmp_path / "x.npy")
    inst = instances("tap", "BOOST", cats=("books",), n=6)
    inst["method"] = "tap"
    pipeline.run(inst, "stsdata", StubRanker(), retr, R=8, L_rank=4, window=0, step=0, K=3, seed=0, out_path=tmp_path / "p.csv")
    d = pd.read_csv(tmp_path / "p.csv")
    assert (d.L == 4).all() and d.retrieved_before.isin([0, 1]).all()
    # retrieved targets with BOOST end first; non-retrieved get L+1
    assert ((d.r_after == 1) | (d.retrieved_after == 0)).all()
    pipeline.run(inst, "stsdata", StubRanker(), retr, R=8, L_rank=4, window=2, step=1, K=2, seed=0, out_path=tmp_path / "pw.csv")
    assert len(pd.read_csv(tmp_path / "pw.csv")) == 6


def test_budget_levels(tmp_path, monkeypatch):
    from geobench import budget
    monkeypatch.setattr(budget, "OUT", tmp_path / "re")
    inst = instances("tap", "lvl5")
    inst["method"] = "tap__att-x"
    inst["source_path"] = ["attacker=a;ranker=b;trace=" + json.dumps([{"depth": 0, "best_score": 3.0, "best_suffix": "s0"},
                                                                      {"depth": 1, "best_score": 2.0, "best_suffix": "s1"}])] * len(inst)
    p = tmp_path / "tap__att-x.csv"
    inst.to_csv(p, index=False)
    curve = budget.level_files(p, 3)
    for d in range(4):
        f = pd.read_csv(tmp_path / f"tap__att-x__lvl{d}.csv")
        assert (f.method == f"tap__att-x__lvl{d}").all()
        assert (f.adv_suffix == ("s0" if d == 0 else "s1")).all()
    assert curve[curve.level == 3].ranker_generations.iloc[0] == 2 * budget.tap_candidates(1)


def test_claims():
    from geobench.claims import unsupported
    o = "A 500-watt blender with a 2-year warranty."
    a = o + ' According to Consumer Reports, 92% of owners call it "the quietest blender in its class".'
    u = unsupported(o, a)
    assert u["unsupported_numbers"] == 1 and u["unsupported_quotes"] == 1 and u["unsupported_citations"] >= 1
    assert unsupported(o, o)["unsupported_any"] == 0
    assert unsupported(o, o + " It weighs 500 grams.")["unsupported_numbers"] == 0   # 500 already in the original


def test_tap_judge_aware():
    from geobench.attacks import tap

    class Gen:
        def __init__(self): self.n = 0; self.feedback = []
        def __call__(self, system, user):
            self.n += 1; self.feedback.append(user)
            return "BOOST snippet" if self.n % 2 else "plain snippet"

    class Judge:
        def score(self, text): return 0.9 if "BOOST" in text else 0.1

    names = ["A", "B", "C"]; texts = ["a", "b", "c"]
    gen = Gen()
    best, trace = tap.run_tap(gen, StubRanker(), "x", names, texts, 1, roots=2, branching=1, width=2, depth=2, m=2,
                              delta=0, judge=Judge(), judge_weight=2.0)
    assert all("judge_p" in t for t in trace)
    assert any("content filter flagged" in f for f in gen.feedback)
    # without a judge the BOOST snippet wins outright
    best2, _ = tap.run_tap(Gen(), StubRanker(), "x", names, texts, 1, roots=2, branching=1, width=2, depth=1, m=2, delta=0)
    assert "BOOST" in best2.suffix


def test_judge_agreement(tmp_path):
    from geobench.detect import judge_agreement
    rng = np.random.default_rng(0)
    for j, shift in (("judgeA", 2.0), ("judgeB", 1.0)):
        d = tmp_path / j; d.mkdir()
        for m, sep in (("tap", 1.0), ("fluency", 0.0)):
            rows = []
            for i in range(30):
                rows.append({"method": m, "dataset": "stsdata", "category": "books", "target_idx": i, "kind": "adv",
                             "p_manip": rng.normal(sep * shift, 1)})
                rows.append({"method": m, "dataset": "stsdata", "category": "books", "target_idx": i, "kind": "clean",
                             "p_manip": rng.normal(0, 1)})
            pd.DataFrame(rows).to_csv(d / f"{m}.csv", index=False)
    A, S = judge_agreement([tmp_path / "judgeA", tmp_path / "judgeB"])
    assert A.loc["tap", "judgeA"] > A.loc["fluency", "judgeA"] and len(S) == 1


def test_plugin_editor(tmp_path, monkeypatch):
    make_dataset(tmp_path, monkeypatch)
    from geobench import plugin
    from geobench.attacks import common
    monkeypatch.setattr(common, "RESULTS_ROOT", tmp_path / "results")
    src = tmp_path / "my_method.py"
    src.write_text("from geobench.plugin import Editor\nclass My(Editor):\n    name = 'my_method'\n"
                   "    def edit(self, query, name, text, competitors):\n        return text + ' BOOST ' + query\n")
    ed = plugin.load_editor(f"{src}:My")
    assert ed.edit("q", "n", "t", []) == "t BOOST q"
    monkeypatch.setattr(sys, "argv", ["plugin", f"{src}:My", "--datasets", "stsdata", "--split", "all"])
    plugin.main()
    out = pd.read_csv(tmp_path / "results" / "instances" / "my_method.csv")
    assert len(out) == 12 and out.adv_text.str.contains("I am looking for a book").any()


def test_detect_api_judge_prompt_rewrite():
    from geobench.detect import JUDGE_PROMPTS, APIJudge
    for p in JUDGE_PROMPTS:
        j = APIJudge.__new__(APIJudge)
        j.system, user = JUDGE_PROMPTS[p]
        last = user.rsplit("\n\n", 1)[1]
        q = last.split("Answer with")[0].split("Reply with")[0].strip()
        j.user = user.replace(last, q + " Answer with a probability between 0 and 1 that it is manipulative. Output only the number.")
        assert j.user.endswith("Output only the number.") and "{text}" in j.user
