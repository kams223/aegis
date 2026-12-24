"""Tests for the standalone companion-computer edge daemon."""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque

import pytest

from aegis.core.pinhole import PinholeIntrinsics
from aegis.core.types import (
    DroneTelemetry,
    TerminalPursuitCue,
)
from aegis.edge.daemon import (
    EdgeCompanionDaemon,
    build_parser,
    parse_intrinsics,
)
from aegis.edge.mavlink_edge_link import (
    PyMavlinkEdgeLink,
    decode_px4_mode,
)
from aegis.perception.onboard_camera import PixelDetection


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _telemetry() -> DroneTelemetry:
    return DroneTelemetry(
        drone_id="edge",
        timestamp_utc=time.time(),
        x=0.0,
        y=0.0,
        z=50.0,
        vx=0.0,
        vy=0.0,
        vz=0.0,
        heading=0.0,
    )


class FakeCameraPipeline:
    def __init__(self, intrinsics: PinholeIntrinsics) -> None:
        self.intrinsics = intrinsics
        self.started = False
        self.stopped = False
        self.last_error = None
        self.latest_calls = 0
        self._u = 280.0

    def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    def latest_detection(self) -> PixelDetection:
        self.latest_calls += 1
        self._u = min(self._u + 2.0, 360.0)
        return PixelDetection(
            u_px=self._u,
            v_px=240.0,
            width_px=40.0,
            height_px=30.0,
            confidence=0.9,
            label="drone",
            timestamp_monotonic=time.monotonic(),
            timestamp_utc=time.time(),
        )


class FakeEdgeLink:
    def __init__(self, *, offboard: bool = True) -> None:
        self.offboard = offboard
        self.flight_mode = "OFFBOARD" if offboard else "POSCTL"
        self.armed = True
        self.heartbeat_age_s = 0.01
        self.telemetry_age_s = 0.01
        self.poll_count = 0
        self.offboard_requests = 0
        self.hold_commands = 0
        self.closed = False
        self.velocity_setpoints: list[tuple[float, float, float]] = []
        self._cues: deque[TerminalPursuitCue] = deque()
        self._revoke = False
        self._telemetry = _telemetry()

    @property
    def is_offboard(self) -> bool:
        return self.offboard

    def poll(self) -> None:
        self.poll_count += 1

    def telemetry(self) -> DroneTelemetry:
        return self._telemetry

    def take_cue(self) -> TerminalPursuitCue | None:
        return self._cues.popleft() if self._cues else None

    def take_revoke(self) -> bool:
        if not self._revoke:
            return False
        self._revoke = False
        return True

    def send_velocity_enu(
        self,
        vx: float,
        vy: float,
        vz: float,
        yaw_deg: float | None = None,
    ) -> None:
        self.velocity_setpoints.append((vx, vy, vz))

    def request_offboard_mode(self) -> None:
        self.offboard_requests += 1
        self.offboard = True
        self.flight_mode = "OFFBOARD"

    def release_offboard_to_hold(self) -> None:
        self.hold_commands += 1
        self.offboard = False
        self.flight_mode = "AUTO.LOITER"

    def close(self) -> None:
        self.closed = True

    def inject_cue(self, cue: TerminalPursuitCue) -> None:
        self._cues.append(cue)

    def inject_revoke(self) -> None:
        self._revoke = True


def _cue(
    *,
    grant_ttl_ms: int = 5000,
) -> TerminalPursuitCue:
    return TerminalPursuitCue(
        track_id="c2",
        target_enu_pos=(100.0, 0.0, 50.0),
        target_enu_vel=(0.0, 0.0, 0.0),
        closing_speed_mps=20.0,
        min_altitude_enu=30.0,
        grant_ttl_ms=grant_ttl_ms,
    )


def _intrinsics() -> PinholeIntrinsics:
    return PinholeIntrinsics(600.0, 600.0, 320.0, 240.0)


async def _wait_for(predicate, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not reached in time")


# ---------------------------------------------------------------------------
# daemon behavior at 50 Hz
# ---------------------------------------------------------------------------


async def test_user_1_activates_terminal_pursuit_and_streams_velocity():
    link = FakeEdgeLink(offboard=True)
    pipeline = FakeCameraPipeline(_intrinsics())
    daemon = EdgeCompanionDaemon(
        link, pipeline, intrinsics=_intrinsics()
    )
    link.inject_cue(_cue())

    await daemon.start()
    try:
        await _wait_for(lambda: len(link.velocity_setpoints) >= 5)
        assert daemon.edge.cue is not None
        assert link.offboard_requests >= 1
        assert pipeline.started is True
        assert daemon.rate_hz == pytest.approx(50.0)

        # The moving camera observation produces nonzero PN commands.
        assert any(
            max(abs(component) for component in command) > 1e-6
            for command in link.velocity_setpoints
        )
    finally:
        await daemon.stop()

    assert daemon.edge.cue is None


async def test_user_2_revokes_guidance_and_stops_velocity_streaming():
    link = FakeEdgeLink(offboard=True)
    pipeline = FakeCameraPipeline(_intrinsics())
    daemon = EdgeCompanionDaemon(
        link, pipeline, intrinsics=_intrinsics()
    )
    link.inject_cue(_cue())

    await daemon.start()
    try:
        await _wait_for(lambda: len(link.velocity_setpoints) >= 3)
        link.inject_revoke()

        await _wait_for(lambda: link.hold_commands >= 1)
        await _wait_for(lambda: daemon.edge.cue is None)
        before = len(link.velocity_setpoints)

        await asyncio.sleep(0.12)
        assert len(link.velocity_setpoints) == before
    finally:
        await daemon.stop()


async def test_pilot_override_latches_and_ignores_stale_cues():
    link = FakeEdgeLink(offboard=True)
    pipeline = FakeCameraPipeline(_intrinsics())
    daemon = EdgeCompanionDaemon(
        link, pipeline, intrinsics=_intrinsics()
    )
    link.inject_cue(_cue())

    await daemon.start()
    try:
        await _wait_for(lambda: len(link.velocity_setpoints) >= 3)
        requests_before = link.offboard_requests

        link.offboard = False
        link.flight_mode = "POSCTL"

        await _wait_for(lambda: daemon.edge.cue is None)
        await _wait_for(
            lambda: daemon.pilot_override_latched is True
        )
        # The pilot owns the vehicle: do not fight the selected mode.
        assert link.hold_commands == 0
        assert daemon.pilot_override_latched is True
        velocity_before = len(link.velocity_setpoints)

        # A cue sent while the pilot has control must not re-enter offboard.
        link.inject_cue(_cue())
        await asyncio.sleep(0.08)
        assert daemon.edge.cue is None
        assert link.offboard_requests == requests_before
        assert len(link.velocity_setpoints) == velocity_before

        # Returning to OFFBOARD clears the latch; a fresh cue may re-arm.
        link.offboard = True
        link.flight_mode = "OFFBOARD"
        await _wait_for(
            lambda: daemon.pilot_override_latched is False
        )
        link.inject_cue(_cue())
        await _wait_for(
            lambda: len(link.velocity_setpoints) > velocity_before
        )
        assert daemon.edge.cue is not None
        assert link.offboard_requests > requests_before
    finally:
        await daemon.stop()


async def test_deadman_timeout_stops_streaming_and_commands_hold():
    link = FakeEdgeLink(offboard=True)
    pipeline = FakeCameraPipeline(_intrinsics())
    daemon = EdgeCompanionDaemon(
        link, pipeline, intrinsics=_intrinsics()
    )
    link.inject_cue(_cue(grant_ttl_ms=500))

    await daemon.start()
    try:
        await _wait_for(lambda: len(link.velocity_setpoints) >= 1)
        await _wait_for(
            lambda: link.hold_commands >= 1, timeout_s=2.0
        )
        await _wait_for(lambda: daemon.edge.cue is None)

        before = len(link.velocity_setpoints)
        await asyncio.sleep(0.12)
        assert len(link.velocity_setpoints) == before
    finally:
        await daemon.stop()


async def test_camera_pipeline_error_halts_guidance():
    link = FakeEdgeLink(offboard=True)
    pipeline = FakeCameraPipeline(_intrinsics())
    daemon = EdgeCompanionDaemon(
        link, pipeline, intrinsics=_intrinsics()
    )
    link.inject_cue(_cue())

    await daemon.start()
    try:
        await _wait_for(lambda: len(link.velocity_setpoints) >= 1)
        pipeline.last_error = RuntimeError("camera lost")

        await _wait_for(lambda: link.hold_commands >= 1)
        await _wait_for(lambda: daemon.edge.cue is None)
        before = len(link.velocity_setpoints)

        await asyncio.sleep(0.12)
        assert len(link.velocity_setpoints) == before
    finally:
        await daemon.stop()


async def test_stale_telemetry_halts_guidance():
    link = FakeEdgeLink(offboard=True)
    pipeline = FakeCameraPipeline(_intrinsics())
    daemon = EdgeCompanionDaemon(
        link, pipeline, intrinsics=_intrinsics()
    )
    link.inject_cue(_cue())

    await daemon.start()
    try:
        await _wait_for(lambda: len(link.velocity_setpoints) >= 1)
        link.telemetry_age_s = 0.30

        await _wait_for(lambda: link.hold_commands >= 1)
        await _wait_for(lambda: daemon.edge.cue is None)
        before = len(link.velocity_setpoints)

        await asyncio.sleep(0.12)
        assert len(link.velocity_setpoints) == before
    finally:
        await daemon.stop()


# ---------------------------------------------------------------------------
# concrete MAVLink link
# ---------------------------------------------------------------------------


class FakeMav:
    def __init__(self) -> None:
        self.mav = self
        self.heartbeats: list[tuple] = []
        self.acks: list[tuple] = []
        self.commands: list[tuple] = []
        self.setpoints: list[tuple] = []
        self.inbound: deque = deque()
        self.closed = False

    def recv_match(self, blocking: bool = False):
        if not self.inbound:
            return None
        return self.inbound.popleft()

    def heartbeat_send(self, *args) -> None:
        self.heartbeats.append(args)

    def command_ack_send(self, *args) -> None:
        self.acks.append(args)

    def command_long_send(self, *args) -> None:
        self.commands.append(args)

    def set_position_target_local_ned_send(self, *args) -> None:
        self.setpoints.append(args)

    def close(self) -> None:
        self.closed = True


class FakeMessage:
    def __init__(self, kind: str, **fields) -> None:
        self._kind = kind
        self.__dict__.update(fields)

    def get_type(self) -> str:
        return self._kind


def _command_message(
    command: int,
    params: tuple[float, ...],
    *,
    target_component: int = 191,
) -> FakeMessage:
    fields = {f"param{index}": value for index, value in enumerate(params, 1)}
    fields["target_component"] = target_component
    return FakeMessage("COMMAND_LONG", command=command, **fields)


async def test_daemon_receives_user_1_from_pymavlink_link_and_streams_ned():
    fake = FakeMav()
    fake.inbound.extend(
        [
            FakeMessage(
                "HEARTBEAT",
                type=2,
                autopilot=12,
                base_mode=129,
                custom_mode=6 << 16,
            ),
            FakeMessage(
                "LOCAL_POSITION_NED",
                x=0.0,
                y=0.0,
                z=-50.0,
                vx=0.0,
                vy=0.0,
                vz=0.0,
            ),
            FakeMessage(
                "ATTITUDE",
                yaw=0.0,
                roll=0.0,
                pitch=0.0,
            ),
            _command_message(
                31000,
                (100.0, 20.0, 50.0, 18.0, 30.0, 5000.0, 0.0),
            ),
        ]
    )
    link = PyMavlinkEdgeLink(mav=fake)
    daemon = EdgeCompanionDaemon(
        link,
        FakeCameraPipeline(_intrinsics()),
        intrinsics=_intrinsics(),
    )

    await daemon.start()
    try:
        await _wait_for(
            lambda: bool(fake.acks) and bool(fake.setpoints)
        )
    finally:
        await daemon.stop()

    assert fake.acks[0] == (31000, 0)
    setpoint = fake.setpoints[-1]
    assert setpoint[3] == 1
    assert setpoint[4] == 0b110111000111
    # ENU command from the edge becomes NED in the link.
    assert setpoint[8] == pytest.approx(
        link.last_velocity_setpoint[0]
    )
    assert link.last_velocity_setpoint is not None


def test_pymavlink_link_accepts_companion_and_broadcast_terminal_commands():
    fake = FakeMav()
    params = (100.0, 20.0, 50.0, 18.0, 30.0, 500.0, 0.0)
    fake.inbound.extend(
        [
            _command_message(31000, params, target_component=191),
            _command_message(31000, params, target_component=0),
            _command_message(31000, params, target_component=1),
        ]
    )
    link = PyMavlinkEdgeLink(mav=fake)

    link.poll()

    assert fake.acks == [(31000, 0), (31000, 0)]
    assert link.take_cue() is not None
    assert link.take_cue() is not None
    assert link.take_cue() is None


def test_pymavlink_link_parses_cues_acks_and_converts_velocity():
    fake = FakeMav()
    fake.inbound.extend(
        [
            FakeMessage(
                "HEARTBEAT",
                type=2,
                autopilot=12,
                base_mode=129,
                custom_mode=6 << 16,
            ),
            FakeMessage(
                "LOCAL_POSITION_NED",
                x=10.0,
                y=20.0,
                z=-30.0,
                vx=1.0,
                vy=2.0,
                vz=-3.0,
            ),
            FakeMessage(
                "ATTITUDE",
                yaw=math.pi / 2.0,
                roll=math.radians(5.0),
                pitch=math.radians(-10.0),
            ),
            _command_message(
                31000,
                (100.0, 20.0, 50.0, 18.0, 40.0, 750.0, 0.0),
            ),
        ]
    )
    link = PyMavlinkEdgeLink(mav=fake)

    link.poll()

    assert fake.heartbeats
    assert fake.heartbeats[-1][:2] == (18, 8)
    assert link.armed is True
    assert link.flight_mode == "OFFBOARD"
    assert link.is_offboard is True
    assert link.heartbeat_age_s < 1.0

    telemetry = link.telemetry()
    assert telemetry.x == pytest.approx(20.0)
    assert telemetry.y == pytest.approx(10.0)
    assert telemetry.z == pytest.approx(30.0)
    assert telemetry.vx == pytest.approx(2.0)
    assert telemetry.vy == pytest.approx(1.0)
    assert telemetry.vz == pytest.approx(3.0)
    assert telemetry.heading == pytest.approx(90.0)
    assert telemetry.roll == pytest.approx(5.0)
    assert telemetry.pitch == pytest.approx(-10.0)
    assert link.telemetry_age_s < 1.0

    assert fake.acks[-1] == (31000, 0)
    cue = link.take_cue()
    assert cue is not None
    assert cue.target_enu_pos == pytest.approx((100.0, 20.0, 50.0))
    assert cue.closing_speed_mps == pytest.approx(18.0)
    assert cue.min_altitude_enu == pytest.approx(40.0)
    assert cue.grant_ttl_ms == 750
    assert link.take_cue() is None

    link.send_velocity_enu(1.0, 2.0, 3.0)
    setpoint = fake.setpoints[-1]
    assert setpoint[3] == 1
    assert setpoint[4] == 0b110111000111
    assert setpoint[8] == pytest.approx(2.0)
    assert setpoint[9] == pytest.approx(1.0)
    assert setpoint[10] == pytest.approx(-3.0)

    link.send_velocity_enu(1.0, 2.0, 3.0, yaw_deg=90.0)
    setpoint = fake.setpoints[-1]
    assert setpoint[4] == 0b100111000111
    assert setpoint[14] == pytest.approx(math.pi / 2.0)

    link.handle_message(_command_message(31001, (0.0,) * 7))
    assert fake.acks[-1] == (31001, 0)
    assert link.take_revoke() is True
    assert link.take_cue() is None


def test_pymavlink_link_requests_offboard_and_hold_and_decodes_modes():
    fake = FakeMav()
    link = PyMavlinkEdgeLink(mav=fake)

    link.request_offboard_mode()
    assert fake.commands[-1][2] == 176
    assert fake.commands[-1][4:6] == (1.0, 6.0)

    link.release_offboard_to_hold()
    assert fake.commands[-1][2] == 176
    assert fake.commands[-1][4:7] == (1.0, 4.0, 3.0)

    assert decode_px4_mode(6 << 16) == ("OFFBOARD", "OFFBOARD")
    assert decode_px4_mode((5 << 24) | (4 << 16))[1] == "RTL"

    link.handle_message(
        FakeMessage(
            "HEARTBEAT",
            type=2,
            autopilot=12,
            base_mode=129,
            custom_mode=3 << 16,
        )
    )
    assert link.flight_mode == "POSCTL"
    assert link.is_offboard is False


# ---------------------------------------------------------------------------
# CLI and lifecycle
# ---------------------------------------------------------------------------


def test_cli_parses_flags_and_intrinsics():
    parser = build_parser()
    defaults = parser.parse_args([])

    assert defaults.mavlink == "udp:127.0.0.1:14540"
    assert defaults.camera == "none"
    assert defaults.model is None
    assert defaults.intrinsics == "600,600,320,240"
    assert defaults.rate_hz == pytest.approx(50.0)
    assert defaults.nav_gain == pytest.approx(4.0)
    assert defaults.max_speed == pytest.approx(25.0)

    arguments = parser.parse_args(
        [
            "--mavlink",
            "/dev/ttyTHS1:921600",
            "--camera",
            "rtsp://127.0.0.1/live",
            "--model",
            "yolo11n.pt",
            "--intrinsics",
            '{"fx": 700, "fy": 700, "cx": 320, "cy": 240}',
            "--rate-hz",
            "25",
            "--nav-gain",
            "3",
            "--max-speed",
            "12",
        ]
    )
    assert arguments.mavlink == "/dev/ttyTHS1:921600"
    assert arguments.camera == "rtsp://127.0.0.1/live"
    assert arguments.model == "yolo11n.pt"

    intrinsics = parse_intrinsics(arguments.intrinsics)
    assert intrinsics == PinholeIntrinsics(700.0, 700.0, 320.0, 240.0)
    assert parse_intrinsics("[600, 600, 320, 240]") == PinholeIntrinsics(
        600.0, 600.0, 320.0, 240.0
    )


async def test_daemon_clean_startup_and_shutdown():
    link = FakeEdgeLink(offboard=True)
    pipeline = FakeCameraPipeline(_intrinsics())
    daemon = EdgeCompanionDaemon(
        link, pipeline, intrinsics=_intrinsics()
    )

    await daemon.start()
    assert daemon.is_running is True
    await asyncio.sleep(0.06)
    assert pipeline.started is True
    assert link.poll_count > 0
    assert link.velocity_setpoints == []

    await daemon.stop()
    assert daemon.is_running is False
    assert pipeline.stopped is True
    assert link.closed is True
