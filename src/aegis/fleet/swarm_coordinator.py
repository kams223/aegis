"""Swarm coordinator — multi-drone coordination and deconfliction.

Handles scenarios requiring multiple drones:
  - Swarm threats → multiple interceptors
  - Formation flying
  - Collision avoidance between friendly drones
  - Fallback assignment when primary interceptor fails
"""

import math

from aegis.core.types import UnifiedTrack
from aegis.fleet.fleet_manager import FleetManager, TaskType


class SwarmCoordinator:
    """Coordinate multiple drones for swarm operations."""

    def __init__(self, fleet: FleetManager) -> None:
        self._fleet = fleet

    # ------------------------------------------------------------------
    # deconfliction
    # ------------------------------------------------------------------

    def check_conflicts(self) -> list[tuple[str, str]]:
        """Check for potential collisions between friendly drones.

        Returns list of (drone_a, drone_b) pairs at risk.
        """
        conflicts: list[tuple[str, str]] = []
        drones = list(self._fleet.all_drones.items())

        min_separation = 20.0  # metres

        for i in range(len(drones)):
            for j in range(i + 1, len(drones)):
                did_a, drone_a = drones[i]
                did_b, drone_b = drones[j]

                if not (
                    hasattr(drone_a, "_x")
                    and hasattr(drone_b, "_x")
                ):
                    continue

                dx = drone_a._x - drone_b._x
                dy = drone_a._y - drone_b._y
                dz = drone_a._z - drone_b._z
                dist = math.sqrt(dx**2 + dy**2 + dz**2)

                if dist < min_separation:
                    conflicts.append((did_a, did_b))

        return conflicts

    # ------------------------------------------------------------------
    # formation
    # ------------------------------------------------------------------

    def compute_formation_positions(
        self,
        leader_id: str,
        follower_ids: list[str],
        formation: str = "line",
        spacing_m: float = 50.0,
    ) -> dict[str, tuple[float, float, float]]:
        """Compute formation positions for followers relative to leader.

        Returns dict of drone_id → (x, y, z) ENU offsets.
        """
        leader = self._fleet.get(leader_id)
        positions: dict[str, tuple[float, float, float]] = {}

        if leader is None or not hasattr(leader, "_x"):
            return positions

        lx, ly, lz = leader._x, leader._y, leader._z

        for idx, fid in enumerate(follower_ids):
            if formation == "line":
                offset = (idx + 1) * spacing_m
                positions[fid] = (
                    lx - offset,
                    ly,
                    lz,
                )
            elif formation == "vee":
                side = 1 if idx % 2 == 0 else -1
                row = (idx // 2) + 1
                positions[fid] = (
                    lx - row * spacing_m,
                    ly + side * row * spacing_m * 0.7,
                    lz,
                )
            elif formation == "stack":
                positions[fid] = (
                    lx,
                    ly,
                    lz + (idx + 1) * spacing_m,
                )

        return positions

    # ------------------------------------------------------------------
    # swarm threat response
    # ------------------------------------------------------------------

    def assign_swarm_response(
        self,
        threat_tracks: list[UnifiedTrack],
    ) -> list[tuple[str, str]]:
        """Assign multiple interceptors to a swarm of threats.

        Returns list of (interceptor_id, track_id) pairs.
        """
        available = self._fleet.get_available_interceptors()
        assignments: list[tuple[str, str]] = []

        # match closest interceptor to each threat
        used: set[str] = set()
        for track in sorted(
            threat_tracks, key=lambda t: t.threat_score, reverse=True
        ):
            best_id: str | None = None
            best_dist = float("inf")
            for iid in available:
                if iid in used:
                    continue
                dist = self._distance(iid, track)
                if dist < best_dist:
                    best_dist = dist
                    best_id = iid

            if best_id is not None:
                assignments.append((best_id, track.track_id))
                used.add(best_id)

        return assignments

    def _distance(
        self, drone_id: str, track: UnifiedTrack
    ) -> float:
        drone = self._fleet.get(drone_id)
        if drone is None or not hasattr(drone, "_x"):
            return float("inf")
        dx = drone._x - track.x
        dy = drone._y - track.y
        dz = drone._z - track.z
        return math.sqrt(dx**2 + dy**2 + dz**2)