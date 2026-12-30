"""Progress of the fast-track runs, read from the output files (submit_fast.sh status / verify).
With --verify the exit code is 1 unless every result is complete."""
import csv
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
csv.field_size_limit(sys.maxsize)
R = root / "results" / "unified"
P = R / "per_instance"


def rows(paths):
    n = 0
    for p in paths:
        if p.name.startswith("_"):
            continue
        with open(p, newline="", encoding="utf-8") as f:
            n += max(sum(1 for _ in csv.reader(f)) - 1, 0)
    return n


ITEMS = []      # (name, finished, expected)
for d, want in (("prompt-paraphrase", 2470), ("prompt-json", 2470), ("prompt-bullets", 2470), ("prompt-ids", 2470),
                ("pipeline-bm25-R50-L20", 1560), ("def-keyword", 2400), ("def-judge", 2400), ("def-either", 2400),
                ("def-sanitize", 2400), ("def-spotlight", 2400)):
    ITEMS.append((d, rows((P / f"llama-3.1-8b__{d}").glob("*.csv")), want))
ITEMS.append(("compete", rows(p for d in P.glob("llama-3.1-8b__compete-*") for p in d.glob("*.csv")), 4200))
ITEMS.append(("TAP budget levels", rows((P / "llama-3.1-8b").glob("*__lvl*.csv")), 8748))
ITEMS.append(("TAP under the json prompt", rows((R / "instances").glob("tap__att-llama8b-json-*.csv")), 200))
sr = root / "branches/Stealth-Rank/results_new/benchmark_results/suffix/v3_shared"
ITEMS.append(("StealthRank, known prompt", len(list(sr.rglob("random_inference=True.csv"))), 200))
ITEMS.append(("RAF, known prompt", len(list((root / "branches/RAF/result/raf_v3_shared").rglob("autodan_results.csv"))), 200))
for j in ("mistralai_Mistral-7B-Instruct-v0.3", "Qwen_Qwen2.5-14B-Instruct__prompt-paraphrase"):
    ITEMS.append((f"judge {j} (files)", len(list((R / "detect" / "judge" / j).glob("*.csv"))), 25))
print("== results")
for name, n, want in ITEMS:
    print(f"  {'DONE   ' if n >= want else 'MISSING'} {name}: {n} of {want}")
api = len(list((R / "detect" / "judge" / "gpt-4o-mini").glob("*.csv")))
print(f"  {'DONE   ' if api >= 25 else 'optional'} judge gpt-4o-mini (files): {api} of 25")
left = sum(n < want for _, n, want in ITEMS)
print("ALL COMPLETE" if not left else f"{left} item(s) not complete")
if "--verify" in sys.argv:
    sys.exit(bool(left))
