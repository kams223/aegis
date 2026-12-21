"""Task assigner — match threats to available drones.

Decision logic:
  - UNKNOWN → nearest available sentinel investigates
  - HOSTILE → best interceptor engages (by distance + capability)
  - Higher threat scores preempt lower-priority tasks
"""

import math

from aegis.core.types import (
    Capability,
    CountermeasureType,
    IffStatus,
    UnifiedTrack,
)
from aegis.fleet.authority import AuthorityRegistry
from aegis.fleet.fleet_manager import FleetManager, TaskType


class TaskAssigner:

    def __init__(
        self,
        fleet: FleetManager,
        authority: AuthorityRegistry | None = None,
    ) -> None:
        self._fleet = fleet
        self._authority = authority

    def _commandable(self, candidates: list[str]) -> list[str]:
        """Drop vehicles Aegis is not currently allowed to fly."""

        if self._authority is None:
            return candidates

        return [
            drone_id
            for drone_id in candidates
            if self._authority.is_commandable(drone_id)
        ]

    async def assign(
        self, tracks: list[UnifiedTrack]
    ) -> list[tuple[str, str, TaskType]]:
        assignments: list[tuple[str, str, TaskType]] = []
        sorted_tracks = sorted(
            tracks, key=lambda t: t.threat_score, reverse=True
        )
        for track in sorted_tracks:
            if track.iff_status == IffStatus.HOSTILE:
                r = await self._assign_interceptor(track)
                if r:
                    assignments.append(r)
            elif track.iff_status == IffStatus.UNKNOWN:
                r = await self._assign_sentinel(track)
                if r:
                    assignments.append(r)
        return assignments

    async def _assign_sentinel(self, track):
        available = self._commandable(
            self._fleet.get_available_sentinels()
        )
        if not available:
            return None
        best_id = await self._nearest_drone(available, track)
        if best_id is None:
            return None
        self._fleet.assign_task(
            best_id, TaskType.INVESTIGATE,
            target_id=track.track_id, priority=track.threat_score,
        )
        return (best_id, track.track_id, TaskType.INVESTIGATE)

    async def _assign_interceptor(self, track):
        available = self._commandable(
            self._fleet.get_available_interceptors()
        )
        if not available:
            return None
        best_id = None
        best_score = float("-inf")
        for did in available:
            drone = self._fleet.get(did)
            if drone is None:
                continue
            if not (
                drone.has_capability(Capability.RF_JAMMER)
                or drone.has_capability(Capability.NET_LAUNCHER)
                or drone.has_capability(Capability.KINETIC)
            ):
                continue
            dist = await self._estimate_distance(did, track)
            score = -dist
            if score > best_score:
                best_score = score
                best_id = did
        if best_id is None:
            return None
        cm = self._select_countermeasure(best_id, track)
        self._fleet.assign_task(
            best_id, TaskType.ENGAGE,
            target_id=track.track_id, priority=track.threat_score,
            countermeasure=cm,
        )
        return (best_id, track.track_id, TaskType.ENGAGE)

    async def _nearest_drone(self, drone_ids, track):
        best_id, best_dist = None, float("inf")
        for did in drone_ids:
            dist = await self._estimate_distance(did, track)
            if dist < best_dist:
                best_dist = dist
                best_id = did
        return best_id

    async def _estimate_distance(self, drone_id, track):
        drone = self._fleet.get(drone_id)
        if drone is None:
            return float("inf")

        try:
            telemetry = await drone.get_telemetry()
        except Exception:  # noqa: BLE001 - an unreadable vehicle is unavailable
            return float("inf")

        dx = telemetry.x - track.x
        dy = telemetry.y - track.y
        dz = telemetry.z - track.z
        return (dx**2 + dy**2 + dz**2) ** 0.5

    def _select_countermeasure(self, drone_id, track):
        drone = self._fleet.get(drone_id)
        if drone is None:
            return CountermeasureType.RF_JAM
        speed = (track.vx**2 + track.vy**2 + track.vz**2) ** 0.5
        if speed > 25 and drone.has_capability(Capability.KINETIC):
            return CountermeasureType.KINETIC
        if drone.has_capability(Capability.NET_LAUNCHER):
            return CountermeasureType.NET_CAPTURE
        if drone.has_capability(Capability.RF_JAMMER):
            return CountermeasureType.RF_JAM
        return CountermeasureType.KINETIC
