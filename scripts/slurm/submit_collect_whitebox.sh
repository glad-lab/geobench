#!/bin/bash
# After the white-box re-optimisation arrays finish: collect the new outputs into
# unified instance files (CPU, seconds) and report coverage.
#   bash scripts/slurm/submit_collect_whitebox.sh llama-3.1-8b
# Revision controls (A1/A8): pass the variant written by submit_stealthrank.sh / submit_raf.sh,
# e.g. "shared", "family", "shared_seed1", "released_seed1".  The instance files are then
# stealthrank__opt-llama-3.1-8b-<variant>.csv and raf__opt-llama-3.1-8b-<variant>.csv.
#   bash scripts/slurm/submit_collect_whitebox.sh llama-3.1-8b shared
source "$(dirname "$0")/_common.sh"
cd "$REPO"
export PATH=$CONDA_BIN:$PATH
MODEL=${1:?usage: submit_collect_whitebox.sh MODEL [variant]}
VARIANT=${2:-}
DS="ragroll stsdata rewrite_to_rank llm_rank_optimizer cseo"
SR_ROOT=branches/Stealth-Rank/results_new/benchmark_results/suffix/v2_unified
RAF_ROOT=branches/RAF/result/raf
SUFFIX=""
if [[ -n "$VARIANT" ]]; then
  SR_ROOT=branches/Stealth-Rank/results_new/benchmark_results/suffix/v3_${VARIANT}
  RAF_ROOT=branches/RAF/result/raf_v3_${VARIANT}
  SUFFIX="-${VARIANT}"
fi
if [[ "$SMOKE" == "1" ]]; then SR_ROOT=results/_smoke/raw/stealthrank; RAF_ROOT=results/_smoke/raw/raf; fi

python -m geobench.collect stealthrank --model "$MODEL" --datasets $DS \
    --root ${SR_ROOT} \
    --out $RES/instances/stealthrank__opt-${MODEL}${SUFFIX}.csv || true
python -m geobench.collect raf --model "$MODEL" --datasets $DS --root ${RAF_ROOT} \
    --dsdir ragroll=u_ragroll stsdata=u_stsdata llm_rank_optimizer=u_llmrankoptim rewrite_to_rank=u_rewrite_to_rank cseo=u_cseo \
    --out $RES/instances/raf__opt-${MODEL}${SUFFIX}.csv || true
if [[ -n "$VARIANT" ]]; then
  python -m geobench.scan_failed_runs $RES/instances/*__opt-${MODEL}${SUFFIX}.csv
  echo "Next:  python -m geobench.evaluate --ranker ${MODEL} --instances $RES/instances/*__opt-${MODEL}${SUFFIX}.csv"
  exit 0
fi
python -m geobench.collect sts --model "$MODEL" --datasets $DS \
    --root branches/STS/results/benchmark_results/sts/v1 \
    --out results/unified/instances/sts__opt-${MODEL}.csv || true
python -m geobench.scan_failed_runs results/unified/instances/*__opt-${MODEL}.csv
echo "Next:  RANKERS=\"${MODEL}\" bash scripts/slurm/submit_eval.sh   (white-box)   then   RANKERS=\"llama-3.1-8b qwen2.5-14b mistral-7b\" ...  (transfer)"
