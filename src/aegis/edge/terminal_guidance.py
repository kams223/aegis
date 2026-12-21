"""Onboard 50 Hz terminal-guidance loop.

The C2 hands off a ``TerminalPursuitCue`` at 10 Hz. This edge-side
controller may act only while a cue is fresh and unrevoked: a deadman
watchdog expires it after ``grant_ttl_ms`` and stops emitting velocity
setpoints. While active it turns camera pixels into an inertial line of
sight, estimates the LOS rate and emits a 3D proportional-navigation
velocity command, clamped by speed limits and the terrain altitude floor.
"""

from __future__ import annotations

import math
import time

from aegis.core.pinhole import (
    PinholeIntrinsics,
    image_point_to_camera_ray,
)
from aegis.core.types import DroneTelemetry
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.models import TerminalPursuitCue

Vector = tuple[float, float, float]
Matrix3 = tuple[Vector, Vector, Vector]

GRAVITY_MPS2 = 9.80665


def _dot(a: Vector, b: Vector) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vector, b: Vector) -> Vector:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _unit(v: Vector) -> Vector:
    length = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if length <= 1e-12:
        raise ValueError("cannot normalise a zero-length vector")
    return (v[0] / length, v[1] / length, v[2] / length)


def _body_basis(
    *,
    roll_deg: float,
    pitch_deg: float,
    heading_deg: float,
) -> tuple[Vector, Vector, Vector]:
    """Return (optical-right, optical-down, optical-forward) in ENU.

    Optical axes are +x right, +y down, +z forward. Conventions match
    ``DroneTelemetry`` and the native flight model: heading is degrees
    counter-clockwise from +x (east), positive pitch is nose-down/forward
    tilt and positive roll is right-side-down.
    """

    heading = math.radians(heading_deg)
    pitch = math.radians(pitch_deg)
    roll = math.radians(roll_deg)

    forward0: Vector = (
        math.cos(heading),
        math.sin(heading),
        0.0,
    )
    right0: Vector = (
        math.sin(heading),
        -math.cos(heading),
        0.0,
    )
    down0: Vector = (0.0, 0.0, -1.0)

    # pitch about the right axis (positive = nose down)
    forward1 = tuple(
        math.cos(pitch) * forward0[i]
        + math.sin(pitch) * down0[i]
        for i in range(3)
    )
    down1 = tuple(
        -math.sin(pitch) * forward0[i]
        + math.cos(pitch) * down0[i]
        for i in range(3)
    )

    # roll about the forward axis (positive = right side down)
    right2 = tuple(
        math.cos(roll) * right0[i]
        + math.sin(roll) * down1[i]
        for i in range(3)
    )
    down2 = tuple(
        -math.sin(roll) * right0[i]
        + math.cos(roll) * down1[i]
        for i in range(3)
    )

    return right2, down2, forward1


def optical_to_enu(
    ray: Vector,
    *,
    roll_deg: float,
    pitch_deg: float,
    heading_deg: float,
) -> Vector:
    """Rotate an optical-frame ray (+X right, +Y down, +Z forward) to ENU."""

    right, down, forward = _body_basis(
        roll_deg=roll_deg,
        pitch_deg=pitch_deg,
        heading_deg=heading_deg,
    )
    x, y, z = ray
    return _unit(
        (
            x * right[0] + y * down[0] + z * forward[0],
            x * right[1] + y * down[1] + z * forward[1],
            x * right[2] + y * down[2] + z * forward[2],
        )
    )


def enu_to_optical(
    ray: Vector,
    *,
    roll_deg: float,
    pitch_deg: float,
    heading_deg: float,
) -> Vector:
    """Project an ENU direction into the optical frame (+X right, +Y down, +Z forward)."""

    right, down, forward = _body_basis(
        roll_deg=roll_deg,
        pitch_deg=pitch_deg,
        heading_deg=heading_deg,
    )
    direction = _unit(ray)
    return (
        _dot(direction, right),
        _dot(direction, down),
        _dot(direction, forward),
    )


class EdgeTerminalController:
    """50 Hz visual-inertial LOS filter + 3D proportional navigation."""

    def __init__(
        self,
        drone: DroneInterface,
        intrinsics: PinholeIntrinsics,
        *,
        navigation_constant: float = 4.0,
        max_horizontal_speed_mps: float = 25.0,
        max_vertical_speed_mps: float = 8.0,
        los_filter_alpha: float = 0.5,
        period_s: float = 0.02,
    ) -> None:
        if navigation_constant <= 0:
            raise ValueError("navigation_constant must be positive")
        if max_horizontal_speed_mps <= 0:
            raise ValueError(
                "max_horizontal_speed_mps must be positive"
            )
        if max_vertical_speed_mps <= 0:
            raise ValueError("max_vertical_speed_mps must be positive")
        if not 0.0 < los_filter_alpha <= 1.0:
            raise ValueError("los_filter_alpha must be in (0, 1]")
        if period_s <= 0:
            raise ValueError("period_s must be positive")

        self._drone = drone
        self._intrinsics = intrinsics
        self._navigation_constant = navigation_constant
        self._max_horizontal_speed = max_horizontal_speed_mps
        self._max_vertical_speed = max_vertical_speed_mps
        self._los_filter_alpha = los_filter_alpha
        self._period = period_s

        self._cue: TerminalPursuitCue | None = None
        self._last_cue_monotonic = 0.0
        self._state = "IDLE"

        self._los_hat: Vector | None = None
        self._prev_timestamp: float | None = None
        self._v_cmd: Vector = (0.0, 0.0, 0.0)

    # ------------------------------------------------------------------
    # cue / watchdog
    # ------------------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    @property
    def cue(self) -> TerminalPursuitCue | None:
        return self._cue

    def receive_cue(
        self,
        cue: TerminalPursuitCue,
        now_monotonic: float | None = None,
    ) -> None:
        """Accept or refresh a terminal cue from the C2."""

        starting = (
            self._state != "ACTIVE"
            or self._cue is None
            or self._cue.track_id != cue.track_id
        )

        self._cue = cue
        self._last_cue_monotonic = (
            time.monotonic()
            if now_monotonic is None
            else float(now_monotonic)
        )
        self._state = "ACTIVE"

        if starting:
            self._los_hat = None
            self._prev_timestamp = None
            self._v_cmd = (0.0, 0.0, 0.0)

    # common alternative name; refreshing a cue is idempotent
    set_cue = receive_cue

    def revoke_cue(self) -> None:
        """Fail closed: drop the cue and stop emitting setpoints."""

        self._cue = None
        self._state = "IDLE"
        self._los_hat = None
        self._prev_timestamp = None
        self._v_cmd = (0.0, 0.0, 0.0)

    # guard against callers using the longer name
    revoke_terminal_cue = revoke_cue

    def is_cue_valid(self, now_monotonic: float | None = None) -> bool:
        if self._cue is None or self._state != "ACTIVE":
            return False

        now = (
            time.monotonic()
            if now_monotonic is None
            else float(now_monotonic)
        )
        ttl = self._cue.grant_ttl_ms / 1000.0
        return (now - self._last_cue_monotonic) <= ttl

    # ------------------------------------------------------------------
    # 50 Hz detection -> velocity
    # ------------------------------------------------------------------

    async def update(
        self,
        u_px: float,
        v_px: float,
        timestamp_monotonic: float,
        telemetry: DroneTelemetry,
    ) -> Vector | None:
        """Process one camera detection and emit a velocity command.

        Returns the commanded ENU velocity, or ``None`` when the deadman
        has expired, the cue was revoked, or no cue is active.
        """

        now = float(timestamp_monotonic)

        if self._cue is None or self._state != "ACTIVE":
            return None

        if not self.is_cue_valid(now):
            self.revoke_cue()
            return None

        ray = image_point_to_camera_ray(
            u_px, v_px, self._intrinsics
        )
        los = optical_to_enu(
            ray,
            roll_deg=telemetry.roll,
            pitch_deg=telemetry.pitch,
            heading_deg=telemetry.heading,
        )

        if self._prev_timestamp is None or self._los_hat is None:
            dt = self._period
            filtered = los
            omega: Vector = (0.0, 0.0, 0.0)
            self._v_cmd = (
                telemetry.vx,
                telemetry.vy,
                telemetry.vz,
            )
        else:
            dt = now - self._prev_timestamp
            if dt <= 0.0:
                dt = self._period
            dt = min(dt, 0.5)

            alpha = self._los_filter_alpha
            blended = tuple(
                self._los_hat[i]
                + alpha * (los[i] - self._los_hat[i])
                for i in range(3)
            )
            filtered = _unit(blended)
            dlos = tuple(
                (filtered[i] - self._los_hat[i]) / dt
                for i in range(3)
            )
            omega = _cross(filtered, dlos)

        v_c = max(0.0, float(self._cue.closing_speed_mps))
        pn = _cross(omega, filtered)
        accel = tuple(
            self._navigation_constant * v_c * pn[i]
            for i in range(3)
        )

        vx = self._v_cmd[0] + accel[0] * dt
        vy = self._v_cmd[1] + accel[1] * dt
        vz = self._v_cmd[2] + accel[2] * dt

        horizontal = math.sqrt(vx * vx + vy * vy)
        if horizontal > self._max_horizontal_speed:
            scale = self._max_horizontal_speed / horizontal
            vx *= scale
            vy *= scale

        vz = max(
            -self._max_vertical_speed,
            min(self._max_vertical_speed, vz),
        )

        # terrain floor: never let the integrated vertical step go below
        # the cue's minimum altitude
        if telemetry.z + vz * dt < self._cue.min_altitude_enu:
            vz = max(
                0.0,
                (self._cue.min_altitude_enu - telemetry.z) / dt,
            )

        self._los_hat = filtered
        self._prev_timestamp = now
        self._v_cmd = (vx, vy, vz)

        try:
            await self._drone.send_velocity_enu(vx, vy, vz)
        except Exception:  # noqa: BLE001 - a lost command is not a cue
            self.revoke_cue()
            return None

        return (vx, vy, vz)

    # convenience aliases for embedders
    async def process_detection(
        self,
        u_px: float,
        v_px: float,
        timestamp_monotonic: float,
        telemetry: DroneTelemetry,
    ) -> Vector | None:
        return await self.update(
            u_px, v_px, timestamp_monotonic, telemetry
        )

    async def step(
        self,
        u_px: float,
        v_px: float,
        timestamp_monotonic: float,
        telemetry: DroneTelemetry,
    ) -> Vector | None:
        return await self.update(
            u_px, v_px, timestamp_monotonic, telemetry
        )
