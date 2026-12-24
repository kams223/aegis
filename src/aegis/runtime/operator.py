"""Operator intent: investigate, lock, engage — decided by a person.

Controllers already act on `FleetManager` tasks. What was missing is a
place for a human to *set* those tasks, and a record of who did. This
module holds that intent for the life of a track and applies it every
cycle, ahead of any automatic assignment.

Nothing here is autonomous. A lock is an operator designation, an engage
is an operator authorization, and both refuse rather than guess.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum

from aegis.core.types import (
    CountermeasureType,
    DroneRole,
    IffStatus,
    UnifiedTrack,
)
from aegis.fleet.authority import AuthorityRegistry
from aegis.fleet.fleet_manager import FleetManager, TaskType

# names that are not a person; mirrors engagement/authorization.py
ANONYMOUS_OPERATORS = frozenset(
    {"", "auto", "automatic", "system", "aegis", "none", "console", "operator"}
)

FRIENDLY = (IffStatus.FRIENDLY_AEGIS, IffStatus.FRIENDLY_REGISTERED)

SENTINEL = "sentinel"
INTERCEPTOR = "interceptor"


class CommandKind(str, Enum):
    INVESTIGATE = "investigate"
    LOCK = "lock"
    UNLOCK = "unlock"
    ENGAGE = "engage"
    CLEAR = "clear"


@dataclass(frozen=True)
class OperatorCommand:
    kind: CommandKind
    track_id: str
    operator: str
    drone_id: str | None = None
    countermeasure: CountermeasureType | None = None
    created_at_utc: float = 0.0


@dataclass(frozen=True)
class OperatorOutcome:
    accepted: bool
    reason: str = ""
    detail: dict = field(default_factory=dict)


@dataclass
class _Intent:
    track_id: str
    locked_by: str | None = None
    locked_at_utc: float = 0.0
    investigate: str | None = None  # drone_id
    engage: str | None = None  # drone_id
    engagement_id: str | None = None


class OperatorIntentStore:
    """Holds what the operator asked for, and applies it each cycle."""

    def __init__(
        self,
        fleet: FleetManager,
        engagements,
        roe,
        selector,
        *,
        authority: AuthorityRegistry | None = None,
        degradation=None,
    ) -> None:
        self._fleet = fleet
        self._engagements = engagements
        self._roe = roe
        self._selector = selector
        self._authority = authority
        self._degradation = degradation

        self._intents: dict[str, _Intent] = {}
        self._log: list[dict] = []

    # ------------------------------------------------------------------
    # commands
    # ------------------------------------------------------------------

    async def command(
        self,
        command: OperatorCommand,
        tracks: dict[str, UnifiedTrack],
    ) -> OperatorOutcome:
        operator = (command.operator or "").strip()

        if operator.lower() in ANONYMOUS_OPERATORS:
            return self._refuse("ANONYMOUS_OPERATOR")

        track = tracks.get(command.track_id)

        if track is None:
            return self._refuse("UNKNOWN_TRACK")

        intent = self._intents.setdefault(
            command.track_id, _Intent(command.track_id)
        )

        if command.kind is CommandKind.INVESTIGATE:
            return await self._investigate(command, track, intent)

        if command.kind is CommandKind.LOCK:
            return self._lock(command, track, intent, operator)

        if command.kind is CommandKind.UNLOCK:
            return self._unlock(command, track, intent, operator)

        if command.kind is CommandKind.ENGAGE:
            return await self._engage(command, track, intent, operator)

        return self._clear(command, track, operator)

    # ------------------------------------------------------------------
    # verbs
    # ------------------------------------------------------------------

    async def _investigate(self, command, track, intent) -> OperatorOutcome:
        drone_id = command.drone_id or await self._nearest(
            track, SENTINEL
        )

        if drone_id is None:
            return self._refuse("NO_ASSET")

        wrong = self._wrong_role(drone_id, DroneRole.SENTINEL)

        if wrong:
            return wrong

        intent.investigate = drone_id
        self._fleet.assign_task(
            drone_id, TaskType.INVESTIGATE, track.track_id
        )
        self._record(command, drone_id=drone_id)

        return OperatorOutcome(
            True, detail={"drone_id": drone_id}
        )

    def _lock(self, command, track, intent, operator) -> OperatorOutcome:
        if track.iff_status in FRIENDLY:
            return self._refuse(
                "ILLEGAL_TARGET",
                detail={"iff": track.iff_status.value},
            )

        intent.locked_by = operator
        intent.locked_at_utc = (
            command.created_at_utc or time.time()
        )

        # a lock is a designation: the operator outranks the heuristic
        if track.iff_status is not IffStatus.HOSTILE:
            track.iff_status = IffStatus.HOSTILE

        self._record(command)

        return OperatorOutcome(
            True, detail={"iff": track.iff_status.value}
        )

    def _unlock(self, command, track, intent, operator):
        if intent.locked_by is None:
            return self._refuse("NOT_LOCKED")

        # the IFF designation stays: un-designating is its own decision
        intent.locked_by = None
        intent.locked_at_utc = 0.0
        self._record(command)

        return OperatorOutcome(True)

    async def _engage(self, command, track, intent, operator):
        if self._degradation is not None and not (
            self._degradation.permits_new_engagement()
        ):
            return self._refuse("DEGRADED_PICTURE")

        if intent.locked_by is None and (
            track.iff_status is not IffStatus.HOSTILE
        ):
            return self._refuse("NOT_LOCKED")

        if track.iff_status in FRIENDLY:
            return self._refuse("ILLEGAL_TARGET")

        # Aegis may have proposed this engagement already when the lock
        # made the track hostile. The operator's command then approves
        # that proposal rather than queueing a second one.
        existing = self._engagements.get_by_track(track.track_id)

        if (
            existing is not None
            and existing.state.value == "awaiting_human"
        ):
            self._engagements.approve(
                existing.engagement_id, operator
            )
            intent.engage = existing.interceptor_id
            intent.engagement_id = existing.engagement_id
            self._fleet.assign_task(
                existing.interceptor_id,
                TaskType.ENGAGE,
                track.track_id,
                countermeasure=existing.countermeasure,
            )
            self._record(
                command,
                drone_id=existing.interceptor_id,
                engagement_id=existing.engagement_id,
            )

            return OperatorOutcome(
                True,
                detail={
                    "engagement_id": existing.engagement_id,
                    "drone_id": existing.interceptor_id,
                    "approved_existing": True,
                },
            )

        if track.engagement_state is not None:
            return self._refuse(
                "ALREADY_ENGAGED",
                detail={"state": track.engagement_state.value},
            )

        drone_id = command.drone_id or await self._nearest(
            track, INTERCEPTOR
        )

        if drone_id is None:
            return self._refuse("NO_ASSET")

        wrong = self._wrong_role(drone_id, DroneRole.INTERCEPTOR)

        if wrong:
            return wrong

        drone = self._fleet.get(drone_id)

        if drone is None:
            return self._refuse("NO_ASSET")

        countermeasure = command.countermeasure or (
            self._selector.select(track, drone)
        )

        active = len(self._engagements.get_active())
        decision = self._roe.evaluate(track, countermeasure, active)

        if getattr(decision, "value", "") == "denied":
            return self._refuse(
                "ROE_DENIED",
                detail={"decision": str(decision)},
            )

        record = self._engagements.queue(
            track, drone_id, countermeasure
        )
        # the operator's command *is* the approval, and it is attributed
        self._engagements.approve(record.engagement_id, operator)

        intent.engage = drone_id
        intent.engagement_id = record.engagement_id

        self._fleet.assign_task(
            drone_id,
            TaskType.ENGAGE,
            track.track_id,
            countermeasure=countermeasure,
        )
        self._record(
            command,
            drone_id=drone_id,
            engagement_id=record.engagement_id,
        )

        return OperatorOutcome(
            True,
            detail={
                "engagement_id": record.engagement_id,
                "drone_id": drone_id,
            },
        )

    def _clear(self, command, track, operator):
        intent = self._intents.pop(track.track_id, None)

        if intent is not None:
            for drone_id in (
                intent.investigate,
                intent.engage,
            ):
                if drone_id:
                    self._fleet.clear_task(drone_id)

            if intent.engagement_id:
                self._engagements.abort(
                    intent.engagement_id, "cleared by operator"
                )

        self._record(command)

        return OperatorOutcome(True)

    # ------------------------------------------------------------------
    # apply
    # ------------------------------------------------------------------

    def apply(self, tracks: dict[str, UnifiedTrack]) -> None:
        """Re-assert intents so automatic tasking cannot steal them."""

        for track_id, intent in list(self._intents.items()):
            track = tracks.get(track_id)

            if track is None:
                self._intents.pop(track_id, None)
                continue

            if intent.investigate is not None:
                current = self._fleet.get_task(
                    intent.investigate
                )

                if (
                    current is None
                    or current.target_id != track_id
                    or current.task_type
                    is not TaskType.INVESTIGATE
                ):
                    self._fleet.assign_task(
                        intent.investigate,
                        TaskType.INVESTIGATE,
                        track_id,
                    )

            if intent.engage is not None:
                current = self._fleet.get_task(intent.engage)

                if (
                    current is None
                    or current.target_id != track_id
                    or current.task_type is not TaskType.ENGAGE
                ):
                    countermeasure = (
                        None
                        if current is None
                        else current.parameters.get("countermeasure")
                    )
                    kwargs = (
                        {"countermeasure": countermeasure}
                        if countermeasure is not None
                        else {}
                    )
                    self._fleet.assign_task(
                        intent.engage,
                        TaskType.ENGAGE,
                        track_id,
                        **kwargs,
                    )

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    def locked_by(self, track_id: str) -> str | None:
        intent = self._intents.get(track_id)

        return None if intent is None else intent.locked_by

    def intents(self) -> list[dict]:
        return [
            {
                "track_id": intent.track_id,
                "locked_by": intent.locked_by,
                "investigate": intent.investigate,
                "engage": intent.engage,
                "engagement_id": intent.engagement_id,
            }
            for intent in self._intents.values()
        ]

    def commands(self) -> list[dict]:
        return list(self._log)

    def clear_all(self) -> None:
        for drone_id in list(self._fleet.all_drones):
            task = self._fleet.get_task(drone_id)

            if task is not None and task.task_type is not TaskType.PATROL:
                self._fleet.clear_task(drone_id)

        self._intents.clear()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    async def _nearest(self, track, role: str) -> str | None:
        required = (
            DroneRole.SENTINEL
            if role == SENTINEL
            else DroneRole.INTERCEPTOR
        )

        best: tuple[float, str] | None = None

        for drone_id, drone in self._fleet.all_drones.items():
            if drone.role is not required:
                continue

            if (
                self._authority is not None
                and not self._authority.is_commandable(drone_id)
            ):
                continue

            try:
                telemetry = await drone.get_telemetry()
            except Exception:  # noqa: BLE001 - an unreadable vehicle is unavailable
                continue

            distance = (
                (track.x - telemetry.x) ** 2
                + (track.y - telemetry.y) ** 2
            )

            if best is None or distance < best[0]:
                best = (distance, drone_id)

        return None if best is None else best[1]

    def _wrong_role(
        self, drone_id: str, required: DroneRole
    ) -> OperatorOutcome | None:
        drone = self._fleet.get(drone_id)

        if drone is None:
            return self._refuse("NO_ASSET")

        if drone.role is not required:
            return self._refuse(
                "WRONG_ASSET",
                detail={"role": drone.role.value},
            )

        if (
            self._authority is not None
            and not self._authority.is_commandable(drone_id)
        ):
            return self._refuse("NO_AUTHORITY")

        return None

    def _record(self, command, **extra) -> None:
        self._log.append(
            {
                "kind": command.kind.value,
                "track_id": command.track_id,
                "operator": command.operator.strip(),
                "at_utc": command.created_at_utc or time.time(),
                **extra,
            }
        )

    def _refuse(self, reason: str, detail=None) -> OperatorOutcome:
        return OperatorOutcome(
            False, reason, detail if detail else {}
        )
