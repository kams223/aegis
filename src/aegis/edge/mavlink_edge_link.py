"""MAVLink transport for the standalone companion-computer edge daemon.

The link is deliberately small and transport-neutral: the daemon only
needs a poll method, telemetry, command-cue events, and three outbound
operations.  ``PyMavlinkEdgeLink`` implements that interface over
pymavlink while ``EdgeMavlinkLink`` is the protocol that tests can fake
without a radio or SITL instance.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from aegis.core.types import (
    DroneState,
    DroneTelemetry,
    TerminalPursuitCue,
)
from aegis.fleet.adapters.mavlink import (
    DEFAULT_CONNECTION,
    MAV_CMD_DO_SET_MODE,
    MAV_CMD_USER_1,
    MAV_CMD_USER_2,
    MAV_COMP_ID_ALL,
    MAV_COMP_ID_ONBOARD_COMPUTER,
    MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
    PX4_CUSTOM_MAIN_MODE_OFFBOARD,
    enu_to_ned,
    ned_to_enu,
    open_mavlink_connection,
)

logger = logging.getLogger(__name__)

DEFAULT_EDGE_CONNECTION = DEFAULT_CONNECTION

# Local MAVLink constants; the companion link must import cleanly without
# pymavlink installed.
MAV_FRAME_LOCAL_NED = 1
MAV_TYPE_ONBOARD_CONTROLLER = 18
MAV_AUTOPILOT_INVALID = 8
MAV_AUTOPILOT_PX4 = 12
MAV_MODE_FLAG_SAFETY_ARMED = 128
MAV_RESULT_ACCEPTED = 0
MAV_RESULT_DENIED = 2

PX4_CUSTOM_MAIN_MODE_MANUAL = 1
PX4_CUSTOM_MAIN_MODE_ALTCTL = 2
PX4_CUSTOM_MAIN_MODE_POSCTL = 3
PX4_CUSTOM_MAIN_MODE_AUTO = 4
PX4_CUSTOM_MAIN_MODE_ACRO = 5
PX4_CUSTOM_MAIN_MODE_STABILIZED = 7
PX4_CUSTOM_MAIN_MODE_RATTITUDE = 8

PX4_CUSTOM_SUB_MODE_AUTO_READY = 1
PX4_CUSTOM_SUB_MODE_AUTO_TAKEOFF = 2
PX4_CUSTOM_SUB_MODE_AUTO_LOITER = 3
PX4_CUSTOM_SUB_MODE_AUTO_MISSION = 4
PX4_CUSTOM_SUB_MODE_AUTO_RTL = 5
PX4_CUSTOM_SUB_MODE_AUTO_LAND = 6
PX4_CUSTOM_SUB_MODE_AUTO_RTGS = 7
PX4_CUSTOM_SUB_MODE_AUTO_FOLLOW_TARGET = 8
PX4_CUSTOM_SUB_MODE_AUTO_PRECLAND = 9

_PX4_MAIN_MODES = {
    PX4_CUSTOM_MAIN_MODE_MANUAL: "MANUAL",
    PX4_CUSTOM_MAIN_MODE_ALTCTL: "ALTCTL",
    PX4_CUSTOM_MAIN_MODE_POSCTL: "POSCTL",
    PX4_CUSTOM_MAIN_MODE_AUTO: "AUTO",
    PX4_CUSTOM_MAIN_MODE_ACRO: "ACRO",
    PX4_CUSTOM_MAIN_MODE_OFFBOARD: "OFFBOARD",
    PX4_CUSTOM_MAIN_MODE_STABILIZED: "STABILIZED",
    PX4_CUSTOM_MAIN_MODE_RATTITUDE: "RATTITUDE",
}

_PX4_AUTO_SUB_MODES = {
    PX4_CUSTOM_SUB_MODE_AUTO_READY: "AUTO.READY",
    PX4_CUSTOM_SUB_MODE_AUTO_TAKEOFF: "AUTO.TAKEOFF",
    PX4_CUSTOM_SUB_MODE_AUTO_LOITER: "AUTO.LOITER",
    PX4_CUSTOM_SUB_MODE_AUTO_MISSION: "AUTO.MISSION",
    PX4_CUSTOM_SUB_MODE_AUTO_RTL: "RTL",
    PX4_CUSTOM_SUB_MODE_AUTO_LAND: "AUTO.LAND",
    PX4_CUSTOM_SUB_MODE_AUTO_RTGS: "AUTO.RTGS",
    PX4_CUSTOM_SUB_MODE_AUTO_FOLLOW_TARGET: "AUTO.FOLLOW_TARGET",
    PX4_CUSTOM_SUB_MODE_AUTO_PRECLAND: "AUTO.PRECLAND",
}

# PVS: velocity only; position, acceleration, yaw and yaw-rate handling is
# controlled by the mask bits. These are the same masks the C2 MAVLink
# adapter uses.
VELOCITY_TYPE_MASK_NO_YAW = 0b110111000111
VELOCITY_TYPE_MASK_YAW = 0b100111000111


def decode_px4_mode(custom_mode: int) -> tuple[str, str]:
    """Return ``(main_mode, display_mode)`` from a PX4 custom_mode value."""

    value = int(custom_mode)
    main = (value >> 16) & 0xFF
    sub = (value >> 24) & 0xFF

    main_name = _PX4_MAIN_MODES.get(main)
    if main_name is None:
        return "UNKNOWN", "UNKNOWN"

    if main_name == "AUTO" and sub:
        return main_name, _PX4_AUTO_SUB_MODES.get(
            sub, f"AUTO.{sub}"
        )

    return main_name, main_name


@dataclass
class EdgeLinkState:
    """Inspectable copy of the link's safety-relevant state."""

    flight_mode: str = "UNKNOWN"
    armed: bool = False
    is_offboard: bool = False
    heartbeat_age_s: float = math.inf
    telemetry_age_s: float = math.inf


class EdgeMavlinkLink(Protocol):
    """What the edge daemon needs from a companion MAVLink connection."""

    def poll(self) -> None: ...

    def telemetry(self) -> DroneTelemetry: ...

    def take_cue(self) -> TerminalPursuitCue | None: ...

    def take_revoke(self) -> bool: ...

    def send_velocity_enu(
        self,
        vx: float,
        vy: float,
        vz: float,
        yaw_deg: float | None = None,
    ) -> None: ...

    def request_offboard_mode(self) -> None: ...

    def release_offboard_to_hold(self) -> None: ...

    @property
    def armed(self) -> bool: ...

    @property
    def flight_mode(self) -> str: ...

    @property
    def is_offboard(self) -> bool: ...

    @property
    def heartbeat_age_s(self) -> float: ...

    @property
    def telemetry_age_s(self) -> float: ...

    def close(self) -> None: ...


class PyMavlinkEdgeLink:
    """pymavlink-backed companion link.

    The pymavlink import is lazy.  Tests can inject a fake ``mav`` object
    exposing the usual ``recv_match`` and ``mav.*_send`` methods, or
    implement :class:`EdgeMavlinkLink` directly.
    """

    def __init__(
        self,
        connection: str = DEFAULT_EDGE_CONNECTION,
        *,
        source_system: int = 1,
        target_system: int = 1,
        target_component: int = 1,
        mav: Any = None,
        mavutil_module: Any = None,
        clock: Callable[[], float] = time.monotonic,
        utc_clock: Callable[[], float] = time.time,
        heartbeat_interval_s: float = 1.0,
        acknowledge_commands: bool = True,
        on_cue: Callable[[TerminalPursuitCue], None] | None = None,
        on_revoke: Callable[[], None] | None = None,
    ) -> None:
        if mav is None:
            if mavutil_module is None:
                from pymavlink import mavutil as mavutil_module

            mav = open_mavlink_connection(
                connection,
                source_system=source_system,
                mavutil_module=mavutil_module,
            )

        self._mav = mav
        self._mavutil = mavutil_module
        self.connection = connection
        self.source_system = source_system
        self.target_system = target_system
        self.target_component = target_component
        self._clock = clock
        self._utc_clock = utc_clock
        self._heartbeat_interval_s = float(heartbeat_interval_s)
        self._acknowledge_commands = acknowledge_commands
        self._on_cue = on_cue
        self._on_revoke = on_revoke

        self._last_heartbeat: float | None = None
        self._last_sent_heartbeat: float | None = None
        self._last_position: float | None = None
        self._last_attitude: float | None = None

        self._north_m = 0.0
        self._east_m = 0.0
        self._down_m = 0.0
        self._vn_mps = 0.0
        self._ve_mps = 0.0
        self._vd_mps = 0.0
        self._heading_deg = 0.0
        self._roll_deg = 0.0
        self._pitch_deg = 0.0
        self._battery_pct = 100.0
        self._gps_fix = 0
        self._amsl_m = 0.0

        self._armed = False
        self._flight_mode = "UNKNOWN"
        self._main_mode = "UNKNOWN"
        self._is_offboard = False
        self._terminal_active = False

        self._cues: list[TerminalPursuitCue] = []
        self._revoke_requested = False
        self._cue_sequence = 0
        self._last_cue: TerminalPursuitCue | None = None

        self._velocity_setpoints: list[tuple[float, float, float]] = []
        self._command_executions: list[tuple[int, tuple[float, ...]]] = []

    @property
    def _mavio(self) -> Any:
        """The object exposing pymavlink's ``*_send`` methods."""

        return getattr(self._mav, "mav", self._mav)

    # ------------------------------------------------------------------
    # state
    # ------------------------------------------------------------------

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def is_armed(self) -> bool:
        return self._armed

    @property
    def flight_mode(self) -> str:
        return self._flight_mode

    @property
    def mode(self) -> str:
        return self._flight_mode

    @property
    def is_offboard(self) -> bool:
        return self._is_offboard

    @property
    def heartbeat_age_s(self) -> float:
        if self._last_heartbeat is None:
            return math.inf
        return max(0.0, self._clock() - self._last_heartbeat)

    @property
    def telemetry_age_s(self) -> float:
        if self._last_position is None or self._last_attitude is None:
            return math.inf

        now = self._clock()
        return max(
            now - self._last_position,
            now - self._last_attitude,
        )

    @property
    def state(self) -> EdgeLinkState:
        return EdgeLinkState(
            flight_mode=self._flight_mode,
            armed=self._armed,
            is_offboard=self._is_offboard,
            heartbeat_age_s=self.heartbeat_age_s,
            telemetry_age_s=self.telemetry_age_s,
        )

    @property
    def revoke_requested(self) -> bool:
        return self._revoke_requested

    @property
    def last_cue(self) -> TerminalPursuitCue | None:
        return self._last_cue

    @property
    def last_velocity_setpoint(
        self,
    ) -> tuple[float, float, float] | None:
        return self._velocity_setpoints[-1] if self._velocity_setpoints else None

    # ------------------------------------------------------------------
    # inbound
    # ------------------------------------------------------------------

    def poll(self) -> None:
        """Drain inbound MAVLink and pace the companion heartbeat."""

        self.send_heartbeat()

        while True:
            message = self._mav.recv_match(blocking=False)

            if message is None:
                return

            self.handle_message(message)

    # common aliases for embedders
    drain = poll

    def send_heartbeat(self) -> bool:
        """Send the 1 Hz onboard-controller heartbeat when due."""

        now = self._clock()

        if (
            self._last_sent_heartbeat is not None
            and now - self._last_sent_heartbeat
            < self._heartbeat_interval_s
        ):
            return False

        self._mavio.heartbeat_send(
            MAV_TYPE_ONBOARD_CONTROLLER,
            MAV_AUTOPILOT_INVALID,
            0,
            0,
            0,
        )
        self._last_sent_heartbeat = now
        return True

    # common alternate name
    send_companion_heartbeat = send_heartbeat

    def handle_message(self, message: Any) -> None:
        """Process one parsed MAVLink message."""

        kind = self._message_kind(message)

        if kind == "HEARTBEAT":
            self._handle_heartbeat(message)
        elif kind == "LOCAL_POSITION_NED":
            self._handle_local_position(message)
        elif kind == "ATTITUDE":
            self._handle_attitude(message)
        elif kind == "COMMAND_LONG":
            self._handle_command_long(message)
        elif kind == "GPS_RAW_INT":
            self._gps_fix = int(getattr(message, "fix_type", 0))
        elif kind == "SYS_STATUS":
            remaining = getattr(message, "battery_remaining", -1)
            if remaining is not None and remaining >= 0:
                self._battery_pct = float(remaining)
        elif kind == "GLOBAL_POSITION_INT":
            self._amsl_m = float(getattr(message, "alt", 0)) / 1000.0

    _handle = handle_message
    on_message = handle_message

    @staticmethod
    def _message_kind(message: Any) -> str:
        get_type = getattr(message, "get_type", None)

        if callable(get_type):
            return str(get_type())

        for name in ("msg_type", "message_type"):
            value = getattr(message, name, None)
            if isinstance(value, str):
                return value

        # Be friendly to simple test doubles that only expose fields.
        if hasattr(message, "command") and hasattr(message, "param1"):
            return "COMMAND_LONG"
        if hasattr(message, "base_mode") and hasattr(
            message, "custom_mode"
        ):
            return "HEARTBEAT"
        if hasattr(message, "yaw") and hasattr(message, "roll"):
            return "ATTITUDE"
        if hasattr(message, "x") and hasattr(message, "vx"):
            return "LOCAL_POSITION_NED"

        return "UNKNOWN"

    def _handle_heartbeat(self, message: Any) -> None:
        # Ignore GCS/companion heartbeats when they are clearly identified;
        # otherwise trust the message (simple test doubles often omit these).
        mav_type = getattr(message, "type", None)
        autopilot = getattr(message, "autopilot", None)

        if autopilot == MAV_AUTOPILOT_INVALID and mav_type in (
            6,
            MAV_TYPE_ONBOARD_CONTROLLER,
        ):
            return

        self._last_heartbeat = self._clock()
        base_mode = int(getattr(message, "base_mode", 0))
        custom_mode = int(getattr(message, "custom_mode", 0))

        self._armed = bool(base_mode & MAV_MODE_FLAG_SAFETY_ARMED)
        self._main_mode, self._flight_mode = decode_px4_mode(custom_mode)
        self._is_offboard = self._flight_mode == "OFFBOARD"

    def _handle_local_position(self, message: Any) -> None:
        self._north_m = float(message.x)
        self._east_m = float(message.y)
        self._down_m = float(message.z)
        self._vn_mps = float(message.vx)
        self._ve_mps = float(message.vy)
        self._vd_mps = float(message.vz)
        self._last_position = self._clock()

    def _handle_attitude(self, message: Any) -> None:
        self._heading_deg = math.degrees(float(message.yaw)) % 360.0
        self._roll_deg = math.degrees(
            float(getattr(message, "roll", 0.0))
        )
        self._pitch_deg = math.degrees(
            float(getattr(message, "pitch", 0.0))
        )
        self._last_attitude = self._clock()

    @staticmethod
    def _params(message: Any) -> tuple[float, ...]:
        params = getattr(message, "params", None)
        if isinstance(params, (list, tuple)) and len(params) >= 7:
            return tuple(float(value) for value in params[:7])

        return tuple(
            float(getattr(message, f"param{index}", 0.0))
            for index in range(1, 8)
        )

    def _handle_command_long(self, message: Any) -> None:
        command = int(getattr(message, "command", -1))
        target_component = getattr(message, "target_component", None)

        if target_component is not None:
            try:
                target_component = int(target_component)
            except (TypeError, ValueError):
                return

            if target_component not in (
                MAV_COMP_ID_ALL,
                MAV_COMP_ID_ONBOARD_COMPUTER,
            ):
                # Terminal cues belong to the onboard computer (or a
                # broadcast), not to PX4's autopilot component 1.
                return

        params = self._params(message)

        if command == MAV_CMD_USER_1:
            if not all(math.isfinite(value) for value in params):
                self._send_ack(command, MAV_RESULT_DENIED)
                return

            closing_speed = params[3]
            min_altitude = params[4]
            grant_ttl_ms = (
                int(round(params[5])) if params[5] > 0 else 500
            )

            self._cue_sequence += 1
            cue = TerminalPursuitCue(
                track_id="c2",
                target_enu_pos=(params[0], params[1], params[2]),
                target_enu_vel=(0.0, 0.0, 0.0),
                closing_speed_mps=max(0.0, closing_speed),
                min_altitude_enu=min_altitude,
                grant_ttl_ms=max(1, grant_ttl_ms),
                timestamp_monotonic=self._clock(),
            )
            self._cues.append(cue)
            self._last_cue = cue
            self._terminal_active = True
            self._send_ack(command, MAV_RESULT_ACCEPTED)

            if self._on_cue is not None:
                self._on_cue(cue)

        elif command == MAV_CMD_USER_2:
            self._cues.clear()
            self._revoke_requested = True
            self._terminal_active = False
            self._send_ack(command, MAV_RESULT_ACCEPTED)

            if self._on_revoke is not None:
                self._on_revoke()

    # ------------------------------------------------------------------
    # event queues
    # ------------------------------------------------------------------

    def take_cue(self) -> TerminalPursuitCue | None:
        if not self._cues:
            return None
        return self._cues.pop(0)

    def take_revoke(self) -> bool:
        if not self._revoke_requested:
            return False
        self._revoke_requested = False
        return True

    # common alternate names for embedding code and tests
    pop_cue = take_cue
    pop_revoke = take_revoke

    # ------------------------------------------------------------------
    # outbound
    # ------------------------------------------------------------------

    def _send_ack(self, command: int, result: int) -> None:
        if not self._acknowledge_commands:
            return

        ack = getattr(self._mavio, "command_ack_send", None)
        if callable(ack):
            ack(command, result)

    def command_long(
        self, command: int, params: Sequence[float]
    ) -> None:
        values = [float(value) for value in list(params)[:7]]
        while len(values) < 7:
            values.append(0.0)

        self._command_executions.append((int(command), tuple(values)))
        self._mavio.command_long_send(
            self.target_system,
            self.target_component,
            int(command),
            0,
            *values,
        )

    def send_velocity_enu(
        self,
        vx: float,
        vy: float,
        vz: float,
        yaw_deg: float | None = None,
    ) -> None:
        vn, ve, vd = enu_to_ned(vx, vy, vz)

        if yaw_deg is None:
            type_mask = VELOCITY_TYPE_MASK_NO_YAW
            yaw_rad = 0.0
        else:
            type_mask = VELOCITY_TYPE_MASK_YAW
            yaw_rad = math.radians(float(yaw_deg))

        self._mavio.set_position_target_local_ned_send(
            0,
            self.target_system,
            self.target_component,
            MAV_FRAME_LOCAL_NED,
            type_mask,
            0.0,
            0.0,
            0.0,
            vn,
            ve,
            vd,
            0.0,
            0.0,
            0.0,
            yaw_rad,
            0.0,
        )
        self._velocity_setpoints.append((vn, ve, vd))

    def request_offboard_mode(self) -> None:
        self.command_long(
            MAV_CMD_DO_SET_MODE,
            (
                float(MAV_MODE_FLAG_CUSTOM_MODE_ENABLED),
                float(PX4_CUSTOM_MAIN_MODE_OFFBOARD),
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
            ),
        )

    def release_offboard_to_hold(self) -> None:
        self.command_long(
            MAV_CMD_DO_SET_MODE,
            (
                float(MAV_MODE_FLAG_CUSTOM_MODE_ENABLED),
                float(PX4_CUSTOM_MAIN_MODE_AUTO),
                float(PX4_CUSTOM_SUB_MODE_AUTO_LOITER),
                0.0,
                0.0,
                0.0,
                0.0,
            ),
        )

    # common alternate names
    request_offboard = request_offboard_mode
    release_to_hold = release_offboard_to_hold

    # ------------------------------------------------------------------
    # telemetry
    # ------------------------------------------------------------------

    def telemetry(self) -> DroneTelemetry:
        x, y, z = ned_to_enu(
            self._north_m, self._east_m, self._down_m
        )
        vx, vy, vz = ned_to_enu(
            self._vn_mps, self._ve_mps, self._vd_mps
        )

        if self._terminal_active:
            state = DroneState.ENGAGING
        elif self._armed:
            state = DroneState.PATROL
        else:
            state = DroneState.DISARMED

        return DroneTelemetry(
            drone_id="mavlink_edge",
            timestamp_utc=self._utc_clock(),
            x=x,
            y=y,
            z=z,
            vx=vx,
            vy=vy,
            vz=vz,
            heading=self._heading_deg,
            roll=self._roll_deg,
            pitch=self._pitch_deg,
            state=state,
            battery_pct=self._battery_pct,
            gps_fix=self._gps_fix,
            is_armed=self._armed,
            is_airborne=bool(self._armed and z > 2.0),
        )

    def close(self) -> None:
        try:
            self._mav.close()
        except Exception:  # noqa: BLE001 - closing must not raise
            logger.exception("closing companion MAVLink connection failed")


# Convenient concrete alias for callers that prefer the module-style name.
MavlinkEdgeLink = PyMavlinkEdgeLink

__all__ = (
    "DEFAULT_EDGE_CONNECTION",
    "EdgeLinkState",
    "EdgeMavlinkLink",
    "MAV_CMD_USER_1",
    "MAV_CMD_USER_2",
    "MavlinkEdgeLink",
    "PyMavlinkEdgeLink",
    "VELOCITY_TYPE_MASK_NO_YAW",
    "VELOCITY_TYPE_MASK_YAW",
    "decode_px4_mode",
)
