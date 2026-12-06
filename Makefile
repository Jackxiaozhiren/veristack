.PHONY: check lint type depgraph test demo bench bench-dry bench-run bench-matrix leaderboard paper reduction \
	llm-eval llm-eval-dry dist dist-check gateway-demo gateway-bench gateway-verify docker-up docker-down

check: lint type depgraph test

lint:
	uv run ruff check .

type:
	uv run mypy

depgraph:
	uv run python scripts/check_dependency_graph.py

test:
	@BT=$$(mktemp -d /tmp/veristack-pytest.XXXXXX); \
	uv run pytest --basetemp="$$BT"

demo:
	uv run veristack demo --out .veristack/demo

bench:
	uv run python benchmarks/run_all.py --out .

external:
	uv run python benchmarks/external_validity.py --out .

bench-dry:
	uv run python benchmarks/run_multimodel_bench.py --dry-run

bench-run:
	uv run python benchmarks/run_multimodel_bench.py $(ARGS)

bench-matrix:
	@uv run python -c "import benchmarks.run_multimodel_bench as r; \
d, s = r.load_config(); \
print(f'models={len(s)} conditions=3 tasks=72 repeats={d.repeats} units={len(s)*3*72*d.repeats}'); \
print('models: ' + ', '.join(x.name for x in s))"

leaderboard:
	uv run python benchmarks/run_multimodel_bench.py --report-only

paper:
	cd paper && pdflatex -interaction=nonstopmode -halt-on-error technical_report.tex
	cd paper && bibtex technical_report
	cd paper && pdflatex -interaction=nonstopmode -halt-on-error technical_report.tex
	cd paper && pdflatex -interaction=nonstopmode -halt-on-error technical_report.tex
	cd paper && pdflatex -interaction=nonstopmode -halt-on-error external_validity_addendum.tex

llm-eval:
	uv run python benchmarks/llm_agent_eval.py $(ARGS)

llm-eval-dry:
	uv run python benchmarks/llm_agent_eval.py --dry-run

dist:
	uv build --all-packages --out-dir dist

dist-check:
	uv run python scripts/verify_dist.py dist

sources:
	uv run python scripts/fetch_sources.py

reduction: sources
	uv run python scripts/measure_reduction.py

gateway-demo:
	@rm -rf .veristack/gateway-demo .veristack/gateway
	uv run veristack gateway demo --project .veristack/gateway-demo \
		--policy veristack.policy.yaml --state-dir .veristack/gateway

gateway-bench:
	uv run python scripts/bench_gateway.py --calls 1500 --workers 8 --out docs/gateway_latency.json

gateway-verify:
	uv run veristack gateway verify --project .

docker-up:
	docker compose -f deploy/docker/docker-compose.yml up --build

docker-down:
	docker compose -f deploy/docker/docker-compose.yml down -v
