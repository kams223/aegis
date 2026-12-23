"""Tests for the onboard camera pipeline and its runtime wiring."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from aegis.core.pinhole import (
    PinholeIntrinsics,
    enu_to_optical,
    image_point_to_camera_ray,
    optical_to_enu,
)
from aegis.core.types import (
    Capability,
    DroneRole,
    DroneTelemetry,
    IffStatus,
    TrackStatus,
    UnifiedTrack,
)
from aegis.edge.terminal_guidance import (
    EdgeTerminalController,
    optical_to_enu as edge_optical_to_enu,
)
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.fleet.fleet_manager import FleetManager, TaskType
from aegis.fleet.models import TerminalPursuitCue
from aegis.fleet.sentinel_controller import SentinelController
from aegis.perception.detector import Detection2D, StubDetector
from aegis.perception.onboard_camera import (
    OnboardCameraPipeline,
    PixelDetection,
)
from aegis.runtime.composition import build_system
from aegis.runtime.config import SystemConfig


# ---------------------------------------------------------------------------
# shared optical geometry
# ---------------------------------------------------------------------------


def test_optical_to_enu_is_shared_and_matches_known_attitudes():
    # Sentinel and interceptor must use the same rotation implementation.
    assert edge_optical_to_enu is optical_to_enu

    forward = optical_to_enu(
        (0.0, 0.0, 1.0),
        roll_deg=0.0,
        pitch_deg=0.0,
        heading_deg=0.0,
    )
    assert forward == pytest.approx((1.0, 0.0, 0.0))

    right = optical_to_enu(
        (1.0, 0.0, 0.0),
        roll_deg=0.0,
        pitch_deg=0.0,
        heading_deg=0.0,
    )
    down = optical_to_enu(
        (0.0, 1.0, 0.0),
        roll_deg=0.0,
        pitch_deg=0.0,
        heading_deg=0.0,
    )
    assert right == pytest.approx((0.0, -1.0, 0.0))
    assert down == pytest.approx((0.0, 0.0, -1.0))

    eastbound = optical_to_enu(
        (0.0, 0.0, 1.0),
        roll_deg=0.0,
        pitch_deg=0.0,
        heading_deg=90.0,
    )
    assert eastbound == pytest.approx((0.0, 1.0, 0.0))

    nose_down = optical_to_enu(
        (0.0, 0.0, 1.0),
        roll_deg=0.0,
        pitch_deg=30.0,
        heading_deg=0.0,
    )
    assert nose_down == pytest.approx(
        (0.8660254037844387, 0.0, -0.5)
    )

    rolled_right = optical_to_enu(
        (1.0, 0.0, 0.0),
        roll_deg=90.0,
        pitch_deg=0.0,
        heading_deg=0.0,
    )
    assert rolled_right == pytest.approx((0.0, 0.0, -1.0))


def test_optical_to_enu_round_trips_across_attitudes():
    original = (0.3, -0.2, 1.0)
    length = (sum(component * component for component in original)) ** 0.5
    original = tuple(component / length for component in original)

    for roll in (-30.0, 0.0, 45.0):
        for pitch in (-20.0, 0.0, 25.0):
            for heading in (0.0, 90.0, 225.0):
                world = optical_to_enu(
                    original,
                    roll_deg=roll,
                    pitch_deg=pitch,
                    heading_deg=heading,
                )
                assert sum(component * component for component in world) == (
                    pytest.approx(1.0)
                )
                back = enu_to_optical(
                    world,
                    roll_deg=roll,
                    pitch_deg=pitch,
                    heading_deg=heading,
                )
                assert back == pytest.approx(original, abs=1e-9)


# ---------------------------------------------------------------------------
# background runner
# ---------------------------------------------------------------------------


class _CountingSource:
    def __init__(self) -> None:
        self.reads = 0
        self.closed = False

    def read(self):
        self.reads += 1
        return "frame"

    def close(self) -> None:
        self.closed = True


async def test_pipeline_background_runner_updates_latest_and_stops():
    source = _CountingSource()
    pipeline = OnboardCameraPipeline(
        StubDetector(
            [
                Detection2D(
                    u_px=640.0,
                    v_px=360.0,
                    label="drone",
                    confidence=0.9,
                )
            ]
        ),
        source=source,
        camera_rate_hz=50.0,
        sensor_id="sentinel_01_gimbal",
    )

    pipeline.start()
    try:
        for _ in range(50):
            if pipeline.latest is not None:
                break
            await asyncio.sleep(0.02)
    finally:
        await pipeline.stop()

    assert pipeline.latest is not None
    assert pipeline.latest.label == "drone"
    assert source.reads >= 1
    assert source.closed is True
    assert pipeline.is_running is False


# ---------------------------------------------------------------------------
# pipeline -> Sentinel cooperative lock
# ---------------------------------------------------------------------------


async def test_onboard_pipeline_feeds_sentinel_observer_and_promotes_track():
    fleet = FleetManager()
    sentinel = AegisNativeDrone(
        "sentinel_01",
        "S-001",
        DroneRole.SENTINEL,
        Capability.EO_CAMERA,
        home_x=80.0,
        home_y=0.0,
        home_z=50.0,
    )
    fleet.register(sentinel)

    detector = StubDetector(
        [
            Detection2D(
                u_px=640.0,
                v_px=360.0,
                label="drone",
                confidence=0.92,
                width_px=80.0,
                height_px=50.0,
            )
        ]
    )
    intrinsics = PinholeIntrinsics(
        fx=800.0, fy=800.0, cx=640.0, cy=360.0
    )
    pipeline = OnboardCameraPipeline(
        detector,
        intrinsics=intrinsics,
        sensor_id="sentinel_01_gimbal",
        min_confidence=0.45,
        max_age_s=0.3,
    )

    detection = pipeline.process_frame("camera-frame")
    assert isinstance(detection, PixelDetection)
    assert detection.label == "drone"
    assert pipeline.latest_detection() is detection

    controller = SentinelController(
        fleet,
        onboard_observer=pipeline.as_sentinel_observer(
            "sentinel_01_gimbal"
        ),
    )

    track = UnifiedTrack(
        track_id="T-1",
        x=100.0,
        y=0.0,
        z=50.0,
        vx=0.0,
        vy=0.0,
        vz=0.0,
        iff_status=IffStatus.UNKNOWN,
        threat_score=0.6,
        status=TrackStatus.CONFIRMED,
    )
    fleet.assign_task(
        "sentinel_01",
        TaskType.INVESTIGATE,
        target_id=track.track_id,
    )

    await controller.execute_task(
        "sentinel_01", {track.track_id: track}
    )

    assert track.iff_status is IffStatus.HOSTILE
    assert "sentinel_01_gimbal" in track.contributing_sensors
    assert fleet.get_task("sentinel_01") is None


# ---------------------------------------------------------------------------
# pipeline -> EdgeTerminalController at mixed rates
# ---------------------------------------------------------------------------


class RecordingDrone:
    """Minimal velocity sink for edge-controller tests."""

    def __init__(self) -> None:
        self.commands: list[tuple[float, float, float]] = []

    async def send_velocity_enu(
        self, vx: float, vy: float, vz: float
    ) -> None:
        self.commands.append((vx, vy, vz))


async def test_edge_consumes_15hz_pipeline_and_handles_dropouts():
    intrinsics = PinholeIntrinsics(
        fx=500.0, fy=500.0, cx=320.0, cy=240.0
    )
    detector = StubDetector()
    pipeline = OnboardCameraPipeline(
        detector,
        intrinsics=intrinsics,
        sensor_id="interceptor_01_gimbal",
    )
    drone = RecordingDrone()
    edge = EdgeTerminalController(
        drone,
        intrinsics,
        max_visual_dropout_ms=250,
    )

    cue = TerminalPursuitCue(
        track_id="T-1",
        target_enu_pos=(100.0, 0.0, 70.0),
        target_enu_vel=(0.0, 0.0, 0.0),
        closing_speed_mps=20.0,
        min_altitude_enu=50.0,
        grant_ttl_ms=5000,
    )
    edge.receive_cue(cue, now_monotonic=0.0)

    telemetry = DroneTelemetry(
        drone_id="interceptor_01",
        timestamp_utc=0.0,
        x=0.0,
        y=0.0,
        z=70.0,
        vx=0.0,
        vy=0.0,
        vz=0.0,
        heading=0.0,
    )

    # Seven 15 Hz observations, then a short gap and one re-acquisition.
    events = [(index / 15.0, index) for index in range(7)]
    events.append((0.56, 7))
    event_index = 0
    commands: dict[float, tuple[float, float, float]] = {}

    for tick in range(1, 50):
        now = tick * 0.02

        while (
            event_index < len(events)
            and events[event_index][0] <= now
        ):
            timestamp, index = events[event_index]
            detector._detections = [
                Detection2D(
                    u_px=320.0 + index * 8.0,
                    v_px=240.0,
                    label="drone",
                    confidence=0.9,
                )
            ]
            detection = pipeline.process_frame(
                "frame",
                timestamp_monotonic=timestamp,
                timestamp_utc=timestamp,
            )
            assert detection is not None
            edge.ingest_pixel_detection(detection)
            event_index += 1

        command = await edge.tick(
            telemetry, now_monotonic=now
        )
        assert command is not None
        commands[now] = command

    # Brief dropout (last observation at 0.4 s, next at 0.56 s): the LOS
    # rate estimate keeps driving PN through the gap.
    assert commands[0.44] != pytest.approx(commands[0.54])

    # Prolonged loss after the 0.56 s re-acquisition: once the visual age
    # exceeds 250 ms, lateral PN acceleration is zero and the bounded
    # velocity coasts unchanged.
    assert commands[0.86] == pytest.approx(commands[0.88])
    assert commands[0.86] != pytest.approx((0.0, 0.0, 0.0))


def test_pipeline_bearing_uses_shared_attitude_transform():
    intrinsics = PinholeIntrinsics(
        fx=500.0, fy=500.0, cx=320.0, cy=240.0
    )
    pipeline = OnboardCameraPipeline(
        StubDetector(),
        intrinsics=intrinsics,
        sensor_id="interceptor_01_gimbal",
    )
    detection = PixelDetection(
        u_px=380.0,
        v_px=210.0,
        width_px=40.0,
        height_px=30.0,
        confidence=0.9,
        label="drone",
        timestamp_monotonic=1.0,
        timestamp_utc=1000.0,
    )
    telemetry = DroneTelemetry(
        drone_id="interceptor_01",
        timestamp_utc=1000.0,
        x=10.0,
        y=20.0,
        z=70.0,
        vx=0.0,
        vy=0.0,
        vz=0.0,
        heading=35.0,
        roll=-10.0,
        pitch=12.0,
    )

    bearing = pipeline.to_enu_bearing(
        detection,
        telemetry,
        intrinsics,
        "interceptor_01_gimbal",
    )
    expected = optical_to_enu(
        image_point_to_camera_ray(
            detection.u_px, detection.v_px, intrinsics
        ),
        roll_deg=telemetry.roll,
        pitch_deg=telemetry.pitch,
        heading_deg=telemetry.heading,
    )

    assert bearing.sensor_id == "interceptor_01_gimbal"
    assert bearing.origin == pytest.approx((10.0, 20.0, 70.0))
    assert bearing.direction == pytest.approx(expected)
    assert bearing.sigma_rad == pytest.approx(0.005)
    assert bearing.timestamp_utc == pytest.approx(1000.0)


# ---------------------------------------------------------------------------
# configuration and composition wiring
# ---------------------------------------------------------------------------


def _runtime_document_with_cameras() -> dict:
    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["onboard_cameras"] = {
        "sentinel_01": {
            "source": "rtsp://example.invalid/sentinel",
            "model_path": "yolo11n.pt",
            "intrinsics": {
                "fx": 900.0,
                "fy": 900.0,
                "cx": 640.0,
                "cy": 360.0,
            },
            "min_confidence": 0.5,
            "max_age_s": 0.25,
            "detector": "stub",
        },
        "interceptor_01": {
            "source": "rtsp://example.invalid/interceptor",
            "model_path": "yolo11n.pt",
            "intrinsics": {
                "fx": 700.0,
                "fy": 700.0,
                "cx": 640.0,
                "cy": 360.0,
            },
            "min_confidence": 0.45,
            "max_age_s": 0.3,
            "detector": "stub",
        },
    }
    return document


def test_onboard_camera_config_parses_and_wires_build_system():
    baseline = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )

    default_config = SystemConfig.from_dict(baseline)
    assert default_config.onboard_cameras == {}

    config = SystemConfig.from_dict(
        _runtime_document_with_cameras()
    )
    sentinel_camera = config.onboard_cameras["sentinel_01"]

    assert sentinel_camera.source == (
        "rtsp://example.invalid/sentinel"
    )
    assert sentinel_camera.model_path == "yolo11n.pt"
    assert sentinel_camera.intrinsics.fx == pytest.approx(900.0)
    assert sentinel_camera.intrinsics.fy == pytest.approx(900.0)
    assert sentinel_camera.intrinsics.cx == pytest.approx(640.0)
    assert sentinel_camera.intrinsics.cy == pytest.approx(360.0)
    assert sentinel_camera.min_confidence == pytest.approx(0.5)
    assert sentinel_camera.max_age_s == pytest.approx(0.25)
    assert sentinel_camera.detector == "stub"

    components = build_system(config)

    assert set(components.onboard_cameras) == {
        "sentinel_01",
        "interceptor_01",
    }
    assert components.onboard_cameras["sentinel_01"].intrinsics.fx == (
        pytest.approx(900.0)
    )
    assert components.sentinel_controller is not None
    assert components.sentinel_controller.onboard_observer is not None

    # The native interceptor carries its camera pipeline for its edge loop.
    interceptor = components.drones["interceptor_01"]
    assert getattr(interceptor, "onboard_camera", None) is (
        components.onboard_cameras["interceptor_01"]
    )


def test_onboard_camera_requires_a_configured_drone():
    document = _runtime_document_with_cameras()
    document["onboard_cameras"]["ghost_01"] = dict(
        document["onboard_cameras"]["sentinel_01"]
    )

    with pytest.raises(
        ValueError, match="onboard_cameras.ghost_01"
    ):
        SystemConfig.from_dict(document)
