"""Tests for the deployment gate.

The gate exists to stop a real flight on a configuration that was only
ever meant for a simulator, and to stop a flight whose safety settings
were loosened.
"""

import json
from pathlib import Path

import pytest

from aegis.runtime.cli import main
from aegis.runtime.config import SystemConfig
from aegis.runtime.preflight import (
    PreflightError,
    assert_ready,
    run_preflight,
)

SITL = Path("configs/sitl.json")
RUNTIME = Path("configs/runtime.json")
RECORDING = "tests/fixtures/replays/straight_line.ndjson"


def _load(path=SITL, mutate=None) -> SystemConfig:
    document = json.loads(Path(path).read_text(encoding="utf-8"))

    if mutate is not None:
        mutate(document)

    return SystemConfig.from_dict(document)


def _check(report, name):
    return next(
        check for check in report.checks if check.name == name
    )


# ---------------------------------------------------------------------------
# the two shipped configurations
# ---------------------------------------------------------------------------


def test_sitl_configuration_is_ready_to_fly():
    report = run_preflight(_load(SITL))

    assert report.ready is True
    assert report.blocking_failures == ()
    assert report.warnings == ()


def test_the_simulator_configuration_is_refused():
    report = run_preflight(_load(RUNTIME))

    assert report.ready is False

    names = [check.name for check in report.blocking_failures]

    assert "containment" in names


def test_simulated_vehicles_are_an_advisory_not_a_blocker():
    report = run_preflight(_load(RUNTIME))

    advisory = _check(report, "simulated_vehicles")

    assert advisory.passed is False
    assert advisory.blocking is False
    assert "interceptor_01" in advisory.detail


def test_the_site_example_configuration_is_ready_to_fly():
    config = SystemConfig.from_file(
        Path("configs/site.example.json")
    )

    report = run_preflight(config)

    assert report.ready is True
    assert report.blocking_failures == ()


# ---------------------------------------------------------------------------
# governance
# ---------------------------------------------------------------------------


def test_autonomous_kinetic_release_blocks_deployment():
    def mutate(document):
        document["engagement"]["allow_kinetic_autonomous"] = True

    report = run_preflight(_load(SITL, mutate))

    assert report.ready is False
    assert _check(report, "engagement").passed is False


def test_disabling_human_confirmation_blocks_deployment():
    def mutate(document):
        document["engagement"][
            "require_human_confirmation"
        ] = False

    report = run_preflight(_load(SITL, mutate))

    assert report.ready is False
    assert _check(report, "engagement").passed is False


def test_a_fail_open_timeout_blocks_deployment():
    def mutate(document):
        document["engagement"]["auto_escalate_on_timeout"] = True

    report = run_preflight(_load(SITL, mutate))

    assert report.ready is False
    assert "fail open" in _check(report, "engagement").detail


# ---------------------------------------------------------------------------
# sensors
# ---------------------------------------------------------------------------


def test_missing_recording_blocks_deployment():
    def mutate(document):
        document["sensors"][0]["adapter"] = "replay"
        document["sensors"][0]["params"] = {
            "path": "tests/fixtures/replays/absent.ndjson"
        }

    report = run_preflight(_load(SITL, mutate))

    assert report.ready is False

    sensors = _check(report, "sensors")

    assert sensors.passed is False
    assert "absent.ndjson" in sensors.detail


def test_an_available_recording_passes():
    def mutate(document):
        document["sensors"][0]["adapter"] = "replay"
        document["sensors"][0]["params"] = {"path": RECORDING}

    report = run_preflight(_load(SITL, mutate))

    assert _check(report, "sensors").passed is True


def test_degradation_threshold_above_the_sensor_count_is_advisory():
    def mutate(document):
        document["degradation"][
            "minimum_sensors_for_engagement"
        ] = 3

    report = run_preflight(_load(SITL, mutate))

    advisory = _check(report, "degradation")

    assert advisory.passed is False
    assert advisory.blocking is False

    # an impossible threshold is a bad setting, not an unsafe airframe
    assert report.ready is True


# ---------------------------------------------------------------------------
# the gate itself
# ---------------------------------------------------------------------------


def test_a_designation_threshold_the_site_cannot_meet_is_advisory():
    """A single-sensor site with the shipped threshold can never designate."""

    def mutate(document):
        document["degradation"][
            "minimum_sensors_for_designation"
        ] = 2

    report = run_preflight(_load(SITL, mutate))

    advisory = _check(report, "degradation")

    assert advisory.passed is False
    assert "need 2 of 1" in advisory.detail


def test_assert_ready_names_the_blocking_failures():
    report = run_preflight(_load(RUNTIME))

    with pytest.raises(PreflightError, match="containment"):
        assert_ready(report)


def test_report_serialises_for_records():
    payload = run_preflight(_load(RUNTIME)).to_dict()

    assert payload["ready"] is False
    assert "containment" in payload["blocking"]
    assert isinstance(payload["checks"], list)


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------


def test_cli_preflight_passes_on_a_ready_configuration():
    assert main(["--preflight", "--config", str(SITL)]) == 0


def test_cli_preflight_fails_on_the_simulator_configuration():
    assert main(["--preflight", "--config", str(RUNTIME)]) == 1


def test_cli_reports_a_missing_configuration():
    assert main(["--preflight", "--config", "configs/absent.json"]) == 1
