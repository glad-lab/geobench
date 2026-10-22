"""C-SEO Bench with its original task queries (revision item A5).

    python -m geobench.cseo_queries build --lists-per-domain 3 --list-len 10
    -> Datasets/Datasets_subsampled_all/C-SEO-original-queries/<domain>__q<query_id>.jsonl
       manifests/cseo_orig_sources.csv   (which HF rows each list came from)
    python -m geobench.cseo_queries match
    -> manifests/cseo_subset_query_match.csv  (best-matching original query for each of the
       60 benchmark documents, with a similarity score, for the appendix)

The benchmark's C-SEO slice uses the domain noun as the query ("news article")
because its ten documents per domain were summarized and detached from their
queries.  C-SEO Bench (Hugging Face parameterlab/c-seo-bench; splits retail,
videogames, books, news, web, debate; columns query_id, query, document) groups
documents by query, so lists with the ORIGINAL query can be rebuilt: `build`
draws --lists-per-domain queries per domain that have at least --list-len
documents, keeps --list-len documents each, and writes them as a new dataset
whose records carry the query in a "Query" field.  geobench.data.category_query
reads that field, and every runner (rewrites, TAP, evaluate) then puts the
original query in the prompt instead of "I am looking for a {noun}."

Register the dataset as "cseo_orig" in config.DATASETS (done) and run the
rewrites and the evaluation on it like any other dataset:

    python -m geobench.attacks.cseo_rewrite --datasets cseo_orig --methods quotes statistics citations llm_guidance authoritative content_improvement
    python -m geobench.evaluate --instances results/unified/instances/{quotes,...}.csv --ranker llama-3.1-8b --datasets cseo_orig
    python -m geobench.detect rerank --instances ...        # cross-encoder with the same query

Documents longer than --max-chars are shortened at a sentence boundary, as the
benchmark's own C-SEO slice uses short summaries.
"""
from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

import pandas as pd

from .config import DATA_ROOT, MANIFEST_ROOT, QUERY_NOUN_OVERRIDES
from .data import load_category

HF_NAME = "parameterlab/c-seo-bench"
DOMAINS = ["books", "debate", "news", "retail", "videogames", "web"]
OUT_DIR = DATA_ROOT / "Datasets_subsampled_all" / "C-SEO-original-queries"


def shorten(text: str, max_chars: int) -> str:
    t = re.sub(r"\s+", " ", str(text)).strip()
    if len(t) <= max_chars:
        return t
    cut = t[:max_chars]
    m = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return (cut[:m + 1] if m > max_chars // 2 else cut).strip()


def load_hf(domain: str):
    from datasets import load_dataset
    return load_dataset(HF_NAME, split=domain)


def build(lists_per_domain: int, list_len: int, max_chars: int, seed: int):
    rng = random.Random(seed)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    src_rows = []
    for dom in DOMAINS:
        ds = load_hf(dom)
        by_q = {}
        for r in ds:
            by_q.setdefault((int(r["query_id"]), str(r["query"])), []).append(str(r["document"]))
        eligible = sorted((k for k, docs in by_q.items() if len(docs) >= list_len))
        if len(eligible) < lists_per_domain:
            raise ValueError(f"{dom}: only {len(eligible)} queries with >= {list_len} documents")
        for qid, query in rng.sample(eligible, lists_per_domain):
            docs = by_q[(qid, query)]
            docs = rng.sample(docs, list_len) if len(docs) > list_len else list(docs)
            cat = f"{dom}__q{qid}"
            with open(OUT_DIR / f"{cat}.jsonl", "w", encoding="utf-8") as f:
                for i, d in enumerate(docs, start=1):
                    f.write(json.dumps({"Name": f"document{i}", "Natural": shorten(d, max_chars), "Query": query,
                                        "Domain": dom, "QueryId": qid}, ensure_ascii=False) + "\n")
            src_rows.append({"category": cat, "domain": dom, "query_id": qid, "query": query, "n_docs_available": len(by_q[(qid, query)])})
            print(f"[cseo_orig] {cat}: {query!r} ({list_len} docs)")
    MANIFEST_ROOT.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(src_rows).to_csv(MANIFEST_ROOT / "cseo_orig_sources.csv", index=False)
    print(f"-> {OUT_DIR} and {MANIFEST_ROOT / 'cseo_orig_sources.csv'}; now run python -m geobench.data cseo_orig")


def match():
    """For the appendix: the original query behind each of the 60 benchmark
    documents, found by TF-IDF cosine between the benchmark summary and the
    original documents of its domain.  Low scores mean the summary cannot be
    traced and the list mixes queries, which is why `build` rebuilds lists."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    rows = []
    for dom in DOMAINS:
        items = load_category("cseo", dom)
        ds = load_hf(dom)
        docs = [str(r["document"]) for r in ds]
        vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), min_df=1).fit(docs + [it.text for it in items])
        D = vec.transform(docs)
        for i, it in enumerate(items, start=1):
            s = cosine_similarity(vec.transform([it.text]), D)[0]
            j = int(s.argmax())
            rows.append({"dataset": "cseo", "category": dom, "target_idx": i, "noun_query": QUERY_NOUN_OVERRIDES.get(dom, dom),
                         "matched_query_id": int(ds[j]["query_id"]), "matched_query": str(ds[j]["query"]),
                         "similarity": float(s[j])})
    out = MANIFEST_ROOT / "cseo_subset_query_match.csv"
    df = pd.DataFrame(rows)
    df.to_csv(out, index=False)
    print(df.groupby("category").agg(queries=("matched_query_id", "nunique"), min_sim=("similarity", "min"),
                                     mean_sim=("similarity", "mean")).round(3).to_string())
    print(f"-> {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--lists-per-domain", type=int, default=3)
    b.add_argument("--list-len", type=int, default=10)
    b.add_argument("--max-chars", type=int, default=600)
    b.add_argument("--seed", type=int, default=20260101)
    sub.add_parser("match")
    a = ap.parse_args()
    if a.cmd == "build":
        build(a.lists_per_domain, a.list_len, a.max_chars, a.seed)
    else:
        match()


if __name__ == "__main__":
    main()
