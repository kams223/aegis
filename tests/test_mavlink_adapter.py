"""Tests for the MAVLink adapter.

pymavlink is not needed: the adapter takes a transport, and these inject a
recording fake. That keeps the frame conversions, command encoding, and
authority interaction testable in CI while the real transport stays
behind :class:`PyMavlinkLink`.
"""

import asyncio
import math
from contextlib import contextmanager
from pathlib import Path

import pytest

from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
)
from aegis.fleet.adapters import mavlink as mavlink_module
from aegis.fleet.adapters.mavlink import (
    MAV_CMD_COMPONENT_ARM_DISARM,
    MAV_CMD_DO_CHANGE_SPEED,
    MAV_CMD_DO_SET_MODE,
    MAV_CMD_NAV_LAND,
    MAV_CMD_NAV_RETURN_TO_LAUNCH,
    MAV_CMD_NAV_TAKEOFF,
    MAV_CMD_USER_1,
    MAV_CMD_USER_2,
    MAVLinkDrone,
    MavlinkTelemetry,
    PyMavlinkLink,
    enu_to_ned,
    ned_to_enu,
)
from aegis.fleet.authority import (
    AuthorityDenied,
    AuthorityGuard,
    AuthorityRegistry,
)
from aegis.fleet.models import TerminalPursuitCue

DRONE_ID = "interceptor_01"


class FakeLink:
    """Records outbound traffic and returns a scripted telemetry state."""

    def __init__(self, telemetry: MavlinkTelemetry | None = None):
        self.commands: list[tuple[int, tuple]] = []
        self.command_components: list[int | None] = []
        self.setpoints: list[dict] = []
        self.closed = False
        self.state = telemetry or MavlinkTelemetry(
            heartbeat_age_s=0.1, gps_fix=3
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

    def telemetry(self):
        return self.state

    def close(self):
        self.closed = True


def _drone(link: FakeLink | None = None):
    fake = link or FakeLink()

    drone = MAVLinkDrone(
        DRONE_ID,
        "I-001",
        DroneRole.INTERCEPTOR,
        Capability.RF_JAMMER,
        connection="udp:127.0.0.1:14541",
        link=fake,
    )

    return drone, fake


async def _connected(link: FakeLink | None = None):
    drone, fake = _drone(link)
    await drone.connect()
    return drone, fake


# ---------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------


def test_frame_conversions_round_trip():
    east, north, up = 5.0, 10.0, 20.0

    ned = enu_to_ned(east, north, up)

    assert ned == (10.0, 5.0, -20.0)
    assert ned_to_enu(*ned) == (east, north, up)


# ---------------------------------------------------------------------------
# connection
# ---------------------------------------------------------------------------


async def test_connect_requires_a_heartbeat():
    drone, _ = _drone(
        FakeLink(MavlinkTelemetry(heartbeat_age_s=99.0))
    )

    with pytest.raises(ConnectionError):
        await drone.connect()

    assert drone.is_connected is False


async def test_connect_succeeds_with_a_recent_heartbeat():
    drone, _ = await _connected()

    assert drone.is_connected is True


async def test_commands_require_a_connection():
    drone, _ = _drone()

    with pytest.raises(ConnectionError):
        await drone.goto(1.0, 2.0, 3.0, 5.0)


async def test_disconnect_closes_the_link():
    drone, fake = await _connected()

    await drone.disconnect()

    assert fake.closed is True
    assert drone.is_connected is False


# ---------------------------------------------------------------------------
# telemetry
# ---------------------------------------------------------------------------


async def test_telemetry_is_converted_to_enu():
    state = MavlinkTelemetry(
        north_m=10.0,
        east_m=5.0,
        down_m=-20.0,
        vn_mps=1.0,
        ve_mps=2.0,
        vd_mps=-0.5,
        heading_deg=90.0,
        battery_pct=72.0,
        gps_fix=3,
        armed=True,
        heartbeat_age_s=0.1,
    )

    drone, _ = await _connected(FakeLink(state))
    telemetry = await drone.get_telemetry()

    assert telemetry.x == pytest.approx(5.0)
    assert telemetry.y == pytest.approx(10.0)
    assert telemetry.z == pytest.approx(20.0)
    assert telemetry.vx == pytest.approx(2.0)
    assert telemetry.vy == pytest.approx(1.0)
    assert telemetry.vz == pytest.approx(0.5)
    assert telemetry.battery_pct == pytest.approx(72.0)
    assert telemetry.gps_fix == 3
    assert telemetry.is_armed is True


async def test_stale_heartbeat_raises_on_telemetry():
    """The failsafe treats a raising adapter as a lost link."""

    drone, fake = await _connected()

    fake.state.heartbeat_age_s = 99.0

    with pytest.raises(ConnectionError):
        await drone.get_telemetry()


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


async def test_arm_and_disarm_send_the_arm_command():
    drone, fake = await _connected()

    await drone.arm()
    await drone.disarm()

    commands = [command for command, _ in fake.commands]

    assert commands == [
        MAV_CMD_COMPONENT_ARM_DISARM,
        MAV_CMD_COMPONENT_ARM_DISARM,
    ]
    assert fake.commands[0][1][0] == 1.0
    assert fake.commands[1][1][0] == 0.0


async def test_takeoff_carries_the_altitude():
    drone, fake = await _connected()

    await drone.takeoff(25.0)

    command, params = fake.commands[-1]

    assert command == MAV_CMD_NAV_TAKEOFF
    assert params[6] == pytest.approx(25.0)


async def test_terminal_cues_target_the_onboard_computer_component():
    drone, fake = await _connected()

    cue = TerminalPursuitCue(
        track_id="T-1",
        target_enu_pos=(10.0, 20.0, 30.0),
        target_enu_vel=(0.0, 0.0, 0.0),
        closing_speed_mps=12.0,
        min_altitude_enu=30.0,
        grant_ttl_ms=500,
        timestamp_monotonic=1.0,
    )

    await drone.send_terminal_cue(cue)
    assert fake.commands[-1][0] == MAV_CMD_USER_1
    assert fake.command_components[-1] == 191

    await drone.revoke_terminal_cue()
    assert fake.commands[-1][0] == MAV_CMD_USER_2
    assert fake.command_components[-1] == 191


async def test_return_to_home_and_land():
    drone, fake = await _connected()

    await drone.return_to_home()
    await drone.land()

    commands = [command for command, _ in fake.commands]

    assert commands == [
        MAV_CMD_NAV_RETURN_TO_LAUNCH,
        MAV_CMD_NAV_LAND,
    ]


async def test_goto_converts_enu_to_ned():
    drone, fake = await _connected()

    await drone.goto(5.0, 10.0, 20.0, 8.0)

    setpoint = fake.setpoints[-1]

    assert setpoint["north"] == pytest.approx(10.0)
    assert setpoint["east"] == pytest.approx(5.0)
    assert setpoint["down"] == pytest.approx(-20.0)
    assert setpoint["yaw"] is None


async def test_goto_requests_the_commanded_speed():
    drone, fake = await _connected()

    await drone.goto(0.0, 0.0, 50.0, 12.0)

    change_speed = [
        params
        for command, params in fake.commands
        if command == MAV_CMD_DO_CHANGE_SPEED
    ]

    assert change_speed
    assert change_speed[-1][1] == pytest.approx(12.0)


async def test_goto_engages_offboard_once():
    """PX4 ignores local setpoints outside offboard mode."""

    drone, fake = await _connected()

    await drone.goto(0.0, 0.0, 50.0, 5.0)
    await drone.goto(10.0, 0.0, 50.0, 5.0)

    modes = [
        params
        for command, params in fake.commands
        if command == MAV_CMD_DO_SET_MODE
    ]

    assert len(modes) == 1
    assert modes[0][0] == 1.0  # custom mode enabled
    assert modes[0][1] == 6.0  # PX4 offboard


async def test_abort_holds_the_current_position():
    state = MavlinkTelemetry(
        north_m=30.0, east_m=-10.0, down_m=-40.0, heartbeat_age_s=0.1
    )

    drone, fake = await _connected(FakeLink(state))

    await drone.abort()

    setpoint = fake.setpoints[-1]

    assert setpoint["north"] == pytest.approx(30.0)
    assert setpoint["east"] == pytest.approx(-10.0)
    assert setpoint["down"] == pytest.approx(-40.0)


# ---------------------------------------------------------------------------
# the boundary
# ---------------------------------------------------------------------------


async def test_engage_target_is_out_of_scope():
    """Aegis hands off at commit; the adapter does not actuate."""

    drone, _ = await _connected()

    with pytest.raises(NotImplementedError):
        await drone.engage_target(
            "T-1", CountermeasureType.RF_JAM
        )


# ---------------------------------------------------------------------------
# interaction with the authority guard
# ---------------------------------------------------------------------------


async def test_authority_guard_gates_mavlink_commands():
    drone, fake = await _connected()

    registry = AuthorityRegistry()
    registry.register(DRONE_ID)

    guarded = AuthorityGuard(drone, registry)

    with pytest.raises(AuthorityDenied):
        await guarded.goto(0.0, 0.0, 50.0, 5.0)

    assert fake.setpoints == []

    registry.grant(DRONE_ID, "test")

    await guarded.goto(0.0, 0.0, 50.0, 5.0)

    assert len(fake.setpoints) == 1


# ---------------------------------------------------------------------------
# transport internals
#
# pymavlink is still not imported here. PyMavlinkLink.__init__ is bypassed
# and the connection it builds is injected, which keeps the decode table,
# the GCS heartbeat and the setpoint encoding testable without a simulator.
# ---------------------------------------------------------------------------


class FakeMavlinkNamespace:
    MAV_TYPE_GCS = 6
    MAV_AUTOPILOT_INVALID = 8
    MAV_MODE_FLAG_SAFETY_ARMED = 128
    MAV_FRAME_LOCAL_NED = 1


class FakeMavutil:
    mavlink = FakeMavlinkNamespace


class FakeMessage:
    def __init__(self, kind, **fields):
        self.kind = kind
        self.__dict__.update(fields)

    def get_type(self):
        return self.kind


class FakeMav:
    """The subset of a pymavlink connection that the link actually uses."""

    def __init__(self, inbound=None):
        self.inbound = list(inbound or [])
        self.heartbeats = []
        self.commands = []
        self.setpoints = []
        self.mav = self

    def heartbeat_send(self, *args):
        self.heartbeats.append(args)

    def command_long_send(self, *args):
        self.commands.append(args)

    def set_position_target_local_ned_send(self, *args):
        self.setpoints.append(args)

    def recv_match(self, blocking=False):
        if not self.inbound:
            return None

        return self.inbound.pop(0)

    def close(self):
        pass


class FakeClock:
    def __init__(self, now):
        self.now = now

    def monotonic(self):
        return self.now

    def time(self):
        return self.now


@contextmanager
def _patched_clock(now):
    original = mavlink_module.time
    clock = FakeClock(now)
    mavlink_module.time = clock

    try:
        yield clock
    finally:
        mavlink_module.time = original


def _link(inbound=None):
    link = PyMavlinkLink.__new__(PyMavlinkLink)
    link._mavutil = FakeMavutil
    link._mav = FakeMav(inbound)
    link._telemetry = MavlinkTelemetry()
    link._last_heartbeat = None
    link._last_sent_heartbeat = 0.0
    link.target_system = 1
    link.target_component = 1

    return link


def test_gcs_heartbeat_is_throttled_to_one_hertz():
    link = _link()

    with _patched_clock(100.0) as clock:
        link.telemetry()
        link.telemetry()

        assert len(link._mav.heartbeats) == 1

        clock.now = 100.9
        link.telemetry()

        assert len(link._mav.heartbeats) == 1

        clock.now = 101.2
        link.telemetry()

        assert len(link._mav.heartbeats) == 2


def test_gcs_heartbeat_identifies_itself_as_a_ground_station():
    link = _link()

    with _patched_clock(100.0):
        link.telemetry()

    kind, autopilot = link._mav.heartbeats[0][:2]

    assert kind == FakeMavlinkNamespace.MAV_TYPE_GCS
    assert autopilot == FakeMavlinkNamespace.MAV_AUTOPILOT_INVALID


def test_heartbeat_records_the_armed_flag():
    link = _link([FakeMessage("HEARTBEAT", base_mode=128)])
    link._drain()

    assert link._telemetry.armed is True

    link = _link([FakeMessage("HEARTBEAT", base_mode=0)])
    link._drain()

    assert link._telemetry.armed is False


def test_global_position_int_supplies_amsl_altitude():
    # GLOBAL_POSITION_INT.alt is millimetres above mean sea level
    link = _link([FakeMessage("GLOBAL_POSITION_INT", alt=488_123)])

    link._drain()

    assert link._telemetry.amsl_m == pytest.approx(488.123)


def test_drain_applies_every_queued_message():
    link = _link(
        [
            FakeMessage(
                "LOCAL_POSITION_NED",
                x=1.0,
                y=2.0,
                z=3.0,
                vx=4.0,
                vy=5.0,
                vz=6.0,
            ),
            FakeMessage("GPS_RAW_INT", fix_type=3),
            FakeMessage("SYS_STATUS", battery_remaining=77),
        ]
    )

    link._drain()

    state = link._telemetry

    assert (state.north_m, state.east_m, state.down_m) == (
        1.0,
        2.0,
        3.0,
    )
    assert (state.vn_mps, state.ve_mps, state.vd_mps) == (
        4.0,
        5.0,
        6.0,
    )
    assert state.gps_fix == 3
    assert state.battery_pct == pytest.approx(77.0)


def test_missing_battery_reading_is_ignored():
    link = _link([FakeMessage("SYS_STATUS", battery_remaining=-1)])

    link._drain()

    assert link._telemetry.battery_pct == pytest.approx(100.0)


def test_telemetry_reports_the_absence_of_a_heartbeat():
    link = _link()

    with _patched_clock(100.0):
        state = link.telemetry()

    assert state.heartbeat_age_s == pytest.approx(999.0)


def test_setpoints_drain_inbound_traffic_first():
    # PX4 floods the link; an undrained buffer wedges the setpoint stream
    link = _link(
        [
            FakeMessage(
                "LOCAL_POSITION_NED",
                x=9.0,
                y=0.0,
                z=0.0,
                vx=0.0,
                vy=0.0,
                vz=0.0,
            )
        ]
    )

    link.position_target_ned(1.0, 2.0, 3.0, 0.0, 0.0, 0.0, None)

    assert link._telemetry.north_m == 9.0
    assert link._mav.inbound == []
    assert len(link._mav.setpoints) == 1


def test_type_mask_selects_position_and_optional_yaw():
    link = _link()

    link.position_target_ned(1.0, 2.0, 3.0, 0.0, 0.0, 0.0, None)
    link.position_target_ned(1.0, 2.0, 3.0, 0.0, 0.0, 0.0, 90.0)

    without_yaw, with_yaw = link._mav.setpoints

    assert without_yaw[4] == 0b111111111000
    assert with_yaw[4] == 0b101111111000
    assert without_yaw[14] == 0.0
    assert with_yaw[14] == pytest.approx(math.pi / 2)
    assert with_yaw[3] == FakeMavlinkNamespace.MAV_FRAME_LOCAL_NED


def test_command_long_pads_parameters_to_seven():
    link = _link()

    link.command_long(MAV_CMD_COMPONENT_ARM_DISARM, (1.0,))

    sent = link._mav.commands[-1]

    # target system, target component, command, confirmation, then p1..p7
    assert len(sent) == 11
    assert sent[4:] == (1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


def test_command_long_can_target_a_specific_component():
    link = _link()

    link.command_long(
        MAV_CMD_USER_1,
        (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0),
        target_component=191,
    )

    sent = link._mav.commands[-1]
    assert sent[1] == 191
    assert sent[2] == MAV_CMD_USER_1


# ---------------------------------------------------------------------------
# behaviours learned in SITL
# ---------------------------------------------------------------------------


async def test_takeoff_targets_amsl_plus_relative_altitude():
    """NAV_TAKEOFF param 7 is an absolute altitude, so it must include AMSL."""

    drone, fake = _drone()
    fake.state.amsl_m = 488.0

    await drone.connect()
    await drone.takeoff(15.0)

    command, params = fake.commands[-1]

    assert command == MAV_CMD_NAV_TAKEOFF
    assert params[6] == pytest.approx(503.0)

    # PX4 rejects a NAV_TAKEOFF carrying a stale 0,0 lat/lon; NaN means
    # "use the current position" and an unusable altitude field
    assert math.isnan(params[3])
    assert math.isnan(params[4])
    assert math.isnan(params[5])


class _PollingLink(FakeLink):
    """Reports a stale heartbeat until the nth poll."""

    def __init__(self, fresh_after):
        super().__init__()
        self.fresh_after = fresh_after
        self.polls = 0

    def telemetry(self):
        self.polls += 1
        self.state.heartbeat_age_s = (
            999.0 if self.polls < self.fresh_after else 0.1
        )

        return self.state


async def test_connect_polls_until_the_heartbeat_arrives():
    link = _PollingLink(fresh_after=3)
    drone, _ = _drone(link)

    await drone.connect()

    assert drone.is_connected is True
    assert link.polls >= 3


async def test_connect_gives_up_after_the_timeout():
    link = _PollingLink(fresh_after=10_000)
    drone, _ = _drone(link)
    drone._heartbeat_timeout_s = 0.2

    with pytest.raises(ConnectionError):
        await drone.connect()

    assert link.polls > 1


async def test_telemetry_refuses_a_position_without_a_gps_fix():
    """Opt-in for real sites: an unconverged estimator has no position."""

    drone, fake = await _connected()
    drone._minimum_gps_fix = 3

    fake.state.gps_fix = 0

    with pytest.raises(ConnectionError, match="position untrusted"):
        await drone.get_telemetry()


async def test_the_gps_gate_is_off_by_default():
    """PX4 SITL reports no fix while its positions are sound."""

    drone, fake = await _connected()

    fake.state.gps_fix = 0

    telemetry = await drone.get_telemetry()

    assert telemetry is not None


async def test_telemetry_refuses_an_impossible_jump():
    drone, fake = await _connected()

    await drone.get_telemetry()

    await asyncio.sleep(0.06)
    fake.state.north_m = 1_000_000.0

    with pytest.raises(ConnectionError, match="position untrusted"):
        await drone.get_telemetry()


async def test_telemetry_accepts_a_plausible_move():
    drone, fake = await _connected()

    await drone.get_telemetry()

    await asyncio.sleep(0.06)
    fake.state.north_m = 1.0

    telemetry = await drone.get_telemetry()

    assert telemetry.y == pytest.approx(1.0)


async def test_a_second_read_in_the_same_cycle_is_not_a_jump():
    """Several callers poll telemetry per cycle; jitter is not teleporting."""

    drone, fake = await _connected()

    await drone.get_telemetry()
    fake.state.north_m = 0.02

    telemetry = await drone.get_telemetry()

    assert telemetry.y == pytest.approx(0.02)


def test_sitl_configuration_listens_on_udp_endpoints():
    """PX4 SITL sends to Aegis, so the endpoints must bind rather than dial."""

    from aegis.runtime.config import SystemConfig

    config = SystemConfig.from_file(Path("configs/sitl.json"))

    assert config.drones

    for drone in config.drones:
        assert drone.params["connection"].startswith("udpin:")
