# GEO-Bench revision pipeline.  `make help` lists targets.
SHELL := /bin/bash
RANKER ?= llama-3.1-8b
K ?= 10
RANKERS ?= llama-3.1-8b qwen2.5-14b mistral-7b gpt-4o-mini

help:
	@grep -E '^[a-z_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

setup:          ## create venv, install deps, write manifests
	bash scripts/00_setup.sh

manifests:      ## (re)write manifests/<dataset>.csv
	python -m geobench.data

collect:        ## pull existing raw outputs (StealthRank/Zero-Shot/RAF/STS) into the unified schema + failure scan
	bash scripts/01_collect_existing.sh

attacks:        ## regenerate inference-only attacks (Zero-Shot, C-SEO rewrites, TAP)
	bash scripts/02_generate_attacks.sh

ablation:       ## attacker/rewriter-strength ablation
	bash scripts/02_generate_attacks.sh ablation

evaluate:       ## score all instances with $(RANKER) (K=$(K)) + stats
	bash scripts/03_evaluate.sh $(RANKER) $(K)

evaluate-all:   ## evaluate with every ranker in $(RANKERS) sequentially (use scripts/slurm for the cluster)
	for r in $(RANKERS); do bash scripts/03_evaluate.sh $$r $(K); done

detect:         ## LLM-judge, relevance drift, cross-encoder reranker
	bash scripts/04_detect.sh

stats:          ## bootstrap CIs + Wilcoxon for $(RANKER)
	python -m geobench.stats --ranker $(RANKER)

tables:         ## Table 4 / cross-ranker table / Figure 1 / appendix
	RANKERS="$(RANKERS)" bash scripts/05_tables.sh

reanalysis:     ## revision items A1-A6 from saved outputs -> results/unified/reanalysis/
	python -m geobench.reanalysis --n-boot 5000

scan:           ## coverage + degenerate-run report
	python -m geobench.scan_failed_runs results/unified/instances/*.csv

test:           ## offline unit tests (no GPU, no network)
	python -m pytest -q tests

# ---- revision experiments (A1-A14; see README_REVISION.md "Revision experiments") ----
subset:         ## A*: write the frozen 200-target subset manifests/subset200.json
	python -m geobench.subset

patch-prompt:   ## A1: shared-prompt hook for the StealthRank / RAF optimizers (idempotent)
	python scripts/patch_branches_prompt.py

prompt-panel:   ## A2: NRG under the deployed and the four held-out prompts (after evaluate --prompt <v>)
	python -m geobench.prompt_panel --ranker $(RANKER)

claims:         ## A4: unsupported-claim check over every instance file (CPU)
	python -m geobench.claims --instances results/unified/instances/*.csv

judge-agreement: ## A4: AUROC per method for every judge directory + Spearman between judges
	python -m geobench.detect judge-agreement

diagnostics:    ## A7: optimizer objective attainment (StealthRank, RAF) and STS failure counts
	python -m geobench.diagnostics --method stealthrank --root branches/Stealth-Rank/results_new/benchmark_results/suffix/v2_unified
	python -m geobench.diagnostics --method raf
	python -m geobench.diagnostics --method sts

budget:         ## A9: per-level TAP instance files + search-time curve (then evaluate the *__lvl*.csv files)
	python -m geobench.budget --instances results/unified/instances/tap__att-llama8b.csv results/unified/instances/tap__att-qwen14b.csv

defense-cost:   ## A13: residual NRG and clean-ranking cost per defense (after submit_revision.sh defend)
	python -m geobench.defend cost --ranker $(RANKER)

split:          ## A14: dev / hidden-test split of the lists (frozen once written)
	python -m geobench.split

leaderboard:    ## A14: leaderboard tables from saved outputs
	python -m geobench.leaderboard --ranker $(RANKER) --html

release:        ## A14: instance files without the hidden test split -> release/instances/
	python -m geobench.split release --instances results/unified/instances/*.csv --out release/instances

.PHONY: help setup manifests collect attacks ablation evaluate evaluate-all detect stats tables reanalysis scan test \
        subset patch-prompt prompt-panel claims judge-agreement diagnostics budget defense-cost split leaderboard release
