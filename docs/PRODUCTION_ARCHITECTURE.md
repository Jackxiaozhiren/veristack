# Veristack 2.0 — Production Architecture

> This document describes the runtime gateway, the observability surface, the
> production connectors and the benchmark ablation. Every number in the
> "Measured overhead" section comes from an actual run of
> `scripts/bench_gateway.py` on this repository at the stated revision; the raw
> JSON is committed as `docs/gateway_latency.json`.

## 1. What 2.0 changes

1.0 was an offline three-stage stack (detect → analyse → certify) exposed over
CLI/REST/MCP. 2.0 keeps that engine and inserts a **runtime policy gateway**
between an AI agent and the tools:

| Concern | 1.0 | 2.0 |
| --- | --- | --- |
| Guardrail | prompt instructions + human `confirm` flag | declarative policy, enforced in code before the tool runs |
| Write safety | `confirm=true` passed by the agent | `REQUIRE_APPROVAL` pauses in a durable queue; execution needs a human decision |
| Audit | per-run artifacts | append-only hash-chained ledger over every decision |
| Observability | JSON reports | OpenTelemetry spans (GenAI attributes) + local JSONL fallback |
| Data sources | local CSV/Parquet/JSONL/SQLite/DuckDB | + PostgreSQL/MySQL, S3/MinIO/GCS/Azure Parquet prefixes, Iceberg snapshots |
| Benchmark | vanilla vs +Veristack evidence | three-way: vanilla, prompt-only, **code-level gateway** |
| Ops | `make demo` | `docker compose up` → gateway + console + seeded warehouse |

Non-goals that remain non-goals: the gateway does not write SQL, does not store
credentials, and does not turn a refusal into permission.

## 2. Module boundaries and dependency direction

```
L0  core-data (datasentry_core/veristack_data)  core-analysis  core-certify  enterprise-hooks
L1  veristack-gateway        (may import L0 only)
L2  veristack-console        (may import L1 and L0)
L3  unified (veristack)      (may import L0-L2)
```

The tempting shortcut is for the gateway to import `veristack.mcp` and call it
directly. That would create `unified ↔ gateway` and make the proxy impossible to
deploy without the CLI. Instead the gateway defines a `ToolBackend` protocol and
the unified package injects `GovernedBackend`. The dependency graph is checked by

```bash
make depgraph   # scripts/check_dependency_graph.py, also part of `make check`
```

which walks every `packages/*/src/**/*.py` with `ast`, resolves internal
imports to their owning layer, and fails on any upward import or cycle. Current
result: `0 upward imports, 0 cycles` over ~470 internal imports.

```
packages/
  core-data/        detectors, scoring, connectors (csv|parquet|jsonl|xlsx|
                    sqlite|duckdb|postgres|mysql|remote_file|object_store|iceberg)
  core-analysis/    evidence graph, statistical guardrails
  core-certify/     split & weighted conformal gates
  veristack-gateway/policy │ engine │ proxy │ approvals │ ledger │ telemetry │ rpc │ server
  veristack-console/ FastAPI control plane + one static page (no CDN, no build)
  unified/          CLI, stdio MCP, demo, GovernedBackend
```

## 3. Request lifecycle

```
agent ──JSON-RPC──▶ /mcp (http, stateless)  or  stdio
                     │
                     ├─ validate tool + schema + argument size (>64 KiB refused)
                     ├─ resolve rule  (tables.* > tools.* > default)
                     ├─ load gate facts (quality / confounding / certification / ESS)
                     ├─ PolicyEngine.evaluate  ── HARD_BLOCK ──▶ structured refusal
                     │                          └─ REQUIRE_APPROVAL ──▶ pending approval
                     │                          └─ ALLOW_READ ──▶ execute
                     ├─ ledger.append(policy_decision)          [hash chain, fsync]
                     ├─ execute downstream (timeout from the rule)
                     ├─ evidence.put(facts from the real tool output)
                     └─ ledger.append(execution)
```

Mechanics that matter:

* **Stateless HTTP**: each POST carries the full request; no session affinity is
  required, so several gateway replicas can share the SQLite file (or be pointed
  at one writer) behind a load balancer.
* **`_meta.traceparent`** is parsed (W3C format, `00`-version only), used as the
  parent context of the request span, and echoed back in the response `_meta`.
* **Idempotency** = `client:<key>` when the caller supplies `_meta.idempotency_key`,
  otherwise `auto:sha256(tool, table, canonical(arguments))`.
* **Exactly-once execution**: an `executions` row keyed by the idempotency key is
  won with `INSERT OR IGNORE`; followers wait for the finished row and return a
  `REPLAYED` outcome. A per-key in-process lock removes the wait for local
  duplicates.
* **Fail closed**: an unlisted tool, missing gate evidence, stale evidence or an
  unknown connector is a refusal, never a pass-through.

## 4. Policy language

```yaml
version: 1
gates:
  min_quality_score: 70.0
  max_critical: 0
  require_confounder_free: true
  require_certified: true
  min_expected_ess_pct: 10.0
  max_evidence_age_seconds: 3600
approval: {ttl_seconds: 900, approvers_required: 1}
default: {decision: HARD_BLOCK, action: write, gates: []}
tools:
  scan_data_quality:      {decision: ALLOW_READ, action: read,  gates: [], timeout_ms: 120000}
  run_verifiable_analysis: {decision: ALLOW_READ, action: read, gates: [quality]}
  apply_repair:           {decision: REQUIRE_APPROVAL, action: write, gates: [quality]}
  publish_decision:       {decision: REQUIRE_APPROVAL, action: write,
                           gates: [quality, confounding, certification]}
tables:
  "public.billing_*":     {decision: HARD_BLOCK, action: write, gates: [quality],
                           tools: ["apply_repair", "publish_decision"]}
```

Precedence is most-specific-first: `tables.<glob>` → `tools.<name>` (whose
`tables` list may narrow it) → `default`. `ALLOW_READ` cannot be attached to a
write action; the model validator rejects the document at load time.

A refusal always carries `reason_code`, `reason`, `remediation` and the list of
gate checks with their detail strings, e.g.:

```json
{"decision": "HARD_BLOCK", "reason_code": "quality_below_threshold",
 "reason": "data quality is below the policy threshold; recorded quality=67.3",
 "remediation": "Repair the data (propose_safe_repair on a copy) and re-scan …",
 "gates": [{"gate": "quality", "passed": false,
            "detail": "quality score 67.30 < min_quality_score=70.00"}]}
```

Reason codes: `unlisted_tool`, `unlisted_table`, `missing_evidence`,
`stale_evidence`, `quality_below_threshold`, `critical_issues`,
`confounding_detected`, `not_certifiable`, `ess_below_threshold`,
`approval_required`, `approval_expired`, `approval_rejected`,
`already_executed`, `tool_timeout`, `tool_failed`.

## 5. Approval state machine

```
pending ──approve──▶ approved ──claim──▶ executing ──▶ executed
   │                    │                              └▶ failed
   │                    └──(expired TTL)──▶ expired
   └──reject──▶ rejected        (claim is a conditional UPDATE: one winner)
```

* The queue lives in SQLite (`gateway.sqlite3`, WAL, `busy_timeout=15s`).
* `approve` twice is safe: the second call replays the cached tool result and
  never executes again.
* A rejected request stays rejected; approving it later cannot execute it.
* Expired approvals return `BLOCKED` with `approval_expired`.

## 6. Audit ledger

Each row is `seq, event_id, recorded_at, kind, request_id, tool, decision,
payload, prev_hash, hash` where

```
hash = SHA-256(prev_hash || canonical_json(row_without_hash))
```

`kind` ∈ `policy_decision | approval_requested | approval_decided | execution |
error`. Writers take an advisory `flock` and `fsync` every append; readers only
see whole lines. Verification is `make gateway-verify` or:

```bash
uv run veristack gateway verify --project .
```

Deleting, reordering or editing any row raises `LedgerIntegrityError` at the
first broken sequence number (covered by `packages/veristack-gateway/tests`).

## 7. OpenTelemetry

Spans are emitted with the OTel SDK when it is installed, plus a JSONL exporter;
OTLP/HTTP is added when configured. Without the SDK the gateway falls back to
writing the same JSONL records itself, so telemetry can never take the gateway
down.

| Attribute | Meaning |
| --- | --- |
| `veristack.stage` | `ingress` / `policy` / `execute` / `approval` |
| `gen_ai.tool.name` | MCP tool name |
| `veristack.policy.decision` | `ALLOW_READ` / `REQUIRE_APPROVAL` / `HARD_BLOCK` |
| `veristack.policy.reason_code` | machine-readable refusal reason |
| `veristack.ess`, `veristack.upper_bound` | effective sample size, conformal upper bound |
| `veristack.latency_ms` | end-to-end handling time |
| `veristack.request_id`, `veristack.approval_id` | correlation keys |

Point it at any OTLP collector:

```bash
VERISTACK_OTEL_EXPORTER=otlp \
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318/v1/traces \
uv run veristack gateway serve --project . --port 8787
```

* **Jaeger**: `docker run -p 16686:16686 -p 4318:4318 jaegertracing/all-in-one`
* **Arize Phoenix**: `python -m phoenix.server.main serve`, endpoint `http://localhost:6006/v1/traces`
* **Langfuse**: OTLP endpoint `https://cloud.langfuse.com/api/public/otel/v1/traces`
  with `Authorization: Basic <base64(public:secret)>` via the standard
  `OTEL_EXPORTER_OTLP_HEADERS` variable.

Local traces are always available at `<state-dir>/traces/spans.jsonl`.

## 8. Production data sources

Two entry points share one connector layer:

* **Operator CLI** — `veristack scan --source <uri>`; no approval, no ledger.
* **Gateway tool `scan_source`** — the only way an agent can make warehouse
  evidence auditable. It takes a `connection_ref` naming a `VERISTACK_*`
  environment variable (never a literal DSN) or a credential-free `uri`, and its
  output lands in the same evidence store the write gates read. A following
  `publish_decision` addressed by the same `connection_ref + table (+schema)`
  binds to that evidence through the derived key
  `db:<connection_ref>:<schema>.<table>`.

`veristack scan --source` routes through explicitly built connector specs
(never string-sniffed inside the connector):

```bash
# PostgreSQL, read-only
veristack scan --source "postgresql://ro@warehouse:5432/sales" --table orders --schema analytics

# S3 / MinIO / GCS / Azure prefix of Parquet files
veristack scan --source "s3://lake/curated/orders/" --s3-endpoint http://minio:9000

# Iceberg metadata snapshot (native iceberg_scan, or explicit degraded mode)
veristack scan --source "s3://lake/warehouse/orders/metadata/v12.metadata.json"
veristack scan --source ./warehouse/orders/metadata/v12.metadata.json
```

Safety properties:

* Credentials live in process environment or `options` in memory; the DSN is
  redacted in artifacts (`postgresql://user:***@host/db`) and error text is
  scrubbed before it reaches a report.
* Schema/table identifiers and object paths are quoted as SQL string literals or
  double-quoted identifiers; there is no string-concatenated SQL from user input.
* Database reads run inside `ATTACH … (TYPE postgres, READ_ONLY)`; the DuckDB
  executor's read-only guard rejects anything else.
* Iceberg without the native extension degrades to `read_parquet` over the table
  location **and says so** in `warnings()` (append-only snapshots only). It never
  pretends to have applied delete files.
* Offline environments: pre-provision DuckDB extensions; the error text names the
  extension and tells you network is required on first use.
* `connection_ref` must start with `VERISTACK_`; the gateway refuses to read any
  other environment variable, so an agent cannot exfiltrate `OPENAI_API_KEY` by
  naming it. The resolved DSN never appears in the tool result, the ledger or the
  decision record.

Through the gateway (the auditable path):

```bash
curl -s http://127.0.0.1:8787/mcp -H 'content-type: application/json' -d '{
  "jsonrpc": "2.0", "id": 1, "method": "tools/call",
  "params": {"name": "scan_source",
             "arguments": {"connection_ref": "VERISTACK_PG_DSN",
                           "table": "orders_dirty", "schema": "analytics"}}}'
# then publish_decision with the same connection_ref/table/schema -> policy decides
```

## 9. Pipeline integrations

* `integrations/airflow_operator.py` — `VeristackGateOperator`, a task that fails
  the DAG below policy. It imports real Airflow when present and still runs (and
  is tested) in a plain CI image.
* `integrations/dbt_post_hook/run_gate.py` — a sidecar step after `dbt run`.
  It resolves the materialised relation from `target/manifest.json`, then scans
  it; exit codes `0` pass, `3` gate failed, `2` manifest problem, `4` gate could
  not run.
* `integrations/gate_core.py` — the shared, framework-agnostic gate function.

## 10. Benchmark ablation (Veristack-Bench condition 3)

| Condition | Prompt | Tool evidence | Enforcement |
| --- | --- | --- | --- |
| 1 Vanilla | no tools | none | none |
| 2 Prompt-only | same as 3 | yes | instructions only |
| 3 Hard gateway | **identical to 2** | yes | `PolicyEngine` rewrites refused fields in code |

Condition 3 keeps the raw model answer as `proposal` in the trace and records an
`enforcement` block with `decision`, `reason_code`, failing gate, overrides and
the gate facts. Grading runs on the enforced answer, so the difference cannot be
attributed to a different prompt. `make bench-dry` feeds every task a
deliberately reckless proposal and fails if the gateway leaves any auto-approval
in place; it also reports residual dirty/causal claims that the available
evidence cannot contradict instead of hiding them.

Real numbers are only rendered from real API traces (`benchmarks/multimodel_traces.jsonl`);
without them the leaderboard and paper table say `PENDING REAL LLM RUN`.

## 11. Measured overhead

`uv run python scripts/bench_gateway.py --calls 1500 --workers 8` on this
repository (single process, local disk, no-op backend so detector cost is
excluded; durable ledger append with `fsync` + SQLite bookkeeping included):

| Path | P50 | P95 | P99 | Mean |
| --- | ---: | ---: | ---: | ---: |
| backend call alone | 0.0017 ms | 0.0021 ms | 0.0030 ms | 0.0018 ms |
| through gateway (sequential) | 1.6155 ms | 1.9431 ms | 2.4278 ms | 1.6574 ms |
| through gateway (8 concurrent) | 6.6129 ms | 9.2320 ms | 10.7304 ms | 6.7637 ms |

Interpretation: ~1.6 ms of interception per call, of which the dominant cost is
the durable audit append. At 8 concurrent callers the service completes roughly
1,180 calls/s on this machine. The overhead is a deliberate durability trade: a
policy decision that is not durably recorded cannot be audited afterwards. If a
deployment prefers throughput over per-event fsync, group-commit the ledger —
that is a policy decision to make explicitly, not a hidden default.

## 12. Operations

```bash
# full stack: gateway + console + seeded warehouse
docker compose -f deploy/docker/docker-compose.yml up --build
#   console  http://localhost:8788   (click "Run demo scenario")
#   gateway  http://localhost:8787
#   postgres localhost:55432        (analytics.orders, orders_dirty, orders_confounded)

# local, no Docker
uv run veristack gateway serve --project . --policy veristack.policy.yaml --port 8787
uv run veristack console --gateway-url http://127.0.0.1:8787 --port 8788

# one-shot acceptance (no server): seeded scenario through the real proxy
uv run veristack gateway demo --project /tmp/vs-demo --policy veristack.policy.yaml

# audit chain
uv run veristack gateway verify --project .
```

Container health: `GET /healthz` reports ledger verification, pending approvals,
evidence count, tool list and telemetry exporters. The compose file gates the
console on that healthcheck.

### Container smoke recorded on this machine

```
docker compose -f deploy/docker/docker-compose.yml up -d --build
  docker-postgres-1  healthy   docker-gateway-1  healthy   docker-console-1  up

POST /api/demo/run (through the console)
  scan dirty      EXECUTED   quality 67.3
  publish dirty   BLOCKED    quality_below_threshold
  publish clean   PENDING    approval_required  (x2)
  publish confound BLOCKED   confounding_detected
  blocked=2 pending=2 ledger=18 events verified

approve -> EXECUTED | reject -> REJECTED | approve again -> REPLAYED
veristack gateway verify (inside the container) -> 22 events verified

veristack scan --source postgresql://veristack_ro:***@postgres:5432/warehouse
  analytics.orders            93.3  passing
  analytics.orders_dirty      78.6  passing at 70; four HIGH + eight MEDIUM
  analytics.orders_confounded 93.0  passing (confounding is a stage-2 gate, not a score)
  analytics.orders_formula    80.4  passing

scan_source through the gateway (compose demo policy, min_quality 80)
  scan_source(analytics.orders_dirty)  EXECUTED  78.6, path postgresql://veristack_ro:***@…
  publish_decision(same key)           BLOCKED   quality_below_threshold
  scan_source(analytics.orders)        EXECUTED  93.3
  publish_decision(same key)           BLOCKED   missing_evidence (confounding, certification)
  ledger                               verified  6 events; DSN absent from every row
```

The second block is the fail-closed behaviour, not a defect: a remote target only
reaches `REQUIRE_APPROVAL` when *every* gate on its rule is backed by evidence for
that key. Today quality evidence is available remotely (`scan_source`); the
confounder screen and conformal certification are produced for local snapshots, so
a three-gate remote rule stops at `missing_evidence` instead of guessing.

The Postgres numbers are a finding, not a failure: the quality gate is a
threshold the policy owns. Set `min_quality_score: 80` and `orders_dirty` is
refused; the seeded CSV fixtures used by the demo score 67.3 and are refused
under the shipped policy without any tuning.

## 13. Security boundaries and limitations

* The gateway is a **policy** boundary, not a sandbox. It cannot stop a process
  that talks to the warehouse with its own credentials; deployment must route
  agent traffic through it (no direct DSN in the agent environment). For the same
  reason `scan_source` accepts only `VERISTACK_*` aliases: the agent names a
  credential it never sees, and the resolver refuses every other variable.
* Evidence is derived from tool outputs, not from the agent's claims. A write
  with no recorded evidence is refused rather than guessed.
* Gate facts inherit detector quality: if a detector misses dirt, the quality
  gate passes and the gateway cannot invent the contradiction. Condition 3's
  residual claims in `bench-dry` are exactly this limit, reported honestly.
* SQLite is the default queue/ledger store. It is durable and single-writer
  friendly; multi-region deployments should point `ApprovalQueue` at a shared
  database (the schema is intentionally portable) and keep one ledger writer.
* Timeouts are enforced on the proxy side; a timed-out downstream call is
  recorded as failed, but the downstream process may still finish its own work.
* Remote evidence is currently limited to the quality gate: `scan_source` binds
  quality/conformance facts for a `db:` or `object:` key, while `run_verifiable_analysis`
  and `certify_automation_rate` still take local inputs. A remote rule that also
  declares `confounding`/`certification` therefore refuses at `missing_evidence`
  until those evidence types gain remote bindings - a deliberate fail-closed
  boundary, recorded here so it is not mistaken for a passing gate.
