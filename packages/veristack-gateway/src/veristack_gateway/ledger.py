"""Append-only, tamper-evident audit ledger.

Each row carries ``prev_hash`` and ``hash = SHA-256(prev_hash || canonical(row))``,
so deleting, reordering or editing any historical row breaks verification from
that row onward. Writers serialise on an advisory file lock; readers only ever
see whole lines because every append is a single ``write`` + ``fsync``.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from .models import Decision, LedgerKind, PolicyEvent, utcnow

GENESIS_HASH = "0" * 64


class LedgerIntegrityError(RuntimeError):
    """Raised when the chain no longer verifies."""

    def __init__(self, seq: int, detail: str) -> None:
        super().__init__(f"audit ledger broken at seq={seq}: {detail}")
        self.seq = seq
        self.detail = detail


def _canonical(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def row_digest(prev_hash: str, row: dict[str, Any]) -> str:
    import hashlib

    return hashlib.sha256((prev_hash + _canonical(row)).encode("utf-8")).hexdigest()


def _as_dict(event: PolicyEvent) -> dict[str, Any]:
    return event.model_dump(mode="json", exclude={"hash", "prev_hash"})


class AuditLedger:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        self._thread_lock = threading.Lock()
        self._tail: PolicyEvent | None = None

    # -- writing ---------------------------------------------------------

    def append(
        self,
        *,
        kind: LedgerKind,
        request_id: str,
        tool: str,
        decision: Decision,
        payload: dict[str, Any] | None = None,
        recorded_at: datetime | None = None,
    ) -> PolicyEvent:
        stamp = (recorded_at or utcnow()).isoformat()
        with self._thread_lock, self._file_lock():
            previous = self._last_event()
            seq = 1 if previous is None else previous.seq + 1
            prev_hash = previous.hash if previous is not None else GENESIS_HASH
            event = PolicyEvent(
                seq=seq,
                event_id=uuid.uuid4().hex,
                recorded_at=datetime.fromisoformat(stamp),
                kind=kind,
                request_id=request_id,
                tool=tool,
                decision=decision,
                payload=payload or {},
                prev_hash=prev_hash,
                hash="",
            )
            digest = row_digest(prev_hash, _as_dict(event))
            event = event.model_copy(update={"hash": digest})
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(_canonical(event.model_dump(mode="json")) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            self._tail = event
        return event

    def _file_lock(self) -> _Lock:
        return _Lock(self._lock_path)

    # -- reading ---------------------------------------------------------

    def _last_event(self) -> PolicyEvent | None:
        if self._tail is not None:
            return self._tail
        last: PolicyEvent | None = None
        for line in self._iter_lines():
            stripped = line.strip()
            if stripped:
                last = PolicyEvent.model_validate_json(stripped)
        self._tail = last
        return last

    def _iter_lines(self) -> Iterator[str]:
        if not self.path.exists():
            return iter(())
        return self.path.read_text(encoding="utf-8").splitlines().__iter__()

    def read(self, limit: int | None = None) -> list[PolicyEvent]:
        events = [
            PolicyEvent.model_validate_json(line)
            for line in self._iter_lines()
            if line.strip()
        ]
        if limit is not None:
            return events[-limit:]
        return events

    def tail(self, limit: int = 50) -> list[PolicyEvent]:
        return self.read(limit=limit)

    def verify(self) -> tuple[bool, str]:
        prev_hash = GENESIS_HASH
        expected_seq = 1
        for line_number, line in enumerate(self._iter_lines(), start=1):
            if not line.strip():
                continue
            try:
                event = PolicyEvent.model_validate_json(line)
            except ValueError as exc:
                raise LedgerIntegrityError(expected_seq, f"unparsable row {line_number}: {exc}") from exc
            if event.seq != expected_seq:
                raise LedgerIntegrityError(event.seq, f"sequence gap at row {line_number}")
            if event.prev_hash != prev_hash:
                raise LedgerIntegrityError(event.seq, "prev_hash does not match the previous row")
            recomputed = row_digest(prev_hash, _as_dict(event))
            if recomputed != event.hash:
                raise LedgerIntegrityError(event.seq, "hash mismatch")
            prev_hash = event.hash
            expected_seq += 1
        return True, f"{expected_seq - 1} events verified"


class _Lock:
    """Advisory exclusive lock; degrades to a no-op on platforms without fcntl."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: TextIO | None = None

    def __enter__(self) -> _Lock:
        self._handle = self.path.open("a+", encoding="utf-8")
        try:
            import fcntl
        except ImportError:  # pragma: no cover - non-POSIX
            return self
        fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._handle is None:
            return
        try:
            import fcntl
        except ImportError:  # pragma: no cover - non-POSIX
            self._handle.close()
            return
        fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        self._handle.close()
        self._handle = None
