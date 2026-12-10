"""Tests for the runtime entry point, simulator, and fusion coherence."""

import json
from pathlib import Path

import numpy as np
import pytest

from aegis.core.pinhole import PinholeIntrinsics
from aegis.core.types import (
    Detection3D,
    DroneRole,
    IffStatus,
    TrackStatus,
)
from aegis.fusion.engine import FusionEngine
from aegis.fusion.track_manager import TrackManager
from aegis.fusion.transforms import SensorExtrinsics
from aegis.iff.classifier import IffClassifier
from aegis.iff.crypto_beacon import generate_beacon
from aegis.iff.registry import FriendlyRegistry
from aegis.runtime.cli import main as cli_main
from aegis.runtime.evaluation import TargetTruthRecord
from aegis.runtime.config import SystemConfig
from aegis.runtime.scenario import (
    SCENARIO_NAMES,
    CircularMotion,
    LinearMotion,
    RandomWalkMotion,
    Scenario,
    SimTarget,
    SinusoidalMotion,
    get_scenario,
)
from aegis.runtime.simulator import SimulationRunner
from aegis.sensors.ground.camera import SimulatedGroundCamera


# ---------------------------------------------------------------------------
# scenarios and configuration
# ---------------------------------------------------------------------------


def test_scenario_registry_is_complete():
    assert SCENARIO_NAMES

    for name in SCENARIO_NAMES:
        scenario = get_scenario(name)
        assert scenario.name == name
        assert scenario.duration_s > 0

        # "live" is the exception: it has no scripted targets, because
        # the sensor adapters supply every detection
        if name != "live":
            assert scenario.targets


def test_the_live_scenario_has_no_scripted_targets():
    scenario = get_scenario("live")

    assert scenario.targets == []
    assert scenario.duration_s > 0


def test_target_advances_along_its_velocity():
    target = SimTarget(
        name="t", label="drone", position=(10.0, 20.0, 30.0),
        velocity=(2.0, -4.0, 1.0),
    )

    target.advance(2.0)

    assert target.position == (14.0, 12.0, 32.0)


def test_linear_motion_holds_a_constant_velocity():
    target = SimTarget(
        name="t",
        label="drone",
        position=(0.0, 0.0, 50.0),
        velocity=(4.0, -2.0, 0.0),
        motion=LinearMotion(),
    )

    for _ in range(10):
        target.advance(0.1)

    assert target.position[0] == pytest.approx(4.0)
    assert target.position[1] == pytest.approx(-2.0)
    assert target.position[2] == pytest.approx(50.0)
    assert target.speed == pytest.approx(
        np.hypot(4.0, -2.0)
    )


def test_circular_motion_holds_radius_and_speed():
    radius = 40.0
    rate = 0.1

    target = SimTarget(
        name="t",
        label="drone",
        position=(100.0, 100.0, 60.0),
        motion=CircularMotion(
            radius_m=radius, angular_rate_rad_s=rate
        ),
    )

    for _ in range(20):
        target.advance(0.1)

    # the first update anchors the orbit one radius west of the start
    centre = (100.0 - radius, 100.0)

    measured_radius = float(
        np.hypot(
            target.position[0] - centre[0],
            target.position[1] - centre[1],
        )
    )

    assert measured_radius == pytest.approx(radius, abs=1e-6)
    assert target.speed == pytest.approx(radius * rate, abs=1e-6)
    assert target.position[2] == pytest.approx(60.0)


def test_sinusoidal_motion_weaves_around_its_heading():
    forward = 18.0
    lateral = 5.0
    frequency = 0.1

    target = SimTarget(
        name="t",
        label="drone",
        position=(0.0, 0.0, 80.0),
        motion=SinusoidalMotion(
            forward_speed_mps=forward,
            lateral_speed_mps=lateral,
            frequency_hz=frequency,
            heading_deg=180.0,
        ),
    )

    max_offset = 0.0

    for _ in range(400):
        target.advance(0.05)
        # heading is due west, so lateral offset is the north component
        max_offset = max(max_offset, abs(target.position[1]))

    # integrated lateral speed is bounded by 2 * amplitude / angular rate
    bound = 2.0 * lateral / (2.0 * np.pi * frequency)

    assert max_offset > 1.0
    assert max_offset <= bound + 1e-6
    assert target.speed <= forward + lateral + 1e-9


def test_random_walk_is_reproducible_and_speed_limited():
    def build() -> SimTarget:
        return SimTarget(
            name="t",
            label="drone",
            position=(300.0, 300.0, 70.0),
            velocity=(1.0, 0.0, 0.0),
            motion=RandomWalkMotion(
                max_speed_mps=8.0,
                acceleration_noise=1.2,
                containment_radius_m=250.0,
                centre=(300.0, 300.0, 70.0),
                seed=42,
            ),
        )

    first = build()
    second = build()

    for _ in range(100):
        first.advance(0.1)
        second.advance(0.1)

        assert first.speed <= 8.0 + 1e-9

    assert first.position == pytest.approx(second.position)
    assert first.distance_travelled_m == pytest.approx(
        second.distance_travelled_m
    )


def test_truth_record_counts_track_fragmentation():
    record = TargetTruthRecord(target="contact-1", label="drone")

    record.observe("T-1", 5.0, 1.0)
    record.observe("T-1", 7.0, 1.1)
    record.observe("T-2", 9.0, 1.2)

    assert record.fragment_count == 2
    assert record.mean_error_m == pytest.approx(7.0)
    assert record.max_error_m == pytest.approx(9.0)
    assert record.first_tracked_s == pytest.approx(1.0)


def test_evasive_scenario_is_registered():
    assert "evasive" in SCENARIO_NAMES

    scenario = get_scenario("evasive")

    assert len(scenario.targets) == 3
    assert all(target.motion is not None for target in scenario.targets)


def test_unknown_scenario_is_rejected():
    with pytest.raises(ValueError):
        get_scenario("no-such-scenario")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mode": "turbo"},
        {"operator": "maybe"},
        {"designate": "everything"},
    ],
)
def test_invalid_runner_configuration_is_rejected(kwargs):
    with pytest.raises(ValueError):
        SimulationRunner(get_scenario("intruder"), **kwargs)


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------


def test_look_at_extrinsics_are_a_valid_rotation():
    extrinsics = SensorExtrinsics.from_look_at(
        position=(0.0, 0.0, 10.0),
        target=(100.0, 50.0, 40.0),
    )

    assert np.allclose(extrinsics.R @ extrinsics.R.T, np.eye(3))
    assert abs(float(np.linalg.det(extrinsics.R)) - 1.0) < 1e-12

    forward = extrinsics.R @ np.array([0.0, 0.0, 1.0])
    expected = np.array([100.0, 50.0, 30.0])
    expected /= np.linalg.norm(expected)

    assert np.allclose(forward, expected)


def test_camera_projection_round_trips_to_the_true_bearing():
    extrinsics = SensorExtrinsics.from_look_at(
        position=(40.0, 0.0, 8.0),
        target=(400.0, 240.0, 85.0),
    )
    camera = SimulatedGroundCamera(
        "camera_01",
        extrinsics,
        PinholeIntrinsics(fx=1200.0, fy=1200.0, cx=960.0, cy=540.0),
    )

    target = (760.0, 420.0, 85.0)
    pixel = camera.enu_to_pixel(target)

    assert pixel is not None

    bearing = camera.pixel_to_bearing(*pixel)
    direction = np.array(target) - extrinsics.position
    direction /= np.linalg.norm(direction)

    assert float(np.dot(bearing, direction)) > 0.999


def test_camera_rejects_points_behind_it():
    extrinsics = SensorExtrinsics.from_look_at(
        position=(0.0, 0.0, 0.0),
        target=(100.0, 0.0, 0.0),
    )
    camera = SimulatedGroundCamera(
        "camera_01",
        extrinsics,
        PinholeIntrinsics(fx=1000.0, fy=1000.0, cx=960.0, cy=540.0),
    )

    assert camera.enu_to_pixel((-100.0, 0.0, 0.0)) is None


# ---------------------------------------------------------------------------
# fusion coherence
# ---------------------------------------------------------------------------


def _detection(
    sensor_id: str,
    position: tuple[float, float, float],
    label: str = "drone",
) -> Detection3D:
    return Detection3D(
        sensor_id=sensor_id,
        timestamp_utc=0.0,
        label=label,
        confidence=0.9,
        x=position[0],
        y=position[1],
        z=position[2],
    )


def test_one_object_seen_by_several_sensors_is_one_track():
    manager = TrackManager(confirmation_count=3, dt=0.1)
    engine = FusionEngine(
        track_manager=manager, dt=0.1, gate_threshold=100.0
    )

    for cycle in range(12):
        x = 200.0 + cycle * 2.0

        engine.process_cycle(
            [
                _detection("radar", (x, 100.0, 60.0)),
                _detection("camera", (x + 3.0, 98.0, 61.0)),
                _detection("acoustic", (x - 6.0, 105.0, 57.0)),
            ]
        )

    assert len(manager.tracks) == 1

    track = next(iter(manager.tracks.values()))
    assert track.contributing_sensors == {
        "radar",
        "camera",
        "acoustic",
    }


def test_coasting_track_is_reacquired_instead_of_duplicated():
    manager = TrackManager(confirmation_count=2, dt=0.1)
    engine = FusionEngine(
        track_manager=manager, dt=0.1, gate_threshold=100.0
    )

    for cycle in range(4):
        engine.process_cycle(
            [_detection("radar", (100.0 + cycle, 0.0, 30.0))]
        )

    track_id = next(iter(manager.tracks))
    assert manager.tracks[track_id].status == TrackStatus.CONFIRMED

    # a cycle with no detection makes the track coast
    engine.process_cycle([])
    assert manager.tracks[track_id].status == TrackStatus.COASTING

    for cycle in range(3):
        engine.process_cycle(
            [_detection("radar", (104.0 + cycle, 0.0, 30.0))]
        )

    assert len(manager.tracks) == 1
    assert manager.tracks[track_id].status == TrackStatus.CONFIRMED


def test_iff_beacon_identifies_a_cooperative_track():
    manager = TrackManager(confirmation_count=2, dt=0.1)
    engine = FusionEngine(
        track_manager=manager, dt=0.1, gate_threshold=100.0
    )

    registry = FriendlyRegistry()
    registry.register(
        "asset-alpha",
        "SIM-1",
        DroneRole.THIRD_PARTY,
        IffStatus.FRIENDLY_AEGIS,
        shared_secret="secret",
    )

    engine._iff_classifier = IffClassifier(registry)

    detection = _detection("radar", (100.0, 100.0, 50.0))
    detection.metadata["beacon"] = generate_beacon(
        "asset-alpha", "secret", 100.0, 100.0, 50.0
    )

    engine.process_cycle([detection])

    track = next(iter(manager.tracks.values()))
    assert track.iff_status == IffStatus.FRIENDLY_AEGIS


def _beacon_engine():
    manager = TrackManager(confirmation_count=2, dt=0.1)

    registry = FriendlyRegistry()
    registry.register(
        "asset-alpha",
        "SIM-1",
        DroneRole.THIRD_PARTY,
        IffStatus.FRIENDLY_AEGIS,
        shared_secret="secret",
    )

    engine = FusionEngine(
        track_manager=manager,
        iff_classifier=IffClassifier(registry),
        dt=0.1,
        gate_threshold=100.0,
    )

    return manager, engine


def _beacon_detection(x: float = 100.0) -> Detection3D:
    detection = _detection("rf", (x, 100.0, 50.0))
    detection.metadata["beacon"] = generate_beacon(
        "asset-alpha", "secret", x, 100.0, 50.0
    )
    return detection


def test_beacon_upgrades_a_track_identified_at_birth():
    """Identification must not depend on which sensor created the track."""

    manager, engine = _beacon_engine()

    # born from a sensor that carried no beacon
    engine.process_cycle([_detection("radar", (100.0, 100.0, 50.0))])

    track = next(iter(manager.tracks.values()))
    assert track.iff_status is IffStatus.UNKNOWN

    # a later beacon on the same track must promote it
    engine.process_cycle([_beacon_detection(101.0)])

    assert len(manager.tracks) == 1
    assert track.iff_status is IffStatus.FRIENDLY_AEGIS


def test_beacon_does_not_clear_a_hostile_designation():
    manager, engine = _beacon_engine()

    engine.process_cycle([_detection("radar", (100.0, 100.0, 50.0))])

    track = next(iter(manager.tracks.values()))
    track.iff_status = IffStatus.HOSTILE

    engine.process_cycle([_beacon_detection(101.0)])

    assert track.iff_status is IffStatus.HOSTILE


# ---------------------------------------------------------------------------
# end-to-end simulation
# ---------------------------------------------------------------------------


def _close_intruder_scenario() -> Scenario:
    """An uncooperative contact already inside the protected airspace."""

    return Scenario(
        name="test-close-intruder",
        description="intruder inside the zone, close to the interceptor",
        duration_s=8.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(150.0, 100.0, 70.0),
                velocity=(-6.0, -4.0, 0.0),
            )
        ],
    )


def _close_friendly_scenario() -> Scenario:
    """A cooperative contact in the same place, with a valid beacon."""

    return Scenario(
        name="test-close-friendly",
        description="beacon-authenticated friendly inside the zone",
        duration_s=4.0,
        targets=[
            SimTarget(
                name="asset-alpha",
                label="drone",
                position=(150.0, 100.0, 70.0),
                velocity=(-6.0, -4.0, 0.0),
                beacon_secret="test-asset-secret",
            )
        ],
    )


async def test_designated_intruder_is_engaged_and_resolved():
    runner = SimulationRunner(
        _close_intruder_scenario(),
        mode="supervised",
        operator="approve",
        designate="zone",
    )

    report = await runner.run(8.0)

    assert report.tracks_confirmed >= 1
    assert report.engagement_states.get("success") == 1
    assert report.identified_as_hostile()

    # tracking metrics are measured against the scripted ground truth
    assert report.metrics is not None
    assert report.metrics.fragmentation == pytest.approx(1.0)
    assert report.metrics.mean_position_error_m < 25.0

    assert len(report.metrics.intercepts) == 1
    intercept = report.metrics.intercepts[0]

    assert intercept.target == "contact-1"
    assert intercept.reached_range is True
    assert intercept.minimum_range_m is not None
    assert intercept.minimum_range_m <= intercept.engagement_range_m
    assert intercept.duration_s is not None
    assert intercept.duration_s > 0.0


async def test_sensor_loss_blocks_designation_and_engagement():
    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["degradation"] = {
        "minimum_sensors_for_engagement": 2,
        "minimum_sensors_for_designation": 2,
        "minimum_sensors_for_tasking": 1,
        "sensor_grace_s": 0.0,
    }

    runner = SimulationRunner(
        _close_intruder_scenario(),
        mode="supervised",
        operator="approve",
        designate="zone",
        config=SystemConfig.from_dict(document),
    )

    async def _injected_failure():
        raise RuntimeError("injected sensor failure")

    # A sensor that fails to open never reports a heartbeat, so it is
    # unhealthy from the first cycle — patch open as well as poll, since
    # a successful open marks the sensor healthy again.
    sensor = runner.components.sensors[0]
    sensor.open = _injected_failure
    sensor.poll = _injected_failure

    report = await runner.run(4.0)

    assert report.autonomy["level"] == "REDUCED"
    assert report.iff_counts.get("hostile", 0) == 0
    assert report.engagement_states == {}


async def test_operating_volume_breach_takes_the_vehicle_out():
    document = json.loads(
        Path("configs/runtime.json").read_text(encoding="utf-8")
    )
    document["operating_volume"] = {
        "name": "ops",
        "vertices": [
            [-300.0, -300.0],
            [300.0, -300.0],
            [300.0, 300.0],
            [-300.0, 300.0],
        ],
        "min_altitude_m": 0.0,
        "max_altitude_m": 300.0,
    }

    runner = SimulationRunner(
        _close_intruder_scenario(),
        mode="supervised",
        operator="approve",
        designate="zone",
        config=SystemConfig.from_dict(document),
    )

    # fault injection: the interceptor is far outside the operating volume
    runner.components.drones["interceptor_01"].inner._x = 5000.0

    report = await runner.run(3.0)

    conditions = {
        event["condition"] for event in report.failsafe_events
    }

    assert "geofence_breach" in conditions
    assert report.engagement_states == {}


async def test_battery_failsafe_takes_the_interceptor_out_of_the_fight():
    runner = SimulationRunner(
        _close_intruder_scenario(),
        mode="supervised",
        operator="approve",
        designate="zone",
    )

    interceptor = runner.components.drones["interceptor_01"]

    # fault injection: the adapter reports a critical battery
    interceptor.inner.battery_pct = 5.0

    report = await runner.run(4.0)

    assert report.failsafe_events

    actions = {event["action"] for event in report.failsafe_events}

    assert "land" in actions

    assert (
        runner.components.authority.get("interceptor_01").value
        == "safe"
    )

    # it was taken out before it could be tasked
    assert report.engagement_states == {}


async def test_friendly_is_identified_and_never_engaged():
    runner = SimulationRunner(
        _close_friendly_scenario(),
        mode="supervised",
        operator="approve",
        designate="zone",
    )

    report = await runner.run(4.0)

    assert report.iff_counts.get("friendly_aegis") == 1
    assert report.engagement_states == {}


async def test_advisory_mode_produces_no_engagements():
    runner = SimulationRunner(
        _close_intruder_scenario(),
        mode="advisory",
        operator="approve",
        designate="zone",
    )

    report = await runner.run(3.0)

    assert report.tracks_total >= 1
    assert report.engagement_states == {}
    assert report.cycles > 0


async def test_simulation_stops_after_the_requested_duration():
    runner = SimulationRunner(
        get_scenario("intruder"),
        mode="advisory",
    )

    report = await runner.run(1.0)

    assert 0.5 <= report.simulated_duration_s <= 3.0
    assert report.cycles >= 5
    assert not runner.runtime.is_running


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------


def test_cli_runs_a_short_scenario_and_writes_a_report(tmp_path):
    report_path = tmp_path / "report.json"

    exit_code = cli_main(
        [
            "--scenario",
            "intruder",
            "--mode",
            "advisory",
            "--duration",
            "1.5",
            "--log-level",
            "ERROR",
            "--json-out",
            str(report_path),
        ]
    )

    assert exit_code == 0
    assert report_path.is_file()

    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["scenario"] == "intruder"
    assert payload["mode"] == "advisory"
    assert payload["cycles"] > 0
    assert "tracks" in payload


def test_cli_rejects_an_unknown_scenario():
    # argparse rejects an invalid choice before the runner is built
    with pytest.raises(SystemExit):
        cli_main(
            ["--scenario", "does-not-exist", "--log-level", "ERROR"]
        )
