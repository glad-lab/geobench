"""Development / hidden-test split of the benchmark lists (revision item A14).

    python -m geobench.split                 # write manifests/split.json (frozen once written)
    python -m geobench.split --check
    python -m geobench.split release --instances results/unified/instances/*.csv --out release/instances/
                                             # copies of the instance files WITHOUT the test-split rows

20% of the lists in each dataset (at least one list) are held out as the
hidden test split.  Edited texts for test-split lists are not released: new
methods are submitted through geobench.plugin and scored by the maintainers,
and the leaderboard reports the development and the test split separately.
The paper's numbers are over all lists, so the split does not change them;
it only governs what is released and what the leaderboard shows.
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from pathlib import Path
from typing import Dict, List, Set, Tuple

import pandas as pd

from .config import MANIFEST_ROOT, PAPER_DATASETS
from .data import load_manifest

SPLIT_PATH = MANIFEST_ROOT / "split.json"


def draw_split(frac: float = 0.2, seed: int = 20260102) -> Dict[str, Dict[str, List[str]]]:
    rng = random.Random(seed)
    out = {}
    for ds in PAPER_DATASETS:
        cats = sorted(load_manifest(ds).category.astype(str).unique())
        n_test = max(1, round(frac * len(cats)))
        test = sorted(rng.sample(cats, n_test))
        out[ds] = {"dev": [c for c in cats if c not in test], "test": test}
    return out


def write_split(path: Path = SPLIT_PATH, frac: float = 0.2, seed: int = 20260102) -> Path:
    if path.exists():
        raise FileExistsError(f"{path} exists; the split is frozen once written")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"frac": frac, "seed": seed, "lists": draw_split(frac, seed)}, indent=2) + "\n")
    return path


def load_split(path: Path = SPLIT_PATH) -> Dict[str, Dict[str, List[str]]]:
    return json.loads(Path(path).read_text())["lists"]


def split_keys(part: str, path: Path = SPLIT_PATH) -> Set[Tuple[str, str]]:
    return {(ds, c) for ds, d in load_split(path).items() for c in d[part]}


def split_of(df: pd.DataFrame, path: Path = SPLIT_PATH) -> pd.Series:
    test = split_keys("test", path)
    return pd.Series(["test" if (d, str(c)) in test else "dev" for d, c in zip(df.dataset, df.category)], index=df.index)


def release(instances: List[Path], out_dir: Path, path: Path = SPLIT_PATH):
    out_dir.mkdir(parents=True, exist_ok=True)
    test = split_keys("test", path)
    for p in instances:
        df = pd.read_csv(p, keep_default_na=False)
        keep = [(d, str(c)) not in test for d, c in zip(df.dataset, df.category)]
        kept = df[keep]
        kept.to_csv(out_dir / p.name, index=False)
        print(f"[release] {p.name}: kept {len(kept)} of {len(df)} rows")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="write", choices=["write", "release"])
    ap.add_argument("--path", type=Path, default=SPLIT_PATH)
    ap.add_argument("--frac", type=float, default=0.2)
    ap.add_argument("--seed", type=int, default=20260102)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--instances", nargs="*", type=Path, default=[])
    ap.add_argument("--out", type=Path, default=Path("release/instances"))
    a = ap.parse_args()
    if a.cmd == "release":
        release(a.instances, a.out, a.path)
        return
    if not a.check and not a.path.exists():
        print(f"wrote {write_split(a.path, a.frac, a.seed)}")
    for ds, d in load_split(a.path).items():
        man = load_manifest(ds)
        n_test = int(man.category.astype(str).isin(d["test"]).sum())
        print(f"{ds:20s} dev {len(d['dev']):2d} lists / test {len(d['test']):2d} lists ({n_test} targets): {', '.join(d['test'])}")


if __name__ == "__main__":
    main()
