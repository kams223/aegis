"""Rules of Engagement (ROE) engine for Aegis.

Configurable policy that governs when and how the system may engage
targets. All autonomous actions are constrained by these rules.

Key policies:
  - require_human_confirmation: all engagements must be approved
  - human_response_timeout_s: auto-escalate if no response
  - engagement_zones_only: only engage within designated zones
  - max_simultaneous_engagements: concurrency cap
  - altitude_ceiling_kinetic_m: no kinetic above this altitude
"""

import logging
import time
from dataclasses import dataclass, field
from enum import Enum

from aegis.core.types import (
    CountermeasureType,
    EngagementState,
    ThreatLevel,
    UnifiedTrack,
)
from aegis.threat.airspace import AirspaceMonitor, ZoneType

logger = logging.getLogger(__name__)


# Zone types in which action is authorized. A protected (no-fly) volume
# is where the unauthorized contact is; an engagement volume is where we
# are cleared to act. Restricted areas and civilian corridors are not
# engagement airspace.
AUTHORIZED_ZONE_TYPES = (ZoneType.ENGAGEMENT, ZoneType.NO_FLY)


class EngagementDecision(Enum):
    APPROVED = "approved"
    DENIED = "denied"
    NEEDS_HUMAN = "needs_human"
    AUTO_APPROVED = "auto_approved"


@dataclass
class ROEConfig:
    """Rules of Engagement configuration."""

    require_human_confirmation: bool = True
    human_response_timeout_s: float = 30.0
    max_simultaneous_engagements: int = 3
    engagement_zones_only: bool = True
    altitude_ceiling_kinetic_m: float = 500.0
    auto_escalate_on_timeout: bool = False
    min_threat_for_engagement: float = 0.5
    allow_kinetic_autonomous: bool = False


class ROEEngine:
    """Evaluate engagement requests against ROE policy."""

    def __init__(
        self,
        config: ROEConfig | None = None,
        airspace_monitor: AirspaceMonitor | None = None,
    ) -> None:
        self.config = config or ROEConfig()
        self._airspace = airspace_monitor

    # ------------------------------------------------------------------
    # airspace
    # ------------------------------------------------------------------

    def is_inside_authorized_airspace(
        self, track: UnifiedTrack
    ) -> bool:
        """Return whether the track is inside an engagement volume.

        Fails closed: without a configured airspace model this returns
        ``False``, so ``engagement_zones_only`` denies rather than
        silently allowing action anywhere.
        """

        if self._airspace is None:
            return False

        for zone in self._airspace.zones:
            if zone.zone_type not in AUTHORIZED_ZONE_TYPES:
                continue

            if zone.contains(track.x, track.y, track.z):
                return True

        return False

    # ------------------------------------------------------------------
    # decision
    # ------------------------------------------------------------------

    def evaluate(
        self,
        track: UnifiedTrack,
        countermeasure: CountermeasureType,
        active_engagement_count: int,
    ) -> EngagementDecision:
        """Determine if an engagement is permitted under current ROE."""

        # 1. threat threshold check
        if track.threat_score < self.config.min_threat_for_engagement:
            return EngagementDecision.DENIED

        # 2. concurrency check
        if (
            active_engagement_count
            >= self.config.max_simultaneous_engagements
        ):
            return EngagementDecision.DENIED

        # 3. airspace check: act only inside an authorized volume
        if self.config.engagement_zones_only and not (
            self.is_inside_authorized_airspace(track)
        ):
            if self._airspace is None:
                logger.warning(
                    "engagement_zones_only is set but no airspace model "
                    "is configured; denying engagement for %s",
                    track.track_id,
                )
            else:
                logger.debug(
                    "engagement denied for %s: outside authorized "
                    "airspace",
                    track.track_id,
                )

            return EngagementDecision.DENIED

        # 4. kinetic restrictions
        if countermeasure == CountermeasureType.KINETIC:
            if track.z > self.config.altitude_ceiling_kinetic_m:
                return EngagementDecision.DENIED
            if not self.config.allow_kinetic_autonomous:
                return EngagementDecision.NEEDS_HUMAN

        # 5. human confirmation required
        if self.config.require_human_confirmation:
            return EngagementDecision.NEEDS_HUMAN

        return EngagementDecision.APPROVED

    # ------------------------------------------------------------------
    # policy checks
    # ------------------------------------------------------------------

    def can_engage(
        self,
        track: UnifiedTrack,
        active_count: int,
    ) -> bool:
        decision = self.evaluate(
            track, CountermeasureType.RF_JAM, active_count
        )
        return decision != EngagementDecision.DENIED

    def needs_human(
        self,
        track: UnifiedTrack,
        countermeasure: CountermeasureType,
    ) -> bool:
        decision = self.evaluate(track, countermeasure, 0)
        return decision == EngagementDecision.NEEDS_HUMAN

    def is_kinetic_allowed(self, altitude_m: float) -> bool:
        return altitude_m <= self.config.altitude_ceiling_kinetic_m