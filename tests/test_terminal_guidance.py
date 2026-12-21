"""Camera-only sentinel lock, ROE gate, and two-tier terminal guidance."""

import math
import time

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
from aegis.runtime.triangulation import CameraBearing


# ---------------------------------------------------------------------------
# MAVLink test transport
# ---------------------------------------------------------------------------


class RecordingLink:
    def __init__(self, state: MavlinkTelemetry | None = None):
        self.commands: list[tuple[int, tuple]] = []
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

    def command_long(self, command, params):
        self.commands.append((command, tuple(params)))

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


async def test_interceptor_holds_until_engagement_is_approved():
    fleet = FleetManager()
    drone = _native_interceptor()
    fleet.register(drone)

    authority = AuthorityRegistry()
    authority.register("interceptor_01")
    authority.grant("interceptor_01", reason="test")

    manager = EngagementManager(fleet)
    track = _track()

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


async def test_edge_pn_responds_to_los_rate_and_enforces_floor():
    drone = _native_interceptor()
    intrinsics = PinholeIntrinsics(500.0, 500.0, 320.0, 240.0)
    edge = EdgeTerminalController(drone, intrinsics)

    edge.receive_cue(_cue(min_altitude_enu=60.0), now_monotonic=0.0)

    # first frame: straight ahead, vehicle already above the floor
    first = await edge.update(
        320.0, 240.0, 0.02, _telemetry(z=70.0)
    )
    assert first == pytest.approx((0.0, 0.0, 0.0))

    # offset pixel creates LOS motion -> non-zero PN acceleration
    second = await edge.update(
        420.0, 240.0, 0.04, _telemetry(z=70.0)
    )
    assert second is not None
    assert max(abs(component) for component in second) > 1e-6

    # below the cue floor, the vertical command must lift to the floor
    edge.receive_cue(_cue(min_altitude_enu=80.0), now_monotonic=2.0)
    edge.revoke_cue()
    edge.receive_cue(_cue(min_altitude_enu=80.0), now_monotonic=2.0)
    low = await edge.update(
        320.0, 240.0, 2.02, _telemetry(z=50.0)
    )
    assert low is not None
    assert low[2] > 0.0
