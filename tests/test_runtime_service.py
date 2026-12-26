"""Tests for the supervised service layer.

These exercise the real simulator through the service, so they are the
closest thing to an end-to-end session test that runs without an HTTP
server. Durations are kept short.
"""

import asyncio
from pathlib import Path

import pytest

from aegis.runtime.config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    SystemConfig,
)
from aegis.runtime.scenario import Scenario, SimTarget
from aegis.runtime.service import (
    AegisService,
    NoActiveSession,
    SessionAlreadyRunning,
    UnknownEngagement,
)


def _config() -> SystemConfig:
    return SystemConfig.from_file(DEFAULT_RUNTIME_CONFIG_PATH)


def _close_scenario(name: str) -> Scenario:
    """An uncooperative contact already inside the zone."""

    return Scenario(
        name=name,
        description="intruder inside the zone, close to the interceptor",
        duration_s=8.0,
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
        config=_config(),
        database_path=tmp_path / "sessions.sqlite3",
        config_path=str(DEFAULT_RUNTIME_CONFIG_PATH),
        scenario_factory=_close_scenario,
    )


async def _wait_until(predicate, timeout=20.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout

    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)

    return False


# ---------------------------------------------------------------------------
# session lifecycle
# ---------------------------------------------------------------------------


async def test_start_session_is_recorded(tmp_path):
    service = _service(tmp_path)

    try:
        session = await service.start_session(
            scenario="intruder",
            mode="advisory",
            duration_s=2.0,
        )

        assert service.is_running
        assert session["status"] == "running"
        assert session["scenario"] == "intruder"
        assert session["config_sha256"] is not None

        snapshot = await service.snapshot()

        assert snapshot["state"] == "running"
        assert snapshot["session_id"] == service.session_id
        assert snapshot["scenario"] == "intruder"
        assert snapshot["mode"] == "advisory"

    finally:
        await service.shutdown()


async def test_service_resolves_site_metadata_from_config(
    tmp_path,
):
    service = AegisService.from_config_path(
        Path("configs/site.json"),
        tmp_path / "site-sessions.sqlite3",
    )

    try:
        snapshot = await service.snapshot()

        assert service.site_id == "bamako-range-01"
        assert snapshot["site_id"] == "bamako-range-01"
        assert Path(snapshot["config_path"]) == Path(
            "configs/site.json"
        )
    finally:
        await service.shutdown()


async def test_service_constructor_resolves_environment_config(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv(
        "AEGIS_CONFIG_PATH", str(Path("configs/site.json"))
    )
    service = AegisService(
        database_path=tmp_path / "env-sessions.sqlite3"
    )

    try:
        assert service.site_id == "bamako-range-01"
        assert Path(service.config_path) == Path(
            "configs/site.json"
        )
    finally:
        await service.shutdown()


async def test_session_completes_and_persists(tmp_path):
    service = _service(tmp_path)

    try:
        await service.start_session(
            scenario="intruder",
            mode="advisory",
            duration_s=2.0,
        )

        finished = await _wait_until(
            lambda: service.state == "completed"
        )

        assert finished is True

        session = service.get_session(service.session_id)

        assert session is not None
        assert session["status"] == "completed"
        assert session["finished_at_utc"] is not None

    finally:
        await service.shutdown()


async def test_snapshot_reports_tracks_and_fleet(tmp_path):
    service = _service(tmp_path)

    try:
        await service.start_session(
            scenario="intruder",
            mode="advisory",
            duration_s=3.0,
        )

        tracked = await _wait_until(
            lambda: service.runner is not None
            and len(
                service.runner.components.track_manager.tracks
            )
            > 0
        )
        assert tracked is True

        snapshot = await service.snapshot()

        assert snapshot["tracks"]
        assert snapshot["fleet"]

        roles = {drone["role"] for drone in snapshot["fleet"]}

        assert roles == {"sentinel", "interceptor"}
        assert snapshot["tracks"][0]["track_id"].startswith("T-")

    finally:
        await service.shutdown()


# ---------------------------------------------------------------------------
# engagements
# ---------------------------------------------------------------------------


async def test_engagement_is_persisted(tmp_path):
    service = _service(tmp_path)

    try:
        await service.start_session(
            scenario="intruder",
            mode="supervised",
            duration_s=30.0,
            operator="approve",
            designate="zone",
        )

        session_id = service.session_id
        assert session_id is not None

        # The engagement reaches its terminal state at roughly eight
        # simulated seconds on a fast host. Shared CI runners can
        # execute fewer 10 Hz cycles per wall second, so give the
        # session generous headroom and wait for the terminal state to
        # be written to the store rather than racing a short window.
        def engagement_is_persisted() -> bool:
            rows = service.list_engagements(session_id)
            if not rows or rows[0]["state"] not in {
                "success",
                "failed",
            }:
                return False
            events = {
                event["event"]
                for event in service.list_events(session_id)
            }
            return {"designated", "engaged", "confirmed"} <= events

        persisted = await _wait_until(
            engagement_is_persisted,
            timeout=60.0,
        )
        assert persisted is True

        engagements = service.list_engagements(
            session_id
        )

        assert len(engagements) == 1
        assert engagements[0]["countermeasure"] in {
            "rf_jam",
            "net_capture",
        }
        assert engagements[0]["state"] in {"success", "failed"}

        events = service.list_events(session_id)
        event_names = [event["event"] for event in events]

        assert "designated" in event_names
        assert "engaged" in event_names
        assert "confirmed" in event_names

    finally:
        await service.shutdown()


async def test_approving_an_unknown_engagement_is_rejected(tmp_path):
    service = _service(tmp_path)

    try:
        await service.start_session(
            scenario="intruder",
            mode="supervised",
            duration_s=3.0,
        )

        with pytest.raises(UnknownEngagement):
            service.approve("ENG-9999")

        with pytest.raises(UnknownEngagement):
            service.deny("ENG-9999")

    finally:
        await service.shutdown()


async def test_commands_require_a_running_session(tmp_path):
    service = _service(tmp_path)

    with pytest.raises(NoActiveSession):
        service.approve("ENG-0001")

    with pytest.raises(NoActiveSession):
        await service.emergency_stop()


async def test_second_session_is_rejected(tmp_path):
    service = _service(tmp_path)

    try:
        await service.start_session(
            scenario="intruder",
            mode="advisory",
            duration_s=2.0,
        )

        with pytest.raises(SessionAlreadyRunning):
            await service.start_session(
                scenario="intruder",
                mode="advisory",
                duration_s=2.0,
            )

    finally:
        await service.shutdown()


async def test_emergency_stop_stops_the_session(tmp_path):
    service = _service(tmp_path)

    try:
        await service.start_session(
            scenario="intruder",
            mode="supervised",
            duration_s=30.0,
            operator="approve",
            designate="zone",
        )

        # wait until the contact has been designated and engaged
        engaged = await _wait_until(
            lambda: bool(
                service.runner
                and service.runner.components.engagements.all_records()
            )
        )
        assert engaged is True

        result = await service.emergency_stop()

        assert "aborted_engagements" in result

        stopped = await _wait_until(
            lambda: service.state in {"stopped", "completed"}
        )
        assert stopped is True

        session = service.get_session(service.session_id)

        assert session["status"] in {"stopped", "completed"}
        assert session["finished_at_utc"] is not None

    finally:
        await service.shutdown()
