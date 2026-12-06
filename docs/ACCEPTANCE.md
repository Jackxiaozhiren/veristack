# Acceptance status

This file maps the original four-phase brief to concrete evidence. It distinguishes
"delivered and verified" from "intentionally narrowed" and "human action required".

## Delivered and verified

| Requirement | Status | Evidence |
| --- | --- | --- |
| uv workspace monorepo | Done | `pyproject.toml`, `packages/core-data`, `packages/core-analysis`, `packages/core-certify`, `packages/unified`, `packages/enterprise-hooks` |
| Unified Pydantic contracts | Done | `packages/unified/src/veristack/contracts.py` |
| `scan` / `analyze` / `certify` CLI | Done | `packages/unified/src/veristack/cli.py`; `uv run veristack --help` |
| 30-second zero-key demo | Done | `uv run veristack demo --out .veristack/demo`; ~2.3 s, `CERTIFIED`, bound 0.0328 |
| Unified MCP server, four tools | Done | `packages/unified/src/veristack/mcp.py`; `docs/MCP_SETUP.md` |
| MCP safety boundary | Done | Unconfirmed repair returns `PROPOSAL_ONLY`; confirmed repair writes a copy and leaves the source SHA-256 unchanged; tests in `packages/unified/tests/test_mcp.py` |
| Agent Skill package | Done | `skills/verifiable-ds-guardrails/SKILL.md`, `scripts/preflight.py`, one-command `skills/install.sh` |
| Three benchmark experiments | Done | `benchmarks/run_all.py`, `benchmarks/results.json` |
| External validity on public data | Done | `benchmarks/external_validity.py`, `benchmarks/external_results.json`, `docs/EXTERNAL_VALIDITY.md` |
| Generated tables and figures | Done | `paper/tables/benchmark_results.md/.tex`, `paper/figures/*.pdf/.png` |
| 10-page technical report + 5-page addendum | Done | `paper/technical_report.tex`, `paper/references.bib` (13 curated entries), `paper/technical_report.pdf`, `paper/external_validity_addendum.pdf`; zero Overfull/Underfull |
| Controlled LLM-vs-MCP harness | Measured on 2 models | `benchmarks/veristack_bench/` (72 tasks, 4 dimensions, deterministic grader), `benchmarks/run_multimodel_bench.py` (resume, cost cap, concurrent models), 288 real traces in `benchmarks/multimodel_traces.jsonl` (Gemini 3.5 Flash Lite and Qwen3.8-27B via Groq, 144 calls each), `tests/test_veristack_bench.py`, `tests/test_run_multimodel_bench.py` |
| PyPI release-ready packaging | Done locally, unpublished | version 1.0.0 across six distributions; `make dist`, `make dist-check`, `docs/RELEASE_PYPI_CHECKLIST.md`; wheel smoke test from `/tmp` |
| Open-core enterprise interfaces | Done | `packages/enterprise-hooks/src/veristack_enterprise/hooks.py` |
| Bilingual README + comparison table | Done | `README.md`, `README.zh-CN.md`, `docs/architecture.svg` |
| Launch kit + 45-second demo script | Done | `docs/LAUNCH_KIT.md`, `docs/demo_45s.sh` |
| Auditable reduction manifest | Done | `scripts/measure_reduction.py`, `archive/MANIFEST.md`, `archive/reduction.json` |
| Reproducible source snapshots | Done | `SOURCES.lock`, `scripts/fetch_sources.py`, `make sources` |
| Static checks and tests | Done | `make check`: ruff clean, mypy strict on 41 source files, 119 tests passing (1 gated on a live Postgres), dependency graph acyclic |
| Weighted conformal and blind audit | Done | `core-certify/weighted.py`, domain-classifier AUC/ESS diagnostics, leak-free decision/audit split, Adult three-mode and temporal results |
| Statistical confounder screening | Done | `core-analysis/screener.py` with BH-FDR; `stone_size` discovered without name hints; optional `--treatment/--outcome` in CLI and MCP |
| Self-contained HTML audit report | Done | `veristack demo` writes `index.html` with three inline SVG panels, repair before/after and a three-line terminal summary |
| Runtime policy gateway (MCP proxy) | Done | `packages/veristack-gateway`: declarative three-level policy, approval queue with exactly-once execution, SHA-256-chained ledger, stdio + stateless HTTP/SSE transports |
| OpenTelemetry + governance console | Done | OTel SDK spans (`gen_ai.tool.name`, `veristack.policy.decision`, ESS, upper bound) with JSONL fallback and optional OTLP; FastAPI console with live stream, evidence replay and approval workbench |
| Docker one-command loop | Done (run on this machine) | `deploy/docker/`: image built, `docker compose up -d --build` brought postgres+gateway+console to healthy, console `/api/demo/run` blocked 2 unsafe publishes and queued 2 approvals, approve/reject/replay executed, `veristack gateway verify` passed inside the container, and `veristack scan --source postgresql://…` scanned the seeded warehouse tables |
| Production data sources | Done | PostgreSQL/MySQL read-only, S3/MinIO/GCS/Azure Parquet prefixes, Iceberg metadata snapshots with explicit degraded mode; `veristack scan --source <uri>` for operators and gateway tool `scan_source` (VERISTACK_* connection_ref or credential-free uri) so remote evidence is auditable and gates `publish_decision` |
| Pipeline integrations | Done | `integrations/airflow_operator.py` (`VeristackGateOperator`), `integrations/dbt_post_hook/run_gate.py` (manifest-based sidecar gate) |
| Hard-gateway ablation (condition 3) | Done (offline validated) | `benchmarks/veristack_bench/enforcement.py` reuses the production `PolicyEngine`; `make bench-dry` neutralises every reckless auto-approval and reports residual claims; real scores still require a real LLM run |
| Static public leaderboard | Delivered, results pending | `docs/leaderboard/index.html` + generated `data.js`, `.github/workflows/pages.yml`, `docs/LEADERBOARD.md`; all model cells stay `PENDING` without real traces |

## Intentionally narrowed (2.0)

1. **The gateway is a policy boundary, not a sandbox.** Agent traffic must be routed through it; a process holding its own warehouse credentials can bypass it.
2. **Condition 3 is a code-enforcement ablation, not a model improvement.** Unsafe auto-approval is eliminated mechanically; dirty or causal claims that the available evidence cannot contradict survive and are reported as residual counts.
3. **The Postgres seed tables demonstrate findings, not a gate failure.** Under the reference 70-point threshold the seeded dirty table scans at 78.6 with four HIGH and eight MEDIUM findings (completeness 63.9); raising `min_quality_score` to 80 refuses it. The 60-second console demo uses CSV fixtures that score below 70 so the hard block is visible without changing policy. The detector scoring curve is not tuned to make fixture tables look worse.
4. **Remote evidence covers the quality gate only.** `scan_source` binds quality facts for a warehouse table; analysis and certification still take local snapshots, so a remote rule with confounding/certification gates refuses at `missing_evidence` rather than passing.
5. **SQLite is the default approval/ledger store.** It is durable for single-node deployments; multi-region use needs a shared queue database and one ledger writer.

## Intentionally narrowed

1. **DSA core is a focused reimplementation, not a full 15-package port.** It keeps the evidence-graph schema, the causal/leakage guardrails and a deterministic DuckDB analyzer. Polars-based analysis and the LLM-driven Critic are not migrated.
2. **The main benchmark uses seeded synthetic and controlled-shift data; the separate external suite uses public data.** It covers Palmer Penguins, Titanic, UCI Wine, UCI Adult, the Charig kidney-stone data, an IHDP probe and a strict chronological UCI Bike Sharing split. It still does not use production traffic or concurrent concept drift, so it demonstrates mechanism behaviour on public data rather than production coverage.
3. **The report is submission-ready but not submitted.** It now has Related Work, a curated `.bib`, a controlled LLM-evaluation section, and zero TeX warnings, but no arXiv or workshop submission has been made. The LLM comparison table remains explicitly pending until a real API-backed run.
4. **Reduction is measured against the declared redundant set.** That set is 351 files / 85,543 text lines / 32,528 Python lines. It is 18.3% of upstream text and 16.3% of upstream Python. The migrated package tree retains 12.0% of upstream Python, which is a new-repository footprint comparison, not a pure-duplication percentage.
5. **No upstream worktree was modified or deleted.** The three original repositories remain at their previous state; only read-only `.sources` snapshots were created.

## Human action required

- Decide whether to commit the new repository (it is initialized but has zero commits).
- Create the public GitHub repository, push, tag `v1.0.0`, upload the six PyPI distributions, and create the GitHub Release with both PDFs if desired. See `docs/RELEASE_PYPI_CHECKLIST.md`.
- Add paid or additional provider keys to widen the model matrix with `make bench-run ARGS="--models ... --max-cost-usd ... --resume"`; the current table covers two free-tier endpoints only. Enable GitHub Pages from Actions to publish `docs/`.
- Publish the Show HN / Reddit / awesome-list posts in `docs/LAUNCH_KIT.md`.
- Replace the placeholder GitHub URLs in `README.md` and `docs/LAUNCH_KIT.md`.
- Decide whether to submit the technical report and addendum to a workshop or arXiv; the PDFs are compiled locally but no submission has been made.

## Reproduction

```bash
cd /path/to/veristack
make sources      # rebuild .sources from SOURCES.lock
make check        # ruff + mypy + pytest
make demo         # three-stage demo
make bench        # seeded benchmark + tables + figures + paper source
make external     # public-data external validity suite
make paper        # compile the 7-page report and the 3-page external addendum
make reduction    # regenerate archive/MANIFEST.md
make depgraph     # acyclic package dependency check (part of make check)
make gateway-demo   # seeded intercept -> block -> approval loop
make gateway-bench  # local P50/P99 interception overhead
make gateway-verify # audit ledger hash-chain verification
make docker-up      # gateway + console + seeded Postgres
```
