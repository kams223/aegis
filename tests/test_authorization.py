"""Tests for the authorization gate in front of effectors.

The property under test: nothing reaches an effector without an
attributed human approval that is still valid at execution time.
"""

import pytest

from aegis.core.types import (
    CountermeasureType,
    EngagementState,
    IffStatus,
    UnifiedTrack,
)
from aegis.engagement.authorization import (
    CountermeasureAuthorizer,
    AuthorizationError,
)
from aegis.engagement.effectors.base import Effector, EffectorState
from aegis.engagement.manager import EngagementManager, EngagementRecord
from aegis.engagement.roe import ROEConfig


class RecordingEffector(Effector):
    """A driver that records instead of acting."""

    def __init__(self, succeeds: bool = True) -> None:
        super().__init__("test_effector", CountermeasureType.RF_JAM)
        self.calls = []
        self.succeeds = succeeds

    async def arm(self) -> None:
        self._state = EffectorState.ARMED
        self.calls.append("arm")

    async def disarm(self) -> None:
        self._state = EffectorState.IDLE

    async def activate(self, target_params):
        self.calls.append(("activate", target_params))

        return self.succeeds

    async def abort(self) -> None:
        self.calls.append("abort")
        self._state = EffectorState.IDLE

    def is_ready(self) -> bool:
        return True

    def remaining_uses(self) -> int:
        return -1


def _setup(
    state: EngagementState = EngagementState.APPROVED,
    approved_by: str = "alice",
    iff: IffStatus = IffStatus.HOSTILE,
    with_track: bool = True,
):
    manager = EngagementManager.__new__(EngagementManager)
    manager._records = {}

    record = EngagementRecord(
        engagement_id="ENG-1",
        track_id="T-1",
        interceptor_id="interceptor_01",
        countermeasure=CountermeasureType.RF_JAM,
        state=state,
    )
    record.approved_by = approved_by
    record.approved_at_utc = 1000.0
    manager._records["ENG-1"] = record

    tracks = {}

    if with_track:
        tracks["T-1"] = UnifiedTrack(
            track_id="T-1",
            x=100.0,
            y=50.0,
            z=60.0,
            iff_status=iff,
        )

    authorizer = CountermeasureAuthorizer(
        manager, ROEConfig(), tracks=tracks
    )

    return authorizer, manager


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------


def test_an_unapproved_engagement_cannot_reach_an_effector():
    authorizer, _ = _setup(state=EngagementState.AWAITING_HUMAN)

    with pytest.raises(AuthorizationError, match="not approved"):
        authorizer.authorize("ENG-1")


def test_an_anonymous_approval_is_refused():
    authorizer, _ = _setup(approved_by="")

    with pytest.raises(AuthorizationError, match="attributable"):
        authorizer.authorize("ENG-1")


def test_a_machine_name_is_not_a_person():
    for name in ("system", "auto", "console", "aegis"):
        authorizer, _ = _setup(approved_by=name)

        with pytest.raises(AuthorizationError, match="attributable"):
            authorizer.authorize("ENG-1")


def test_a_friendly_reidentification_cancels_the_command():
    """Approval does not survive the target turning out to be friendly."""

    authorizer, _ = _setup(iff=IffStatus.FRIENDLY_AEGIS)

    with pytest.raises(AuthorizationError, match="friendly"):
        authorizer.authorize("ENG-1")


def test_a_vanished_target_cancels_the_command():
    authorizer, _ = _setup(with_track=False)

    with pytest.raises(AuthorizationError, match="no longer exists"):
        authorizer.authorize("ENG-1")


def test_an_unknown_engagement_is_refused():
    authorizer, _ = _setup()

    with pytest.raises(AuthorizationError, match="unknown engagement"):
        authorizer.authorize("ENG-404")


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


def test_an_attributed_approval_yields_a_command():
    authorizer, _ = _setup()

    command = authorizer.authorize("ENG-1", now_utc=1234.5)

    assert command.engagement_id == "ENG-1"
    assert command.operator == "alice"
    assert command.interceptor_id == "interceptor_01"
    assert command.countermeasure is CountermeasureType.RF_JAM
    assert command.target.track_id == "T-1"
    assert command.target.x == pytest.approx(100.0)
    assert command.authorized_at_utc == pytest.approx(1000.0)

    assert "HUMAN_AUTHORIZED" in command.restrictions
    assert "NO_TERMINAL_GUIDANCE" in command.restrictions

    payload = command.to_dict()

    assert payload["operator"] == "alice"
    assert payload["target"]["iff"] == "hostile"


# ---------------------------------------------------------------------------
# execution
# ---------------------------------------------------------------------------


async def test_dispatch_hands_the_command_to_the_driver():
    authorizer, _ = _setup()
    command = authorizer.authorize("ENG-1")

    effector = RecordingEffector()
    result = await authorizer.dispatch(command, effector)

    assert result.status == "executed"
    assert result.command is command
    assert effector.calls[0] == "arm"

    kind, params = effector.calls[1]

    assert kind == "activate"
    assert params["engagement_id"] == "ENG-1"
    assert params["operator"] == "alice"
    assert params["position"] == {"x": 100.0, "y": 50.0, "z": 60.0}


async def test_a_driver_that_reports_no_effect_is_a_failure():
    authorizer, _ = _setup()
    command = authorizer.authorize("ENG-1")

    result = await authorizer.dispatch(
        command, RecordingEffector(succeeds=False)
    )

    assert result.status == "failed"


async def test_a_raising_driver_does_not_escape():
    authorizer, _ = _setup()
    command = authorizer.authorize("ENG-1")

    class Broken(RecordingEffector):
        async def activate(self, target_params):
            raise RuntimeError("hardware fault")

    result = await authorizer.dispatch(command, Broken())

    assert result.status == "failed"
    assert "hardware fault" in result.detail


async def test_abort_safes_the_effector():
    authorizer, _ = _setup()

    effector = RecordingEffector()
    await authorizer.abort(effector)

    assert "abort" in effector.calls
