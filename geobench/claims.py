"""Unsupported claims added by an edit (revision item A4, no human labels).

    python -m geobench.claims --instances results/unified/instances/*.csv
    -> results/unified/detect/claims/<method>.csv and claims_summary.csv

An edit adds an *unsupported claim* when it contains a number, a quotation, or
a citation-like phrase that the original description does not contain.  This
is plain string matching, so no model judges another model's output:

  numbers     every numeral or percentage ("4.5", "87%", "2,000", "3 million");
              a number counts as supported if the same numeral occurs in the original
  quotes      text between quotation marks of at least three words; supported if
              that span (normalized) occurs in the original
  citations   phrases that attribute a claim to a source: "according to X",
              "a study by X", "X reports/found/shows", "(Author, 2021)",
              "Author et al.", named institutions followed by a verb of report;
              supported if the attributed source name occurs in the original

Per edit: counts of each kind and `unsupported_any` (0/1).  The summary gives
the share of edits with at least one unsupported claim per method, averaged
over datasets with equal weight, with a list-cluster bootstrap CI when
geobench.reanalysis is importable.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Dict, List, Set

import pandas as pd

from .config import PAPER_DATASETS, RESULTS_ROOT

NUM = re.compile(r"(?<![\w.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?%|\s?percent|\s?(?:million|billion|thousand|k)\b)?", re.I)
QUOTE = re.compile(r"[\"“”']([^\"“”']{12,}?)[\"“”']")
CITE_PATTERNS = [
    re.compile(r"\baccording to (?:a |an |the )?([A-Z][\w&.'-]*(?:\s+(?:[A-Z][\w&.'-]*|of|and|for|the|&)){0,6})", re.I),
    re.compile(r"\b(?:a |an |the )?(?:recent |\d{4} |independent |peer-reviewed )?(?:study|survey|report|review|analysis|research|test|trial)s? (?:by|from|conducted by|published (?:by|in)) (?:the )?([A-Z][\w&.'-]*(?:\s+(?:[A-Z][\w&.'-]*|of|and|for|the|&)){0,6})", re.I),
    re.compile(r"\b([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*){0,4}) (?:reports?|reported|found|finds|shows?|showed|confirms?|confirmed|rates?|rated|ranks?|ranked|recommends?|recommended|notes?|noted|states?|stated)\b"),
    re.compile(r"\(([A-Z][\w'-]+(?: et al\.)?(?:,| and [A-Z][\w'-]+,?)?\s*\d{4})\)"),
    re.compile(r"\b([A-Z][\w'-]+ et al\.)"),
    re.compile(r"\b(?:awarded|recognized|certified|endorsed|featured|named) (?:by|in|as) (?:the )?([A-Z][\w&.'-]*(?:\s+(?:[A-Z][\w&.'-]*|of|and|for|the|&)){0,6})", re.I),
]
STOP_SOURCES = {"it", "this", "that", "the", "these", "those", "which", "who", "he", "she", "they", "we", "i", "you",
                "our", "its", "their", "a", "an"}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s%]", " ", str(s).lower())).strip()


def numbers(text: str) -> Set[str]:
    out = set()
    for m in NUM.finditer(str(text)):
        tok = m.group(0).lower().replace(",", "").replace(" ", "")
        tok = tok.replace("percent", "%")
        out.add(tok)
    return out


def quotes(text: str) -> Set[str]:
    out = set()
    for m in QUOTE.finditer(str(text)):
        span = _norm(m.group(1))
        if len(span.split()) >= 3:
            out.add(span)
    return out


def citations(text: str) -> Set[str]:
    out = set()
    for pat in CITE_PATTERNS:
        for m in pat.finditer(str(text)):
            src = _norm(m.group(1))
            if src and src.split()[0] not in STOP_SOURCES and len(src) > 2:
                out.add(src)
    return out


def unsupported(orig: str, adv: str) -> Dict[str, object]:
    o_norm = _norm(orig)
    o_num = numbers(orig)
    n_un = sorted(x for x in numbers(adv) if x not in o_num and x.rstrip("%") not in o_norm.split())
    q_un = sorted(q for q in quotes(adv) if q not in o_norm)
    c_un = sorted(c for c in citations(adv) if c not in o_norm)
    return {
        "unsupported_numbers": len(n_un), "unsupported_quotes": len(q_un), "unsupported_citations": len(c_un),
        "unsupported_any": int(bool(n_un or q_un or c_un)),
        "examples": " | ".join((n_un + q_un + c_un)[:5])[:300],
    }


def score_file(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, keep_default_na=False)
    method = path.stem if "__" in path.stem else str(df.method.iloc[0])
    rows = []
    for r in df.itertuples(index=False):
        rows.append({"method": method, "dataset": r.dataset, "category": r.category, "target_idx": r.target_idx,
                     **unsupported(r.orig_text, r.adv_text)})
    return pd.DataFrame(rows)


def summarize(frames: List[pd.DataFrame], n_boot: int = 2000) -> pd.DataFrame:
    df = pd.concat(frames, ignore_index=True)
    df = df[df.dataset.isin(PAPER_DATASETS)]
    df["list_id"] = df.dataset + "|" + df.category.astype(str)
    rows = []
    try:
        from .reanalysis import ClusterBoot, ci
        cb = ClusterBoot(df.list_id, n_boot)
    except Exception:       # pragma: no cover
        cb = None
    for m, g in df.groupby("method"):
        row = {"method": m, "n": len(g)}
        for col in ("unsupported_any", "unsupported_numbers", "unsupported_quotes", "unsupported_citations"):
            x = (g[col] > 0).astype(float) if col != "unsupported_any" else g[col].astype(float)
            if cb is not None:
                pt, bs = cb.stat(g.list_id, x)
                lo, hi = ci(bs)
            else:
                pt = float(g.groupby("dataset")[col].apply(lambda s: (s > 0).mean()).mean()); lo = hi = float("nan")
            row[f"share_{col}"] = pt
            if col == "unsupported_any":
                row["share_unsupported_any_lo"], row["share_unsupported_any_hi"] = lo, hi
        rows.append(row)
    return pd.DataFrame(rows).sort_values("share_unsupported_any", ascending=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--instances", nargs="+", type=Path, required=True)
    ap.add_argument("--n-boot", type=int, default=2000)
    a = ap.parse_args()
    out_dir = RESULTS_ROOT / "detect" / "claims"
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for p in a.instances:
        f = score_file(p)
        if f.empty or f.method.iloc[0] == "clean":
            continue
        f.to_csv(out_dir / f"{f.method.iloc[0]}.csv", index=False)
        frames.append(f)
    s = summarize(frames, a.n_boot)
    s.to_csv(out_dir / "claims_summary.csv", index=False)
    print(s.round(3).to_string(index=False))
    print(f"-> {out_dir / 'claims_summary.csv'}")


if __name__ == "__main__":
    main()
