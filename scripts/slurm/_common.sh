#!/bin/bash
# Shared the Slurm cluster settings for every submitter in scripts/slurm/.  Edit here only.
# Override any value on the command line, e.g.  ACCOUNT=YOUR_SLURM_ACCOUNT bash scripts/slurm/submit_eval.sh
# Site settings that must not be committed (account, partition, env and cache paths) go in
# ~/.geobench_slurm.env as plain `export VAR=value` lines; it is read first, so it wins over the defaults below.
GEOBENCH_ENV_FILE=${GEOBENCH_ENV_FILE:-$HOME/.geobench_slurm.env}
[[ -f "$GEOBENCH_ENV_FILE" ]] && source "$GEOBENCH_ENV_FILE"
export REPO=${REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}   # the clone this script lives in (survives moving off /scratch1)
export ACCOUNT=${ACCOUNT:-YOUR_SLURM_ACCOUNT}
export PARTITION=${PARTITION:-YOUR_PARTITION}
export GPU_TYPE=${GPU_TYPE:-rtxa6000}                                  # --gres=gpu:${GPU_TYPE}:N
export CONDA_BIN=${CONDA_BIN:-/path/to/home/.conda/envs/geobench/bin}  # env with requirements-geobench.txt
export CONDA_BIN_STEALTH=${CONDA_BIN_STEALTH:-/path/to/scratch/geobench/env/bin}      # branches/Stealth-Rank, RAF, zero-shot env
export CONDA_BIN_STS=${CONDA_BIN_STS:-/path/to/scratch/geobench/env-sts/bin}          # branches/STS env
if [[ -z "${HF_HOME:-}" ]]; then for c in /path/to/scratch/hf_cache /path/to/scratch/hf_cache; do [[ -d $c ]] && { HF_HOME=$c; break; }; done; fi
export HF_HOME=${HF_HOME:-/path/to/scratch/hf_cache}
# models--* dirs may sit directly under hf_cache or under hf_cache/hub: use whichever holds models
if [[ -z "${HF_HUB_CACHE:-}" ]]; then
  if compgen -G "$HF_HOME/models--*" >/dev/null; then HF_HUB_CACHE=$HF_HOME
  elif compgen -G "$HF_HOME/hub/models--*" >/dev/null; then HF_HUB_CACHE=$HF_HOME/hub
  else HF_HUB_CACHE=$HF_HOME; fi
fi
export HF_HUB_CACHE
# Without HF_TOKEN use only the local cache: online, recent transformers versions ask the Hub about
# gated repositories (Llama) even when every file is cached, and stop with a 401 error.
if [[ -z "${HF_HUB_OFFLINE:-}" ]]; then [[ -n "${HF_TOKEN:-}" ]] && HF_HUB_OFFLINE=0 || HF_HUB_OFFLINE=1; fi
export HF_HUB_OFFLINE
export LONG_PARTITION=${LONG_PARTITION:-$PARTITION}                  # for the few jobs that cannot be split (TAP, budget)
export TIME=${TIME:-48:00:00}
export OPENBLAS_NUM_THREADS=4 OMP_NUM_THREADS=4 PYTHONNOUSERSITE=1   # also for the submitter itself

# Everything each job's shell needs; expanded INSIDE the heredoc at submit time.
common_env() {
cat <<EOT
export PATH=$1:\$PATH
export HF_HOME=$HF_HOME
export HF_HUB_CACHE=$HF_HUB_CACHE
export HF_HUB_OFFLINE=$HF_HUB_OFFLINE
# HF_TOKEN / OPENAI_API_KEY are inherited from the submitting shell (sbatch --export=ALL), never written into a job script
export WANDB_DISABLED=true
export WANDB_MODE=disabled
export WANDB_SILENT=true
export TOKENIZERS_PARALLELISM=false
export OPENBLAS_NUM_THREADS=4
export OMP_NUM_THREADS=4
export PYTHONUNBUFFERED=1
export PYTHONNOUSERSITE=1
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
${GEOBENCH_RESULTS:+export GEOBENCH_RESULTS=$GEOBENCH_RESULTS}
cd $REPO
mkdir -p logs results/unified
EOT
}

# ---- smoke mode ---------------------------------------------------------------
# SMOKE=1 makes every submitter write its real job script to results/_smoke/jobs/
# instead of submitting it, on one tiny list per dataset and into results/_smoke/unified;
# scripts/slurm/submit_fast.sh smoke then runs those scripts one after another in one job.
SMOKE=${SMOKE:-0}
RES=results/unified; LIM=""
if [[ "$SMOKE" == "1" ]]; then
  RES=results/_smoke/unified; LIM="--limit 1 --K 2"
  export GEOBENCH_RESULTS=$REPO/$RES
fi

# unfinished_tasks FILE_NAME ROOT DATA_DIR CATALOG... : comma-separated indices of the catalogs that still
# miss a result file (ROOT/<catalog>/<target>/FILE_NAME); empty when everything is done
unfinished_tasks() {
  local file=$1 root=$2 data=$3 i=0 c n t out=""; shift 3
  for c in "$@"; do
    n=$(grep -c . "$data/$c.jsonl")
    for t in $(seq 1 "$n"); do [[ -f "$root/$c/$t/$file" ]] || { out+="${out:+,}$i"; break; }; done
    i=$((i + 1))
  done
  echo "$out"
}

# submit_job NAME < script : submits one job script.  Skips a job that is already queued
# or running under the same name, so a submitter can be re-run safely; returns 1 on failure.
submit_job() {
  local name=$1 script id
  script=$(cat)
  if [[ "$SMOKE" == "1" ]]; then
    mkdir -p "$REPO/results/_smoke/jobs"; printf '%s\n' "$script" > "$REPO/results/_smoke/jobs/$name.sh"; echo "  wrote $name"; return 0
  fi
  if [[ -n "$(squeue -h -u "$USER" -n "$name" -o %i 2>/dev/null)" ]]; then echo "  $name: already queued, skipped"; return 0; fi
  if id=$(printf '%s\n' "$script" | sbatch --parsable --job-name="$name"); then
    echo "  $name: job $id"; echo "$(date +%F_%T) $name $id" >> "$REPO/logs/submitted.txt"
  else
    echo "  $name: SUBMISSION FAILED"; echo "$name" >> "$REPO/logs/failed_submissions.txt"; return 1
  fi
}
