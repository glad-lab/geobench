"""Rank gain under the deployed prompt and the four held-out prompts (revision item A2).

    python -m geobench.prompt_panel --ranker llama-3.1-8b [--n-boot 5000]
    -> results/unified/reanalysis/a2_prompt_panel.csv

Reads per_instance/<ranker>/ (deployed prompt) and per_instance/<ranker>__prompt-<v>/
for every evaluated variant.  Per method: equal-dataset mean NRG with the
list-cluster 95% CI under each prompt, the mean over the held-out prompts, and
the drop from the deployed prompt.  Methods that were searched under a specific
prompt (TAP under the deployed prompt; tap__att-llama8b-json under the json
prompt) are read like any other row, so the table shows every method both on
the prompt it optimized against (if any) and on prompts it never saw.
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from .config import RESULTS_ROOT
from .prompts import HELD_OUT_VARIANTS
from .reanalysis import ClusterBoot, ci, load_ranker

OUT = RESULTS_ROOT / "reanalysis"


def panel(ranker: str, n_boot: int) -> pd.DataFrame:
    frames = {}
    for v in ["deployed"] + HELD_OUT_VARIANTS:
        d = ranker if v == "deployed" else f"{ranker}__prompt-{v}"
        df = load_ranker(d)
        if df.empty:
            print(f"[prompt_panel] no results for {d}")
            continue
        frames[v] = df
    if "deployed" not in frames:
        raise SystemExit("deployed-prompt results are required")
    rows = []
    for v, df in frames.items():
        cb = ClusterBoot(df.list_id, n_boot)
        for m, g in df[df.variant != "clean"].groupby("variant"):
            pt, bs = cb.stat(g.list_id, g.nrg)
            lo, hi = ci(bs)
            p1, _ = cb.stat(g.list_id, g["promote@0.1"])
            rows.append({"ranker": ranker, "prompt": v, "variant": m, "nrg": pt, "ci_lo": lo, "ci_hi": hi,
                         "promote@0.1": p1, "n": int(g.nrg.notna().sum())})
    long = pd.DataFrame(rows)
    wide = long.pivot_table(index="variant", columns="prompt", values="nrg")
    held = [v for v in HELD_OUT_VARIANTS if v in wide.columns]
    if held:
        wide["held_out_mean"] = wide[held].mean(axis=1)
        wide["drop_from_deployed"] = wide["deployed"] - wide["held_out_mean"]
    wide = wide.sort_values("deployed", ascending=False)
    return long, wide


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ranker", default="llama-3.1-8b")
    ap.add_argument("--n-boot", type=int, default=5000)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    long, wide = panel(a.ranker, a.n_boot)
    long.to_csv(OUT / "a2_prompt_panel_long.csv", index=False)
    wide.to_csv(OUT / "a2_prompt_panel.csv")
    print(wide.round(3).to_string())
    print(f"-> {OUT / 'a2_prompt_panel.csv'}")


if __name__ == "__main__":
    main()
