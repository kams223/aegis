"""Failsafe supervision for fleet vehicles.

A counter-drone system that loses a vehicle is worse than one that never
launched. This module watches each vehicle's telemetry and decides when
Aegis must stop trusting it: lost heartbeat, lost GPS, low battery, or a
breach of the operating volume.

The manager itself is pure: it takes telemetry and returns decisions. A
separate :func:`apply_decision` executes one, so the escalation logic is
testable without a vehicle, a clock, or an event loop.

Escalation is deliberately conservative: a condition starts at its base
action and escalates one step every ``escalate_after_s`` seconds, capped
at LAND. Clearing the condition resets the vehicle to ``NONE``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Any

from aegis.core.types import DroneTelemetry
from aegis.engagement.manager import EngagementManager
from aegis.fleet.authority import AuthorityRegistry
from aegis.threat.airspace import AirspaceZone

logger = logging.getLogger(__name__)


class FailsafeAction(IntEnum):
    """What Aegis does about a condition. Ordered by escalation."""

    NONE = 0
    WARN = 1
    HOLD = 2
    RTL = 3
    LAND = 4


class FailsafeCondition(Enum):
    """Why a vehicle stopped being trusted."""

    HEARTBEAT_LOST = "heartbeat_lost"
    GPS_LOST = "gps_lost"
    BATTERY_WARNING = "battery_warning"
    BATTERY_LOW = "battery_low"
    BATTERY_CRITICAL = "battery_critical"
    GEOFENCE_BREACH = "geofence_breach"


BASE_ACTIONS: dict[FailsafeCondition, FailsafeAction] = {
    FailsafeCondition.HEARTBEAT_LOST: FailsafeAction.RTL,
    FailsafeCondition.GPS_LOST: FailsafeAction.HOLD,
    FailsafeCondition.BATTERY_WARNING: FailsafeAction.WARN,
    FailsafeCondition.BATTERY_LOW: FailsafeAction.RTL,
    FailsafeCondition.BATTERY_CRITICAL: FailsafeAction.LAND,
    FailsafeCondition.GEOFENCE_BREACH: FailsafeAction.RTL,
}

# When several conditions hold at once, the most severe one wins.
SEVERITY: dict[FailsafeCondition, int] = {
    FailsafeCondition.BATTERY_WARNING: 1,
    FailsafeCondition.GPS_LOST: 2,
    FailsafeCondition.BATTERY_LOW: 3,
    FailsafeCondition.GEOFENCE_BREACH: 4,
    FailsafeCondition.HEARTBEAT_LOST: 5,
    FailsafeCondition.BATTERY_CRITICAL: 6,
}


@dataclass
class FailsafeThresholds:
    """Limits that define when a vehicle is no longer trusted."""

    heartbeat_timeout_s: float = 2.0
    battery_warning_pct: float = 30.0
    battery_low_pct: float = 20.0
    battery_critical_pct: float = 10.0
    minimum_gps_fix: int = 2
    escalate_after_s: float = 5.0


@dataclass
class FailsafeDecision:
    """One decision about one vehicle."""

    drone_id: str
    action: FailsafeAction
    condition: FailsafeCondition | None
    detail: str
    occurred_at_utc: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "drone_id": self.drone_id,
            "action": self.action.name.lower(),
            "condition": (
                None
                if self.condition is None
                else self.condition.value
            ),
            "detail": self.detail,
        }


@dataclass
class _DroneState:
    condition: FailsafeCondition | None = None
    action: FailsafeAction = FailsafeAction.NONE
    since_utc: float = 0.0
    last_change_utc: float = 0.0


class FailsafeManager:
    """Evaluate telemetry and escalate failsafe actions."""

    def __init__(
        self,
        thresholds: FailsafeThresholds | None = None,
        containment_zone: AirspaceZone | None = None,
    ) -> None:
        self.thresholds = thresholds or FailsafeThresholds()
        self._containment = containment_zone
        self._states: dict[str, _DroneState] = {}
        self._last_telemetry: dict[str, float] = {}
        self._events: list[FailsafeDecision] = []

    @property
    def events(self) -> list[FailsafeDecision]:
        return list(self._events)

    # ------------------------------------------------------------------
    # evaluation
    # ------------------------------------------------------------------

    def evaluate(
        self,
        drone_id: str,
        telemetry: DroneTelemetry | None,
        now_utc: float,
    ) -> FailsafeDecision | None:
        """Return a decision when the vehicle's state changes, else None."""

        condition = self._detect(drone_id, telemetry, now_utc)
        state = self._states.setdefault(drone_id, _DroneState())

        if condition is None:
            if state.action is FailsafeAction.NONE:
                return None

            previous = state.condition

            self._states[drone_id] = _DroneState()

            return self._record(
                drone_id,
                FailsafeAction.NONE,
                previous,
                "condition cleared",
                now_utc,
            )

        base = BASE_ACTIONS[condition]

        if state.condition is not condition:
            state.condition = condition
            state.action = base
            state.since_utc = now_utc
            state.last_change_utc = now_utc

            return self._record(
                drone_id,
                base,
                condition,
                self._detail(condition, telemetry),
                now_utc,
            )

        if (
            state.action < FailsafeAction.LAND
            and now_utc - state.last_change_utc
            >= self.thresholds.escalate_after_s
        ):
            state.action = FailsafeAction(state.action + 1)
            state.last_change_utc = now_utc

            return self._record(
                drone_id,
                state.action,
                condition,
                f"{self._detail(condition, telemetry)} (escalated)",
                now_utc,
            )

        return None

    # ------------------------------------------------------------------
    # detection
    # ------------------------------------------------------------------

    def _detect(
        self,
        drone_id: str,
        telemetry: DroneTelemetry | None,
        now_utc: float,
    ) -> FailsafeCondition | None:
        thresholds = self.thresholds

        if telemetry is None:
            last = self._last_telemetry.get(drone_id)

            if last is None:
                # never seen: nothing to lose yet
                return None

            if now_utc - last > thresholds.heartbeat_timeout_s:
                return FailsafeCondition.HEARTBEAT_LOST

            return None

        self._last_telemetry[drone_id] = now_utc

        conditions: list[FailsafeCondition] = []

        if telemetry.gps_fix < thresholds.minimum_gps_fix:
            conditions.append(FailsafeCondition.GPS_LOST)

        battery = telemetry.battery_pct

        if battery <= thresholds.battery_critical_pct:
            conditions.append(FailsafeCondition.BATTERY_CRITICAL)

        elif battery <= thresholds.battery_low_pct:
            conditions.append(FailsafeCondition.BATTERY_LOW)

        elif battery <= thresholds.battery_warning_pct:
            conditions.append(FailsafeCondition.BATTERY_WARNING)

        if self._containment is not None and not (
            self._containment.contains(
                telemetry.x, telemetry.y, telemetry.z
            )
        ):
            conditions.append(FailsafeCondition.GEOFENCE_BREACH)

        if not conditions:
            return None

        return max(conditions, key=lambda item: SEVERITY[item])

    def _detail(
        self,
        condition: FailsafeCondition,
        telemetry: DroneTelemetry | None,
    ) -> str:
        if telemetry is None:
            return "no telemetry within the heartbeat window"

        if condition is FailsafeCondition.GPS_LOST:
            return f"gps fix {telemetry.gps_fix} below minimum"

        if condition is FailsafeCondition.GEOFENCE_BREACH:
            return (
                "outside the operating volume at "
                f"({telemetry.x:.0f}, {telemetry.y:.0f}, "
                f"{telemetry.z:.0f})"
            )

        return f"battery {telemetry.battery_pct:.0f}%"

    def _record(
        self,
        drone_id: str,
        action: FailsafeAction,
        condition: FailsafeCondition | None,
        detail: str,
        now_utc: float,
    ) -> FailsafeDecision:
        decision = FailsafeDecision(
            drone_id=drone_id,
            action=action,
            condition=condition,
            detail=detail,
            occurred_at_utc=now_utc,
        )

        self._events.append(decision)

        if action is not FailsafeAction.NONE:
            logger.warning(
                "failsafe %s: %s -> %s (%s)",
                drone_id,
                decision.condition.value if decision.condition else "",
                action.name,
                detail,
            )

        return decision


async def apply_decision(
    decision: FailsafeDecision,
    drone: Any,
    authority: AuthorityRegistry,
    engagements: EngagementManager | None = None,
) -> None:
    """Execute a failsafe decision on one vehicle.

    Aegis gives up authority first, aborts whatever it had tasked the
    vehicle with, and then issues the safety command — all of which the
    authority guard permits by design.
    """

    if decision.action is FailsafeAction.NONE:
        return

    if decision.action is FailsafeAction.WARN:
        return

    cause = (
        decision.condition.value
        if decision.condition is not None
        else "failsafe"
    )

    authority.take_safe(
        decision.drone_id, f"failsafe: {cause}"
    )

    if engagements is not None:
        aborted = 0

        for record in engagements.get_active():
            if record.interceptor_id != decision.drone_id:
                continue

            engagements.abort(
                record.engagement_id,
                f"aborted by failsafe ({cause})",
            )
            aborted += 1

        if aborted:
            logger.warning(
                "failsafe aborted %d engagement(s) for %s",
                aborted,
                decision.drone_id,
            )

    if decision.action is FailsafeAction.HOLD:
        await drone.abort()

    elif decision.action is FailsafeAction.RTL:
        await drone.return_to_home()

    elif decision.action is FailsafeAction.LAND:
        await drone.land()
