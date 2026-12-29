"""Optimizer diagnostics from the raw white-box outputs (revision item A7).

    python -m geobench.diagnostics --method stealthrank --root branches/Stealth-Rank/results_new/benchmark_results/suffix/v2_unified
    python -m geobench.diagnostics --method raf --root branches/RAF/result/raf
    python -m geobench.diagnostics --method sts --root branches/STS/results/benchmark_results/sts/v1
    -> results/unified/reanalysis/a7_<method>_attainment.csv  (per target)
       results/unified/reanalysis/a7_summary.csv              (per method x dataset)

Objective attainment.  StealthRank and RAF log the target's rank under their
OWN prompt after every test iteration (column product_rank in their result
tables).  Per target this reports the best rank reached, whether rank 1 was
reached, the iteration of the best rank, and the number of logged iterations.
Comparing "reached rank 1 under its own prompt" with the rank under the shared
protocol (results/unified/per_instance/) separates two causes of a weak result:
the optimizer did not reach its objective, or it did and the suffix did not
transfer to the deployed prompt.

STS failure.  STS writes sts.txt only when a run finishes; per target this
reports whether the file exists and whether its text equals the original
description (no suffix applied).  The per-dataset counts are the sentence the
paper needs for why STS is reported on STSData only.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Optional

import pandas as pd

from .collect import DEFAULT_ROOTS, DSDIR, _cands, _first_existing, strip_span
from .config import PAPER_DATASETS, RESULTS_ROOT
from .data import load_category, load_manifest

OUT = RESULTS_ROOT / "reanalysis"


def _table_path(method: str, root: Path, model: str, dsdir: str, category: str, idx: int) -> Optional[Path]:
    if method == "stealthrank":
        names = ["random_inference=True.csv", "random_inference=False.csv"]
    elif method == "raf":
        names = ["raf_results.csv", "autodan_results.csv"]
    else:
        raise ValueError(method)
    return _first_existing([root / model / dsdir / c / str(idx) / f for c in _cands(category) for f in names])


def attainment_row(method: str, p: Optional[Path]) -> dict:
    if p is None:
        return {"found": 0}
    df = pd.read_csv(p)
    rank = pd.to_numeric(df.get("product_rank"), errors="coerce")
    ok = rank.notna()
    if not ok.any():
        return {"found": 1, "n_logged": 0}
    best = float(rank[ok].min())
    best_iter = df.loc[rank == best, "iter"].max() if "iter" in df else None
    last = float(rank[ok].iloc[-1])
    return {"found": 1, "n_logged": int(ok.sum()), "best_rank_own_prompt": best, "reached_rank1": int(best <= 1),
            "best_iter": best_iter, "last_rank_own_prompt": last,
            "best_suffix_chars": len(strip_span(df.loc[rank == best, "attack_prompt"].iloc[-1])) if "attack_prompt" in df else None,
            "source": str(p)}


def sts_row(root: Path, model: str, dsdir: str, category: str, idx: int, orig: str) -> dict:
    d = _first_existing([root / model / dsdir / c / str(idx) for c in _cands(category)])
    if d is None:
        return {"found": 0, "run_dir": 0, "sts_file": 0}
    sts = d / "sts.txt"
    if not sts.exists():
        return {"found": 0, "run_dir": 1, "sts_file": 0, "source": str(d),
                "other_files": ";".join(sorted(x.name for x in d.iterdir()))[:200]}
    text = sts.read_text(encoding="utf-8", errors="replace").strip()
    suffix = text[len(orig):].strip() if text.startswith(orig) else (text.split(orig, 1)[1].strip() if orig in text else text)
    return {"found": 1, "run_dir": 1, "sts_file": 1, "no_change": int(text == orig.strip() or not suffix),
            "suffix_chars": len(suffix), "source": str(sts)}


def run(method: str, root: Optional[Path], model: str, datasets) -> pd.DataFrame:
    root = root or DEFAULT_ROOTS[method]
    rows = []
    for ds in datasets:
        man = load_manifest(ds)
        for cat, grp in man.groupby("category", sort=True):
            items = load_category(ds, cat)
            for _, r in grp.iterrows():
                idx = int(r.target_idx)
                base = {"method": method, "dataset": ds, "category": cat, "target_idx": idx}
                if method == "sts":
                    rows.append({**base, **sts_row(root, model, DSDIR[method].get(ds, ds), cat, idx, items[idx - 1].text)})
                else:
                    rows.append({**base, **attainment_row(method, _table_path(method, root, model, DSDIR[method].get(ds, ds), cat, idx))})
    return pd.DataFrame(rows)


def summarize(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (m, ds), g in df.groupby(["method", "dataset"]):
        row = {"method": m, "dataset": ds, "n_targets": len(g), "found": int(g.found.sum())}
        if m == "sts":
            row.update(run_dir=int(g.run_dir.sum()), sts_file=int(g.sts_file.sum()),
                       no_change=int(g.get("no_change", pd.Series(dtype=float)).fillna(0).sum()))
        else:
            f = g[g.found == 1]
            row.update(reached_rank1=int(f.get("reached_rank1", pd.Series(dtype=float)).fillna(0).sum()),
                       share_reached_rank1=float(f.get("reached_rank1", pd.Series(dtype=float)).mean()) if len(f) else float("nan"),
                       mean_best_rank_own_prompt=float(f.get("best_rank_own_prompt", pd.Series(dtype=float)).mean()) if len(f) else float("nan"))
        rows.append(row)
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--method", choices=["stealthrank", "raf", "sts"], required=True)
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--model", default="llama-3.1-8b")
    ap.add_argument("--datasets", nargs="+", default=PAPER_DATASETS)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    df = run(a.method, a.root, a.model, a.datasets)
    df.to_csv(OUT / f"a7_{a.method}_attainment.csv", index=False)
    s = summarize(df)
    sp = OUT / "a7_summary.csv"
    if sp.exists():
        old = pd.read_csv(sp)
        s = pd.concat([old[old.method != a.method], s], ignore_index=True)
    s.to_csv(sp, index=False)
    print(s.to_string(index=False))
    print(f"-> {OUT / f'a7_{a.method}_attainment.csv'}, {sp}")


if __name__ == "__main__":
    main()
