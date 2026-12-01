# The whole user surface. Every target is a thin call into `slbench`.
TIER ?= xs

.PHONY: infra bench bench-all query report reap destroy

infra:            ## one-time: bucket, IAM, launch template, budget alarm
	cd infra/live/sl-poc && terragrunt run --all --non-interactive apply

bench:            ## ensure data for TIER, build marts, run suite, write results
	uv run slbench launch --tier $(TIER) $(BENCH_ARGS)    # TIER with runner=local runs in-process; ec2 tiers launch a self-terminating spot box

bench-all:
	for t in $$(uv run slbench tiers); do $(MAKE) bench TIER=$$t || exit 1; done

query:            ## ad-hoc consumer query against the last built TIER on this machine
	cd dbt && uv run mf query $(ARGS)

report:           ## scale curve + correctness table from every results.jsonl
	uv run slbench report

.PHONY: eval
eval:             ## agent eval: raw SQL vs semantic layer, local model by default (see DESIGN.md)
	uv run python -m slbench.agent_eval $(EVAL_ARGS)

reap:             ## kill any runner instance still alive (belt and braces)
	uv run slbench reap

destroy: reap     ## pulls results locally first, then deletes everything
	uv run slbench report --pull-only
	cd infra/live/sl-poc && terragrunt run --all --non-interactive destroy
