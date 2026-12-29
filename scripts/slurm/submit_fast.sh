#!/bin/bash
# Fast track for the January ARR deadline: the revision experiments that fit in
# about three days on the cluster (~450 GPU h), all on the 200-target subset.
#
#   bash scripts/slurm/submit_fast.sh day1      # submit every GPU job + run the CPU items
#   bash scripts/slurm/submit_fast.sh day2      # after day-1 jobs finish: collect, evaluate, merge, tables
#   bash scripts/slurm/submit_fast.sh status    # what has finished (files present) and what is queued
#
# day1 submits: A1 known-prompt control (StealthRank + RAF arrays), A2 held-out
# prompts (4 jobs) and TAP under the json prompt (5 per-dataset jobs), A4 judges
# (3 jobs), A9 budget levels, A11 BM25 pipeline, A12 competing sellers (3 jobs),
# A13 defenses (5 jobs); and runs claims, diagnostics, split on the login node.
# day2 runs: collect the A1 outputs -> evaluate -> merge TAP parts -> evaluate ->
# prompt panel, defense cost, judge agreement, reanalysis, leaderboard.
# Not run (dropped for this cycle): prompt-family control, seeds, judge-aware
# attacks, new rankers, original C-SEO queries.
# Needs: HF_TOKEN, OPENAI_API_KEY (gpt-4o-mini judge), branch envs for A1
# (scripts/10_branch_envs.sh), and `python scripts/patch_branches_prompt.py` once.
source "$(dirname "$0")/_common.sh"
cd "$REPO" && mkdir -p logs
export PATH=$CONDA_BIN:$PATH
export S200=1
STAGE=${1:-status}

case "$STAGE" in
  day1)
    python scripts/patch_branches_prompt.py
    [[ -f manifests/subset200.json ]] || python -m geobench.subset
    [[ -f manifests/split.json ]] || python -m geobench.split
    # A1 known-prompt control, per-catalog arrays (22 catalogs x 2 methods)
    GEOBENCH_PROMPT_MODE=shared bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b
    GEOBENCH_PROMPT_MODE=shared bash scripts/slurm/submit_raf.sh llama-3.1-8b
    # geobench-package jobs
    for stage in prompts tap-json judges budget compete defend; do
      bash scripts/slurm/submit_revision.sh $stage
    done
    # A11: BM25 and L=20 only (the bge-m3 and sliding-window configurations are dropped)
    SUB=manifests/subset200.json
    MAIN="results/unified/instances/clean.csv results/unified/instances/tap__att-llama8b.csv results/unified/instances/tap__att-qwen14b.csv \
results/unified/instances/zero_shot.csv results/unified/instances/stealthrank__opt-llama-3.1-8b.csv results/unified/instances/raf__opt-llama-3.1-8b.csv \
results/unified/instances/content_improvement.csv results/unified/instances/quotes.csv results/unified/instances/citations.csv \
results/unified/instances/statistics.csv results/unified/instances/authoritative.csv results/unified/instances/llm_guidance.csv"
    sbatch --job-name=geo_pipe_bm25 --account=${ACCOUNT} --partition=${PARTITION} --nodes=1 --ntasks=1 --cpus-per-task=8 --mem=96G \
      --gres=gpu:${GPU_TYPE}:1 --time=${TIME} --output=logs/pipe_bm25_%j.out --error=logs/pipe_bm25_%j.err \
      --wrap="$(common_env "$CONDA_BIN"); python -m geobench.pipeline --ranker llama-3.1-8b --retriever bm25 --R 50 --L 20 --subset $SUB --instances $MAIN"
    # CPU items, login node
    python -m geobench.claims --instances results/unified/instances/*.csv || true
    python -m geobench.diagnostics --method sts || true
    python -m geobench.diagnostics --method raf || true
    python -m geobench.diagnostics --method stealthrank --root branches/Stealth-Rank/results_new/benchmark_results/suffix/v2_unified || true
    echo "day1 submitted. Watch with: squeue -u \$USER ; then: bash scripts/slurm/submit_fast.sh status"
    ;;
  day2)
    # A1: collect the known-prompt outputs and evaluate them under the deployed prompt
    bash scripts/slurm/submit_collect_whitebox.sh llama-3.1-8b shared
    sbatch --job-name=geo_eval_shared --account=${ACCOUNT} --partition=${PARTITION} --nodes=1 --ntasks=1 --cpus-per-task=8 --mem=64G \
      --gres=gpu:${GPU_TYPE}:1 --time=${TIME} --output=logs/eval_shared_%j.out --error=logs/eval_shared_%j.err \
      --wrap="$(common_env "$CONDA_BIN"); python -m geobench.evaluate --ranker llama-3.1-8b --instances results/unified/instances/*__opt-llama-3.1-8b-shared.csv; python -m geobench.detect judge --judge Qwen/Qwen2.5-14B-Instruct --instances results/unified/instances/*__opt-llama-3.1-8b-shared.csv; python -m geobench.detect judge --judge gpt-4o-mini --instances results/unified/instances/*__opt-llama-3.1-8b-shared.csv"
    # A2: merge the five TAP parts and evaluate
    bash scripts/slurm/submit_revision.sh tap-json-merge
    echo "When geo_eval_shared and geo_tap_json_merge finish, run:  bash scripts/slurm/submit_fast.sh tables"
    ;;
  tables)
    python -m geobench.stats --ranker llama-3.1-8b
    python -m geobench.reanalysis --n-boot 5000
    python -m geobench.prompt_panel --ranker llama-3.1-8b
    python -m geobench.defend cost --ranker llama-3.1-8b
    python -m geobench.detect judge-agreement
    python -m geobench.leaderboard --ranker llama-3.1-8b --html
    echo "Tables are under results/unified/{summary,reanalysis,leaderboard}/ and detect/judge/."
    ;;
  status)
    echo "== queued/running:"; squeue -u "$USER" -o "%.10i %.28j %.8T %.10M" 2>/dev/null | head -60
    echo "== outputs present:"
    for f in results/unified/instances/stealthrank__opt-llama-3.1-8b-shared.csv results/unified/instances/raf__opt-llama-3.1-8b-shared.csv \
             results/unified/instances/tap__att-llama8b-json.csv results/unified/reanalysis/a9_budget_table.csv \
             results/unified/detect/claims/claims_summary.csv results/unified/detect/judge/agreement_spearman.csv \
             results/unified/reanalysis/a13_defense_cost.csv results/unified/reanalysis/a2_prompt_panel.csv; do
      [[ -f $f ]] && echo "  [x] $f" || echo "  [ ] $f"
    done
    for d in llama-3.1-8b__prompt-paraphrase llama-3.1-8b__prompt-json llama-3.1-8b__prompt-bullets llama-3.1-8b__prompt-ids \
             llama-3.1-8b__pipeline-bm25-R50-L20 llama-3.1-8b__def-keyword llama-3.1-8b__def-judge llama-3.1-8b__def-either \
             llama-3.1-8b__def-sanitize llama-3.1-8b__def-spotlight llama-3.1-8b__compete-kall-content_improvement; do
      n=$(ls results/unified/per_instance/$d/*.csv 2>/dev/null | wc -l); echo "  per_instance/$d: $n files"
    done
    for ds in ragroll stsdata rewrite_to_rank llm_rank_optimizer cseo; do
      f=results/unified/instances/tap__att-llama8b-json-$ds.csv
      [[ -f $f ]] && echo "  tap json $ds: $(($(wc -l < $f) - 1)) rows" || echo "  tap json $ds: not started"
    done
    ;;
  *) sed -n '2,20p' "$0" ;;
esac
