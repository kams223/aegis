"""Tests for session recording and the round trip through replay.

A capture is only useful if the replay adapter can read it back, so the
central test records a real simulation run and feeds the file to the
adapter.
"""

import asyncio
import json
from pathlib import Path

import pytest

from aegis.core.types import Detection3D
from aegis.runtime.cli import main
from aegis.runtime.recorder import SessionRecorder
from aegis.sensors.replay import ReplayAdapter, load_recording

MATRIX = (
    (2.0, 0.5, 0.0),
    (0.5, 3.0, 0.0),
    (0.0, 0.0, 1.0),
)


def _detection(**overrides) -> Detection3D:
    fields = {
        "sensor_id": "radar_01",
        "timestamp_utc": 1_700_000_000.0,
        "label": "drone",
        "confidence": 0.81,
        "x": 100.0,
        "y": 50.0,
        "z": 60.0,
        "covariance_3x3": MATRIX,
    }
    fields.update(overrides)

    return Detection3D(**fields)


def _lines(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# ---------------------------------------------------------------------------
# the written format
# ---------------------------------------------------------------------------


def test_a_detection_is_written_in_the_replay_shape(tmp_path):
    path = tmp_path / "session.ndjson"

    with SessionRecorder(path) as recorder:
        recorder.record_detection(_detection())

    payload = _lines(path)[0]

    assert payload["type"] == "detection"
    assert payload["sensor_id"] == "radar_01"
    assert payload["x"] == pytest.approx(100.0)
    assert payload["covariance_3x3"] == [
        [2.0, 0.5, 0.0],
        [0.5, 3.0, 0.0],
        [0.0, 0.0, 1.0],
    ]


def test_an_event_keeps_its_kind_and_fields(tmp_path):
    path = tmp_path / "session.ndjson"

    with SessionRecorder(path) as recorder:
        recorder.record_event(
            "failsafe",
            12.5,
            decision={"condition": "battery_critical"},
        )

    payload = _lines(path)[0]

    assert payload["type"] == "event"
    assert payload["kind"] == "failsafe"
    assert payload["timestamp_utc"] == pytest.approx(12.5)
    assert payload["decision"]["condition"] == "battery_critical"


def test_counts_are_kept(tmp_path):
    recorder = SessionRecorder(tmp_path / "session.ndjson")

    recorder.record_detection(_detection())
    recorder.record_event("marker")
    recorder.close()

    assert recorder.counts.detections == 1
    assert recorder.counts.events == 1
    assert recorder.counts.dropped == 0


# ---------------------------------------------------------------------------
# robustness
# ---------------------------------------------------------------------------


def test_an_unserialisable_field_disables_recording_without_raising(
    tmp_path,
):
    recorder = SessionRecorder(tmp_path / "session.ndjson")

    # a recording failure must never take the flight down with it
    recorder.record_detection(_detection(label=object()))

    assert recorder.failed is True
    assert recorder.counts.dropped == 1

    recorder.record_detection(_detection())
    assert recorder.counts.detections == 0


# ---------------------------------------------------------------------------
# round trip
# ---------------------------------------------------------------------------


def test_full_covariance_survives_the_round_trip(tmp_path):
    path = tmp_path / "session.ndjson"

    with SessionRecorder(path) as recorder:
        recorder.record_detection(_detection())

    records = load_recording(path)

    assert len(records) == 1
    assert records[0].covariance_3x3 == MATRIX
    assert records[0].x == pytest.approx(100.0)


def test_events_are_not_read_as_detections(tmp_path):
    path = tmp_path / "session.ndjson"

    with SessionRecorder(path) as recorder:
        recorder.record_event("session_start", scenario="intruder")
        recorder.record_detection(_detection())
        recorder.record_event("session_end", reason="completed")

    assert len(load_recording(path)) == 1


async def _replay(path: Path) -> list:
    adapter = ReplayAdapter("replay_01", path, speed=0.0)
    await adapter.open()

    return await adapter.poll()


def test_a_recorded_session_replays_through_the_adapter(tmp_path):
    """The whole point: capture a run, then feed it back in."""

    path = tmp_path / "session.ndjson"

    code = main(
        [
            "--scenario",
            "intruder",
            "--duration",
            "4",
            "--record",
            str(path),
            "--log-level",
            "ERROR",
        ]
    )

    assert code == 0
    assert path.is_file()

    events = [
        payload
        for payload in _lines(path)
        if payload["type"] == "event"
    ]

    assert events[0]["kind"] == "session_start"
    assert events[-1]["kind"] == "session_end"
    assert events[-1]["reason"] == "completed"

    records = load_recording(path)

    assert records, "the scenario should have produced detections"

    detections = asyncio.run(_replay(path))

    assert len(detections) == len(records)
    assert all(
        detection.sensor_id == record.sensor_id
        for detection, record in zip(detections, records)
    )
