"""End-to-end: a raw feed drives a complete simulation run.

Every other test exercises one layer. This one runs the whole chain with
the strict ingest path in place of injected detections — polar feed,
admission, declared covariance, rigid transform, fusion, threat,
designation, engagement — and then replays the capture.
"""

import json
from dataclasses import replace
from pathlib import Path

from aegis.runtime.config import SensorConfig, SystemConfig
from aegis.runtime.degradation import DegradationThresholds
from aegis.runtime.feed import write_polar_feed
from aegis.runtime.recorder import SessionRecorder
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.simulator import SimulationRunner
from aegis.sensors.replay import load_recording


def _close_intruder() -> Scenario:
    """An uncooperative contact already inside the protected airspace."""

    return Scenario(
        name="ingest-close-intruder",
        description="intruder inside the zone, close to the interceptor",
        duration_s=12.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(150.0, 100.0, 70.0),
                velocity=(-6.0, -4.0, 0.0),
            )
        ],
    )


def _ingest_config(feed_path: Path) -> SystemConfig:
    """The shipped runtime config with its sensors replaced by a feed."""

    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    config = SystemConfig.from_dict(document)

    sensor = SensorConfig(
        sensor_id="radar_01",
        sensor_type="radar",
        mount="ground",
        position=(0.0, 0.0, 10.0),
        adapter="radar_feed",
        params={
            "path": str(feed_path),
            "translation_m": [0.0, 0.0, 10.0],
            "speed": 1.0,
            "sensor_variance": [25.0, 3.0e-5, 3.0e-5],
            "projected_covariance": [
                [25.0, 0.0, 0.0],
                [0.0, 25.0, 0.0],
                [0.0, 0.0, 25.0],
            ],
        },
    )

    # one sensor, so the degradation thresholds must say so: with the
    # shipped minimum of two, Aegis is permanently REDUCED and refuses to
    # designate. That is the policy working, not a bug.
    return replace(
        config,
        sensors=(sensor,),
        degradation=DegradationThresholds(
            minimum_sensors_for_engagement=1,
            minimum_sensors_for_designation=1,
            minimum_sensors_for_tasking=1,
            sensor_grace_s=5.0,
        ),
    )


async def test_a_raw_feed_drives_a_full_engagement(tmp_path):
    scenario = _close_intruder()

    feed = write_polar_feed(
        scenario,
        tmp_path / "feed.ndjson",
        duration_s=14.0,
        rate_hz=10.0,
    )

    capture = tmp_path / "capture.ndjson"
    recorder = SessionRecorder(capture)

    runner = SimulationRunner(
        scenario,
        mode="supervised",
        operator="approve",
        designate="zone",
        config=_ingest_config(feed),
        recorder=recorder,
    )

    report = await runner.run(12.0)
    recorder.close()

    # the strict path produced detections, tracked them, and made a decision
    assert recorder.counts.detections > 0
    assert recorder.counts.dropped == 0

    assert report.tracks_confirmed >= 1
    assert report.identified_as_hostile()
    assert report.engagement_states.get("success") == 1

    # every detection crossed admission and geometry, so it carries a
    # propagated covariance rather than a fabricated one
    records = load_recording(capture)

    assert len(records) == recorder.counts.detections
    assert records[0].covariance_3x3 is not None
    assert records[0].sensor_id == "radar_01"


async def test_the_feed_records_survive_replay_through_fusion(tmp_path):
    """A captured session re-runs fusion from its own detections."""

    scenario = _close_intruder()

    feed = write_polar_feed(
        scenario,
        tmp_path / "feed.ndjson",
        duration_s=6.0,
        rate_hz=10.0,
    )

    capture = tmp_path / "capture.ndjson"
    recorder = SessionRecorder(capture)

    runner = SimulationRunner(
        scenario,
        mode="advisory",
        operator="none",
        designate="none",
        config=_ingest_config(feed),
        recorder=recorder,
    )

    await runner.run(6.0)
    recorder.close()

    records = load_recording(capture)

    assert records

    from aegis.fusion.engine import FusionEngine
    from aegis.fusion.track_manager import TrackManager

    manager = TrackManager(confirmation_count=3, dt=0.1)
    engine = FusionEngine(
        track_manager=manager, dt=0.1, gate_threshold=100.0
    )

    from aegis.core.types import Detection3D

    for record in records:
        engine.process_cycle(
            [
                Detection3D(
                    sensor_id=record.sensor_id or "replay",
                    timestamp_utc=record.timestamp_utc,
                    label=record.label,
                    confidence=record.confidence,
                    x=record.x,
                    y=record.y,
                    z=record.z,
                    covariance_3x3=record.covariance_3x3,
                )
            ],
            record.timestamp_utc,
        )

    assert len(manager.tracks) == 1
