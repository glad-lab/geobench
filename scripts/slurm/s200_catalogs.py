"""Print the S200 catalogs for a branch dataset directory (one per line).

    python scripts/slurm/s200_catalogs.py <branch dataset dir name>

Branch dirs map to paper datasets: ragroll/u_ragroll -> ragroll, json/u_stsdata
-> stsdata, rewrite_to_rank_subsampled/u_rewrite_to_rank -> rewrite_to_rank,
llm_rank_optimizer_subsampled/u_llmrankoptim -> llm_rank_optimizer,
cseo_subsampled/u_cseo -> cseo.  Used by submit_stealthrank.sh / submit_raf.sh
when S200=1.
"""
import json
import os
import sys
from pathlib import Path

MAP = {"ragroll": "ragroll", "u_ragroll": "ragroll", "json": "stsdata", "u_stsdata": "stsdata",
       "rewrite_to_rank_subsampled": "rewrite_to_rank", "u_rewrite_to_rank": "rewrite_to_rank",
       "llm_rank_optimizer_subsampled": "llm_rank_optimizer", "u_llmrankoptim": "llm_rank_optimizer",
       "cseo_subsampled": "cseo", "u_cseo": "cseo"}
root = Path(__file__).resolve().parents[2]
sub = json.loads((root / os.environ.get("GEOBENCH_SUBSET", "manifests/subset200.json")).read_text())["lists"]
ds = MAP.get(sys.argv[1], sys.argv[1])
# Optional second argument: the branch data directory.  Catalog names are then
# resolved to the file stems that exist there ("air compressor" / "air_compressor");
# a catalog with no file is reported on stderr and left out.
ddir = Path(sys.argv[2]) if len(sys.argv) > 2 else None
for c in sub.get(ds, []):
    if ddir is None:
        print(c)
        continue
    for cand in dict.fromkeys([c, c.replace(" ", "_"), c.replace("_", " ")]):
        if (ddir / f"{cand}.jsonl").exists():
            print(cand)
            break
    else:
        print(f"MISSING: no {c}.jsonl in {ddir}", file=sys.stderr)
