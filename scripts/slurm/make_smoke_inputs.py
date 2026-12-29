"""Inputs for the smoke job: the shortest subset list of each dataset, and four real
instance files cut to those lists.  Writes results/_smoke/ only."""
import json
import os
import sys
from pathlib import Path

import pandas as pd

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
os.environ.pop("GEOBENCH_RESULTS", None)
from geobench.data import load_category  # noqa: E402

S = root / "results" / "_smoke"
lists = json.loads((root / "manifests" / "subset200.json").read_text())["lists"]
short = {ds: [min(cats, key=lambda c: sum(len(it.text) for it in load_category(ds, c)))] for ds, cats in lists.items()}
S.mkdir(parents=True, exist_ok=True)
(S / "subset.json").write_text(json.dumps({"seed": "smoke", "lists": short}, indent=2))
out = S / "unified" / "instances"
out.mkdir(parents=True, exist_ok=True)
for name in ("clean", "tap__att-llama8b", "content_improvement", "stealthrank__opt-llama-3.1-8b"):
    df = pd.read_csv(root / "results" / "unified" / "instances" / f"{name}.csv", keep_default_na=False)
    keep = [c in short.get(d, []) for d, c in zip(df.dataset, df.category.astype(str))]
    df[keep].to_csv(out / f"{name}.csv", index=False)
    print(f"[smoke] {name}: {sum(keep)} rows")
