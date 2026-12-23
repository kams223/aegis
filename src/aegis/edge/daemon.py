"""Standalone companion-computer edge daemon.

The daemon is the bridge between a vehicle-facing MAVLink link, the
onboard camera pipeline, and :class:`EdgeTerminalController`.  It runs a
fixed-rate control loop and acts only while a fresh C2 cue is present,
the autopilot is still in OFFBOARD, link telemetry is fresh, and the
camera pipeline is healthy.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import math
import time
from typing import Any, Callable

from aegis.core.pinhole import (
    DEFAULT_ONBOARD_INTRINSICS,
    PinholeIntrinsics,
)
from aegis.core.types import (
    DroneTelemetry,
    TerminalPursuitCue,
)
from aegis.edge.mavlink_edge_link import (
    DEFAULT_EDGE_CONNECTION,
    EdgeMavlinkLink,
    PyMavlinkEdgeLink,
)
from aegis.edge.terminal_guidance import EdgeTerminalController
from aegis.perception.detector import StubDetector, build_detector
from aegis.perception.onboard_camera import (
    OnboardCameraPipeline,
    PixelDetection,
)
from aegis.perception.simulated_camera import SimulatedOnboardCamera

logger = logging.getLogger(__name__)

DEFAULT_INTRINSICS = "600,600,320,240"


class _MavlinkVehicleAdapter:
    """Adapter that gives EdgeTerminalController a MAVLink velocity sink."""

    def __init__(self, link: Any) -> None:
        self._link = link
        self.commands: list[tuple[float, float, float]] = []

    async def send_velocity_enu(
        self, vx: float, vy: float, vz: float
    ) -> None:
        self.commands.append((vx, vy, vz))

        try:
            result = self._link.send_velocity_enu(vx, vy, vz)
        except TypeError:
            # Some embedders require an explicit yaw argument; the edge
            # controller itself does not choose a yaw setpoint.
            result = self._link.send_velocity_enu(
                vx, vy, vz, None
            )

        if inspect.isawaitable(result):
            await result


def parse_intrinsics(value: str) -> PinholeIntrinsics:
    """Parse ``fx,fy,cx,cy`` or a JSON object/list into intrinsics."""

    text = str(value).strip()

    if not text:
        raise ValueError("intrinsics must not be empty")

    if text.startswith("{"):
        raw = json.loads(text)

        if not isinstance(raw, dict):
            raise ValueError(
                "intrinsics JSON must be an object with fx/fy/cx/cy"
            )

        return PinholeIntrinsics(
            fx=float(raw["fx"]),
            fy=float(raw["fy"]),
            cx=float(raw["cx"]),
            cy=float(raw["cy"]),
        )

    if text.startswith("["):
        raw = json.loads(text)

        if not isinstance(raw, list) or len(raw) != 4:
            raise ValueError(
                "intrinsics JSON list must contain fx,fy,cx,cy"
            )

        fx, fy, cx, cy = (float(item) for item in raw)
        return PinholeIntrinsics(fx=fx, fy=fy, cx=cx, cy=cy)

    parts = [item.strip() for item in text.split(",")]

    if len(parts) != 4:
        raise ValueError(
            "intrinsics must be 'fx,fy,cx,cy' or a JSON object/list"
        )

    fx, fy, cx, cy = (float(item) for item in parts)
    return PinholeIntrinsics(fx=fx, fy=fy, cx=cx, cy=cy)


def _read_attr(instance: Any, name: str, default: Any = None) -> Any:
    value = getattr(instance, name, default)

    if callable(value):
        try:
            return value()
        except TypeError:
            return value

    return value


class EdgeCompanionDaemon:
    """Deterministic 50 Hz companion control loop."""

    def __init__(
        self,
        link: EdgeMavlinkLink,
        pipeline: OnboardCameraPipeline | None = None,
        *,
        intrinsics: PinholeIntrinsics | None = None,
        rate_hz: float = 50.0,
        navigation_constant: float = 4.0,
        max_horizontal_speed_mps: float = 25.0,
        max_vertical_speed_mps: float = 8.0,
        max_visual_dropout_ms: int = 250,
        max_telemetry_age_s: float = 0.25,
        max_heartbeat_age_s: float = 0.25,
        start_pipeline: bool = True,
        clock: Callable[[], float] = time.monotonic,
        nav_gain: float | None = None,
        max_speed: float | None = None,
    ) -> None:
        if nav_gain is not None:
            navigation_constant = nav_gain
        if max_speed is not None:
            max_horizontal_speed_mps = max_speed

        if rate_hz <= 0.0:
            raise ValueError("rate_hz must be positive")
        if navigation_constant <= 0.0:
            raise ValueError("navigation_constant must be positive")
        if max_horizontal_speed_mps <= 0.0:
            raise ValueError("max_horizontal_speed_mps must be positive")
        if max_vertical_speed_mps <= 0.0:
            raise ValueError("max_vertical_speed_mps must be positive")
        if max_visual_dropout_ms <= 0:
            raise ValueError("max_visual_dropout_ms must be positive")
        if max_telemetry_age_s <= 0.0:
            raise ValueError("max_telemetry_age_s must be positive")
        if max_heartbeat_age_s <= 0.0:
            raise ValueError("max_heartbeat_age_s must be positive")

        self.link = link
        self.pipeline = pipeline
        self.rate_hz = float(rate_hz)
        self._clock = clock
        self._start_pipeline = bool(start_pipeline)
        self.max_telemetry_age_s = float(max_telemetry_age_s)
        self.max_heartbeat_age_s = float(max_heartbeat_age_s)

        if intrinsics is None:
            candidate = (
                getattr(pipeline, "intrinsics", None)
                if pipeline is not None
                else None
            )
            intrinsics = (
                candidate
                if isinstance(candidate, PinholeIntrinsics)
                else DEFAULT_ONBOARD_INTRINSICS
            )

        self.intrinsics = intrinsics
        self.vehicle = _MavlinkVehicleAdapter(link)
        self.edge = EdgeTerminalController(
            self.vehicle,
            intrinsics,
            navigation_constant=navigation_constant,
            max_horizontal_speed_mps=max_horizontal_speed_mps,
            max_vertical_speed_mps=max_vertical_speed_mps,
            max_visual_dropout_ms=max_visual_dropout_ms,
        )

        self._running = False
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self._closed = False
        self._pipeline_started = False
        self._pipeline_start_error: BaseException | None = None
        self._pilot_override_latched = False
        self._offboard_requested = False
        self._saw_offboard = False
        self.halt_count = 0
        self.last_halt_reason: str | None = None

    # ------------------------------------------------------------------
    # state / compatibility properties
    # ------------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def controller(self) -> EdgeTerminalController:
        return self.edge

    @property
    def edge_controller(self) -> EdgeTerminalController:
        return self.edge

    @property
    def pilot_override_latched(self) -> bool:
        return self._pilot_override_latched

    @property
    def active_cue(self) -> TerminalPursuitCue | None:
        return self.edge.cue

    @property
    def camera_pipeline(self) -> Any:
        return self.pipeline

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start the camera pipeline and the 50 Hz control loop."""

        if self._running:
            return

        self._running = True
        self._closed = False
        self._stop_event = asyncio.Event()

        if (
            self.pipeline is not None
            and self._start_pipeline
        ):
            await self._start_camera()

        self._task = asyncio.create_task(
            self._run_loop(), name="aegis-edge-companion-daemon"
        )

    async def _start_camera(self) -> None:
        assert self.pipeline is not None
        starter = getattr(self.pipeline, "start", None)

        if not callable(starter):
            self._pipeline_started = True
            return

        try:
            result = starter()
            if inspect.isawaitable(result):
                await result
            self._pipeline_started = True
        except Exception as error:  # noqa: BLE001 - fail closed later
            self._pipeline_start_error = error
            logger.exception("onboard camera pipeline failed to start")

    async def stop(self) -> None:
        """Stop the loop, fail closed, release the link and camera."""

        was_active = (
            self.edge.cue is not None
            or self._offboard_requested
            or self._saw_offboard
        )
        self._running = False

        if self._stop_event is not None:
            self._stop_event.set()

        task = self._task
        self._task = None

        if (
            task is not None
            and task is not asyncio.current_task()
        ):
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - shutdown must finish
                logger.exception("edge daemon loop failed while stopping")

        if was_active:
            self._halt("shutdown")

        if self.pipeline is not None and self._pipeline_started:
            stopper = getattr(self.pipeline, "stop", None)
            if callable(stopper):
                try:
                    result = stopper()
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # noqa: BLE001 - release is best effort
                    logger.exception(
                        "onboard camera pipeline failed to stop"
                    )
            self._pipeline_started = False

        if not self._closed:
            closer = getattr(self.link, "close", None)
            if callable(closer):
                try:
                    result = closer()
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # noqa: BLE001 - close is best effort
                    logger.exception(
                        "edge MAVLink link failed to close"
                    )
            self._closed = True

    # common lifecycle aliases
    shutdown = stop
    close = stop

    async def run(
        self, duration_s: float | None = None
    ) -> None:
        """Run until stopped, or for ``duration_s`` seconds."""

        await self.start()

        try:
            assert self._stop_event is not None

            if duration_s is None:
                await self._stop_event.wait()
            else:
                try:
                    await asyncio.wait_for(
                        self._stop_event.wait(),
                        timeout=float(duration_s),
                    )
                except asyncio.TimeoutError:
                    pass
        finally:
            await self.stop()

    # common alias
    run_for = run

    async def _run_loop(self) -> None:
        period = 1.0 / self.rate_hz

        while self._running:
            started = self._clock()

            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - loop stays fail-closed
                logger.exception("edge control iteration failed")
                self._halt("control loop error")

            elapsed = self._clock() - started
            await asyncio.sleep(max(0.0, period - elapsed))

    # ------------------------------------------------------------------
    # link helpers
    # ------------------------------------------------------------------

    def _is_offboard(self) -> bool:
        raw = _read_attr(self.link, "is_offboard", None)
        mode = _read_attr(self.link, "flight_mode", None)

        if mode is None:
            mode = _read_attr(self.link, "mode", None)

        mode_name = (
            mode.strip().upper() if isinstance(mode, str) else None
        )

        # A manual-mode heartbeat is an explicit override signal even if
        # another test double left its boolean flag stale.
        if mode_name and mode_name != "OFFBOARD":
            return False

        if isinstance(raw, bool):
            return raw

        return mode_name == "OFFBOARD"

    def _link_age(self, name: str) -> float:
        raw = _read_attr(self.link, name, None)

        if (
            isinstance(raw, (int, float))
            and not isinstance(raw, bool)
        ):
            value = float(raw)
            if math.isnan(value):
                return 0.0
            return value

        return 0.0

    def _telemetry_age(
        self, telemetry: DroneTelemetry | None
    ) -> float:
        raw = _read_attr(self.link, "telemetry_age_s", None)

        if (
            isinstance(raw, (int, float))
            and not isinstance(raw, bool)
        ):
            value = float(raw)
            if math.isnan(value):
                return 0.0
            return value

        if telemetry is not None:
            timestamp = getattr(telemetry, "timestamp_utc", None)

            if (
                isinstance(timestamp, (int, float))
                and not isinstance(timestamp, bool)
                and timestamp > 0.0
            ):
                return max(0.0, time.time() - float(timestamp))

        return 0.0

    def _take_cues(self) -> list[TerminalPursuitCue]:
        for name in (
            "take_cue",
            "pop_cue",
            "next_cue",
            "read_cue",
            "get_cue",
        ):
            method = getattr(self.link, name, None)

            if callable(method):
                cues: list[TerminalPursuitCue] = []

                for _ in range(64):
                    try:
                        cue = method()
                    except TypeError:
                        break

                    if cue is None:
                        break

                    if isinstance(cue, TerminalPursuitCue):
                        cues.append(cue)
                    else:
                        break

                return cues

        for name in ("cues", "pending_cues"):
            pending = getattr(self.link, name, None)

            if isinstance(pending, list):
                cues = []
                while pending:
                    cue = pending.pop(0)
                    if isinstance(cue, TerminalPursuitCue):
                        cues.append(cue)
                return cues

        return []

    def _take_revoke(self) -> bool:
        for name in (
            "take_revoke",
            "pop_revoke",
            "read_revoke",
            "get_revoke",
        ):
            method = getattr(self.link, name, None)

            if callable(method):
                try:
                    result = method()
                except TypeError:
                    return False

                if isinstance(result, bool):
                    return result
                if isinstance(result, int):
                    return bool(result)
                return False

        requested = _read_attr(
            self.link, "revoke_requested", False
        )
        return requested is True

    def _latest_pixel(self) -> PixelDetection | None:
        if self.pipeline is None:
            return None

        getter = getattr(self.pipeline, "latest_detection", None)
        detection: Any = None

        if callable(getter):
            detection = getter()
        elif getter is not None:
            detection = getter
        else:
            latest = getattr(self.pipeline, "latest", None)
            detection = latest() if callable(latest) else latest

        pixel = self._coerce_pixel(detection)

        if pixel is not None:
            return pixel

        if detection is None and getter is not None:
            # The pipeline explicitly reported no fresh detection.
            return None

        # Fall back to the ``latest`` attribute when an embedding double
        # returned an unexpected object.
        latest = getattr(self.pipeline, "latest", None)
        if callable(latest):
            latest = latest()

        if latest is detection:
            return None

        return self._coerce_pixel(latest)

    @staticmethod
    def _coerce_pixel(detection: Any) -> PixelDetection | None:
        if detection is None:
            return None

        if isinstance(detection, PixelDetection):
            return detection

        # Accept duck-typed pixel detections from embedding code while
        # rejecting accidental Mock objects.
        try:
            return PixelDetection(
                u_px=float(detection.u_px),
                v_px=float(detection.v_px),
                width_px=float(getattr(detection, "width_px", 0.0)),
                height_px=float(getattr(detection, "height_px", 0.0)),
                confidence=float(detection.confidence),
                label=str(detection.label),
                timestamp_monotonic=float(
                    detection.timestamp_monotonic
                ),
                timestamp_utc=float(detection.timestamp_utc),
            )
        except (AttributeError, TypeError, ValueError):
            return None

    def _pipeline_error(self) -> BaseException | str | None:
        if self._pipeline_start_error is not None:
            return self._pipeline_start_error

        if self.pipeline is None:
            return None

        error = getattr(self.pipeline, "last_error", None)

        if isinstance(error, BaseException):
            return error
        if isinstance(error, str) and error.strip():
            return error

        return None

    # ------------------------------------------------------------------
    # control
    # ------------------------------------------------------------------

    def _request_offboard(self) -> None:
        try:
            self.link.request_offboard_mode()
            self._offboard_requested = True
        except Exception as error:  # noqa: BLE001 - fail closed
            logger.exception("failed to request PX4 OFFBOARD mode")
            self._halt(f"offboard request failed: {error}")

    def _halt(
        self,
        reason: str,
        *,
        latch_pilot: bool = False,
        command_hold: bool = True,
    ) -> None:
        self.last_halt_reason = reason
        self.halt_count += 1

        logger.warning("edge guidance halted: %s", reason)

        try:
            self.edge.revoke_cue()
        except Exception:  # noqa: BLE001 - halt must continue
            logger.exception("failed to revoke edge cue")

        if (
            command_hold
            and (self._offboard_requested or self._saw_offboard)
        ):
            try:
                self.link.release_offboard_to_hold()
            except Exception:  # noqa: BLE001 - halt must continue
                logger.exception("failed to command PX4 hold")

        self._offboard_requested = False
        self._saw_offboard = False

        if latch_pilot:
            self._pilot_override_latched = True

    async def step(self) -> None:
        """Run one control-loop iteration (also used by tests)."""

        now = self._clock()

        try:
            result = self.link.poll()
            if inspect.isawaitable(result):
                await result
        except Exception as error:  # noqa: BLE001 - fail closed
            logger.exception("edge MAVLink poll failed")
            self._halt(f"link poll failed: {error}")
            return

        offboard = self._is_offboard()

        if self._pilot_override_latched and offboard:
            self._pilot_override_latched = False
            logger.info("safety pilot returned control to OFFBOARD")

        if self.edge.cue is not None:
            if offboard:
                self._saw_offboard = True
            elif self._saw_offboard:
                # The pilot owns the vehicle now: revoke and stop
                # setpoints, but do not send a mode command that would
                # fight the pilot's selected POSCTL/ALTCTL/RTL mode.
                self._halt(
                    "safety pilot left OFFBOARD",
                    latch_pilot=True,
                    command_hold=False,
                )
                return

        if self._take_revoke():
            self._halt("C2 terminal cue revoked")
            return

        cues = self._take_cues()

        if self._pilot_override_latched:
            # Stale or new cues are ignored until the pilot hands control
            # back and a fresh grant is received afterward.
            cues = []

        for cue in cues:
            self._accept_cue(cue, now)

        if self.edge.cue is None:
            return

        if not self.edge.is_cue_valid(now):
            self._halt("terminal cue deadman expired")
            return

        try:
            telemetry = self.link.telemetry()
            if inspect.isawaitable(telemetry):
                telemetry = await telemetry
        except Exception as error:  # noqa: BLE001 - fail closed
            logger.exception("failed to read edge telemetry")
            self._halt(f"telemetry read failed: {error}")
            return

        if telemetry is None:
            self._halt("telemetry unavailable")
            return

        heartbeat_age = self._link_age("heartbeat_age_s")
        if heartbeat_age > self.max_heartbeat_age_s:
            self._halt("autopilot heartbeat stale")
            return

        telemetry_age = self._telemetry_age(telemetry)
        if telemetry_age > self.max_telemetry_age_s:
            self._halt("PX4 telemetry stale")
            return

        if self.pipeline is None:
            # Passive cue-only mode: acknowledge and watchdog the cue but
            # never command OFFBOARD without a visual source.
            return

        context_setter = getattr(self.pipeline, "set_context", None)
        if callable(context_setter):
            try:
                context_setter(telemetry, self.edge.cue)
            except Exception as error:  # noqa: BLE001 - fail closed
                logger.exception("failed to update camera context")
                self._halt(f"camera pipeline failed: {error}")
                return

        pipeline_error = self._pipeline_error()
        if pipeline_error is not None:
            self._halt(f"camera pipeline error: {pipeline_error}")
            return

        try:
            detection = self._latest_pixel()
        except Exception as error:  # noqa: BLE001 - fail closed
            logger.exception("failed to read onboard camera detection")
            self._halt(f"camera pipeline failed: {error}")
            return

        if detection is not None:
            self.edge.ingest_pixel_detection(detection)

        if not self._offboard_requested:
            self._request_offboard()

        if self._pilot_override_latched:
            return

        try:
            command = await self.edge.tick(
                telemetry, now_monotonic=now
            )
        except Exception as error:  # noqa: BLE001 - fail closed
            logger.exception("edge terminal tick failed")
            self._halt(f"terminal guidance failed: {error}")
            return

        if command is None:
            self._halt("terminal guidance stopped")
            return

    # common name for the deterministic-control-loop tests
    tick = step

    def _accept_cue(
        self, cue: TerminalPursuitCue, now: float
    ) -> None:
        if self._pilot_override_latched:
            return

        was_active = self.edge.cue is not None

        try:
            self.edge.receive_cue(cue, now_monotonic=now)
        except Exception:  # noqa: BLE001 - invalid cue fails closed
            logger.exception("failed to accept terminal cue")
            self._halt("invalid terminal cue")
            return

        if (
            self.pipeline is not None
            and not self._offboard_requested
            and self._pipeline_error() is None
        ):
            self._request_offboard()

        if (
            self.pipeline is not None
            and not was_active
            and self._is_offboard()
        ):
            self._saw_offboard = True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m aegis.edge",
        description=(
            "Standalone companion-computer terminal-guidance daemon for a "
            "PX4 interceptor. It consumes MAV_CMD_USER_1/2 cues from the "
            "C2 and streams OFFBOARD velocity setpoints derived from the "
            "onboard camera."
        ),
    )
    parser.add_argument(
        "--mavlink",
        default=DEFAULT_EDGE_CONNECTION,
        help=(
            "pymavlink connection string, e.g. udp:127.0.0.1:14540 or "
            "/dev/ttyTHS1:921600 (default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--target-system",
        type=int,
        default=1,
        help=(
            "PX4 MAVLink target system id (default: %(default)s; use 2 "
            "for the second SITL instance)"
        ),
    )
    parser.add_argument(
        "--target-component",
        type=int,
        default=1,
        help="PX4 MAVLink target component id (default: %(default)s)",
    )
    parser.add_argument(
        "--camera",
        default="none",
        help=(
            "camera URL, USB index or video path; 'none' selects passive "
            "cue-only mode; 'simulated' uses a truth-based synthetic "
            "camera for SITL (default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--model",
        default=None,
        help=(
            "YOLO weights path; omit to use StubDetector (no detections "
            "without a model)"
        ),
    )
    parser.add_argument(
        "--intrinsics",
        default=DEFAULT_INTRINSICS,
        help=(
            "camera intrinsics as fx,fy,cx,cy or JSON object/list "
            "(default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--rate-hz",
        type=float,
        default=50.0,
        help="control loop rate in Hz (default: %(default)s)",
    )
    parser.add_argument(
        "--nav-gain",
        type=float,
        default=4.0,
        help="PN navigation constant (default: %(default)s)",
    )
    parser.add_argument(
        "--max-speed",
        type=float,
        default=25.0,
        help="maximum horizontal speed in m/s (default: %(default)s)",
    )
    parser.add_argument(
        "--max-vertical-speed",
        type=float,
        default=8.0,
        help="maximum vertical speed in m/s (default: %(default)s)",
    )
    parser.add_argument(
        "--max-visual-dropout-ms",
        type=int,
        default=250,
        help="visual dropout tolerance in ms (default: %(default)s)",
    )
    parser.add_argument(
        "--max-telemetry-age-ms",
        type=int,
        default=250,
        help="PX4 telemetry staleness limit in ms (default: %(default)s)",
    )
    parser.add_argument(
        "--max-heartbeat-age-ms",
        type=int,
        default=250,
        help="autopilot heartbeat staleness limit in ms (default: %(default)s)",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="optional run duration in seconds (default: run until stopped)",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="logging level (default: %(default)s)",
    )
    return parser


def _build_detector(model_path: str | None) -> Any:
    if not model_path:
        return StubDetector()

    try:
        return build_detector(
            "ultralytics", model=model_path, confidence=0.45
        )
    except ImportError as error:
        logger.warning(
            "YOLO model unavailable (%s); falling back to StubDetector",
            error,
        )
        return StubDetector()


def build_daemon(
    arguments: argparse.Namespace,
) -> EdgeCompanionDaemon:
    """Construct the runtime daemon from parsed CLI arguments."""

    intrinsics = parse_intrinsics(
        getattr(arguments, "intrinsics", DEFAULT_INTRINSICS)
    )
    camera = str(getattr(arguments, "camera", "none")).strip()

    pipeline: OnboardCameraPipeline | None = None

    if camera.lower() in ("simulated", "sim"):
        pipeline = SimulatedOnboardCamera(intrinsics)
    elif camera.lower() != "none":
        detector = _build_detector(getattr(arguments, "model", None))
        pipeline = OnboardCameraPipeline(
            detector,
            source=camera,
            intrinsics=intrinsics,
            sensor_id="edge_companion",
            min_confidence=0.45,
            max_age_s=0.3,
            camera_rate_hz=20.0,
        )

    link = PyMavlinkEdgeLink(
        getattr(
            arguments, "mavlink", DEFAULT_EDGE_CONNECTION
        ),
        target_system=getattr(arguments, "target_system", 1),
        target_component=getattr(
            arguments, "target_component", 1
        ),
    )

    return EdgeCompanionDaemon(
        link,
        pipeline,
        intrinsics=intrinsics,
        rate_hz=getattr(arguments, "rate_hz", 50.0),
        navigation_constant=getattr(arguments, "nav_gain", 4.0),
        max_horizontal_speed_mps=getattr(
            arguments, "max_speed", 25.0
        ),
        max_vertical_speed_mps=getattr(
            arguments, "max_vertical_speed", 8.0
        ),
        max_visual_dropout_ms=getattr(
            arguments, "max_visual_dropout_ms", 250
        ),
        max_telemetry_age_s=(
            getattr(arguments, "max_telemetry_age_ms", 250)
            / 1000.0
        ),
        max_heartbeat_age_s=(
            getattr(arguments, "max_heartbeat_age_ms", 250)
            / 1000.0
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    configure_logging(arguments.log_level)

    try:
        daemon = build_daemon(arguments)
    except Exception as error:  # noqa: BLE001 - CLI must explain failure
        logger.error("failed to start edge companion: %s", error)
        return 2

    try:
        asyncio.run(daemon.run(arguments.duration))
    except KeyboardInterrupt:
        logger.info("interrupted; shutting down")

    return 0


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
