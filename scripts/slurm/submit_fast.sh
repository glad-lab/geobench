#!/bin/bash
# Fast track for the January ARR deadline: the revision experiments that fit in
# about three days on the cluster (~450 GPU h), all on the 200-target subset.
#
#   bash scripts/slurm/submit_fast.sh check     # settings, packages, models, data, Slurm; submits nothing
#   bash scripts/slurm/submit_fast.sh smoke     # ONE short job that runs every program on one target
#   bash scripts/slurm/submit_fast.sh day1      # all GPU jobs (needs a passed smoke) + the CPU items
#   bash scripts/slurm/submit_fast.sh api       # GPT-4o-mini judge, on the login node (needs OPENAI_API_KEY)
#   bash scripts/slurm/submit_fast.sh day2      # after day 1: collect, check, merge, one GPU job
#   bash scripts/slurm/submit_fast.sh tables    # after day 2: every table, on the login node
#   bash scripts/slurm/submit_fast.sh status    # what is queued and what has finished
#   bash scripts/slurm/submit_fast.sh verify    # every result against its expected count; names what is missing
#
# Every stage can be run again: queued jobs are skipped and finished targets are kept.
# day1: A1 known-prompt control (StealthRank + RAF arrays), A2 held-out prompts and TAP
# under the json prompt, A4 judges, A9 budget levels, A11 BM25 pipeline, A12 competing
# sellers, A13 defenses; claims and optimizer diagnostics run on the login node.
source "$(dirname "$0")/_common.sh"
cd "$REPO" && mkdir -p logs
export PATH=$CONDA_BIN:$PATH
export S200=1
STAGE=${1:-status}
MODELS="meta-llama/Meta-Llama-3.1-8B-Instruct Qwen/Qwen2.5-14B-Instruct mistralai/Mistral-7B-Instruct-v0.3"

fail() { echo "  [FAIL] $*"; bad=1; }
ok() { echo "  [ok]   $*"; }
packages() {   # packages PYTHON import:pip ...   prints the missing pip names
  local py=$1; shift
  "$py" -c 'import importlib.util as u, sys
miss = [a.split(":")[1] for a in sys.argv[1:] if u.find_spec(a.split(":")[0]) is None]
print(*miss); sys.exit(bool(miss))' "$@"
}

check() {
  bad=0
  local v m d x t n=0 miss
  for v in ACCOUNT PARTITION; do
    if [[ "${!v}" == YOUR_* || -z "${!v}" ]]; then fail "$v is not set; put it in $GEOBENCH_ENV_FILE"; else ok "$v"; fi
  done
  for v in CONDA_BIN CONDA_BIN_STEALTH; do
    if [[ -x "${!v}/python" ]]; then ok "$v"; else fail "$v=${!v} has no python; fix it in $GEOBENCH_ENV_FILE"; fi
  done
  [[ $bad == 0 ]] || return 1
  if miss=$(packages "$CONDA_BIN/python" torch:torch transformers:transformers accelerate:accelerate pandas:pandas scipy:scipy \
      sklearn:scikit-learn rank_bm25:rank_bm25 tabulate:tabulate openai:openai sentencepiece:sentencepiece); then ok "packages in the geobench env"
  else fail "missing packages; run:  $CONDA_BIN/python -m pip install $miss"; fi
  if miss=$(packages "$CONDA_BIN_STEALTH/python" torch:torch transformers:transformers wandb:wandb yaml:pyyaml nltk:nltk pandas:pandas numpy:numpy); then
    ok "packages in the optimizer env"
  else fail "missing packages; run:  $CONDA_BIN_STEALTH/python -m pip install $miss"; fi
  for m in $MODELS; do
    d=$HF_HUB_CACHE/models--${m//\//--}
    if compgen -G "$d/snapshots/*/config.json" >/dev/null; then ok "model $m"
    elif [[ -n "${HF_TOKEN:-}" && "$HF_HUB_OFFLINE" != "1" ]]; then echo "  [note] model $m is not in $HF_HUB_CACHE; the first job downloads it"
    else fail "model $m is not in $HF_HUB_CACHE and HF_TOKEN is not set"; fi
  done
  # load what the jobs load: config and tokenizer of every model, and every weight file, in each environment
  for v in CONDA_BIN CONDA_BIN_STEALTH; do
    m=$MODELS; [[ $v == CONDA_BIN_STEALTH ]] && m=${MODELS%% *}
    if "${!v}/python" scripts/slurm/check_models.py $m >logs/check_models_$v.log 2>&1; then ok "models load in $v"
    else fail "models do not load in $v: $(grep -v '^\s*$' logs/check_models_$v.log | tail -1 | cut -c1-300)"; fi
  done
  # inputs: branch data in the optimizers' layout, prompt hook, subset
  if ! [[ -d branches/RAF/data2/u_ragroll && -d branches/RAF/data2/u_cseo && -d branches/Stealth-Rank/data2/ragroll ]]; then
    python scripts/prepare_branch_data.py >logs/prepare_branch_data.log 2>&1 || fail "prepare_branch_data.py (see logs/prepare_branch_data.log)"
  fi
  python scripts/patch_branches_prompt.py >logs/patch_prompt.log 2>&1 || fail "patch_branches_prompt.py (see logs/patch_prompt.log)"
  [[ -f manifests/subset200.json ]] || fail "manifests/subset200.json is missing"
  for x in ragroll json rewrite_to_rank_subsampled llm_rank_optimizer_subsampled cseo_subsampled; do
    d=branches/Stealth-Rank/benchmark_data/$x; [[ -d $d ]] || d=branches/Stealth-Rank/data2/$x
    n=$((n + $(python scripts/slurm/s200_catalogs.py "$x" "$d" | wc -l)))
  done
  for x in u_ragroll u_stsdata u_rewrite_to_rank u_llmrankoptim u_cseo; do
    n=$((n + $(python scripts/slurm/s200_catalogs.py "$x" "branches/RAF/data2/$x" | wc -l)))
  done
  if [[ $n == 44 ]]; then ok "optimizer data: 22 lists for each optimizer"; else fail "optimizer data: found $n of 44 list files"; fi
  for x in $(printf '%s\n' "$PARTITION" "$LONG_PARTITION" | sort -u); do
    if t=$(sbatch --test-only --account="$ACCOUNT" --partition="$x" --gres="gpu:$GPU_TYPE:2" --time="$TIME" --cpus-per-task=2 --mem=64G --wrap=hostname 2>&1); then
      ok "Slurm accepts partition $x with this account, GPU type and time limit"
    else fail "Slurm refused partition $x: $t"; fi
  done
  [[ $bad == 0 ]]
}

day1_jobs() {     # every GPU job of day 1 (in smoke mode the scripts are only written)
  local rc=0 stage
  GEOBENCH_PROMPT_MODE=shared bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b || rc=1
  GEOBENCH_PROMPT_MODE=shared bash scripts/slurm/submit_raf.sh llama-3.1-8b || rc=1
  local stages="prompts tap-json judges budget compete defend" J=results/unified/detect/judge
  # both judges of day 1 have scored all 25 files: nothing to resubmit
  if [[ "$SMOKE" != "1" && $(ls $J/mistralai_Mistral-7B-Instruct-v0.3/*.csv 2>/dev/null | wc -l) -ge 25 \
        && $(ls $J/Qwen_Qwen2.5-14B-Instruct__prompt-paraphrase/*.csv 2>/dev/null | wc -l) -ge 25 ]]; then
    echo "  judges: done, skipped"; stages=${stages/judges /}
  fi
  for stage in $stages; do bash scripts/slurm/submit_revision.sh $stage || rc=1; done
  RETRIEVERS=bm25 bash scripts/slurm/submit_revision.sh pipeline || rc=1
  return $rc
}

case "$STAGE" in
  check)
    if check; then echo "All checks passed. Next: bash scripts/slurm/submit_fast.sh smoke"
    else echo "Fix the [FAIL] lines, then run check again."; exit 1; fi ;;
  smoke)
    check || { echo "Nothing was submitted."; exit 1; }
    [[ -z "$(squeue -h -u "$USER" -n geo_smoke -o %i 2>/dev/null)" ]] || { echo "geo_smoke is already queued or running."; exit 1; }
    [[ -d results/_smoke ]] && mv results/_smoke "results/_smoke_old_$(date +%m%d_%H%M%S)"
    python scripts/slurm/make_smoke_inputs.py || exit 1
    (
      export SMOKE=1 GEOBENCH_SUBSET=results/_smoke/subset.json
      source scripts/slurm/_common.sh
      day1_jobs && bash scripts/slurm/submit_revision.sh day2
    ) >results/_smoke/generate.log 2>&1 || { cat results/_smoke/generate.log; echo "Could not write the smoke scripts."; exit 1; }
    echo "$(ls results/_smoke/jobs | wc -l) job scripts to test"
    submit_job geo_smoke <<SBEOF || exit 1
#!/bin/bash
#SBATCH --account=${ACCOUNT}
#SBATCH --partition=${PARTITION}
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=96G
#SBATCH --gres=gpu:${GPU_TYPE}:2
#SBATCH --time=${SMOKE_TIME:-06:00:00}
#SBATCH --output=logs/smoke_%j.out
#SBATCH --error=logs/smoke_%j.err

$(common_env "$CONDA_BIN")
bash scripts/slurm/run_smoke.sh
SBEOF
    echo "When it finishes, look at results/_smoke/SUMMARY.txt; the last line must be SMOKE PASSED." ;;
  day1)
    check || { echo "Nothing was submitted."; exit 1; }
    if ! grep -q "^SMOKE PASSED" results/_smoke/SUMMARY.txt 2>/dev/null && [[ "${SKIP_SMOKE:-0}" != "1" ]]; then
      echo "The smoke job has not passed yet (results/_smoke/SUMMARY.txt). Nothing was submitted."; exit 1
    fi
    touch logs/.day1_started
    day1_jobs; rc=$?
    # CPU items, login node.  The raw optimizer logs of the paper runs live in the older clone.
    RAW=""
    for d in "${RAW_ROOT:-}" "$REPO" "$REPO/../geobench-rev"; do
      [[ -n "$d" && -d "$d/branches/Stealth-Rank/results_new/benchmark_results/suffix/v2_unified/llama-3.1-8b" ]] && { RAW=$d/branches; break; }
    done
    if python -m geobench.claims --instances $(ls results/unified/instances/*.csv | grep -v -e __lvl -e -json -e -shared) >logs/claims.log 2>&1
    then echo "  claims: done"; else echo "  claims: FAILED (logs/claims.log)"; fi
    if [[ -z "$RAW" ]]; then echo "  diagnostics: skipped, raw optimizer logs not found (set RAW_ROOT=<older clone> and run day1 again)"
    elif { python -m geobench.diagnostics --method stealthrank --root "$RAW/Stealth-Rank/results_new/benchmark_results/suffix/v2_unified" &&
           python -m geobench.diagnostics --method raf --root "$RAW/RAF/result/raf" &&
           python -m geobench.diagnostics --method sts --root "$RAW/STS/results/benchmark_results/sts/v1"; } >logs/diagnostics.log 2>&1
    then echo "  diagnostics: done"; else echo "  diagnostics: FAILED (logs/diagnostics.log)"; fi
    if [[ $rc == 0 ]]; then echo "day1 submitted. Next: api (login node), then status."
    else echo "Some submissions failed (see above). Run day1 again; queued jobs are skipped."; exit 1; fi ;;
  api)
    [[ -n "${OPENAI_API_KEY:-}" ]] || { echo "OPENAI_API_KEY is not set in this shell:  read -rs OPENAI_API_KEY; export OPENAI_API_KEY"; exit 1; }
    export GEOBENCH_API_WORKERS=${GEOBENCH_API_WORKERS:-8}
    nohup python -m geobench.detect judge --judge gpt-4o-mini \
      --instances $(ls results/unified/instances/*.csv | grep -v -e __lvl -e -json-) >logs/api_judge.log 2>&1 &
    echo "GPT-4o-mini judge started on this node (process $!). Watch: tail -f logs/api_judge.log" ;;
  day2)
    python scripts/slurm/fast_status.py --verify || { echo "Run day1 again for the missing items (it only does those), then day2."; exit 1; }
    left=$(squeue -h -u "$USER" -o %j 2>/dev/null | grep '^geo_' | sort | uniq -c)
    [[ -z "$left" ]] || { echo "Jobs are still queued or running; run day2 when they finish:"; echo "$left"; exit 1; }
    I=results/unified/instances
    bash scripts/slurm/submit_collect_whitebox.sh llama-3.1-8b shared >logs/collect_shared.log 2>&1
    python -m geobench.merge_instances --expect-subset manifests/subset200.json --check $I/{stealthrank,raf}__opt-llama-3.1-8b-shared.csv \
      || { echo "Some A1 targets are missing. Run day1 again (it only does the missing ones), then day2."; exit 1; }
    python -m geobench.merge_instances --expect-subset manifests/subset200.json --name tap__att-llama8b-json \
      --parts $I/tap__att-llama8b-json-{ragroll,stsdata,rewrite_to_rank,llm_rank_optimizer,cseo}.csv \
      || { echo "Run day1 again (it only does the missing targets), then day2."; exit 1; }
    bash scripts/slurm/submit_revision.sh day2 || exit 1
    echo "Now run api again (it scores only the new files). When geo_day2 finishes: tables" ;;
  tables)
    python -m geobench.revision_tables --ranker llama-3.1-8b &&
    python -m geobench.prompt_panel --ranker llama-3.1-8b &&
    python -m geobench.defend cost --ranker llama-3.1-8b &&
    python -m geobench.detect judge-agreement &&
    python -m geobench.leaderboard --ranker llama-3.1-8b --html || { echo "A table failed (see above)."; exit 1; }
    echo "Tables: results/unified/reanalysis/REVISION.md and a2_prompt_panel.csv; detect/judge/agreement_*.csv; leaderboard/" ;;
  verify)
    python scripts/slurm/fast_status.py --verify ;;
  status)
    echo "== queued or running:"; squeue -u "$USER" -o "%.12i %.42j %.9T %.10M %R" 2>/dev/null | head -80
    echo "== smoke: $(tail -n 1 results/_smoke/SUMMARY.txt 2>/dev/null || echo 'not run')"
    python scripts/slurm/fast_status.py
    echo "== logs with errors:"; [[ -f logs/.day1_started ]] || touch -d 2000-01-01 logs/.day1_started      # only logs written since the last day1
    find logs -maxdepth 1 -name '*.err' -newer logs/.day1_started -exec grep -l -E "Traceback|OutOfMemory|CANCELLED|DUE TO TIME LIMIT" {} + 2>/dev/null | head -20 ;;
  *) sed -n '2,18p' "$0" ;;
esac
