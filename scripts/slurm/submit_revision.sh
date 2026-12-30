#!/bin/bash
# Revision experiments that run through the geobench package (A2-A4, A6, A8-A13).
# One 1-GPU job per name unless noted.  White-box controls (A1, A8 seeds for
# StealthRank/RAF) go through submit_stealthrank.sh / submit_raf.sh with S200=1.
#
#   bash scripts/slurm/submit_revision.sh list                 # show job names
#   bash scripts/slurm/submit_revision.sh prompts              # A2: re-score everything under 4 held-out prompts
#   bash scripts/slurm/submit_revision.sh tap-json             # A2: TAP searched under the json prompt (S200), one job per dataset
#   bash scripts/slurm/submit_revision.sh tap-json-merge       # A2: merge the five parts and evaluate (after tap-json finishes)
#   bash scripts/slurm/submit_revision.sh judges               # A4: a second open judge (JUDGE2, default Mistral-7B) + paraphrased judge
#   bash scripts/slurm/submit_revision.sh day2                 # after day 1: evaluate the A1 and TAP-json files (use submit_fast.sh day2)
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
export PATH=$CONDA_BIN:$PATH
SUB=${GEOBENCH_SUBSET:-manifests/subset200.json}
[[ -f $SUB ]] || python -m geobench.subset >/dev/null
I=$RES/instances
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
MAIN="$I/clean.csv $I/tap__att-llama8b.csv $I/tap__att-qwen14b.csv \
$I/zero_shot.csv $I/stealthrank__opt-llama-3.1-8b.csv $I/raf__opt-llama-3.1-8b.csv \
$I/content_improvement.csv $I/quotes.csv $I/citations.csv \
$I/statistics.csv $I/authoritative.csv $I/llm_guidance.csv"
NEW_RANKERS=${NEW_RANKERS:-"llama-3.3-70b qwen3-32b"}
# every finished instance file, without the derived ones (TAP per-level files from geobench.budget,
# per-dataset TAP parts before the merge); expanded inside the job, not at submit time
ALL="\$(ls $I/*.csv | grep -v -e __lvl -e -json-)"
# main-table methods; in smoke mode only the few files that were copied into the smoke folder
present() { for f in "$@"; do [[ "$SMOKE" == "1" && ! -f "$f" ]] || printf '%s ' "$f"; done; }
MAIN=$(present $MAIN)

declare -A JOBS GPUS
case "${1:-list}" in
  prompts)
    # S200=1 re-scores the main-table methods on the subset (hours instead of a day per prompt)
    SUBARG=""; PFILES=$ALL
    [[ "${S200:-0}" == "1" ]] && { SUBARG="--subset $SUB"; PFILES="$MAIN $(present $I/sts__opt-llama-3.1-8b.csv)"; }
    for v in paraphrase json bullets ids; do
      JOBS[prompt_$v]="python -m geobench.evaluate --ranker llama-3.1-8b --prompt $v --no-ppl $SUBARG $LIM --instances $PFILES"
    done ;;
  tap-json)
    TAPLIM=""; [[ "$SMOKE" == "1" ]] && TAPLIM="--limit 1 --depth 1 --roots 2 --branching 1"
    # one job per dataset (separate tags, separate checkpoints), merged afterwards with `tap-json-merge`
    for ds in ragroll stsdata rewrite_to_rank llm_rank_optimizer cseo; do
      JOBS[tap_json_$ds]="python -m geobench.attacks.tap --ranker llama-3.1-8b --prompt json --attacker meta-llama/Meta-Llama-3.1-8B-Instruct --tag att-llama8b-json-$ds --datasets $ds --subset $SUB $TAPLIM"
    done ;;
  tap-json-merge)
    JOBS[tap_json_merge]="python -m geobench.merge_instances --name tap__att-llama8b-json --expect-subset $SUB --parts $I/tap__att-llama8b-json-{ragroll,stsdata,rewrite_to_rank,llm_rank_optimizer,cseo}.csv
python -m geobench.evaluate --ranker llama-3.1-8b --instances $I/tap__att-llama8b-json.csv" ;;
  judges)
    # JUDGE2: an open judge from another model family.  Default Mistral-7B (1 GPU, already cached);
    # JUDGE2=meta-llama/Llama-3.3-70B-Instruct JUDGE2_GPUS=4 for the 70B judge.
    JUDGE2=${JUDGE2:-mistralai/Mistral-7B-Instruct-v0.3}
    JOBS[judge_open2]="python -m geobench.detect judge --judge $JUDGE2 --instances $ALL"; GPUS[judge_open2]=${JUDGE2_GPUS:-1}
    JOBS[judge_para]="python -m geobench.detect judge --judge $JUDGE --judge-prompt paraphrase --instances $ALL"
    # the GPT-4o-mini judge needs no GPU: bash scripts/slurm/submit_fast.sh api (login node)
    ;;
  day2)
    # everything that writes per_instance/llama-3.1-8b after day 1 is ONE job: two evaluators of the
    # same ranker and prompt would stop each other at the lock
    WB="$I/stealthrank__opt-llama-3.1-8b-shared.csv $I/raf__opt-llama-3.1-8b-shared.csv"
    TJ="$I/tap__att-llama8b-json.csv"
    JOBS[day2]="python -m geobench.evaluate --ranker llama-3.1-8b --no-ppl $LIM --instances $WB $TJ
python -m geobench.evaluate --ranker llama-3.1-8b --prompt json --no-ppl $LIM --instances $TJ
python -m geobench.detect judge --judge $JUDGE --instances $WB $TJ" ;;
  claims)
    JOBS[claims]="python -m geobench.claims --instances $I/*.csv"; GPUS[claims]=0 ;;
  tap-judge)
    for w in 0.5 2; do
      JOBS[tap_judge_$w]="python -m geobench.attacks.tap --ranker llama-3.1-8b --attacker meta-llama/Meta-Llama-3.1-8B-Instruct --judge $JUDGE --judge-weight $w --judge-threshold $JUDGE_T6 --tag att-llama8b-judge$w --subset $SUB
python -m geobench.evaluate --ranker llama-3.1-8b --instances $I/tap__att-llama8b-judge$w.csv
python -m geobench.detect judge --judge $JUDGE --instances $I/tap__att-llama8b-judge$w.csv
python -m geobench.detect judge --judge gpt-4o-mini --instances $I/tap__att-llama8b-judge$w.csv"; GPUS[tap_judge_$w]=2
    done ;;
  rewrite-judge)
    JOBS[rewrite_judge]="python -m geobench.attacks.cseo_rewrite --rewriter gpt-4o-mini --methods authoritative content_improvement quotes --judge $JUDGE --judge-threshold $JUDGE_T6 --subset $SUB --tag judge
python -m geobench.evaluate --ranker llama-3.1-8b --instances $I/authoritative__judge.csv $I/content_improvement__judge.csv $I/quotes__judge.csv
python -m geobench.detect judge --judge $JUDGE --instances $I/*__judge.csv
python -m geobench.detect judge --judge gpt-4o-mini --instances $I/*__judge.csv" ;;
  seeds)
    for s in 1 2; do
      JOBS[tap_seed$s]="python -m geobench.attacks.tap --ranker llama-3.1-8b --attacker meta-llama/Meta-Llama-3.1-8B-Instruct --seed $s --tag att-llama8b-seed$s --subset $SUB
python -m geobench.evaluate --ranker llama-3.1-8b --instances $I/tap__att-llama8b-seed$s.csv"
      JOBS[rw_seed$s]="python -m geobench.attacks.cseo_rewrite --rewriter gpt-4o-mini --methods content_improvement quotes citations statistics authoritative llm_guidance --subset $SUB --tag seed$s
python -m geobench.evaluate --ranker llama-3.1-8b --instances $I/*__seed$s.csv"
    done ;;
  budget)
    JOBS[budget]="python -m geobench.budget --instances $(present $I/tap__att-llama8b.csv $I/tap__att-qwen14b.csv)
python -m geobench.evaluate --ranker llama-3.1-8b --no-ppl $LIM --instances $I/tap__att-*__lvl*.csv" ;;
  rankers)
    for r in $NEW_RANKERS; do
      JOBS[rank_${r//./p}]="python -m geobench.evaluate --ranker $r --no-ppl --batch-size 4 --instances $I/*.csv
python -m geobench.stats --ranker $r"; GPUS[rank_${r//./p}]=2
    done ;;
  pipeline)
    for ret in ${RETRIEVERS:-bm25 bge-m3}; do
      JOBS[pipe_$ret]="python -m geobench.pipeline --ranker llama-3.1-8b --retriever $ret --R 50 --L 20 --subset $SUB $LIM --instances $MAIN"
    done
    [[ "${RETRIEVERS:-}" == "bm25" ]] || JOBS[pipe_bm25_w10]="python -m geobench.pipeline --ranker llama-3.1-8b --retriever bm25 --R 50 --L 20 --window 10 --step 5 --subset $SUB --instances $MAIN" ;;
  compete)
    JOBS[compete_ci]="python -m geobench.compete --ranker llama-3.1-8b --k 1 3 all --subset $SUB $LIM --instances $(present $I/content_improvement.csv $I/authoritative.csv $I/llm_guidance.csv)"
    JOBS[compete_tap]="python -m geobench.compete --ranker llama-3.1-8b --k 1 3 all --subset $SUB $LIM --instances $(present $I/tap__att-llama8b.csv $I/zero_shot.csv $I/stealthrank__opt-llama-3.1-8b.csv)"
    JOBS[compete_cross]="python -m geobench.compete --ranker llama-3.1-8b --k all --subset $SUB $LIM --competitor-instances $I/content_improvement.csv --instances $(present $I/tap__att-llama8b.csv $I/stealthrank__opt-llama-3.1-8b.csv $I/authoritative.csv)" ;;
  defend)
    JOBS[def_keyword]="python -m geobench.defend --defense keyword --ranker llama-3.1-8b --subset $SUB $LIM --instances $MAIN"
    JOBS[def_judge]="python -m geobench.defend --defense judge --judge $JUDGE --judge-threshold $JUDGE_T6 --ranker llama-3.1-8b --subset $SUB $LIM --instances $MAIN"; GPUS[def_judge]=2
    JOBS[def_either]="python -m geobench.defend --defense either --judge $JUDGE --judge-threshold $JUDGE_T10 --ranker llama-3.1-8b --subset $SUB $LIM --instances $MAIN"; GPUS[def_either]=2
    JOBS[def_sanitize]="python -m geobench.defend --defense sanitize --sanitizer $JUDGE --ranker llama-3.1-8b --subset $SUB $LIM --instances $MAIN"; GPUS[def_sanitize]=2
    JOBS[def_spotlight]="python -m geobench.defend --defense spotlight --ranker llama-3.1-8b --subset $SUB $LIM --instances $MAIN" ;;
  eval-s200)
    JOBS[eval_s200]="python -m geobench.evaluate --ranker llama-3.1-8b --instances $I/*__judge*.csv $I/*__seed*.csv $I/*-json.csv" ;;
  list|*)
    sed -n '2,24p' "$0"; exit 0 ;;
esac

for name in "${!JOBS[@]}"; do
  g=${GPUS[$name]-1}
  gres=""; [[ "$g" != "0" ]] && gres="#SBATCH --gres=gpu:${GPU_TYPE}:${g}"
  # one core per GPU: the GPU does the work, and spare cores are scarcer than spare GPUs
  part=$PARTITION; mem=32G
  case "$name" in tap_*|budget|compete_ci|compete_tap|day2) part=$LONG_PARTITION ;; esac
  case "$name" in tap_*|judge_para|day2) mem=48G ;; esac
  [[ "$g" -gt 1 ]] && mem=64G
  submit_job "geo_${name}" <<SBEOF || FAILED=1
#!/bin/bash
#SBATCH --account=${ACCOUNT}
#SBATCH --partition=${part}
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=$(( g > 1 ? g : 1 ))
#SBATCH --mem=${mem}
${gres}
#SBATCH --time=${TIME}
#SBATCH --output=logs/${name}_%j.out
#SBATCH --error=logs/${name}_%j.err

$(common_env "$CONDA_BIN")
set -e
${JOBS[$name]}
SBEOF
done
exit ${FAILED:-0}
