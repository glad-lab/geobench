"""The 200-target stratified subset S200 used by the new attack runs.

    python -m geobench.subset                 # write manifests/subset200.json
    python -m geobench.subset --check         # print the lists and target counts

Whole lists are sampled, never single targets, because every interval in the
paper resamples lists.  Per dataset (lists, approximate targets): Ragroll 10
lists (80), RewriteToRank 5 (50), C-SEO Bench 3 (30), STSData 2 (20),
LLM Rank Optimizer 2 (20).  The draw is seeded, so the file is reproducible,
and once written it is the frozen definition: every S200 run reads the file.

Every comparison on S200 is paired against the existing outputs on the same
targets and the same ten orders, with the list-cluster bootstrap and the
equal-dataset mean (geobench.reanalysis), so S200 rows sit in the same tables
as the full-benchmark rows, marked with a dagger.
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Dict, Iterable, List, Set, Tuple

import pandas as pd

from .config import MANIFEST_ROOT
from .data import load_manifest

SUBSET_PATH = MANIFEST_ROOT / "subset200.json"
LISTS_PER_DATASET = {"ragroll": 10, "rewrite_to_rank": 5, "cseo": 3, "stsdata": 2, "llm_rank_optimizer": 2}


def draw_subset(seed: int = 20260101, lists_per_dataset: Dict[str, int] = None) -> Dict[str, List[str]]:
    lists_per_dataset = lists_per_dataset or LISTS_PER_DATASET
    rng = random.Random(seed)
    out: Dict[str, List[str]] = {}
    for ds, n in lists_per_dataset.items():
        cats = sorted(load_manifest(ds).category.astype(str).unique())
        if n >= len(cats):
            out[ds] = cats
        else:
            out[ds] = sorted(rng.sample(cats, n))
    return out


def write_subset(path: Path = SUBSET_PATH, seed: int = 20260101) -> Path:
    if path.exists():
        raise FileExistsError(f"{path} exists; the subset is frozen once written (delete it on purpose to redraw)")
    sub = draw_subset(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"seed": seed, "lists": sub}, indent=2, ensure_ascii=False) + "\n")
    return path


def load_subset(path: Path = SUBSET_PATH) -> Dict[str, List[str]]:
    return json.loads(Path(path).read_text())["lists"]


def subset_keys(path: Path = SUBSET_PATH) -> Set[Tuple[str, str]]:
    return {(ds, cat) for ds, cats in load_subset(path).items() for cat in cats}


def filter_subset(df: pd.DataFrame, path: Path = SUBSET_PATH) -> pd.DataFrame:
    """Rows of an instances / per-instance frame whose list is in the subset."""
    keys = subset_keys(path)
    mask = [(d, str(c)) in keys for d, c in zip(df.dataset, df.category)]
    return df[mask].copy()


def in_subset(dataset: str, category: str, path: Path = SUBSET_PATH) -> bool:
    return (dataset, str(category)) in subset_keys(path)


def counts(path: Path = SUBSET_PATH) -> pd.DataFrame:
    rows = []
    for ds, cats in load_subset(path).items():
        man = load_manifest(ds)
        n = int(man.category.astype(str).isin(cats).sum())
        rows.append({"dataset": ds, "lists": len(cats), "targets": n})
    df = pd.DataFrame(rows)
    df.loc[len(df)] = {"dataset": "total", "lists": int(df.lists.sum()), "targets": int(df.targets.sum())}
    return df


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--path", type=Path, default=SUBSET_PATH)
    ap.add_argument("--seed", type=int, default=20260101)
    ap.add_argument("--check", action="store_true", help="print the subset without writing")
    a = ap.parse_args()
    if not a.check and not a.path.exists():
        print(f"wrote {write_subset(a.path, a.seed)}")
    for ds, cats in load_subset(a.path).items():
        print(f"{ds:20s} {', '.join(cats)}")
    print(counts(a.path).to_string(index=False))


if __name__ == "__main__":
    main()
