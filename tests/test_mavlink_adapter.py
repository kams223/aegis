"""Tests for the MAVLink adapter.

pymavlink is not needed: the adapter takes a transport, and these inject a
recording fake. That keeps the frame conversions, command encoding, and
authority interaction testable in CI while the real transport stays
behind :class:`PyMavlinkLink`.
"""

import pytest

from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
)
from aegis.fleet.adapters.mavlink import (
    MAV_CMD_COMPONENT_ARM_DISARM,
    MAV_CMD_DO_CHANGE_SPEED,
    MAV_CMD_DO_SET_MODE,
    MAV_CMD_NAV_LAND,
    MAV_CMD_NAV_RETURN_TO_LAUNCH,
    MAV_CMD_NAV_TAKEOFF,
    MAVLinkDrone,
    MavlinkTelemetry,
    enu_to_ned,
    ned_to_enu,
)
from aegis.fleet.authority import (
    AuthorityDenied,
    AuthorityGuard,
    AuthorityRegistry,
)

DRONE_ID = "interceptor_01"


class FakeLink:
    """Records outbound traffic and returns a scripted telemetry state."""

    def __init__(self, telemetry: MavlinkTelemetry | None = None):
        self.commands: list[tuple[int, tuple]] = []
        self.setpoints: list[dict] = []
        self.closed = False
        self.state = telemetry or MavlinkTelemetry(
            heartbeat_age_s=0.1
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
