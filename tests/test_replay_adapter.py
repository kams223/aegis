"""Tests for the replay sensor adapter.

The replay adapter is the contract every real driver has to satisfy: turn
a recorded feed into detections in the shared frame, with an honest
covariance. These tests keep that contract stable.
"""

import asyncio
import json
from pathlib import Path

import pytest

from aegis.fusion.engine import FusionEngine
from aegis.fusion.track_manager import TrackManager
from aegis.runtime.composition import build_sensor
from aegis.runtime.composition import build_extrinsics
from aegis.runtime.config import SensorConfig, SystemConfig
from aegis.sensors.replay import ReplayAdapter, load_recording

FIXTURE = Path("tests/fixtures/replays/straight_line.ndjson")


def _write(tmp_path: Path, records: list[dict]) -> Path:
    path = tmp_path / "recording.ndjson"
    path.write_text(
        "\n".join(json.dumps(record) for record in records)
        + "\n",
        encoding="utf-8",
    )
    return path


def _record(ts: float, x: float = 0.0, **extra) -> dict:
    payload = {
        "timestamp_utc": ts,
        "x": x,
        "y": 0.0,
        "z": 50.0,
    }
    payload.update(extra)
    return payload


async def _opened(path: Path, **kwargs) -> ReplayAdapter:
    adapter = ReplayAdapter(
        sensor_id="replay_01", recording_path=path, **kwargs
    )
    await adapter.open()
    return adapter


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------


def test_records_are_sorted_by_timestamp(tmp_path):
    path = _write(
        tmp_path,
        [
            _record(200.0, x=20.0),
            _record(100.0, x=10.0),
            _record(150.0, x=15.0),
        ],
    )

    records = load_recording(path)

    assert [record.x for record in records] == [10.0, 15.0, 20.0]


def test_malformed_json_reports_the_line(tmp_path):
    path = tmp_path / "bad.ndjson"
    path.write_text(
        '{"timestamp_utc": 1.0, "x": 0.0, "y": 0.0, "z": 0.0}\n'
        "{not json}\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=":2: invalid JSON"):
        load_recording(path)


def test_missing_field_is_reported(tmp_path):
    path = tmp_path / "missing.ndjson"
    path.write_text('{"timestamp_utc": 1.0, "x": 0.0}\n')

    with pytest.raises(ValueError, match="missing y, z"):
        load_recording(path)


def test_bad_covariance_is_reported(tmp_path):
    path = _write(
        tmp_path, [_record(1.0, covariance_m2=[1.0, 2.0])]
    )

    with pytest.raises(ValueError, match="three variances"):
        load_recording(path)


def test_missing_recording_raises():
    with pytest.raises(FileNotFoundError):
        load_recording(Path("tests/fixtures/replays/nope.ndjson"))


# ---------------------------------------------------------------------------
# pacing
# ---------------------------------------------------------------------------


async def test_zero_speed_emits_every_record(tmp_path):
    path = _write(
        tmp_path, [_record(value, x=float(value)) for value in (0, 1, 2)]
    )

    adapter = await _opened(path, speed=0.0)
    detections = await adapter.poll()

    assert len(detections) == 3
    assert adapter.exhausted is True


async def test_replay_paces_by_timestamp(tmp_path):
    path = _write(
        tmp_path, [_record(100.0, x=1.0), _record(100.2, x=2.0)]
    )

    adapter = await _opened(path, speed=1.0)

    first = await adapter.poll()
    assert len(first) == 1

    await asyncio.sleep(0.25)

    second = await adapter.poll()
    assert len(second) == 1
    assert second[0].x == pytest.approx(2.0)


async def test_exhausted_replay_returns_nothing(tmp_path):
    path = _write(tmp_path, [_record(1.0)])

    adapter = await _opened(path, speed=0.0)

    assert len(await adapter.poll()) == 1
    assert await adapter.poll() == []


async def test_loop_restarts_the_recording(tmp_path):
    path = _write(
        tmp_path, [_record(1.0, x=1.0), _record(1.1, x=2.0)]
    )

    adapter = await _opened(path, speed=0.0, loop=True)

    assert len(await adapter.poll()) == 2
    assert len(await adapter.poll()) == 2


# ---------------------------------------------------------------------------
# the detections it produces
# ---------------------------------------------------------------------------


async def test_metadata_preserves_the_recorded_timestamp(tmp_path):
    path = _write(
        tmp_path,
        [
            _record(
                1700000000.0,
                x=5.0,
                label="drone",
                confidence=0.75,
                covariance_m2=[4.0, 9.0, 16.0],
            )
        ],
    )

    adapter = await _opened(path, speed=0.0)
    detection = (await adapter.poll())[0]

    assert detection.sensor_id == "replay_01"
    assert detection.label == "drone"
    assert detection.confidence == pytest.approx(0.75)
    assert detection.covariance_m2 == (4.0, 9.0, 16.0)
    assert detection.metadata["recorded_timestamp_utc"] == (
        pytest.approx(1700000000.0)
    )


async def test_replay_drives_the_fusion_engine():
    adapter = await _opened(FIXTURE, speed=0.0)
    detections = await adapter.poll()

    assert len(detections) == 6

    manager = TrackManager(confirmation_count=3, dt=0.1)
    engine = FusionEngine(
        track_manager=manager, dt=0.1, gate_threshold=100.0
    )

    engine.process_cycle(detections)

    assert len(manager.tracks) == 1

    track = next(iter(manager.tracks.values()))

    assert "replay_01" in track.contributing_sensors
    assert track.observation_count == 6


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_composition_builds_a_replay_sensor(tmp_path):
    path = _write(tmp_path, [_record(1.0)])

    spec = SensorConfig(
        sensor_id="replay_01",
        sensor_type="radar",
        mount="ground",
        position=(0.0, 0.0, 0.0),
        adapter="replay",
        params={"path": str(path), "speed": 0.0, "loop": True},
    )

    adapter = build_sensor(spec, build_extrinsics(spec))

    assert isinstance(adapter, ReplayAdapter)
    assert adapter.recording_path == path


def test_replay_is_a_known_adapter():
    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["sensors"][0]["adapter"] = "replay"
    document["sensors"][0]["params"] = {
        "path": "tests/fixtures/replays/straight_line.ndjson"
    }

    config = SystemConfig.from_dict(document)

    assert config.sensors[0].adapter == "replay"


def test_replay_without_a_path_is_rejected():
    spec = SensorConfig(
        sensor_id="replay_01",
        sensor_type="radar",
        mount="ground",
        position=(0.0, 0.0, 0.0),
        adapter="replay",
        params={},
    )

    with pytest.raises(ValueError, match="params.path"):
        build_sensor(spec, build_extrinsics(spec))
