"""Tests for live session persistence."""

import pytest

from aegis.core.types import CountermeasureType, EngagementState
from aegis.engagement.manager import EngagementRecord
from aegis.storage.session_repository import (
    SESSION_SCHEMA_VERSION,
    SessionRepository,
)


def _repository(tmp_path) -> SessionRepository:
    repository = SessionRepository(
        tmp_path / "sessions.sqlite3"
    )
    repository.initialize()
    return repository


def _record(
    engagement_id: str = "ENG-0001",
    track_id: str = "T-1",
    state: EngagementState = EngagementState.QUEUED,
) -> EngagementRecord:
    return EngagementRecord(
        engagement_id=engagement_id,
        track_id=track_id,
        interceptor_id="interceptor_01",
        countermeasure=CountermeasureType.RF_JAM,
        state=state,
        created_at_utc=1_700_000_000.0,
    )


def test_initialize_is_idempotent(tmp_path):
    repository = _repository(tmp_path)
    repository.initialize()

    assert repository.count_sessions() == 0


def test_session_round_trip(tmp_path):
    repository = _repository(tmp_path)

    repository.create_session(
        session_id="S-1",
        scenario="intruder",
        mode="supervised",
        operator="none",
        designate="zone",
        config_path="configs/runtime.json",
        config_sha256="abc123",
    )

    session = repository.get_session("S-1")

    assert session is not None
    assert session["status"] == "running"
    assert session["schema_version"] == SESSION_SCHEMA_VERSION
    assert session["scenario"] == "intruder"
    assert session["config_sha256"] == "abc123"
    assert session["finished_at_utc"] is None


def test_finish_session_records_status(tmp_path):
    repository = _repository(tmp_path)

    repository.create_session(
        session_id="S-1",
        scenario="intruder",
        mode="advisory",
        operator="none",
        designate="none",
    )
    repository.finish_session("S-1", status="completed")

    session = repository.get_session("S-1")

    assert session["status"] == "completed"
    assert session["finished_at_utc"] is not None


def test_unknown_session_returns_none(tmp_path):
    repository = _repository(tmp_path)

    assert repository.get_session("S-missing") is None


def test_sessions_are_listed_newest_first(tmp_path):
    repository = _repository(tmp_path)

    for index, started in enumerate(
        [
            "2026-01-01T00:00:00+00:00",
            "2026-01-02T00:00:00+00:00",
        ]
    ):
        repository.create_session(
            session_id=f"S-{index}",
            scenario="intruder",
            mode="advisory",
            operator="none",
            designate="none",
            started_at_utc=started,
        )

    sessions = repository.list_sessions()

    assert [s["session_id"] for s in sessions] == ["S-1", "S-0"]
    assert repository.count_sessions() == 2


def test_engagement_upsert_updates_in_place(tmp_path):
    repository = _repository(tmp_path)

    repository.create_session(
        session_id="S-1",
        scenario="intruder",
        mode="supervised",
        operator="approve",
        designate="zone",
    )

    repository.upsert_engagement("S-1", _record())

    engagements = repository.list_engagements("S-1")

    assert len(engagements) == 1
    assert engagements[0]["state"] == "queued"

    repository.upsert_engagement(
        "S-1",
        _record(state=EngagementState.SUCCESS),
    )

    engagements = repository.list_engagements("S-1")

    assert len(engagements) == 1
    assert engagements[0]["state"] == "success"
    assert repository.count_engagements("S-1") == 1


def test_engagement_timestamps_are_iso(tmp_path):
    repository = _repository(tmp_path)

    repository.create_session(
        session_id="S-1",
        scenario="intruder",
        mode="supervised",
        operator="none",
        designate="none",
    )

    record = _record()
    record.approved_at_utc = 1_700_000_100.0

    repository.upsert_engagement("S-1", record)

    stored = repository.list_engagements("S-1")[0]

    assert stored["created_at_utc"].startswith("2023-11-14T")
    assert stored["approved_at_utc"].startswith("2023-11-14T")


def test_track_events_are_appended_in_order(tmp_path):
    repository = _repository(tmp_path)

    repository.create_session(
        session_id="S-1",
        scenario="intruder",
        mode="supervised",
        operator="none",
        designate="zone",
    )

    repository.record_track_event(
        session_id="S-1",
        track_id="T-1",
        event="confirmed",
        iff_status="unknown",
        threat_level="LOW",
        threat_score=0.31,
    )
    repository.record_track_event(
        session_id="S-1",
        track_id="T-1",
        event="designated",
        iff_status="hostile",
        threat_level="MEDIUM",
        threat_score=0.56,
    )
    repository.record_track_event(
        session_id="S-1",
        track_id="T-1",
        event="engaged",
        detail="ENG-0001: rf_jam via interceptor_01",
    )

    events = repository.list_track_events("S-1")

    assert [event["event"] for event in events] == [
        "confirmed",
        "designated",
        "engaged",
    ]
    assert events[1]["iff_status"] == "hostile"
    assert events[1]["threat_score"] == pytest.approx(0.56)
    assert "ENG-0001" in events[2]["detail"]


def test_events_are_scoped_to_their_session(tmp_path):
    repository = _repository(tmp_path)

    for session_id in ("S-1", "S-2"):
        repository.create_session(
            session_id=session_id,
            scenario="intruder",
            mode="advisory",
            operator="none",
            designate="none",
        )

    repository.record_track_event(
        session_id="S-1", track_id="T-1", event="confirmed"
    )

    assert len(repository.list_track_events("S-1")) == 1
    assert repository.list_track_events("S-2") == []
