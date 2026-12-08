"""Sentinel controller — patrol, investigate, and relay.

Sentinel drones are the eyes of Aegis. They:
  1. Patrol assigned sectors at altitude
  2. Investigate unknown tracks (fly closer, use onboard sensors)
  3. Confirm/deny hostile classification
  4. Relay precise tracking data to the fusion engine
  5. Hand off confirmed hostiles to interceptors

Sentinels DO NOT engage — that's the interceptor's job.
"""

import asyncio
import math

from aegis.core.types import DroneState, IffStatus, UnifiedTrack
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.fleet_manager import FleetManager, TaskType


class SentinelController:
    """Manage sentinel drone patrol and investigation behavior."""

    def __init__(self, fleet: FleetManager) -> None:
        self._fleet = fleet
        self._patrol_sectors: dict[str, tuple[float, float, float]] = {}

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
        """Fly toward an unknown track and investigate."""
        if target_id is None:
            return

        track = tracks.get(target_id)
        if track is None:
            # target gone — clear task
            self._fleet.clear_task(drone.drone_id)
            return

        # fly toward target at a safe standoff distance
        standoff = 100.0  # metres
        dx = track.x - getattr(drone, "_x", 0)
        dy = track.y - getattr(drone, "_y", 0)
        dist = math.sqrt(dx**2 + dy**2)

        if dist < standoff:
            # close enough — confirm classification
            # in production: use onboard sensors for positive ID
            if track.iff_status == IffStatus.UNKNOWN:
                # sentinel confirms hostile based on investigation
                # (production: video/RF confirmation)
                pass  # classification updated by IFF classifier
            # investigation complete
            self._fleet.clear_task(drone.drone_id)
            return

        # fly toward target
        if dist > 0:
            target_x = track.x - (dx / dist) * standoff
            target_y = track.y - (dy / dist) * standoff
            await drone.goto(
                target_x, target_y, track.z + 20, speed=10.0
            )