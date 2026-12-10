"""Human-in-the-loop override system.

Manages the operator confirmation workflow for engagements.
Provides a timeout mechanism that can auto-escalate if no
human response is received within the configured window.
"""

import asyncio
import time
from dataclasses import dataclass, field

from aegis.core.types import EngagementState
from aegis.engagement.manager import EngagementManager, EngagementRecord
from aegis.engagement.roe import ROEConfig


@dataclass
class PendingApproval:
    """A single engagement awaiting human decision."""

    engagement_id: str
    track_id: str
    interceptor_id: str
    queued_at_utc: float = field(default_factory=time.time)
    timeout_at_utc: float = 0.0


class HumanOverride:
    """Manage the human-in-the-loop approval workflow."""

    def __init__(
        self,
        engagement_manager: EngagementManager,
        roe_config: ROEConfig | None = None,
    ) -> None:
        self._engagements = engagement_manager
        self._roe = roe_config or ROEConfig()
        self._pending: dict[str, PendingApproval] = {}

    # ------------------------------------------------------------------
    # workflow
    # ------------------------------------------------------------------

    def request_approval(
        self,
        engagement_id: str,
    ) -> PendingApproval:
        """Submit an engagement for human review."""
        record = self._engagements.get(engagement_id)
        if record is None:
            raise ValueError(f"Unknown engagement: {engagement_id}")

        record.state = EngagementState.AWAITING_HUMAN

        pending = PendingApproval(
            engagement_id=engagement_id,
            track_id=record.track_id,
            interceptor_id=record.interceptor_id,
            timeout_at_utc=(
                time.time()
                + self._roe.human_response_timeout_s
            ),
        )
        self._pending[engagement_id] = pending
        return pending

    def approve(
        self, engagement_id: str, operator: str = ""
    ) -> None:
        """Operator approves this engagement."""
        self._engagements.approve(engagement_id, operator)
        self._pending.pop(engagement_id, None)

    def deny(
        self, engagement_id: str, operator: str = ""
    ) -> None:
        """Operator denies this engagement."""
        self._engagements.deny(engagement_id)
        self._pending.pop(engagement_id, None)

    # ------------------------------------------------------------------
    # timeout handling
    # ------------------------------------------------------------------

    def check_timeouts(self) -> list[str]:
        """Check for expired approvals. Returns list of engagement IDs
        that should be auto-escalated or aborted."""
        now = time.time()
        expired: list[str] = []

        for eid, pending in list(self._pending.items()):
            if now >= pending.timeout_at_utc:
                if self._roe.auto_escalate_on_timeout:
                    self._engagements.approve(eid)
                else:
                    self._engagements.deny(eid)
                expired.append(eid)
                self._pending.pop(eid, None)

        return expired

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def get_pending(self) -> list[PendingApproval]:
        return list(self._pending.values())

    def get_pending_for_track(
        self, track_id: str
    ) -> PendingApproval | None:
        for pending in self._pending.values():
            if pending.track_id == track_id:
                return pending
        return None

    # ------------------------------------------------------------------
    # emergency
    # ------------------------------------------------------------------

    def kill_all(self) -> int:
        """Emergency abort all pending approvals."""
        count = len(self._pending)
        for eid in list(self._pending.keys()):
            self._engagements.abort(eid, "Emergency kill switch")
            self._pending.pop(eid, None)
        return count