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
import base64
import hashlib
import logging
import math
import os
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aegis.core.types import IffStatus, TrackStatus
from aegis.fleet.fleet_manager import TaskType
from aegis.fleet.models import GuidancePhase
from aegis.perception.camera_preview import encode_jpeg
from aegis.runtime.config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    SystemConfig,
)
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

CONFIG_PATH_ENV = "AEGIS_CONFIG_PATH"
DEFAULT_SITE_CONFIG_PATH = Path("configs/site.json")
DEFAULT_SESSION_DATABASE_PATH = Path(
    "outputs/data/aegis_runtime_sessions.sqlite3"
)

# How often the supervisor drains the runner into the database.
PERSIST_INTERVAL_S = 0.2

SERVICE_STATES = ("idle", "running", "completed", "stopped", "failed")


# ---------------------------------------------------------------------------
# configuration selection
# ---------------------------------------------------------------------------


def _config_location(
    config_path: str | Path | None,
) -> tuple[Path, str]:
    """Resolve the configuration file and describe where it came from.

    Precedence is explicit argument, ``AEGIS_CONFIG_PATH``, the shipped
    Bamako site when present, and finally the generic runtime config.
    """

    if config_path is not None:
        raw = os.fspath(config_path).strip()

        if not raw:
            raise ValueError("config_path must not be empty")

        path = Path(raw).expanduser()

        if not path.is_file():
            raise FileNotFoundError(
                f"runtime configuration not found: {path} "
                "(explicit config_path)"
            )

        return path, "explicit config_path"

    environment = os.environ.get(CONFIG_PATH_ENV)

    if environment and environment.strip():
        path = Path(environment.strip()).expanduser()

        try:
            present = path.is_file()
        except (OSError, ValueError) as error:
            raise FileNotFoundError(
                f"{CONFIG_PATH_ENV} is not a usable file path: "
                f"{environment!r}: {error}"
            ) from error

        if not present:
            raise FileNotFoundError(
                f"{CONFIG_PATH_ENV} points to a missing runtime "
                f"configuration: {path}"
            )

        return path, CONFIG_PATH_ENV

    if DEFAULT_SITE_CONFIG_PATH.is_file():
        return DEFAULT_SITE_CONFIG_PATH, "default site configuration"

    return (
        Path(DEFAULT_RUNTIME_CONFIG_PATH),
        "default runtime configuration",
    )


def resolve_config_path(
    config_path: str | Path | None = None,
) -> Path:
    """Return the selected runtime configuration path."""

    path, _ = _config_location(config_path)
    return path


def load_runtime_config(
    config_path: str | Path | None = None,
) -> tuple[Path, SystemConfig]:
    """Resolve, load, and validate the selected runtime configuration."""

    path, source = _config_location(config_path)

    try:
        config = SystemConfig.from_file(path)
    except FileNotFoundError as error:
        raise FileNotFoundError(
            f"runtime configuration not found: {path} ({source})"
        ) from error
    except ValueError as error:
        raise ValueError(
            f"invalid runtime configuration at {path} ({source}): "
            f"{error}"
        ) from error

    return path, config


class ServiceError(Exception):
    """Base class for operator-facing service errors."""


class SessionAlreadyRunning(ServiceError):
    """Raised when a session is requested while one is active."""


class NoActiveSession(ServiceError):
    """Raised when a command needs a running session and none exists."""


class UnknownEngagement(ServiceError):
    """Raised when an engagement id is not known."""


class CameraStreamUnavailable(ServiceError):
    """Raised when a vehicle has no camera stream to preview."""


class OperatorCommandRejected(ServiceError):
    """An operator command was refused; nothing changed."""

    def __init__(self, reason: str, detail: dict | None = None):
        self.reason = reason
        self.detail = detail or {}
        super().__init__(reason)


def _zone_payload(zone: Any) -> dict[str, Any]:
    return {
        "name": zone.name,
        "zone_type": zone.zone_type.value,
        "vertices": [
            [float(x), float(y)] for x, y in zone.vertices
        ],
        "min_altitude_m": float(zone.min_altitude_m),
        "max_altitude_m": (
            None
            if math.isinf(float(zone.max_altitude_m))
            else float(zone.max_altitude_m)
        ),
        "allow_designation": bool(zone.allow_designation),
    }


def _threat_payload(
    runner: SimulationRunner | None,
    track_id: str | None,
) -> dict[str, Any] | None:
    if runner is None or track_id is None:
        return None

    track = runner.components.track_manager.tracks.get(track_id)
    if track is None:
        return None

    assessment = getattr(runner, "_assessments", {}).get(track_id)
    factors: dict[str, Any] = {}

    if assessment is not None:
        factors = {
            "classification": {
                "score": round(
                    float(assessment.classification_score), 3
                ),
                "rationale": assessment.classification_rationale,
            },
            "airspace": {
                "score": round(
                    float(assessment.airspace_violation_score), 3
                ),
                "rationale": assessment.airspace_rationale,
            },
            "trajectory": {
                "score": round(
                    float(assessment.trajectory_score), 3
                ),
                "rationale": assessment.trajectory_rationale,
            },
            "size": {
                "score": round(float(assessment.size_score), 3),
                "rationale": "",
            },
            "behavior": {
                "score": round(
                    float(assessment.behavior_score), 3
                ),
                "rationale": "",
            },
        }

    return {
        "track_id": track.track_id,
        "score": round(float(track.threat_score), 3),
        "level": track.threat_level.name,
        "summary": (
            "" if assessment is None else str(assessment.summary)
        ),
        "factors": factors,
    }


class AegisService:
    """Supervise one simulated session at a time."""

    def __init__(
        self,
        config: SystemConfig | None = None,
        database_path: Path | None = None,
        config_path: str | Path | None = None,
        scenario_factory: Callable[
            [str], Scenario
        ] = get_scenario,
    ) -> None:
        if config is None:
            resolved, config = load_runtime_config(config_path)
            config_path = str(resolved)

        if database_path is None:
            database_path = DEFAULT_SESSION_DATABASE_PATH

        self.config = config
        self.config_path = (
            None if config_path is None else str(config_path)
        )
        self._scenario_factory = scenario_factory

        self.repository = SessionRepository(Path(database_path))
        self.repository.initialize()

        self._runner: SimulationRunner | None = None
        self._session_task: asyncio.Task | None = None
        self._persist_task: asyncio.Task | None = None
        self._session_id: str | None = None
        self._state = "idle"
        self._report: SimulationReport | None = None
        self._stop_requested = False
        self._lock = asyncio.Lock()

    @classmethod
    def from_config_path(
        cls,
        config_path: str | Path | None = None,
        database_path: Path | None = None,
        *,
        scenario_factory: Callable[
            [str], Scenario
        ] = get_scenario,
    ) -> "AegisService":
        """Build a service from a path, environment, or site default."""

        return cls(
            config_path=config_path,
            database_path=database_path,
            scenario_factory=scenario_factory,
        )

    # ------------------------------------------------------------------
    # status
    # ------------------------------------------------------------------

    @property
    def site_id(self) -> str | None:
        return self.config.site_id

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

        return self.get_session(session_id) or {}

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

    @staticmethod
    def _camera_pipeline(
        runner: SimulationRunner, drone_id: str
    ) -> Any | None:
        cameras = getattr(
            runner.components, "onboard_cameras", {}
        ) or {}
        pipeline = cameras.get(drone_id)
        if pipeline is not None:
            return pipeline

        drone = runner.components.drones.get(drone_id)
        return getattr(drone, "onboard_camera", None)

    @staticmethod
    def _camera_status(pipeline: Any | None) -> dict[str, Any]:
        if pipeline is None:
            return {
                "active": False,
                "fps": 0.0,
                "last_error": None,
                "detections": [],
            }

        status = getattr(pipeline, "status", None)
        if callable(status):
            result = status()
            if isinstance(result, dict):
                error = result.get("last_error")
                detections = result.get("detections")
                return {
                    "active": bool(result.get("active", False)),
                    "fps": round(
                        float(result.get("fps", 0.0)), 2
                    ),
                    "last_error": (
                        None if error is None else str(error)
                    ),
                    "detections": (
                        list(detections)
                        if isinstance(detections, (list, tuple))
                        else []
                    ),
                }

        records = getattr(pipeline, "detection_records", None)
        detections = (
            list(records()) if callable(records) else []
        )
        error = getattr(pipeline, "last_error", None)

        return {
            "active": bool(
                getattr(pipeline, "active", False)
                or getattr(pipeline, "is_running", False)
            ),
            "fps": round(float(getattr(pipeline, "fps", 0.0)), 2),
            "last_error": None if error is None else str(error),
            "detections": detections,
        }

    @staticmethod
    def _sentinel_lock_state(
        runner: SimulationRunner, drone_id: str
    ) -> tuple[str, str | None]:
        marker = f"{drone_id}_gimbal"

        for track in (
            runner.components.track_manager.tracks.values()
        ):
            if marker in track.contributing_sensors:
                return "locked", track.track_id

        task = runner.components.fleet.get_task(drone_id)

        if (
            task is not None
            and task.task_type is TaskType.INVESTIGATE
        ):
            return "investigating", task.target_id

        return "idle", None

    @staticmethod
    def _guidance_phase(
        runner: SimulationRunner,
        drone: Any,
        drone_id: str,
        role: str,
    ) -> str:
        edge = getattr(drone, "edge_controller", None)

        if getattr(drone, "pilot_override_latched", False) or getattr(
            edge, "pilot_override_latched", False
        ):
            return "pilot_override"

        if role != "interceptor":
            return "idle"

        controller = runner.components.interceptor_controller
        phase = (
            None
            if controller is None
            else controller.guidance_phase.get(drone_id)
        )
        cue = getattr(drone, "terminal_cue", None)

        if phase is GuidancePhase.TERMINAL_HANDOFF:
            if cue is None:
                return "deadman_hold"
            if edge is None or getattr(edge, "state", None) == "ACTIVE":
                return "terminal_handoff"
            return "deadman_hold"

        if phase is GuidancePhase.MID_COURSE:
            return "mid_course"

        if cue is not None:
            return "terminal_handoff"

        return "idle"

    @staticmethod
    def _track_range(
        runner: SimulationRunner,
        telemetry: Any,
        track_id: str | None,
    ) -> float | None:
        if track_id is None:
            return None

        track = runner.components.track_manager.tracks.get(track_id)
        if track is None:
            return None

        distance = math.sqrt(
            (track.x - telemetry.x) ** 2
            + (track.y - telemetry.y) ** 2
            + (track.z - telemetry.z) ** 2
        )
        return round(float(distance), 1)

    def _disconnected_fleet_entry(
        self,
        runner: SimulationRunner,
        drone_id: str,
        role: str,
        controller: Any,
        error: ConnectionError,
    ) -> dict[str, Any]:
        """Describe a vehicle whose adapter cannot currently be reached."""

        camera_pipeline = self._camera_pipeline(runner, drone_id)

        return {
            "drone_id": drone_id,
            "role": role,
            "connected": False,
            "state": "disconnected",
            "position": {"x": 0.0, "y": 0.0, "z": 0.0},
            "x": 0.0,
            "y": 0.0,
            "z": 0.0,
            "battery_pct": 0.0,
            "authority": (
                runner.components.authority.get(drone_id).value
            ),
            "flight_mode": "DISCONNECTED",
            "guidance_phase": "idle",
            "target_track_id": None,
            "target_range_m": None,
            "handoff_range_m": (
                float(controller.handoff_range_for(drone_id))
                if role == "interceptor" and controller is not None
                else None
            ),
            "engagement_range_m": (
                float(controller.engagement_range_m)
                if role == "interceptor" and controller is not None
                else None
            ),
            "sentinel_lock_state": None,
            "camera_status": self._camera_status(camera_pipeline),
            "error": str(error),
        }

    async def snapshot(self) -> dict[str, Any]:
        """Return everything an operator console needs to render."""

        runner = self._runner

        if runner is None:
            return {
                "state": self._state,
                "session_id": self._session_id,
                "site_id": self.site_id,
                "config_path": self.config_path,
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
                "operating_volume": (
                    _zone_payload(self.config.operating_volume)
                    if self.config.operating_volume is not None
                    else None
                ),
                "geofences": [
                    _zone_payload(zone)
                    for zone in self.config.geofences
                ],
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
                    "covariance": {
                        "position": {
                            "x": round(track.var_x, 2),
                            "y": round(track.var_y, 2),
                            "z": round(track.var_z, 2),
                        },
                        "velocity": {
                            "x": round(track.var_vx, 2),
                            "y": round(track.var_vy, 2),
                            "z": round(track.var_vz, 2),
                        },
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
        controller = runner.components.interceptor_controller

        for drone_id, drone in runner.components.drones.items():
            role = drone.role.value

            try:
                telemetry = await drone.get_telemetry()
            except ConnectionError as error:
                fleet.append(
                    self._disconnected_fleet_entry(
                        runner,
                        drone_id,
                        role,
                        controller,
                        error,
                    )
                )
                continue

            task = runner.components.fleet.get_task(drone_id)

            sentinel_lock: str | None = None
            lock_track_id: str | None = None

            if role == "sentinel":
                sentinel_lock, lock_track_id = (
                    self._sentinel_lock_state(runner, drone_id)
                )

            if role == "sentinel" and sentinel_lock == "locked":
                target_track_id = lock_track_id
            elif task is not None:
                target_track_id = task.target_id
            elif role == "interceptor":
                cue = getattr(drone, "terminal_cue", None)
                target_track_id = (
                    cue.track_id if cue is not None else None
                )
            else:
                target_track_id = None

            flight_mode = getattr(drone, "flight_mode", None)
            if not flight_mode:
                edge = getattr(drone, "edge_controller", None)
                active_edge = (
                    getattr(edge, "state", None) == "ACTIVE"
                    or getattr(drone, "terminal_cue", None) is not None
                )
                flight_mode = (
                    "OFFBOARD" if active_edge else "AUTO.LOITER"
                )

            camera_pipeline = self._camera_pipeline(
                runner, drone_id
            )

            fleet.append(
                {
                    "drone_id": drone_id,
                    "role": role,
                    "connected": True,
                    "state": telemetry.state.value,
                    "position": {
                        "x": round(telemetry.x, 1),
                        "y": round(telemetry.y, 1),
                        "z": round(telemetry.z, 1),
                    },
                    "x": round(telemetry.x, 1),
                    "y": round(telemetry.y, 1),
                    "z": round(telemetry.z, 1),
                    "battery_pct": round(telemetry.battery_pct, 1),
                    "authority": (
                        runner.components.authority.get(
                            drone_id
                        ).value
                    ),
                    "flight_mode": flight_mode,
                    "guidance_phase": self._guidance_phase(
                        runner, drone, drone_id, role
                    ),
                    "target_track_id": target_track_id,
                    "target_range_m": self._track_range(
                        runner, telemetry, target_track_id
                    ),
                    "handoff_range_m": (
                        float(
                            controller.handoff_range_for(
                                drone_id
                            )
                        )
                        if role == "interceptor"
                        and controller is not None
                        else None
                    ),
                    "engagement_range_m": (
                        float(controller.engagement_range_m)
                        if role == "interceptor"
                        and controller is not None
                        else None
                    ),
                    "sentinel_lock_state": sentinel_lock,
                    "camera_status": self._camera_status(
                        camera_pipeline
                    ),
                }
            )

        engagements = []

        for record in (
            runner.components.engagements.all_records()
        ):
            threat = _threat_payload(runner, record.track_id)
            engagements.append(
                {
                    "engagement_id": record.engagement_id,
                    "track_id": record.track_id,
                    "interceptor_id": record.interceptor_id,
                    "countermeasure": record.countermeasure.value,
                    "state": record.state.value,
                    "result_summary": record.result_summary,
                    "threat": threat,
                    "threat_score": (
                        None if threat is None else threat["score"]
                    ),
                    "threat_level": (
                        None if threat is None else threat["level"]
                    ),
                    "threat_rationale": (
                        None if threat is None else threat["summary"]
                    ),
                    "threat_factors": (
                        None if threat is None else threat["factors"]
                    ),
                }
            )

        health = runner.runtime.health
        pending_items = []

        for pending in runner.operator_console.get_pending():
            record = runner.components.engagements.get(
                pending.engagement_id
            )
            threat = _threat_payload(runner, pending.track_id)
            pending_items.append(
                {
                    "engagement_id": pending.engagement_id,
                    "track_id": pending.track_id,
                    "interceptor_id": pending.interceptor_id,
                    "countermeasure": (
                        None
                        if record is None
                        else record.countermeasure.value
                    ),
                    "seconds_remaining": max(
                        0.0,
                        round(
                            pending.timeout_at_utc - time.time(), 1
                        ),
                    ),
                    "threat": threat,
                    "threat_score": (
                        None if threat is None else threat["score"]
                    ),
                    "threat_level": (
                        None if threat is None else threat["level"]
                    ),
                    "threat_rationale": (
                        None if threat is None else threat["summary"]
                    ),
                    "threat_factors": (
                        None if threat is None else threat["factors"]
                    ),
                }
            )

        return {
            "state": self._state,
            "session_id": self._session_id,
            "site_id": self.site_id,
            "config_path": self.config_path,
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
            "pending_approvals": len(pending_items),
            "pending": pending_items,
            "operating_volume": (
                _zone_payload(runner.config.operating_volume)
                if runner.config.operating_volume is not None
                else None
            ),
            "geofences": [
                _zone_payload(zone)
                for zone in runner.config.geofences
            ],
        }

    # ------------------------------------------------------------------
    # camera preview
    # ------------------------------------------------------------------

    async def camera_frame(
        self,
        drone_id: str,
        *,
        metadata: bool = False,
    ) -> dict[str, Any]:
        """Return the latest camera preview for *drone_id*.

        The default is an annotated JPEG. ``metadata=True`` returns the
        detection metadata together with a base64 preview so a browser
        can draw its own overlay without a second round trip.
        """

        runner = self._runner
        if runner is None:
            raise CameraStreamUnavailable(
                f"no camera stream available for vehicle {drone_id!r}"
            )

        pipeline = self._camera_pipeline(runner, drone_id)
        if pipeline is None:
            raise CameraStreamUnavailable(
                f"no camera stream available for vehicle {drone_id!r}"
            )

        frame = getattr(pipeline, "latest_frame", None)
        if frame is None:
            raise CameraStreamUnavailable(
                f"camera for vehicle {drone_id!r} has not produced a frame yet"
            )

        records = getattr(pipeline, "detection_records", None)
        detections = (
            list(records()) if callable(records) else []
        )
        camera = self._camera_status(pipeline)
        image = getattr(frame, "image", frame)
        shape = getattr(image, "shape", None)
        width = int(shape[1]) if shape is not None and len(shape) > 1 else None
        height = int(shape[0]) if shape is not None and len(shape) > 0 else None

        try:
            if metadata:
                preview = encode_jpeg(
                    frame, annotate=False
                )
                encoded = base64.b64encode(preview).decode(
                    "ascii"
                )
                return {
                    "content_type": "application/json",
                    "drone_id": drone_id,
                    "image_base64": encoded,
                    "preview_base64": encoded,
                    "media_type": "image/jpeg",
                    "width": width,
                    "height": height,
                    "camera": camera,
                    "detections": detections,
                }

            content = encode_jpeg(
                frame, detections, annotate=True
            )
        except (RuntimeError, ValueError) as error:
            raise CameraStreamUnavailable(
                f"camera preview for vehicle {drone_id!r} is unavailable: {error}"
            ) from error

        return {
            "content_type": "image/jpeg",
            "content": content,
            "drone_id": drone_id,
            "camera": camera,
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
        return [
            self._session_payload(record)
            for record in self.repository.list_sessions(limit=limit)
            if record is not None
        ]

    def get_session(self, session_id: str) -> dict | None:
        return self._session_payload(
            self.repository.get_session(session_id)
        )

    def _session_payload(
        self, record: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if record is None:
            return None

        payload = dict(record)
        payload.setdefault("site_id", self.site_id)

        if payload.get("config_path") is None:
            payload["config_path"] = self.config_path

        return payload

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
