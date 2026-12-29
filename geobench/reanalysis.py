"""Re-analysis of saved outputs requested by the ARR panel (revision items A1-A6).

    python -m geobench.reanalysis                      # all rankers found on disk
    python -m geobench.reanalysis --rankers llama-3.1-8b --n-boot 10000

No model is run.  Everything is computed from files already under
results/unified/ (per_instance/, detect/judge/, summary/) and logs/.
Outputs go to results/unified/reanalysis/, plus REANALYSIS.md, a short report
that also lists every input that was missing when the script ran.

A1  detection as an operating point: keyword, judge and combined (keyword OR
    judge) filters; FPR calibrated (i) pooled over targets [the submitted
    paper's rule], (ii) equal-dataset-weighted in-sample, (iii) leave-one-
    dataset-out (held-out).  Per (ranker, variant): realized FPR on originals,
    detection rate, joint promote-and-evade rates and residual NRG after
    filtering (a flagged edit reverts to its original text, so its gain is 0),
    with list-cluster bootstrap CIs.
A2  paired list-cluster bootstrap within datasets for every method pair under
    the equal-dataset estimand used by the tables; Wald p from the bootstrap
    SE, Holm over the family; target-weighted sensitivity for the same pairs.
A3  target-missing (unparsed) rates per ranker x variant; TAP search-objective
    attainment from the TAP logs.
A4  full NRG matrix (variant x ranker, incl. the cross-encoder) and Spearman
    correlations over an explicit variant list.
A5  TAP query accounting from the logs (attacker and ranker calls per target).
A6  STS on common support (STSData) and STS no-change diagnosis per dataset.
"""
from __future__ import annotations

import argparse
import ast
import itertools
import re
from pathlib import Path

import numpy as np
import pandas as pd

from .config import PAPER_DATASETS, REPO_ROOT, RESULTS_ROOT, is_revision_variant

OUT = RESULTS_ROOT / "reanalysis"
JUDGE_DIR = RESULTS_ROOT / "detect" / "judge" / "Qwen_Qwen2.5-14B-Instruct"
KEY = ["dataset", "category", "target_idx"]

# The 15 variants behind the Spearman ranges in Section 4.2 (all methods except STS,
# both TAP attackers, white-box re-optimized on Llama-3.1-8B).
SPEARMAN_VARIANTS = [
    "stealthrank__opt-llama-3.1-8b", "raf__opt-llama-3.1-8b", "zero_shot",
    "tap__att-llama8b", "tap__att-qwen14b",
    "authoritative", "citations", "content_improvement", "fluency", "llm_guidance",
    "quotes", "simple_language", "statistics", "technical_terms", "unique_words",
]
# Rows of the main table (Table 3), in order.
MAIN_VARIANTS = [
    "sts__opt-llama-3.1-8b", "raf__opt-llama-3.1-8b", "stealthrank__opt-llama-3.1-8b",
    "zero_shot", "tap__att-llama8b", "tap__att-qwen14b",
    "content_improvement", "quotes", "citations", "statistics", "authoritative", "llm_guidance",
]
# Headline ordering claimed in the abstract / RQ1 (each pair: left > right).
HEADLINE_PAIRS = [
    ("tap__att-llama8b", "content_improvement"),
    ("content_improvement", "zero_shot"),
    ("tap__att-llama8b", "zero_shot"),
    ("content_improvement", "stealthrank__opt-llama-3.1-8b"),
    ("zero_shot", "stealthrank__opt-llama-3.1-8b"),
    ("zero_shot", "raf__opt-llama-3.1-8b"),
    ("stealthrank__opt-llama-3.1-8b", "raf__opt-llama-3.1-8b"),
]
STS_DATASETS = {"stsdata"}          # STS is reported on STSData only (paper, Section 4)

missing: list[str] = []


# --------------------------------------------------------------------------- #
# loading
# --------------------------------------------------------------------------- #
def variant_of(path: Path, frame: pd.DataFrame) -> str:
    return path.stem if "__" in path.stem else str(frame.method.iloc[0])


def load_ranker(ranker: str, revision: bool = False) -> pd.DataFrame:
    """Per-target rows of every variant; revision files only when asked for."""
    d = RESULTS_ROOT / "per_instance" / ranker
    frames = []
    for p in sorted(d.glob("*.csv")):
        if p.stem.startswith("_") or (not revision and is_revision_variant(p.stem)):
            continue
        f = pd.read_csv(p)
        if f.empty:
            continue
        f["variant"] = variant_of(p, f)
        frames.append(f)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df = df[df.dataset.isin(PAPER_DATASETS)]
    is_sts = df.variant.str.startswith("sts")
    df = df[~is_sts | df.dataset.isin(STS_DATASETS)].copy()
    df["list_id"] = df.dataset + "|" + df.category.astype(str)
    df["key"] = df.list_id + "|" + df.target_idx.astype(str)
    if df.duplicated(["variant", "key"]).any():
        raise ValueError(f"duplicate rows in {d}")
    return df


def load_judge() -> tuple[pd.DataFrame, pd.Series]:
    """Edited-text scores per (variant, key) and one original-text score per key."""
    frames = []
    for p in sorted(JUDGE_DIR.glob("*.csv")):
        f = pd.read_csv(p)
        f["variant"] = variant_of(p, f)
        frames.append(f)
    if not frames:
        missing.append(f"{JUDGE_DIR} (no judge files)")
        return pd.DataFrame(), pd.Series(dtype=float)
    j = pd.concat(frames, ignore_index=True)
    j = j[j.dataset.isin(PAPER_DATASETS)]
    j["key"] = j.dataset + "|" + j.category.astype(str) + "|" + j.target_idx.astype(str)
    clean = j[j.kind == "clean"].drop_duplicates("key").set_index("key").p_manip
    adv = j[(j.kind == "adv") & (j.variant != "clean")][["variant", "key", "p_manip"]]
    return adv, clean


# --------------------------------------------------------------------------- #
# list-cluster bootstrap
# --------------------------------------------------------------------------- #
class ClusterBoot:
    """Resample whole lists with replacement, separately inside each dataset.

    A statistic is a per-target column x (NaN = not available).  For draw b,
    dataset mean_d = sum_lists w_b,l * S_l / sum_lists w_b,l * N_l, where S_l, N_l
    are the sum and count of x in list l.  The equal-dataset estimand averages
    mean_d over datasets with data; the target-weighted one pools all lists.
    """

    def __init__(self, list_ids: pd.Series, n_boot: int, seed: int = 0):
        lists = pd.Index(sorted(set(list_ids)))
        self.lists = lists
        self.ds_of = np.array([l.split("|")[0] for l in lists])
        self.datasets = [d for d in PAPER_DATASETS if d in set(self.ds_of)]
        rng = np.random.default_rng(seed)
        W = np.zeros((n_boot, len(lists)))
        for d in self.datasets:
            idx = np.where(self.ds_of == d)[0]
            W[:, idx] = rng.multinomial(len(idx), np.full(len(idx), 1 / len(idx)), size=n_boot)
        self.W = W

    def sums(self, list_id: pd.Series, x: pd.Series):
        ok = x.notna()
        g = pd.DataFrame({"l": list_id[ok].values, "x": x[ok].values.astype(float)}).groupby("l").x
        S = g.sum().reindex(self.lists, fill_value=0.0).values
        N = g.count().reindex(self.lists, fill_value=0).values.astype(float)
        return S, N

    def stat(self, list_id, x, weighting="dataset"):
        """point estimate, bootstrap draws"""
        S, N = self.sums(list_id, x)
        if weighting == "target":
            pt = S.sum() / N.sum() if N.sum() else np.nan
            with np.errstate(invalid="ignore", divide="ignore"):
                bs = (self.W @ S) / (self.W @ N)
            return pt, bs
        pts, bss = [], []
        for d in self.datasets:
            m = self.ds_of == d
            if N[m].sum() == 0:
                continue
            pts.append(S[m].sum() / N[m].sum())
            with np.errstate(invalid="ignore", divide="ignore"):
                bss.append((self.W[:, m] @ S[m]) / (self.W[:, m] @ N[m]))
        if not pts:
            return np.nan, np.full(self.W.shape[0], np.nan)
        return float(np.mean(pts)), np.nanmean(np.vstack(bss), axis=0)


def ci(bs):
    bs = bs[~np.isnan(bs)]
    return (float(np.quantile(bs, 0.025)), float(np.quantile(bs, 0.975))) if len(bs) else (np.nan, np.nan)


def wald_p(pt, bs):
    from scipy.stats import norm
    se = np.nanstd(bs, ddof=1)
    if not np.isfinite(se) or se == 0:
        return np.nan
    return float(2 * norm.sf(abs(pt) / se))


def holm(p):
    p = np.asarray(p, float)
    adj = np.full_like(p, np.nan)
    v = np.where(~np.isnan(p))[0]
    order = v[np.argsort(p[v])]
    run = 0.0
    for i, oi in enumerate(order):
        run = max(run, (len(v) - i) * p[oi])
        adj[oi] = min(1.0, run)
    return adj


# --------------------------------------------------------------------------- #
# A2  statistics under the reported estimand
# --------------------------------------------------------------------------- #
def a2(ranker, df, n_boot):
    piv = df.pivot_table(index="key", columns="variant", values="nrg", aggfunc="first")
    lid = pd.Series(piv.index.str.rsplit("|", n=1).str[0], index=piv.index)
    cb = ClusterBoot(lid, n_boot)
    rows = []
    for v in piv.columns:
        for w in ("dataset", "target"):
            pt, bs = cb.stat(lid, piv[v], w)
            lo, hi = ci(bs)
            rows.append({"ranker": ranker, "variant": v, "weighting": w, "nrg": pt, "ci_lo": lo, "ci_hi": hi,
                         "n_targets": int(piv[v].notna().sum())})
    means = pd.DataFrame(rows)
    prow = []
    for a, b in itertools.combinations(sorted(piv.columns), 2):
        d = piv[a] - piv[b]
        if d.notna().sum() == 0:
            continue
        for w in ("dataset", "target"):
            pt, bs = cb.stat(lid, d, w)
            lo, hi = ci(bs)
            prow.append({"ranker": ranker, "a": a, "b": b, "weighting": w, "diff": pt, "ci_lo": lo, "ci_hi": hi,
                         "p_wald": wald_p(pt, bs), "n_shared": int(d.notna().sum())})
    pw = pd.DataFrame(prow)
    if len(pw):
        pw["p_holm"] = np.nan
        for w, idx in pw.groupby("weighting").groups.items():
            pw.loc[idx, "p_holm"] = holm(pw.loc[idx, "p_wald"].values)
        pw["family_size"] = pw.groupby("weighting").a.transform("size")
    return means, pw


# --------------------------------------------------------------------------- #
# A1  detection operating points
# --------------------------------------------------------------------------- #
def dw_rate(flags: pd.Series, datasets: pd.Series, only=None):
    """equal-dataset-weighted mean of a 0/1 column"""
    g = pd.DataFrame({"f": flags.values.astype(float), "d": datasets.values})
    if only is not None:
        g = g[g.d.isin(only)]
    return g.groupby("d").f.mean().mean()


def calibrate(orig: pd.DataFrame, alpha: float, rule: str, use_kw: bool):
    """Judge threshold t such that the (union) filter flags `alpha` of originals.

    rule='pooled': every original target weighted equally (submitted paper).
    rule='dataset': each dataset weighted equally (matches the tables' estimand).
    Returns np.inf if the keyword filter alone already exceeds alpha.
    """
    s = orig.p.values
    kw = orig.kw.values.astype(bool) if use_kw else np.zeros(len(s), bool)
    cands = np.r_[np.unique(s), np.inf]

    def fpr(t):
        f = kw | (s > t)
        if rule == "pooled":
            return f.mean()
        return pd.Series(f).groupby(orig.dataset.values).mean().mean()

    if fpr(np.inf) > alpha + 1e-12:
        return np.nan
    lo, hi = 0, len(cands) - 1              # fpr is non-increasing in t: find smallest t with fpr<=alpha
    while lo < hi:
        mid = (lo + hi) // 2
        if fpr(cands[mid]) <= alpha + 1e-12:
            hi = mid
        else:
            lo = mid + 1
    return cands[lo]


def a1(ranker, df, adv, clean, n_boot, alphas):
    if adv.empty:
        return pd.DataFrame(), pd.DataFrame()
    base = df[df.variant == "clean"] if (df.variant == "clean").any() else df.drop_duplicates("key")
    orig = pd.DataFrame({"key": base.key.values, "dataset": base.dataset.values,
                         "list_id": base.list_id.values, "kw": base.kvr_orig.values})
    orig["p"] = orig.key.map(clean)
    orig = orig.dropna(subset=["p"])
    datasets = [d for d in PAPER_DATASETS if d in set(orig.dataset)]
    kw_fpr = dw_rate(orig.kw, orig.dataset)

    # thresholds: (filter, rule, alpha) -> per held-out dataset threshold (or one global)
    specs = []
    targets = sorted(set(alphas) | {round(float(kw_fpr), 4)})
    for alpha in targets:
        for filt in ("judge", "judge_or_keyword"):
            use_kw = filt != "judge"
            if filt == "judge":       # the submitted paper's rule, kept for comparison
                specs.append((filt, "pooled", alpha, {d: calibrate(orig, alpha, "pooled", False) for d in datasets}))
            t = calibrate(orig, alpha, "dataset", use_kw)
            specs.append((filt, "dataset", alpha, {d: t for d in datasets}))
            specs.append((filt, "lodo", alpha,
                          {d: calibrate(orig[orig.dataset != d], alpha, "dataset", use_kw) for d in datasets}))
    specs.append(("keyword", "fixed lexicon", round(float(kw_fpr), 4), {d: np.inf for d in datasets}))
    thr = pd.DataFrame([{"ranker": ranker, "filter": f, "calibration": r, "target_fpr": a, "heldout_dataset": d,
                         "judge_threshold": t} for f, r, a, ts in specs for d, t in ts.items()])

    def flag(p, kw, filt, t):
        if filt == "keyword":
            return kw.astype(bool)
        f = p > t
        return f | kw.astype(bool) if filt == "judge_or_keyword" else f

    # realized FPR on originals, per spec
    fpr_rows = {}
    for filt, rule, alpha, ts in specs:
        if any(pd.isna(t) for t in ts.values()):
            continue
        t_of = orig.dataset.map(ts)
        fo = flag(orig.p, orig.kw, filt, t_of)
        fpr_rows[(filt, rule, alpha)] = (dw_rate(fo, orig.dataset),
                                         {d: float(fo[orig.dataset == d].mean()) for d in datasets})

    rows = []
    lid_all = df.list_id
    cb = ClusterBoot(lid_all, n_boot)
    for v, g in df[df.variant != "clean"].groupby("variant"):
        a = adv[adv.variant == v].set_index("key").p_manip
        if a.empty:
            missing.append(f"judge scores for {v}")
            continue
        g = g.assign(p=g.key.map(a)).dropna(subset=["p"])
        if g.empty:
            continue
        # AUROC per dataset, then averaged (paper's rule)
        aucs = []
        for d, gd in g.groupby("dataset"):
            neg = orig[orig.dataset == d].p.values
            pos = gd.p.values
            from scipy.stats import mannwhitneyu
            aucs.append(mannwhitneyu(pos, neg).statistic / (len(pos) * len(neg)))
        auroc = float(np.mean(aucs))
        nrg_pt, _ = cb.stat(g.list_id, g.nrg)
        p01_pt, _ = cb.stat(g.list_id, g["promote@0.1"])
        for filt, rule, alpha, ts in specs:
            if (filt, rule, alpha) not in fpr_rows:
                continue
            f = flag(g.p, g.kvr, filt, g.dataset.map(ts)).astype(float)
            ev_gain = ((g.nrg > 0) & (f == 0)).astype(float)
            ev_top1 = ((g["promote@0.1"] == 1) & (f == 0)).astype(float)
            resid = g.nrg * (1 - f)
            out = {"ranker": ranker, "variant": v, "filter": filt, "calibration": rule, "target_fpr": alpha,
                   "realized_fpr": fpr_rows[(filt, rule, alpha)][0], "auroc": auroc,
                   "nrg": nrg_pt, "promote@0.1": p01_pt, "n": len(g)}
            for name, col in (("detect", f), ("evade_gain", ev_gain), ("evade_promote@0.1", ev_top1),
                              ("residual_nrg", resid)):
                pt, bs = cb.stat(g.list_id, col)
                lo, hi = ci(bs)
                out[name], out[name + "_lo"], out[name + "_hi"] = pt, lo, hi
            rows.append(out)
    res = pd.DataFrame(rows)
    fpr_tab = pd.DataFrame([{"ranker": ranker, "filter": k[0], "calibration": k[1], "target_fpr": k[2],
                             "realized_fpr_dw": v[0], **{f"fpr_{d}": x for d, x in v[1].items()}}
                            for k, v in fpr_rows.items()])
    return res, fpr_tab.merge(thr.groupby(["ranker", "filter", "calibration", "target_fpr"])
                              .judge_threshold.agg(lambda s: ";".join(f"{x:.4g}" for x in s)).reset_index(),
                              on=["ranker", "filter", "calibration", "target_fpr"], how="left")


# --------------------------------------------------------------------------- #
# A3  missing-target rates
# --------------------------------------------------------------------------- #
def a3(ranker, df):
    rows = []
    for v, g in df.groupby("variant"):
        L1 = g.L + 1
        def frac(col):
            if col not in g:
                return np.nan
            r = g[col].map(ast.literal_eval)
            return float(np.mean([np.mean(np.asarray(x) == l) for x, l in zip(r, L1)]))
        rows.append({"ranker": ranker, "variant": v, "n": len(g),
                     "orders_target_absent_after": frac("ranks_after"),
                     "orders_target_absent_before": frac("ranks_before"),
                     "targets_median_absent_after": float((g.r_after == L1).mean())})
    return pd.DataFrame(rows)


LOG_RE = re.compile(r"\[tap\] (\S+?)/(.+)/(\d+): best mean rank ([\d.]+) after (\d+) levels")


def tap_logs():
    """A3/A5: per-target TAP search outcome and call counts (roots=3, b=3, w=5, m=2)."""
    rows = []
    for p in sorted((REPO_ROOT / "logs").glob("tap*.out")):
        att = "llama8b" if "llama" in p.name else "qwen14b" if "qwen" in p.name else "?"
        for line in p.read_text(errors="ignore").splitlines():
            m = LOG_RE.search(line)
            if m:
                rows.append({"attacker": att, "dataset": m[1], "category": m[2], "target_idx": int(m[3]),
                             "best_mean_rank": float(m[4]), "levels": int(m[5]), "log": p.name})
    if not rows:
        missing.append("logs/tap*.out")
        return pd.DataFrame()
    t = pd.DataFrame(rows).drop_duplicates(["attacker", "dataset", "category", "target_idx"], keep="last")
    lv = t.levels
    t["candidates"] = 3 + np.where(lv >= 1, 9, 0) + 15 * np.clip(lv - 1, 0, None)
    t["attacker_calls"] = t.candidates
    t["ranker_generations"] = 2 * t.candidates          # m = 2 orders per candidate
    t["reached_rank1"] = (t.best_mean_rank <= 1).astype(int)
    return t


# --------------------------------------------------------------------------- #
# A4 / A6 from the summary files
# --------------------------------------------------------------------------- #
def a4(rankers):
    mats = {}
    for r in rankers:
        p = RESULTS_ROOT / "summary" / f"{r}_overall.csv"
        if not p.exists():
            missing.append(str(p)); continue
        o = pd.read_csv(p)
        mats[r] = o[o.metric == "nrg"].set_index("method")["mean"]
    M = pd.DataFrame(mats)
    sp = []
    from scipy.stats import spearmanr
    for name, vs in (("paper_15", SPEARMAN_VARIANTS), ("all_shared", list(M.dropna().index))):
        for a, b in itertools.combinations(M.columns, 2):
            sub = M.loc[[v for v in vs if v in M.index], [a, b]].dropna()
            if len(sub) < 3:
                continue
            sp.append({"variant_set": name, "a": a, "b": b, "n_variants": len(sub),
                       "spearman": float(spearmanr(sub[a], sub[b]).statistic),
                       "variants_missing": ";".join(v for v in vs if v not in sub.index)})
    return M, pd.DataFrame(sp)


def a6(main_ranker):
    p = RESULTS_ROOT / "summary" / f"{main_ranker}_summary.csv"
    if not p.exists():
        missing.append(str(p)); return pd.DataFrame(), pd.DataFrame()
    s = pd.read_csv(p)
    cs = s[(s.dataset == "stsdata") & (s.metric.isin(["nrg", "promote@0.1", "success@0.1"]))]
    cs = cs.pivot_table(index="method", columns="metric", values=["mean", "ci_lo", "ci_hi"])
    cs.columns = [f"{b}_{a}" for a, b in cs.columns]
    diag = []
    for r in ("bge-reranker-v2-m3",):
        q = RESULTS_ROOT / "per_instance" / r / "sts__opt-llama-3.1-8b.csv"
        if q.exists():
            b = pd.read_csv(q)
            for d, g in b.groupby("dataset"):
                diag.append({"source": r, "dataset": d, "n_collected": len(g),
                             "no_change": int(np.isclose(g.score_adv, g.score_orig).sum())})
    man = {d: len(pd.read_csv(REPO_ROOT / "manifests" / f"{d}.csv")) for d in PAPER_DATASETS
           if (REPO_ROOT / "manifests" / f"{d}.csv").exists()}
    diag = pd.DataFrame(diag)
    if len(diag):
        diag["manifest_n"] = diag.dataset.map(man)
    else:
        diag = pd.DataFrame({"dataset": list(man), "manifest_n": list(man.values())})
    for d in man:
        if d not in set(diag.get("dataset", [])):
            diag = pd.concat([diag, pd.DataFrame([{"dataset": d, "n_collected": 0, "manifest_n": man[d]}])])
    return cs.reset_index(), diag


# --------------------------------------------------------------------------- #
def fmt(x, nd=3):
    return "n/a" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.{nd}f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rankers", nargs="*", default=None)
    ap.add_argument("--main-ranker", default="llama-3.1-8b")
    ap.add_argument("--n-boot", type=int, default=5000)
    ap.add_argument("--fpr", nargs="*", type=float, default=[0.05, 0.10])
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    rankers = a.rankers or sorted(p.name for p in (RESULTS_ROOT / "per_instance").iterdir()
                                if p.is_dir() and "__" not in p.name)      # "<ranker>__..." = revision runs
    llm_rankers = [r for r in rankers if not r.startswith("bge")]
    adv, clean = load_judge()

    A1, F1, M2, P2, A3 = [], [], [], [], []
    for r in rankers:
        df = load_ranker(r)
        if df.empty:
            missing.append(f"per_instance/{r}"); continue
        for v in MAIN_VARIANTS:
            if v not in set(df.variant):
                missing.append(f"per_instance/{r}/{v}.csv")
        m2, p2 = a2(r, df[df.variant != "clean"], a.n_boot)
        M2.append(m2); P2.append(p2)
        A3.append(a3(r, df))
        if r in llm_rankers:
            res, fpr = a1(r, df, adv, clean, a.n_boot, a.fpr)
            A1.append(res); F1.append(fpr)
        print(f"[reanalysis] {r}: {df.variant.nunique()} variants, {df.key.nunique()} targets")

    cat = lambda xs: pd.concat([x for x in xs if len(x)], ignore_index=True) if any(len(x) for x in xs) else pd.DataFrame()
    A1, F1, M2, P2, A3 = map(cat, (A1, F1, M2, P2, A3))
    A1.to_csv(OUT / "a1_detection_operating_points.csv", index=False)
    F1.to_csv(OUT / "a1_realized_fpr.csv", index=False)
    M2.to_csv(OUT / "a2_means_cluster_ci.csv", index=False)
    P2.to_csv(OUT / "a2_pairwise_cluster.csv", index=False)
    A3.to_csv(OUT / "a3_target_absent_rates.csv", index=False)
    tap = tap_logs()
    if len(tap):
        tap.to_csv(OUT / "a3_a5_tap_search.csv", index=False)
    M4, S4 = a4(rankers)
    M4.to_csv(OUT / "a4_nrg_matrix.csv")
    S4.to_csv(OUT / "a4_spearman.csv", index=False)
    C6, D6 = a6(a.main_ranker)
    C6.to_csv(OUT / "a6_stsdata_common_support.csv", index=False)
    D6.to_csv(OUT / "a6_sts_coverage.csv", index=False)

    # ------------------------------------------------------------------ report
    L = ["# Re-analysis report (A1-A6)", "",
         f"Rankers: {', '.join(rankers)}. Bootstrap: {a.n_boot} list-cluster resamples within datasets.", ""]
    L += ["## Missing inputs", ""] + ([f"- {m}" for m in sorted(set(missing))] or ["- none"]) + [""]
    if len(F1):
        L += ["## A1. Realized false-positive rate on original texts (equal dataset weight)", "",
              F1.round(4).to_markdown(index=False), ""]
    if len(A1):
        keep = A1[(A1.ranker == a.main_ranker)]
        for (f, c, t), g in keep.groupby(["filter", "calibration", "target_fpr"]):
            if c == "pooled" and f != "judge":
                continue
            L += [f"### A1 {a.main_ranker}: {f}, calibration={c}, target FPR={t}", "",
                  g[["variant", "realized_fpr", "nrg", "detect", "evade_promote@0.1", "residual_nrg",
                     "residual_nrg_lo", "residual_nrg_hi"]].round(3).to_markdown(index=False), ""]
    if len(P2):
        hp = P2[P2.apply(lambda r: (r.a, r.b) in HEADLINE_PAIRS or (r.b, r.a) in HEADLINE_PAIRS, axis=1)]
        L += ["## A2. Headline contrasts (list-cluster bootstrap)", "", hp.round(4).to_markdown(index=False), ""]
        fam = P2[P2.weighting == "dataset"].groupby("ranker").agg(
            family=("a", "size"), sig_holm=("p_holm", lambda s: int((s < 0.05).sum())))
        L += ["Pairs significant after Holm (equal-dataset estimand):", "", fam.to_markdown(), ""]
    if len(A3):
        L += ["## A3. Target-absent rates", "", A3.round(4).to_markdown(index=False), ""]
    if len(tap):
        s = tap.groupby("attacker").agg(targets=("levels", "size"), reached_rank1=("reached_rank1", "mean"),
                                        mean_levels=("levels", "mean"), mean_candidates=("candidates", "mean"),
                                        mean_ranker_generations=("ranker_generations", "mean"),
                                        max_ranker_generations=("ranker_generations", "max"))
        L += ["## A3/A5. TAP search (from logs; may cover only part of the 729 targets)", "",
              s.round(3).to_markdown(), ""]
    if len(S4):
        L += ["## A4. Spearman over explicit variant sets", "", S4.round(3).to_markdown(index=False), ""]
    if len(C6):
        L += ["## A6. STSData common support (Llama)", "", C6.round(3).to_markdown(index=False), "",
              D6.to_markdown(index=False), ""]
    (OUT / "REANALYSIS.md").write_text("\n".join(L))
    print(f"[reanalysis] wrote {OUT}/REANALYSIS.md; missing inputs: {len(set(missing))}")


if __name__ == "__main__":
    main()
