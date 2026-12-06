"""Object-store and Iceberg connectors: real Parquet reads, no network in tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from datasentry_core.connectors.errors import UnsupportedFormatError
from datasentry_core.connectors.object_store import (
    IcebergDataHandle,
    ObjectStoreDataHandle,
    resolve_iceberg_snapshot,
)
from datasentry_core.connectors.spec import DataSourceSpec, DataSourceType
from veristack_data import build_source_spec, redact_source, scan_source


def _parquet(directory: Path, name: str, rows: int = 120) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    table = pa.table(
        {
            "id": list(range(rows)),
            "amount": [round(10 + index * 0.5, 2) for index in range(rows)],
            "region": ["A" if index % 2 else "B" for index in range(rows)],
        }
    )
    path = directory / name
    pq.write_table(table, path)
    return path


def test_source_spec_routing_is_explicit() -> None:
    postgres = build_source_spec(
        "postgresql://user:pw@db:5432/sales", table_name="orders", schema="analytics"
    )
    assert postgres.source_type is DataSourceType.POSTGRESQL
    assert postgres.table_name == "orders"
    assert postgres.options["schema"] == "analytics"
    assert postgres.options["dataset_id"] == "orders"

    s3 = build_source_spec("s3://bucket/prefix/", s3_endpoint="http://minio:9000")
    assert s3.source_type is DataSourceType.OBJECT_STORE
    assert s3.options["s3_endpoint"] == "http://minio:9000"
    assert s3.options["s3_url_style"] == "path"

    iceberg = build_source_spec("s3://bucket/table/metadata/v3.metadata.json")
    assert iceberg.source_type is DataSourceType.ICEBERG

    with pytest.raises(ValueError, match="unsupported --source"):
        build_source_spec("ftp://example.com/data.csv")


def test_credentials_are_redacted() -> None:
    assert redact_source("postgresql://alice:s3cret@db:5432/x") == "postgresql://alice:***@db:5432/x"
    assert redact_source("postgresql://db:5432/x") == "postgresql://db:5432/x"
    assert redact_source("/tmp/data.csv") == "/tmp/data.csv"


def test_local_parquet_directory_scan(tmp_path: Path) -> None:
    data_dir = tmp_path / "warehouse" / "orders"
    _parquet(data_dir, "part-0.parquet", rows=80)
    _parquet(data_dir, "part-1.parquet", rows=90)
    summary = scan_source(data_dir, workspace=tmp_path)
    assert summary.issue_count >= 0
    assert summary.overall > 0.0
    assert summary.dataset_fingerprint
    assert summary.dataset_path == str(data_dir)


def test_object_store_handle_reads_parquet_glob(tmp_path: Path) -> None:
    data_dir = tmp_path / "parts"
    _parquet(data_dir, "a.parquet", rows=50)
    _parquet(data_dir, "b.parquet", rows=70)
    spec = DataSourceSpec(source_type=DataSourceType.OBJECT_STORE, path=str(data_dir))
    handle = ObjectStoreDataHandle(spec)
    try:
        assert handle.schema().column_names == ["id", "amount", "region"]
        assert handle.count_rows() == 120
        assert handle.fingerprint().row_count == 120
        batches = list(handle.read_batches(batch_size=64))
        assert sum(batch.row_count for batch in batches) == 120
    finally:
        handle.close()


def test_unregistered_combinations_are_rejected() -> None:
    from datasentry_core.connectors.registry import default_registry

    registry = default_registry()
    assert registry.get("object_store") is not None
    assert registry.get("iceberg") is not None
    # A local Path must not be claimed by the object-store connector.
    local = DataSourceSpec(source_type=DataSourceType.OBJECT_STORE, path=Path("/tmp/x.parquet"))
    with pytest.raises(UnsupportedFormatError):
        registry.get_for(local)


def _write_iceberg_table(tmp_path: Path) -> dict[str, Any]:
    table_dir = tmp_path / "iceberg" / "orders"
    _parquet(table_dir / "data", "00000.parquet", rows=60)
    _parquet(table_dir / "data", "00001.parquet", rows=40)
    metadata_dir = table_dir / "metadata"
    metadata_dir.mkdir(parents=True, exist_ok=True)
    document = {
        "format-version": 2,
        "table-uuid": "9c1b0d64-0f39-4b0b-8f5e-1a2b3c4d5e6f",
        "location": str(table_dir),
        "current-snapshot-id": 222,
        "snapshots": [
            {
                "snapshot-id": 111,
                "timestamp-ms": 1_700_000_000_000,
                "manifest-list": str(metadata_dir / "snap-111.avro"),
                "summary": {"total-data-files": "1", "total-records": "60"},
            },
            {
                "snapshot-id": 222,
                "timestamp-ms": 1_700_000_100_000,
                "manifest-list": str(metadata_dir / "snap-222.avro"),
                "summary": {"total-data-files": "2", "total-records": "100"},
            },
        ],
    }
    metadata_path = metadata_dir / "v3.metadata.json"
    metadata_path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return {"metadata": metadata_path, "table": table_dir, "document": document}


def test_iceberg_snapshot_resolution_prefers_current_snapshot() -> None:
    document = {
        "location": "s3://bucket/table",
        "current-snapshot-id": 2,
        "snapshots": [
            {"snapshot-id": 1, "timestamp-ms": 10, "summary": {"total-records": "5"}},
            {"snapshot-id": 2, "timestamp-ms": 20, "summary": {"total-records": "9"}},
        ],
    }
    snapshot = resolve_iceberg_snapshot(document)
    assert snapshot.snapshot_id == 2
    assert snapshot.total_records == 9
    assert snapshot.table_location == "s3://bucket/table"

    del document["current-snapshot-id"]
    assert resolve_iceberg_snapshot(document).snapshot_id == 2

    with pytest.raises(ValueError, match="no snapshots"):
        resolve_iceberg_snapshot({"location": "s3://bucket/table", "snapshots": []})
    with pytest.raises(ValueError, match="no table location"):
        resolve_iceberg_snapshot({"snapshots": [{"snapshot-id": 1}]})


def test_iceberg_handle_degrades_to_snapshot_location(tmp_path: Path) -> None:
    layout = _write_iceberg_table(tmp_path)
    spec = DataSourceSpec(
        source_type=DataSourceType.ICEBERG,
        path=str(layout["metadata"]),
        options={"prefer_native_iceberg": False},
    )
    handle = IcebergDataHandle(spec)
    try:
        assert handle.snapshot.snapshot_id == 222
        assert handle.count_rows() == 100
        warnings = handle.warnings()
        assert warnings and "append-only" in warnings[0].message
        assert str(layout["table"]) in warnings[0].value_preview
    finally:
        handle.close()


def test_scan_source_accepts_a_local_iceberg_metadata_file(tmp_path: Path) -> None:
    layout = _write_iceberg_table(tmp_path)
    summary = scan_source(layout["metadata"], workspace=tmp_path)
    assert summary.overall > 0.0
    assert summary.dataset_path.endswith("v3.metadata.json")
