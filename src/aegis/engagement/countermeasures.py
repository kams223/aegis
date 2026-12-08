"""Countermeasure selection engine.

Selects the optimal countermeasure for a given threat profile based on:
- Target speed, size, altitude, and behavior
- Available interceptor capabilities
- Rules of engagement constraints
- Environmental factors (civilian proximity, airspace type)
"""

from aegis.core.types import (
    Capability,
    CountermeasureType,
    ThreatLevel,
    UnifiedTrack,
)
from aegis.fleet.drone_interface import DroneInterface


class CountermeasureSelector:
    """Select the best countermeasure for a given threat and interceptor."""

    # speed thresholds (m/s)
    HIGH_SPEED_THRESHOLD = 25.0
    KINETIC_MIN_SPEED = 15.0

    # altitude thresholds (m)
    NET_MAX_ALTITUDE = 200.0
    RF_JAM_MAX_ALTITUDE = 1000.0

    def select(
        self,
        track: UnifiedTrack,
        interceptor: DroneInterface,
    ) -> CountermeasureType:
        """Choose the best countermeasure based on threat and capability.

        Priority order:
          1. KINETIC — high-speed threats, critical threat level
          2. NET_CAPTURE — low/slow targets within altitude range
          3. RF_JAM — default for most drone threats
        """
        speed = (track.vx**2 + track.vy**2 + track.vz**2) ** 0.5
        altitude = track.z

        # high-speed or critical threat → kinetic if available
        if (
            speed > self.HIGH_SPEED_THRESHOLD
            or track.threat_level == ThreatLevel.CRITICAL
        ):
            if interceptor.has_capability(Capability.KINETIC):
                return CountermeasureType.KINETIC

        # slow, low-altitude → net capture
        if (
            speed < self.KINETIC_MIN_SPEED
            and altitude < self.NET_MAX_ALTITUDE
        ):
            if interceptor.has_capability(
                Capability.NET_LAUNCHER
            ):
                return CountermeasureType.NET_CAPTURE

        # default: RF jamming
        if interceptor.has_capability(Capability.RF_JAMMER):
            return CountermeasureType.RF_JAM

        # fallback: whatever is available
        if interceptor.has_capability(Capability.NET_LAUNCHER):
            return CountermeasureType.NET_CAPTURE
        if interceptor.has_capability(Capability.KINETIC):
            return CountermeasureType.KINETIC

        raise RuntimeError(
            f"Interceptor {interceptor.drone_id} has no "
            "countermeasure capabilities"
        )

    def assess_effectiveness(
        self,
        countermeasure: CountermeasureType,
        track: UnifiedTrack,
    ) -> float:
        """Estimate countermeasure effectiveness (0.0–1.0)."""
        speed = (track.vx**2 + track.vy**2 + track.vz**2) ** 0.5
        altitude = track.z

        if countermeasure == CountermeasureType.KINETIC:
            # kinetic effective against everything, less so at extreme altitude
            if altitude > 500:
                return 0.6
            return 0.9

        if countermeasure == CountermeasureType.NET_CAPTURE:
            if altitude > self.NET_MAX_ALTITUDE:
                return 0.0
            if speed > 15:
                return 0.3
            return 0.85

        if countermeasure == CountermeasureType.RF_JAM:
            # effective against most commercial drones
            if altitude > self.RF_JAM_MAX_ALTITUDE:
                return 0.4
            # FPV racing drones may have frequency-hopping
            if speed > 30:
                return 0.5
            return 0.8

        return 0.0