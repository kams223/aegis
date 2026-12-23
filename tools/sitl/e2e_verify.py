"""End-to-end multi-process SITL verification.

The testbed runs two lightweight simulated PX4 MAVLink endpoints, the real
50 Hz ``aegis.edge`` companion daemon, and a real ``AegisService`` /
``SimulationRunner`` C2 session over localhost UDP.  It requires no PX4 or
Gazebo binaries and completes in seconds.

Run it directly:

    python tools/sitl/e2e_verify.py --mode both
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from aegis.core.types import EngagementState, IffStatus  # noqa: E402
from aegis.fleet.models import GuidancePhase  # noqa: E402
from aegis.runtime.config import SystemConfig  # noqa: E402
from aegis.runtime.service import AegisService  # noqa: E402

DEFAULT_CONFIG = ROOT / "configs" / "sitl-full.json"
TARGET_ENU = (90.0, 0.0, 40.0)
SENTINEL_INITIAL_ENU = (0.0, 0.0, 0.0)
INTERCEPTOR_INITIAL_ENU = (15.0, 0.0, 0.0)
SENTINEL_PORT = 14540
INTERCEPTOR_PORT = 14541
RADAR_PORT = 14600
RADAR_POSITION = (0.0, 0.0, 10.0)


async def _emit_target_radar(
    *,
    target_enu: tuple[float, float, float] = TARGET_ENU,
    radar_position: tuple[float, float, float] = RADAR_POSITION,
    port: int = RADAR_PORT,
    rate_hz: float = 20.0,
) -> None:
    """Emit radar records from an asyncio task in the C2 event loop.

    A separate feed process can be descheduled for longer than the C2
    fusion period on a busy host, which makes a confirmed track coast for
    one cycle. Sharing the event loop with C2 guarantees the feed gets its
    turn whenever fusion gets a turn; the socket and MAVLink/UDP stack
    remain real.
    """

    period = 1.0 / max(1.0, rate_hz)
    socket_handle = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    destination = ("127.0.0.1", port)
    dx = target_enu[0] - radar_position[0]
    dy = target_enu[1] - radar_position[1]
    dz = target_enu[2] - radar_position[2]
    slant = math.sqrt(dx * dx + dy * dy + dz * dz)
    range_m = slant
    azimuth = math.atan2(dy, dx)
    elevation = math.asin(dz / slant)
    sequence = 0
    next_tick = time.monotonic()

    try:
        while True:
            now = time.monotonic()
            if now < next_tick:
                await asyncio.sleep(next_tick - now)
                continue

            sequence += 1
            timestamp = time.time()
            record = {
                "timestamp_utc": timestamp,
                "range_m": range_m,
                "azimuth_rad": azimuth,
                "elevation_rad": elevation,
                "label": "drone",
                "confidence": 0.9,
                "observation_id": (
                    f"e2e-target/{sequence}/{int(timestamp * 1000)}"
                ),
            }
            try:
                socket_handle.sendto(
                    (json.dumps(record) + "\n").encode("utf-8"),
                    destination,
                )
            except OSError:
                pass

            next_tick += period
            if next_tick < now:
                next_tick = now + period
    finally:
        socket_handle.close()


@dataclass
class _Process:
    name: str
    process: subprocess.Popen
    log_path: Path
    log_handle: Any | None = None

    def close(self, *, terminate: bool = True) -> None:
        if terminate and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3.0)

        if self.log_handle is not None:
            try:
                self.log_handle.close()
            except OSError:
                pass
            self.log_handle = None

    def log_tail(self, limit: int = 1200) -> str:
        try:
            return self.log_path.read_text(
                encoding="utf-8", errors="replace"
            )[-limit:]
        except OSError:
            return ""


@dataclass
class VerificationResult:
    mode: str
    success: bool
    phases: list[str] = field(default_factory=list)
    track_iff: str | None = None
    contributing_sensors: list[str] = field(default_factory=list)
    approved_engagement: str | None = None
    endpoint_status: dict[str, Any] = field(default_factory=dict)
    deadman_hold_seen: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "success": self.success,
            "phases": list(self.phases),
            "track_iff": self.track_iff,
            "contributing_sensors": list(
                self.contributing_sensors
            ),
            "approved_engagement": self.approved_engagement,
            "endpoint_status": self.endpoint_status,
            "deadman_hold_seen": self.deadman_hold_seen,
            "error": self.error,
        }


def _child_environment() -> dict[str, str]:
    environment = os.environ.copy()
    existing = environment.get("PYTHONPATH", "")
    paths = [str(ROOT / "src"), str(ROOT)]

    if existing:
        paths.append(existing)

    environment["PYTHONPATH"] = os.pathsep.join(paths)
    environment["PYTHONUNBUFFERED"] = "1"
    return environment


def _spawn(
    name: str,
    arguments: list[str],
    *,
    work_dir: Path,
    environment: dict[str, str],
) -> _Process:
    log_path = work_dir / f"{name}.log"
    log_handle = log_path.open("ab")
    process = subprocess.Popen(
        arguments,
        cwd=str(ROOT),
        env=environment,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )
    return _Process(name, process, log_path, log_handle)


def _wait_for_file(
    path: Path,
    process: _Process,
    *,
    timeout_s: float = 8.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.is_file():
            return
        if process.process.poll() is not None:
            raise RuntimeError(
                f"{process.name} exited with code "
                f"{process.process.returncode}:\n"
                f"{process.log_tail()}"
            )
        time.sleep(0.02)
    raise TimeoutError(
        f"timed out waiting for {process.name} ready: "
        f"{process.log_tail()}"
    )


def _read_status(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return document if isinstance(document, dict) else {}


def _wait_status(
    path: Path,
    predicate,
    *,
    timeout_s: float = 8.0,
    process: _Process | None = None,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}

    while time.monotonic() < deadline:
        last = _read_status(path)
        if predicate(last):
            return last
        if process is not None and process.process.poll() is not None:
            raise RuntimeError(
                f"{process.name} exited with code "
                f"{process.process.returncode}:\n"
                f"{process.log_tail()}"
            )
        time.sleep(0.02)

    raise TimeoutError(
        f"timed out waiting for endpoint status {path}; last={last}"
    )


def _intrinsics_argument(config: SystemConfig) -> str:
    camera = config.onboard_cameras.get("interceptor_1")
    if camera is None:
        return "600,600,320,240"

    intrinsics = camera.intrinsics
    return (
        f"{intrinsics.fx:g},{intrinsics.fy:g},"
        f"{intrinsics.cx:g},{intrinsics.cy:g}"
    )


async def run_verification(
    *,
    mode: str = "success",
    config_path: Path = DEFAULT_CONFIG,
    timeout_s: float = 20.0,
    work_dir: Path | None = None,
) -> VerificationResult:
    """Run one SITL verification scenario and return its evidence."""

    if mode not in ("success", "deadman"):
        raise ValueError("mode must be 'success' or 'deadman'")

    config = SystemConfig.from_file(config_path)
    environment = _child_environment()
    owned_dir = work_dir is None
    root = (
        Path(tempfile.mkdtemp(prefix="aegis-sitl-e2e-"))
        if owned_dir
        else Path(work_dir)
    )
    root.mkdir(parents=True, exist_ok=True)

    status_paths = {
        "sentinel": root / "sentinel.status.json",
        "interceptor": root / "interceptor.status.json",
    }
    ready_paths = {
        "sentinel": root / "sentinel.ready",
        "interceptor": root / "interceptor.ready",
    }

    for path in (
        *status_paths.values(),
        *ready_paths.values(),
    ):
        try:
            path.unlink()
        except OSError:
            pass

    processes: list[_Process] = []
    radar_task: asyncio.Task[None] | None = None
    service: AegisService | None = None
    result = VerificationResult(mode=mode, success=False)

    try:
        for name, system_id, port, initial in (
            (
                "sentinel",
                1,
                SENTINEL_PORT,
                SENTINEL_INITIAL_ENU,
            ),
            (
                "interceptor",
                2,
                INTERCEPTOR_PORT,
                INTERCEPTOR_INITIAL_ENU,
            ),
        ):
            process = _spawn(
                f"sim-px4-{name}",
                [
                    sys.executable,
                    str(ROOT / "tools" / "sitl" / "sim_px4.py"),
                    "--system-id",
                    str(system_id),
                    "--port",
                    str(port),
                    "--initial-x",
                    str(initial[0]),
                    "--initial-y",
                    str(initial[1]),
                    "--initial-z",
                    str(initial[2]),
                    "--status-file",
                    str(status_paths[name]),
                    "--ready-file",
                    str(ready_paths[name]),
                ],
                work_dir=root,
                environment=environment,
            )
            processes.append(process)
            _wait_for_file(ready_paths[name], process)

        daemon_process = _spawn(
            "aegis-edge",
            [
                sys.executable,
                "-m",
                "aegis.edge",
                "--mavlink",
                f"udp:127.0.0.1:{INTERCEPTOR_PORT}",
                "--target-system",
                "2",
                "--camera",
                "simulated",
                "--intrinsics",
                _intrinsics_argument(config),
                "--rate-hz",
                "50",
                "--nav-gain",
                "4",
                "--max-speed",
                "25",
                "--log-level",
                "WARNING",
            ],
            work_dir=root,
            environment=environment,
        )
        processes.append(daemon_process)

        # Wait for the companion client to announce itself to the
        # interceptor endpoint before C2 can send terminal cues.
        _wait_status(
            status_paths["interceptor"],
            lambda status: int(status.get("clients", 0)) >= 1,
            process=daemon_process,
        )

        service = AegisService(
            config,
            root / "session.db",
            config_path=str(config_path),
        )
        radar_task = asyncio.create_task(_emit_target_radar())
        await service.start_session(
            scenario="live",
            mode="supervised",
            duration_s=max(5.0, timeout_s),
            operator="none",
            designate="none",
        )

        runner = service.runner
        if runner is None:
            raise RuntimeError("session did not create a runner")

        approved_id: str | None = None
        deadline = time.monotonic() + timeout_s
        success_seen = False

        while time.monotonic() < deadline:
            await asyncio.sleep(0.02)

            phase = (
                runner.components.interceptor_controller
                .guidance_phase.get("interceptor_1")
            )
            if phase is not None and phase.value not in result.phases:
                result.phases.append(phase.value)

            pending = (
                runner.components.engagements.get_pending_approval()
            )

            if pending and approved_id is None:
                record = pending[0]
                track = runner.components.track_manager.tracks.get(
                    record.track_id
                )
                if track is None:
                    continue

                result.track_iff = track.iff_status.value
                result.contributing_sensors = sorted(
                    track.contributing_sensors
                )

                if track.iff_status is not IffStatus.HOSTILE:
                    raise AssertionError(
                        "engagement queued before the sentinel promoted "
                        "the track to HOSTILE"
                    )
                if "sentinel_1_gimbal" not in track.contributing_sensors:
                    raise AssertionError(
                        "track was not promoted by sentinel_1's camera "
                        "bearing"
                    )

                service.approve(record.engagement_id, "e2e")
                approved_id = record.engagement_id

            if approved_id is None:
                continue

            record = runner.components.engagements.get(approved_id)
            if record is not None and record.state is EngagementState.SUCCESS:
                success_seen = True
                result.approved_engagement = approved_id
                break

            if mode == "deadman":
                status = _read_status(status_paths["interceptor"])

                if (
                    phase is GuidancePhase.TERMINAL_HANDOFF
                    and int(status.get("forwarded_cues", 0)) >= 1
                    and int(status.get("velocity_setpoints", 0)) >= 1
                ):
                    # Stop the C2 mid-terminal without issuing USER_2.
                    # The daemon must time out its cue and command HOLD.
                    await service.shutdown()
                    status = _wait_status(
                        status_paths["interceptor"],
                        lambda item: (
                            int(item.get("hold_commands", 0)) >= 1
                            and item.get("mode") == "AUTO.LOITER"
                        ),
                        timeout_s=5.0,
                    )
                    # Let any setpoint already in flight when HOLD was
                    # written reach the endpoint, then require a quiet
                    # interval with no further velocity setpoints.
                    await asyncio.sleep(0.2)
                    status = _read_status(status_paths["interceptor"])
                    before = int(status.get("velocity_setpoints", 0))
                    await asyncio.sleep(0.3)
                    status = _read_status(status_paths["interceptor"])
                    after = int(status.get("velocity_setpoints", 0))

                    if after != before:
                        raise AssertionError(
                            "companion kept streaming velocity setpoints "
                            "after the deadman HOLD"
                        )
                    if status.get("mode") != "AUTO.LOITER":
                        raise AssertionError(
                            "vehicle left AUTO.LOITER after deadman HOLD"
                        )

                    result.endpoint_status = status
                    result.deadman_hold_seen = True
                    result.approved_engagement = approved_id
                    result.success = True
                    return result

        if mode == "deadman":
            raise AssertionError(
                "deadman scenario never reached terminal handoff "
                "on the interceptor endpoint"
            )

        if not success_seen:
            raise AssertionError(
                "engagement did not reach SUCCESS before timeout"
            )

        result.endpoint_status = _read_status(
            status_paths["interceptor"]
        )
        result.approved_engagement = approved_id
        result.success = True
        return result

    except Exception as error:  # noqa: BLE001 - report, then clean up
        result.error = f"{type(error).__name__}: {error}"
        if service is not None:
            try:
                await service.shutdown()
            except Exception:
                pass
        raise
    finally:
        if radar_task is not None:
            radar_task.cancel()
            try:
                await radar_task
            except asyncio.CancelledError:
                pass

        if service is not None:
            try:
                await service.shutdown()
            except Exception:
                pass

        for process in reversed(processes):
            process.close()

        gc.collect()

        if owned_dir:
            # SQLite connections are short-lived but on Windows a final
            # handle may survive until GC.  Cleanup is best effort so it
            # never masks the verification outcome.
            shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/sitl/e2e_verify.py",
        description=(
            "Run the zero-Gazebo multi-process MAVLink SITL verification."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"configuration (default: {DEFAULT_CONFIG})",
    )
    parser.add_argument(
        "--mode",
        choices=("success", "deadman", "both"),
        default="both",
        help="scenario to verify (default: both)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="scenario timeout in seconds (default: 20)",
    )
    parser.add_argument(
        "--keep-workdir",
        type=Path,
        default=None,
        help="keep process logs and status files in this directory",
    )

    arguments = parser.parse_args(argv)
    modes = (
        ("success", "deadman")
        if arguments.mode == "both"
        else (arguments.mode,)
    )

    if arguments.keep_workdir is not None:
        arguments.keep_workdir.mkdir(parents=True, exist_ok=True)

    reports = []
    ok = True
    for mode in modes:
        work_dir = (
            None
            if arguments.keep_workdir is None
            else arguments.keep_workdir / mode
        )
        try:
            result = asyncio.run(
                run_verification(
                    mode=mode,
                    config_path=arguments.config,
                    timeout_s=arguments.timeout,
                    work_dir=work_dir,
                )
            )
            reports.append(result.to_dict())
        except Exception as error:  # noqa: BLE001 - CLI summary
            ok = False
            reports.append(
                {
                    "mode": mode,
                    "success": False,
                    "error": f"{type(error).__name__}: {error}",
                }
            )

    print(
        json.dumps(
            {
                "success": ok,
                "target_enu": TARGET_ENU,
                "ports": {
                    "sentinel": SENTINEL_PORT,
                    "interceptor": INTERCEPTOR_PORT,
                    "radar": RADAR_PORT,
                },
                "results": reports,
            },
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover - script entry point
    raise SystemExit(main())
