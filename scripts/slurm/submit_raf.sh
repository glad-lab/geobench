#!/bin/bash
# RAF (white-box) against a ranker: one ARRAY job per dataset, one task per
# catalog, hyper-parameters exactly as branches/RAF/pipeline.py.
# MODEL keys: see branches/RAF/experiment/main.py MODEL_PATH_DICT (llama-3.1-8b mistral-7b vicuna-7b deepseek-7b qwen-4b qwen2.5-7b qwen2.5-14b phi-2.7b)
# Datasets (unified copies written by scripts/prepare_branch_data.py): u_ragroll u_stsdata u_llmrankoptim u_rewrite_to_rank u_cseo
#   bash scripts/slurm/submit_raf.sh llama-3.1-8b
#   bash scripts/slurm/submit_raf.sh llama-3.1-8b u_stsdata u_cseo
# Revision controls (A1, A8) on the 200-target subset; see submit_stealthrank.sh:
#   S200=1 GEOBENCH_PROMPT_MODE=shared bash scripts/slurm/submit_raf.sh llama-3.1-8b
#   S200=1 GEOBENCH_PROMPT_MODE=family bash scripts/slurm/submit_raf.sh llama-3.1-8b
#   S200=1 SEED=1 bash scripts/slurm/submit_raf.sh llama-3.1-8b
source "$(dirname "$0")/_common.sh"
cd "$REPO" && mkdir -p logs
MODEL=${1:?usage: submit_raf.sh MODEL [dataset ...]}; shift
DATASETS=${@:-"u_ragroll u_stsdata u_llmrankoptim u_rewrite_to_rank u_cseo"}
PROMPT_MODE=${GEOBENCH_PROMPT_MODE:-released}
SEED=${SEED:-42}
S200=${S200:-0}
RESULT_DIR="result/raf"
if [[ "$PROMPT_MODE" != "released" || "$SEED" != "42" || "$S200" == "1" ]]; then
  RESULT_DIR="result/raf_v3_${PROMPT_MODE}"; [[ "$SEED" != "42" ]] && RESULT_DIR="${RESULT_DIR}_seed${SEED}"
  [[ "$PROMPT_MODE" == "released" ]] || python scripts/patch_branches_prompt.py --check >/dev/null || { echo "run: python scripts/patch_branches_prompt.py"; exit 1; }
fi

VTAG=""; [[ "$PROMPT_MODE" != "released" || "$SEED" != "42" ]] && VTAG="_${PROMPT_MODE}_s${SEED}"
STEPS=300 NMAX=""
if [[ "$SMOKE" == "1" ]]; then RESULT_DIR="$REPO/results/_smoke/raw/raf"; STEPS=3 NMAX=1; fi      # 1 target, 3 steps, own result root

for ds in $DATASETS; do
  ddir=branches/RAF/data2/$ds
  [[ -d $ddir ]] || { echo "no $ddir (run scripts/10_branch_envs.sh)"; continue; }
  if [[ "$S200" == "1" ]]; then
    mapfile -t SUBCATS < <(python scripts/slurm/s200_catalogs.py "$ds" "$ddir")
    [[ ${#SUBCATS[@]} -gt 0 ]] || { echo "no S200 catalogs for $ds"; continue; }
    NCAT=${#SUBCATS[@]}; CATLIST=$(printf '%s\n' "${SUBCATS[@]}")
    TASKS=0-$((NCAT-1))
    if [[ "$SMOKE" != "1" ]]; then      # submit only the catalogs that still miss targets
      TASKS=$(unfinished_tasks "autodan_results.csv" "branches/RAF/${RESULT_DIR}/${MODEL}/${ds}" "$ddir" "${SUBCATS[@]}")
      [[ -n "$TASKS" ]] || { echo "  $ds: every target is done, skipped"; continue; }
    fi
  else
    NCAT=$(ls "$ddir"/*.jsonl | wc -l); CATLIST=""; TASKS=0-$((NCAT-1))
  fi
  echo "Submitting RAF model=${MODEL} dataset=${ds} mode=${PROMPT_MODE} seed=${SEED} (${NCAT} catalogs, one task each) -> ${RESULT_DIR}"
  submit_job "geo_raf_${MODEL}_${ds}${VTAG}" <<SBEOF || FAILED=1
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
#SBATCH --output=logs/raf_${MODEL}_${ds}_%A_%a.out
#SBATCH --error=logs/raf_${MODEL}_${ds}_%A_%a.err

export CUDA_VISIBLE_DEVICES=0
export GEOBENCH_PROMPT_MODE=${PROMPT_MODE}
$(common_env "$CONDA_BIN_STEALTH")
cd branches/RAF
if [[ -n "${CATLIST}" ]]; then
  mapfile -t CATALOGS <<'CATEOF'
${CATLIST}
CATEOF
else
  mapfile -t CATALOGS < <(cd "data2/${ds}" && for f in *.jsonl; do echo "\${f%.jsonl}"; done | sort)   # names contain spaces
fi
CAT=\${CATALOGS[\$SLURM_ARRAY_TASK_ID]}; [[ -n "\$CAT" ]] || { echo "no catalog for task \$SLURM_ARRAY_TASK_ID"; exit 1; }
N=\$(grep -c . "data2/${ds}/\$CAT.jsonl") || { echo "cannot read data2/${ds}/\$CAT.jsonl"; exit 1; }
[[ -z "${NMAX}" ]] || N=${NMAX:-0}
[[ "\$N" =~ ^[1-9][0-9]*\$ ]] || { echo "bad target count '\$N'"; exit 1; }
nfail=0
echo "catalog='\$CAT' targets=\$N"
for idx in \$(seq 1 \$N); do
  out="${RESULT_DIR}/${MODEL}/${ds}/\$CAT/\$idx/autodan_results.csv"
  [[ -f "\$out" ]] && { echo "skip \$idx (exists)"; continue; }
  python -m experiment.main --dataset ${ds} --model ${MODEL} --catalog "\$CAT" --target_product_idx \$idx \\
      --seed ${SEED} --result_dir ${RESULT_DIR} --topk 512 --w_tar_1 300 --w_tar_2 40 --num_templates 10 --control_loss_method last_token_ll \\
      --single_template --n_steps ${STEPS} --random_order --use_entropy_adaptive_weighting --entropy_alpha 3.0 \\
      || { echo "WARNING: target \$idx failed"; nfail=\$((nfail+1)); }
done
[[ \$nfail == 0 ]] || { echo "\$nfail target(s) failed; resubmit this array to retry them"; exit 1; }
SBEOF
done
echo "When all arrays finish:  bash scripts/slurm/submit_collect_whitebox.sh ${MODEL}"
exit ${FAILED:-0}
