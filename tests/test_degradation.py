"""Tests for the degradation policy.

The property under test is the one that matters: as the picture thins,
permitted behaviour must shrink — never grow.
"""

from aegis.runtime.degradation import (
    AutonomyLevel,
    DegradationPolicy,
    DegradationThresholds,
)
from aegis.runtime.health import HealthMonitor


def _health(sensor_ids) -> HealthMonitor:
    monitor = HealthMonitor()

    for sensor_id in sensor_ids:
        monitor.register(sensor_id, "sensor")
        monitor.heartbeat(sensor_id)

    return monitor


def _policy(monitor, **thresholds) -> DegradationPolicy:
    return DegradationPolicy(
        health=monitor,
        thresholds=DegradationThresholds(**thresholds),
    )


# ---------------------------------------------------------------------------
# levels
# ---------------------------------------------------------------------------


def test_every_sensor_healthy_is_full_autonomy():
    policy = _policy(_health(["a", "b", "c"]))

    permissions = policy.evaluate(0.0)

    assert permissions.level is AutonomyLevel.FULL
    assert permissions.allow_tasking is True
    assert permissions.allow_designation is True
    assert permissions.allow_new_engagement is True
    assert permissions.require_human_review is False
    assert permissions.healthy_sensors == 3


def test_one_lost_sensor_stops_new_designation():
    monitor = _health(["a", "b", "c"])
    policy = _policy(monitor, sensor_grace_s=0.0)

    monitor.record_error("a", "injected failure")

    permissions = policy.evaluate(1.0)

    assert permissions.level is AutonomyLevel.REDUCED
    assert permissions.allow_designation is False
    assert permissions.allow_new_engagement is True
    assert permissions.require_human_review is True


def test_below_the_engagement_minimum_is_investigation_only():
    monitor = _health(["a", "b", "c"])
    policy = _policy(
        monitor,
        sensor_grace_s=0.0,
        minimum_sensors_for_engagement=2,
    )

    monitor.record_error("a", "injected failure")
    monitor.record_error("b", "injected failure")

    permissions = policy.evaluate(1.0)

    assert permissions.level is AutonomyLevel.MINIMAL
    assert permissions.allow_new_engagement is False
    assert permissions.allow_designation is False
    # investigating is how information is regained
    assert permissions.allow_tasking is True


def test_losing_every_sensor_stops_tasking():
    monitor = _health(["a", "b"])
    policy = _policy(monitor, sensor_grace_s=0.0)

    monitor.record_error("a", "injected failure")
    monitor.record_error("b", "injected failure")

    permissions = policy.evaluate(1.0)

    assert permissions.level is AutonomyLevel.BLIND
    assert permissions.allow_tasking is False
    assert permissions.allow_new_engagement is False


# ---------------------------------------------------------------------------
# grace and recovery
# ---------------------------------------------------------------------------


def test_grace_period_delays_degradation():
    monitor = _health(["a", "b", "c"])
    policy = _policy(monitor, sensor_grace_s=5.0)

    policy.evaluate(0.0)
    monitor.record_error("a", "transient")

    assert policy.evaluate(10.0).level is AutonomyLevel.FULL
    assert policy.evaluate(14.0).level is AutonomyLevel.FULL
    assert policy.evaluate(15.0).level is AutonomyLevel.REDUCED


def test_recovery_restores_full_autonomy():
    monitor = _health(["a", "b", "c"])
    policy = _policy(monitor, sensor_grace_s=0.0)

    monitor.record_error("a", "injected failure")
    assert policy.evaluate(1.0).level is AutonomyLevel.REDUCED

    monitor.heartbeat("a")

    assert policy.evaluate(2.0).level is AutonomyLevel.FULL


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_thresholds_are_configurable():
    policy = _policy(
        _health(["a", "b", "c"]),
        minimum_sensors_for_engagement=3,
        sensor_grace_s=0.0,
    )

    assert policy.evaluate(0.0).level is AutonomyLevel.FULL

    health = policy.health
    health.record_error("a", "injected failure")

    permissions = policy.evaluate(1.0)

    assert permissions.level is AutonomyLevel.MINIMAL
    assert permissions.allow_new_engagement is False


def test_permissions_serialise_for_reports():
    policy = _policy(_health(["a", "b"]))

    payload = policy.evaluate(0.0).to_dict()

    assert payload["level"] == "FULL"
    assert payload["healthy_sensors"] == 2
    assert payload["allow_new_engagement"] is True


def test_permissions_are_lazy_until_first_evaluation():
    policy = _policy(_health(["a", "b"]))

    assert policy.permits_tasking() is True
    assert policy.permissions.level is AutonomyLevel.FULL
