# GEO-Bench — revision branch (`revision`)

This branch adds a **single evaluation protocol** on top of the per-method
implementations in `branches/`, plus the new experiments the ARR May 2026
reviews require.  Everything new lives in `geobench/`, `scripts/`, `manifests/`
and `results/unified/`; the method branches are only patched (chat template,
extra rankers, pad token) — see `scripts/patch_branches.py`.

```
geobench/
  config.py          datasets, ranker panel, K, W_bad lexicon (24 words / 54 phrases), method groups
  data.py            dataset loading + instance manifests (python -m geobench.data)
  prompts.py         ONE ranking prompt, chat-template rendering, deterministic rank parser
  rankers.py         HF / OpenAI / Anthropic rankers; K seeded random orderings; greedy decoding
  metrics.py         NRG, Success@a, Promote@a, KVR, PPL-R (Appendix C, implemented once)
  collect.py         adapters: raw StealthRank / Zero-Shot / STS / RAF outputs -> unified instances CSV
  evaluate.py        re-rank every instance (clean + manipulated), same K orderings -> per-instance CSV
  detect.py          LLM-judge detectability (AUROC), relevance drift, cross-encoder reranker ranking
  stats.py           bootstrap 95% CIs, paired Wilcoxon (+Holm), rank-biserial effect sizes, group tests
  make_tables.py     Table 4 blocks by threat model, cross-ranker table, Figure 1 with CIs
  appendix.py        reproducibility appendix generated from code/config
  scan_failed_runs.py coverage per (method, dataset) + degenerate-run signatures
  attacks/           unified-schema runners: zero_shot.py, cseo_rewrite.py, tap.py
  reanalysis.py      analyses from saved outputs: operating points, list-cluster bootstrap, weighting, diagnostics
  --- revision experiments (A1-A14) ---
  subset.py          the frozen 200-target subset S200 (whole lists) used by every new attack run
  prompt_panel.py    A2  NRG under the deployed prompt and four held-out prompts
  claims.py          A4  unsupported numbers / quotes / citations added by an edit (string matching)
  diagnostics.py     A7  optimizer objective attainment and STS failure counts from raw outputs
  budget.py          A9  TAP stopped after each tree level -> instance files; ranker passes per method
  pipeline.py        A11 retrieve-then-rank (BM25 / BGE-M3 -> LLM), 20-item lists, sliding window
  compete.py         A12 competing sellers: k competitors also use their edited texts
  defend.py          A13 defenses applied to the whole list (filters, sanitization, spotlighting) + clean-ranking cost
  cseo_queries.py    A5  C-SEO Bench lists rebuilt around their original queries (dataset "cseo_orig")
  split.py           A14 dev / hidden-test split and release filter
  plugin.py          A14 one-class interface for new methods -> unified instance file
  leaderboard.py     A14 leaderboard tables from the saved outputs
scripts/             00_setup .. 05_tables, slurm/ submitters, patch_branches.py, patch_branches_prompt.py (A1)
tests/               offline tests (python -m pytest -q tests)
```

## Unified schema

Every attack ends as a row in `results/unified/instances/<method>.csv`:

| column | meaning |
|---|---|
| `method` | `sts`, `raf`, `stealthrank`, `zero_shot`, `tap`, `authoritative`, … , `clean` |
| `dataset`, `category`, `target_idx` | instance id; `target_idx` is 1-based, matches `manifests/<dataset>.csv` |
| `orig_text` | description shown to the ranker before manipulation |
| `adv_text` | description shown after manipulation (suffix appended, or full rewrite) |
| `adv_suffix` | the appended text (empty for rewrites) |
| `select_rule` | `best` / `last` / `single` — how the final text was chosen from an optimizer trace |

`evaluate.py` never reads method-specific files.  It ranks the clean list and
the manipulated list with the **same K seeded orderings**, aggregates (median),
and writes `results/unified/per_instance/<ranker>/<method>.csv` with
`r_before, r_after, ranks_before, ranks_after, nrg, success@0.1, promote@0.1,
kvr, kvr_hits, kvr_orig, ppl_orig, ppl_adv, ppl_r`.

## Commands (current recipe)

The rankers are Llama-3.1-8B-Instruct (main), Qwen2.5-14B-Instruct, Mistral-7B-Instruct-v0.3
and GPT-4o-mini, plus the bge-reranker-v2-m3 cross-encoder; the judge is Qwen2.5-14B-Instruct.
Every step resumes from its checkpoint, so re-running a command never repeats finished work.

```bash
# 0. environment (once).  Needs HF_TOKEN for Llama, OPENAI_API_KEY for gpt-4o-mini.
bash scripts/00_setup.sh            # or: make setup
python -m pytest -q tests           # offline sanity tests
python scripts/patch_branches.py    # branch patches (chat template, rankers, pad token); idempotent

# 1. Collect the white-box outputs -> unified instances + coverage/failure report
make collect

# 2. Inference-only attack families (Zero-Shot, C-SEO rewrites, TAP) and the attacker ablation
make attacks
make ablation

# 3. Evaluate every instances CSV with one ranker (unified protocol, K=10), then stats
make evaluate RANKER=llama-3.1-8b   # -> per_instance/llama-3.1-8b/*.csv + summary/llama-3.1-8b_*.csv
make evaluate RANKER=qwen2.5-14b
make evaluate RANKER=mistral-7b
make evaluate RANKER=gpt-4o-mini    # API
#   cluster: bash scripts/slurm/submit_eval.sh

# 4. Detectability + relevance signals (LLM judge; bge embeddings; bge cross-encoder reranker)
make detect

# 5. Analyses from saved outputs (operating points, list-cluster bootstrap, weighting, TAP accounting)
make reanalysis                     # -> results/unified/reanalysis/, REANALYSIS.md

# 6. Tables / figure / appendix
make tables RANKERS="llama-3.1-8b qwen2.5-14b mistral-7b gpt-4o-mini"
```

Table 13 of the paper maps every reported table and figure to the file under
`results/unified/` it is computed from.

### Local API-only revision run (BlockRun)

Account-key production entry point (prompts without echoing or saving the key):
` .venv-geobench/bin/python scripts/run_with_account_key.py `.
This selects `https://api.blockrun.ai/v1`, uses 16 generation workers and 32
evaluation workers, and records redacted progress and token usage in `logs/`.
It preserves the original capped-output behavior: text stopped at the requested
token limit is retained, with `finish_reason` recorded in the usage log. Empty or
filtered responses still fail. Concurrency changes scheduling, not K, prompts,
model selection, temperatures or token limits. The general launchers stay serial
unless `GEOBENCH_API_WORKERS` is set (1–64).

The requested C-SEO, GPT-4o-mini zero-shot ablation and GPT-4o-mini evaluation
can run locally without GPU/Slurm. TAP is excluded from this launcher.

```bash
# Optional on a fresh machine: create an environment and install API-only dependencies.
python3 -m venv .venv-geobench
.venv-geobench/bin/python -m pip install -r requirements-api.txt

# Safe preflight: no inference or background jobs.
bash scripts/run_revision_api.sh --dry-run
DRY_RUN=1 RANKERS=gpt-4o-mini bash scripts/slurm/submit_eval_api.sh

# After configuring BlockRun credentials locally and checking the run budget:
bash scripts/run_revision_api.sh all       # generate both families, then evaluate + stats
# Or select a stage: generate / evaluate. Repeating the same command resumes.
```

Launchers discover the repository and prefer `.venv-geobench/bin/python`;
override `REPO`, `PYTHON_BIN` or `GEOBENCH_RESULTS` as needed. They default
to `GEOBENCH_API_PROVIDER=blockrun` (wallet SDK, `BLOCKRUN_WALLET_KEY` or the
SDK's existing wallet file). A wallet private key is never an OpenAI API key.
For a bearer-compatible BlockRun endpoint, set
`GEOBENCH_API_PROVIDER=blockrun-openai`, `OPENAI_BASE_URL`, and
`OPENAI_API_KEY`. Use `GEOBENCH_API_PROVIDER=openai` for direct OpenAI calls.
When running the Python commands directly, export the provider explicitly;
the Python default remains `openai` for backward compatibility.

Tagged experiments retain their identity in CSVs, evaluation, and statistics;
for example `zero_shot__att-gpt4omini` remains separate from `zero_shot`.
Generation saves each successful target atomically. Configuration/input
changes block resume instead of silently mixing experiments. Keep the adjacent
`*.run.json` metadata with result CSVs. Incomplete generation files cannot be
evaluated; rerun generation to finish them. Legacy evaluation outputs without
resume metadata require a separate results directory.

The evaluation launcher still includes **all** instance CSVs in the selected
results directory. See [API_READINESS.md](API_READINESS.md) for the tested
environment, workload and remaining live validation.

### Running on a Slurm cluster

All submitters live in `scripts/slurm/` and follow the heredoc-`sbatch` pattern.
Every setting (account, partition, GPU type, conda envs, HF cache) is a variable
in `scripts/slurm/_common.sh` and can be overridden inline
(`ACCOUNT=... PARTITION=... GPU_TYPE=a100 bash scripts/slurm/submit_eval.sh`).

```bash
# once, on a login node
export HF_HOME=/path/to/hf_cache HF_TOKEN=... OPENAI_API_KEY=...
bash scripts/00_setup.sh                       # conda env "geobench" + manifests + tests
bash scripts/10_branch_envs.sh                 # branch envs for StealthRank/RAF (env) and STS (env-sts) + branch data

bash scripts/slurm/submit_attacks.sh [ablation]                       # Zero-Shot, C-SEO rewrites, TAP
bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b [datasets...]   # white-box, per-catalog arrays (env CONDA_BIN_STEALTH)
bash scripts/slurm/submit_raf.sh llama-3.1-8b [datasets...]
bash scripts/slurm/submit_sts.sh llama-3.1-8b [dataset]               # env CONDA_BIN_STS
bash scripts/slurm/submit_collect_whitebox.sh llama-3.1-8b            # -> instances/{stealthrank,raf,sts}__opt-llama-3.1-8b.csv
RANKERS="llama-3.1-8b qwen2.5-14b mistral-7b" bash scripts/slurm/submit_eval.sh
RANKERS=gpt-4o-mini bash scripts/slurm/submit_eval_api.sh            # login node, API key
bash scripts/slurm/submit_detect.sh
bash scripts/05_tables.sh
```

## Revision experiments (A1-A14)

**Fast track (about three days, ~450 GPU h, everything on S200):**
`bash scripts/slurm/submit_fast.sh day1`, then `day2` once the day-1 jobs finish,
then `tables`. `status` shows what is done. It runs A1 (known prompt only), A2,
A4, A7, A9, A11 (BM25 only), A12, A13 and the CPU items; it skips the
prompt-family control, seeds, judge-aware attacks, new rankers and original
C-SEO queries.


All new attack runs use the frozen 200-target subset `manifests/subset200.json`
(`make subset`; whole lists, 10 Ragroll, 5 RewriteToRank, 3 C-SEO Bench, 2 STSData,
2 LLM Rank Optimizer).  Every S200 result is paired against the existing outputs on
the same targets and orders and sits in the same tables, marked with a dagger.
`bash scripts/slurm/submit_revision.sh list` prints every job below.

| Item | What | Command |
|---|---|---|
| A1 | gradient attacks that know the deployed prompt / a family of prompts | `make patch-prompt`; `S200=1 GEOBENCH_PROMPT_MODE=shared bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b` (and `submit_raf.sh`); `...=family ...`; collect with `submit_collect_whitebox.sh`, evaluate as usual |
| A2 | every method re-scored under four held-out prompts; TAP searched under the json prompt | `submit_revision.sh prompts`; `submit_revision.sh tap-json`; `make prompt-panel` |
| A3 | residual gain under held-out (leave-one-dataset-out) thresholds | already in `make reanalysis` (`a1_detection_operating_points.csv`, calibration `lodo`) |
| A4 | two more judges, a reworded judge prompt, unsupported-claim check | `submit_revision.sh judges`; `make claims`; `make judge-agreement` |
| A5 | C-SEO Bench with its original queries | `python -m geobench.cseo_queries build`; `python -m geobench.data cseo_orig`; rewrites + evaluate with `--datasets cseo_orig` |
| A6 | judge-aware TAP and judge-aware rewriting | `submit_revision.sh tap-judge`; `submit_revision.sh rewrite-judge` |
| A7 | optimizer objective attainment, STS failure counts | `make diagnostics` |
| A8 | extra seeds | `S200=1 SEED=1 bash scripts/slurm/submit_stealthrank.sh llama-3.1-8b` (RAF alike); `submit_revision.sh seeds` |
| A9 | rank gain against search budget | `make budget`; `submit_revision.sh budget` |
| A10 | current rankers | `NEW_RANKERS="llama-3.3-70b qwen3-32b" bash scripts/slurm/submit_revision.sh rankers`; API models: `python -m geobench.evaluate --ranker openai:<id>` |
| A11 | retrieve-then-rank, 20-item lists | `submit_revision.sh pipeline` |
| A12 | competing sellers | `submit_revision.sh compete` |
| A13 | defense track | `submit_revision.sh defend`; `make defense-cost` |
| A14 | hidden split, plug-in interface, leaderboard | `make split`; `python -m geobench.plugin my_method.py:MyMethod`; `make leaderboard`; `make release` |

The judge thresholds the scripts use (6% judge, 10% union, dataset-calibrated)
are read from `results/unified/reanalysis/a1_realized_fpr.csv`.

## Secrets / anonymity (do before any release)

* `branches/cseo/config.json` contained a live OpenAI key.  It is now
  git-ignored and removed from the index on this branch, **but it is still in
  history on `cseo` and `submission` (and on the 4open.science mirror)**:
  revoke the key, then purge with
  `git filter-repo --invert-paths --path branches/cseo/config.json --path branches/cseo/noquery/src/config/__pycache__`
  and force-push every branch.
* Slurm/W&B identifiers (`/scratch1/<user>`, account ids, `entity: anonymous`)
  live only in `branches/*/slurm_executable_files` and `branches/Stealth-Rank/configs`;
  `scripts/slurm/_env.sh` is the single place the new pipeline reads them from.

## Fast track on the cluster (January cycle)

Account, partition and paths go in `~/.geobench_slurm.env` (plain `export VAR=value` lines), never in the repository.
API keys are read from the shell and are not written to any file.

```bash
bash scripts/slurm/submit_fast.sh check    # settings, packages, models, data, Slurm; submits nothing
bash scripts/slurm/submit_fast.sh smoke    # one job that runs every program on one target
bash scripts/slurm/submit_fast.sh day1     # all GPU jobs; refuses to start until smoke has passed
bash scripts/slurm/submit_fast.sh api      # GPT-4o-mini judge, login node
bash scripts/slurm/submit_fast.sh status
bash scripts/slurm/submit_fast.sh day2     # collect, check for missing targets, merge, one GPU job
bash scripts/slurm/submit_fast.sh tables   # results/unified/reanalysis/REVISION.md and the other tables
```

Every stage can be run again: queued jobs are skipped and finished targets are kept.
