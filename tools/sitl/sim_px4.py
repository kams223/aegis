"""Lightweight simulated PX4 MAVLink endpoint for headless SITL tests.

This is not a flight simulator. It is a deterministic MAVLink state
responder: it binds one UDP port, accepts C2 and companion clients, emits
PX4 heartbeats/position/attitude, applies position or velocity setpoints
with simple kinematics, and honours arm, takeoff, mode, speed, RTL and
terminal-cue commands.  It is deliberately small enough for CI while still
exercising the real UDP/MAVLink stack. ``--connect`` attaches it to the
launcher fanout proxy, and ``--origin`` publishes GLOBAL_POSITION_INT in
the configured WGS84 frame.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

try:
    from pymavlink import mavutil as _mavutil
except ImportError:  # pragma: no cover - optional dependency
    _mavutil = None

from aegis.core.coordinates import (  # noqa: E402
    EnuOrigin,
    EnuPosition,
    GeoPosition,
    enu_to_geo,
)
from aegis.fleet.adapters.mavlink import (  # noqa: E402
    MAV_CMD_COMPONENT_ARM_DISARM,
    MAV_CMD_DO_CHANGE_SPEED,
    MAV_CMD_DO_SET_MODE,
    MAV_CMD_NAV_LAND,
    MAV_CMD_NAV_RETURN_TO_LAUNCH,
    MAV_CMD_NAV_TAKEOFF,
    MAV_CMD_USER_1,
    MAV_CMD_USER_2,
    MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
    PX4_CUSTOM_MAIN_MODE_OFFBOARD,
    enu_to_ned,
    ned_to_enu,
)

MAV_TYPE_QUADROTOR = 2
MAV_AUTOPILOT_PX4 = 12
MAV_MODE_FLAG_SAFETY_ARMED = 128
MAV_STATE_ACTIVE = 4
PX4_CUSTOM_MAIN_MODE_POSCTL = 3
PX4_CUSTOM_MAIN_MODE_AUTO = 4
PX4_CUSTOM_MAIN_MODE_MANUAL = 1
PX4_CUSTOM_MAIN_MODE_ALTCTL = 2
PX4_CUSTOM_MAIN_MODE_ACRO = 5
PX4_CUSTOM_MAIN_MODE_STABILIZED = 7
PX4_CUSTOM_MAIN_MODE_RATTITUDE = 8
PX4_CUSTOM_SUB_MODE_AUTO_LOITER = 3
PX4_CUSTOM_SUB_MODE_AUTO_RTL = 5

_MAIN_MODES = {
    PX4_CUSTOM_MAIN_MODE_MANUAL: "MANUAL",
    PX4_CUSTOM_MAIN_MODE_ALTCTL: "ALTCTL",
    PX4_CUSTOM_MAIN_MODE_POSCTL: "POSCTL",
    PX4_CUSTOM_MAIN_MODE_AUTO: "AUTO",
    PX4_CUSTOM_MAIN_MODE_ACRO: "ACRO",
    PX4_CUSTOM_MAIN_MODE_OFFBOARD: "OFFBOARD",
    PX4_CUSTOM_MAIN_MODE_STABILIZED: "STABILIZED",
    PX4_CUSTOM_MAIN_MODE_RATTITUDE: "RATTITUDE",
}


class _Writer:
    def __init__(self) -> None:
        self.buffer = bytearray()

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)


class _NullWriter:
    def write(self, data: bytes) -> None:
        return None


class SimulatedPx4Endpoint:
    """One UDP MAVLink endpoint representing a PX4 vehicle."""

    def __init__(
        self,
        *,
        system_id: int,
        port: int,
        initial_enu: tuple[float, float, float] = (0.0, 0.0, 0.0),
        host: str = "127.0.0.1",
        max_speed_mps: float = 30.0,
        telemetry_rate_hz: float = 20.0,
        status_file: Path | None = None,
        connect: bool = False,
        origin: tuple[float, float, float] | None = None,
    ) -> None:
        if _mavutil is None:
            raise ImportError(
                "pymavlink is required for SimulatedPx4Endpoint"
            )

        self.system_id = int(system_id)
        self.host = host
        self.port = int(port)
        self.max_speed_mps = float(max_speed_mps)
        self.telemetry_rate_hz = float(telemetry_rate_hz)
        self.status_file = Path(status_file) if status_file else None
        self.connect = bool(connect)
        self._origin = (
            None
            if origin is None
            else EnuOrigin(
                GeoPosition(
                    lat=float(origin[0]),
                    lon=float(origin[1]),
                    alt=float(origin[2]),
                )
            )
        )

        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        if self.connect:
            # The launcher's fanout proxy owns the PX4-facing port.
            # Connect to it from an ephemeral port instead of competing
            # for the public UDP bind.
            self._socket.bind((host, 0))
        else:
            self._socket.bind((host, self.port))

        self._socket.setblocking(False)

        initial_ned = enu_to_ned(*initial_enu)
        self._home_ned = initial_ned
        self._position_ned = initial_ned
        self._velocity_ned = (0.0, 0.0, 0.0)
        self._position_target_ned: tuple[float, float, float] | None = None
        self._velocity_target_ned: tuple[float, float, float] | None = None
        self._speed = 15.0
        self._armed = False
        self._custom_mode = PX4_CUSTOM_MAIN_MODE_POSCTL << 16
        self._flight_mode = "POSCTL"
        self._max_step_m = 0.0
        self._max_vertical_setpoint = 0.0

        self._clients: dict[tuple[str, int], float] = {}
        if self.connect:
            # The fanout proxy is the one peer in connected mode. It
            # forwards every consumer's traffic to this endpoint and
            # broadcasts our telemetry back to those consumers.
            self._clients[(host, self.port)] = time.monotonic()
        self._parsers: dict[tuple[str, int], Any] = {}
        self._encoder_writer = _Writer()
        self._encoder = _mavutil.mavlink.MAVLink(
            self._encoder_writer,
            srcSystem=self.system_id,
            srcComponent=1,
        )
        self._null_writer = _NullWriter()

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = 0.0
        self._last_status_write = 0.0

        self._velocity_setpoint_count = 0
        self._position_setpoint_count = 0
        self._offboard_command_count = 0
        self._hold_command_count = 0
        self._offboard_commands_by_source: dict[str, int] = {}
        self._hold_commands_by_source: dict[str, int] = {}
        self._forwarded_cue_count = 0
        self._forwarded_revoke_count = 0
        self._last_velocity_enu: tuple[float, float, float] | None = None
        self._last_cue: list[float] | None = None

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def start(self) -> "SimulatedPx4Endpoint":
        if self._thread is not None and self._thread.is_alive():
            return self

        self._started_at = time.monotonic()
        self._thread = threading.Thread(
            target=self._run,
            name=f"sim-px4-{self.system_id}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

        try:
            self._socket.close()
        except OSError:
            pass

    def __enter__(self) -> "SimulatedPx4Endpoint":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    # ------------------------------------------------------------------
    # properties
    # ------------------------------------------------------------------

    @property
    def position_enu(self) -> tuple[float, float, float]:
        with self._lock:
            return ned_to_enu(*self._position_ned)

    @property
    def velocity_enu(self) -> tuple[float, float, float]:
        with self._lock:
            return ned_to_enu(*self._velocity_ned)

    @property
    def armed(self) -> bool:
        with self._lock:
            return self._armed

    @property
    def mode(self) -> str:
        with self._lock:
            return self._flight_mode

    def status(self) -> dict[str, Any]:
        with self._lock:
            position = ned_to_enu(*self._position_ned)
            velocity = ned_to_enu(*self._velocity_ned)
            return {
                "system_id": self.system_id,
                "port": self.port,
                "mode": self._flight_mode,
                "armed": self._armed,
                "position_enu": list(position),
                "velocity_enu": list(velocity),
                "speed_mps": self._speed,
                "max_step_m": self._max_step_m,
                "max_vertical_setpoint_mps": (
                    self._max_vertical_setpoint
                ),
                "clients": len(self._clients),
                "velocity_setpoints": self._velocity_setpoint_count,
                "position_setpoints": self._position_setpoint_count,
                "offboard_commands": self._offboard_command_count,
                "hold_commands": self._hold_command_count,
                "offboard_commands_by_source": dict(
                    self._offboard_commands_by_source
                ),
                "hold_commands_by_source": dict(
                    self._hold_commands_by_source
                ),
                "forwarded_cues": self._forwarded_cue_count,
                "forwarded_revokes": self._forwarded_revoke_count,
                "last_velocity_enu": (
                    list(self._last_velocity_enu)
                    if self._last_velocity_enu is not None
                    else None
                ),
                "last_cue": self._last_cue,
                "timestamp": time.time(),
            }

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------

    def _run(self) -> None:
        next_physics = time.monotonic()
        next_telemetry = 0.0
        next_heartbeat = 0.0
        telemetry_period = 1.0 / max(1.0, self.telemetry_rate_hz)

        while not self._stop.is_set():
            self._drain_socket()

            now = time.monotonic()

            if now >= next_physics:
                # Do not catch up an entire host scheduling gap in one
                # telemetry step: that makes the vehicle appear to
                # teleport to C2's telemetry plausibility check.
                with self._lock:
                    self._advance(
                        max(0.001, min(now - next_physics, 0.1))
                    )
                next_physics = now

            if now >= next_heartbeat:
                self._send_to_clients(self._encode_heartbeat())
                next_heartbeat = now + 0.2

            if now >= next_telemetry:
                self._send_to_clients(self._encode_local_position())
                self._send_to_clients(self._encode_attitude())
                self._send_to_clients(self._encode_gps_raw())
                self._send_to_clients(self._encode_global_position())
                next_telemetry = now + telemetry_period

            if (
                self.status_file is not None
                and now - self._last_status_write >= 0.05
            ):
                self._write_status()
                self._last_status_write = now

            time.sleep(0.01)

        if self.status_file is not None:
            self._write_status()

    def _drain_socket(self) -> None:
        while True:
            try:
                payload, address = self._socket.recvfrom(65535)
            except BlockingIOError:
                return
            except OSError:
                return

            with self._lock:
                self._clients[address] = time.monotonic()
                parser = self._parsers.get(address)
                if parser is None:
                    parser = _mavutil.mavlink.MAVLink(
                        self._null_writer, srcSystem=0xFE, srcComponent=0
                    )
                    self._parsers[address] = parser

            # Feed one datagram and drain any messages it held.
            message = parser.parse_char(payload)
            while message is not None:
                self._handle_message(message, address, payload)
                message = parser.parse_char(b"")

    def _handle_message(
        self,
        message: Any,
        sender: tuple[str, int],
        payload: bytes,
    ) -> None:
        kind = message.get_type()

        if kind == "COMMAND_LONG":
            self._handle_command(message, sender, payload)
        elif kind == "SET_POSITION_TARGET_LOCAL_NED":
            self._handle_setpoint(message)

    # ------------------------------------------------------------------
    # inbound commands
    # ------------------------------------------------------------------

    def _handle_command(
        self,
        message: Any,
        sender: tuple[str, int],
        payload: bytes,
    ) -> None:
        command = int(getattr(message, "command", -1))
        params = tuple(
            float(getattr(message, f"param{index}", 0.0))
            for index in range(1, 8)
        )

        if command in (MAV_CMD_USER_1, MAV_CMD_USER_2):
            # Forward the C2 grant/revoke to every other connected client
            # (the companion daemon is a second MAVLink client on this
            # simulated vehicle endpoint).
            if command == MAV_CMD_USER_1:
                with self._lock:
                    self._last_cue = list(params)
                    self._forwarded_cue_count += 1
            else:
                with self._lock:
                    self._forwarded_revoke_count += 1

            self._forward_raw(payload, sender)
            return

        if command == MAV_CMD_COMPONENT_ARM_DISARM:
            with self._lock:
                self._armed = bool(params[0] >= 0.5)
                if not self._armed:
                    self._position_target_ned = None
                    self._velocity_target_ned = None
                    self._velocity_ned = (0.0, 0.0, 0.0)
            return

        if command == MAV_CMD_NAV_TAKEOFF:
            with self._lock:
                altitude = (
                    params[6]
                    if math.isfinite(params[6]) and params[6] > 0.0
                    else 25.0
                )
                x, y, _ = self._position_ned
                self._position_target_ned = (x, y, -altitude)
                self._velocity_target_ned = None
                self._speed = max(self._speed, 8.0)
            return

        if command == MAV_CMD_NAV_RETURN_TO_LAUNCH:
            with self._lock:
                self._position_target_ned = self._home_ned
                self._velocity_target_ned = None
                self._custom_mode = (
                    (PX4_CUSTOM_SUB_MODE_AUTO_RTL << 24)
                    | (PX4_CUSTOM_MAIN_MODE_AUTO << 16)
                )
                self._flight_mode = "RTL"
            return

        if command == MAV_CMD_NAV_LAND:
            with self._lock:
                x, y, _ = self._position_ned
                self._position_target_ned = (x, y, 0.0)
                self._velocity_target_ned = None
            return

        if command == MAV_CMD_DO_CHANGE_SPEED:
            if math.isfinite(params[1]) and params[1] > 0.0:
                with self._lock:
                    self._speed = float(params[1])
            return

        if command == MAV_CMD_DO_SET_MODE:
            source_system = None
            getter = getattr(message, "get_srcSystem", None)
            if callable(getter):
                try:
                    source_system = str(int(getter()))
                except (TypeError, ValueError):
                    source_system = None
            self._set_mode(
                params[1], params[2], source_system=source_system
            )
            return

    def _set_mode(
        self,
        main_mode_raw: float,
        sub_mode_raw: float,
        *,
        source_system: str | None = None,
    ) -> None:
        main_mode = int(round(main_mode_raw))
        sub_mode = int(round(sub_mode_raw))
        label = _MAIN_MODES.get(main_mode, "UNKNOWN")

        with self._lock:
            self._custom_mode = (
                (max(0, sub_mode) << 24) | (max(0, main_mode) << 16)
            )
            if main_mode == PX4_CUSTOM_MAIN_MODE_AUTO:
                if sub_mode == PX4_CUSTOM_SUB_MODE_AUTO_RTL:
                    self._flight_mode = "RTL"
                elif sub_mode == PX4_CUSTOM_SUB_MODE_AUTO_LOITER:
                    self._flight_mode = "AUTO.LOITER"
                else:
                    self._flight_mode = f"AUTO.{sub_mode}"
            else:
                self._flight_mode = label

            if main_mode == PX4_CUSTOM_MAIN_MODE_OFFBOARD:
                self._offboard_command_count += 1
                if source_system is not None:
                    self._offboard_commands_by_source[source_system] = (
                        self._offboard_commands_by_source.get(
                            source_system, 0
                        )
                        + 1
                    )
            elif (
                main_mode == PX4_CUSTOM_MAIN_MODE_AUTO
                and sub_mode == PX4_CUSTOM_SUB_MODE_AUTO_LOITER
            ):
                self._hold_command_count += 1
                if source_system is not None:
                    self._hold_commands_by_source[source_system] = (
                        self._hold_commands_by_source.get(
                            source_system, 0
                        )
                        + 1
                    )
                # HOLD stops the vehicle; the companion stops streaming
                # as soon as the cue TTL expires.
                self._position_target_ned = None
                self._velocity_target_ned = None
                self._velocity_ned = (0.0, 0.0, 0.0)

    def _handle_setpoint(self, message: Any) -> None:
        type_mask = int(getattr(message, "type_mask", 0))
        position_enabled = (type_mask & 0b111) == 0
        velocity_enabled = (type_mask & 0b111000) == 0

        with self._lock:
            if velocity_enabled and not position_enabled:
                vx = float(message.vx)
                vy = float(message.vy)
                vz = float(message.vz)
                self._velocity_target_ned = (vx, vy, vz)
                self._position_target_ned = None
                self._velocity_setpoint_count += 1
                self._last_velocity_enu = ned_to_enu(vx, vy, vz)
                self._max_vertical_setpoint = max(
                    self._max_vertical_setpoint, abs(float(vz))
                )
            elif position_enabled:
                self._position_target_ned = (
                    float(message.x),
                    float(message.y),
                    float(message.z),
                )
                self._velocity_target_ned = None
                self._position_setpoint_count += 1

    def _forward_raw(
        self,
        payload: bytes,
        sender: tuple[str, int],
    ) -> None:
        with self._lock:
            addresses = list(self._clients)

        for address in addresses:
            if address == sender:
                continue
            try:
                self._socket.sendto(payload, address)
            except OSError:
                pass

    # ------------------------------------------------------------------
    # physics
    # ------------------------------------------------------------------

    def _advance(self, dt: float) -> None:
        if not self._armed:
            self._velocity_ned = (0.0, 0.0, 0.0)
            return

        before = self._position_ned
        target = self._position_target_ned
        if target is not None:
            error = tuple(
                target[index] - self._position_ned[index]
                for index in range(3)
            )
            distance = math.sqrt(sum(value * value for value in error))

            if distance <= 1e-3:
                self._velocity_ned = (0.0, 0.0, 0.0)
                self._position_target_ned = None
                return

            speed = min(self._speed, self.max_speed_mps, distance / max(dt, 1e-3))
            velocity = tuple(error[index] / distance * speed for index in range(3))
            self._position_ned = tuple(
                self._position_ned[index] + velocity[index] * dt
                for index in range(3)
            )
            self._velocity_ned = velocity
            self._max_step_m = max(
                self._max_step_m,
                math.dist(before, self._position_ned),
            )
            return

        velocity_target = self._velocity_target_ned
        if velocity_target is not None:
            horizontal = math.hypot(velocity_target[0], velocity_target[1])
            if horizontal > self.max_speed_mps:
                scale = self.max_speed_mps / horizontal
                velocity_target = (
                    velocity_target[0] * scale,
                    velocity_target[1] * scale,
                    velocity_target[2],
                )
            self._position_ned = tuple(
                self._position_ned[index] + velocity_target[index] * dt
                for index in range(3)
            )
            self._velocity_ned = velocity_target
            self._max_step_m = max(
                self._max_step_m,
                math.dist(before, self._position_ned),
            )
            return

        self._velocity_ned = (0.0, 0.0, 0.0)

    # ------------------------------------------------------------------
    # telemetry encoding
    # ------------------------------------------------------------------

    def _encode(self, method: str, *args) -> bytes:
        self._encoder_writer.buffer.clear()
        getattr(self._encoder, method)(*args)
        return bytes(self._encoder_writer.buffer)

    def _base_mode(self) -> int:
        mode = MAV_MODE_FLAG_CUSTOM_MODE_ENABLED
        if self._armed:
            mode |= MAV_MODE_FLAG_SAFETY_ARMED
        return mode

    def _encode_heartbeat(self) -> bytes:
        with self._lock:
            base_mode = self._base_mode()
            custom_mode = self._custom_mode

        return self._encode(
            "heartbeat_send",
            MAV_TYPE_QUADROTOR,
            MAV_AUTOPILOT_PX4,
            base_mode,
            custom_mode,
            MAV_STATE_ACTIVE,
        )

    def _encode_local_position(self) -> bytes:
        with self._lock:
            x, y, z = self._position_ned
            vx, vy, vz = self._velocity_ned

        return self._encode(
            "local_position_ned_send",
            0,
            x,
            y,
            z,
            vx,
            vy,
            vz,
        )

    def _encode_attitude(self) -> bytes:
        return self._encode(
            "attitude_send",
            0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
        )

    def _encode_gps_raw(self) -> bytes:
        # GPS fix is required by the runtime failsafe.  Local-frame
        # telemetry is still the authoritative position for Aegis; these
        # global fields simply report a valid three-dimensional fix.
        return self._encode(
            "gps_raw_int_send",
            0,
            3,
            0,
            0,
            0,
            100,
            100,
            0,
            0,
            12,
        )

    def _encode_global_position(self) -> bytes:
        with self._lock:
            east, north, up = ned_to_enu(*self._position_ned)

        if self._origin is not None:
            geo = enu_to_geo(
                EnuPosition(east=east, north=north, up=up),
                self._origin,
            )
            lat_int = int(round(geo.lat * 1e7))
            lon_int = int(round(geo.lon * 1e7))
            altitude_mm = int(round(geo.alt * 1000.0))
        else:
            # Backward-compatible unspecified origin: local-only tests
            # still get zero lat/lon but valid relative altitude.
            lat_int = 0
            lon_int = 0
            altitude_mm = int(round(max(0.0, up) * 1000.0))

        return self._encode(
            "global_position_int_send",
            0,
            lat_int,
            lon_int,
            altitude_mm,
            altitude_mm,
            0,
            0,
            0,
            0,
        )

    def _send_to_clients(self, payload: bytes) -> None:
        with self._lock:
            addresses = list(self._clients)

        for address in addresses:
            try:
                self._socket.sendto(payload, address)
            except OSError:
                pass

    def _write_status(self) -> None:
        assert self.status_file is not None
        self.status_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.status_file.with_suffix(
            self.status_file.suffix + ".tmp"
        )
        try:
            temporary.write_text(
                json.dumps(self.status()) + "\n", encoding="utf-8"
            )
            os.replace(temporary, self.status_file)
        except OSError:
            # A reader on Windows may momentarily hold the destination
            # open.  The next status tick will try again; a stale status
            # snapshot is preferable to killing the endpoint loop.
            return


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tools/sitl/sim_px4.py",
        description=(
            "Lightweight simulated PX4 MAVLink endpoint for headless SITL."
        ),
    )
    parser.add_argument("--system-id", type=int, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--initial-x", type=float, default=0.0)
    parser.add_argument("--initial-y", type=float, default=0.0)
    parser.add_argument("--initial-z", type=float, default=0.0)
    parser.add_argument("--max-speed", type=float, default=30.0)
    parser.add_argument(
        "--telemetry-hz", type=float, default=20.0
    )
    parser.add_argument("--status-file", type=Path, default=None)
    parser.add_argument("--ready-file", type=Path, default=None)
    parser.add_argument(
        "--connect",
        action="store_true",
        help=(
            "connect to the launcher fanout proxy on --port using an "
            "ephemeral local port instead of binding --port"
        ),
    )
    parser.add_argument(
        "--origin",
        default=None,
        metavar="LAT,LON,ALT",
        help=(
            "WGS84 origin for GLOBAL_POSITION_INT; omit for a "
            "local-frame-only endpoint"
        ),
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="optional run duration in seconds",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)

    origin: tuple[float, float, float] | None = None
    if arguments.origin:
        try:
            values = tuple(
                float(part)
                for part in arguments.origin.split(",")
            )
        except ValueError:
            values = ()

        if len(values) != 3:
            print(
                "--origin must be LAT,LON,ALT",
                file=sys.stderr,
            )
            return 2
        origin = (values[0], values[1], values[2])

    try:
        endpoint = SimulatedPx4Endpoint(
            system_id=arguments.system_id,
            port=arguments.port,
            initial_enu=(
                arguments.initial_x,
                arguments.initial_y,
                arguments.initial_z,
            ),
            max_speed_mps=arguments.max_speed,
            telemetry_rate_hz=arguments.telemetry_hz,
            status_file=arguments.status_file,
            connect=arguments.connect,
            origin=origin,
        )
    except Exception as error:  # noqa: BLE001 - CLI explains failure
        print(f"sim_px4: {error}", file=sys.stderr)
        return 2

    endpoint.start()

    if arguments.ready_file is not None:
        arguments.ready_file.parent.mkdir(
            parents=True, exist_ok=True
        )
        arguments.ready_file.write_text("ready\n", encoding="utf-8")

    try:
        deadline = (
            None
            if arguments.duration is None
            else time.monotonic() + arguments.duration
        )

        while not endpoint._stop.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                break
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        endpoint.stop()

    return 0


if __name__ == "__main__":  # pragma: no cover - script entry point
    raise SystemExit(main())
