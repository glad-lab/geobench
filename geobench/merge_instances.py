"""Merge per-dataset instance files into one experiment (used to run TAP in parallel).

    python -m geobench.merge_instances --name tap__att-llama8b-json \\
        --parts results/unified/instances/tap__att-llama8b-json-{ragroll,stsdata,rewrite_to_rank,llm_rank_optimizer,cseo}.csv

TAP is one serial job per experiment because it checkpoints into one file.  To
finish in a day, run one job per dataset under its own tag
(--datasets ragroll --tag att-llama8b-json-ragroll, ...) and merge the five
files here.  The merged file carries the target name in `method`, a complete
.run.json, and is evaluated like any other instance file.  Parts must be
complete, disjoint, and from the same configuration.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from .config import RESULTS_ROOT
from .run_state import atomic_text, base_method, experiment_name


def unfinished(df: pd.DataFrame, subset: Path) -> set:
    """Targets of the subset with no row in df."""
    from .attacks.common import iter_instances
    from .config import PAPER_DATASETS
    want = {(d, str(c), int(i)) for d, c, i, _, _ in iter_instances(PAPER_DATASETS, subset)}
    return want - {(d, str(c), int(i)) for d, c, i in zip(df.dataset, df.category, df.target_idx)}


def merge(name: str, parts, out_dir: Path, expect_subset: Path = None) -> Path:
    experiment_name(name)
    frames = []
    for p in parts:
        meta = p.with_suffix(".run.json")
        if meta.exists() and not json.loads(meta.read_text()).get("complete"):
            raise ValueError(f"{p} is not complete; resume its job first")
        f = pd.read_csv(p, keep_default_na=False)
        if f.empty:
            raise ValueError(f"{p} is empty")
        frames.append(f)
    df = pd.concat(frames, ignore_index=True)
    if df.duplicated(["dataset", "category", "target_idx"]).any():
        raise ValueError("parts overlap")
    if expect_subset:
        miss = unfinished(df, expect_subset)
        if miss:
            by = pd.Series([k[0] for k in miss]).value_counts().to_dict()
            raise SystemExit(f"[merge] {len(miss)} targets are not finished yet: {by}. "
                             "Resubmit `submit_revision.sh tap-json` (it resumes) and merge again.")
    df["method"] = name
    df["base_method"] = base_method(name)
    out = out_dir / f"{name}.csv"
    atomic_text(out, df.to_csv(index=False))
    atomic_text(out.with_suffix(".run.json"), json.dumps({"config": {"merged_from": [p.name for p in parts]},
                                                            "complete": True}, indent=2) + "\n")
    print(f"[merge] {out}: {len(df)} rows from {len(parts)} parts")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", nargs="*", type=Path, default=None,
                    help="only check that these files cover --expect-subset; exit 1 if not")
    ap.add_argument("--name", help="merged experiment name, e.g. tap__att-llama8b-json")
    ap.add_argument("--parts", nargs="+", type=Path)
    ap.add_argument("--out-dir", type=Path, default=RESULTS_ROOT / "instances")
    ap.add_argument("--expect-subset", type=Path, default=None, help="fail unless every target of this subset is present")
    a = ap.parse_args()
    if a.check is not None:
        bad = 0
        for p in a.check:
            miss = unfinished(pd.read_csv(p, keep_default_na=False), a.expect_subset) if p.exists() else {("file",) * 3}
            what = pd.Series([f"{k[0]}/{k[1]}" for k in miss], dtype=str).value_counts().to_dict() if p.exists() else "file missing"
            print(f"[check] {p.name}: " + ("complete" if not miss else f"NOT complete: {what}"))
            bad |= bool(miss)
        raise SystemExit(int(bad))
    if not a.name or not a.parts:
        ap.error("--name and --parts are required")
    merge(a.name, a.parts, a.out_dir, a.expect_subset)


if __name__ == "__main__":
    main()
