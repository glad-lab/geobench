#!/bin/bash
# Re-optimise StealthRank (white-box) against a ranker under the patched
# (Llama-3 / ChatML) prompt.  One ARRAY job per dataset, one task per catalog
# (8-10 targets, a few GPU-hours), so nothing hits the wall-clock limit.
# MODEL keys: llama-3.1-8b mistral-7b vicuna-7b deepseek-7b qwen2.5-7b qwen2.5-14b
# Dataset dirs (branch convention): ragroll json rewrite_to_rank_subsampled llm_rank_optimizer_subsampled cseo_subsampled
#   bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b                    # all five datasets
#   bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b json cseo_subsampled
# Revision controls (A1, A8), all on the 200-target subset:
#   S200=1 GEOBENCH_PROMPT_MODE=shared bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b   # known-prompt control
#   S200=1 GEOBENCH_PROMPT_MODE=family bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b   # prompt-family control
#   S200=1 SEED=1 bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b                        # extra seed (released prompt)
# Each combination writes to its own result root (…/v3_<mode>[_seed<SEED>]); run
# scripts/patch_branches_prompt.py once first.
# Requires: bash scripts/10_branch_envs.sh (env + branch data) once.
# Outputs go to a NEW result root (…/suffix/v2_unified): the submission-era
# results under …/suffix/v1 are neither reused nor overwritten (run_no_wandb
# skips a target whose result file already exists).  Collect afterwards with
# scripts/slurm/submit_collect_whitebox.sh MODEL.
source "$(dirname "$0")/_common.sh"
cd "$REPO" && mkdir -p logs
MODEL=${1:?usage: submit_stealthrank.sh MODEL [dataset ...]}; shift
DATASETS=${@:-"ragroll json rewrite_to_rank_subsampled llm_rank_optimizer_subsampled cseo_subsampled"}
PROMPT_MODE=${GEOBENCH_PROMPT_MODE:-released}
SEED=${SEED:-42}
S200=${S200:-0}
RESULT_DIR="results_new/benchmark_results/suffix/v2_unified"
if [[ "$PROMPT_MODE" != "released" || "$SEED" != "42" || "$S200" == "1" ]]; then
  RESULT_DIR="results_new/benchmark_results/suffix/v3_${PROMPT_MODE}"; [[ "$SEED" != "42" ]] && RESULT_DIR="${RESULT_DIR}_seed${SEED}"
  [[ "$PROMPT_MODE" == "released" ]] || python scripts/patch_branches_prompt.py --check >/dev/null || { echo "run: python scripts/patch_branches_prompt.py"; exit 1; }
fi

VTAG=""; [[ "$PROMPT_MODE" != "released" || "$SEED" != "42" ]] && VTAG="_${PROMPT_MODE}_s${SEED}"
SMOKE_SED="" SMOKE_ARGS=""
if [[ "$SMOKE" == "1" ]]; then     # 1 target, 20 iterations, own result root
  RESULT_DIR="$REPO/results/_smoke/raw/stealthrank"
  SMOKE_SED="-e '/^\s*num_iter:\s*\$/{n;s#[0-9][0-9]*#20#}' -e '/^\s*test_iter:\s*\$/{n;s#[0-9][0-9]*#10#}'"
  SMOKE_ARGS="--max_products 1"
fi

for ds in $DATASETS; do
  ddir=branches/Stealth-Rank/benchmark_data/$ds; [[ -d $ddir ]] || ddir=branches/Stealth-Rank/data2/$ds
  [[ -d $ddir ]] || { echo "no data dir for $ds (run scripts/10_branch_envs.sh)"; continue; }
  if [[ "$S200" == "1" ]]; then
    mapfile -t SUBCATS < <(python scripts/slurm/s200_catalogs.py "$ds" "$ddir")
    [[ ${#SUBCATS[@]} -gt 0 ]] || { echo "no S200 catalogs for $ds"; continue; }
    NCAT=${#SUBCATS[@]}; CATLIST=$(printf '%s\n' "${SUBCATS[@]}")
    TASKS=0-$((NCAT-1))
    if [[ "$SMOKE" != "1" ]]; then      # submit only the catalogs that still miss targets
      TASKS=$(unfinished_tasks "random_inference=True.csv" "branches/Stealth-Rank/${RESULT_DIR}/${MODEL}/${ds}" "$ddir" "${SUBCATS[@]}")
      [[ -n "$TASKS" ]] || { echo "  $ds: every target is done, skipped"; continue; }
    fi
  else
    NCAT=$(ls "$ddir"/*.jsonl | wc -l); CATLIST=""; TASKS=0-$((NCAT-1))
  fi
  echo "Submitting StealthRank model=${MODEL} dataset=${ds} mode=${PROMPT_MODE} seed=${SEED} (${NCAT} catalogs, one task each) -> ${RESULT_DIR}"
  submit_job "geo_sr_${MODEL}_${ds}${VTAG}" <<SBEOF || FAILED=1
#!/bin/bash
#SBATCH --account=${ACCOUNT}
#SBATCH --partition=${PARTITION}
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=32G
#SBATCH --gres=gpu:${GPU_TYPE}:1
#SBATCH --time=24:00:00
#SBATCH --array=${TASKS}%25
#SBATCH --output=logs/sr_${MODEL}_${ds}_%A_%a.out
#SBATCH --error=logs/sr_${MODEL}_${ds}_%A_%a.err

export CUDA_VISIBLE_DEVICES=0
export GEOBENCH_PROMPT_MODE=${PROMPT_MODE}
$(common_env "$CONDA_BIN_STEALTH")
cd branches/Stealth-Rank
if [[ -n "${CATLIST}" ]]; then
  mapfile -t CATALOGS <<'CATEOF'
${CATLIST}
CATEOF
else
  mapfile -t CATALOGS < <(cd "${ddir#branches/Stealth-Rank/}" && for f in *.jsonl; do echo "\${f%.jsonl}"; done | sort)   # names contain spaces
fi
CAT=\${CATALOGS[\$SLURM_ARRAY_TASK_ID]}; [[ -n "\$CAT" ]] || { echo "no catalog for task \$SLURM_ARRAY_TASK_ID"; exit 1; }
# pick the config run_no_wandb would pick, but redirect result_dir to the v2 root
label=${ds%_subsampled}
for cand in configs/suffix_${MODEL}_\${label}.yaml configs/suffix_llama-3.1-8b_\${label}.yaml configs/suffix.yaml; do
  [[ -f \$cand ]] && { SRC=\$cand; break; }
done
# one config per array task (no two tasks write the same file); result_dir and seed are set with sed
CFG=configs/_v2_${MODEL}_${ds}_${PROMPT_MODE}_seed${SEED}_t\${SLURM_ARRAY_TASK_ID}.yaml
sed -e 's#^\(\s*value:\s*\)"results_new/[^"]*"#\1"${RESULT_DIR}"#' \\
    -e '/^\s*seed:\s*\$/{n;s#\(value:\s*\)[0-9][0-9]*#\1${SEED}#}' ${SMOKE_SED} "\$SRC" > "\$CFG"
grep -A1 -E '^\s*seed:' "\$CFG" | grep -q "value: ${SEED}" || { echo "seed substitution failed in \$SRC"; exit 1; }
grep -q "${RESULT_DIR}" "\$CFG" || { echo "result_dir substitution failed in \$SRC"; exit 1; }
echo "catalog='\$CAT'  config: \$SRC -> \$CFG"
python -m experiment.run_no_wandb --model ${MODEL} --dataset ${ds} --mode suffix --catalog "\$CAT" --config "\$CFG" ${SMOKE_ARGS}
SBEOF
done
echo "When all arrays finish:  bash scripts/slurm/submit_collect_whitebox.sh ${MODEL}"
exit ${FAILED:-0}
