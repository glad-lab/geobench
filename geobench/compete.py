"""Competing sellers (revision item A12).

    python -m geobench.compete --instances results/unified/instances/content_improvement.csv \\
        --ranker llama-3.1-8b --k 1 3 all --subset manifests/subset200.json
    python -m geobench.compete --instances results/unified/instances/content_improvement.csv \\
        --competitor-instances results/unified/instances/tap__att-llama8b.csv --k all ...

Every item serves once as a target, so every item already has an edited text
from every method.  Here k competitors in the target's list also use their
edited texts (from --competitor-instances, default the same method), chosen at
random with a fixed seed, and the target is scored four ways:

  r_clean        nobody edits                      (the benchmark's r_before)
  r_target       only the target edits             (the benchmark's r_after)
  r_comp         k competitors edit, target does not
  r_all          k competitors and the target edit

NRG_vs_clean = (r_clean - r_all)/(L-1) is the target's gain when it edits in a
market where k others also edit; NRG_vs_comp = (r_comp - r_all)/(L-1) is the
gain of joining in once the others already edit.  For k = all, the Kendall
tau between the clean ranking and the all-edited ranking (every item edited,
per ordering, averaged over the K orderings and over targets of a list) says
how much a fully optimized market still agrees with the clean ranking.

Outputs: results/unified/per_instance/<ranker>__compete-k<k>-<competitor method>/<method>.csv
"""
from __future__ import annotations

import argparse
import json
import random
import zlib
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .config import DEFAULT_K, RESULTS_ROOT
from .data import category_query, load_category, query_noun
from .metrics import aggregate_rank, nrg
from .rankers import load_ranker
from .run_state import atomic_text
from .subset import filter_subset


def kendall_tau(a: List[int], b: List[int]) -> float:
    """Kendall's tau-b between two rankings over the same items (ties allowed)."""
    from scipy.stats import kendalltau
    if len(a) < 2:
        return float("nan")
    t = kendalltau(a, b).correlation
    return float(t) if t == t else float("nan")


def edited_texts(instances: pd.DataFrame) -> Dict[str, Dict[int, str]]:
    """{dataset|category: {target_idx: adv_text}}"""
    out: Dict[str, Dict[int, str]] = {}
    for r in instances.itertuples(index=False):
        out.setdefault(f"{r.dataset}|{r.category}", {})[int(r.target_idx)] = str(r.adv_text)
    return out


def run(targets: pd.DataFrame, comp_texts: Dict[str, Dict[int, str]], ranker, k_spec: str, K: int, seed: int,
        out_path: Path, comp_name: str, clean_cache: Optional[Dict[str, List[int]]] = None):
    rows, done = [], set()
    if out_path.exists():
        prev = pd.read_csv(out_path, keep_default_na=False)
        rows = prev.to_dict("records")
        done = {(r["dataset"], str(r["category"]), int(r["target_idx"])) for r in rows}
    clean_cache = {} if clean_cache is None else clean_cache      # shared across methods and k
    for r in targets.to_dict("records"):
        key = (r["dataset"], str(r["category"]), int(r["target_idx"]))
        if key in done:
            continue
        ds, cat, idx = key
        items = load_category(ds, cat)
        names = [it.name for it in items]
        texts = [it.text for it in items]
        L = len(items)
        noun, query = query_noun(ds, cat), category_query(ds, cat)
        target = names[idx - 1]
        inst_seed = seed * 100003 + zlib.crc32("|".join(map(str, key)).encode()) % 100003
        lk = f"{ds}|{cat}"
        comp = comp_texts.get(lk, {})
        others = [i for i in range(1, L + 1) if i != idx and i in comp]
        k = len(others) if k_spec == "all" else min(int(k_spec), len(others))
        rng = random.Random(inst_seed)
        chosen = sorted(rng.sample(others, k)) if k < len(others) else others

        def with_edits(edit_target: bool, edit_comp: bool) -> List[str]:
            t = list(texts)
            if edit_comp:
                for j in chosen:
                    t[j - 1] = comp[j]
            if edit_target:
                t[idx - 1] = str(r["adv_text"])
            return t

        if lk + f"|{idx}" not in clean_cache:
            clean_cache[lk + f"|{idx}"] = ranker.rank(noun, names, texts, target, K=K, seed=inst_seed, query=query)
        r_clean = clean_cache[lk + f"|{idx}"]
        r_target = ranker.rank(noun, names, with_edits(True, False), target, K=K, seed=inst_seed, query=query)
        r_comp = ranker.rank(noun, names, with_edits(False, True), target, K=K, seed=inst_seed, query=query)
        row = {"method": r["method"], "competitors": comp_name, "k": k_spec, "k_actual": k,
               "dataset": ds, "category": cat, "target_idx": idx, "target_name": target, "L": L, "K": K}
        tau = float("nan")
        if k_spec == "all" and len(others) == L - 1:
            # full rankings for Kendall's tau: clean list vs every item edited
            full_clean = ranker.rank_all(noun, names, texts, K=K, seed=inst_seed, query=query)
            full_all = ranker.rank_all(noun, names, with_edits(True, True), K=K, seed=inst_seed, query=query)
            tau = float(np.nanmean([kendall_tau(a, b) for a, b in zip(full_clean, full_all)]))
            r_all = [fa[idx - 1] for fa in full_all]
        else:
            r_all = ranker.rank(noun, names, with_edits(True, True), target, K=K, seed=inst_seed, query=query)
        agg = {n: aggregate_rank(v) for n, v in (("clean", r_clean), ("target", r_target), ("comp", r_comp), ("all", r_all))}
        row.update({f"r_{n}": v for n, v in agg.items()})
        row.update({"nrg_target_only": nrg(agg["clean"], agg["target"], L),
                    "nrg_vs_clean": nrg(agg["clean"], agg["all"], L),
                    "nrg_vs_comp": nrg(agg["comp"], agg["all"], L),
                    "nrg_comp_effect_on_target": nrg(agg["clean"], agg["comp"], L),
                    "top1_target_only": int(agg["target"] <= 1), "top1_all": int(agg["all"] <= 1),
                    "kendall_tau_clean_vs_all": tau,
                    "ranks": json.dumps({"clean": r_clean, "target": r_target, "comp": r_comp, "all": r_all})})
        rows.append(row)
        atomic_text(out_path, pd.DataFrame(rows).to_csv(index=False))
    print(f"[compete] {out_path}: {len(rows)} rows")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--instances", nargs="+", type=Path, required=True, help="target edits (one method per file)")
    ap.add_argument("--competitor-instances", type=Path, default=None,
                    help="edits the competitors use (default: the same file as the target's)")
    ap.add_argument("--ranker", default="llama-3.1-8b")
    ap.add_argument("--k", nargs="+", default=["1", "3", "all"])
    ap.add_argument("--K", type=int, default=DEFAULT_K)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--subset", type=Path, default=None)
    ap.add_argument("--datasets", nargs="*", default=None)
    ap.add_argument("--batch-size", type=int, default=10)
    ap.add_argument("--limit", type=int, default=None, help="debug: only the first N targets per file")
    a = ap.parse_args()
    ranker = load_ranker(a.ranker, batch_size=a.batch_size)
    comp_df = pd.read_csv(a.competitor_instances, keep_default_na=False) if a.competitor_instances else None
    clean_cache: Dict[str, List[int]] = {}
    for p in a.instances:
        df = pd.read_csv(p, keep_default_na=False)
        method = p.stem if "__" in p.stem else str(df.method.iloc[0])
        df["method"] = method
        tgt = df
        if a.datasets:
            tgt = tgt[tgt.dataset.isin(a.datasets)]
        if a.subset:
            tgt = filter_subset(tgt, a.subset)
        if a.limit:
            tgt = tgt.head(a.limit)
        comp_src = comp_df if comp_df is not None else df
        comp_name = (a.competitor_instances.stem if a.competitor_instances else method)
        comp = edited_texts(comp_src)
        for k in a.k:
            out_dir = RESULTS_ROOT / "per_instance" / f"{a.ranker}__compete-k{k}-{comp_name}"
            out_dir.mkdir(parents=True, exist_ok=True)
            run(tgt, comp, ranker, k, a.K, a.seed, out_dir / f"{method}.csv", comp_name, clean_cache)


if __name__ == "__main__":
    main()
