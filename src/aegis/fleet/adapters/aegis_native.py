"""Aegis native drone adapter — Sentinel and Interceptor.

Implements DroneInterface for Aegis's own drone fleet using a
proprietary encrypted control link. In production this talks to
real hardware; the current implementation provides a simulation
backend suitable for testing and development.
"""

import asyncio
import math
import time
import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from aegis.core.pinhole import (
    DEFAULT_ONBOARD_INTRINSICS,
    PinholeIntrinsics,
)
from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
    DroneState,
    DroneTelemetry,
    SensorInfo,
)
from aegis.edge.terminal_guidance import (
    EdgeTerminalController,
    enu_to_optical,
)
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.models import TerminalPursuitCue


# ---------------------------------------------------------------------------
# Simulation helpers
# ---------------------------------------------------------------------------


def _sim_telemetry(
    drone_id: str,
    x: float,
    y: float,
    z: float,
    vx: float,
    vy: float,
    vz: float,
    state: DroneState,
    heading: float = 0.0,
    roll: float = 0.0,
    pitch: float = 0.0,
    battery_pct: float = 85.0,
    gps_fix: int = 3,
) -> DroneTelemetry:
    return DroneTelemetry(
        drone_id=drone_id,
        timestamp_utc=time.time(),
        x=x,
        y=y,
        z=z,
        vx=vx,
        vy=vy,
        vz=vz,
        heading=heading,
        roll=roll,
        pitch=pitch,
        state=state,
        battery_pct=battery_pct,
        gps_fix=gps_fix,
        is_armed=True,
        is_airborne=z > 2.0,
    )


# ---------------------------------------------------------------------------
# AegisNativeDrone
# ---------------------------------------------------------------------------


class AegisNativeDrone(DroneInterface):
    """Aegis proprietary drone — Sentinel or Interceptor.

    In simulation mode this drone accepts commands and produces
    plausible telemetry without requiring real hardware.
    """

    def __init__(
        self,
        drone_id: str,
        asset_id: str,
        role: DroneRole,
        capabilities: Capability = Capability.NONE,
        home_x: float = 0.0,
        home_y: float = 0.0,
        home_z: float = 0.0,
        max_accel_mps2: float = 15.0,
        max_speed_mps: float = 25.0,
        climb_rate_mps: float | None = None,
        max_climb_mps: float = 8.0,
        max_descent_mps: float = 6.0,
        nav_gain: float = 4.0,
        wind_mps: tuple[float, float, float] = (0.0, 0.0, 0.0),
        motor_time_constant_s: float = 0.2,
        drag_coefficient: float = 0.002,
        max_tilt_deg: float = 35.0,
        attitude_time_constant_s: float = 0.15,
        max_yaw_rate_dps: float = 120.0,
        max_yaw_accel_dps2: float = 360.0,
        yaw_time_constant_s: float = 0.2,
        camera_intrinsics: PinholeIntrinsics | None = None,
    ) -> None:
        super().__init__(
            drone_id=drone_id,
            asset_id=asset_id,
            role=role,
            capabilities=capabilities,
        )
        if climb_rate_mps is not None:
            max_climb_mps = climb_rate_mps

        self._home = (home_x, home_y, home_z)
        self._connected = False
        self._state = DroneState.IDLE
        self._armed = False

        # simulated position / velocity
        self._x = home_x
        self._y = home_y
        self._z = home_z
        self._vx = 0.0
        self._vy = 0.0
        self._vz = 0.0
        self._heading = 0.0
        self._roll_deg = 0.0
        self._pitch_deg = 0.0
        self._yaw_rate_dps = 0.0

        # flight envelope: the simulated vehicle now has inertia
        self._max_accel_mps2 = max_accel_mps2
        self._max_speed_mps = max_speed_mps
        self._max_climb_mps = max_climb_mps
        self._nav_gain = nav_gain
        self._max_descent_mps = max_descent_mps
        self._wind_mps = wind_mps
        self._motor_time_constant_s = max(
            motor_time_constant_s, 1e-3
        )
        self._drag_coefficient = max(drag_coefficient, 0.0)
        self._max_tilt_deg = max_tilt_deg
        self._attitude_time_constant_s = max(
            attitude_time_constant_s, 1e-3
        )
        self._max_yaw_rate_dps = max_yaw_rate_dps
        self._max_yaw_accel_dps2 = max_yaw_accel_dps2
        self._yaw_time_constant_s = max(
            yaw_time_constant_s, 1e-3
        )

        # simulated health, adjustable for fault injection
        self._battery_pct = 85.0
        self._gps_fix = 3

        # waypoint tracking
        self._target_position: tuple[float, float, float] | None = None
        self._target_speed: float = 5.0
        self._loiter_radius: float = 0.0

        # engagement
        self._target_id: str | None = None
        self._countermeasure: CountermeasureType | None = None
        self._terminal_cue: TerminalPursuitCue | None = None
        self._velocity_override: tuple[float, float, float] | None = None
        self._camera_intrinsics = (
            camera_intrinsics or DEFAULT_ONBOARD_INTRINSICS
        )
        self._edge_controller: EdgeTerminalController | None = None
        self._onboard_camera: Any = None
        self._last_camera_detection_key: tuple[Any, ...] | None = None
        self._last_camera_detection_sim_time = 0.0
        self._sim_clock_s = 0.0

        # background update task
        self._update_task: asyncio.Task[None] | None = None
        self._manual_stepping = False
# ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        self._connected = True
        if not self._manual_stepping and self._update_task is None:
            self._update_task = asyncio.create_task(self._sim_loop())

    async def disconnect(self) -> None:
        self._connected = False
        await self._stop_update_task()

    async def _stop_update_task(self) -> None:
        task = self._update_task
        self._update_task = None

        if task is None:
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def suspend_simulation(self) -> None:
        """Stop the automatic 50 Hz loop for caller-driven stepping."""

        self._manual_stepping = True
        await self._stop_update_task()

    async def resume_simulation(self) -> None:
        """Restore the standalone wall-clock 50 Hz fallback."""

        self._manual_stepping = False
        if self._connected and self._update_task is None:
            self._update_task = asyncio.create_task(self._sim_loop())

    # ------------------------------------------------------------------
    # telemetry
    # ------------------------------------------------------------------

    async def get_telemetry(self) -> DroneTelemetry:
        return _sim_telemetry(
            drone_id=self._drone_id,
            x=self._x,
            y=self._y,
            z=self._z,
            vx=self._vx,
            vy=self._vy,
            vz=self._vz,
            state=self._state,
            heading=self._heading,
            roll=self._roll_deg,
            pitch=self._pitch_deg,
            battery_pct=self._battery_pct,
            gps_fix=self._gps_fix,
        )

    @property
    def max_speed_mps(self) -> float:
        return self._max_speed_mps

    @property
    def nav_gain(self) -> float:
        return self._nav_gain

    @property
    def climb_rate_mps(self) -> float:
        return self._max_climb_mps

    @property
    def battery_pct(self) -> float:
        """Simulated battery level, settable for fault injection."""

        return self._battery_pct

    @battery_pct.setter
    def battery_pct(self, value: float) -> None:
        self._battery_pct = max(0.0, min(100.0, value))

    @property
    def gps_fix(self) -> int:
        """Simulated GPS fix type, settable for fault injection."""

        return self._gps_fix

    @gps_fix.setter
    def gps_fix(self, value: int) -> None:
        self._gps_fix = int(value)

    async def get_onboard_sensors(self) -> list[SensorInfo]:
        sensor_list: list[SensorInfo] = []
        if self.has_capability(Capability.EO_CAMERA) or self.has_capability(
            Capability.IR_CAMERA
        ):
            sensor_list.append(
                SensorInfo(
                    sensor_id=f"{self._drone_id}_gimbal",
                    sensor_type="camera",
                    mount=self._drone_id,
                    position=(self._x, self._y, self._z),
                    update_rate_hz=30.0,
                )
            )
        if self.has_capability(Capability.RADAR):
            sensor_list.append(
                SensorInfo(
                    sensor_id=f"{self._drone_id}_radar",
                    sensor_type="radar",
                    mount=self._drone_id,
                    position=(self._x, self._y, self._z),
                    update_rate_hz=10.0,
                )
            )
        if self.has_capability(Capability.RF_DETECTOR):
            sensor_list.append(
                SensorInfo(
                    sensor_id=f"{self._drone_id}_rf",
                    sensor_type="rf",
                    mount=self._drone_id,
                    position=(self._x, self._y, self._z),
                    update_rate_hz=5.0,
                )
            )
# ------------------------------------------------------------------
    # basic commands
    # ------------------------------------------------------------------

    async def arm(self) -> None:
        self._armed = True
        self._state = DroneState.ARMING

    async def disarm(self) -> None:
        self._armed = False
        self._state = DroneState.DISARMED

    async def takeoff(self, altitude_m: float) -> None:
        if not self._armed:
            raise RuntimeError("Drone must be armed before takeoff")
        self._velocity_override = None
        self._target_position = (self._x, self._y, altitude_m)
        self._target_speed = 3.0
        self._state = DroneState.TAKEOFF

    async def land(self) -> None:
        self._velocity_override = None
        self._target_position = (self._x, self._y, 0.0)
        self._target_speed = 2.0
        self._state = DroneState.LANDING

    async def return_to_home(self) -> None:
        self._velocity_override = None
        self._target_position = self._home
        self._target_speed = 8.0
        self._state = DroneState.RETURNING

    async def goto(self, x: float, y: float, z: float, speed: float) -> None:
        self._velocity_override = None
        self._target_position = (x, y, z)
        self._target_speed = speed

    async def loiter(
        self, x: float, y: float, z: float, radius: float
    ) -> None:
        self._velocity_override = None
        self._target_position = (x, y, z)
        self._target_speed = 5.0
        self._loiter_radius = radius
        self._state = DroneState.PATROL

    # ------------------------------------------------------------------
    # tactical commands
    # ------------------------------------------------------------------

    async def track_target(self, target_id: str) -> None:
        self._target_id = target_id
        self._state = DroneState.TRACKING

    async def engage_target(
        self, target_id: str, countermeasure: CountermeasureType
    ) -> None:
        if not self.has_capability(
            self._countermeasure_to_cap(countermeasure)
        ):
            raise RuntimeError(
                f"Drone {self._drone_id} does not have "
                f"{countermeasure.value} capability"
            )
        self._target_id = target_id
        self._countermeasure = countermeasure
        self._state = DroneState.ENGAGING

    async def abort(self) -> None:
        self._target_position = None
        self._velocity_override = None
        self._target_id = None
        self._countermeasure = None
        self._vx = 0.0
        self._vy = 0.0
        self._vz = 0.0
        self._state = DroneState.IDLE

    async def send_velocity_enu(
        self,
        vx: float,
        vy: float,
        vz: float,
        yaw_deg: float | None = None,
    ) -> None:
        """Fly the simulated vehicle at an ENU velocity."""

        self._velocity_override = (
            float(vx),
            float(vy),
            float(vz),
        )
        self._target_position = None

        if yaw_deg is not None:
            self._heading = float(yaw_deg) % 360.0

    async def send_terminal_cue(
        self, cue: TerminalPursuitCue
    ) -> None:
        if (
            self._terminal_cue is None
            or self._terminal_cue.track_id != cue.track_id
        ):
            self._last_camera_detection_key = None
            self._last_camera_detection_sim_time = self._sim_clock_s

        cue = replace(
            cue, timestamp_monotonic=self._sim_clock_s
        )
        self._terminal_cue = cue
        self._target_id = cue.track_id
        self._target_position = None

        if self._edge_controller is None:
            self._edge_controller = EdgeTerminalController(
                self,
                self._camera_intrinsics,
                navigation_constant=self._nav_gain,
                max_horizontal_speed_mps=self._max_speed_mps,
                max_vertical_speed_mps=self._max_climb_mps,
            )

        self._edge_controller.receive_cue(
            cue, now_monotonic=self._sim_clock_s
        )

    async def revoke_terminal_cue(self) -> None:
        self._terminal_cue = None
        self._velocity_override = None
        self._last_camera_detection_key = None
        self._last_camera_detection_sim_time = self._sim_clock_s

        if self._edge_controller is not None:
            self._edge_controller.revoke_cue()

    @property
    def terminal_cue(self) -> TerminalPursuitCue | None:
        return self._terminal_cue

    @property
    def sim_clock_s(self) -> float:
        return self._sim_clock_s

    @property
    def flight_mode(self) -> str:
        """Expose the mode an operator should see for the native sim."""

        if (
            self._terminal_cue is not None
            or self._velocity_override is not None
        ):
            return "OFFBOARD"
        return "AUTO.LOITER"

    @property
    def pilot_override_latched(self) -> bool:
        """Native simulation has no physical pilot override."""

        return False

    @property
    def edge_controller(self) -> EdgeTerminalController | None:
        return self._edge_controller

    @property
    def onboard_camera(self) -> Any:
        return self._onboard_camera

    def bind_onboard_camera(self, pipeline: Any) -> None:
        """Bind a live OnboardCameraPipeline to the 50 Hz edge loop."""

        self._onboard_camera = pipeline

        intrinsics = getattr(pipeline, "intrinsics", None)
        if intrinsics is not None:
            self._camera_intrinsics = intrinsics

    # ------------------------------------------------------------------
    # formation
    # ------------------------------------------------------------------

    async def set_formation(
        self,
        formation: str,
        position_index: int,
        leader_id: str | None = None,
    ) -> None:
        pass  # full implementation in swarm coordinator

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
    # simulation helpers
    # ------------------------------------------------------------------

    async def step_simulation(
        self, dt: float, substeps: int = 5
    ) -> None:
        """Advance flight dynamics and terminal guidance deterministically.

        The wall-clock loop advances one 0.02 s step per wake-up, which
        makes physics lag behind a slow event loop.  A simulation runner
        instead calls this method once per fused cycle and gets an exact
        number of substeps regardless of timer jitter.  Manual stepping
        takes ownership away from the automatic loop.
        """

        dt = float(dt)
        if not math.isfinite(dt) or dt < 0.0:
            raise ValueError("dt must be finite and non-negative")
        if float(substeps) != int(substeps) or int(substeps) < 1:
            raise ValueError("substeps must be a positive integer")

        substep_count = int(substeps)

        if self._update_task is not None:
            await self.suspend_simulation()

        if dt == 0.0:
            return

        await self._advance_simulation(dt, substep_count)

    async def _advance_simulation(
        self, dt: float, substeps: int
    ) -> None:
        step_dt = dt / substeps

        for _ in range(substeps):
            self._sim_clock_s += step_dt
            await self._edge_step(step_dt)
            self._sim_step(step_dt)

    async def _sim_loop(self) -> None:
        """Simulate flight dynamics and the onboard terminal loop at 50 Hz."""
        while self._connected:
            await self._advance_simulation(0.02, 1)
            await asyncio.sleep(0.02)

    async def _edge_step(self, dt: float) -> None:
        """Run one 50 Hz edge terminal-guidance update from a camera pixel."""

        if self._terminal_cue is None or self._edge_controller is None:
            return

        now = self._sim_clock_s

        if not self._edge_controller.is_cue_valid(now):
            self._terminal_cue = None
            self._velocity_override = None
            self._edge_controller.revoke_cue()
            return

        if self._onboard_camera is not None:
            telemetry = await self.get_telemetry()

            detection = self._onboard_camera.latest_detection()
            if detection is not None:
                detection_key = (
                    detection.timestamp_monotonic,
                    detection.timestamp_utc,
                    detection.u_px,
                    detection.v_px,
                    detection.label,
                )
                if detection_key != self._last_camera_detection_key:
                    self._last_camera_detection_key = detection_key
                    self._last_camera_detection_sim_time = (
                        self._sim_clock_s
                    )
                detection = replace(
                    detection,
                    timestamp_monotonic=(
                        self._last_camera_detection_sim_time
                    ),
                )
                self._edge_controller.ingest_pixel_detection(detection)

            await self._edge_controller.tick(
                telemetry, now_monotonic=now
            )
        else:
            pixel = self._target_pixel()

            if pixel is None:
                # no camera observation: do not keep flying a stale velocity
                self._velocity_override = None
                return

            telemetry = await self.get_telemetry()

            await self._edge_controller.update(
                pixel[0], pixel[1], now, telemetry
            )

        if self._edge_controller.state != "ACTIVE":
            self._terminal_cue = None
            self._velocity_override = None

    def _target_pixel(self) -> tuple[float, float] | None:
        """Project the cued target into the forward onboard camera."""

        if self._terminal_cue is None:
            return None

        tx, ty, tz = self._terminal_cue.target_enu_pos
        dx = tx - self._x
        dy = ty - self._y
        dz = tz - self._z
        distance = math.sqrt(dx * dx + dy * dy + dz * dz)

        if distance <= 1e-6:
            return None

        optical = enu_to_optical(
            (dx / distance, dy / distance, dz / distance),
            roll_deg=self._roll_deg,
            pitch_deg=self._pitch_deg,
            heading_deg=self._heading,
        )

        if optical[2] <= 1e-3:
            return None

        intrinsics = self._camera_intrinsics
        return (
            intrinsics.fx * optical[0] / optical[2]
            + intrinsics.cx,
            intrinsics.fy * optical[1] / optical[2]
            + intrinsics.cy,
        )

    def _sim_step(self, dt: float) -> None:
        """Advance the simulated vehicle by one step.

        The vehicle has a first-order motor response with bounded thrust
        acceleration, quadratic drag, yaw-rate and yaw-acceleration
        limits, and attitude that tilts toward the horizontal
        acceleration it is generating. Attitude does not feed back into
        thrust direction: the guidance law commands world-frame velocity.
        """

        import math

        gravity = 9.80665

        if self._velocity_override is not None:
            desired_x, desired_y, desired_z = self._velocity_override
        elif self._target_position is None:
            desired_x = desired_y = desired_z = 0.0
        else:
            tx, ty, tz = self._target_position
            dx = tx - self._x
            dy = ty - self._y
            dz = tz - self._z
            dist = (dx * dx + dy * dy + dz * dz) ** 0.5

            if dist < 0.25:
                desired_x = desired_y = desired_z = 0.0

                if (
                    self._vx * self._vx
                    + self._vy * self._vy
                    + self._vz * self._vz
                ) < 0.25:
                    # arrived and stopped: hold station
                    self._target_position = None
            else:
                # do not command a speed that cannot be braked away
                # before the waypoint
                braking = (
                    2.0 * self._max_accel_mps2 * dist
                ) ** 0.5
                speed = min(
                    self._target_speed,
                    braking,
                    dist / dt if dt > 0 else self._target_speed,
                )
                ux, uy, uz = dx / dist, dy / dist, dz / dist
                vz = uz * speed
                vz = max(
                    -self._max_descent_mps,
                    min(self._max_climb_mps, vz),
                )
                desired_x = ux * speed
                desired_y = uy * speed
                desired_z = vz

        # motor: thrust ramps with the velocity error (first-order lag)
        # and saturates at the airframe's acceleration limit
        ax = (desired_x - self._vx) / self._motor_time_constant_s
        ay = (desired_y - self._vy) / self._motor_time_constant_s
        az = (desired_z - self._vz) / self._motor_time_constant_s
        accel = (ax * ax + ay * ay + az * az) ** 0.5

        if accel > self._max_accel_mps2 and accel > 0.0:
            scale = self._max_accel_mps2 / accel
            ax *= scale
            ay *= scale
            az *= scale

        # attitude targets follow the horizontal thrust acceleration;
        # positive pitch is forward acceleration, positive roll is right
        heading_rad = math.radians(self._heading)
        forward = (
            ax * math.cos(heading_rad)
            + ay * math.sin(heading_rad)
        )
        right = (
            ax * math.sin(heading_rad)
            - ay * math.cos(heading_rad)
        )
        pitch_target = math.degrees(
            math.atan2(forward, gravity)
        )
        roll_target = math.degrees(math.atan2(right, gravity))
        tilt = math.hypot(pitch_target, roll_target)

        if tilt > self._max_tilt_deg and tilt > 0.0:
            scale = self._max_tilt_deg / tilt
            pitch_target *= scale
            roll_target *= scale

        blend = min(
            1.0, dt / self._attitude_time_constant_s
        )
        self._pitch_deg += (
            pitch_target - self._pitch_deg
        ) * blend
        self._roll_deg += (
            roll_target - self._roll_deg
        ) * blend

        # drag: quadratic, opposing motion through the air
        speed_now = (
            self._vx * self._vx
            + self._vy * self._vy
            + self._vz * self._vz
        ) ** 0.5
        drag = self._drag_coefficient * speed_now

        self._vx += (ax - drag * self._vx) * dt
        self._vy += (ay - drag * self._vy) * dt
        self._vz += (az - drag * self._vz) * dt

        # turn dynamics: the heading follows the flight path with
        # bounded yaw rate and yaw acceleration
        horizontal_speed = (
            self._vx * self._vx + self._vy * self._vy
        ) ** 0.5

        if horizontal_speed > 0.3:
            desired_heading = math.degrees(
                math.atan2(self._vy, self._vx)
            )
            error = (
                desired_heading - self._heading + 180.0
            ) % 360.0 - 180.0
            rate_target = max(
                -self._max_yaw_rate_dps,
                min(
                    self._max_yaw_rate_dps,
                    error / self._yaw_time_constant_s,
                ),
            )
            delta_rate = rate_target - self._yaw_rate_dps
            max_delta = self._max_yaw_accel_dps2 * dt

            if abs(delta_rate) > max_delta:
                delta_rate = math.copysign(
                    max_delta, delta_rate
                )

            self._yaw_rate_dps += delta_rate
            self._heading = (
                self._heading + self._yaw_rate_dps * dt
            ) % 360.0

        wind_x, wind_y, wind_z = (
            self._wind_mps if self._z > 0.2 else (0.0, 0.0, 0.0)
        )

        self._x += (self._vx + wind_x) * dt
        self._y += (self._vy + wind_y) * dt
        self._z += (self._vz + wind_z) * dt
        self._z = max(0.0, self._z)

        if self._z <= 0.0 and self._vz < 0.0:
            self._vz = 0.0

        if self._state == DroneState.TAKEOFF and self._z > 1.5:
            self._state = DroneState.PATROL
        elif self._state == DroneState.LANDING and self._z < 0.5:
            self._state = DroneState.DISARMED
            self._armed = False
            self._z = 0.0

    @staticmethod
    def _countermeasure_to_cap(cm: CountermeasureType) -> Capability:
        mapping = {
            CountermeasureType.RF_JAM: Capability.RF_JAMMER,
            CountermeasureType.NET_CAPTURE: Capability.NET_LAUNCHER,
            CountermeasureType.KINETIC: Capability.KINETIC,
        }
        return mapping.get(cm, Capability.NONE)