.PHONY: check lint type test demo bench bench-dry bench-run leaderboard paper reduction llm-eval llm-eval-dry dist dist-check

check: lint type test

lint:
	uv run ruff check .

type:
	uv run mypy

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
