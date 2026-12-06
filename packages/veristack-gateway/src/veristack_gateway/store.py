"""SQLite persistence for approvals, executions and evidence.

One file per gateway deployment. WAL mode plus a per-operation connection keeps
concurrent tool calls from serialising on a global handle; the approval claim is
a single conditional ``UPDATE`` so exactly one worker can transition
``approved -> executing``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    approval_id     TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    tool            TEXT NOT NULL,
    action          TEXT NOT NULL,
    table_name      TEXT,
    arguments_json  TEXT NOT NULL,
    arguments_digest TEXT NOT NULL,
    requested_at    TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    status          TEXT NOT NULL,
    reason_code     TEXT NOT NULL,
    reason          TEXT NOT NULL,
    evidence_ids    TEXT NOT NULL,
    policy_json     TEXT NOT NULL,
    decided_at      TEXT,
    reviewer        TEXT,
    decision_note   TEXT,
    executed_at     TEXT,
    result_json     TEXT
);

CREATE INDEX IF NOT EXISTS approvals_status_idx ON approvals(status, requested_at);

CREATE TABLE IF NOT EXISTS executions (
    idempotency_key TEXT PRIMARY KEY,
    approval_id     TEXT,
    tool            TEXT NOT NULL,
    request_id      TEXT NOT NULL,
    status          TEXT NOT NULL,
    result_json     TEXT,
    error           TEXT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT
);

CREATE TABLE IF NOT EXISTS evidence (
    dataset_key TEXT PRIMARY KEY,
    facts_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


class GatewayStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self.path,
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA busy_timeout=15000")
            connection.execute("PRAGMA foreign_keys=ON")
            yield connection
        finally:
            connection.close()
