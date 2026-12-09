"""Tests for the raw radar feed adapter.

This adapter is the missing producer for ``RadarIngest``: it feeds
recorded polar measurements through admission and geometry instead of
injecting finished detections.
"""

import json
import math
from pathlib import Path

import pytest

from aegis.runtime.composition import build_extrinsics, build_sensor
from aegis.runtime.config import SensorConfig
from aegis.sensors.radar_feed import RadarFeedAdapter, load_feed


def _feed(tmp_path: Path, records: list[dict]) -> Path:
    path = tmp_path / "feed.ndjson"
    path.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )

    return path


def _record(ts: float, range_m: float = 1000.0, **extra) -> dict:
    payload = {
        "timestamp_utc": ts,
        "range_m": range_m,
        "azimuth_rad": 0.0,
    }
    payload.update(extra)

    return payload


async def _opened(path: Path, **kwargs) -> RadarFeedAdapter:
    adapter = RadarFeedAdapter("radar_01", path, **kwargs)
    await adapter.open()

    return adapter


# ---------------------------------------------------------------------------
# projection
# ---------------------------------------------------------------------------


async def test_a_polar_record_becomes_a_detection(tmp_path):
    path = _feed(tmp_path, [_record(1000.0, elevation_rad=0.0)])
    adapter = await _opened(
        path, translation_m=(0.0, 0.0, 10.0), speed=0.0
    )

    detections = await adapter.poll()

    assert len(detections) == 1

    detection = detections[0]

    assert detection.x == pytest.approx(1000.0)
    assert detection.y == pytest.approx(0.0)
    assert detection.z == pytest.approx(10.0)
    assert detection.covariance_3x3[0][0] == pytest.approx(25.0)
    assert adapter.outcomes == {"transformed": 1}


async def test_azimuth_moves_the_point_off_the_boresight(tmp_path):
    path = _feed(
        tmp_path,
        [_record(1000.0, azimuth_rad=math.radians(90.0), elevation_rad=0.0)],
    )
    adapter = await _opened(path, speed=0.0)

    detection = (await adapter.poll())[0]

    assert detection.x == pytest.approx(0.0, abs=1e-6)
    assert detection.y == pytest.approx(1000.0)


async def test_sensor_rotation_is_applied(tmp_path):
    path = _feed(tmp_path, [_record(1000.0, elevation_rad=0.0)])

    # boresight rotated 90 degrees: +x in sensor frame becomes +y in ENU
    adapter = await _opened(
        path,
        rotation=(
            (0.0, -1.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 0.0, 1.0),
        ),
        speed=0.0,
    )

    detection = (await adapter.poll())[0]

    assert detection.x == pytest.approx(0.0)
    assert detection.y == pytest.approx(1000.0)


# ---------------------------------------------------------------------------
# refusals are counted, not swallowed
# ---------------------------------------------------------------------------


async def test_a_record_without_elevation_is_deferred(tmp_path):
    path = _feed(
        tmp_path,
        [
            _record(1000.0, elevation_rad=0.0),
            _record(1000.1),
        ],
    )
    adapter = await _opened(path, speed=0.0)

    detections = await adapter.poll()

    assert len(detections) == 1
    assert adapter.outcomes["deferred"] == 1
    assert adapter.exhausted is True


async def test_a_malformed_feed_reports_the_line(tmp_path):
    path = tmp_path / "feed.ndjson"
    path.write_text(
        '{"timestamp_utc": 1.0, "range_m": 10.0, "azimuth_rad": 0.0}\n'
        '{"timestamp_utc": 2.0, "range_m": 10.0}\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=":2: missing azimuth_rad"):
        load_feed(path)


# ---------------------------------------------------------------------------
# pacing and lifecycle
# ---------------------------------------------------------------------------


async def test_records_are_paced_by_timestamp(tmp_path):
    path = _feed(
        tmp_path,
        [
            _record(1000.0, elevation_rad=0.0),
            _record(1000.4, elevation_rad=0.0),
        ],
    )
    adapter = await _opened(path, speed=1.0)

    first = await adapter.poll()

    assert len(first) == 1
    assert adapter.exhausted is False


async def test_reopening_replays_the_feed_again(tmp_path):
    path = _feed(tmp_path, [_record(1000.0, elevation_rad=0.0)])
    adapter = await _opened(path, speed=0.0)

    assert len(await adapter.poll()) == 1
    assert len(await adapter.poll()) == 0

    await adapter.open()

    assert len(await adapter.poll()) == 1


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_composition_builds_a_radar_feed(tmp_path):
    path = _feed(tmp_path, [_record(1000.0, elevation_rad=0.0)])

    spec = SensorConfig(
        sensor_id="radar_01",
        sensor_type="radar",
        mount="ground",
        position=(0.0, 0.0, 10.0),
        adapter="radar_feed",
        params={
            "path": str(path),
            "translation_m": [0.0, 0.0, 10.0],
            "speed": 0.0,
        },
    )

    adapter = build_sensor(spec, build_extrinsics(spec))

    assert isinstance(adapter, RadarFeedAdapter)
    assert adapter.feed_path == path


def test_radar_feed_is_a_known_adapter():
    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["sensors"][0]["adapter"] = "radar_feed"
    document["sensors"][0]["params"] = {
        "path": "tests/fixtures/replays/straight_line.ndjson"
    }

    from aegis.runtime.config import SystemConfig

    config = SystemConfig.from_dict(document)

    assert config.sensors[0].adapter == "radar_feed"
