"""Camera-only sentinel lock, ROE gate, and two-tier terminal guidance."""

import asyncio
import json
import logging
import math
import time
from pathlib import Path

import pytest

from aegis.core.pinhole import PinholeIntrinsics
from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
    DroneState,
    DroneTelemetry,
    EngagementState,
    IffStatus,
    TrackStatus,
    UnifiedTrack,
)
from aegis.edge.terminal_guidance import (
    EdgeTerminalController,
    optical_to_enu,
)
from aegis.engagement.manager import EngagementManager
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.fleet.adapters.mavlink import (
    MAV_CMD_USER_1,
    MAV_CMD_USER_2,
    MAVLinkDrone,
    MavlinkTelemetry,
    PyMavlinkLink,
)
from aegis.fleet.authority import (
    AuthorityDenied,
    AuthorityGuard,
    AuthorityRegistry,
)
from aegis.fleet.fleet_manager import FleetManager, TaskType
from aegis.fleet.interceptor_controller import InterceptorController
from aegis.fleet.models import (
    GuidancePhase,
    TerminalPursuitCue,
)
from aegis.fleet.sentinel_controller import SentinelController
from aegis.fleet.task_assigner import TaskAssigner
from aegis.runtime.composition import build_system
from aegis.runtime.config import SystemConfig
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.simulator import SimulationRunner
from aegis.runtime.triangulation import CameraBearing


# ---------------------------------------------------------------------------
# MAVLink test transport
# ---------------------------------------------------------------------------


class RecordingLink:
    def __init__(self, state: MavlinkTelemetry | None = None):
        self.commands: list[tuple[int, tuple]] = []
        self.command_components: list[int | None] = []
        self.setpoints: list[dict] = []
        self.velocity_setpoints: list[dict] = []
        self.state = state or MavlinkTelemetry(
            heartbeat_age_s=0.0,
            gps_fix=3,
            north_m=0.0,
            east_m=0.0,
            down_m=-50.0,
            armed=True,
            battery_pct=80.0,
        )

    def command_long(self, command, params, target_component=None):
        self.commands.append((command, tuple(params)))
        self.command_components.append(target_component)

    def position_target_ned(
        self, north_m, east_m, down_m, vn, ve, vd, yaw_deg
    ):
        self.setpoints.append(
            {
                "north": north_m,
                "east": east_m,
                "down": down_m,
                "vn": vn,
                "ve": ve,
                "vd": vd,
                "yaw": yaw_deg,
            }
        )

    def velocity_target_ned(self, vn, ve, vd, yaw_deg):
        self.velocity_setpoints.append(
            {
                "vn": vn,
                "ve": ve,
                "vd": vd,
                "yaw": yaw_deg,
            }
        )

    def telemetry(self):
        return self.state

    def close(self):
        pass


def _mavlink_drone(
    role: DroneRole,
    link: RecordingLink,
    drone_id: str = "interceptor_01",
) -> MAVLinkDrone:
    capabilities = (
        Capability.RF_JAMMER
        if role is DroneRole.INTERCEPTOR
        else Capability.EO_CAMERA
    )
    return MAVLinkDrone(
        drone_id,
        "A-001" if role is DroneRole.INTERCEPTOR else "S-001",
        role,
        capabilities,
        link=link,
    )


async def test_mavlink_vehicle_works_with_controllers_and_velocity():
    link = RecordingLink()
    drone = _mavlink_drone(DroneRole.INTERCEPTOR, link)
    await drone.connect()

    assert not hasattr(drone, "_x")

    fleet = FleetManager()
    fleet.register(drone)

    track = UnifiedTrack(
        track_id="T-1",
        x=300.0,
        y=0.0,
        z=60.0,
        vx=0.0,
        vy=0.0,
        vz=0.0,
        iff_status=IffStatus.HOSTILE,
        threat_score=0.8,
        status=TrackStatus.CONFIRMED,
    )

    fleet.assign_task(
        "interceptor_01",
        TaskType.ENGAGE,
        target_id=track.track_id,
        countermeasure=CountermeasureType.RF_JAM,
    )

    controller = InterceptorController(fleet, handoff_range_m=20.0)
    await controller.execute_task("interceptor_01", {track.track_id: track})

    # telemetry was read (50 m up), so a position setpoint was streamed
    assert link.setpoints
    assert link.setpoints[-1]["down"] == pytest.approx(-60.0, abs=60.0)

    # velocity setpoints are ENU -> NED and no speed command is sent for them
    before = len(link.commands)
    await drone.send_velocity_enu(1.0, 2.0, 3.0)
    await drone.send_velocity_enu(
        1.0, 0.0, 0.0, yaw_deg=90.0
    )
    assert len(link.velocity_setpoints) == 2
    assert link.velocity_setpoints[0]["vn"] == pytest.approx(2.0)
    assert link.velocity_setpoints[0]["ve"] == pytest.approx(1.0)
    assert link.velocity_setpoints[0]["vd"] == pytest.approx(-3.0)
    assert link.velocity_setpoints[1]["yaw"] == pytest.approx(90.0)
    assert len(link.commands) == before

    # sentinel with the same transport works too
    sentinel_link = RecordingLink(
        MavlinkTelemetry(
            heartbeat_age_s=0.0,
            gps_fix=3,
            north_m=0.0,
            east_m=0.0,
            down_m=-50.0,
        )
    )
    sentinel = _mavlink_drone(
        DroneRole.SENTINEL, sentinel_link, "sentinel_01"
    )
    await sentinel.connect()
    sentinel_fleet = FleetManager()
    sentinel_fleet.register(sentinel)
    sentinel_fleet.assign_task(
        "sentinel_01",
        TaskType.INVESTIGATE,
        target_id=track.track_id,
    )
    await SentinelController(sentinel_fleet).execute_task(
        "sentinel_01", {track.track_id: track}
    )
    assert sentinel_link.setpoints


async def test_mavlink_attitude_is_reported_in_degrees():
    class Attitude:
        def get_type(self):
            return "ATTITUDE"

        roll = 0.5
        pitch = -0.25
        yaw = math.pi

    link = PyMavlinkLink.__new__(PyMavlinkLink)
    link._telemetry = MavlinkTelemetry()
    link._handle(Attitude())

    assert link._telemetry.roll_deg == pytest.approx(
        math.degrees(0.5)
    )
    assert link._telemetry.pitch_deg == pytest.approx(
        math.degrees(-0.25)
    )
    assert link._telemetry.heading_deg == pytest.approx(180.0)


# ---------------------------------------------------------------------------
# engagement approval and authority
# ---------------------------------------------------------------------------


def _native_interceptor():
    return AegisNativeDrone(
        "interceptor_01",
        "I-001",
        DroneRole.INTERCEPTOR,
        Capability.RF_JAMMER | Capability.NET_LAUNCHER,
        home_x=0.0,
        home_y=0.0,
        home_z=50.0,
    )


def _track(**kwargs) -> UnifiedTrack:
    data = dict(
        track_id="T-1",
        x=10.0,
        y=0.0,
        z=50.0,
        vx=-1.0,
        vy=0.0,
        vz=0.0,
        iff_status=IffStatus.HOSTILE,
        threat_score=0.8,
        status=TrackStatus.CONFIRMED,
    )
    data.update(kwargs)
    return UnifiedTrack(**data)


async def test_ground_guided_interceptor_completes_in_mid_course():
    config = SystemConfig.from_file(
        Path("configs/bamako-swarm-sim.json")
    )
    components = build_system(config)
    controller = components.interceptor_controller

    assert controller.handoff_range_for("interceptor_2") == (
        pytest.approx(0.0)
    )
    assert controller.engagement_speed_for("interceptor_2") == (
        pytest.approx(38.0)
    )

    components.authority.grant(
        "interceptor_2", reason="ground-guided test"
    )
    track = _track(
        track_id="T-GG",
        x=60.0,
        y=0.0,
        z=20.0,
        vx=0.0,
        vy=0.0,
        vz=0.0,
    )
    record = components.engagements.queue(
        track,
        "interceptor_2",
        CountermeasureType.RF_JAM,
    )
    components.engagements.approve(
        record.engagement_id, operator="alice"
    )
    components.fleet.assign_task(
        "interceptor_2",
        TaskType.ENGAGE,
        target_id=track.track_id,
        countermeasure=CountermeasureType.RF_JAM,
    )
    drone = components.drones["interceptor_2"]

    await controller.execute_task(
        "interceptor_2", {track.track_id: track}
    )

    assert controller.guidance_phase["interceptor_2"] is (
        GuidancePhase.MID_COURSE
    )
    assert track.engagement_state is not EngagementState.SUCCESS
    assert drone.terminal_cue is None

    track.x = 35.0
    track.y = 0.0
    track.z = 5.0

    await controller.execute_task(
        "interceptor_2", {track.track_id: track}
    )

    assert controller.guidance_phase["interceptor_2"] is (
        GuidancePhase.MID_COURSE
    )
    assert track.engagement_state is EngagementState.SUCCESS
    assert drone.terminal_cue is None
    assert getattr(drone, "edge_controller", None) is None


async def test_interceptor_holds_until_engagement_is_approved():
    fleet = FleetManager()
    drone = _native_interceptor()
    fleet.register(drone)

    authority = AuthorityRegistry()
    authority.register("interceptor_01")
    authority.grant("interceptor_01", reason="test")

    manager = EngagementManager(fleet)
    track = _track(x=30.0)

    record = manager.queue(
        track, "interceptor_01", CountermeasureType.RF_JAM
    )
    pending = manager.get_active()[0]
    pending.state = EngagementState.AWAITING_HUMAN
    track.engagement_state = EngagementState.QUEUED

    fleet.assign_task(
        "interceptor_01",
        TaskType.ENGAGE,
        target_id=track.track_id,
        countermeasure=CountermeasureType.RF_JAM,
    )

    controller = InterceptorController(
        fleet,
        handoff_range_m=40.0,
        authority=authority,
        engagement_manager=manager,
    )

    await controller.execute_task(
        "interceptor_01", {track.track_id: track}
    )

    assert controller.guidance_phase.get(
        "interceptor_01"
    ) is not GuidancePhase.TERMINAL_HANDOFF
    assert drone.terminal_cue is None
    assert track.engagement_state is not EngagementState.SUCCESS
    assert drone.current_state is not DroneState.ENGAGING

    manager.approve(record.engagement_id, operator="alice")
    track.engagement_state = EngagementState.APPROVED

    await controller.execute_task(
        "interceptor_01", {track.track_id: track}
    )

    assert controller.guidance_phase[
        "interceptor_01"
    ] is GuidancePhase.TERMINAL_HANDOFF
    assert drone.terminal_cue is not None
    assert drone.terminal_cue.track_id == track.track_id
    assert drone.terminal_cue.closing_speed_mps == pytest.approx(
        1.0, abs=0.1
    )

    # losing authority revokes any active terminal cue
    authority.take_safe("interceptor_01", reason="test")
    await controller.execute_task(
        "interceptor_01", {track.track_id: track}
    )
    assert drone.terminal_cue is None
    assert controller.guidance_phase[
        "interceptor_01"
    ] is GuidancePhase.ABORTED


async def _terminal_handoff_context():
    fleet = FleetManager()
    drone = _native_interceptor()
    fleet.register(drone)

    authority = AuthorityRegistry()
    authority.register("interceptor_01")
    authority.grant("interceptor_01", reason="test")

    manager = EngagementManager(fleet)
    track = _track(x=30.0)
    record = manager.queue(
        track, "interceptor_01", CountermeasureType.RF_JAM
    )
    manager.approve(record.engagement_id, operator="alice")
    track.engagement_state = EngagementState.APPROVED
    fleet.assign_task(
        "interceptor_01",
        TaskType.ENGAGE,
        target_id=track.track_id,
        countermeasure=CountermeasureType.RF_JAM,
    )
    controller = InterceptorController(
        fleet,
        handoff_range_m=40.0,
        authority=authority,
        engagement_manager=manager,
    )
    await controller.execute_task(
        "interceptor_01", {track.track_id: track}
    )
    assert controller.guidance_phase[
        "interceptor_01"
    ] is GuidancePhase.TERMINAL_HANDOFF
    assert drone.terminal_cue is not None
    return drone, track, controller


async def test_terminal_handoff_coasts_within_grace_and_resumes(
    caplog,
):
    caplog.set_level(
        logging.WARNING,
        logger="aegis.fleet.interceptor_controller",
    )
    drone, track, controller = await _terminal_handoff_context()

    assert controller.coast_grace_cycles == 3

    initial_cue = drone.terminal_cue
    assert initial_cue is not None
    assert initial_cue.target_enu_pos == pytest.approx(
        (30.0, 0.0, 50.0)
    )

    for cycles, track_x in ((1, 28.0), (2, 26.0)):
        track.status = TrackStatus.COASTING
        track.x = track_x

        await controller.execute_task(
            "interceptor_01", {track.track_id: track}
        )

        assert controller.guidance_phase[
            "interceptor_01"
        ] is GuidancePhase.TERMINAL_HANDOFF
        assert drone.terminal_cue is initial_cue
        assert controller._consecutive_coast_cycles[
            "interceptor_01"
        ] == cycles

    assert "terminal guidance aborted" not in caplog.text

    track.status = TrackStatus.CONFIRMED
    track.x = 24.0

    await controller.execute_task(
        "interceptor_01", {track.track_id: track}
    )

    assert controller.guidance_phase[
        "interceptor_01"
    ] is GuidancePhase.TERMINAL_HANDOFF
    assert drone.terminal_cue is not None
    assert drone.terminal_cue is not initial_cue
    assert drone.terminal_cue.target_enu_pos == pytest.approx(
        (24.0, 0.0, 50.0)
    )
    assert (
        controller._consecutive_coast_cycles.get(
            "interceptor_01", 0
        )
        == 0
    )
    assert "terminal guidance aborted" not in caplog.text


async def test_terminal_handoff_aborts_after_coast_grace_expires(
    caplog,
):
    caplog.set_level(
        logging.WARNING,
        logger="aegis.fleet.interceptor_controller",
    )
    drone, track, controller = await _terminal_handoff_context()

    for cycles in range(1, 4):
        track.status = TrackStatus.COASTING
        await controller.execute_task(
            "interceptor_01", {track.track_id: track}
        )

        assert controller.guidance_phase[
            "interceptor_01"
        ] is GuidancePhase.TERMINAL_HANDOFF
        assert drone.terminal_cue is not None
        assert controller._consecutive_coast_cycles[
            "interceptor_01"
        ] == cycles

    track.status = TrackStatus.COASTING
    await controller.execute_task(
        "interceptor_01", {track.track_id: track}
    )

    assert controller.guidance_phase[
        "interceptor_01"
    ] is GuidancePhase.ABORTED
    assert drone.terminal_cue is None
    assert "interceptor_01" not in (
        controller._consecutive_coast_cycles
    )
    assert "terminal guidance aborted" in caplog.text
    assert "coasting" in caplog.text


async def test_terminal_handoff_aborts_immediately_on_deleted(
    caplog,
):
    caplog.set_level(
        logging.WARNING,
        logger="aegis.fleet.interceptor_controller",
    )
    drone, track, controller = await _terminal_handoff_context()

    track.status = TrackStatus.DELETED
    await controller.execute_task(
        "interceptor_01", {track.track_id: track}
    )

    assert controller.guidance_phase[
        "interceptor_01"
    ] is GuidancePhase.ABORTED
    assert drone.terminal_cue is None
    assert "terminal guidance aborted" in caplog.text
    assert "deleted" in caplog.text


# ---------------------------------------------------------------------------
# sentinel cooperative lock
# ---------------------------------------------------------------------------


async def test_sentinel_camera_confirms_and_dispatches_interceptor():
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
    interceptor = AegisNativeDrone(
        "interceptor_01",
        "I-001",
        DroneRole.INTERCEPTOR,
        Capability.RF_JAMMER | Capability.NET_LAUNCHER,
        home_x=0.0,
        home_y=0.0,
        home_z=50.0,
    )
    fleet.register(sentinel)
    fleet.register(interceptor)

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

    calls = []

    async def observer(drone_id, telemetry, observed_track):
        calls.append(drone_id)
        dx = observed_track.x - telemetry.x
        dy = observed_track.y - telemetry.y
        dz = observed_track.z - telemetry.z
        length = math.sqrt(dx * dx + dy * dy + dz * dz)
        return CameraBearing(
            sensor_id=f"{drone_id}_gimbal",
            origin=(telemetry.x, telemetry.y, telemetry.z),
            direction=(
                dx / length,
                dy / length,
                dz / length,
            ),
            sigma_rad=0.003,
            timestamp_utc=time.time(),
        )

    controller = SentinelController(
        fleet, onboard_observer=observer
    )

    await controller.execute_task(
        "sentinel_01", {track.track_id: track}
    )

    assert calls == ["sentinel_01"]
    assert track.iff_status is IffStatus.HOSTILE
    assert "sentinel_01_gimbal" in track.contributing_sensors
    assert fleet.get_task("sentinel_01") is None

    assigner = TaskAssigner(fleet)
    assignments = await assigner.assign([track])

    assert assignments
    assert assignments[0][0] == "interceptor_01"
    assert assignments[0][2] is TaskType.ENGAGE


# ---------------------------------------------------------------------------
# edge terminal guidance
# ---------------------------------------------------------------------------


async def test_authority_guard_blocks_cueing_but_still_allows_revoke():
    drone = _native_interceptor()
    registry = AuthorityRegistry()
    registry.register("interceptor_01")
    guard = AuthorityGuard(drone, registry)
    cue = _cue()

    with pytest.raises(AuthorityDenied):
        await guard.send_terminal_cue(cue)

    with pytest.raises(AuthorityDenied):
        await guard.send_velocity_enu(1.0, 0.0, 0.0)

    # withdrawing a cue is a safety action, like abort or land
    await guard.revoke_terminal_cue()


async def test_task_assigner_reads_mavlink_telemetry():
    link = RecordingLink(
        MavlinkTelemetry(
            heartbeat_age_s=0.0,
            gps_fix=3,
            north_m=120.0,
            east_m=50.0,
            down_m=-60.0,
        )
    )
    drone = _mavlink_drone(DroneRole.INTERCEPTOR, link)
    await drone.connect()

    fleet = FleetManager()
    fleet.register(drone)

    track = _track(
        x=100.0,
        y=100.0,
        z=60.0,
        iff_status=IffStatus.HOSTILE,
    )

    assigner = TaskAssigner(fleet)
    assignments = await assigner.assign([track])

    assert assignments
    assert assignments[0][0] == "interceptor_01"
    assert assignments[0][2] is TaskType.ENGAGE
    task = fleet.get_task("interceptor_01")
    assert task is not None
    assert "countermeasure" in task.parameters


def _telemetry(**overrides) -> DroneTelemetry:
    data = dict(
        drone_id="interceptor_01",
        timestamp_utc=time.time(),
        x=0.0,
        y=0.0,
        z=70.0,
        vx=0.0,
        vy=0.0,
        vz=0.0,
        heading=0.0,
        roll=0.0,
        pitch=0.0,
    )
    data.update(overrides)
    return DroneTelemetry(**data)


def _cue(**overrides) -> TerminalPursuitCue:
    data = dict(
        track_id="T-1",
        target_enu_pos=(100.0, 0.0, 70.0),
        target_enu_vel=(0.0, 0.0, 0.0),
        closing_speed_mps=20.0,
        min_altitude_enu=60.0,
        grant_ttl_ms=500,
    )
    data.update(overrides)
    return TerminalPursuitCue(**data)


def test_optical_to_enu_respects_heading_and_level_axes():
    forward = optical_to_enu(
        (0.0, 0.0, 1.0),
        roll_deg=0.0,
        pitch_deg=0.0,
        heading_deg=90.0,
    )
    assert forward == pytest.approx((0.0, 1.0, 0.0))

    right = optical_to_enu(
        (1.0, 0.0, 0.0),
        roll_deg=0.0,
        pitch_deg=0.0,
        heading_deg=0.0,
    )
    assert right == pytest.approx((0.0, -1.0, 0.0))


async def test_native_velocity_command_supersedes_goto_target():
    drone = _native_interceptor()

    await drone.goto(100.0, 0.0, 50.0, speed=10.0)
    await drone.send_velocity_enu(1.0, 0.0, 0.0)

    assert drone._target_position is None
    assert drone._velocity_override == (1.0, 0.0, 0.0)

    drone._sim_step(0.02)
    assert drone._vx > 0.0


async def test_native_step_simulation_advances_exact_substeps():
    drone = _native_interceptor()
    await drone.suspend_simulation()
    await drone.connect()
    await drone.goto(100.0, 0.0, 50.0, speed=10.0)

    step_dts: list[float] = []
    original_step = drone._sim_step

    def record_step(dt: float) -> None:
        step_dts.append(dt)
        original_step(dt)

    drone._sim_step = record_step

    try:
        await drone.step_simulation(0.1)

        assert step_dts == pytest.approx([0.02] * 5)
        assert drone._x > 0.0
        assert drone.sim_clock_s == pytest.approx(0.1)
        # Manual stepping must not leave the wall-clock fallback running.
        assert drone._update_task is None
    finally:
        await drone.disconnect()


async def test_native_terminal_cue_uses_simulated_clock():
    drone = _native_interceptor()
    await drone.suspend_simulation()
    await drone.connect()

    try:
        await drone.step_simulation(0.2)
        await drone.send_terminal_cue(_cue())

        assert drone.sim_clock_s == pytest.approx(0.2)
        assert drone.terminal_cue is not None
        assert drone.terminal_cue.timestamp_monotonic == pytest.approx(
            drone.sim_clock_s
        )
        assert drone.edge_controller is not None
        assert drone.edge_controller.cue is not None
        assert (
            drone.edge_controller.cue.timestamp_monotonic
            == pytest.approx(drone.sim_clock_s)
        )

        # Wall-clock delay must not consume any part of the cue TTL.
        await asyncio.sleep(0.6)
        assert drone.sim_clock_s == pytest.approx(0.2)
        assert drone.edge_controller.is_cue_valid(
            drone.sim_clock_s
        )
    finally:
        await drone.disconnect()


async def test_step_simulation_takes_over_from_connected_wall_loop():
    drone = _native_interceptor()
    await drone.connect()
    assert drone._update_task is not None

    try:
        await drone.step_simulation(0.1)
        assert drone._update_task is None
        assert drone._manual_stepping is True
    finally:
        await drone.disconnect()


async def test_native_wall_clock_loop_remains_for_standalone_use():
    drone = _native_interceptor()
    await drone.connect()

    try:
        assert drone._update_task is not None
        await drone.goto(100.0, 0.0, 50.0, speed=10.0)
        await asyncio.sleep(0.2)
        assert drone._x > 0.0
    finally:
        await drone.disconnect()

    assert drone._update_task is None


async def test_simulation_runner_steps_native_drones_per_cycle():
    config = _camera_only_native_config()
    scenario = Scenario(
        name="deterministic-native",
        description="no targets; verify deterministic physics stepping",
        duration_s=0.5,
        targets=[],
    )
    runner = SimulationRunner(
        scenario,
        mode="advisory",
        operator="none",
        designate="none",
        config=config,
    )
    native_candidates = [
        SimulationRunner._native_drone(drone)
        for drone in runner.components.drones.values()
    ]
    native = [
        drone for drone in native_candidates if drone is not None
    ]
    assert native

    calls: dict[int, list[tuple[float, int]]] = {
        id(drone): [] for drone in native
    }

    for drone in native:
        original_step = drone.step_simulation

        async def record_step(
            dt: float,
            substeps: int = 5,
            *,
            _drone=drone,
            _original=original_step,
        ) -> None:
            calls[id(_drone)].append((dt, substeps))
            assert _drone._update_task is None
            await _original(dt, substeps)

        drone.step_simulation = record_step

    await runner.run(0.5)

    assert all(calls.values())
    for values in calls.values():
        assert all(
            dt == pytest.approx(0.1) and substeps == 5
            for dt, substeps in values
        )


async def test_edge_watchdog_stops_on_expiry_and_revoke():
    drone = _native_interceptor()
    intrinsics = PinholeIntrinsics(500.0, 500.0, 320.0, 240.0)
    edge = EdgeTerminalController(drone, intrinsics)

    cue = _cue()
    edge.receive_cue(cue, now_monotonic=0.0)

    first = await edge.update(
        320.0, 240.0, 0.02, _telemetry()
    )
    assert first is not None
    assert edge.state == "ACTIVE"

    expired = await edge.update(
        320.0, 240.0, 0.60, _telemetry()
    )
    assert expired is None
    assert edge.state == "IDLE"

    edge.receive_cue(cue, now_monotonic=1.0)
    edge.revoke_cue()
    assert await edge.update(
        320.0, 240.0, 1.02, _telemetry()
    ) is None


async def test_edge_drives_forward_closing_speed_with_zero_los_rate():
    drone = _native_interceptor()
    intrinsics = PinholeIntrinsics(500.0, 500.0, 320.0, 240.0)
    edge = EdgeTerminalController(
        drone,
        intrinsics,
        max_horizontal_speed_mps=20.0,
        cruise_speed_mps=15.0,
    )

    edge.receive_cue(
        _cue(closing_speed_mps=0.0),
        now_monotonic=0.0,
    )

    first = await edge.update(
        320.0, 240.0, 0.02, _telemetry(z=70.0)
    )
    assert first == pytest.approx((15.0, 0.0, 0.0))

    second = await edge.update(
        320.0, 240.0, 0.04, _telemetry(z=70.0)
    )
    assert second == pytest.approx((15.0, 0.0, 0.0))


async def test_edge_closing_speed_is_capped_by_max_speed():
    drone = _native_interceptor()
    intrinsics = PinholeIntrinsics(500.0, 500.0, 320.0, 240.0)
    edge = EdgeTerminalController(
        drone,
        intrinsics,
        max_horizontal_speed_mps=20.0,
        cruise_speed_mps=5.0,
    )

    edge.receive_cue(
        _cue(closing_speed_mps=100.0),
        now_monotonic=0.0,
    )

    command = await edge.update(
        320.0, 240.0, 0.02, _telemetry(z=70.0)
    )
    assert command == pytest.approx((20.0, 0.0, 0.0))


async def test_edge_pn_responds_to_los_rate_and_enforces_floor():
    drone = _native_interceptor()
    intrinsics = PinholeIntrinsics(500.0, 500.0, 320.0, 240.0)
    edge = EdgeTerminalController(drone, intrinsics)

    edge.receive_cue(_cue(min_altitude_enu=60.0), now_monotonic=0.0)

    # first frame: straight ahead, vehicle already above the floor; the
    # along-LOS closing channel drives forward even with zero LOS rate
    first = await edge.update(
        320.0, 240.0, 0.02, _telemetry(z=70.0)
    )
    assert first == pytest.approx((25.0, 0.0, 0.0))

    # offset pixel creates LOS motion -> non-zero PN acceleration
    second = await edge.update(
        420.0, 240.0, 0.04, _telemetry(z=70.0)
    )
    assert second is not None
    assert second[0] > 0.0
    assert max(abs(component) for component in second) > 1e-6

    # below the cue floor, the vertical command must lift to the floor
    edge.receive_cue(_cue(min_altitude_enu=80.0), now_monotonic=2.0)
    edge.revoke_cue()
    edge.receive_cue(_cue(min_altitude_enu=80.0), now_monotonic=2.0)
    low = await edge.update(
        320.0, 240.0, 2.02, _telemetry(z=50.0)
    )
    assert low is not None
    assert 0.0 < low[2] <= 8.0


# ---------------------------------------------------------------------------
# runtime wiring: MAVLink cue transport, config hierarchy, camera-only E2E
# ---------------------------------------------------------------------------


async def test_mavlink_terminal_cue_uses_user_commands():
    link = RecordingLink()
    drone = _mavlink_drone(DroneRole.INTERCEPTOR, link)
    await drone.connect()

    cue = TerminalPursuitCue(
        track_id="T-1",
        target_enu_pos=(100.0, 20.0, 70.0),
        target_enu_vel=(-6.0, -4.0, 0.0),
        closing_speed_mps=20.0,
        min_altitude_enu=60.0,
        grant_ttl_ms=500,
        timestamp_monotonic=1.0,
    )

    await drone.send_terminal_cue(cue)

    command, params = link.commands[-1]
    assert command == MAV_CMD_USER_1
    assert link.command_components[-1] == 191
    assert params[0] == pytest.approx(100.0)
    assert params[1] == pytest.approx(20.0)
    assert params[2] == pytest.approx(70.0)
    assert params[3] == pytest.approx(20.0)
    assert params[4] == pytest.approx(60.0)
    assert params[5] == pytest.approx(500.0)

    await drone.revoke_terminal_cue()

    command, params = link.commands[-1]
    assert command == MAV_CMD_USER_2
    assert link.command_components[-1] == 191
    assert params == (0.0,) * 7
    assert drone.terminal_cue is None


def test_every_shipped_config_hands_off_before_engaging():
    for name in (
        "runtime.json",
        "camera-only.json",
        "demo.json",
        "sitl.json",
    ):
        config = SystemConfig.from_file(
            Path("configs") / name
        )
        assert (
            config.controllers.handoff_range_m
            > config.controllers.engagement_range_m
        )


def _camera_only_native_config() -> SystemConfig:
    document = json.loads(
        Path("configs/camera-only.json").read_text(
            encoding="utf-8"
        )
    )

    # keep the camera-only sensor set but use the deterministic native
    # vehicles and a simulated camera so the test needs no PX4 or UDP feed
    document["sensors"] = [
        {
            "sensor_id": "camera_01",
            "sensor_type": "camera",
            "mount": "ground",
            "adapter": "simulated_camera",
            "position": [0.0, 0.0, 10.0],
            "look_at": [150.0, 100.0, 30.0],
            "intrinsics": [1200.0, 1200.0, 960.0, 540.0],
            "update_rate_hz": 30.0,
            "params": {
                "image_width": 1920,
                "image_height": 1080,
                "pixel_noise": 0.0,
            },
        }
    ]
    document["fleet"] = [
        {
            "drone_id": "sentinel_01",
            "asset_id": "S-001",
            "role": "sentinel",
            "adapter": "aegis_native",
            "capabilities": [
                "EO_CAMERA",
                "IR_CAMERA",
                "IFF_BEACON",
            ],
            "home": [50.0, 100.0, 0.0],
            "iff": {
                "status": "friendly_aegis",
                "secret": "camera-only-sentinel",
            },
            "params": {
                "takeoff_altitude_m": 30.0,
                "patrol_sector": [50.0, 100.0, 30.0],
            },
        },
        {
            "drone_id": "interceptor_01",
            "asset_id": "I-001",
            "role": "interceptor",
            "adapter": "aegis_native",
            "capabilities": [
                "RF_JAMMER",
                "NET_LAUNCHER",
                "EO_CAMERA",
            ],
            "home": [100.0, 50.0, 0.0],
            "iff": {
                "status": "friendly_aegis",
                "secret": "camera-only-interceptor",
            },
            "params": {"takeoff_altitude_m": 25.0},
        },
    ]

    return SystemConfig.from_dict(document)


async def test_camera_only_sentinel_lock_to_terminal_success():
    config = _camera_only_native_config()
    scenario = Scenario(
        name="live",
        description="camera-only sentinel handoff",
        duration_s=10.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(150.0, 100.0, 30.0),
                velocity=(-6.0, -4.0, 0.0),
            )
        ],
    )

    runner = SimulationRunner(
        scenario,
        mode="supervised",
        operator="none",
        designate="none",
        config=config,
    )

    assert (
        runner.components.sentinel_controller.onboard_observer
        is not None
    )

    task = asyncio.create_task(runner.run(10.0))
    phases: set[GuidancePhase] = set()
    approved_engagement = None

    try:
        while not task.done():
            await asyncio.sleep(0.02)
            phase = (
                runner.components.interceptor_controller
                .guidance_phase.get("interceptor_01")
            )
            if phase is not None:
                phases.add(phase)

            if approved_engagement is None:
                pending = (
                    runner.components.engagements.get_pending_approval()
                )
                if pending:
                    record = pending[0]
                    track = runner.components.track_manager.tracks.get(
                        record.track_id
                    )
                    assert track is not None
                    # the sentinel camera observer, not a scripted
                    # designation, promoted this track
                    assert track.iff_status is IffStatus.HOSTILE
                    assert (
                        "sentinel_01_gimbal"
                        in track.contributing_sensors
                    )
                    runner.engagement_callback.human_override.approve(
                        record.engagement_id, "alice"
                    )
                    approved_engagement = record.engagement_id

        report = await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert approved_engagement is not None
    assert report.engagement_states.get("success") == 1
    assert GuidancePhase.MID_COURSE in phases
    assert GuidancePhase.TERMINAL_HANDOFF in phases
