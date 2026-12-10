"""Interceptor controller — track, engage, and confirm kill.

Interceptor drones are the fist of Aegis. They:
  1. Receive engagement orders from the task assigner
  2. Compute and fly intercept paths to the target
  3. Track the target with continuous position updates
  4. Execute the assigned countermeasure when in range
  5. Confirm kill and report back
"""

import asyncio
import math

from aegis.core.types import (
    CountermeasureType,
    DroneState,
    EngagementState,
    UnifiedTrack,
)
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.fleet_manager import FleetManager, TaskType


class InterceptorController:
    """Manage interceptor drone engagement behavior."""

    def __init__(
        self,
        fleet: FleetManager,
        engagement_speed_mps: float = 15.0,
        engagement_range_m: float = 50.0,
    ) -> None:
        if engagement_speed_mps <= 0:
            raise ValueError("engagement_speed_mps must be positive")

        if engagement_range_m <= 0:
            raise ValueError("engagement_range_m must be positive")

        self._fleet = fleet
        self._engagement_speed = engagement_speed_mps
        self._engagement_range = engagement_range_m

    @property
    def engagement_range_m(self) -> float:
        """Range at which the interceptor executes its countermeasure."""

        return self._engagement_range

    @property
    def engagement_speed_mps(self) -> float:
        return self._engagement_speed

    async def execute_task(
        self,
        drone_id: str,
        tracks: dict[str, UnifiedTrack],
    ) -> None:
        """Execute the current engagement task."""
        drone = self._fleet.get(drone_id)
        if drone is None:
            return

        task = self._fleet.get_task(drone_id)
        if task is None or task.task_type != TaskType.ENGAGE:
            await self._standby(drone)
            return

        target_id = task.target_id
        if target_id is None:
            self._fleet.clear_task(drone_id)
            return

        track = tracks.get(target_id)
        if track is None:
            # target lost
            self._fleet.clear_task(drone_id)
            return

        # get countermeasure from task
        cm = task.parameters.get("countermeasure", CountermeasureType.RF_JAM)

        # update track engagement state
        track.assigned_interceptor_id = drone_id
        track.engagement_state = EngagementState.IN_PROGRESS

        # fly toward target
        dx = track.x - getattr(drone, "_x", 0)
        dy = track.y - getattr(drone, "_y", 0)
        dz = track.z - getattr(drone, "_z", 0)
        dist = math.sqrt(dx**2 + dy**2 + dz**2)

        engagement_range = self._engagement_range

        if dist < engagement_range:
            # engage!
            await drone.engage_target(target_id, cm)
            # in production: wait for kill confirmation
            track.engagement_state = EngagementState.SUCCESS
            self._fleet.clear_task(drone_id)
        else:
            # intercept
            await drone.track_target(target_id)
            # compute lead intercept
            if dist > 0:
                lead_time = dist / self._engagement_speed
                ip_x = track.x + track.vx * lead_time
                ip_y = track.y + track.vy * lead_time
                ip_z = track.z + track.vz * lead_time
                await drone.goto(
                    ip_x,
                    ip_y,
                    self._above_terrain(ip_x, ip_y, ip_z),
                    speed=self._engagement_speed,
                )

    # set by the runtime when a survey is configured; absent means the
    # ground is unknown and nothing is clamped
    terrain = None
    safety_margin_m = 30.0

    def _above_terrain(self, x: float, y: float, z: float) -> float:
        """Never command a descent into ground the survey can see.

        Outside coverage the height is unknown, so the command stands:
        the terrain mask refuses to invent a hill it did not survey.
        """

        if self.terrain is None:
            return z

        ground = self.terrain.height_at(x, y)

        if ground is None:
            return z

        return max(z, ground + self.safety_margin_m)

    async def _standby(self, drone: DroneInterface) -> None:
        """Keep interceptor airborne and ready."""
        if drone.current_state not in (
            DroneState.PATROL,
            DroneState.TAKEOFF,
            DroneState.TRACKING,
            DroneState.ENGAGING,
        ):
            # loiter at current position
            if hasattr(drone, "_x"):
                await drone.loiter(
                    drone._x, drone._y, 50.0, radius=100.0
                )