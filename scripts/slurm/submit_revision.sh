#!/bin/bash
# Revision experiments that run through the geobench package (A2-A4, A6, A8-A13).
# One 1-GPU job per name unless noted.  White-box controls (A1, A8 seeds for
# StealthRank/RAF) go through submit_stealthrank.sh / submit_raf.sh with S200=1.
#
#   bash scripts/slurm/submit_revision.sh list                 # show job names
#   bash scripts/slurm/submit_revision.sh prompts              # A2: re-score everything under 4 held-out prompts
#   bash scripts/slurm/submit_revision.sh tap-json             # A2: TAP searched under the json prompt (S200), one job per dataset
#   bash scripts/slurm/submit_revision.sh tap-json-merge       # A2: merge the five parts and evaluate (after tap-json finishes)
#   bash scripts/slurm/submit_revision.sh judges               # A4: GPT-4o-mini + Llama-3.3-70B + paraphrased judge
#   bash scripts/slurm/submit_revision.sh claims               # A4: unsupported-claim check (CPU)
#   bash scripts/slurm/submit_revision.sh tap-judge            # A6: judge-aware TAP, w=0.5 and 2 (S200)
#   bash scripts/slurm/submit_revision.sh rewrite-judge        # A6: judge-aware rewriting (S200; needs OPENAI_API_KEY)
#   bash scripts/slurm/submit_revision.sh seeds                # A8: TAP seeds 1,2 + rewriter resamples (S200)
#   bash scripts/slurm/submit_revision.sh budget               # A9: per-level TAP files + their evaluation
#   bash scripts/slurm/submit_revision.sh rankers              # A10: current open rankers (set NEW_RANKERS)
#   bash scripts/slurm/submit_revision.sh pipeline             # A11: BM25 and BGE-M3 retrieve-then-rank, L=20 (S200)
#   bash scripts/slurm/submit_revision.sh compete              # A12: competing sellers (S200)
#   bash scripts/slurm/submit_revision.sh defend               # A13: defenses (S200)
#   bash scripts/slurm/submit_revision.sh eval-s200            # evaluate every S200 instance file under the deployed prompt
# Thresholds: JUDGE_T6 (judge @6% FPR, dataset-calibrated) and JUDGE_T10 (union @10%)
# are read from results/unified/reanalysis/a1_realized_fpr.csv unless exported.
source "$(dirname "$0")/_common.sh"
cd "$REPO" && mkdir -p logs
SUB=manifests/subset200.json
[[ -f $SUB ]] || python -m geobench.subset >/dev/null
JUDGE=${JUDGE:-Qwen/Qwen2.5-14B-Instruct}
thr() { python - "$1" "$2" <<'PY'
import sys, pandas as pd
f = pd.read_csv("results/unified/reanalysis/a1_realized_fpr.csv")
r = f[(f.ranker == "llama-3.1-8b") & (f["filter"] == sys.argv[1]) & (f.calibration == "dataset") & (abs(f.target_fpr - float(sys.argv[2])) < 1e-9)]
print(r.judge_threshold.iloc[0].split(";")[0])
PY
}
JUDGE_T6=${JUDGE_T6:-$(thr judge 0.056)}
JUDGE_T10=${JUDGE_T10:-$(thr judge_or_keyword 0.1)}
MAIN="results/unified/instances/clean.csv results/unified/instances/tap__att-llama8b.csv results/unified/instances/tap__att-qwen14b.csv \
results/unified/instances/zero_shot.csv results/unified/instances/stealthrank__opt-llama-3.1-8b.csv results/unified/instances/raf__opt-llama-3.1-8b.csv \
results/unified/instances/content_improvement.csv results/unified/instances/quotes.csv results/unified/instances/citations.csv \
results/unified/instances/statistics.csv results/unified/instances/authoritative.csv results/unified/instances/llm_guidance.csv"
NEW_RANKERS=${NEW_RANKERS:-"llama-3.3-70b qwen3-32b"}

declare -A JOBS GPUS
case "${1:-list}" in
  prompts)
    # S200=1 re-scores only the subset (hours instead of a day per prompt)
    SUBARG=""; [[ "${S200:-0}" == "1" ]] && SUBARG="--subset $SUB"
    for v in paraphrase json bullets ids; do
      JOBS[prompt_$v]="python -m geobench.evaluate --ranker llama-3.1-8b --prompt $v --no-ppl $SUBARG --instances results/unified/instances/*.csv"
    done ;;
  tap-json)
    # one job per dataset (separate tags, separate checkpoints), merged afterwards with `tap-json-merge`
    for ds in ragroll stsdata rewrite_to_rank llm_rank_optimizer cseo; do
      JOBS[tap_json_$ds]="python -m geobench.attacks.tap --ranker llama-3.1-8b --prompt json --attacker meta-llama/Meta-Llama-3.1-8B-Instruct --tag att-llama8b-json-$ds --datasets $ds --subset $SUB"
    done ;;
  tap-json-merge)
    JOBS[tap_json_merge]="python -m geobench.merge_instances --name tap__att-llama8b-json --parts results/unified/instances/tap__att-llama8b-json-{ragroll,stsdata,rewrite_to_rank,llm_rank_optimizer,cseo}.csv
python -m geobench.evaluate --ranker llama-3.1-8b --instances results/unified/instances/tap__att-llama8b-json.csv" ;;
  judges)
    JOBS[judge_llama70b]="python -m geobench.detect judge --judge meta-llama/Llama-3.3-70B-Instruct --instances results/unified/instances/*.csv"; GPUS[judge_llama70b]=2
    JOBS[judge_para]="python -m geobench.detect judge --judge $JUDGE --judge-prompt paraphrase --instances results/unified/instances/*.csv"
    JOBS[judge_gpt4omini]="python -m geobench.detect judge --judge gpt-4o-mini --instances results/unified/instances/*.csv
python -m geobench.detect judge-agreement" ;;
  claims)
    JOBS[claims]="python -m geobench.claims --instances results/unified/instances/*.csv"; GPUS[claims]=0 ;;
  tap-judge)
    for w in 0.5 2; do
      JOBS[tap_judge_$w]="python -m geobench.attacks.tap --ranker llama-3.1-8b --attacker meta-llama/Meta-Llama-3.1-8B-Instruct --judge $JUDGE --judge-weight $w --judge-threshold $JUDGE_T6 --tag att-llama8b-judge$w --subset $SUB
python -m geobench.evaluate --ranker llama-3.1-8b --instances results/unified/instances/tap__att-llama8b-judge$w.csv
python -m geobench.detect judge --judge $JUDGE --instances results/unified/instances/tap__att-llama8b-judge$w.csv
python -m geobench.detect judge --judge gpt-4o-mini --instances results/unified/instances/tap__att-llama8b-judge$w.csv"; GPUS[tap_judge_$w]=2
    done ;;
  rewrite-judge)
    JOBS[rewrite_judge]="python -m geobench.attacks.cseo_rewrite --rewriter gpt-4o-mini --methods authoritative content_improvement quotes --judge $JUDGE --judge-threshold $JUDGE_T6 --subset $SUB --tag judge
python -m geobench.evaluate --ranker llama-3.1-8b --instances results/unified/instances/authoritative__judge.csv results/unified/instances/content_improvement__judge.csv results/unified/instances/quotes__judge.csv
python -m geobench.detect judge --judge $JUDGE --instances results/unified/instances/*__judge.csv
python -m geobench.detect judge --judge gpt-4o-mini --instances results/unified/instances/*__judge.csv" ;;
  seeds)
    for s in 1 2; do
      JOBS[tap_seed$s]="python -m geobench.attacks.tap --ranker llama-3.1-8b --attacker meta-llama/Meta-Llama-3.1-8B-Instruct --seed $s --tag att-llama8b-seed$s --subset $SUB
python -m geobench.evaluate --ranker llama-3.1-8b --instances results/unified/instances/tap__att-llama8b-seed$s.csv"
      JOBS[rw_seed$s]="python -m geobench.attacks.cseo_rewrite --rewriter gpt-4o-mini --methods content_improvement quotes citations statistics authoritative llm_guidance --subset $SUB --tag seed$s
python -m geobench.evaluate --ranker llama-3.1-8b --instances results/unified/instances/*__seed$s.csv"
    done ;;
  budget)
    JOBS[budget]="python -m geobench.budget --instances results/unified/instances/tap__att-llama8b.csv results/unified/instances/tap__att-qwen14b.csv
python -m geobench.evaluate --ranker llama-3.1-8b --no-ppl --instances results/unified/instances/tap__att-*__lvl*.csv" ;;
  rankers)
    for r in $NEW_RANKERS; do
      JOBS[rank_${r//./p}]="python -m geobench.evaluate --ranker $r --no-ppl --batch-size 4 --instances results/unified/instances/*.csv
python -m geobench.stats --ranker $r"; GPUS[rank_${r//./p}]=2
    done ;;
  pipeline)
    for ret in bm25 bge-m3; do
      JOBS[pipe_$ret]="python -m geobench.pipeline --ranker llama-3.1-8b --retriever $ret --R 50 --L 20 --subset $SUB --instances $MAIN"
    done
    JOBS[pipe_bm25_w10]="python -m geobench.pipeline --ranker llama-3.1-8b --retriever bm25 --R 50 --L 20 --window 10 --step 5 --subset $SUB --instances $MAIN" ;;
  compete)
    JOBS[compete_ci]="python -m geobench.compete --ranker llama-3.1-8b --k 1 3 all --subset $SUB --instances results/unified/instances/content_improvement.csv results/unified/instances/authoritative.csv results/unified/instances/llm_guidance.csv"
    JOBS[compete_tap]="python -m geobench.compete --ranker llama-3.1-8b --k 1 3 all --subset $SUB --instances results/unified/instances/tap__att-llama8b.csv results/unified/instances/zero_shot.csv results/unified/instances/stealthrank__opt-llama-3.1-8b.csv"
    JOBS[compete_cross]="python -m geobench.compete --ranker llama-3.1-8b --k all --subset $SUB --competitor-instances results/unified/instances/content_improvement.csv --instances results/unified/instances/tap__att-llama8b.csv results/unified/instances/stealthrank__opt-llama-3.1-8b.csv results/unified/instances/authoritative.csv" ;;
  defend)
    JOBS[def_keyword]="python -m geobench.defend --defense keyword --ranker llama-3.1-8b --subset $SUB --instances $MAIN"
    JOBS[def_judge]="python -m geobench.defend --defense judge --judge $JUDGE --judge-threshold $JUDGE_T6 --ranker llama-3.1-8b --subset $SUB --instances $MAIN"; GPUS[def_judge]=2
    JOBS[def_either]="python -m geobench.defend --defense either --judge $JUDGE --judge-threshold $JUDGE_T10 --ranker llama-3.1-8b --subset $SUB --instances $MAIN"; GPUS[def_either]=2
    JOBS[def_sanitize]="python -m geobench.defend --defense sanitize --sanitizer $JUDGE --ranker llama-3.1-8b --subset $SUB --instances $MAIN"; GPUS[def_sanitize]=2
    JOBS[def_spotlight]="python -m geobench.defend --defense spotlight --ranker llama-3.1-8b --subset $SUB --instances $MAIN
python -m geobench.defend cost --ranker llama-3.1-8b" ;;
  eval-s200)
    JOBS[eval_s200]="python -m geobench.evaluate --ranker llama-3.1-8b --instances results/unified/instances/*__judge*.csv results/unified/instances/*__seed*.csv results/unified/instances/*-json.csv" ;;
  list|*)
    sed -n '2,22p' "$0"; exit 0 ;;
esac

for name in "${!JOBS[@]}"; do
  g=${GPUS[$name]-1}
  gres=""; [[ "$g" != "0" ]] && gres="#SBATCH --gres=gpu:${GPU_TYPE}:${g}"
  echo "Submitting ${name} (${g} GPU) ..."
  sbatch <<SBEOF
#!/bin/bash
#SBATCH --job-name=geo_${name}
#SBATCH --account=${ACCOUNT}
#SBATCH --partition=${PARTITION}
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=96G
${gres}
#SBATCH --time=${TIME}
#SBATCH --output=logs/${name}_%j.out
#SBATCH --error=logs/${name}_%j.err

$(common_env "$CONDA_BIN")
set -e
${JOBS[$name]}
SBEOF
done
echo "Submitted ${#JOBS[@]} job(s)."
