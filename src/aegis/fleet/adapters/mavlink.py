"""MAVLink drone adapter for real vehicles.

Implements :class:`DroneInterface` over MAVLink, which covers PX4 and
ArduPilot and most vendor autopilots that speak the protocol. This is how
Aegis flies something other than a simulation: it commands the vehicle to
a station, not into a target.

The transport sits behind :class:`MavlinkLink`, so the adapter is testable
without pymavlink. Production uses :class:`PyMavlinkLink`, which imports
pymavlink lazily; tests inject a recording fake.

**Boundary.** ``engage_target`` raises ``NotImplementedError``. Aegis
authorizes a commit and hands off; it does not actuate an effector. That
is a deliberate product boundary, not an unfinished method.

Frames: Aegis works in ENU metres (x east, y north, z up). MAVLink local
frames are NED (x north, y east, z down). Every conversion is explicit.

Offboard: PX4 only honours local position setpoints in offboard mode, and
only while they stream at 2 Hz or harder. The adapter requests the mode
once, on the first setpoint, and callers are expected to keep commanding
— which the fleet controllers do every cycle.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
    DroneState,
    DroneTelemetry,
    SensorInfo,
)
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.models import TerminalPursuitCue

logger = logging.getLogger(__name__)


# MAV_CMD identifiers, kept local so importing this module does not
# require pymavlink.
MAV_CMD_NAV_LAND = 21
MAV_CMD_NAV_TAKEOFF = 22
MAV_CMD_NAV_RETURN_TO_LAUNCH = 20
MAV_CMD_DO_CHANGE_SPEED = 178
MAV_CMD_COMPONENT_ARM_DISARM = 400
MAV_CMD_DO_SET_MODE = 176
MAV_CMD_USER_1 = 31000
MAV_CMD_USER_2 = 31001

MAV_COMP_ID_ALL = 0
MAV_COMP_ID_ONBOARD_COMPUTER = 191

MAV_MODE_FLAG_CUSTOM_MODE_ENABLED = 1

# PX4 custom main mode. ArduPilot has its own numbering; a vendor adapter
# can override this, and the SITL rig is what validates the choice.
PX4_CUSTOM_MAIN_MODE_OFFBOARD = 6

DEFAULT_CONNECTION = "udp:127.0.0.1:14540"


def open_mavlink_connection(
    connection: str,
    *,
    source_system: int,
    mavutil_module: Any | None = None,
):
    """Open a pymavlink connection with local-SITL-safe UDP semantics.

    ``udp:host:port`` is a client endpoint (the legacy ``udpin:`` spelling
    remains the listening form), unless ``AEGIS_MAVLINK_UDP_LISTEN`` is set.
    The SITL fanout launcher sets that flag for consumer processes so the
    same ``udp:`` strings bind their dedicated local proxy ports.  On
    Windows pymavlink normally binds a UDP output socket to the *destination*
    port, which prevents C2 and a companion computer from sharing one
    simulated PX4 endpoint.  For UDP output links we let the socket take an
    ephemeral local port instead.
    """

    if mavutil_module is None:
        from pymavlink import mavutil as mavutil_module

    listen_udp = os.environ.get(
        "AEGIS_MAVLINK_UDP_LISTEN", ""
    ).strip().lower() in ("1", "true", "yes", "on")
    options: dict[str, Any] = {}

    if connection.startswith("udp:"):
        options["input"] = listen_udp

    patched_platform = False
    real_system = None

    if connection.startswith(("udp:", "udpout:")) and not (
        listen_udp and connection.startswith("udp:")
    ):
        import platform

        real_system = platform.system

        if real_system() == "Windows":
            platform.system = lambda: "Linux"  # type: ignore[assignment]
            patched_platform = True

    try:
        return mavutil_module.mavlink_connection(
            connection, source_system=source_system, **options
        )
    finally:
        if patched_platform:
            platform.system = real_system  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------


def enu_to_ned(
    x: float, y: float, z: float
) -> tuple[float, float, float]:
    """Convert Aegis ENU metres to MAVLink NED metres."""

    return (y, x, -z)


def ned_to_enu(
    north: float, east: float, down: float
) -> tuple[float, float, float]:
    """Convert MAVLink NED metres to Aegis ENU metres."""

    return (east, north, -down)


# ---------------------------------------------------------------------------
# link abstraction
# ---------------------------------------------------------------------------


@dataclass
class MavlinkTelemetry:
    """Decoded vehicle state, still in NED."""

    north_m: float = 0.0
    east_m: float = 0.0
    down_m: float = 0.0
    vn_mps: float = 0.0
    ve_mps: float = 0.0
    vd_mps: float = 0.0
    heading_deg: float = 0.0
    roll_deg: float = 0.0
    pitch_deg: float = 0.0
    battery_pct: float = 100.0
    gps_fix: int = 0
    armed: bool = False
    heartbeat_age_s: float = 999.0
    amsl_m: float = 0.0


class MavlinkLink(Protocol):
    """What the adapter needs from a transport."""

    def command_long(
        self,
        command: int,
        params: Sequence[float],
        target_component: int | None = None,
    ) -> None: ...

    def position_target_ned(
        self,
        north_m: float,
        east_m: float,
        down_m: float,
        vn_mps: float,
        ve_mps: float,
        vd_mps: float,
        yaw_deg: float | None,
    ) -> None: ...

    def velocity_target_ned(
        self,
        vn_mps: float,
        ve_mps: float,
        vd_mps: float,
        yaw_deg: float | None,
    ) -> None: ...

    def telemetry(self) -> MavlinkTelemetry: ...

    def close(self) -> None: ...


class PyMavlinkLink:
    """MAVLink transport backed by pymavlink.

    pymavlink is imported lazily so that importing this module — and
    therefore the whole test suite — does not need it installed.
    """

    def __init__(
        self,
        connection: str = DEFAULT_CONNECTION,
        source_system: int = 1,
        target_system: int = 1,
        target_component: int = 1,
    ) -> None:
        from pymavlink import mavutil

        self._mavutil = mavutil
        self._mav = open_mavlink_connection(
            connection,
            source_system=source_system,
            mavutil_module=mavutil,
        )
        self.target_system = target_system
        self.target_component = target_component
        self._telemetry = MavlinkTelemetry()
        self._last_heartbeat: float | None = None
        self._last_sent_heartbeat: float = 0.0

    # -- inbound ------------------------------------------------------

    def telemetry(self) -> MavlinkTelemetry:
        now = time.monotonic()
        if now - self._last_sent_heartbeat >= 1.0:
            self._mav.mav.heartbeat_send(
                self._mavutil.mavlink.MAV_TYPE_GCS,
                self._mavutil.mavlink.MAV_AUTOPILOT_INVALID,
                0,
                0,
                0,
            )
            self._last_sent_heartbeat = now
        self._drain()

        if self._last_heartbeat is None:
            self._telemetry.heartbeat_age_s = 999.0
        else:
            self._telemetry.heartbeat_age_s = (
                time.monotonic() - self._last_heartbeat
            )

        return self._telemetry

    def _drain(self) -> None:
        while True:
            message = self._mav.recv_match(blocking=False)

            if message is None:
                return

            self._handle(message)

    def _handle(self, message: object) -> None:
        kind = message.get_type()

        if kind == "HEARTBEAT":
            self._last_heartbeat = time.monotonic()
            self._telemetry.armed = bool(
                message.base_mode
                & self._mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED
            )

        elif kind == "LOCAL_POSITION_NED":
            self._telemetry.north_m = float(message.x)
            self._telemetry.east_m = float(message.y)
            self._telemetry.down_m = float(message.z)
            self._telemetry.vn_mps = float(message.vx)
            self._telemetry.ve_mps = float(message.vy)
            self._telemetry.vd_mps = float(message.vz)

        elif kind == "ATTITUDE":
            self._telemetry.heading_deg = math.degrees(
                float(message.yaw)
            ) % 360.0
            self._telemetry.roll_deg = math.degrees(
                getattr(message, "roll", 0.0)
            )
            self._telemetry.pitch_deg = math.degrees(
                getattr(message, "pitch", 0.0)
            )

        elif kind == "GPS_RAW_INT":
            self._telemetry.gps_fix = int(message.fix_type)

        elif kind == "GLOBAL_POSITION_INT":
            self._telemetry.amsl_m = float(message.alt) / 1000.0

        elif kind == "SYS_STATUS":
            remaining = message.battery_remaining

            if remaining is not None and remaining >= 0:
                self._telemetry.battery_pct = float(remaining)

    # -- outbound -----------------------------------------------------

    def command_long(
        self,
        command: int,
        params: Sequence[float],
        target_component: int | None = None,
    ) -> None:
        values = list(params)[:7]

        while len(values) < 7:
            values.append(0.0)

        component = (
            self.target_component
            if target_component is None
            else int(target_component)
        )

        self._mav.mav.command_long_send(
            self.target_system,
            component,
            command,
            0,
            *values,
        )

    def position_target_ned(
        self,
        north_m: float,
        east_m: float,
        down_m: float,
        vn_mps: float,
        ve_mps: float,
        vd_mps: float,
        yaw_deg: float | None,
    ) -> None:
        # type_mask: use position (and yaw when given); ignore everything else
        if yaw_deg is None:
            type_mask = 0b111111111000
            yaw_rad = 0.0
        else:
            type_mask = 0b101111111000
            yaw_rad = math.radians(yaw_deg)

        self._drain()
        self._mav.mav.set_position_target_local_ned_send(
            0,
            self.target_system,
            self.target_component,
            self._mavutil.mavlink.MAV_FRAME_LOCAL_NED,
            type_mask,
            north_m,
            east_m,
            down_m,
            vn_mps,
            ve_mps,
            vd_mps,
            0.0,
            0.0,
            0.0,
            yaw_rad,
            0.0,
        )

    def velocity_target_ned(
        self,
        vn_mps: float,
        ve_mps: float,
        vd_mps: float,
        yaw_deg: float | None,
    ) -> None:
        """Send a velocity setpoint; position and acceleration are ignored."""

        if yaw_deg is None:
            type_mask = 0b110111000111
            yaw_rad = 0.0
        else:
            type_mask = 0b100111000111
            yaw_rad = math.radians(yaw_deg)

        self._drain()
        self._mav.mav.set_position_target_local_ned_send(
            0,
            self.target_system,
            self.target_component,
            self._mavutil.mavlink.MAV_FRAME_LOCAL_NED,
            type_mask,
            0.0,
            0.0,
            0.0,
            vn_mps,
            ve_mps,
            vd_mps,
            0.0,
            0.0,
            0.0,
            yaw_rad,
            0.0,
        )

    def close(self) -> None:
        try:
            self._mav.close()

        except Exception:  # noqa: BLE001 - closing must not raise
            pass


# ---------------------------------------------------------------------------
# vehicle adapter
# ---------------------------------------------------------------------------


class MAVLinkDrone(DroneInterface):
    """A vehicle Aegis flies over MAVLink."""

    def __init__(
        self,
        drone_id: str,
        asset_id: str,
        role: DroneRole,
        capabilities: Capability = Capability.NONE,
        connection: str = DEFAULT_CONNECTION,
        source_system: int = 1,
        target_system: int = 1,
        target_component: int = 1,
        heartbeat_timeout_s: float = 3.0,
        minimum_gps_fix: int = 0,
        max_plausible_speed_mps: float = 60.0,
        link: MavlinkLink | None = None,
        link_factory: Callable[[], MavlinkLink] | None = None,
    ) -> None:
        super().__init__(
            drone_id=drone_id,
            asset_id=asset_id,
            role=role,
            capabilities=capabilities,
        )

        self._connection = connection
        self._source_system = source_system
        self._target_system = target_system
        self._target_component = target_component
        self._heartbeat_timeout_s = heartbeat_timeout_s
        self._minimum_gps_fix = int(minimum_gps_fix)
        self._max_plausible_speed_mps = float(
            max_plausible_speed_mps
        )

        self._link = link
        self._link_factory = link_factory

        self._connected = False
        self._state = DroneState.IDLE
        self._target_id: str | None = None
        self._offboard = False
        self._terminal_cue: TerminalPursuitCue | None = None
        self._onboard_camera: Any = None

        # baseline for the plausibility check: a local position is only
        # meaningful once the estimator has converged
        self._last_position: tuple[float, float, float] | None = None
        self._last_position_utc = 0.0

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        if self._link is None:
            factory = self._link_factory

            if factory is None:
                factory = lambda: PyMavlinkLink(  # noqa: E731
                    self._connection,
                    source_system=self._source_system,
                    target_system=self._target_system,
                    target_component=self._target_component,
                )

            self._link = factory()

        deadline = time.monotonic() + self._heartbeat_timeout_s
        telemetry = self._link.telemetry()
        while telemetry.heartbeat_age_s > self._heartbeat_timeout_s and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            telemetry = self._link.telemetry()

        if telemetry.heartbeat_age_s > self._heartbeat_timeout_s:
            raise ConnectionError(
                f"{self._drone_id}: no MAVLink heartbeat on "
                f"{self._connection}"
            )

        self._connected = True
        self._state = DroneState.IDLE
        self._last_position = None
        self._last_position_utc = 0.0

        logger.info(
            "%s connected over MAVLink (%s)",
            self._drone_id,
            self._connection,
        )

    async def disconnect(self) -> None:
        if self._link is not None:
            self._link.close()
            self._link = None

        self._connected = False
        self._state = DroneState.DISARMED
        self._last_position = None
        self._last_position_utc = 0.0

    # ------------------------------------------------------------------
    # telemetry
    # ------------------------------------------------------------------

    async def get_telemetry(self) -> DroneTelemetry:
        link = self._require_link()
        state = link.telemetry()

        if state.heartbeat_age_s > self._heartbeat_timeout_s:
            raise ConnectionError(
                f"{self._drone_id}: heartbeat lost "
                f"({state.heartbeat_age_s:.1f} s)"
            )

        # A local position is only meaningful once the estimator has
        # converged. Off by default: PX4 SITL reports no GPS fix even
        # when its positions are sound, so enabling this is a decision
        # for a real site (minimum_gps_fix: 3), not a blanket default.
        if state.gps_fix < self._minimum_gps_fix:
            raise ConnectionError(
                f"{self._drone_id}: position untrusted "
                f"(gps fix {state.gps_fix} < "
                f"{self._minimum_gps_fix})"
            )

        self._check_plausible(state)

        x, y, z = ned_to_enu(
            state.north_m, state.east_m, state.down_m
        )
        vx, vy, vz = ned_to_enu(
            state.vn_mps, state.ve_mps, state.vd_mps
        )

        return DroneTelemetry(
            drone_id=self._drone_id,
            timestamp_utc=time.time(),
            x=x,
            y=y,
            z=z,
            vx=vx,
            vy=vy,
            vz=vz,
            heading=state.heading_deg,
            roll=state.roll_deg,
            pitch=state.pitch_deg,
            state=self._state,
            battery_pct=state.battery_pct,
            gps_fix=state.gps_fix,
            is_armed=state.armed,
            is_airborne=state.armed and z > 1.0,
        )

    async def get_onboard_sensors(self) -> list[SensorInfo]:
        sensors: list[SensorInfo] = []

        if self.has_capability(Capability.EO_CAMERA) or (
            self.has_capability(Capability.IR_CAMERA)
        ):
            sensors.append(
                SensorInfo(
                    sensor_id=f"{self._drone_id}_gimbal",
                    sensor_type="camera",
                    mount=self._drone_id,
                    position=(0.0, 0.0, 0.0),
                    update_rate_hz=30.0,
                )
            )

        if self.has_capability(Capability.RF_DETECTOR):
            sensors.append(
                SensorInfo(
                    sensor_id=f"{self._drone_id}_rf",
                    sensor_type="rf",
                    mount=self._drone_id,
                    position=(0.0, 0.0, 0.0),
                    update_rate_hz=5.0,
                )
            )

        return sensors

    # ------------------------------------------------------------------
    # basic commands
    # ------------------------------------------------------------------

    async def arm(self) -> None:
        self._require_link().command_long(
            MAV_CMD_COMPONENT_ARM_DISARM, (1.0, 0, 0, 0, 0, 0, 0)
        )
        self._state = DroneState.ARMING

    async def disarm(self) -> None:
        self._require_link().command_long(
            MAV_CMD_COMPONENT_ARM_DISARM, (0.0, 0, 0, 0, 0, 0, 0)
        )
        self._state = DroneState.DISARMED

    async def takeoff(self, altitude_m: float) -> None:
        link = self._require_link()
        amsl = link.telemetry().amsl_m
        nan = float("nan")
        link.command_long(
            MAV_CMD_NAV_TAKEOFF,
            (0.0, 0.0, 0.0, nan, nan, nan, amsl + altitude_m),
        )
        self._state = DroneState.TAKEOFF

    async def land(self) -> None:
        self._require_link().command_long(
            MAV_CMD_NAV_LAND, (0.0,) * 7
        )
        self._state = DroneState.LANDING

    async def return_to_home(self) -> None:
        self._require_link().command_long(
            MAV_CMD_NAV_RETURN_TO_LAUNCH, (0.0,) * 7
        )
        self._state = DroneState.RETURNING

    async def goto(
        self, x: float, y: float, z: float, speed: float
    ) -> None:
        link = self._require_link()
        north, east, down = enu_to_ned(x, y, z)

        if speed > 0:
            link.command_long(
                MAV_CMD_DO_CHANGE_SPEED,
                (1.0, speed, -1.0, 0.0, 0.0, 0.0, 0.0),
            )

        self._ensure_offboard()
        link.position_target_ned(
            north, east, down, 0.0, 0.0, 0.0, None
        )
        self._state = DroneState.PATROL

    async def loiter(
        self, x: float, y: float, z: float, radius: float
    ) -> None:
        """Hold a station.

        A true orbit is not portable across autopilots, so this commands
        the point and lets the vehicle's own loiter behaviour hold it.
        """

        north, east, down = enu_to_ned(x, y, z)

        self._ensure_offboard()
        self._require_link().position_target_ned(
            north, east, down, 0.0, 0.0, 0.0, None
        )
        self._state = DroneState.PATROL

    # ------------------------------------------------------------------
    # tactical commands
    # ------------------------------------------------------------------

    async def track_target(self, target_id: str) -> None:
        """Record the pursuit target.

        The intercept geometry is computed by the fleet controller, which
        issues ``goto`` calls; this adapter does not fly its own pursuit.
        """

        self._target_id = target_id
        self._state = DroneState.TRACKING

    async def engage_target(
        self,
        target_id: str,
        countermeasure: CountermeasureType,
    ) -> None:
        raise NotImplementedError(
            "MAVLinkDrone does not actuate a countermeasure. Aegis "
            "authorizes a commit and hands off to an external effector "
            "component; see the scope boundary in README.md."
        )

    async def send_velocity_enu(
        self,
        vx: float,
        vy: float,
        vz: float,
        yaw_deg: float | None = None,
    ) -> None:
        """Stream a velocity setpoint in ENU, converted to NED."""

        vn, ve, vd = enu_to_ned(vx, vy, vz)
        link = self._require_link()
        self._ensure_offboard()
        link.velocity_target_ned(vn, ve, vd, yaw_deg)

    async def send_terminal_cue(
        self, cue: TerminalPursuitCue
    ) -> None:
        """Serialize a terminal cue as MAV_CMD_USER_1 for the companion.

        The command is addressed to companion component 191, not PX4's
        autopilot component 1, so the flight controller does not warn on
        an intentionally companion-owned command.

        Parameters: target east, target north, target up (ENU metres),
        closing speed (m/s), terrain altitude floor (ENU metres),
        grant TTL (ms), reserved.
        """

        self._terminal_cue = cue
        self._target_id = cue.track_id

        link = self._link

        if link is None:
            link = self._require_link()

        self._command_long_to_companion(
            link,
            MAV_CMD_USER_1,
            (
                float(cue.target_enu_pos[0]),
                float(cue.target_enu_pos[1]),
                float(cue.target_enu_pos[2]),
                float(cue.closing_speed_mps),
                float(cue.min_altitude_enu),
                float(cue.grant_ttl_ms),
                0.0,
            ),
        )

    @staticmethod
    def _command_long_to_companion(
        link: MavlinkLink,
        command: int,
        params: Sequence[float],
    ) -> None:
        """Address a terminal command to the onboard companion component.

        PX4's commander owns component 1 and logs unsupported-command
        warnings for USER_1/USER_2.  The companion daemon is component
        191; older/recording links that predate the target override fall
        back to their two-argument method.
        """

        try:
            link.command_long(
                command,
                params,
                target_component=MAV_COMP_ID_ONBOARD_COMPUTER,
            )
        except TypeError:
            link.command_long(command, params)

    async def revoke_terminal_cue(self) -> None:
        self._terminal_cue = None

        if self._link is not None:
            try:
                self._command_long_to_companion(
                    self._link,
                    MAV_CMD_USER_2,
                    (0.0,) * 7,
                )
            except Exception:  # noqa: BLE001 - revoke still clears locally
                logger.exception(
                    "%s: failed to send USER_2 revoke",
                    self._drone_id,
                )

    @property
    def terminal_cue(self) -> TerminalPursuitCue | None:
        return self._terminal_cue

    @property
    def flight_mode(self) -> str:
        """Expose the last MAVLink mode reported by the autopilot."""

        link = self._link
        if link is None:
            return "UNKNOWN"
        return str(getattr(link, "flight_mode", "UNKNOWN"))

    @property
    def pilot_override_latched(self) -> bool:
        """True when the transport reports a latched pilot takeover."""

        link = self._link
        return bool(
            getattr(link, "pilot_override_latched", False)
        )

    @property
    def onboard_camera(self) -> Any:
        """The camera pipeline exposed for this vehicle's edge controller."""

        return self._onboard_camera

    def bind_onboard_camera(self, pipeline: Any) -> None:
        """Attach the configured onboard camera pipeline."""

        self._onboard_camera = pipeline

    async def abort(self) -> None:
        """Stop where you are: command the current position as a hold."""

        telemetry = self._require_link().telemetry()

        self._ensure_offboard()
        self._require_link().position_target_ned(
            telemetry.north_m,
            telemetry.east_m,
            telemetry.down_m,
            0.0,
            0.0,
            0.0,
            None,
        )

        self._target_id = None
        self._state = DroneState.IDLE

    async def set_formation(
        self,
        formation: str,
        position_index: int,
        leader_id: str | None = None,
    ) -> None:
        """No standard MAVLink message for formation slots.

        Formation geometry is computed by the swarm coordinator, which
        issues per-vehicle `goto` calls instead.
        """

        logger.debug(
            "%s: set_formation(%s, %d) is handled by the coordinator",
            self._drone_id,
            formation,
            position_index,
        )

    # ------------------------------------------------------------------
    # status
    # ------------------------------------------------------------------

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def current_state(self) -> DroneState:
        return self._state

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _ensure_offboard(self) -> None:
        """Switch the autopilot into offboard mode, once.

        PX4 ignores local position setpoints outside offboard mode, and
        drops out of it if setpoints stop arriving for roughly half a
        second. Callers that need the vehicle to hold a course must keep
        calling ``goto`` at 2 Hz or better — the fleet controllers already
        do, because tasking runs every cycle.
        """

        if self._offboard:
            return

        self._require_link().command_long(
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

        self._offboard = True

        logger.info("%s: offboard mode requested", self._drone_id)

    def _check_plausible(self, state: MavlinkTelemetry) -> None:
        """Refuse a position that implies the vehicle teleported.

        The check only runs across a meaningful interval: several callers
        read telemetry inside one cycle, and local position jitters by
        centimetres, which would otherwise look like a jump.
        """

        now = time.time()
        position = (state.north_m, state.east_m, state.down_m)

        if self._last_position is None:
            self._last_position = position
            self._last_position_utc = now
            return

        elapsed = now - self._last_position_utc

        if elapsed < 0.05:
            return

        moved = math.dist(position, self._last_position)
        implied = moved / elapsed

        if implied > self._max_plausible_speed_mps:
            raise ConnectionError(
                f"{self._drone_id}: position untrusted "
                f"({implied:.0f} m/s implied over "
                f"{elapsed * 1000:.0f} ms, "
                f"{self._last_position} -> {position})"
            )

        self._last_position = position
        self._last_position_utc = now

    def _require_link(self) -> MavlinkLink:
        if self._link is None or not self._connected:
            raise ConnectionError(
                f"{self._drone_id}: not connected"
            )

        return self._link
