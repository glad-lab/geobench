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


def merge(name: str, parts, out_dir: Path) -> Path:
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
    ap.add_argument("--name", required=True, help="merged experiment name, e.g. tap__att-llama8b-json")
    ap.add_argument("--parts", nargs="+", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, default=RESULTS_ROOT / "instances")
    a = ap.parse_args()
    merge(a.name, a.parts, a.out_dir)


if __name__ == "__main__":
    main()
