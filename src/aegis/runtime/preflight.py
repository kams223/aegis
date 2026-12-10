"""Deployment gate: refuse to fly on an unfinished configuration.

Every check answers a question an operator should ask before handing Aegis
control of a real vehicle:

* is the site defined?  (origin, airspace)
* can I see?            (sensors, recordings, degradation thresholds)
* can I act?            (vehicles, roles)
* will it stop?         (containment volume, engagement governance)
* is anything still on a simulator default?

A blocking failure means the system must not be armed. An advisory one
means fly, but know what you are flying with.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from aegis.runtime.config import SystemConfig
from aegis.threat.airspace import ZoneType


@dataclass(frozen=True)
class Check:
    """One preflight question and its answer."""

    name: str
    passed: bool
    blocking: bool
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "passed": self.passed,
            "blocking": self.blocking,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class PreflightReport:
    checks: tuple[Check, ...]

    @property
    def blocking_failures(self) -> tuple[Check, ...]:
        return tuple(
            check
            for check in self.checks
            if check.blocking and not check.passed
        )

    @property
    def warnings(self) -> tuple[Check, ...]:
        return tuple(
            check
            for check in self.checks
            if not check.blocking and not check.passed
        )

    @property
    def ready(self) -> bool:
        return not self.blocking_failures

    def to_dict(self) -> dict:
        return {
            "ready": self.ready,
            "checks": [check.to_dict() for check in self.checks],
            "blocking": [
                check.name for check in self.blocking_failures
            ],
            "advisory": [
                check.name for check in self.warnings
            ],
        }

    def summary_lines(self) -> list[str]:
        lines = []

        for check in self.checks:
            if check.passed:
                mark = "ok"
            elif check.blocking:
                mark = "FAIL"
            else:
                mark = "warn"

            lines.append(
                f"  {mark:<4} {check.name:<22} {check.detail}"
            )

        return lines


class PreflightError(RuntimeError):
    """Raised when a configuration is not fit to fly."""

    def __init__(self, failures: tuple[Check, ...]) -> None:
        self.failures = failures
        names = ", ".join(check.name for check in failures)
        super().__init__(f"preflight failed: {names}")


def run_preflight(
    config: SystemConfig,
    *,
    root: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> PreflightReport:
    """Answer every preflight question for one configuration."""

    base = Path(".") if root is None else Path(root)

    checks: list[Check] = []

    checks.append(_sensors(config, base))
    checks.append(_stereo(config))
    checks.append(_localisation(config))
    checks.append(_terrain(config, base))
    checks.append(_vehicles(config))
    checks.append(_containment(config))
    checks.append(_governance(config))
    checks.append(_airspace(config))
    checks.extend(_advisories(config, environment))

    return PreflightReport(tuple(checks))


def assert_ready(report: PreflightReport) -> None:
    """Raise unless every blocking check passed."""

    if not report.ready:
        raise PreflightError(report.blocking_failures)


# ---------------------------------------------------------------------------
# blocking checks
# ---------------------------------------------------------------------------


def _sensors(config: SystemConfig, root: Path) -> Check:
    if not config.sensors:
        return Check(
            "sensors",
            False,
            True,
            "no sensors configured: Aegis would be blind",
        )

    missing = []

    for sensor in config.sensors:
        if sensor.adapter != "replay":
            continue

        path = sensor.params.get("path")

        if not path:
            missing.append(f"{sensor.sensor_id} (no path)")
        elif not (root / path).is_file():
            missing.append(f"{sensor.sensor_id} ({path})")

    if missing:
        return Check(
            "sensors",
            False,
            True,
            "missing recordings: " + ", ".join(missing),
        )

    return Check(
        "sensors",
        True,
        True,
        f"{len(config.sensors)} configured",
    )


RANGING_ADAPTERS = frozenset(
    {"radar_feed", "udp_radar", "simulated_radar", "stereo_camera"}
)
RADAR_ADAPTERS = frozenset(
    {"radar_feed", "udp_radar", "simulated_radar"}
)


def _stereo(config: SystemConfig) -> Check:
    """A stereo pair without two usable calibrations localises nothing."""

    broken = []
    found = False

    for sensor in config.sensors:
        if sensor.adapter != "stereo_camera":
            continue

        found = True

        for name in ("left", "right"):
            calibration = sensor.params.get(name)

            if not isinstance(calibration, dict):
                broken.append(f"{sensor.sensor_id}.{name} (missing)")
                continue

            try:
                fx = float(calibration["fx_px"])
                fy = float(calibration["fy_px"])
                float(calibration["cx_px"])
                float(calibration["cy_px"])

            except (KeyError, TypeError, ValueError):
                broken.append(f"{sensor.sensor_id}.{name} (intrinsics)")
                continue

            if fx <= 0.0 or fy <= 0.0:
                broken.append(f"{sensor.sensor_id}.{name} (focal <= 0)")

    if broken:
        return Check(
            "stereo",
            False,
            True,
            "invalid calibration: " + ", ".join(broken),
        )

    return Check(
        "stereo",
        True,
        True,
        "stereo pair calibrated" if found else "no stereo cameras",
    )


def _localisation(config: SystemConfig) -> Check:
    """A bearing is not a position: something must produce a 3D fix."""

    if any(
        sensor.adapter in RANGING_ADAPTERS
        for sensor in config.sensors
    ):
        return Check(
            "localisation", True, True, "a ranging source is present"
        )

    return Check(
        "localisation",
        False,
        True,
        "no sensor can produce a 3D position: a bearing alone is "
        "not a track (add a second camera or a radar)",
    )


def _terrain(config: SystemConfig, root: Path) -> Check:
    """A site that names terrain must be able to read it."""

    if config.terrain is None:
        return Check("terrain", True, True, "no terrain configured")

    path = root / config.terrain.path

    if not path.is_file():
        return Check(
            "terrain",
            False,
            True,
            f"terrain file not found: {config.terrain.path}",
        )

    return Check(
        "terrain",
        True,
        True,
        f"{config.terrain.path} "
        f"(margin {config.terrain.safety_margin_m:.0f} m)",
    )


def _vehicles(config: SystemConfig) -> Check:
    if not config.drones:
        return Check(
            "vehicles",
            False,
            True,
            "no vehicles configured: nothing to task",
        )

    return Check(
        "vehicles",
        True,
        True,
        f"{len(config.drones)} configured",
    )


def _containment(config: SystemConfig) -> Check:
    if config.operating_volume is None:
        return Check(
            "containment",
            False,
            True,
            "no operating_volume: the containment failsafe is disarmed",
        )

    volume = config.operating_volume

    return Check(
        "containment",
        True,
        True,
        f"{len(volume.vertices)} vertices, "
        f"{volume.min_altitude_m:.0f}-"
        f"{volume.max_altitude_m:.0f} m",
    )


def _governance(config: SystemConfig) -> Check:
    problems = []

    if config.engagement.allow_kinetic_autonomous:
        problems.append("autonomous kinetic release requested")

    if config.engagement.auto_escalate_on_timeout:
        problems.append("approval timeout would fail open")

    if not config.engagement.require_human_confirmation:
        problems.append("human confirmation disabled")

    if problems:
        return Check(
            "engagement",
            False,
            True,
            "; ".join(problems),
        )

    return Check(
        "engagement",
        True,
        True,
        "human confirmation required",
    )


def _airspace(config: SystemConfig) -> Check:
    authorising = [
        zone
        for zone in config.geofences
        if zone.zone_type
        in (ZoneType.ENGAGEMENT, ZoneType.NO_FLY)
    ]

    if not authorising:
        return Check(
            "airspace",
            False,
            False,
            "no engagement or no-fly zone: ROE denies every "
            "engagement (fails closed)",
        )

    return Check(
        "airspace",
        True,
        True,
        f"{len(authorising)} authorising zone(s)",
    )


# ---------------------------------------------------------------------------
# advisories
# ---------------------------------------------------------------------------


def _advisories(
    config: SystemConfig,
    environment: Mapping[str, str] | None,
) -> list[Check]:
    checks: list[Check] = []

    simulated = [
        drone.drone_id
        for drone in config.drones
        if drone.adapter == "aegis_native"
    ]

    checks.append(
        Check(
            "simulated_vehicles",
            not simulated,
            False,
            (
                "simulated: " + ", ".join(simulated)
                if simulated
                else "every vehicle is a real adapter"
            ),
        )
    )

    has_radar = any(
        sensor.adapter in RADAR_ADAPTERS
        for sensor in config.sensors
    )

    checks.append(
        Check(
            "sensor_mix",
            has_radar,
            False,
            (
                "radar present"
                if has_radar
                else "camera-only: range comes from triangulation, so "
                "accuracy falls off with distance"
            ),
        )
    )

    # designation is gated at least as strictly as engagement, so warn on
    # whichever threshold a site cannot actually satisfy
    floor = max(
        config.degradation.minimum_sensors_for_engagement,
        config.degradation.minimum_sensors_for_designation,
    )

    checks.append(
        Check(
            "degradation",
            floor <= len(config.sensors),
            False,
            f"designation and engagement need {floor} of "
            f"{len(config.sensors)} sensors",
        )
    )

    if environment is not None:
        variable = config.console.token_env
        present = bool(environment.get(variable))

        checks.append(
            Check(
                "console",
                present,
                False,
                (
                    f"{variable} is set"
                    if present
                    else f"{variable} is unset: the console will "
                    "refuse every request"
                ),
            )
        )

    return checks
