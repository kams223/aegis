"""Engagement lifecycle manager — orchestrates the detect-to-destroy chain.

Lifecycle:
  QUEUED → AWAITING_HUMAN → APPROVED → IN_PROGRESS → SUCCESS/FAILED/ABORTED

Integrates with fleet manager, threat scorer, and effector bus.
"""

import time
from dataclasses import dataclass, field
from enum import Enum

from aegis.core.types import (
    CountermeasureType,
    EngagementState,
    IffStatus,
    ThreatAssessment,
    UnifiedTrack,
)
from aegis.fleet.fleet_manager import FleetManager


@dataclass
class EngagementRecord:
    """Audit trail for one engagement."""

    engagement_id: str
    track_id: str
    interceptor_id: str
    countermeasure: CountermeasureType
    state: EngagementState = EngagementState.QUEUED
    created_at_utc: float = field(default_factory=time.time)
    approved_at_utc: float | None = None
    approved_by: str = ""
    completed_at_utc: float | None = None
    result_summary: str = ""


class EngagementManager:
    """Manage the full engagement lifecycle."""

    def __init__(self, fleet: FleetManager) -> None:
        self._fleet = fleet
        self._records: dict[str, EngagementRecord] = {}
        self._counter = 0

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def queue(
        self,
        track: UnifiedTrack,
        interceptor_id: str,
        countermeasure: CountermeasureType,
    ) -> EngagementRecord:
        """Queue an engagement for approval."""
        self._counter += 1
        eid = f"ENG-{self._counter:04d}"

        record = EngagementRecord(
            engagement_id=eid,
            track_id=track.track_id,
            interceptor_id=interceptor_id,
            countermeasure=countermeasure,
            state=EngagementState.QUEUED,
        )
        self._records[eid] = record

        track.engagement_state = EngagementState.QUEUED
        track.assigned_interceptor_id = interceptor_id

        return record

    def await_human(self, engagement_id: str) -> None:
        """Move to awaiting human approval."""
        record = self._records.get(engagement_id)
        if record:
            record.state = EngagementState.AWAITING_HUMAN

    def approve(
        self, engagement_id: str, operator: str = ""
    ) -> None:
        """Human operator approves the engagement.

        The approving operator is stored on the record, because an
        approval that cannot be attributed is not a human decision.
        """
        record = self._records.get(engagement_id)
        if record:
            record.state = EngagementState.APPROVED
            record.approved_at_utc = time.time()
            record.approved_by = operator

    def deny(self, engagement_id: str) -> None:
        """Human operator denies the engagement."""
        record = self._records.get(engagement_id)
        if record:
            record.state = EngagementState.ABORTED
            record.completed_at_utc = time.time()
            record.result_summary = "Denied by operator"

    def in_progress(self, engagement_id: str) -> None:
        """Engagement is actively executing."""
        record = self._records.get(engagement_id)
        if record:
            record.state = EngagementState.IN_PROGRESS

    def complete(
        self, engagement_id: str, success: bool, summary: str = ""
    ) -> None:
        """Mark engagement as complete.

        Success is only reachable from an approved or in-progress record:
        a queued or awaiting-human engagement cannot be completed out
        from under the approval step.
        """
        record = self._records.get(engagement_id)
        if record:
            if success and record.state not in (
                EngagementState.APPROVED,
                EngagementState.IN_PROGRESS,
            ):
                return
            record.state = (
                EngagementState.SUCCESS
                if success
                else EngagementState.FAILED
            )
            record.completed_at_utc = time.time()
            record.result_summary = summary

    def abort(self, engagement_id: str, reason: str = "") -> None:
        """Abort an in-progress engagement."""
        record = self._records.get(engagement_id)
        if record:
            record.state = EngagementState.ABORTED
            record.completed_at_utc = time.time()
            record.result_summary = reason or "Aborted"

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    def all_records(self) -> list["EngagementRecord"]:
        """Return every engagement record, newest last."""

        return list(self._records.values())

    def get(self, engagement_id: str) -> EngagementRecord | None:
        return self._records.get(engagement_id)

    def get_by_track(self, track_id: str) -> EngagementRecord | None:
        for record in self._records.values():
            if record.track_id == track_id:
                return record
        return None

    def get_active(self) -> list[EngagementRecord]:
        return [
            r
            for r in self._records.values()
            if r.state
            not in (
                EngagementState.SUCCESS,
                EngagementState.FAILED,
                EngagementState.ABORTED,
            )
        ]

    def get_pending_approval(self) -> list[EngagementRecord]:
        return [
            r
            for r in self._records.values()
            if r.state == EngagementState.AWAITING_HUMAN
        ]

    def count_by_state(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in self._records.values():
            key = r.state.value
            counts[key] = counts.get(key, 0) + 1
        return counts

    # ------------------------------------------------------------------
    # emergency
    # ------------------------------------------------------------------

    def kill_all(self) -> int:
        """Emergency abort all active engagements."""
        count = 0
        for record in self.get_active():
            record.state = EngagementState.ABORTED
            record.completed_at_utc = time.time()
            record.result_summary = "Emergency kill switch"
            count += 1
        return count