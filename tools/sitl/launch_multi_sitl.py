"""Launch a multi-vehicle PX4/Gazebo SITL run for Aegis.

    python tools/sitl/launch_multi_sitl.py --px4-dir ~/PX4-Autopilot --headless

Three PX4 instances are started on MAVLink UDP ports 14540/14541/14542:
``sentinel_1``, ``interceptor_1`` (plus the ``aegis.edge`` companion
daemon), and ``hostile_1``.  The sensor bridges and the hostile flight
driver run alongside the C2 runtime.  Every child is started in its own
POSIX session so the final cleanup also takes down Gazebo processes that
PX4 spawned.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

DEFAULT_PX4_DIR = Path(
    os.environ.get("PX4_DIR", "~/PX4-Autopilot")
).expanduser()
DEFAULT_CONFIG = ROOT / "configs" / "sitl-full.json"
DEFAULT_MODEL = "gz_x500"
DEFAULT_AUTOSTART = os.environ.get("PX4_SYS_AUTOSTART", "4001")


@dataclass(frozen=True)
class Vehicle:
    name: str
    instance: int
    port: int
    pose: str


VEHICLES = (
    Vehicle("sentinel_1", 0, 14540, "0,0,0"),
    Vehicle("interceptor_1", 1, 14541, "15,0,0"),
    Vehicle("hostile_1", 2, 14542, "30,0,0"),
)


def _python_environment() -> dict[str, str]:
    environment = os.environ.copy()
    existing = environment.get("PYTHONPATH", "")
    paths = [str(ROOT / "src"), str(ROOT)]

    if existing:
        paths.append(existing)

    environment["PYTHONPATH"] = os.pathsep.join(paths)
    environment["PYTHONUNBUFFERED"] = "1"
    return environment


def _load_config(config_path: Path) -> dict:
    return json.loads(config_path.read_text(encoding="utf-8"))


def _intrinsics_argument(config: dict) -> str:
    cameras = config.get("onboard_cameras", {})
    entry = cameras.get("interceptor_1", {}) if cameras else {}
    intrinsics = entry.get("intrinsics", {}) if isinstance(entry, dict) else {}

    if not intrinsics:
        return "600,600,320,240"

    return (
        f"{float(intrinsics.get('fx', 600)):g},"
        f"{float(intrinsics.get('fy', 600)):g},"
        f"{float(intrinsics.get('cx', 320)):g},"
        f"{float(intrinsics.get('cy', 240)):g}"
    )


def _origin_argument(config: dict) -> str:
    origin = config.get("origin", {})
    return ",".join(
        str(origin.get(key, default))
        for key, default in (("lat", 0.0), ("lon", 0.0), ("alt", 0.0))
    )


def _interceptor_target_system(config: dict) -> int:
    for drone in config.get("fleet", []):
        if drone.get("drone_id") == "interceptor_1":
            return int(drone.get("params", {}).get("target_system", 2))
    return 2


def _environment_script() -> Path:
    return ROOT / "tools" / "sitl" / "wsl2_gazebo_env.sh"


def _source_px4_command(
    command: list[str], *, headless: bool
) -> list[str]:
    script = _environment_script()
    flag = " --headless" if headless else ""
    shell = f'source "{script}"{flag}; exec "$@"'
    return ["bash", "-c", shell, "aegis-sitl", *command]


def _px4_environment(
    *,
    px4_dir: Path,
    model: str,
    pose: str,
    headless: bool,
    standalone: bool = False,
) -> dict[str, str]:
    environment = _python_environment()
    environment["PX4_DIR"] = str(px4_dir)
    environment["PX4_SYS_AUTOSTART"] = DEFAULT_AUTOSTART
    environment["PX4_SIM_MODEL"] = model
    environment["PX4_GZ_MODEL"] = (
        model[3:] if model.startswith("gz_") else model
    )
    environment["PX4_GZ_MODEL_POSE"] = pose
    environment["PX4_SIM_SPEED_FACTOR"] = environment.get(
        "PX4_SIM_SPEED_FACTOR", "1"
    )
    environment["GZ_PARTITION"] = environment.get(
        "GZ_PARTITION", f"aegis-sitl-{os.getpid()}"
    )

    if standalone:
        # Subsequent instances join the Gazebo server started by
        # sentinel_1 instead of racing to launch another gz sim server.
        environment["PX4_GZ_STANDALONE"] = "1"
    else:
        environment.pop("PX4_GZ_STANDALONE", None)

    if headless:
        environment["HEADLESS"] = "1"
    else:
        environment.pop("HEADLESS", None)

    return environment


def _open_heartbeat_listener(port: int) -> Any:
    """Bind a temporary passive listener for one PX4 MAVLink endpoint."""

    try:
        from pymavlink import mavutil
    except ImportError as error:  # pragma: no cover - dependency error
        raise RuntimeError(
            "pymavlink is required for the MAVLink heartbeat readiness "
            "barrier: pip install pymavlink"
        ) from error

    return mavutil.mavlink_connection(
        f"udpin:127.0.0.1:{port}", source_system=254
    )


def _wait_for_heartbeats(
    ports: Sequence[int],
    *,
    timeout_s: float,
    stop_event: threading.Event | None = None,
    process_check: Callable[[], str | None] | None = None,
    poll_interval_s: float = 0.05,
    listener_factory: Callable[[int], Any] | None = None,
) -> list[int]:
    """Wait for one MAVLink HEARTBEAT from every PX4 UDP endpoint.

    The listeners are passive (they do not send a GCS heartbeat) and are
    always closed before returning so the runtime, edge daemon, and hostile
    driver can take over the ports.
    """

    port_list = list(ports)
    if not port_list:
        return []

    factory = listener_factory or _open_heartbeat_listener
    connections: dict[int, Any] = {}
    pending = set(port_list)
    deadline = time.monotonic() + max(0.0, float(timeout_s))

    print(
        f"[launcher] waiting for MAVLink heartbeats on UDP "
        f"{port_list} (timeout {timeout_s:g}s)",
        flush=True,
    )

    try:
        for port in port_list:
            try:
                connections[port] = factory(port)
            except Exception as error:  # noqa: BLE001 - report bind errors
                raise RuntimeError(
                    f"could not open passive MAVLink listener on UDP "
                    f"{port}: {error}"
                ) from error

        while pending:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError(
                    "startup interrupted while waiting for PX4 heartbeats"
                )

            if process_check is not None:
                problem = process_check()
                if problem:
                    raise RuntimeError(problem)

            for port in list(pending):
                message = connections[port].recv_match(
                    type="HEARTBEAT", blocking=False
                )
                if message is None:
                    continue

                pending.remove(port)
                print(
                    f"[launcher] MAVLink heartbeat received on UDP {port}",
                    flush=True,
                )

            if not pending:
                break

            now = time.monotonic()
            if now >= deadline:
                missing = ", ".join(str(port) for port in sorted(pending))
                raise TimeoutError(
                    f"timed out after {timeout_s:g}s waiting for "
                    f"MAVLink HEARTBEAT on UDP {missing}"
                )

            if poll_interval_s > 0:
                time.sleep(
                    min(poll_interval_s, max(0.0, deadline - now))
                )

        print(
            f"[launcher] all {len(port_list)} PX4 MAVLink endpoints "
            "reported ready",
            flush=True,
        )
        return port_list

    finally:
        for connection in connections.values():
            try:
                connection.close()
            except Exception:  # noqa: BLE001 - cleanup best effort
                pass


def _validate_environment(
    *,
    px4_dir: Path,
    px4_bin: Path,
    dry_run: bool,
) -> tuple[bool, list[str]]:
    problems: list[str] = []

    if not px4_dir.is_dir():
        problems.append(f"PX4 directory not found: {px4_dir}")
    elif not px4_bin.is_file():
        problems.append(f"PX4 binary not found: {px4_bin}")

    if shutil.which("gz") is None:
        problems.append(
            "gz not found on PATH; install Gazebo or source the PX4 "
            "environment first"
        )

    if os.name != "posix" and not dry_run:
        problems.append(
            "the PX4/Gazebo launcher must run inside WSL2/Linux"
        )

    if dry_run and problems:
        for problem in problems:
            print(f"WARNING: {problem}", file=sys.stderr)

    return (not problems), problems


def _build_commands(
    arguments: argparse.Namespace,
    config: dict,
    px4_bin: Path,
) -> tuple[dict[str, list[str]], dict[str, dict[str, str]]]:
    environment = _python_environment()
    python = sys.executable
    config_path = arguments.config
    origin = _origin_argument(config)
    intrinsics = _intrinsics_argument(config)

    commands: dict[str, list[str]] = {}
    environments: dict[str, dict[str, str]] = {}

    for vehicle in VEHICLES:
        command = [
            str(px4_bin),
            "-i",
            str(vehicle.instance),
        ]
        commands[vehicle.name] = _source_px4_command(
            command, headless=arguments.headless
        )
        environments[vehicle.name] = _px4_environment(
            px4_dir=arguments.px4_dir,
            model=arguments.model,
            pose=vehicle.pose,
            headless=arguments.headless,
            standalone=vehicle.instance != 0,
        )

    commands["camera-bridge"] = [
        python,
        str(ROOT / "tools" / "demo" / "camera_bridge.py"),
        "--hostiles",
        "udp:127.0.0.1:14542",
        "--config",
        str(config_path),
        "--origin",
        origin,
        "--target",
        "127.0.0.1",
        "--rate",
        "20",
        "--noise-px",
        "0.5",
    ]
    environments["camera-bridge"] = environment

    if not arguments.camera_only:
        commands["radar-bridge"] = [
            python,
            str(ROOT / "tools" / "demo" / "radar_bridge.py"),
            "--hostiles",
            "udp:127.0.0.1:14542",
            "--target",
            "127.0.0.1:14600",
            "--origin",
            origin,
            "--rate",
            "20",
            "--labels",
            "hostile_1",
        ]
        environments["radar-bridge"] = environment

    commands["fly-hostiles"] = [
        python,
        str(ROOT / "tools" / "demo" / "fly_hostiles.py"),
        "--vehicles",
        "udp:127.0.0.1:14542",
        "--altitude",
        "40",
        "--range",
        "300",
        "--speed",
        "8",
    ]
    environments["fly-hostiles"] = environment

    commands["aegis-edge"] = [
        python,
        "-m",
        "aegis.edge",
        "--mavlink",
        "udp:127.0.0.1:14541",
        "--target-system",
        str(_interceptor_target_system(config)),
        "--camera",
        arguments.edge_camera,
        "--intrinsics",
        intrinsics,
        "--rate-hz",
        "50",
        "--nav-gain",
        "4",
        "--max-speed",
        "25",
    ]
    environments["aegis-edge"] = environment

    commands["aegis-runtime"] = [
        python,
        "-m",
        "aegis.runtime",
        "--config",
        str(config_path),
        "--scenario",
        "live",
        "--operator",
        "approve",
        "--designate",
        "none",
    ]
    environments["aegis-runtime"] = environment

    return commands, environments


def _cleanup(children: list[tuple[str, subprocess.Popen]]) -> None:
    if not children:
        return

    print("[launcher] stopping child processes", flush=True)

    for name, process in reversed(children):
        if os.name == "posix":
            # killpg uses the session/group id which is the PID because
            # every child was started with start_new_session=True.  This
            # still reaches Gazebo children if the PX4 leader exited.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except PermissionError:
                if process.poll() is None:
                    process.terminate()
        elif process.poll() is None:
            process.terminate()

    deadline = time.monotonic() + 5.0
    for name, process in children:
        remaining = max(0.0, deadline - time.monotonic())

        try:
            process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            try:
                process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                print(
                    f"[launcher] {name} did not exit after SIGKILL",
                    file=sys.stderr,
                )

    if os.name == "posix":
        # A PX4 process can exit while a Gazebo server it spawned remains
        # in the same process group.  Sweep any surviving group members.
        for name, process in children:
            try:
                os.killpg(process.pid, 0)
            except (ProcessLookupError, PermissionError):
                continue

            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


def _print_plan(
    commands: dict[str, list[str]],
    environments: dict[str, dict[str, str]],
    *,
    gz_boot_delay: float | None = None,
    heartbeat_timeout: float | None = None,
) -> None:
    print("Aegis multi-vehicle SITL plan")
    if gz_boot_delay is not None:
        print(f"  Gazebo stagger delay: {gz_boot_delay:g}s")
    if heartbeat_timeout is not None:
        print(
            f"  MAVLink heartbeat timeout: {heartbeat_timeout:g}s"
        )
    for name, command in commands.items():
        print(f"[{name}] {' '.join(command)}")
        if name in {vehicle.name for vehicle in VEHICLES}:
            environment = environments[name]
            print(
                "  "
                f"PX4_SYS_AUTOSTART={environment['PX4_SYS_AUTOSTART']} "
                f"PX4_GZ_MODEL_POSE={environment['PX4_GZ_MODEL_POSE']} "
                f"PX4_GZ_MODEL={environment['PX4_GZ_MODEL']} "
                f"PX4_GZ_STANDALONE="
                f"{environment.get('PX4_GZ_STANDALONE', '0')} "
                f"HEADLESS={environment.get('HEADLESS', '0')}"
            )

    for vehicle in VEHICLES:
        print(
            f"  {vehicle.name}: MAVLink UDP {vehicle.port} "
            f"(PX4 instance {vehicle.instance}, pose {vehicle.pose})"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tools/sitl/launch_multi_sitl.py",
        description=(
            "Launch three PX4/Gazebo vehicles, sensor bridges, the "
            "interceptor companion daemon, hostile flight, and Aegis C2."
        ),
    )
    parser.add_argument(
        "--px4-dir",
        type=Path,
        default=DEFAULT_PX4_DIR,
        help=f"PX4-Autopilot checkout (default: {DEFAULT_PX4_DIR})",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="run Gazebo server-only (HEADLESS=1), recommended on WSL2",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the launch plan without spawning processes",
    )
    parser.add_argument(
        "--gz-boot-delay",
        type=float,
        default=5.0,
        metavar="SECONDS",
        help=(
            "delay before each standalone PX4/Gazebo joiner is started "
            "(default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--heartbeat-timeout",
        type=float,
        default=45.0,
        metavar="SECONDS",
        help=(
            "maximum wait for a MAVLink HEARTBEAT from all three PX4 "
            "UDP endpoints before launching bridges/runtime "
            "(default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--camera-only",
        action="store_true",
        help="launch camera_bridge.py only (skip radar_bridge.py)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"Aegis runtime config (default: {DEFAULT_CONFIG})",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"PX4/Gazebo model name (default: {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--edge-camera",
        default=os.environ.get("AEGIS_EDGE_CAMERA", "simulated"),
        help=(
            "camera source passed to aegis.edge; 'simulated' uses the "
            "truth-based SITL camera (default: %(default)s)"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    arguments.px4_dir = arguments.px4_dir.expanduser()

    if arguments.gz_boot_delay < 0:
        print(
            "--gz-boot-delay must be zero or positive",
            file=sys.stderr,
        )
        return 2

    if arguments.heartbeat_timeout < 0:
        print(
            "--heartbeat-timeout must be zero or positive",
            file=sys.stderr,
        )
        return 2

    if not arguments.config.is_file():
        print(
            f"configuration not found: {arguments.config}",
            file=sys.stderr,
        )
        return 2

    try:
        config = _load_config(arguments.config)
    except (OSError, json.JSONDecodeError) as error:
        print(f"configuration error: {error}", file=sys.stderr)
        return 2

    px4_bin = Path(
        os.environ.get(
            "PX4_BIN",
            arguments.px4_dir
            / "build"
            / "px4_sitl_default"
            / "bin"
            / "px4",
        )
    )
    valid, problems = _validate_environment(
        px4_dir=arguments.px4_dir,
        px4_bin=px4_bin,
        dry_run=arguments.dry_run,
    )

    if not valid and not arguments.dry_run:
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        return 2

    commands, environments = _build_commands(
        arguments, config, px4_bin
    )

    if arguments.dry_run:
        _print_plan(
            commands,
            environments,
            gz_boot_delay=arguments.gz_boot_delay,
            heartbeat_timeout=arguments.heartbeat_timeout,
        )
        return 0

    if not valid:
        for problem in problems:
            print(f"WARNING: {problem}", file=sys.stderr)

    stop_event = threading.Event()

    def _request_stop(signum, frame) -> None:
        stop_event.set()
        print(
            f"\n[launcher] received signal {signum}; stopping",
            flush=True,
        )

    for signal_name in ("SIGINT", "SIGTERM"):
        handler = getattr(signal, signal_name, None)
        if handler is not None:
            signal.signal(handler, _request_stop)

    children: list[tuple[str, subprocess.Popen]] = []

    def _launch(name: str) -> None:
        command = commands[name]
        print(
            f"[launcher] starting {name}: {' '.join(command)}",
            flush=True,
        )
        process = subprocess.Popen(
            command,
            cwd=str(ROOT),
            env=environments[name],
            start_new_session=(os.name == "posix"),
        )
        children.append((name, process))

    def _wait(seconds: float) -> bool:
        return stop_event.wait(seconds)

    try:
        for index, vehicle in enumerate(VEHICLES):
            if stop_event.is_set():
                break

            _launch(vehicle.name)

            if index == len(VEHICLES) - 1:
                continue

            if _wait(arguments.gz_boot_delay):
                break

            process = children[-1][1]
            if process.poll() is not None:
                print(
                    f"[launcher] {vehicle.name} exited during startup "
                    f"({process.returncode})",
                    file=sys.stderr,
                )
                return 1

        if stop_event.is_set():
            return 0

        def _startup_process_problem() -> str | None:
            for process_name, process in children:
                code = process.poll()
                if code is not None:
                    return (
                        f"{process_name} exited during startup with "
                        f"code {code}"
                    )
            return None

        try:
            _wait_for_heartbeats(
                [vehicle.port for vehicle in VEHICLES],
                timeout_s=arguments.heartbeat_timeout,
                stop_event=stop_event,
                process_check=_startup_process_problem,
            )
        except (TimeoutError, RuntimeError, OSError, ImportError) as error:
            print(
                f"[launcher] PX4 readiness failed: {error}",
                file=sys.stderr,
            )
            return 1

        if stop_event.is_set():
            return 0

        startup_order = [
            "camera-bridge",
            "radar-bridge",
            "fly-hostiles",
            "aegis-edge",
            "aegis-runtime",
        ]

        for name in startup_order:
            if stop_event.is_set():
                break
            if name not in commands:
                continue
            _launch(name)
            if name == "fly-hostiles":
                _wait(2.0)

        while not stop_event.is_set():
            for name, process in children:
                code = process.poll()
                if code is not None:
                    print(
                        f"[launcher] {name} exited with code {code}; "
                        "stopping all",
                        file=sys.stderr,
                    )
                    stop_event.set()
                    break
            stop_event.wait(0.5)

        return 0

    except FileNotFoundError as error:
        print(f"[launcher] {error}", file=sys.stderr)
        return 2

    finally:
        _cleanup(children)


if __name__ == "__main__":  # pragma: no cover - script entry point
    raise SystemExit(main())
