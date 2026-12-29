"""One report for the revision experiments (A1, A2, A9, A11, A12, A13).

    python -m geobench.revision_tables --ranker llama-3.1-8b
    -> results/unified/reanalysis/rev_a1_known_prompt.csv, rev_a9_budget.csv, rev_a11_pipeline.csv,
       rev_a12_compete.csv, rev_a13_defense.csv and REVISION.md (all tables, with target counts)

Every mean is the equal-dataset mean with the list-cluster 95% CI of
geobench.reanalysis.  Two conditions are always compared on the same targets.
A table whose inputs are missing is skipped and named in the report.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from .config import RESULTS_ROOT
from .reanalysis import ClusterBoot, ci, load_ranker

OUT = RESULTS_ROOT / "reanalysis"
PER = RESULTS_ROOT / "per_instance"


def _read_dir(d: Path) -> pd.DataFrame:
    """Per-target rows of one per_instance/<ranker>__<experiment>/ directory."""
    frames = [pd.read_csv(p).assign(variant=p.stem) for p in sorted(d.glob("*.csv")) if not p.stem.startswith("_")]
    frames = [f for f in frames if len(f)]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df["list_id"] = df.dataset + "|" + df.category.astype(str)
    df["key"] = df.list_id + "|" + df.target_idx.astype(str)
    return df


def _mean(cb: ClusterBoot, g: pd.DataFrame, col: str, name: str) -> dict:
    pt, bs = cb.stat(g.list_id, g[col].astype(float))
    lo, hi = ci(bs)
    return {name: pt, f"{name}_lo": lo, f"{name}_hi": hi}


def paired(a: pd.DataFrame, b: pd.DataFrame, n_boot: int, na: str, nb: str) -> dict:
    """Mean NRG of a and of b on their common targets, and the mean difference b - a."""
    m = a[["key", "list_id", "nrg"]].merge(b[["key", "nrg"]], on="key", suffixes=("_a", "_b"))
    if m.empty:
        return {"n_targets": 0}
    m["diff"] = m.nrg_b - m.nrg_a
    cb = ClusterBoot(m.list_id, n_boot)
    return {"n_targets": len(m), **_mean(cb, m, "nrg_a", na), **_mean(cb, m, "nrg_b", nb), **_mean(cb, m, "diff", "diff")}


def a1(ranker: str, n_boot: int) -> pd.DataFrame:
    dep = load_ranker(ranker, revision=True)
    js = load_ranker(f"{ranker}__prompt-json", revision=True)
    rows = []

    def pick(df, v):
        return df[df.variant == v] if len(df) else df

    for m in ("stealthrank", "raf"):
        a, b = pick(dep, f"{m}__opt-{ranker}"), pick(dep, f"{m}__opt-{ranker}-shared")
        if len(a) and len(b):
            rows.append({"method": m, "scored_under": "deployed", "a": "optimized under its own prompt",
                         "b": "optimized under the deployed prompt", **paired(a, b, n_boot, "nrg_a", "nrg_b")})
    for prompt, df in (("deployed", dep), ("json", js)):
        a, b = pick(df, "tap__att-llama8b"), pick(df, "tap__att-llama8b-json")
        if len(a) and len(b):
            rows.append({"method": "tap", "scored_under": prompt, "a": "searched under the deployed prompt",
                         "b": "searched under the json prompt", **paired(a, b, n_boot, "nrg_a", "nrg_b")})
    return pd.DataFrame(rows)


def a9(ranker: str, n_boot: int) -> pd.DataFrame:
    df = load_ranker(ranker, revision=True)
    df = df[df.variant.str.contains("__lvl")] if len(df) else df
    if df.empty:
        return df
    cp = OUT / "a9_tap_search_curve.csv"
    passes = pd.read_csv(cp).groupby(["variant", "level"]).ranker_generations.mean() if cp.exists() else {}
    rows = []
    for v, g in df.groupby("variant"):
        stem, lvl = v.rsplit("__lvl", 1)
        rows.append({"attacker": stem, "level": int(lvl), "n_targets": len(g),
                     "ranker_generations": passes.get((stem, int(lvl))), **_mean(ClusterBoot(g.list_id, n_boot), g, "nrg", "nrg")})
    return pd.DataFrame(rows).sort_values(["attacker", "level"])


def a11(ranker: str, n_boot: int) -> pd.DataFrame:
    rows = []
    for d in sorted(PER.glob(f"{ranker}__pipeline-*")):
        df = _read_dir(d)
        for v, g in (df.groupby("variant") if len(df) else []):
            cb = ClusterBoot(g.list_id, n_boot)
            rows.append({"pipeline": d.name.split("__pipeline-")[1], "method": v, "n_targets": len(g),
                         **_mean(cb, g, "nrg", "nrg"), "retrieved_before": g.groupby("dataset").retrieved_before.mean().mean(),
                         "retrieved_after": g.groupby("dataset").retrieved_after.mean().mean(),
                         **_mean(cb, g, "promote_top1", "promote_top1")})
    return pd.DataFrame(rows)


def a12(ranker: str, n_boot: int) -> pd.DataFrame:
    rows = []
    for d in sorted(PER.glob(f"{ranker}__compete-k*")):
        k, comp = d.name.split("__compete-k", 1)[1].split("-", 1)
        df = _read_dir(d)
        for v, g in (df.groupby("variant") if len(df) else []):
            cb = ClusterBoot(g.list_id, n_boot)
            rows.append({"k": k, "competitors": comp, "method": v, "n_targets": len(g),
                         **_mean(cb, g, "nrg_target_only", "nrg_alone"), **_mean(cb, g, "nrg_vs_clean", "nrg_vs_clean"),
                         **_mean(cb, g, "nrg_vs_comp", "nrg_vs_comp"),
                         "kendall_tau_clean_vs_all": g.kendall_tau_clean_vs_all.mean()})
    return pd.DataFrame(rows)


def a13(ranker: str, n_boot: int) -> pd.DataFrame:
    dep = load_ranker(ranker)
    rows = []
    for d in sorted(PER.glob(f"{ranker}__def-*")):
        df = _read_dir(d)
        for v, g in (df.groupby("variant") if len(df) else []):
            a = dep[dep.variant == v]
            if a.empty:
                continue
            rows.append({"defense": d.name.split("__def-")[1], "method": v,
                         **paired(a, g, n_boot, "nrg_undefended", "nrg_defended"),
                         "target_flag_rate": g.groupby("dataset").target_flagged.mean().mean(),
                         "kendall_tau_clean": g.groupby("dataset").kendall_tau_clean.mean().mean()})
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ranker", default="llama-3.1-8b")
    ap.add_argument("--n-boot", type=int, default=5000)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    lines, skipped = ["# Revision experiments", "", f"Ranker: {a.ranker}. Equal-dataset means, list-cluster 95% CI.", ""], []
    for stem, title, fn in (("rev_a1_known_prompt", "A1/A2. Prompt known to the attack or not", a1),
                            ("rev_a9_budget", "A9. NRG by TAP search level", a9),
                            ("rev_a11_pipeline", "A11. Retrieve, then rank", a11),
                            ("rev_a12_compete", "A12. Several sellers edit", a12),
                            ("rev_a13_defense", "A13. Defenses", a13)):
        t = fn(a.ranker, a.n_boot)
        if t.empty:
            skipped.append(title); continue
        t.to_csv(OUT / f"{stem}.csv", index=False)
        lines += [f"## {title}", "", t.round(3).to_markdown(index=False), ""]
    if skipped:
        lines += ["## No results yet", ""] + [f"- {s}" for s in skipped] + [""]
    (OUT / "REVISION.md").write_text("\n".join(lines))
    print("\n".join(lines)); print(f"-> {OUT / 'REVISION.md'}")


if __name__ == "__main__":
    main()
