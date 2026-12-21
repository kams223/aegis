"""Sentinel controller — patrol, investigate, and relay.

Sentinel drones are the eyes of Aegis. They:
  1. Patrol assigned sectors at altitude
  2. Investigate unknown tracks (fly closer, use onboard sensors)
  3. Confirm/deny hostile classification
  4. Relay precise tracking data to the fusion engine
  5. Hand off confirmed hostiles to interceptors

Sentinels DO NOT engage — that's the interceptor's job.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from typing import Any

from aegis.core.types import (
    DroneState,
    DroneTelemetry,
    IffStatus,
    UnifiedTrack,
)
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.fleet_manager import FleetManager, TaskType

logger = logging.getLogger(__name__)

# The observer returns either a CameraBearing (origin + direction) or a
# three-component ENU direction from the sentinel's current position. A
# bearing is a ray; it never carries range or a track by itself.
OnboardObserver = Callable[
    [str, DroneTelemetry, UnifiedTrack],
    Awaitable[Any],
]

FRIENDLY = (
    IffStatus.FRIENDLY_AEGIS,
    IffStatus.FRIENDLY_REGISTERED,
)

INSPECTION_RANGE_M = 120.0
STANDOFF_M = 100.0
CAMERA_GATE_DEG = 5.0


class SentinelController:
    """Manage sentinel drone patrol and investigation behavior."""

    terrain = None
    safety_margin_m = 30.0

    def __init__(
        self,
        fleet: FleetManager,
        onboard_observer: OnboardObserver | None = None,
    ) -> None:
        self._fleet = fleet
        self._onboard_observer = onboard_observer
        self._patrol_sectors: dict[str, tuple[float, float, float]] = {}

    def set_onboard_observer(
        self, observer: OnboardObserver | None
    ) -> None:
        """Bind (or clear) the camera source used during investigation."""

        self._onboard_observer = observer

    @property
    def onboard_observer(self) -> OnboardObserver | None:
        return self._onboard_observer

    # explicit alias for callers wiring a real gimbal camera
    bind_gimbal_camera = set_onboard_observer

    def define_patrol_sector(
        self,
        sentinel_id: str,
        center_x: float,
        center_y: float,
        altitude: float,
    ) -> None:
        """Assign a patrol sector to a sentinel."""
        self._patrol_sectors[sentinel_id] = (
            center_x,
            center_y,
            altitude,
        )

    async def execute_task(
        self,
        drone_id: str,
        tracks: dict[str, UnifiedTrack],
    ) -> None:
        """Execute the current task for a sentinel drone."""
        drone = self._fleet.get(drone_id)
        if drone is None:
            return

        task = self._fleet.get_task(drone_id)

        if task is None or task.task_type == TaskType.IDLE:
            await self._patrol(drone)
        elif task.task_type == TaskType.PATROL:
            await self._patrol(drone)
        elif task.task_type == TaskType.INVESTIGATE:
            await self._investigate(drone, task.target_id, tracks)

    async def _patrol(self, drone: DroneInterface) -> None:
        """Fly the sentinel to its patrol sector and loiter."""
        sector = self._patrol_sectors.get(drone.drone_id)
        if sector is None:
            return

        cx, cy, alt = sector
        if drone.current_state not in (
            DroneState.PATROL,
            DroneState.TAKEOFF,
        ):
            await drone.goto(cx, cy, alt, speed=8.0)
            await drone.loiter(cx, cy, alt, radius=200.0)

    async def _investigate(
        self,
        drone: DroneInterface,
        target_id: str | None,
        tracks: dict[str, UnifiedTrack],
    ) -> None:
        """Fly toward an unknown track and inspect it with the camera."""
        if target_id is None:
            return

        track = tracks.get(target_id)
        if track is None:
            # target gone — clear task
            self._fleet.clear_task(drone.drone_id)
            return

        try:
            telemetry = await drone.get_telemetry()
        except Exception:  # noqa: BLE001 - unreadable vehicle holds
            return

        dx = track.x - telemetry.x
        dy = track.y - telemetry.y
        dz = track.z - telemetry.z
        horizontal = math.sqrt(dx * dx + dy * dy)
        distance = math.sqrt(
            dx * dx + dy * dy + dz * dz
        )

        # within inspection range: poll the onboard camera observer and
        # associate the resulting bearing against the fused picture
        if (
            self._onboard_observer is not None
            and distance <= INSPECTION_RANGE_M
        ):
            bearing = await self._observe(drone, telemetry, track)

            if bearing is not None:
                match = await self._match_bearing(
                    tracks, bearing, telemetry
                )

                if (
                    match is not None
                    and match.track_id == track.track_id
                ):
                    track.contributing_sensors.add(
                        f"{drone.drone_id}_gimbal"
                    )

                    if track.iff_status not in FRIENDLY:
                        track.iff_status = IffStatus.HOSTILE

                    self._fleet.clear_task(drone.drone_id)
                    return

            # no confirmation yet: hold at the standoff and keep looking
            await self._hold_at_standoff(
                drone, telemetry, track, dx, dy, horizontal
            )
            return

        # without an observer, the old standoff behaviour is kept
        if self._onboard_observer is None and horizontal < STANDOFF_M:
            self._fleet.clear_task(drone.drone_id)
            return

        if horizontal > 0.0:
            target_x = track.x - (dx / horizontal) * STANDOFF_M
            target_y = track.y - (dy / horizontal) * STANDOFF_M
            target_z = self._above_terrain(
                target_x, target_y, track.z + 20.0
            )
            await drone.goto(
                target_x, target_y, target_z, speed=10.0
            )

    async def _hold_at_standoff(
        self,
        drone: DroneInterface,
        telemetry: DroneTelemetry,
        track: UnifiedTrack,
        dx: float,
        dy: float,
        horizontal: float,
    ) -> None:
        if horizontal > 0.0:
            target_x = track.x - (dx / horizontal) * STANDOFF_M
            target_y = track.y - (dy / horizontal) * STANDOFF_M
        else:
            target_x = telemetry.x
            target_y = telemetry.y

        await drone.loiter(
            target_x,
            target_y,
            self._above_terrain(
                target_x, target_y, track.z + 20.0
            ),
            radius=50.0,
        )

    async def _observe(self, drone, telemetry, track):
        assert self._onboard_observer is not None

        try:
            return await self._onboard_observer(
                drone.drone_id, telemetry, track
            )
        except Exception:  # noqa: BLE001 - a camera failure is not a lock
            logger.exception(
                "onboard observer failed for %s", drone.drone_id
            )
            return None

    async def _match_bearing(
        self, tracks, bearing, telemetry: DroneTelemetry
    ):
        from aegis.runtime.bearing import best_bearing_match

        origin = getattr(bearing, "origin", None)
        direction = getattr(bearing, "direction", None)

        if origin is None or direction is None:
            # an observer may return a bare ENU direction; the origin is
            # then the vehicle's own position
            raw = bearing
            if not (
                isinstance(raw, (tuple, list))
                and len(raw) == 3
            ):
                return None

            origin = (
                telemetry.x,
                telemetry.y,
                telemetry.z,
            )
            direction = raw

        return best_bearing_match(
            tuple(origin),
            tuple(direction),
            tracks.values(),
            CAMERA_GATE_DEG,
        )

    def _above_terrain(self, x: float, y: float, z: float) -> float:
        if self.terrain is None:
            return z

        ground = self.terrain.height_at(x, y)

        if ground is None:
            return z

        return max(z, ground + self.safety_margin_m)
