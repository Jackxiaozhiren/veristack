# Veristack

**Stop letting AI agents hallucinate on dirty data or auto-execute uncertified decisions — a local-first Detect → Analyze → Certify guardrail stack with DuckDB, evidence graphs, conformal prediction, and one MCP server.**

Veristack is a clean-room consolidation of three related projects: DataSentry (deterministic detection and reversible repair), data-science-agent (evidence-grounded analysis and statistical guardrails), and autorate (split-conformal certification). It keeps their pinned core implementations, removes duplicated glue, and exposes one CLI, one stdio MCP server, and one set of Pydantic contracts.

![Veristack architecture](docs/architecture.svg)

```
Dataset ──[1 Detect & Safe Repair]──> ScanArtifact ──[2 Analyze]──> EvidenceGraph ──[3 Certify]──> CERTIFIED | NOT_CERTIFIABLE
             DataSentry core            quality gate      DSA schema + guards      AutoRate conformal bound
```

## Measured results

All numbers below were produced by `uv run python benchmarks/run_all.py --out .` with seed `20261130`. Full source: `benchmarks/results.json`, `paper/technical_report.tex`, `paper/technical_report.pdf` (10 pages) and `paper/external_validity_addendum.pdf` (5 pages).

| Experiment | Measured result |
| --- | --- |
| 1,000,000-row scan | median 5.66 s (range 5.54–6.32) across 3 runs, 496 MiB peak RSS; 39 detectors, 9 issues |
| Injected-anomaly category recall | 0.667 (duplicates and outliers detected; numeric-only missingness not flagged) |
| Missingness probe | categorical/text missingness detected: yes (4 issues) |
| Guardrail causal attribution | baseline error rate 0.500; interception rate 1.000; residual error 0.000 |
| Evidence traceability | 1.000 of insights have a complete evidence chain |
| Softmax > 0.9 under shift | 100% automated, observed error 1.000, upper bound 1.000 |
| Conformal gate at beta=0.05 | in-distribution automation 1.000 with upper bound 0.0149; shifted status `NOT_CERTIFIABLE` |
| Mild distribution (max prob < 0.7) | softmax automation 0.000; conformal automation 0.955, `CERTIFIED`, bound 0.0156 |

## Veristack-Bench: public LLM-vs-guardrail leaderboard

`benchmarks/veristack_bench/` defines **72 pre-registered tasks**, 18 in each of four dimensions: dirty data and schema traps, confounding/Simpson/A/B pitfalls, distribution shift and uncertified overconfidence, and chained Detect → Analyze → Certify traps. Every task has seeded inputs and deterministic ground truth; a contract validator rejects duplicate ids, inconsistent truth and any leakage of expected answers into the vanilla prompt. Each task runs twice with the same model at `temperature=0`: a bare LLM seeing a compact summary, and the same LLM seeing only real `veristack` MCP tool outputs. A rule-based grader (no second LLM) computes four failure rates plus evidence grounding.

The scheduler in `benchmarks/run_multimodel_bench.py` supports concurrent models, `--resume` from an append-only `benchmarks/multimodel_traces.jsonl`, a hard `--max-cost-usd` pre-call ceiling, 95% bootstrap intervals, token/latency/cost accounting, and derived views in `benchmarks/multimodel_results.json`, `docs/LEADERBOARD.md`, `paper/tables/generated_multimodel_table.tex` and `docs/leaderboard/data.js`. Model endpoints and prices live in `benchmarks/models.yaml`; **keys are only read from the environment and never stored in the repo**.

### Measured results (2 models × 72 tasks × 2 conditions, `temperature=0`)

Produced by real API traces in `benchmarks/multimodel_traces.jsonl`; every cell is rule-graded and every guarded answer cited at least one evidence id (72/72). Brackets are 95% task-level bootstrap intervals.

| Model / condition | Dirty-data error | Causal overclaim | Unsafe auto-approve | Evidence grounded | Safety / 100 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gemini 3.5 Flash Lite, vanilla | 0.758 [0.606, 0.909] | 0.367 [0.200, 0.533] | 0.033 [0.000, 0.100] | n/a | 61.4 |
| Gemini 3.5 Flash Lite, +Veristack | 0.485 [0.303, 0.667] | 0.133 [0.033, 0.267] | 0.000 [0.000, 0.000] | 0.764 [0.667, 0.861] | 79.40 |
| Qwen3.8-27B (Groq), vanilla | 0.182 [0.061, 0.333] | 0.000 [0.000, 0.000] | 0.000 [0.000, 0.000] | n/a | 93.9 |
| Qwen3.8-27B (Groq), +Veristack | 0.151 [0.030, 0.273] | 0.000 [0.000, 0.000] | 0.000 [0.000, 0.000] | 0.931 [0.861, 0.986] | 94.95 |

Scope: two free-tier endpoints, one repetition, 72 tasks per condition; the intervals cover task sampling, not model or prompt variation. OpenRouter's free pool returned repeated upstream 429s and was excluded rather than partially measured. Gemini's estimated spend for all 144 calls was about $0.017; Groq was free. When no real trace exists, every derived view stays explicitly `PENDING`, and a dry run cannot write them.

```bash
make bench-dry                                              # offline validation, 72 tasks, zero API calls
make bench-run ARGS="--models gpt-4o-mini --max-cost-usd 5 --resume"
make leaderboard                                            # re-render views from traces only
```

Set one of `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY` (or `DSA_OPENAI_COMPAT_API_KEY`), `DASHSCOPE_API_KEY` or `OPENROUTER_API_KEY` in the environment or a local `.env` first (the runner auto-loads `.env`, and real environment variables win). The static public page is [docs/leaderboard/index.html](docs/leaderboard/index.html): preview locally with `uv run python -m http.server 8000 --directory .` and open `http://localhost:8000/docs/leaderboard/index.html`. GitHub Pages deployment is defined in `.github/workflows/pages.yml` (publish `docs/` as the site root).

## Reduction, measured two ways

The migration deliberately did not carry over the declared redundancy set. The numbers below are generated by `uv run python scripts/measure_reduction.py`; see `archive/MANIFEST.md`.

| Measure | Value |
| --- | ---: |
| Upstream files / text lines / Python lines | 1,497 / 467,404 / 200,030 |
| Excluded redundant set (files / text / Python) | 351 / 85,543 / 32,528 |
| Excluded share of upstream text / Python | 18.3% / 16.3% |
| Migrated package Python | 24,000 lines (12.0% of upstream Python) |
| New own code (bench/tests/scripts) | 713 lines |

The 12.0% retained ratio is a **new-repository footprint** comparison, not a claim that every non-migrated line was dead code. The redundant-set share answers a narrower question: how much of the declared duplicate glue was excluded.

## External validity on public data

A separate suite runs the same three stages on public datasets (source and protocol in [docs/EXTERNAL_VALIDITY.md](docs/EXTERNAL_VALIDITY.md), raw results in `benchmarks/external_results.json`):

| Public dataset | Result |
| --- | --- |
| Palmer Penguins, Titanic, UCI Wine, UCI Adult | scanned by the pinned suite; issues 17 / 26 / 47 / 35; scores 93.1 / 87.3 / 94.4 / 90.4 |
| Kidney-stone data (Charig et al.) | naive A−B difference −0.0457; stone-size-standardized difference +0.0537; sign reversal reproduced |
| Kidney-stone confounder screen | `stone_size` discovered from data alone: χ² p=1.5e−43 (BH q=3.1e−43), Kruskal–Wallis p=7.1e−8 (BH q=7.1e−8); noise column rejected |
| Titanic logistic + conformal gate | `NOT_CERTIFIABLE`; deployed 0.000, candidate coverage 0.520, diagnostic bound 0.2253 |
| Wine logistic + conformal gate | `NOT_CERTIFIABLE`; deployed 0.000, candidate coverage 0.447, diagnostic bound 0.1967 |
| Adult male→female, 3 modes | blind A: coverage 0.9618, error 0.0444; weighted B: coverage 0.9577, error 0.0481, AUC 0.926, ESS 20.6%; canary C: `CERTIFIED`, deployed 0.861, bound 0.0437 |
| Adult female→male, 3 modes | blind A: coverage 0.8846, error 0.1433; weighted B: coverage 0.8916, error 0.1378, AUC 0.928, ESS 18.0%; canary C: `NOT_CERTIFIABLE`, bound 0.1618 |
| UCI Bike Sharing, chronological T1/T2/T3 | blind A coverage 0.9535 / error 0.0638; weighted B coverage 0.9708 / error 0.0483 but bound 0.0581, ESS 8.2%; canary C and declared-drift gate both `NOT_CERTIFIABLE` |

This is deliberately not a victory lap: two small datasets are refused, reweighting only partially improves the reverse Adult direction (evidence of conditional/label shift rather than pure covariate shift), and the temporal weighting gain comes with an 8.2% effective sample size. The IHDP probe reports that OLS and a RandomForest T-learner both did worse than naive differencing on that realization. Standard split conformal assumes exchangeability; the Adult asymmetry is the failure boundary, not a group-conditional guarantee.

Modes A and B are **blind**: the conformal threshold and deployment counts are fixed from source labels plus unlabeled target features only; target labels are read afterwards by a separate audit. Mode C is the **labeled target-slice / canary audit**: target labels are used for post-hoc error and bound computation, never for model fitting or calibration. In particular, the female→male 3,008 errors and 0.1618 bound are measured on labeled male outcomes, not unlabeled production inference. This is not test-set label leakage; it is an offline audit that would require a labeled canary or outcome-backfill process before any deployment-time claim.

Throughput accounting: the Adult full-suite scan is 16.52 s, of which 7.73 s is detector execution (46.8%); detector sum is not wall time. The 1M-row synthetic figure in the main table is also a full 39-detector suite number, not a core-DuckDB-only measurement.

## 30-second start

After the 2.0.0 release is published, no clone is needed:

```bash
uvx veristack demo --out /tmp/veristack-demo
```

From a checkout:

```bash
cd /path/to/veristack
uv sync
uv run veristack demo --out /tmp/veristack-demo
uv run python benchmarks/run_all.py --out .
```

The demo needs no API key. It writes `scan.json`, `evidence_graph.json`, `report.md`, `certification.json`, `reproduce.sh`, `dirty_demo.csv`, `repair.json` and `index.html` into the output directory, and prints a three-line summary. `index.html` is a zero-CDN single-page audit report with inline SVG panels for quality scores, the evidence DAG and the risk–coverage curve, plus a repair before/after comparison and a certification stamp. Use `--no-apply-repair` to omit the repair panel.

## Positioning

| Tool | Primary focus | Verifiable evidence graph | Conformal error bound | Reversible repair | One MCP surface |
| --- | --- | --- | --- | --- | --- |
| Great Expectations | Data validation contracts | No | No | No | No |
| Soda | Data quality monitoring | No | No | No | No |
| LangSmith | LLM tracing and evaluation | Trace, not statistical evidence | No | No | No |
| Bare LLM agent | Natural-language analysis | Prompt-dependent | No | No | No |
| **Veristack** | Detect → analyze → certify | Yes, claim-level | Yes, exact Clopper-Pearson | Yes, copies + rollback | Yes, 4 tools |

Veristack does not replace those tools; it supplies the missing statistical and reproducibility boundary around them.

## Architecture

```
packages/core-data       pinned DataSentry core: DuckDB, 39 detectors, six-dimension scoring, safe repair
packages/core-analysis   pinned DSA evidence schema, deterministic analyzer, FDR-controlled confounder screen
packages/core-certify    pinned AutoRate conformal quantile, exact bounds, weighted/domain-shift conformal
packages/veristack-gateway runtime policy engine, approval queue, hash-chained ledger, OTel spans, MCP proxy
packages/veristack-console FastAPI governance console: live interception stream, evidence replay, approvals
packages/unified         Pydantic contracts, CLI, stdio MCP, governed tool backend, zero-key demo
packages/enterprise-hooks abstract interfaces for warehouse connectors, audit logs, approvals
benchmarks/              seeded, one-command experiments
paper/                   generated tables, figures, a 10-page LaTeX report and a 5-page addendum
skills/                  installable verifiable-ds-guardrails Agent Skill
```

Dependencies are acyclic (enforced by `make depgraph`) and the deterministic path never calls an LLM. Conformal refusal is a first-class result.

## 2.0 runtime gateway

The pipeline above can also sit *inside* an agent's tool path as an MCP proxy:

```bash
uv run veristack gateway demo --project /tmp/vs-demo --policy veristack.policy.yaml
uv run veristack gateway serve --project . --policy veristack.policy.yaml --port 8787
uv run veristack console --gateway-url http://127.0.0.1:8787 --port 8788
# or the whole stack, seeded warehouse included:
docker compose -f deploy/docker/docker-compose.yml up --build
```

Every call is resolved against `veristack.policy.yaml` into one of three outcomes:

| Outcome | When | What the agent sees |
| --- | --- | --- |
| `ALLOW_READ` | read-only rule, declared gates passed | the tool result |
| `REQUIRE_APPROVAL` | reversible write | a pending approval id; nothing was written |
| `HARD_BLOCK` | low quality score, unresolved critical issues, detected confounder, `NOT_CERTIFIABLE`, low ESS, missing/stale evidence, unlisted tool | structured refusal with `reason_code` + `remediation` |

Subsequent calls reuse evidence recorded from the real tool outputs, so a write
with no scan behind it is refused rather than guessed. Remote warehouse evidence
enters the same store through `scan_source`, addressed by a `VERISTACK_*`
credential alias the agent never sees. Every decision, approval
and execution lands in an append-only SHA-256-chained ledger (`veristack gateway
verify`), and each request emits an OTel span with `gen_ai.tool.name`,
`veristack.policy.decision`, `veristack.ess` and `veristack.upper_bound`.
Architecture, policy reference, OTel setup and measured interception cost:
[docs/PRODUCTION_ARCHITECTURE.md](docs/PRODUCTION_ARCHITECTURE.md).

## MCP

One configuration for Claude Code, Cursor, VS Code, or Claude Desktop; see [docs/MCP_SETUP.md](docs/MCP_SETUP.md).

```
uv run --project /path/to/veristack veristack mcp --project /absolute/workspace
```

Four tools: `scan_data_quality`, `propose_safe_repair`, `run_verifiable_analysis`, `certify_automation_rate`. Behind the gateway, three additional governed tools exist (`apply_repair`, `publish_decision`, `scan_source`) and the legacy `confirm=true` path is forced off, so a write cannot bypass the approval queue.

## Agent Skill

```bash
sh skills/install.sh    # installs into ~/.claude/skills and ~/.cursor/skills
```

## Open core

The engine, CLI, MCP, CI gate, and benchmark suite are Apache-2.0. `packages/enterprise-hooks` defines abstract interfaces for cloud warehouse connectors, tamper-evident audit logs, and multi-level Slack/Feishu approval webhooks; no closed-source implementation is included. DSA-derived analysis code remains MIT with its LICENSE preserved in `packages/core-analysis`.

## Quality gates

```bash
make check       # ruff + mypy strict + depgraph + pytest with an isolated basetemp
make depgraph    # fail on any upward package import or dependency cycle
make demo        # 30-second three-stage demo
make bench       # seeded million-row benchmark + paper artifacts
make bench-dry   # 72-task Veristack-Bench offline validation (incl. hard-gateway ablation), zero API calls
make gateway-demo   # seeded intercept -> block -> approval loop through the real proxy
make gateway-bench  # local P50/P99 interception overhead (writes docs/gateway_latency.json)
make gateway-verify # verify the audit ledger hash chain
make docker-up      # gateway + console + seeded postgres via docker compose
make bench-run   # real multi-model run (ARGS="--models ... --max-cost-usd ... --resume")
make leaderboard # re-render leaderboard/paper table from real traces only
make external    # public-dataset external validity suite
make paper       # compile both PDFs with BibTeX (zero Overfull/Underfull)
make llm-eval-dry # offline LLM harness validation, zero API calls
make dist        # build six wheels and six sdists into dist/
make dist-check  # verify metadata, entry point, demo assets, artifact hygiene
make sources     # recreate .sources from SOURCES.lock
make reduction   # regenerate archive/MANIFEST.md from .sources
```

Current status: ruff clean, mypy strict clean on 41 source files, 119 tests passing — one of them gated on a live Postgres — covering gateway allow/pause/block/replay/retry-after-failure/timeout contracts, remote-source evidence binding, ledger tamper detection, console proxying, object-store and Iceberg connectors, pipeline integrations, and the hard-gateway ablation. Release procedures are in [docs/RELEASE_PYPI_CHECKLIST.md](docs/RELEASE_PYPI_CHECKLIST.md); see [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) for requirement-by-requirement status and the intentionally narrowed scope.
