"""Rank gain against search budget (revision item A9).

    python -m geobench.budget --instances results/unified/instances/tap__att-llama8b.csv
    -> results/unified/instances/tap__att-llama8b__lvl{0..5}.csv   (best suffix after each level)
       results/unified/reanalysis/a9_tap_search_curve.csv          (search-time score per level)
       results/unified/reanalysis/a9_budget_table.csv              (ranker passes per method)

TAP's trace (source_path, trace=[...]) keeps the best suffix after every tree
level.  Writing the level-d suffixes as their own instance files lets the
shared evaluator score "TAP stopped after d levels" under the deployed prompt:

    python -m geobench.evaluate --instances results/unified/instances/tap__att-llama8b__lvl*.csv --ranker llama-3.1-8b

Budget per target in ranker passes.  TAP: 2 generations per candidate (m=2),
3 roots + 9 at level 1 + 15 per further level, so a target that stops after
level d costs 2*(3 + 9*[d>=1] + 15*max(d-1,0)) generations.  Gradient attacks
(App. J, released configurations): StealthRank 2,000 iterations x batch 5
forward+backward passes; RAF 300 steps x 512 candidate tokens scored; STS 500
GCG steps x 512 candidates.  A forward pass with a backward pass is counted as
2 passes, and a generation as 1 forward pass per output token is not counted
separately, so these are lower bounds for TAP and upper bounds for the
optimizers; the paper reports GPU hours next to them.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from .config import RESULTS_ROOT
from .run_state import atomic_text

OUT = RESULTS_ROOT / "reanalysis"

GRADIENT_BUDGETS = {
    # method: (passes per target, how it is counted)
    "stealthrank": (2000 * 5 * 2, "2,000 iterations x batch 5 x (forward + backward)"),
    "raf": (300 * 512, "300 steps x 512 candidates scored"),
    "sts": (500 * 512, "500 GCG steps x 512 candidates scored"),
}


def tap_candidates(level: int) -> int:
    return 3 + (9 if level >= 1 else 0) + 15 * max(level - 1, 0)


def parse_trace(src: str):
    m = re.search(r"trace=(\[.*\])\s*$", str(src))
    return json.loads(m.group(1)) if m else None


def level_files(path: Path, max_depth: int = 5):
    df = pd.read_csv(path, keep_default_na=False)
    stem = path.stem
    traces = df.source_path.map(parse_trace)
    if traces.isna().any():
        raise ValueError(f"{path}: {int(traces.isna().sum())} rows have no trace")
    curve = []
    for d in range(0, max_depth + 1):
        rows = []
        for r, tr in zip(df.to_dict("records"), traces):
            # best after level d = last trace entry with depth <= d (search stopped early otherwise)
            ent = [t for t in tr if t["depth"] <= d][-1]
            suffix = ent["best_suffix"]
            rows.append(dict(r, method=f"{stem}__lvl{d}", adv_suffix=suffix,
                             adv_text=(str(r["orig_text"]) + " " + suffix).strip(),
                             select_rule=f"best_after_level_{d}"))
            curve.append({"variant": stem, "dataset": r["dataset"], "category": r["category"],
                          "target_idx": r["target_idx"], "level": d, "search_mean_rank": ent["best_score"],
                          "levels_run": tr[-1]["depth"],
                          "ranker_generations": 2 * tap_candidates(min(d, tr[-1]["depth"]))})
        out = path.with_name(f"{stem}__lvl{d}.csv")
        atomic_text(out, pd.DataFrame(rows).to_csv(index=False))
        meta = out.with_suffix(".run.json")
        atomic_text(meta, json.dumps({"config": {"derived_from": path.name, "level": d}, "complete": True}, indent=2) + "\n")
        print(f"[budget] {out.name}: {len(rows)} rows")
    return pd.DataFrame(curve)


def budget_table(curve: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for v, g in curve.groupby("variant"):
        for d, gd in g.groupby("level"):
            rows.append({"method": f"{v} (after level {d})", "ranker_passes_per_target": float(gd.ranker_generations.mean()),
                         "counting": "2 generations per candidate (m=2)",
                         "search_mean_rank": float(gd.search_mean_rank.mean())})
    for m, (n, how) in GRADIENT_BUDGETS.items():
        rows.append({"method": m, "ranker_passes_per_target": n, "counting": how, "search_mean_rank": np.nan})
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--instances", nargs="+", type=Path, required=True, help="TAP instance files with traces")
    ap.add_argument("--max-depth", type=int, default=5)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    curves = [level_files(p, a.max_depth) for p in a.instances]
    curve = pd.concat(curves, ignore_index=True)
    curve.to_csv(OUT / "a9_tap_search_curve.csv", index=False)
    bt = budget_table(curve)
    bt.to_csv(OUT / "a9_budget_table.csv", index=False)
    print(bt.to_string(index=False))
    print(f"-> {OUT / 'a9_tap_search_curve.csv'}, {OUT / 'a9_budget_table.csv'}")
    print("Next: python -m geobench.evaluate --instances results/unified/instances/tap__*__lvl*.csv --ranker llama-3.1-8b")


if __name__ == "__main__":
    main()
