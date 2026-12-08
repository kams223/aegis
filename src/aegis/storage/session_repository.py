"""Persist live runtime sessions, engagements, and track events.

The offline pipeline already archives runs and evaluated tracks; this is
the equivalent for the live runtime. Without it a session exists only in
memory and disappears when the process stops, which makes an audit trail
impossible.

Schema and access follow :mod:`aegis.storage.run_repository`: versioned
metadata, idempotent ``CREATE TABLE IF NOT EXISTS``, one connection per
operation.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aegis.engagement.manager import EngagementRecord


SESSION_SCHEMA_VERSION = 1


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp."""

    return datetime.now(timezone.utc).isoformat()


class SessionRepository:
    """Persist and query live runtime sessions."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = Path(database_path)

    # ------------------------------------------------------------------
    # connection and schema
    # ------------------------------------------------------------------

    def connect(self) -> sqlite3.Connection:
        self.database_path.parent.mkdir(
            parents=True, exist_ok=True
        )

        connection = sqlite3.connect(
            self.database_path,
            timeout=30.0,
        )

        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")

        return connection

    def initialize(self) -> None:
        """Create the session schema when it does not exist."""

        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runtime_sessions (
                    session_id TEXT PRIMARY KEY,
                    schema_version INTEGER NOT NULL,
                    scenario TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    designate TEXT NOT NULL,
                    config_path TEXT,
                    config_sha256 TEXT,
                    started_at_utc TEXT NOT NULL,
                    finished_at_utc TEXT,
                    status TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS engagement_records (
                    session_id TEXT NOT NULL,
                    engagement_id TEXT NOT NULL,
                    track_id TEXT,
                    interceptor_id TEXT,
                    countermeasure TEXT,
                    state TEXT NOT NULL,
                    created_at_utc TEXT,
                    approved_at_utc TEXT,
                    completed_at_utc TEXT,
                    result_summary TEXT,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (session_id, engagement_id),
                    FOREIGN KEY (session_id)
                        REFERENCES runtime_sessions(session_id)
                );

                CREATE TABLE IF NOT EXISTS track_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    track_id TEXT NOT NULL,
                    event TEXT NOT NULL,
                    occurred_at_utc TEXT NOT NULL,
                    iff_status TEXT,
                    threat_level TEXT,
                    threat_score REAL,
                    detail TEXT,
                    FOREIGN KEY (session_id)
                        REFERENCES runtime_sessions(session_id)
                );

                CREATE INDEX IF NOT EXISTS idx_track_events_session
                    ON track_events (session_id, event_id);

                CREATE INDEX IF NOT EXISTS idx_engagements_session
                    ON engagement_records (session_id);
                """
            )

            connection.execute(
                """
                INSERT INTO metadata (key, value)
                VALUES ('session_schema_version', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(SESSION_SCHEMA_VERSION),),
            )

    # ------------------------------------------------------------------
    # sessions
    # ------------------------------------------------------------------

    def create_session(
        self,
        session_id: str,
        scenario: str,
        mode: str,
        operator: str,
        designate: str,
        config_path: str | None = None,
        config_sha256: str | None = None,
        started_at_utc: str | None = None,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO runtime_sessions (
                    session_id, schema_version, scenario, mode,
                    operator, designate, config_path, config_sha256,
                    started_at_utc, finished_at_utc, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'running')
                """,
                (
                    session_id,
                    SESSION_SCHEMA_VERSION,
                    scenario,
                    mode,
                    operator,
                    designate,
                    config_path,
                    config_sha256,
                    started_at_utc or utc_now(),
                ),
            )

    def finish_session(
        self,
        session_id: str,
        status: str,
        finished_at_utc: str | None = None,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE runtime_sessions
                   SET status = ?, finished_at_utc = ?
                 WHERE session_id = ?
                """,
                (
                    status,
                    finished_at_utc or utc_now(),
                    session_id,
                ),
            )

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM runtime_sessions WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()

        return None if row is None else dict(row)

    def list_sessions(
        self, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM runtime_sessions
                 ORDER BY started_at_utc DESC
                 LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # engagements
    # ------------------------------------------------------------------

    def upsert_engagement(
        self,
        session_id: str,
        record: EngagementRecord,
    ) -> None:
        """Insert or update one engagement record."""

        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO engagement_records (
                    session_id, engagement_id, track_id,
                    interceptor_id, countermeasure, state,
                    created_at_utc, approved_at_utc,
                    completed_at_utc, result_summary,
                    updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, engagement_id) DO UPDATE SET
                    state = excluded.state,
                    approved_at_utc = excluded.approved_at_utc,
                    completed_at_utc = excluded.completed_at_utc,
                    result_summary = excluded.result_summary,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    session_id,
                    record.engagement_id,
                    record.track_id,
                    record.interceptor_id,
                    record.countermeasure.value,
                    record.state.value,
                    _iso(record.created_at_utc),
                    _iso(record.approved_at_utc),
                    _iso(record.completed_at_utc),
                    record.result_summary,
                    utc_now(),
                ),
            )

    def list_engagements(
        self, session_id: str
    ) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM engagement_records
                 WHERE session_id = ?
                 ORDER BY created_at_utc, engagement_id
                """,
                (session_id,),
            ).fetchall()

        return [dict(row) for row in rows]

    def count_engagements(self, session_id: str) -> int:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS total
                  FROM engagement_records
                 WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()

        return int(row["total"])

    # ------------------------------------------------------------------
    # track events
    # ------------------------------------------------------------------

    def record_track_event(
        self,
        session_id: str,
        track_id: str,
        event: str,
        occurred_at_utc: str | None = None,
        iff_status: str | None = None,
        threat_level: str | None = None,
        threat_score: float | None = None,
        detail: str | None = None,
    ) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO track_events (
                    session_id, track_id, event, occurred_at_utc,
                    iff_status, threat_level, threat_score, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    track_id,
                    event,
                    occurred_at_utc or utc_now(),
                    iff_status,
                    threat_level,
                    threat_score,
                    detail,
                ),
            )

    def list_track_events(
        self,
        session_id: str,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM track_events
                 WHERE session_id = ?
                 ORDER BY event_id
                 LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()

        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # housekeeping
    # ------------------------------------------------------------------

    def count_sessions(self) -> int:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM runtime_sessions"
            ).fetchone()

        return int(row["total"])


def _iso(
    timestamp: float | None,
) -> str | None:
    """Convert a POSIX timestamp to ISO-8601 UTC."""

    if timestamp is None:
        return None

    return datetime.fromtimestamp(
        timestamp, tz=timezone.utc
    ).isoformat()
