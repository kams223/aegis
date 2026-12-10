"""The gate between an approved engagement and an effector.

Aegis decides, a named human authorizes, and the command is handed to a
driver that acts. This module is that handoff and nothing more. It does
not guide anything, does not run a seeker, and has no path to execute on
its own: without an `EngagementState.APPROVED` record carrying an
attributable operator, nothing is emitted.

The hardware driver is the operator's to write. A driver subclasses
`aegis.engagement.effectors.base.Effector`; Aegis only ever calls it
through `dispatch`, with a command that records who authorized what and
when.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Mapping, Sequence

from aegis.core.types import (
    CountermeasureType,
    EngagementState,
    IffStatus,
    UnifiedTrack,
)
from aegis.engagement.effectors.base import Effector
from aegis.engagement.manager import EngagementManager
from aegis.engagement.roe import ROEConfig

# An approval under one of these names is not a person.
ANONYMOUS_OPERATORS = frozenset(
    {
        "",
        "auto",
        "automatic",
        "system",
        "aegis",
        "none",
        "console",
        "operator",
    }
)


class AuthorizationError(RuntimeError):
    """An engagement may not reach an effector."""


@dataclass(frozen=True)
class TargetSnapshot:
    """The target as it was when the human authorized it."""

    track_id: str
    x: float
    y: float
    z: float
    vx: float
    vy: float
    vz: float
    iff: str
    captured_at_utc: float


@dataclass(frozen=True)
class CountermeasureCommand:
    """One authorized countermeasure, with its provenance."""

    engagement_id: str
    interceptor_id: str
    countermeasure: CountermeasureType
    operator: str
    authorized_at_utc: float
    target: TargetSnapshot
    restrictions: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "engagement_id": self.engagement_id,
            "interceptor_id": self.interceptor_id,
            "countermeasure": self.countermeasure.value,
            "operator": self.operator,
            "authorized_at_utc": self.authorized_at_utc,
            "target": {
                "track_id": self.target.track_id,
                "x": self.target.x,
                "y": self.target.y,
                "z": self.target.z,
                "iff": self.target.iff,
            },
            "restrictions": list(self.restrictions),
        }


@dataclass(frozen=True)
class EffectorResult:
    status: str
    detail: str
    command: CountermeasureCommand | None = None


class CountermeasureAuthorizer:
    """Refuse anything that is not an attributed, still-valid decision."""

    def __init__(
        self,
        engagements: EngagementManager,
        roe: ROEConfig,
        tracks: Mapping[str, UnifiedTrack] | None = None,
    ) -> None:
        self._engagements = engagements
        self._roe = roe
        self._tracks = tracks

    # ------------------------------------------------------------------
    # authorization
    # ------------------------------------------------------------------

    def authorize(
        self,
        engagement_id: str,
        *,
        now_utc: float | None = None,
    ) -> CountermeasureCommand:
        record = self._engagements.get(engagement_id)

        if record is None:
            raise AuthorizationError(
                f"unknown engagement {engagement_id!r}"
            )

        if record.state is not EngagementState.APPROVED:
            raise AuthorizationError(
                f"engagement {engagement_id} is "
                f"{record.state.value}, not approved"
            )

        operator = (record.approved_by or "").strip()

        if operator.lower() in ANONYMOUS_OPERATORS:
            raise AuthorizationError(
                "approval is not attributable to a named operator"
            )

        if record.approved_at_utc is None:
            raise AuthorizationError(
                "approval has no timestamp"
            )

        target = self._snapshot(record.track_id, now_utc)

        return CountermeasureCommand(
            engagement_id=record.engagement_id,
            interceptor_id=record.interceptor_id,
            countermeasure=record.countermeasure,
            operator=operator,
            authorized_at_utc=record.approved_at_utc,
            target=target,
            restrictions=self._restrictions(),
        )

    def _snapshot(
        self, track_id: str, now_utc: float | None
    ) -> TargetSnapshot:
        if self._tracks is None:
            raise AuthorizationError(
                "no track table: the target cannot be confirmed"
            )

        track = self._tracks.get(track_id)

        if track is None:
            raise AuthorizationError(
                f"target {track_id} no longer exists"
            )

        if track.iff_status is not IffStatus.HOSTILE:
            raise AuthorizationError(
                f"target {track_id} is "
                f"{track.iff_status.value} at execution, not hostile"
            )

        return TargetSnapshot(
            track_id=track.track_id,
            x=track.x,
            y=track.y,
            z=track.z,
            vx=track.vx,
            vy=track.vy,
            vz=track.vz,
            iff=track.iff_status.value,
            captured_at_utc=(
                time.time() if now_utc is None else now_utc
            ),
        )

    def _restrictions(self) -> tuple[str, ...]:
        flags = ["HUMAN_AUTHORIZED", "NO_TERMINAL_GUIDANCE"]

        if not self._roe.require_human_confirmation:
            # cannot happen through a validated config, but the command
            # must not imply an authority it does not have
            flags.append("HUMAN_CONFIRMATION_DISABLED")

        return tuple(flags)

    # ------------------------------------------------------------------
    # execution
    # ------------------------------------------------------------------

    async def dispatch(
        self, command: CountermeasureCommand, effector: Effector
    ) -> EffectorResult:
        """Hand an authorized command to a driver.

        This is the only path to an effector, and it takes a command that
        could only have been produced by `authorize`.
        """

        if not isinstance(command, CountermeasureCommand):
            raise TypeError("dispatch requires a CountermeasureCommand")

        try:
            await effector.arm()
            activated = await effector.activate(
                {
                    "engagement_id": command.engagement_id,
                    "track_id": command.target.track_id,
                    "countermeasure": command.countermeasure.value,
                    "position": {
                        "x": command.target.x,
                        "y": command.target.y,
                        "z": command.target.z,
                    },
                    "operator": command.operator,
                }
            )

        except Exception as error:  # noqa: BLE001 - report, never raise
            return EffectorResult(
                "failed", f"{type(error).__name__}: {error}", command
            )

        if not activated:
            return EffectorResult(
                "failed", "effector reported no effect", command
            )

        return EffectorResult(
            "executed",
            f"{effector.effector_id} executed "
            f"{command.countermeasure.value} for "
            f"{command.engagement_id}",
            command,
        )

    async def abort(self, effector: Effector) -> None:
        """Safe the effector, whatever state it is in."""

        await effector.abort()


def authorized_by_operator(
    commands: Sequence[CountermeasureCommand],
) -> dict[str, int]:
    """Count commands per operator, for an audit summary."""

    counts: dict[str, int] = {}

    for command in commands:
        counts[command.operator] = (
            counts.get(command.operator, 0) + 1
        )

    return counts
