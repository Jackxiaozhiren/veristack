# dbt gate integration

dbt `post-hook`s can only emit SQL, so a real data-quality gate cannot live
inside the hook. The supported pattern is a **sidecar step after `dbt run`** that
uses the dbt manifest to find the exact relation dbt materialised.

```bash
dbt run --select orders
python integrations/dbt_post_hook/run_gate.py \
  --manifest target/manifest.json --model orders \
  --source "$WAREHOUSE_DSN" --min-score 80
# exit 0 = pass, 3 = gate failed, 2 = manifest problem, 4 = gate could not run
```

A CI job or an Airflow task wraps those two commands; the second command fails
the build when quality is below policy.

## Optional: record the gate inside dbt

If you want dbt itself to emit an audit row (for lineage dashboards), add this to
`dbt_project.yml`; it does **not** replace the sidecar gate:

```yaml
models:
  your_project:
    +post-hook:
      - "insert into observability.dq_gate_log (model, run_at, status)
         values ('{{ this.identifier }}', current_timestamp, 'scanned_by_veristack')"
```

## Why not a macro?

A dbt macro executes in the warehouse. The Veristack gate reads the table with
DuckDB, computes deterministic detector evidence and writes a signed artifact,
none of which can happen inside a SQL macro. The manifest-based sidecar keeps
the gate honest: it scans the same relation dbt just wrote, and its failure is a
process exit code the orchestrator already understands.
