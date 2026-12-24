"""Service layer for a supervised Aegis session.

:class:`AegisService` owns one running simulator and exposes the state and
commands an operator console needs: start a session, read a snapshot,
approve or deny an engagement, and stop everything.

It deliberately has no web-framework dependency, so the whole supervision
loop is testable without an HTTP server. The API routes are a thin shell
over this class.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aegis.core.types import IffStatus, TrackStatus
from aegis.runtime.config import SystemConfig
from aegis.runtime.scenario import Scenario, get_scenario
from aegis.runtime.simulator import (
    DESIGNATION_POLICIES,
    MODES,
    OPERATOR_POLICIES,
    SimulationReport,
    SimulationRunner,
)
from aegis.storage.session_repository import (
    SessionRepository,
    utc_now,
)

logger = logging.getLogger(__name__)

# How often the supervisor drains the runner into the database.
PERSIST_INTERVAL_S = 0.2

SERVICE_STATES = ("idle", "running", "completed", "stopped", "failed")


class ServiceError(Exception):
    """Base class for operator-facing service errors."""


class SessionAlreadyRunning(ServiceError):
    """Raised when a session is requested while one is active."""


class NoActiveSession(ServiceError):
    """Raised when a command needs a running session and none exists."""


class UnknownEngagement(ServiceError):
    """Raised when an engagement id is not known."""


class OperatorCommandRejected(ServiceError):
    """An operator command was refused; nothing changed."""

    def __init__(self, reason: str, detail: dict | None = None):
        self.reason = reason
        self.detail = detail or {}
        super().__init__(reason)


class AegisService:
    """Supervise one simulated session at a time."""

    def __init__(
        self,
        config: SystemConfig,
        database_path: Path,
        config_path: str | None = None,
        scenario_factory: Callable[
            [str], Scenario
        ] = get_scenario,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self._scenario_factory = scenario_factory

        self.repository = SessionRepository(database_path)
        self.repository.initialize()

        self._runner: SimulationRunner | None = None
        self._session_task: asyncio.Task | None = None
        self._persist_task: asyncio.Task | None = None
        self._session_id: str | None = None
        self._state = "idle"
        self._report: SimulationReport | None = None
        self._stop_requested = False
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # status
    # ------------------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def runner(self) -> SimulationRunner | None:
        return self._runner

    @property
    def is_running(self) -> bool:
        return self._state == "running"

    # ------------------------------------------------------------------
    # session lifecycle
    # ------------------------------------------------------------------

    async def start_session(
        self,
        scenario: str = "intruder",
        mode: str = "supervised",
        duration_s: float = 60.0,
        operator: str = "none",
        designate: str = "none",
    ) -> dict[str, Any]:
        """Start a session and begin persisting it."""

        async with self._lock:
            if self.is_running:
                raise SessionAlreadyRunning(
                    "a session is already running"
                )

            if mode not in MODES:
                raise ServiceError(
                    f"unknown mode {mode!r}: {', '.join(MODES)}"
                )

            if operator not in OPERATOR_POLICIES:
                raise ServiceError(
                    f"unknown operator policy {operator!r}: "
                    f"{', '.join(OPERATOR_POLICIES)}"
                )

            if designate not in DESIGNATION_POLICIES:
                raise ServiceError(
                    f"unknown designation policy {designate!r}: "
                    f"{', '.join(DESIGNATION_POLICIES)}"
                )

            if duration_s <= 0:
                raise ServiceError("duration_s must be positive")

            script = self._scenario_factory(scenario)

            runner = SimulationRunner(
                scenario=script,
                mode=mode,
                operator=operator,
                designate=designate,
                config=self.config,
            )

            session_id = self._new_session_id()

            self.repository.create_session(
                session_id=session_id,
                scenario=scenario,
                mode=mode,
                operator=operator,
                designate=designate,
                config_path=self.config_path,
                config_sha256=self._config_fingerprint(),
            )

            self._runner = runner
            self._session_id = session_id
            self._report = None
            self._stop_requested = False
            self._state = "running"

            self._session_task = asyncio.create_task(
                self._supervise(
                    runner=runner,
                    session_id=session_id,
                    duration_s=duration_s,
                )
            )

        logger.info(
            "session %s started: %s in %s mode for %.0f s",
            session_id,
            scenario,
            mode,
            duration_s,
        )

        return self.repository.get_session(session_id) or {}

    async def _supervise(
        self,
        runner: SimulationRunner,
        session_id: str,
        duration_s: float,
    ) -> None:
        """Run the session and persist its progress."""

        persist = asyncio.create_task(
            self._persist_loop(runner, session_id)
        )
        self._persist_task = persist

        status = "completed"

        try:
            self._report = await runner.run(duration_s)

            if self._stop_requested:
                status = "stopped"

        except asyncio.CancelledError:
            status = "stopped"
            raise

        except Exception:  # noqa: BLE001 - a session must not kill the service
            status = "failed"
            logger.exception(
                "session %s failed", session_id
            )

        finally:
            persist.cancel()

            try:
                await persist
            except asyncio.CancelledError:
                pass

            self._persist_now(runner, session_id)

            self.repository.finish_session(
                session_id=session_id,
                status=status,
                finished_at_utc=utc_now(),
            )

            self._state = status
            self._session_task = None
            self._persist_task = None

            logger.info(
                "session %s finished: %s", session_id, status
            )

    # ------------------------------------------------------------------
    # persistence loop
    # ------------------------------------------------------------------

    async def _persist_loop(
        self,
        runner: SimulationRunner,
        session_id: str,
    ) -> None:
        seen_tracks: dict[str, tuple[str, str]] = {}
        seen_engagements: set[str] = set()

        while True:
            await asyncio.sleep(PERSIST_INTERVAL_S)
            self._drain(
                runner,
                session_id,
                seen_tracks,
                seen_engagements,
            )

    def _persist_now(
        self,
        runner: SimulationRunner,
        session_id: str,
    ) -> None:
        self._drain(runner, session_id, {}, set())

    def _drain(
        self,
        runner: SimulationRunner,
        session_id: str,
        seen_tracks: dict[str, tuple[str, str]],
        seen_engagements: set[str],
    ) -> None:
        try:
            self._drain_tracks(runner, session_id, seen_tracks)
            self._drain_engagements(
                runner, session_id, seen_engagements
            )

        except Exception:  # noqa: BLE001 - persistence must not stop a run
            logger.exception(
                "could not persist session %s", session_id
            )

    def _drain_tracks(
        self,
        runner: SimulationRunner,
        session_id: str,
        seen: dict[str, tuple[str, str]],
    ) -> None:
        for track_id, track in (
            runner.components.track_manager.tracks.items()
        ):
            current = (track.iff_status.value, track.status.value)
            previous = seen.get(track_id)

            def record(event: str) -> None:
                self.repository.record_track_event(
                    session_id=session_id,
                    track_id=track_id,
                    event=event,
                    iff_status=track.iff_status.value,
                    threat_level=track.threat_level.name,
                    threat_score=track.threat_score,
                )

            if previous is None:
                if track.iff_status is IffStatus.HOSTILE:
                    record("designated")
                if track.status is TrackStatus.CONFIRMED:
                    record("confirmed")

            else:
                if (
                    previous[0] != current[0]
                    and track.iff_status is IffStatus.HOSTILE
                ):
                    record("designated")

                if previous[1] != current[1]:
                    if track.status is TrackStatus.CONFIRMED:
                        record("confirmed")
                    elif track.status is TrackStatus.DELETED:
                        record("deleted")

            seen[track_id] = current

    def _drain_engagements(
        self,
        runner: SimulationRunner,
        session_id: str,
        seen: set[str],
    ) -> None:
        engagements = runner.components.engagements

        for record in engagements.all_records():
            self.repository.upsert_engagement(
                session_id, record
            )

            if record.engagement_id in seen:
                continue

            seen.add(record.engagement_id)

            self.repository.record_track_event(
                session_id=session_id,
                track_id=record.track_id,
                event="engaged",
                detail=(
                    f"{record.engagement_id}: "
                    f"{record.countermeasure.value} via "
                    f"{record.interceptor_id}"
                ),
            )

    # ------------------------------------------------------------------
    # snapshot
    # ------------------------------------------------------------------

    async def snapshot(self) -> dict[str, Any]:
        """Return everything an operator console needs to render."""

        runner = self._runner

        if runner is None:
            return {
                "state": self._state,
                "session_id": self._session_id,
                "scenario": None,
                "mode": None,
                "operator": None,
                "elapsed_s": 0.0,
                "cycles": 0,
                "health": {"healthy": True, "unhealthy": []},
                "tracks": [],
                "fleet": [],
                "engagements": [],
                "metrics": None,
                "pending_approvals": 0,
                "pending": [],
            }

        tracks = []

        for track in runner.components.track_manager.get_active_tracks():
            tracks.append(
                {
                    "track_id": track.track_id,
                    "status": track.status.value,
                    "label": track.label,
                    "iff": track.iff_status.value,
                    "threat_level": track.threat_level.name,
                    "threat_score": round(track.threat_score, 3),
                    "position": {
                        "x": round(track.x, 1),
                        "y": round(track.y, 1),
                        "z": round(track.z, 1),
                    },
                    "velocity": {
                        "vx": round(track.vx, 1),
                        "vy": round(track.vy, 1),
                        "vz": round(track.vz, 1),
                    },
                    "observations": track.observation_count,
                    "locked_by": runner.operator_intents.locked_by(
                        track.track_id
                    ),
                    "sensors": sorted(track.contributing_sensors),
                    "engagement_state": (
                        None
                        if track.engagement_state is None
                        else track.engagement_state.value
                    ),
                    "interceptor": track.assigned_interceptor_id,
                }
            )

        tracks.sort(key=lambda item: -item["threat_score"])

        fleet = []

        for drone_id, drone in runner.components.drones.items():
            telemetry = await drone.get_telemetry()

            fleet.append(
                {
                    "drone_id": drone_id,
                    "role": drone.role.value,
                    "state": telemetry.state.value,
                    "position": {
                        "x": round(telemetry.x, 1),
                        "y": round(telemetry.y, 1),
                        "z": round(telemetry.z, 1),
                    },
                    "battery_pct": round(telemetry.battery_pct, 1),
                }
            )

        engagements = []

        for record in (
            runner.components.engagements.all_records()
        ):
            engagements.append(
                {
                    "engagement_id": record.engagement_id,
                    "track_id": record.track_id,
                    "interceptor_id": record.interceptor_id,
                    "countermeasure": record.countermeasure.value,
                    "state": record.state.value,
                    "result_summary": record.result_summary,
                }
            )

        health = runner.runtime.health

        return {
            "state": self._state,
            "session_id": self._session_id,
            "operator_name": (
                os.environ.get("AEGIS_OPERATOR_NAME") or None
            ),
            "intents": runner.operator_intents.intents(),
            "scenario": runner.scenario.name,
            "mode": runner.mode,
            "operator": runner.operator,
            "elapsed_s": round(
                runner.runtime.uptime_seconds, 1
            ),
            "cycles": runner.runtime.cycle_count,
            "health": {
                "healthy": health.is_healthy,
                "unhealthy": [
                    component.component_id
                    for component in health.get_unhealthy()
                ],
            },
            "tracks": tracks,
            "fleet": fleet,
            "engagements": engagements,
            "metrics": runner.metrics.build().to_dict(),
            "pending_approvals": len(
                runner.operator_console.get_pending()
            ),
            "pending": [
                {
                    "engagement_id": pending.engagement_id,
                    "track_id": pending.track_id,
                    "interceptor_id": pending.interceptor_id,
                    "seconds_remaining": max(
                        0.0,
                        round(
                            pending.timeout_at_utc - time.time(), 1
                        ),
                    ),
                }
                for pending in runner.operator_console.get_pending()
            ],
        }

    # ------------------------------------------------------------------
    # operator commands
    # ------------------------------------------------------------------

    def _require_runner(self) -> SimulationRunner:
        if self._runner is None or not self.is_running:
            raise NoActiveSession("no session is running")

        return self._runner

    def approve(
        self, engagement_id: str, operator: str = "console"
    ) -> dict[str, Any]:
        runner = self._require_runner()

        if runner.components.engagements.get(engagement_id) is None:
            raise UnknownEngagement(
                f"unknown engagement {engagement_id!r}"
            )

        runner.operator_console.approve(engagement_id, operator)
        self._record_decision(engagement_id, "approved", operator)

        logger.warning(
            "operator %s approved engagement %s",
            operator,
            engagement_id,
        )

        return {
            "engagement_id": engagement_id,
            "state": "approved",
        }

    def deny(
        self, engagement_id: str, operator: str = "console"
    ) -> dict[str, Any]:
        runner = self._require_runner()

        if runner.components.engagements.get(engagement_id) is None:
            raise UnknownEngagement(
                f"unknown engagement {engagement_id!r}"
            )

        runner.operator_console.deny(engagement_id)
        self._record_decision(engagement_id, "denied", operator)

        logger.warning(
            "operator %s denied engagement %s",
            operator,
            engagement_id,
        )

        return {
            "engagement_id": engagement_id,
            "state": "aborted",
        }

    def _record_decision(
        self, engagement_id: str, decision: str, operator: str
    ) -> None:
        """Write who decided what, into the session's audit trail.

        An approval that cannot be attributed to a named person is not a
        human-in-the-loop decision, it is an anonymous one.
        """

        if self._session_id is None or self._runner is None:
            return

        record = self._runner.components.engagements.get(
            engagement_id
        )

        self.repository.record_track_event(
            session_id=self._session_id,
            track_id=(
                record.track_id if record is not None else "unknown"
            ),
            event=decision,
            detail=f"{engagement_id} {decision} by {operator}",
        )

    # ------------------------------------------------------------------
    # operator intent
    # ------------------------------------------------------------------

    async def investigate(
        self, track_id: str, drone_id: str | None = None, operator: str = ""
    ) -> dict[str, Any]:
        """Send a sentinel to look at a track."""

        return await self._operator(
            "investigate", track_id, drone_id=drone_id, operator=operator
        )

    async def lock(self, track_id: str, operator: str = "") -> dict[str, Any]:
        """Declare a track hostile as an operator decision."""

        return await self._operator("lock", track_id, operator=operator)

    async def unlock(self, track_id: str, operator: str = "") -> dict[str, Any]:
        return await self._operator("unlock", track_id, operator=operator)

    async def engage(
        self, track_id: str, drone_id: str | None = None, operator: str = ""
    ) -> dict[str, Any]:
        """Send an interceptor after a locked track."""

        return await self._operator(
            "engage", track_id, drone_id=drone_id, operator=operator
        )

    async def clear(self, track_id: str, operator: str = "") -> dict[str, Any]:
        return await self._operator("clear", track_id, operator=operator)

    async def _operator(
        self,
        kind: str,
        track_id: str,
        *,
        drone_id: str | None = None,
        operator: str = "",
    ) -> dict[str, Any]:
        from aegis.runtime.operator import CommandKind, OperatorCommand

        runner = self._require_runner()

        outcome = await runner.operator_intents.command(
            OperatorCommand(
                kind=CommandKind(kind),
                track_id=track_id,
                operator=operator,
                drone_id=drone_id,
                created_at_utc=time.time(),
            ),
            runner.components.track_manager.tracks,
        )

        if not outcome.accepted:
            logger.warning(
                "operator command %s on %s refused: %s",
                kind,
                track_id,
                outcome.reason,
            )
            raise OperatorCommandRejected(
                outcome.reason, outcome.detail
            )

        if self._session_id is not None:
            self.repository.record_track_event(
                session_id=self._session_id,
                track_id=track_id,
                event=kind,
                detail=f"{kind} by {operator}",
            )

        return {
            "track_id": track_id,
            "command": kind,
            "operator": operator,
            **outcome.detail,
        }

    async def emergency_stop(self) -> dict[str, Any]:
        """Abort every engagement and stop the runtime."""

        async with self._lock:
            runner = self._runner

            if runner is None or not self.is_running:
                raise NoActiveSession("no session is running")

            aborted = runner.engagement_callback.kill_all()
            self._stop_requested = True

            await runner.runtime.stop()

            logger.warning(
                "emergency stop: %d engagements aborted", aborted
            )

            return {
                "session_id": self._session_id,
                "aborted_engagements": aborted,
            }

    # ------------------------------------------------------------------
    # history
    # ------------------------------------------------------------------

    def list_sessions(self, limit: int = 50) -> list[dict]:
        return self.repository.list_sessions(limit=limit)

    def get_session(self, session_id: str) -> dict | None:
        return self.repository.get_session(session_id)

    def list_engagements(self, session_id: str) -> list[dict]:
        return self.repository.list_engagements(session_id)

    def list_events(
        self, session_id: str, limit: int = 200
    ) -> list[dict]:
        return self.repository.list_track_events(
            session_id, limit=limit
        )

    # ------------------------------------------------------------------
    # shutdown
    # ------------------------------------------------------------------

    async def shutdown(self) -> None:
        """Stop the session, if any, and wait for it to finish."""

        if self._session_task is not None:
            self._stop_requested = True
            self._session_task.cancel()

            try:
                await self._session_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

        self._state = "stopped"

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _new_session_id() -> str:
        stamp = datetime.now(timezone.utc).strftime(
            "%Y%m%dT%H%M%S"
        )
        return f"S-{stamp}-{uuid.uuid4().hex[:6]}"

    def _config_fingerprint(self) -> str | None:
        if self.config_path is None:
            return None

        path = Path(self.config_path)

        if not path.is_file():
            return None

        return hashlib.sha256(path.read_bytes()).hexdigest()
