"""Aegis native drone adapter — Sentinel and Interceptor.

Implements DroneInterface for Aegis's own drone fleet using a
proprietary encrypted control link. In production this talks to
real hardware; the current implementation provides a simulation
backend suitable for testing and development.
"""

import asyncio
import time
import uuid
from collections.abc import Sequence

from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
    DroneState,
    DroneTelemetry,
    SensorInfo,
)
from aegis.fleet.drone_interface import DroneInterface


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
        max_climb_mps: float = 8.0,
        max_descent_mps: float = 6.0,
        wind_mps: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        super().__init__(
            drone_id=drone_id,
            asset_id=asset_id,
            role=role,
            capabilities=capabilities,
        )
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

        # flight envelope: the simulated vehicle now has inertia
        self._max_accel_mps2 = max_accel_mps2
        self._max_climb_mps = max_climb_mps
        self._max_descent_mps = max_descent_mps
        self._wind_mps = wind_mps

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

        # background update task
        self._update_task: asyncio.Task[None] | None = None
# ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        self._connected = True
        self._update_task = asyncio.create_task(self._sim_loop())

    async def disconnect(self) -> None:
        self._connected = False
        if self._update_task is not None:
            self._update_task.cancel()
            try:
                await self._update_task
            except asyncio.CancelledError:
                pass
            self._update_task = None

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
            battery_pct=self._battery_pct,
            gps_fix=self._gps_fix,
        )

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
        self._target_position = (self._x, self._y, altitude_m)
        self._target_speed = 3.0
        self._state = DroneState.TAKEOFF

    async def land(self) -> None:
        self._target_position = (self._x, self._y, 0.0)
        self._target_speed = 2.0
        self._state = DroneState.LANDING

    async def return_to_home(self) -> None:
        self._target_position = self._home
        self._target_speed = 8.0
        self._state = DroneState.RETURNING

    async def goto(self, x: float, y: float, z: float, speed: float) -> None:
        self._target_position = (x, y, z)
        self._target_speed = speed

    async def loiter(
        self, x: float, y: float, z: float, radius: float
    ) -> None:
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
        self._target_id = None
        self._countermeasure = None
        self._vx = 0.0
        self._vy = 0.0
        self._vz = 0.0
        self._state = DroneState.IDLE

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

    async def _sim_loop(self) -> None:
        """Simulate drone flight dynamics while connected."""
        while self._connected:
            self._sim_step(0.1)
            await asyncio.sleep(0.1)

    def _sim_step(self, dt: float) -> None:
        """Update simulated position toward target with bounded dynamics.

        The vehicle accelerates toward a desired velocity instead of
        snapping to it, so commands take time to take effect, climbs and
        descents are rate-limited, and wind (when set) drifts an airborne
        vehicle. Attitude is still not modelled: this is translation.
        """

        import math

        if self._target_position is None:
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

        dvx = desired_x - self._vx
        dvy = desired_y - self._vy
        dvz = desired_z - self._vz
        dv = (dvx * dvx + dvy * dvy + dvz * dvz) ** 0.5
        max_dv = self._max_accel_mps2 * dt

        if dv > max_dv and dv > 0.0:
            scale = max_dv / dv
            dvx *= scale
            dvy *= scale
            dvz *= scale

        self._vx += dvx
        self._vy += dvy
        self._vz += dvz

        wind_x, wind_y, wind_z = (
            self._wind_mps if self._z > 0.2 else (0.0, 0.0, 0.0)
        )

        self._x += (self._vx + wind_x) * dt
        self._y += (self._vy + wind_y) * dt
        self._z += (self._vz + wind_z) * dt
        self._z = max(0.0, self._z)

        if self._z <= 0.0 and self._vz < 0.0:
            self._vz = 0.0

        if abs(self._vx) > 0.01 or abs(self._vy) > 0.01:
            self._heading = math.degrees(
                math.atan2(self._vy, self._vx)
            )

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