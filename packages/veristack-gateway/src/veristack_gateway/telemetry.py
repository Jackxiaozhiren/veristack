"""OpenTelemetry-native tracing with a zero-collector fallback.

Every request emits at least one JSONL span record under
``<state>/traces/spans.jsonl``; when the OTel SDK is installed the same span is
also exported through ``SimpleSpanProcessor`` and, if configured, OTLP/HTTP for
Langfuse, Arize Phoenix or Jaeger. If neither the SDK nor a collector exists the
gateway keeps working and keeps writing the JSONL file - observability never
becomes an availability risk.

Span attributes follow the GenAI conventions where they exist
(``gen_ai.tool.name``) and use the ``veristack.*`` namespace otherwise.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")


@dataclass(frozen=True)
class TraceParent:
    """W3C ``traceparent`` header value."""

    version: str
    trace_id: str
    span_id: str
    flags: str

    @classmethod
    def parse(cls, raw: str | None) -> TraceParent | None:
        if not raw:
            return None
        parts = raw.strip().lower().split("-")
        if len(parts) != 4:
            return None
        version, trace_id, span_id, flags = parts
        if version != "00" or not _TRACE_ID_RE.match(trace_id) or not _SPAN_ID_RE.match(span_id):
            return None
        if trace_id == "0" * 32 or span_id == "0" * 16:
            return None
        if len(flags) != 2:
            return None
        return cls(version=version, trace_id=trace_id, span_id=span_id, flags=flags)

    def format(self) -> str:
        return f"{self.version}-{self.trace_id}-{self.span_id}-{self.flags}"

    def child(self, span_id: str | None = None) -> TraceParent:
        return TraceParent(self.version, self.trace_id, span_id or uuid.uuid4().hex[:16], self.flags)


def _new_traceparent() -> TraceParent:
    return TraceParent("00", uuid.uuid4().hex, uuid.uuid4().hex[:16], "01")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class SpanHandle:
    """Mutable handle for attributes that only become known at the end of a call."""

    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    _inner: Any = None

    def set(self, **attributes: Any) -> None:
        for key, value in attributes.items():
            if value is None:
                continue
            self.attributes[key] = value
            inner = self._inner
            if inner is not None:
                inner.set_attribute(key, value)

    def record_error(self, message: str) -> None:
        self.set(**{"veristack.error": message[:400]})
        inner = self._inner
        if inner is not None:
            inner.record_exception(RuntimeError(message))

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-01"


class Telemetry:
    def __init__(
        self,
        *,
        jsonl_path: str | Path | None = None,
        exporter: str = "jsonl",
        service_name: str = "veristack-gateway",
        otlp_endpoint: str | None = None,
    ) -> None:
        self.jsonl_path = Path(jsonl_path).expanduser() if jsonl_path else None
        self.exporter = exporter
        self.service_name = service_name
        self.otlp_endpoint = otlp_endpoint
        self.sdk_enabled = False
        self.otlp_enabled = False
        self._tracer: Any = None
        self._trace: Any = None
        if self.jsonl_path is not None:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        self._setup()

    def _setup(self) -> None:
        try:
            from opentelemetry import trace
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        except ImportError:
            return
        provider = TracerProvider(resource=Resource.create({"service.name": self.service_name}))
        if self.jsonl_path is not None:
            exporter_cls = _jsonl_exporter_class()
            if exporter_cls is not None:
                provider.add_span_processor(
                    SimpleSpanProcessor(exporter_cls(str(self.jsonl_path)))
                )
        if self.exporter == "otlp" and self.otlp_endpoint:
            try:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                    OTLPSpanExporter,
                )
            except ImportError:
                pass
            else:
                provider.add_span_processor(
                    SimpleSpanProcessor(OTLPSpanExporter(endpoint=self.otlp_endpoint))
                )
                self.otlp_enabled = True
        self._trace = trace
        self._tracer = provider.get_tracer("veristack.gateway")
        self.sdk_enabled = True

    @contextmanager
    def span(
        self,
        name: str,
        *,
        traceparent: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> Iterator[SpanHandle]:
        parent = TraceParent.parse(traceparent)
        base = parent or _new_traceparent()
        span_id = uuid.uuid4().hex[:16]
        handle = SpanHandle(
            trace_id=base.trace_id,
            span_id=span_id,
            parent_span_id=base.span_id,
            attributes=dict(attributes or {}),
        )
        started = time.perf_counter()
        started_at = _now_iso()
        inner: Any = None
        context_manager: Any = None
        if self.sdk_enabled and self._tracer is not None:
            context_manager = self._start_sdk_span(name, base, span_id, handle)
            inner = context_manager.__enter__()
            handle._inner = inner
        try:
            yield handle
        finally:
            duration_ms = round(1000.0 * (time.perf_counter() - started), 3)
            handle.attributes.setdefault("veristack.latency_ms", duration_ms)
            if context_manager is not None:
                with suppress(Exception):  # exporter failure must not fail the call
                    context_manager.__exit__(None, None, None)
            elif self.jsonl_path is not None:
                self._write_record(name, handle, started_at, duration_ms)

    def _start_sdk_span(
        self, name: str, base: TraceParent, span_id: str, handle: SpanHandle
    ) -> Any:
        from opentelemetry.trace import (
            NonRecordingSpan,
            SpanContext,
            TraceFlags,
            set_span_in_context,
        )

        span_context = SpanContext(
            trace_id=int(base.trace_id, 16),
            span_id=int(base.span_id, 16),
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
        parent_context = set_span_in_context(NonRecordingSpan(span_context))
        return self._tracer.start_as_current_span(
            name,
            context=parent_context,
            attributes={"veristack.trace_id": base.trace_id, **handle.attributes},
        )

    def _write_record(self, name: str, handle: SpanHandle, started_at: str, duration_ms: float) -> None:
        assert self.jsonl_path is not None
        record = {
            "resource": {"service.name": self.service_name},
            "name": name,
            "trace_id": handle.trace_id,
            "span_id": handle.span_id,
            "parent_span_id": handle.parent_span_id,
            "start_time": started_at,
            "end_time": _now_iso(),
            "duration_ms": duration_ms,
            "attributes": handle.attributes,
        }
        with self.jsonl_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            file.flush()
            os.fsync(file.fileno())

    @property
    def enabled(self) -> bool:
        return self.sdk_enabled or self.jsonl_path is not None

    def read_spans(self, limit: int | None = None) -> list[dict[str, Any]]:
        if self.jsonl_path is None or not self.jsonl_path.exists():
            return []
        rows = [
            json.loads(line)
            for line in self.jsonl_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return rows[-limit:] if limit is not None else rows


_JSONL_EXPORTER: type[Any] | None = None


def _jsonl_exporter_class() -> type[Any] | None:
    """Build the SpanExporter subclass lazily so import errors stay contained."""
    global _JSONL_EXPORTER
    if _JSONL_EXPORTER is not None:
        return _JSONL_EXPORTER
    try:
        from opentelemetry.sdk.trace import ReadableSpan
        from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
    except ImportError:
        return None

    class JsonlSpanExporter(SpanExporter):
        def __init__(self, path: str) -> None:
            self.path = Path(path)
            self.path.parent.mkdir(parents=True, exist_ok=True)

        def export(self, spans: Sequence[ReadableSpan]) -> Any:
            with self.path.open("a", encoding="utf-8") as file:
                for span in spans:
                    context = span.get_span_context()
                    if context is None:
                        continue
                    parent = span.parent
                    record = {
                        "resource": dict(span.resource.attributes),
                        "name": span.name,
                        "trace_id": format(context.trace_id, "032x"),
                        "span_id": format(context.span_id, "016x"),
                        "parent_span_id": (
                            format(parent.span_id, "016x") if parent is not None else None
                        ),
                        "start_time": span.start_time,
                        "end_time": span.end_time,
                        "duration_ms": round(
                            ((span.end_time or 0) - (span.start_time or 0)) / 1_000_000.0, 3
                        ),
                        "status": span.status.status_code.name,
                        "attributes": dict(span.attributes or {}),
                    }
                    file.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                file.flush()
                os.fsync(file.fileno())
            return SpanExportResult.SUCCESS

        def shutdown(self) -> None:
            return None

    _JSONL_EXPORTER = JsonlSpanExporter
    return _JSONL_EXPORTER


def build_telemetry(
    *,
    state_dir: str | Path | None,
    exporter: str | None = None,
    otlp_endpoint: str | None = None,
) -> Telemetry:
    chosen = exporter or os.environ.get("VERISTACK_OTEL_EXPORTER", "jsonl")
    endpoint = otlp_endpoint or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    jsonl_path = Path(state_dir) / "traces" / "spans.jsonl" if state_dir is not None else None
    return Telemetry(
        jsonl_path=jsonl_path,
        exporter=chosen,
        otlp_endpoint=endpoint,
    )
