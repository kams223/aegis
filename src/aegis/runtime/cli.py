"""Command-line entry point for the Aegis simulator.

    python -m aegis.runtime --scenario intruder

Runs a complete, self-contained counter-drone loop against scripted
ground truth: sensor mesh, fusion, identification, threat assessment,
fleet tasking, and the engagement lifecycle. No hardware is touched.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from aegis.runtime.config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    SystemConfig,
)
from aegis.runtime.preflight import run_preflight
from aegis.runtime.recorder import SessionRecorder
from aegis.runtime.scenario import (
    SCENARIO_NAMES,
    Scenario,
    get_scenario,
)
from aegis.runtime.simulator import (
    DESIGNATION_POLICIES,
    MODES,
    OPERATOR_POLICIES,
    SimulationRunner,
)

logger = logging.getLogger("aegis")

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m aegis.runtime",
        description=(
            "Run the Aegis counter-drone simulator against a scripted "
            "airspace scenario."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python -m aegis.runtime --scenario intruder\n"
            "  python -m aegis.runtime --scenario mixed "
            "--operator approve\n"
            "  python -m aegis.runtime --mode advisory "
            "--scenario swarm --duration 15\n"
        ),
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_RUNTIME_CONFIG_PATH,
        metavar="PATH",
        help=(
            "runtime configuration document "
            f"(default: {DEFAULT_RUNTIME_CONFIG_PATH})"
        ),
    )

    parser.add_argument(
        "--scenario",
        choices=SCENARIO_NAMES,
        default="intruder",
        help="scripted airspace situation (default: intruder)",
    )

    parser.add_argument(
        "--mode",
        choices=MODES,
        default="supervised",
        help=(
            "autonomy mode: advisory only observes, supervised requires "
            "approval, autonomous engages without per-engagement approval "
            "(default: supervised)"
        ),
    )

    parser.add_argument(
        "--designate",
        choices=DESIGNATION_POLICIES,
        default="none",
        help=(
            "hostile-designation policy: none leaves unidentified tracks "
            "under investigation only; zone declares uncooperative "
            "contacts inside the protected airspace hostile and logs each "
            "designation (default: none)"
        ),
    )

    parser.add_argument(
        "--operator",
        choices=OPERATOR_POLICIES,
        default="none",
        help=(
            "headless stand-in for the human operator: none leaves "
            "approvals pending, approve/deny act on them and are logged "
            "as simulated decisions (default: none)"
        ),
    )

    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        metavar="SECONDS",
        help="run time in simulated seconds (default: scenario duration)",
    )

    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        metavar="PATH",
        help="write the run report as JSON to this path",
    )

    parser.add_argument(
        "--record",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            "record detections and decisions as NDJSON, replayable "
            "with the replay sensor adapter"
        ),
    )

    parser.add_argument(
        "--preflight",
        action="store_true",
        help=(
            "check the configuration is fit to fly, then exit "
            "(non-zero when a blocking check fails)"
        ),
    )

    parser.add_argument(
        "--log-level",
        choices=LOG_LEVELS,
        default="INFO",
        help="logging verbosity (default: INFO)",
    )

    return parser


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s %(levelname)-7s %(name)-22s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
        force=True,
    )


def print_header(
    scenario: Scenario,
    mode: str,
    operator: str,
    designate: str,
    config_path: Path,
    config: SystemConfig,
) -> None:
    rule = "=" * 68

    print(rule)
    print("  AEGIS — COUNTER-DRONE SIMULATION")
    print(rule)
    print(f"  scenario   {scenario.name}")
    print(f"  duration   {scenario.duration_s:.0f} s")
    print(
        f"  mode       {mode}  "
        f"(operator: {operator}, designate: {designate})"
    )
    print(f"  config     {config_path}")
    print(
        f"  mesh       {len(config.sensors)} sensors, "
        f"{len(config.drones)} vehicles, "
        f"{len(config.geofences)} zones"
    )
    print(f"  {scenario.description}")
    print(rule)
    print()


def print_report(report, operator: str) -> None:
    print()
    print("-" * 68)
    print("  SIMULATION REPORT")
    print("-" * 68)

    for line in report.summary_lines():
        print(f"  {line}")

    print("-" * 68)

    if operator == "none" and report.engagement_states.get(
        "awaiting_human"
    ):
        print(
            "  NOTE  Engagements are awaiting a human decision. "
            "No operator is\n"
            "        simulated by default; re-run with "
            "--operator approve to\n"
            "        see the rest of the chain."
        )
        print("-" * 68)

    print()


def write_report(report, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report.to_dict(), indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"  report written to {path}")


def print_preflight(report, path: Path) -> None:
    """Print a deployment-gate report."""

    print()
    print(f"preflight {path}")
    print()

    for line in report.summary_lines():
        print(line)

    print()

    if report.ready:
        print(
            f"READY  ({len(report.warnings)} advisory "
            f"warning(s))"
        )
    else:
        names = ", ".join(
            check.name for check in report.blocking_failures
        )
        print(f"NOT READY  blocking: {names}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)

    configure_logging(arguments.log_level)

    try:
        config = SystemConfig.from_file(arguments.config)

    except (FileNotFoundError, ValueError) as error:
        print(f"CONFIGURATION ERROR: {error}", file=sys.stderr)
        return 1

    if arguments.preflight:
        report = run_preflight(config, environment=os.environ)
        print_preflight(report, arguments.config)
        return 0 if report.ready else 1

    recorder = None

    if arguments.record is not None:
        recorder = SessionRecorder(arguments.record)

    try:
        scenario = get_scenario(arguments.scenario)
        runner = SimulationRunner(
            scenario=scenario,
            mode=arguments.mode,
            operator=arguments.operator,
            designate=arguments.designate,
            config=config,
            recorder=recorder,
        )

    except (FileNotFoundError, ValueError) as error:
        print(f"CONFIGURATION ERROR: {error}", file=sys.stderr)
        return 1

    if recorder is not None:
        recorder.record_event(
            "session_start",
            scenario=arguments.scenario,
            mode=arguments.mode,
            operator=arguments.operator,
            designate=arguments.designate,
            config=str(arguments.config),
        )

    print_header(
        scenario,
        arguments.mode,
        arguments.operator,
        arguments.designate,
        arguments.config,
        runner.config,
    )

    try:
        report = asyncio.run(runner.run(arguments.duration))

    except KeyboardInterrupt:
        logger.warning("interrupted by operator")

        if recorder is not None:
            recorder.record_event("session_end", reason="interrupted")
            recorder.close()

        return 130

    print_report(report, arguments.operator)

    if arguments.json_out is not None:
        write_report(report, arguments.json_out)

    if recorder is not None:
        recorder.record_event(
            "session_end",
            reason="completed",
            detections=recorder.counts.detections,
            events=recorder.counts.events,
            dropped=recorder.counts.dropped,
        )
        recorder.close()
        print(f"  session recorded to {recorder.path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
