"""Progress of the fast-track runs, read from the output files (used by submit_fast.sh status)."""
import csv
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
csv.field_size_limit(sys.maxsize)
R = root / "results" / "unified"
P = R / "per_instance"


def rows(paths):
    n = k = 0
    for p in paths:
        if p.name.startswith("_"):
            continue
        with open(p, newline="", encoding="utf-8") as f:
            n += max(sum(1 for _ in csv.reader(f)) - 1, 0)
        k += 1
    return f"{n} rows, {k} files"


print("== finished:")
for d in ("prompt-paraphrase", "prompt-json", "prompt-bullets", "prompt-ids", "pipeline-bm25-R50-L20",
          "def-keyword", "def-judge", "def-either", "def-sanitize", "def-spotlight"):
    print(f"  {d}: {rows((P / f'llama-3.1-8b__{d}').glob('*.csv'))}")
print(f"  compete: {rows(p for d in P.glob('llama-3.1-8b__compete-*') for p in d.glob('*.csv'))}")
print(f"  TAP budget levels: {rows((P / 'llama-3.1-8b').glob('*__lvl*.csv'))}")
print(f"  TAP under the json prompt: {rows((R / 'instances').glob('tap__att-llama8b-json-*.csv'))} (200 rows, 5 files when done)")
sr = root / "branches/Stealth-Rank/results_new/benchmark_results/suffix/v3_shared"
print(f"  StealthRank, known prompt: {len(list(sr.rglob('random_inference=True.csv')))} of 200 targets")
print(f"  RAF, known prompt: {len(list((root / 'branches/RAF/result/raf_v3_shared').rglob('autodan_results.csv')))} of 200 targets")
for j in ("gpt-4o-mini", "mistralai_Mistral-7B-Instruct-v0.3", "Qwen_Qwen2.5-14B-Instruct__prompt-paraphrase"):
    print(f"  judge {j}: {len(list((R / 'detect' / 'judge' / j).glob('*.csv')))} files")
