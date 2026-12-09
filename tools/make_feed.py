"""Write a raw radar feed from a scenario's ground truth.

    python tools/make_feed.py --scenario intruder --duration 30 \
        --out feeds/intruder.ndjson

Point a `radar_feed` sensor at the result to run the strict ingest path
in a live simulation instead of injecting finished detections.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "src")
)

from aegis.runtime.feed import write_polar_feed
from aegis.runtime.scenario import SCENARIO_NAMES, get_scenario


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/make_feed.py",
        description="Generate a polar radar feed from a scenario.",
    )

    parser.add_argument(
        "--scenario",
        choices=SCENARIO_NAMES,
        default="intruder",
        help="scenario to measure (default: intruder)",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        metavar="SECONDS",
        help="feed duration (default: scenario duration)",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=10.0,
        metavar="HZ",
        help="measurement rate (default: 10)",
    )
    parser.add_argument(
        "--range-sigma",
        type=float,
        default=5.0,
        metavar="METRES",
        help="range noise standard deviation (default: 5)",
    )
    parser.add_argument(
        "--angular-sigma",
        type=float,
        default=0.3,
        metavar="DEGREES",
        help="bearing noise standard deviation (default: 0.3)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        metavar="PATH",
        help="where to write the NDJSON feed",
    )

    arguments = parser.parse_args(argv)

    try:
        scenario = get_scenario(arguments.scenario)

        path = write_polar_feed(
            scenario,
            arguments.out,
            duration_s=arguments.duration,
            rate_hz=arguments.rate,
            range_sigma_m=arguments.range_sigma,
            angular_sigma_deg=arguments.angular_sigma,
        )

    except (FileNotFoundError, ValueError) as error:
        print(f"FEED ERROR: {error}", file=sys.stderr)
        return 1

    lines = sum(
        1
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )

    print(f"wrote {lines} measurements to {path}")
    print(
        "point a radar_feed sensor at it: "
        f'{{"adapter": "radar_feed", "params": {{"path": "{path}"}}}}'
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
