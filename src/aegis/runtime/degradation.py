"""Degradation policy: uncertainty must not increase aggression.

A system that loses sensors sees less, and a system that sees less must
do less. This module turns sensor health into an explicit autonomy level
and a set of permissions that the rest of Aegis consults before acting.

The failure it exists to prevent is the inverted one: a degraded picture
still producing confident decisions. Without this, a mesh down to one
sensor would keep designating and engaging exactly as before, with no
record that its evidence had collapsed.

Levels, worst last:

``FULL``      every configured sensor is healthy.
``REDUCED``   at least one sensor is lost; the picture is thinner.
``MINIMAL``   too few sensors to trust an engagement decision.
``BLIND``     no sensors at all; nothing is tasked.

A sensor must stay unhealthy for ``sensor_grace_s`` before it counts as
lost, so a single dropped poll does not strip the system's authority.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from enum import IntEnum

from aegis.runtime.health import HealthMonitor

logger = logging.getLogger(__name__)


class AutonomyLevel(IntEnum):
    """How much Aegis is still allowed to do, given what it can see."""

    FULL = 0
    REDUCED = 1
    MINIMAL = 2
    BLIND = 3


@dataclass(frozen=True)
class DegradationThresholds:
    """When a thinner picture starts to constrain behaviour."""

    minimum_sensors_for_engagement: int = 2
    minimum_sensors_for_designation: int = 2
    minimum_sensors_for_tasking: int = 1
    sensor_grace_s: float = 5.0


@dataclass(frozen=True)
class Permissions:
    """What the system is allowed to do right now."""

    level: AutonomyLevel
    allow_tasking: bool
    allow_designation: bool
    allow_new_engagement: bool
    require_human_review: bool
    healthy_sensors: int
    required_sensors: int
    reason: str

    def to_dict(self) -> dict:
        return {
            "level": self.level.name,
            "allow_tasking": self.allow_tasking,
            "allow_designation": self.allow_designation,
            "allow_new_engagement": self.allow_new_engagement,
            "require_human_review": self.require_human_review,
            "healthy_sensors": self.healthy_sensors,
            "required_sensors": self.required_sensors,
            "reason": self.reason,
        }


class DegradationPolicy:
    """Translate sensor health into permissions."""

    def __init__(
        self,
        health: HealthMonitor,
        thresholds: DegradationThresholds | None = None,
        required_sensors: int | None = None,
        clock=time.time,
    ) -> None:
        self.health = health
        self.thresholds = thresholds or DegradationThresholds()
        self._required_override = required_sensors
        self._clock = clock
        self._unhealthy_since: dict[str, float] = {}
        self._last: Permissions | None = None

    # ------------------------------------------------------------------
    # evaluation
    # ------------------------------------------------------------------

    def evaluate(
        self, now_utc: float | None = None
    ) -> Permissions:
        """Recompute the level. Safe to call every cycle."""

        now = self._clock() if now_utc is None else now_utc
        thresholds = self.thresholds

        sensors = [
            component
            for component in self.health.get_all()
            if component.component_type == "sensor"
        ]

        required = (
            len(sensors)
            if self._required_override is None
            else self._required_override
        )

        lost = self._lost_sensors(sensors, now, thresholds.sensor_grace_s)

        healthy = max(0, required - lost)
        self._last = self._level_for(
            healthy=healthy,
            required=required,
            lost=lost,
        )

        previous = getattr(self, "_previous_level", None)

        if previous is not None and previous is not self._last.level:
            logger.warning(
                "autonomy %s -> %s (%s)",
                previous.name,
                self._last.level.name,
                self._last.reason,
            )

        self._previous_level = self._last.level

        return self._last

    def _lost_sensors(
        self,
        sensors,
        now: float,
        grace_s: float,
    ) -> int:
        """Count sensors that have been unhealthy for the grace period."""

        live_ids = {component.component_id for component in sensors}

        for stale in set(self._unhealthy_since) - live_ids:
            self._unhealthy_since.pop(stale, None)

        lost = 0

        for component in sensors:
            if component.is_healthy:
                self._unhealthy_since.pop(
                    component.component_id, None
                )
                continue

            first_seen = self._unhealthy_since.setdefault(
                component.component_id, now
            )

            if now - first_seen >= grace_s:
                lost += 1

        return lost

    def _level_for(
        self,
        healthy: int,
        required: int,
        lost: int,
    ) -> Permissions:
        thresholds = self.thresholds

        if healthy < thresholds.minimum_sensors_for_tasking:
            level = AutonomyLevel.BLIND
            reason = (
                f"{healthy}/{required} sensors healthy: "
                "no sensors, nothing is tasked"
            )

        elif healthy < thresholds.minimum_sensors_for_engagement:
            level = AutonomyLevel.MINIMAL
            reason = (
                f"{healthy}/{required} sensors healthy: below the "
                "engagement minimum, investigation only"
            )

        elif lost:
            level = AutonomyLevel.REDUCED
            reason = (
                f"{healthy}/{required} sensors healthy: no new "
                "designation, engagements need review"
            )

        else:
            level = AutonomyLevel.FULL
            reason = f"{healthy}/{required} sensors healthy"

        return Permissions(
            level=level,
            allow_tasking=level < AutonomyLevel.BLIND,
            allow_designation=(
                level is AutonomyLevel.FULL
                and healthy
                >= thresholds.minimum_sensors_for_designation
            ),
            allow_new_engagement=(
                healthy
                >= thresholds.minimum_sensors_for_engagement
            ),
            require_human_review=level is not AutonomyLevel.FULL,
            healthy_sensors=healthy,
            required_sensors=required,
            reason=reason,
        )

    # ------------------------------------------------------------------
    # convenience
    # ------------------------------------------------------------------

    @property
    def permissions(self) -> Permissions:
        """Return the last evaluation, computing it if necessary."""

        if self._last is None:
            return self.evaluate()

        return self._last

    def permits_new_engagement(self) -> bool:
        return self.permissions.allow_new_engagement

    def permits_designation(self) -> bool:
        return self.permissions.allow_designation

    def permits_tasking(self) -> bool:
        return self.permissions.allow_tasking

    def requires_human_review(self) -> bool:
        return self.permissions.require_human_review
