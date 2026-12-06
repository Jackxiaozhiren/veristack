"""对象存储 Parquet 与 Iceberg 快照连接器（Veristack 2.0，生产源第三落点）。

两类源共用一条只读路径：

- ``OBJECT_STORE``：``s3://bucket/prefix/``、``s3://bucket/file.parquet``、
  本地目录/通配符。经 DuckDB httpfs + read_parquet 直读，凭据只走进程
  环境变量或 ``options`` 内存态（endpoint/region/url_style），不落库。
- ``ICEBERG``：Iceberg 表元数据文件（``metadata/v3.metadata.json``）。
  优先 ``LOAD iceberg; iceberg_scan(<metadata>)``（正确处理 delete files）；
  扩展不可用时降级为对表 location 的 read_parquet 扫描，并把降级事实写入
  ``warnings()``——绝不假装读到了快照语义。

标识符/路径一律经 SQL 字符串字面量转义；不接受拼接式 SQL 参数。
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, cast

import duckdb
import pyarrow as pa

from datasentry_core.connectors.base import FingerprintMode, FrameBatch, LoadWarning
from datasentry_core.connectors.errors import ConnectorError, DataSourceNotFoundError
from datasentry_core.connectors.file_based import FileDataHandle, _schema_hash
from datasentry_core.connectors.spec import DataSourceSpec, DataSourceType
from datasentry_core.engine import DuckDBExecutor
from datasentry_core.models.enums import Severity
from datasentry_core.models.fingerprint import DatasetFingerprint

_REMOTE_PREFIXES: tuple[str, ...] = ("s3://", "gs://", "az://")
_HTTPFS_HINT = (
    "failed to load duckdb httpfs extension: network access is required on first use "
    "(or the extension must be pre-provisioned offline); original error: {}"
)
_ICEBERG_HINT = (
    "duckdb iceberg extension unavailable; falling back to read_parquet over the table "
    "location (append-only snapshots only). original error: {}"
)


def _sql_string_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _is_remote(uri: str) -> bool:
    return uri.startswith(_REMOTE_PREFIXES)


def redact_uri(text: str, uri: str) -> str:
    """Remove a full object-store URI (which may carry a SAS token) from error text."""
    return text.replace(uri, "<remote-uri>")


@dataclass(frozen=True)
class IcebergSnapshot:
    metadata_path: str
    table_location: str
    snapshot_id: int | None
    timestamp_ms: int | None
    manifest_list: str | None
    total_data_files: int | None
    total_records: int | None


def resolve_iceberg_snapshot(metadata: dict[str, Any], *, metadata_path: str = "") -> IcebergSnapshot:
    """Pick the current snapshot from a parsed Iceberg table metadata document.

    Raises ``ValueError`` when the document has no snapshots: a table that never
    committed has no data to scan, and pretending otherwise would return silent
    empty results.
    """
    snapshots = metadata.get("snapshots") or []
    if not isinstance(snapshots, list) or not snapshots:
        raise ValueError("Iceberg metadata has no snapshots")
    current = metadata.get("current-snapshot-id")
    chosen: dict[str, Any] | None = None
    if isinstance(current, int):
        chosen = next(
            (item for item in snapshots if isinstance(item, dict) and item.get("snapshot-id") == current),
            None,
        )
    if chosen is None:
        dated = [item for item in snapshots if isinstance(item, dict)]
        chosen = max(dated, key=lambda item: int(item.get("timestamp-ms") or 0))
    summary = chosen.get("summary") or {}
    location = str(metadata.get("location") or "")
    if not location:
        raise ValueError("Iceberg metadata has no table location")
    return IcebergSnapshot(
        metadata_path=metadata_path,
        table_location=location,
        snapshot_id=cast(int | None, chosen.get("snapshot-id")),
        timestamp_ms=cast(int | None, chosen.get("timestamp-ms")),
        manifest_list=cast(str | None, chosen.get("manifest-list")),
        total_data_files=_as_int(summary.get("total-data-files")),
        total_records=_as_int(summary.get("total-records")),
    )


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def read_metadata_document(uri: str, *, executor: DuckDBExecutor | None = None) -> dict[str, Any]:
    """Read a JSON metadata document from a local path or an object-store URI."""
    if _is_remote(uri):
        connection = duckdb.connect()
        try:
            connection.execute("LOAD httpfs")
            row = connection.execute("SELECT content FROM read_text(?)", [uri]).fetchone()
        except duckdb.Error as exc:
            raise ConnectorError(redact_uri(str(exc), uri)) from exc
        finally:
            connection.close()
        if row is None:
            raise DataSourceNotFoundError(f"iceberg metadata not found: {uri}")
        payload = json.loads(str(row[0]))
    else:
        path = Path(uri.removeprefix("file://")).expanduser()
        if not path.is_file():
            raise DataSourceNotFoundError(f"iceberg metadata not found: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"iceberg metadata root is not an object: {uri}")
    return payload


class _ObjectStoreHandle(FileDataHandle):
    """Shared fingerprinting for handles that have no local file bytes."""

    requires_path: ClassVar[bool] = False

    def content_fingerprint(self) -> str:
        digest = hashlib.sha256()
        digest.update(self.stats_fingerprint().encode("utf-8"))
        head = self._executor.execute("SELECT * FROM data LIMIT 1000")
        digest.update(str(head.to_pylist()).encode("utf-8"))
        return digest.hexdigest()

    def fingerprint(self, mode: FingerprintMode = "full") -> DatasetFingerprint:
        self._check_open()
        signature = [(col.name, col.physical_type) for col in self.schema().columns]
        row_count = self.count_rows()
        return DatasetFingerprint(
            dataset_id=str(self._spec.options.get("dataset_id", "")),
            fingerprint_type=mode,
            file_sha256=None,
            schema_hash=_schema_hash(signature),
            row_count=row_count,
            column_count=len(signature),
            column_signature=signature,
            content_sample_hash=self.content_fingerprint() if mode != "metadata_only" else None,
        )

    def _stream(self, batch_size: int) -> Iterator[FrameBatch]:
        self._check_open()
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self._ensure_view()
        row_offset = 0
        for idx, batch in enumerate(self._executor.execute_stream("SELECT * FROM data", batch_size)):
            table = pa.Table.from_batches([batch])
            yield FrameBatch(
                source=self._spec,
                table=table,
                batch_index=idx,
                row_offset=row_offset,
            )
            row_offset += table.num_rows

    def read_batches(self, batch_size: int = 65536) -> Iterator[FrameBatch]:
        return self._stream(batch_size)


def _configure_s3(executor: DuckDBExecutor, options: dict[str, Any]) -> None:
    """MinIO/AWS session options; credentials stay in the process environment."""
    endpoint = options.get("s3_endpoint") or os.environ.get("AWS_ENDPOINT_URL_S3") or os.environ.get(
        "AWS_ENDPOINT_URL"
    )
    if not endpoint:
        return
    statements = [
        f"SET s3_endpoint = {_sql_string_literal(str(endpoint))}",
        "SET s3_region = "
        + _sql_string_literal(str(options.get("s3_region") or os.environ.get("AWS_REGION") or "us-east-1")),
        f"SET s3_url_style = {_sql_string_literal(str(options.get('s3_url_style') or 'path'))}",
        f"SET s3_use_ssl = {_sql_string_literal(str(options.get('s3_use_ssl', 'false')).lower())}",
    ]
    for statement in statements:
        executor.execute_setup(statement)


def _glob_for(path: str) -> str:
    """Turn a prefix into a Parquet glob; leave explicit globs and files untouched."""
    if "*" in path or "?" in path:
        return path
    if path.endswith(".parquet") or path.endswith(".pq"):
        return path
    return path.rstrip("/") + "/**/*.parquet"


class ObjectStoreDataHandle(_ObjectStoreHandle):
    """Parquet over S3/MinIO/GCS/Azure or a local directory."""

    def __init__(self, spec: DataSourceSpec) -> None:
        super().__init__(spec)
        if not isinstance(spec.path, str) or not spec.path:
            raise DataSourceNotFoundError("object store connector requires a string path or URI")
        self._pattern = _glob_for(spec.path)
        assert isinstance(self._executor, DuckDBExecutor)
        self._warnings = []

    def _ensure_view(self) -> None:
        if self._view_ready:
            return
        remote = _is_remote(self._pattern)
        if remote:
            try:
                self._executor.execute_setup("LOAD httpfs")
            except duckdb.Error as exc:
                raise ConnectorError(_HTTPFS_HINT.format(redact_uri(str(exc), self._pattern))) from exc
            _configure_s3(cast(DuckDBExecutor, self._executor), self._spec.options)
        try:
            self._executor.execute_setup(
                "CREATE OR REPLACE VIEW data AS SELECT * FROM read_parquet("
                f"{_sql_string_literal(self._pattern)})"
            )
        except duckdb.Error as exc:
            raise ConnectorError(redact_uri(str(exc), self._pattern)) from exc
        self._view_ready = True


class IcebergDataHandle(_ObjectStoreHandle):
    """Iceberg table metadata snapshot, with an explicit degraded mode."""

    def __init__(self, spec: DataSourceSpec) -> None:
        super().__init__(spec)
        if not isinstance(spec.path, str) or not spec.path:
            raise DataSourceNotFoundError("iceberg connector requires a metadata path or URI")
        self._metadata_uri = spec.path
        self._snapshot: IcebergSnapshot | None = None
        self._degraded = False
        self._warnings: list[LoadWarning] = []

    @property
    def snapshot(self) -> IcebergSnapshot:
        if self._snapshot is None:
            document = read_metadata_document(self._metadata_uri)
            self._snapshot = resolve_iceberg_snapshot(document, metadata_path=self._metadata_uri)
        return self._snapshot

    def _ensure_view(self) -> None:
        if self._view_ready:
            return
        assert isinstance(self._executor, DuckDBExecutor)
        if _is_remote(self._metadata_uri):
            try:
                self._executor.execute_setup("LOAD httpfs")
            except duckdb.Error as exc:
                raise ConnectorError(
                    _HTTPFS_HINT.format(redact_uri(str(exc), self._metadata_uri))
                ) from exc
            _configure_s3(self._executor, self._spec.options)
        prefer_native = bool(self._spec.options.get("prefer_native_iceberg", True))
        if prefer_native:
            try:
                self._executor.execute_setup("LOAD iceberg")
                self._executor.execute_setup(
                    "CREATE OR REPLACE VIEW data AS SELECT * FROM iceberg_scan("
                    f"{_sql_string_literal(self._metadata_uri)})"
                )
            except duckdb.Error as exc:
                self._degraded_view(_ICEBERG_HINT.format(redact_uri(str(exc), self._metadata_uri)))
        else:
            self._degraded_view(
                "native iceberg scan disabled by prefer_native_iceberg=false; "
                "falling back to an append-only read_parquet scan of the table location"
            )
        self._view_ready = True

    def _degraded_view(self, message: str) -> None:
        """Append-only fallback: scan the table location, and say so in warnings()."""
        self._degraded = True
        pattern = _glob_for(self.snapshot.table_location)
        self._warnings.append(
            LoadWarning(
                row=0,
                column="*",
                message=message,
                severity=Severity.MEDIUM,
                value_preview=pattern[:120],
            )
        )
        self._executor.execute_setup(
            "CREATE OR REPLACE VIEW data AS SELECT * FROM read_parquet("
            f"{_sql_string_literal(pattern)})"
        )

    def warnings(self) -> list[LoadWarning]:
        self._check_open()
        self._ensure_view()
        return list(self._warnings)


class ParquetObjectStoreConnector:
    """Parquet over local directories or object stores (S3/MinIO/GCS/Azure)."""

    connector_id = "object_store"
    display_name = "Parquet object store"

    def supports(self, source: DataSourceSpec) -> bool:
        return source.source_type is DataSourceType.OBJECT_STORE and isinstance(source.path, str)

    def open(self, source: DataSourceSpec) -> ObjectStoreDataHandle:
        return ObjectStoreDataHandle(source)

    def close(self) -> None:
        # Stateless connector: open() hands off a self-contained data handle.
        pass


class IcebergConnector:
    """Iceberg metadata snapshot over local files or object stores."""

    connector_id = "iceberg"
    display_name = "Iceberg snapshot"

    def supports(self, source: DataSourceSpec) -> bool:
        return source.source_type is DataSourceType.ICEBERG and isinstance(source.path, str)

    def open(self, source: DataSourceSpec) -> IcebergDataHandle:
        return IcebergDataHandle(source)

    def close(self) -> None:
        # Stateless connector: open() hands off a self-contained data handle.
        pass


__all__ = [
    "IcebergConnector",
    "IcebergDataHandle",
    "IcebergSnapshot",
    "ObjectStoreDataHandle",
    "ParquetObjectStoreConnector",
    "read_metadata_document",
    "resolve_iceberg_snapshot",
]
