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
    enu_to_optical,
    image_point_to_camera_ray,
    optical_to_enu,
)
from aegis.core.types import DroneTelemetry
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.models import TerminalPursuitCue
from aegis.perception.onboard_camera import PixelDetection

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
        max_visual_dropout_ms: int = 250,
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
        if max_visual_dropout_ms <= 0:
            raise ValueError("max_visual_dropout_ms must be positive")
        if period_s <= 0:
            raise ValueError("period_s must be positive")

        self._drone = drone
        self._intrinsics = intrinsics
        self._navigation_constant = navigation_constant
        self._max_horizontal_speed = max_horizontal_speed_mps
        self._max_vertical_speed = max_vertical_speed_mps
        self._los_filter_alpha = los_filter_alpha
        self._max_visual_dropout_s = (
            float(max_visual_dropout_ms) / 1000.0
        )
        self._period = period_s

        self._cue: TerminalPursuitCue | None = None
        self._last_cue_monotonic = 0.0
        self._state = "IDLE"

        self._los_hat: Vector | None = None
        self._los_rate: Vector = (0.0, 0.0, 0.0)
        self._prev_timestamp: float | None = None
        self._v_cmd: Vector = (0.0, 0.0, 0.0)
        self._latest_detection: PixelDetection | None = None
        self._last_detection_timestamp: float | None = None
        self._last_detection_los: Vector | None = None
        self._visual_lost = False

    # ------------------------------------------------------------------
    # cue / watchdog
    # ------------------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    @property
    def cue(self) -> TerminalPursuitCue | None:
        return self._cue

    @property
    def latest_pixel_detection(self) -> PixelDetection | None:
        """The most recent pixel ingested for the 50 Hz loop, if any."""

        return self._latest_detection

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
            self._los_rate = (0.0, 0.0, 0.0)
            self._prev_timestamp = None
            self._v_cmd = (0.0, 0.0, 0.0)
            self._latest_detection = None
            self._last_detection_timestamp = None
            self._last_detection_los = None
            self._visual_lost = False

    # common alternative name; refreshing a cue is idempotent
    set_cue = receive_cue

    def revoke_cue(self) -> None:
        """Fail closed: drop the cue and stop emitting setpoints."""

        self._cue = None
        self._state = "IDLE"
        self._los_hat = None
        self._los_rate = (0.0, 0.0, 0.0)
        self._prev_timestamp = None
        self._v_cmd = (0.0, 0.0, 0.0)
        self._latest_detection = None
        self._last_detection_timestamp = None
        self._last_detection_los = None
        self._visual_lost = False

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

    def ingest_pixel_detection(self, detection: PixelDetection) -> None:
        """Queue a camera observation for the next 50 Hz tick.

        Detections may arrive at 15-20 Hz (or irregularly) while the flight
        loop runs at 50 Hz; older, out-of-order observations are ignored.
        """

        if detection is None:
            return

        if (
            self._latest_detection is not None
            and detection.timestamp_monotonic
            < self._latest_detection.timestamp_monotonic
        ):
            return

        self._latest_detection = detection

    @staticmethod
    def _extrapolate_los(
        los: Vector, omega: Vector, dt: float
    ) -> Vector:
        if dt <= 0.0:
            return los

        drift = _cross(omega, los)
        return _unit(
            (
                los[0] + drift[0] * dt,
                los[1] + drift[1] * dt,
                los[2] + drift[2] * dt,
            )
        )

    def _pixel_los(
        self, detection: PixelDetection, telemetry: DroneTelemetry
    ) -> Vector:
        ray = image_point_to_camera_ray(
            detection.u_px, detection.v_px, self._intrinsics
        )
        return optical_to_enu(
            ray,
            roll_deg=telemetry.roll,
            pitch_deg=telemetry.pitch,
            heading_deg=telemetry.heading,
        )

    async def update(
        self,
        u_px: float,
        v_px: float,
        timestamp_monotonic: float,
        telemetry: DroneTelemetry,
    ) -> Vector | None:
        """Compatibility path: ingest one pixel and run a 50 Hz tick."""

        detection = PixelDetection(
            u_px=float(u_px),
            v_px=float(v_px),
            width_px=0.0,
            height_px=0.0,
            confidence=1.0,
            label="camera",
            timestamp_monotonic=float(timestamp_monotonic),
            timestamp_utc=time.time(),
        )
        self.ingest_pixel_detection(detection)
        return await self.tick(
            telemetry, now_monotonic=float(timestamp_monotonic)
        )

    async def tick(
        self,
        telemetry: DroneTelemetry,
        now_monotonic: float | None = None,
    ) -> Vector | None:
        """Run one 50 Hz PN step against the latest visual observation.

        A fresh observation updates the LOS filter and angular-rate
        estimate. Between observations the filter predicts LOS along the
        estimated angular rate, so 15-20 Hz camera detections still drive
        a 50 Hz control loop. If no observation has arrived within
        ``max_visual_dropout_ms``, lateral PN acceleration is zeroed and
        the last bounded velocity is held until re-acquisition or deadman
        expiry.
        """

        now = (
            time.monotonic()
            if now_monotonic is None
            else float(now_monotonic)
        )

        if self._cue is None or self._state != "ACTIVE":
            return None

        if not self.is_cue_valid(now):
            self.revoke_cue()
            return None

        if self._prev_timestamp is None:
            dt = self._period
        else:
            dt = now - self._prev_timestamp
            if dt <= 0.0:
                dt = self._period

        dt = min(dt, 0.5)

        detection = self._latest_detection
        visual_age = (
            None
            if detection is None
            else now - detection.timestamp_monotonic
        )
        fresh = (
            detection is not None
            and visual_age is not None
            and visual_age <= self._max_visual_dropout_s
        )

        los: Vector | None = self._los_hat
        omega: Vector = (0.0, 0.0, 0.0)
        use_pn = False

        if not fresh:
            self._visual_lost = True
        else:
            los_meas = self._pixel_los(detection, telemetry)
            new_detection = (
                self._last_detection_timestamp is None
                or detection.timestamp_monotonic
                > self._last_detection_timestamp
            )

            if self._los_hat is None:
                self._los_hat = los_meas
                self._los_rate = (0.0, 0.0, 0.0)
                self._last_detection_los = los_meas
                self._last_detection_timestamp = (
                    detection.timestamp_monotonic
                )
                self._v_cmd = (
                    telemetry.vx,
                    telemetry.vy,
                    telemetry.vz,
                )
                self._visual_lost = False
                los = los_meas

            elif self._visual_lost and new_detection:
                # Re-acquisition after a real dropout: restart the filter
                # rather than extrapolating over the gap. The bounded
                # coasting velocity stays in effect for this tick.
                self._los_hat = los_meas
                self._los_rate = (0.0, 0.0, 0.0)
                self._last_detection_los = los_meas
                self._last_detection_timestamp = (
                    detection.timestamp_monotonic
                )
                self._visual_lost = False
                los = los_meas

            elif new_detection:
                previous_los = (
                    self._last_detection_los or self._los_hat
                )
                last_timestamp = (
                    self._last_detection_timestamp
                    or detection.timestamp_monotonic
                )
                dt_meas = (
                    detection.timestamp_monotonic - last_timestamp
                )
                if dt_meas <= 0.0:
                    dt_meas = self._period
                dt_meas = min(dt_meas, 0.5)

                predicted = self._extrapolate_los(
                    previous_los, self._los_rate, dt_meas
                )
                alpha = self._los_filter_alpha
                self._los_hat = _unit(
                    tuple(
                        predicted[i]
                        + alpha * (los_meas[i] - predicted[i])
                        for i in range(3)
                    )
                )
                delta = tuple(
                    (los_meas[i] - predicted[i]) / dt_meas
                    for i in range(3)
                )
                self._los_rate = _cross(predicted, delta)
                self._last_detection_los = los_meas
                self._last_detection_timestamp = (
                    detection.timestamp_monotonic
                )
                self._visual_lost = False

                age_at_tick = now - detection.timestamp_monotonic
                if age_at_tick > 0.0:
                    self._los_hat = self._extrapolate_los(
                        self._los_hat,
                        self._los_rate,
                        min(age_at_tick, dt),
                    )

                los = self._los_hat
                omega = self._los_rate

            else:
                # The last pixel is still within the dropout window but
                # no new observation arrived this tick. Extrapolate LOS
                # using the last reliable angular-rate estimate.
                self._los_hat = self._extrapolate_los(
                    self._los_hat, self._los_rate, dt
                )
                los = self._los_hat
                omega = self._los_rate

            use_pn = los is not None

        if use_pn and los is not None:
            v_c = max(0.0, float(self._cue.closing_speed_mps))
            pn = _cross(omega, los)
            accel = tuple(
                self._navigation_constant * v_c * pn[i]
                for i in range(3)
            )
        else:
            accel = (0.0, 0.0, 0.0)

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
        # the cue's minimum altitude, but never exceed the declared
        # vertical speed limit to enforce it either.  A vehicle far below
        # the floor climbs at the bounded maximum instead of receiving a
        # teleport-sized vertical command.
        if telemetry.z + vz * dt < self._cue.min_altitude_enu:
            vz = min(
                self._max_vertical_speed,
                max(
                    0.0,
                    (self._cue.min_altitude_enu - telemetry.z) / dt,
                ),
            )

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
