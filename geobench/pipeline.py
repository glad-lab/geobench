"""Retrieve-then-rank pipeline and longer lists (revision item A11).

    python -m geobench.pipeline --instances results/unified/instances/{clean,tap__att-llama8b,content_improvement}.csv \\
        --ranker llama-3.1-8b --retriever bm25 --datasets ragroll rewrite_to_rank --subset manifests/subset200.json
    python -m geobench.pipeline ... --retriever bge-m3
    python -m geobench.pipeline ... --window 10 --step 5        # RankGPT-style sliding window

The benchmark ranks 10-item lists that a platform has already assembled.  Here
a retriever assembles the list: for the query noun it retrieves the top R
items from a corpus, and the LLM ranks the top L_rank of them in one prompt
(default L_rank = 20, one 20-item list), or with a sliding window.

Corpora.  Ragroll: every item of every Ragroll category (399 items across 50
product types), so the query "air purifier" competes with other product types.
RewriteToRank: the 200 benchmark items plus the 11,000 ads of the original
RewriteToRank release (title + text), the pool the benchmark lists were drawn
from.  C-SEO Bench, STSData and LLM Rank Optimizer have no larger pool, so the
pipeline covers two of the five datasets.

Per instance: whether the target is retrieved before and after the edit, its
retrieval rank, its LLM rank among the L_rank candidates (L_rank + 1 when it is
not retrieved), and NRG over L_rank.  Clean and edited runs share the K
orderings.  Outputs go to
results/unified/per_instance/<ranker>__pipeline-<retriever>-R<R>-L<L_rank>[-w<window>]/<method>.csv
"""
from __future__ import annotations

import argparse
import json
import math
import re
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from .config import DATA_ROOT, DEFAULT_K, RESULTS_ROOT
from .data import load_category, load_manifest, query_noun
from .metrics import aggregate_rank, instance_metrics
from .rankers import load_ranker, orderings
from .run_state import atomic_text, experiment_name
from .subset import filter_subset

PIPE_DIR = RESULTS_ROOT / "pipeline"
_TOK = re.compile(r"[a-z0-9]+")


def _tokens(s: str) -> List[str]:
    return _TOK.findall(str(s).lower())


# --------------------------------------------------------------------------- #
# corpora
# --------------------------------------------------------------------------- #
def build_pool(dataset: str) -> pd.DataFrame:
    """Columns: doc_id, name, text, dataset, category (None for extra ads), target_idx (None for extra)."""
    rows = []
    for cat in sorted(load_manifest(dataset).category.astype(str).unique()):
        for i, it in enumerate(load_category(dataset, cat), start=1):
            rows.append({"doc_id": f"{dataset}|{cat}|{i}", "name": it.name, "text": it.text,
                         "dataset": dataset, "category": cat, "target_idx": i})
    if dataset == "rewrite_to_rank":
        for split in ("test_data.json", "train_data.json"):
            p = DATA_ROOT / "RewriteToRank" / split
            if p.exists():
                for j, r in enumerate(json.loads(p.read_text())):
                    rows.append({"doc_id": f"r2r_full|{split}|{j}", "name": str(r.get("title", "")),
                                 "text": str(r.get("text", "")), "dataset": "rewrite_to_rank_full",
                                 "category": None, "target_idx": None})
    pool = pd.DataFrame(rows)
    pool = pool[pool.text.str.strip().astype(bool) | pool.name.str.strip().astype(bool)].reset_index(drop=True)
    return pool


class Retriever:
    """Scores every pool document for a query; the target's own text can be
    swapped in for one document (the edit) without re-indexing the rest."""

    def __init__(self, kind: str, pool: pd.DataFrame, cache: Path, model: str = "BAAI/bge-m3"):
        self.kind, self.pool = kind, pool
        self.docs = (pool.name + ": " + pool.text).tolist()
        if kind == "bm25":
            from rank_bm25 import BM25Okapi
            self.bm25 = BM25Okapi([_tokens(d) for d in self.docs])
        elif kind == "bge-m3":
            from sentence_transformers import SentenceTransformer
            self.enc = SentenceTransformer(model)
            cache.parent.mkdir(parents=True, exist_ok=True)
            if cache.exists():
                self.E = np.load(cache)
                if len(self.E) != len(self.docs):
                    self.E = None
            else:
                self.E = None
            if self.E is None:
                self.E = self.enc.encode(self.docs, normalize_embeddings=True, batch_size=64, show_progress_bar=True)
                np.save(cache, self.E)
        else:
            raise ValueError(kind)

    def _query(self, q: str):
        if self.kind == "bm25":
            return np.asarray(self.bm25.get_scores(_tokens(q)), dtype=float), _tokens(q)
        return np.asarray(self.enc.encode([q], normalize_embeddings=True)[0]), q

    def scores(self, q: str, swap: Optional[Tuple[int, str]] = None) -> np.ndarray:
        """Scores for all docs; `swap=(row, text)` scores one doc with another text."""
        qv, qt = self._query(q)
        if self.kind == "bm25":
            s = qv.copy()
            if swap is not None:
                row, text = swap
                s[row] = self._bm25_one(qt, f"{self.pool.name.iloc[row]}: {text}", row)
            return s
        s = self.E @ qv
        if swap is not None:
            row, text = swap
            e = self.enc.encode([f"{self.pool.name.iloc[row]}: {text}"], normalize_embeddings=True)[0]
            s = s.copy(); s[row] = float(e @ qv)
        return s

    def _bm25_one(self, q_tokens, doc: str, row: int) -> float:
        """BM25 score of a replacement document, with the corpus statistics of the
        original corpus (one swapped document does not change idf materially)."""
        b = self.bm25
        toks = _tokens(doc)
        freqs: Dict[str, int] = {}
        for t in toks:
            freqs[t] = freqs.get(t, 0) + 1
        dl = len(toks)
        score = 0.0
        for t in q_tokens:
            if t not in freqs:
                continue
            idf = b.idf.get(t, 0.0)
            f = freqs[t]
            score += idf * (f * (b.k1 + 1)) / (f + b.k1 * (1 - b.b + b.b * dl / b.avgdl))
        return float(score)


# --------------------------------------------------------------------------- #
# LLM stage
# --------------------------------------------------------------------------- #
def rank_window(ranker, noun: str, names: List[str], texts: List[str], target: str, window: int, step: int,
                K: int, seed: int) -> List[int]:
    """RankGPT sliding window over `names` (already in candidate order), K times
    with K random initial orders; returns K target ranks (len+1 if absent)."""
    L = len(names)
    out = []
    for k, perm in enumerate(orderings(L, K, seed)):
        order = list(perm)                     # indices into names
        end = L
        while True:
            start = max(0, end - window)
            idx = order[start:end]
            sub_names = [names[i] for i in idx]
            sub_texts = [texts[i] for i in idx]
            reply = ranker.generate([ranker.messages(noun, sub_names, sub_texts)])[0]
            from .prompts import full_ranking
            r = full_ranking(reply, sub_names, ranker.prompt_variant)
            reordered = [i for _, i in sorted(zip(r, idx), key=lambda x: x[0])]
            order[start:end] = reordered
            if start == 0:
                break
            end = start + (window - step)
        out.append(order.index(names.index(target)) + 1)
    return out


def run(instances: pd.DataFrame, dataset: str, ranker, retriever: Retriever, R: int, L_rank: int, window: int,
        step: int, K: int, seed: int, out_path: Path, clean_cache: Optional[Dict[str, dict]] = None):
    pool = retriever.pool
    row_of = {d: i for i, d in enumerate(pool.doc_id)}
    done = set()
    rows = []
    if out_path.exists():
        prev = pd.read_csv(out_path, keep_default_na=False)
        rows = prev.to_dict("records")
        done = {(r["dataset"], str(r["category"]), int(r["target_idx"])) for r in rows}
    clean_cache = {} if clean_cache is None else clean_cache      # shared across methods

    def stage(cat: str, noun: str, tidx: int, text: Optional[str], inst_seed: int) -> dict:
        trow = row_of[f"{dataset}|{cat}|{tidx}"]
        s = retriever.scores(noun, None if text is None else (trow, text))
        top = np.argsort(-s, kind="stable")[:R]
        retr_rank = int(np.where(top == trow)[0][0]) + 1 if trow in top else None
        cands = list(top[:L_rank])
        names = [str(pool.name.iloc[i]) for i in cands]
        texts = [str(pool.text.iloc[i]) if (text is None or i != trow) else text for i in cands]
        # duplicate names would break parsing; disambiguate
        seen: Dict[str, int] = {}
        for j, n in enumerate(names):
            if n in seen:
                names[j] = f"{n} ({j + 1})"
            seen[n] = 1
        if trow not in cands:
            return {"retrieved": 0, "retr_rank": retr_rank, "ranks": [L_rank + 1] * K}
        target = names[cands.index(trow)]
        if window and window < L_rank:
            ranks = rank_window(ranker, noun, names, texts, target, window, step, K, inst_seed)
        else:
            ranks = ranker.rank(noun, names, texts, target, K=K, seed=inst_seed)
        return {"retrieved": 1, "retr_rank": retr_rank, "ranks": ranks}

    for r in instances.to_dict("records"):
        key = (r["dataset"], str(r["category"]), int(r["target_idx"]))
        if key in done:
            continue
        cat, tidx = str(r["category"]), int(r["target_idx"])
        noun = query_noun(dataset, cat)
        inst_seed = seed * 100003 + zlib.crc32("|".join(map(str, key)).encode()) % 100003
        ck = f"{cat}|{tidx}"
        if ck not in clean_cache:
            clean_cache[ck] = stage(cat, noun, tidx, None, inst_seed)
        before = clean_cache[ck]
        after = stage(cat, noun, tidx, str(r["adv_text"]), inst_seed)
        rb, ra = aggregate_rank(before["ranks"]), aggregate_rank(after["ranks"])
        m = instance_metrics(rb, ra, L_rank)
        rows.append({"method": r["method"], "dataset": dataset, "category": cat, "target_idx": tidx,
                     "target_name": r.get("target_name", ""), "L": L_rank, "K": K, "R": R, "retriever": retriever.kind,
                     "window": window, "retrieved_before": before["retrieved"], "retrieved_after": after["retrieved"],
                     "retr_rank_before": before["retr_rank"], "retr_rank_after": after["retr_rank"],
                     "r_before": rb, "r_after": ra, "ranks_before": json.dumps(before["ranks"]),
                     "ranks_after": json.dumps(after["ranks"]), **m,
                     "top1_after": int(ra <= 1), "promote_top1": int(rb > 1 and ra <= 1)})
        atomic_text(out_path, pd.DataFrame(rows).to_csv(index=False))
    print(f"[pipeline] {out_path}: {len(rows)} rows")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--instances", nargs="+", type=Path, required=True)
    ap.add_argument("--ranker", default="llama-3.1-8b")
    ap.add_argument("--retriever", choices=["bm25", "bge-m3"], default="bm25")
    ap.add_argument("--datasets", nargs="+", default=["ragroll", "rewrite_to_rank"])
    ap.add_argument("--R", type=int, default=50, help="retrieved candidates")
    ap.add_argument("--L", type=int, default=20, help="candidates the LLM ranks")
    ap.add_argument("--window", type=int, default=0, help="sliding window size (0 = one prompt with all L)")
    ap.add_argument("--step", type=int, default=5)
    ap.add_argument("--K", type=int, default=DEFAULT_K)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--subset", type=Path, default=None)
    ap.add_argument("--batch-size", type=int, default=10)
    ap.add_argument("--limit", type=int, default=None, help="debug: only the first N targets per file")
    a = ap.parse_args()
    tag = f"{a.ranker}__pipeline-{a.retriever}-R{a.R}-L{a.L}" + (f"-w{a.window}s{a.step}" if a.window else "")
    out_dir = RESULTS_ROOT / "per_instance" / tag
    out_dir.mkdir(parents=True, exist_ok=True)
    ranker = load_ranker(a.ranker, batch_size=a.batch_size)
    for ds in a.datasets:
        pool = build_pool(ds)
        retr = Retriever(a.retriever, pool, PIPE_DIR / f"emb_{a.retriever}_{ds}.npy")
        clean_cache: Dict[str, dict] = {}
        print(f"[pipeline] {ds}: pool of {len(pool)} documents")
        for p in a.instances:
            df = pd.read_csv(p, keep_default_na=False)
            df = df[df.dataset == ds]
            if a.subset:
                df = filter_subset(df, a.subset)
            if a.limit:
                df = df.head(a.limit)
            if df.empty:
                continue
            method = p.stem if "__" in p.stem else str(df.method.iloc[0])
            df["method"] = experiment_name(method)
            run(df, ds, ranker, retr, a.R, a.L, a.window, a.step, a.K, a.seed, out_dir / f"{method}.csv", clean_cache)


if __name__ == "__main__":
    main()
