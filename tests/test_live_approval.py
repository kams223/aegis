"""The browser approval path, exercised at the service level.

The HTTP route is a thin wrapper over these two calls, so this is where
the behaviour can be proved without a browser or a fastapi install.

What matters: an engagement must *wait* for a human, the console must be
able to see it waiting, and the decision must be attributable.
"""

import asyncio
from pathlib import Path

from aegis.runtime.config import SystemConfig
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.service import AegisService


def _close_intruder(name: str = "live") -> Scenario:
    """An uncooperative contact already inside the protected airspace."""

    return Scenario(
        name=name,
        description="intruder inside the zone, close to the interceptor",
        duration_s=30.0,
        targets=[
            SimTarget(
                name="contact-1",
                label="drone",
                position=(150.0, 100.0, 70.0),
                velocity=(-6.0, -4.0, 0.0),
            )
        ],
    )


def _service(tmp_path) -> AegisService:
    return AegisService(
        config=SystemConfig.from_file(
            Path("configs/runtime.json")
        ),
        database_path=tmp_path / "console.db",
        config_path="configs/runtime.json",
        scenario_factory=lambda name: _close_intruder(name),
    )


async def _wait_for_pending(service, timeout_s: float = 15.0):
    """Poll the console snapshot until something asks for a human."""

    deadline = asyncio.get_running_loop().time() + timeout_s

    while asyncio.get_running_loop().time() < deadline:
        snapshot = await service.snapshot()

        if snapshot.get("pending"):
            return snapshot["pending"]

        await asyncio.sleep(0.1)

    return []


async def test_an_engagement_waits_for_a_human_and_is_attributed(
    tmp_path,
):
    service = _service(tmp_path)

    await service.start_session(
        scenario="live",
        mode="supervised",
        duration_s=30.0,
        operator="none",  # nobody approves automatically
        designate="zone",  # Aegis proposes; a human decides
    )

    try:
        pending = await _wait_for_pending(service)

        assert pending, (
            "the engagement should have been held for a human, "
            "not approved automatically"
        )

        entry = pending[0]

        assert entry["engagement_id"]
        assert entry["track_id"]
        assert entry["seconds_remaining"] > 0.0

        result = service.approve(
            entry["engagement_id"], operator="alice"
        )

        assert result["state"] == "approved"

        # the decision is attributable, in the session's own record
        events = service.list_events(service.session_id)

        approval = [
            event
            for event in events
            if event["event"] == "approved"
        ]

        assert approval, f"no approval event in {events}"
        assert "alice" in approval[0]["detail"]

        # and it is no longer waiting
        assert await _wait_for_pending(service, timeout_s=0.5) == []

    finally:
        await service.shutdown()


async def test_a_denial_is_recorded_too(tmp_path):
    service = _service(tmp_path)

    await service.start_session(
        scenario="live",
        mode="supervised",
        duration_s=30.0,
        operator="none",
        designate="zone",
    )

    try:
        pending = await _wait_for_pending(service)

        assert pending

        result = service.deny(
            pending[0]["engagement_id"], operator="bob"
        )

        assert result["state"] == "aborted"

        events = service.list_events(service.session_id)

        denial = [
            event for event in events if event["event"] == "denied"
        ]

        assert denial
        assert "bob" in denial[0]["detail"]

    finally:
        await service.shutdown()
