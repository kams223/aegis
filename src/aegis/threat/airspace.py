"""Airspace monitor — geofence violation and zone management.

Tracks whether airborne objects violate no-fly zones, restricted areas,
altitude limits, or other airspace constraints. Each zone is defined
as a polygon with min/max altitude bounds.
"""

import math
from dataclasses import dataclass, field
from enum import Enum

from aegis.core.types import UnifiedTrack


class ZoneType(Enum):
    NO_FLY = "no_fly"
    RESTRICTED = "restricted"
    ENGAGEMENT = "engagement"
    CIVILIAN_CORRIDOR = "civilian_corridor"
    # The volume a friendly vehicle is authorised to fly in. It is not an
    # airspace violation and contributes no threat; it belongs to the
    # failsafe, not to the threat scorer.
    OPERATING = "operating"


@dataclass
class AirspaceZone:
    """A polygonal airspace zone with altitude bounds."""

    name: str
    zone_type: ZoneType
    vertices: list[tuple[float, float]]  # (x, y) ENU polygon
    min_altitude_m: float = 0.0
    max_altitude_m: float = float("inf")
    # A zone that is only a containment boundary should not by itself
    # turn an UNKNOWN track into a HOSTILE designation.
    allow_designation: bool = True

    def contains(self, x: float, y: float, z: float) -> bool:
        if z < self.min_altitude_m or z > self.max_altitude_m:
            return False
        return self._point_in_polygon(x, y)

    def _point_in_polygon(self, x: float, y: float) -> bool:
        """Ray-casting point-in-polygon test."""
        inside = False
        verts = self.vertices
        n = len(verts)
        if n < 3:
            return False
        j = n - 1
        for i in range(n):
            xi, yi = verts[i]
            xj, yj = verts[j]
            if ((yi > y) != (yj > y)) and (
                x < (xj - xi) * (y - yi) / (yj - yi) + xi
            ):
                inside = not inside
            j = i
        return inside


@dataclass
class AirspaceViolation:
    """Record of an airspace violation."""

    track_id: str
    zone_name: str
    zone_type: ZoneType
    position: tuple[float, float, float]
    severity: float  # 0.0 - 1.0


class AirspaceMonitor:
    """Monitor tracks against defined airspace zones."""

    def __init__(self) -> None:
        self._zones: list[AirspaceZone] = []

    # ------------------------------------------------------------------
    # zone management
    # ------------------------------------------------------------------

    def add_zone(self, zone: AirspaceZone) -> None:
        self._zones.append(zone)

    def remove_zone(self, name: str) -> None:
        self._zones = [z for z in self._zones if z.name != name]

    @property
    def zones(self) -> list[AirspaceZone]:
        return list(self._zones)

    # ------------------------------------------------------------------
    # violation checking
    # ------------------------------------------------------------------

    def check_track(
        self, track: UnifiedTrack
    ) -> list[AirspaceViolation]:
        """Check a track against all known airspace zones."""
        violations: list[AirspaceViolation] = []

        for zone in self._zones:
            if not zone.contains(track.x, track.y, track.z):
                continue

            severity = self._severity(zone, track)
            violations.append(
                AirspaceViolation(
                    track_id=track.track_id,
                    zone_name=zone.name,
                    zone_type=zone.zone_type,
                    position=(track.x, track.y, track.z),
                    severity=severity,
                )
            )

        return violations

    def check_all(
        self, tracks: list[UnifiedTrack]
    ) -> dict[str, list[AirspaceViolation]]:
        """Check all tracks and return violations grouped by track_id."""
        result: dict[str, list[AirspaceViolation]] = {}
        for track in tracks:
            viols = self.check_track(track)
            if viols:
                result[track.track_id] = viols
        return result

    # ------------------------------------------------------------------
    # severity scoring
    # ------------------------------------------------------------------

    def _severity(
        self,
        zone: AirspaceZone,
        track: UnifiedTrack,
    ) -> float:
        """Score violation severity 0.0-1.0 based on zone type and proximity."""
        base = {
            ZoneType.NO_FLY: 0.9,
            ZoneType.RESTRICTED: 0.7,
            ZoneType.ENGAGEMENT: 0.3,  # engagement zone is where we WANT them
            ZoneType.CIVILIAN_CORRIDOR: 0.6,
            ZoneType.OPERATING: 0.0,  # where our own vehicles may fly
        }.get(zone.zone_type, 0.5)

        # altitude penalty: lower = more threatening
        if track.z < 50:
            base += 0.10
        elif track.z < 100:
            base += 0.05

        return min(1.0, base)