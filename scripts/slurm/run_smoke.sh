#!/bin/bash
# Runs every job script that `submit_fast.sh smoke` wrote to results/_smoke/jobs, one
# after another, then the day-2 steps and the tables, all on the smoke inputs.
# Writes results/_smoke/SUMMARY.txt; its last line is SMOKE PASSED or SMOKE FAILED.
cd "$(dirname "$0")/../.." || exit 1
S=results/_smoke; OUT=$S/SUMMARY.txt; mkdir -p $S/logs; : > $OUT
export SMOKE=1 GEOBENCH_SUBSET=$S/subset.json SLURM_ARRAY_TASK_ID=0
source scripts/slurm/_common.sh
export PATH=$CONDA_BIN:$PATH
nfail=0
run() {   # run NAME command...
  local name=$1 t=$SECONDS; shift
  if "$@" >$S/logs/$name.log 2>&1; then echo "[PASS] $name ($((SECONDS - t))s)" | tee -a $OUT
  else nfail=$((nfail + 1)); echo "[FAIL] $name ($((SECONDS - t))s): $(grep -v '^\s*$' $S/logs/$name.log | tail -1 | cut -c1-300)" | tee -a $OUT; fi
}
I=$RES/instances
for f in $S/jobs/*.sh; do n=$(basename "$f" .sh); [[ $n == geo_day2 ]] || run "$n" bash "$f"; done
run collect bash scripts/slurm/submit_collect_whitebox.sh llama-3.1-8b shared
collected() { for m in stealthrank raf; do
  n=$(python -c 'import sys,pandas as pd; print(pd.read_csv(sys.argv[1]).dataset.nunique())' $I/${m}__opt-llama-3.1-8b-shared.csv) || return 1
  echo "$m: outputs for $n of 5 datasets"; [[ $n == 5 ]] || return 1
done; }
run collected_all_datasets collected
run merge python -m geobench.merge_instances --name tap__att-llama8b-json --parts $I/tap__att-llama8b-json-{ragroll,stsdata,rewrite_to_rank,llm_rank_optimizer,cseo}.csv
run geo_day2 bash $S/jobs/geo_day2.sh
run eval_deployed python -m geobench.evaluate --ranker llama-3.1-8b --no-ppl $LIM --instances $I/{clean,tap__att-llama8b,content_improvement,stealthrank__opt-llama-3.1-8b}.csv
run claims python -m geobench.claims --n-boot 50 --instances $I/content_improvement.csv $I/tap__att-llama8b.csv
run tables_revision python -m geobench.revision_tables --n-boot 50
run tables_prompts python -m geobench.prompt_panel --n-boot 50
run tables_defense python -m geobench.defend cost
run tables_judges python -m geobench.detect judge-agreement
run tables_leaderboard python -m geobench.leaderboard --n-boot 50 --html
if [[ $nfail == 0 ]]; then echo "SMOKE PASSED ($(grep -c PASS $OUT) programs)" | tee -a $OUT
else echo "SMOKE FAILED: $nfail program(s); logs in $S/logs/" | tee -a $OUT; exit 1; fi
