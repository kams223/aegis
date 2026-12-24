"""The operator workflow, exercised through the service.

The scenario runs with every automatic policy disabled: `operator="none"`
and `designate="none"`. Anything that happens below was asked for by a
person, which is the point of the test.
"""

import asyncio
from pathlib import Path

import pytest

from aegis.runtime.config import SystemConfig
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.service import (
    AegisService,
    OperatorCommandRejected,
)


def _close_intruder(name: str = "live") -> Scenario:
    return Scenario(
        name=name,
        description="intruder inside the zone",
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


async def _refusal(call) -> str:
    """Run a command expected to be refused; return its reason."""

    try:
        result = call()
        if asyncio.iscoroutine(result):
            await result
    except OperatorCommandRejected as error:
        return error.reason

    raise AssertionError("the command was not refused")


def _service(tmp_path) -> AegisService:
    return AegisService(
        config=SystemConfig.from_file(
            Path("configs/runtime.json")
        ),
        database_path=tmp_path / "operator.db",
        config_path="configs/runtime.json",
        scenario_factory=lambda name: _close_intruder(name),
    )


async def _start(service) -> None:
    await service.start_session(
        scenario="live",
        mode="supervised",
        duration_s=30.0,
        operator="none",  # nobody approves automatically
        designate="none",  # Aegis designates nothing on its own
    )


async def _wait_for_track(service, timeout_s: float = 15.0):
    deadline = asyncio.get_running_loop().time() + timeout_s

    while asyncio.get_running_loop().time() < deadline:
        snapshot = await service.snapshot()

        if snapshot["tracks"]:
            return snapshot["tracks"][0]

        await asyncio.sleep(0.1)

    return None


async def test_nothing_is_designated_or_engaged_automatically(tmp_path):
    service = _service(tmp_path)
    await _start(service)

    try:
        track = await _wait_for_track(service)

        assert track is not None
        assert track["iff"] == "unknown"
        assert track["locked_by"] is None
        assert (await service.snapshot())["engagements"] == []
        assert (await service.snapshot())["pending"] == []

    finally:
        await service.shutdown()


async def test_investigate_lock_then_engage(tmp_path):
    service = _service(tmp_path)
    await _start(service)

    try:
        track = await _wait_for_track(service)
        assert track is not None
        track_id = track["track_id"]

        # 1. human sends a sentinel to look
        result = await service.investigate(
            track_id, operator="alice"
        )
        assert result["command"] == "investigate"
        assert result["drone_id"] == "sentinel_01"

        # 2. human declares it hostile
        locked = await service.lock(track_id, operator="alice")
        assert locked["iff"] == "hostile"

        snapshot = await service.snapshot()
        entry = next(
            t for t in snapshot["tracks"] if t["track_id"] == track_id
        )
        assert entry["locked_by"] == "alice"
        assert entry["iff"] == "hostile"

        # 3. human sends the interceptor
        engaged = await service.engage(track_id, operator="alice")
        assert engaged["drone_id"] == "interceptor_01"
        assert engaged["engagement_id"]

        snapshot = await service.snapshot()
        states = [e["state"] for e in snapshot["engagements"]]

        assert "approved" in states or "in_progress" in states or (
            "success" in states
        )

        # 4. every step is auditable, with the operator named
        events = service.list_events(service.session_id)
        by_kind = {}

        for event in events:
            by_kind.setdefault(event["event"], []).append(event)

        assert "investigate" in by_kind
        assert "lock" in by_kind
        assert "engage" in by_kind
        assert "alice" in by_kind["lock"][0]["detail"]

    finally:
        await service.shutdown()


async def test_clear_releases_the_engagement(tmp_path):
    service = _service(tmp_path)
    await _start(service)

    try:
        track = await _wait_for_track(service)
        track_id = track["track_id"]

        await service.lock(track_id, operator="alice")
        await service.engage(track_id, operator="alice")

        cleared = await service.clear(track_id, operator="alice")

        assert cleared["command"] == "clear"

        snapshot = await service.snapshot()

        assert snapshot["intents"] == []

    finally:
        await service.shutdown()


async def test_an_anonymous_operator_cannot_command(tmp_path):
    service = _service(tmp_path)
    await _start(service)

    try:
        track = await _wait_for_track(service)

        reason = await _refusal(
            lambda: service.lock(track["track_id"], operator="")
        )

        assert reason == "ANONYMOUS_OPERATOR"

    finally:
        await service.shutdown()


async def test_an_unknown_track_is_refused(tmp_path):
    service = _service(tmp_path)
    await _start(service)

    try:
        reason = await _refusal(
            lambda: service.lock("T-does-not-exist", operator="alice")
        )

        assert reason == "UNKNOWN_TRACK"

    finally:
        await service.shutdown()


async def test_engaging_without_a_lock_is_refused(tmp_path):
    service = _service(tmp_path)
    await _start(service)

    try:
        track = await _wait_for_track(service)

        reason = await _refusal(
            lambda: service.engage(track["track_id"], operator="alice")
        )

        assert reason == "NOT_LOCKED"

    finally:
        await service.shutdown()
