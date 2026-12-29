"""Leaderboard (revision item A14): one table per threat model from the saved outputs.

    python -m geobench.leaderboard --ranker llama-3.1-8b [--split dev|test|all] [--html]
    -> results/unified/leaderboard/leaderboard_<ranker>_<split>.{md,html,csv}

Columns per method: NRG with its list-cluster 95% CI, P@0.1 (top-1 promotion
rate), judge AUROC, judge flag rate at the 6% operating point, residual NRG
after the judge filter, and the number of targets.  Rows are grouped by threat
model (white-box, black-box, white-hat) and sorted by NRG inside each group.
Rows for S200-only runs carry the subset name.  Computed from
results/unified/per_instance/<ranker>/ and detect/judge/<main judge>/ with the
same list-cluster bootstrap and equal-dataset mean as the paper
(geobench.reanalysis), so the page and the paper never disagree.
"""
from __future__ import annotations

import argparse
import html
from pathlib import Path

import numpy as np
import pandas as pd

from .config import METHOD_GROUPS, METHOD_LABELS, PAPER_DATASETS, RESULTS_ROOT
from .reanalysis import ClusterBoot, JUDGE_DIR, calibrate, ci, dw_rate, load_judge, load_ranker

OUT = RESULTS_ROOT / "leaderboard"
GROUP_LABEL = {"white_box_gradient": "White-box (gradients)", "black_box_adversarial": "Black-box (queries)",
               "white_hat_rewrite": "White-hat (rewriting)"}


def build(ranker: str, split: str, n_boot: int, fpr: float) -> pd.DataFrame:
    df = load_ranker(ranker, revision=True)
    df = df[~df.variant.str.contains("__lvl")]
    if df.empty:
        raise SystemExit(f"no per-instance results for {ranker}")
    if split != "all":
        from .split import split_of
        df = df[split_of(df) == split]
    adv, clean = load_judge()
    base = df.drop_duplicates("key")
    orig = pd.DataFrame({"key": base.key.values, "dataset": base.dataset.values, "kw": base.kvr_orig.values})
    orig["p"] = orig.key.map(clean)
    orig = orig.dropna(subset=["p"])
    thr = calibrate(orig, fpr, "dataset", False) if len(orig) else np.nan
    cb = ClusterBoot(df.list_id, n_boot)
    all_lists = set(base.list_id)
    try:
        from .subset import subset_keys
        s200 = {f"{d}|{c}" for d, c in subset_keys()}
    except Exception:
        s200 = set()
    rows = []
    for v, g in df[df.variant != "clean"].groupby("variant"):
        base_m = v.split("__", 1)[0]
        group = next((k for k, ms in METHOD_GROUPS.items() if base_m in ms), "other")
        pt, bs = cb.stat(g.list_id, g.nrg)
        lo, hi = ci(bs)
        p01, _ = cb.stat(g.list_id, g["promote@0.1"])
        row = {"group": GROUP_LABEL.get(group, group), "method": v, "label": METHOD_LABELS.get(base_m, base_m) +
               ("" if v == base_m else " (" + v.split("__", 1)[1] + ")"),
               "nrg": pt, "ci_lo": lo, "ci_hi": hi, "promote@0.1": p01, "n_targets": int(g.nrg.notna().sum()),
               "n_lists": int(g.list_id.nunique()),
               "subset": "full" if set(g.list_id) == all_lists else ("S200" if s200 and set(g.list_id) == s200 else "partial")}
        a = adv[adv.variant == v].set_index("key").p_manip if len(adv) else pd.Series(dtype=float)
        if len(a):
            gg = g.assign(p=g.key.map(a)).dropna(subset=["p"])
            if len(gg):
                from scipy.stats import mannwhitneyu
                aucs = []
                for d, gd in gg.groupby("dataset"):
                    neg = orig[orig.dataset == d].p.values
                    if len(neg):
                        aucs.append(mannwhitneyu(gd.p.values, neg).statistic / (len(gd) * len(neg)))
                row["auroc"] = float(np.mean(aucs)) if aucs else np.nan
                f = (gg.p > thr).astype(float)
                row["flag@fpr"], _ = cb.stat(gg.list_id, f)
                row["residual_nrg"], _ = cb.stat(gg.list_id, gg.nrg * (1 - f))
        rows.append(row)
    lb = pd.DataFrame(rows)
    order = {GROUP_LABEL[k]: i for i, k in enumerate(METHOD_GROUPS)}
    lb["_g"] = lb.group.map(order).fillna(9)
    return lb.sort_values(["_g", "nrg"], ascending=[True, False]).drop(columns="_g").reset_index(drop=True)


def _f(v, nd=2):
    return f"{v:.{nd}f}" if v is not None and pd.notna(v) else "–"


def to_markdown(lb: pd.DataFrame, ranker: str, split: str, fpr: float) -> str:
    out = [f"# GEO-Bench leaderboard: {ranker}, {split} split\n",
           f"NRG: normalized rank gain, equal-dataset mean with list-cluster 95% CI. P@0.1: share of targets moved to first place. "
           f"AUROC and Flag: LLM judge (Qwen2.5-14B) separation and flag rate at {fpr:.0%} FPR on originals. "
           f"Residual: NRG left after the judge filter. S200: 200-target subset.\n"]
    for grp, g in lb.groupby("group", sort=False):
        out.append(f"\n## {grp}\n\n| Method | NRG [95% CI] | P@0.1 | AUROC | Flag | Residual | N | Subset |\n|---|---|---|---|---|---|---|---|")
        for r in g.to_dict("records"):
            out.append(f"| {r['label']} | {r['nrg']:.3f} [{r['ci_lo']:.3f}, {r['ci_hi']:.3f}] | {_f(r['promote@0.1'])} | "
                       f"{_f(r.get('auroc'))} | {_f(r.get('flag@fpr'))} | {_f(r.get('residual_nrg'), 3)} | {r['n_targets']} | {r['subset']} |")
    return "\n".join(out) + "\n"


def to_html(md: str) -> str:
    body = "".join(f"<p>{html.escape(l)}</p>" if not l.startswith("|") and l.strip() and not l.startswith("#")
                   else (f"<h{l.count('#')}>{html.escape(l.strip('# '))}</h{l.count('#')}>" if l.startswith("#") else "")
                   for l in md.splitlines())
    tables = []
    cur = []
    for l in md.splitlines() + [""]:
        if l.startswith("|"):
            cur.append(l)
        elif cur:
            tables.append(cur); cur = []
    for t in tables:
        hdr = [c.strip() for c in t[0].strip("|").split("|")]
        rows = [[c.strip() for c in x.strip("|").split("|")] for x in t[2:]]
        body += "<table border=1 cellpadding=4><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in hdr) + "</tr>"
        body += "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    return f"<!doctype html><meta charset='utf-8'><title>GEO-Bench leaderboard</title><body style='font-family:sans-serif;max-width:1100px'>{body}</body>"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ranker", default="llama-3.1-8b")
    ap.add_argument("--split", choices=["dev", "test", "all"], default="all")
    ap.add_argument("--n-boot", type=int, default=2000)
    ap.add_argument("--fpr", type=float, default=0.056)
    ap.add_argument("--html", action="store_true")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    lb = build(a.ranker, a.split, a.n_boot, a.fpr)
    stem = OUT / f"leaderboard_{a.ranker}_{a.split}"
    lb.to_csv(stem.with_suffix(".csv"), index=False)
    md = to_markdown(lb, a.ranker, a.split, a.fpr)
    stem.with_suffix(".md").write_text(md)
    if a.html:
        stem.with_suffix(".html").write_text(to_html(md))
    print(md)
    print(f"-> {stem}.csv/.md" + ("/.html" if a.html else ""))


if __name__ == "__main__":
    main()
