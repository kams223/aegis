"""Tests for failsafe supervision.

The manager is pure, so most of this runs against synthetic telemetry with
an explicit clock. The last two tests check that applying a decision
actually takes authority away and stops the engagement.
"""

import pytest

from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
    DroneState,
    DroneTelemetry,
    EngagementState,
    IffStatus,
    UnifiedTrack,
)
from aegis.engagement.manager import EngagementManager
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.fleet.authority import (
    AuthorityGuard,
    AuthorityRegistry,
    CommandAuthority,
)
from aegis.fleet.fleet_manager import FleetManager
from aegis.runtime.failsafe import (
    FailsafeAction,
    FailsafeCondition,
    FailsafeManager,
    FailsafeThresholds,
    apply_decision,
)
from aegis.threat.airspace import AirspaceZone, ZoneType

DRONE = "interceptor_01"


def _telemetry(**overrides) -> DroneTelemetry:
    values = {
        "drone_id": DRONE,
        "timestamp_utc": 0.0,
        "x": 0.0,
        "y": 0.0,
        "z": 50.0,
        "vx": 0.0,
        "vy": 0.0,
        "vz": 0.0,
        "heading": 0.0,
        "state": DroneState.PATROL,
        "battery_pct": 85.0,
        "gps_fix": 3,
    }
    values.update(overrides)
    return DroneTelemetry(**values)


def _manager(**threshold_overrides) -> FailsafeManager:
    return FailsafeManager(
        thresholds=FailsafeThresholds(**threshold_overrides)
    )


# ---------------------------------------------------------------------------
# healthy vehicles
# ---------------------------------------------------------------------------


def test_healthy_vehicle_produces_no_decision():
    manager = _manager()

    assert manager.evaluate(DRONE, _telemetry(), 0.0) is None
    assert manager.evaluate(DRONE, _telemetry(), 1.0) is None
    assert manager.events == []


def test_unknown_vehicle_does_not_trigger_heartbeat_loss():
    manager = _manager()

    # never seen, so there is nothing to have lost
    assert manager.evaluate(DRONE, None, 0.0) is None


# ---------------------------------------------------------------------------
# battery
# ---------------------------------------------------------------------------


def test_battery_warning_only_warns():
    manager = _manager()

    decision = manager.evaluate(
        DRONE, _telemetry(battery_pct=25.0), 0.0
    )

    assert decision is not None
    assert decision.action is FailsafeAction.WARN
    assert decision.condition is FailsafeCondition.BATTERY_WARNING


def test_low_battery_returns_home():
    manager = _manager()

    decision = manager.evaluate(
        DRONE, _telemetry(battery_pct=15.0), 0.0
    )

    assert decision.action is FailsafeAction.RTL
    assert decision.condition is FailsafeCondition.BATTERY_LOW


def test_critical_battery_lands():
    manager = _manager()

    decision = manager.evaluate(
        DRONE, _telemetry(battery_pct=5.0), 0.0
    )

    assert decision.action is FailsafeAction.LAND
    assert decision.condition is FailsafeCondition.BATTERY_CRITICAL


def test_critical_battery_wins_over_gps_loss():
    manager = _manager()

    decision = manager.evaluate(
        DRONE, _telemetry(battery_pct=5.0, gps_fix=0), 0.0
    )

    assert decision.condition is FailsafeCondition.BATTERY_CRITICAL
    assert decision.action is FailsafeAction.LAND


# ---------------------------------------------------------------------------
# link and navigation
# ---------------------------------------------------------------------------


def test_gps_loss_holds():
    manager = _manager()

    decision = manager.evaluate(
        DRONE, _telemetry(gps_fix=0), 0.0
    )

    assert decision.action is FailsafeAction.HOLD
    assert decision.condition is FailsafeCondition.GPS_LOST


def test_persistent_condition_escalates_to_landing():
    manager = _manager(escalate_after_s=1.0)

    first = manager.evaluate(DRONE, _telemetry(gps_fix=0), 0.0)
    assert first.action is FailsafeAction.HOLD

    # no change before the escalation interval
    assert manager.evaluate(DRONE, _telemetry(gps_fix=0), 0.5) is None

    second = manager.evaluate(DRONE, _telemetry(gps_fix=0), 1.0)
    assert second.action is FailsafeAction.RTL

    third = manager.evaluate(DRONE, _telemetry(gps_fix=0), 2.0)
    assert third.action is FailsafeAction.LAND

    # capped: it stays at LAND rather than inventing a worse action
    assert manager.evaluate(DRONE, _telemetry(gps_fix=0), 3.0) is None


def test_heartbeat_loss_after_stale_telemetry():
    manager = _manager(heartbeat_timeout_s=2.0)

    assert manager.evaluate(DRONE, _telemetry(), 10.0) is None

    decision = manager.evaluate(DRONE, None, 13.0)

    assert decision is not None
    assert decision.condition is FailsafeCondition.HEARTBEAT_LOST
    assert decision.action is FailsafeAction.RTL


def test_short_gap_does_not_trigger_heartbeat_loss():
    manager = _manager(heartbeat_timeout_s=2.0)

    manager.evaluate(DRONE, _telemetry(), 10.0)

    assert manager.evaluate(DRONE, None, 11.0) is None


def test_geofence_breach_returns_home():
    zone = AirspaceZone(
        name="operating",
        zone_type=ZoneType.ENGAGEMENT,
        vertices=[
            (-100.0, -100.0),
            (100.0, -100.0),
            (100.0, 100.0),
            (-100.0, 100.0),
        ],
    )

    manager = FailsafeManager(containment_zone=zone)

    assert manager.evaluate(DRONE, _telemetry(), 0.0) is None

    decision = manager.evaluate(
        DRONE, _telemetry(x=500.0), 0.1
    )

    assert decision.condition is FailsafeCondition.GEOFENCE_BREACH
    assert decision.action is FailsafeAction.RTL


def test_clearing_a_condition_resets_the_vehicle():
    manager = _manager()

    manager.evaluate(DRONE, _telemetry(gps_fix=0), 0.0)

    cleared = manager.evaluate(DRONE, _telemetry(), 1.0)

    assert cleared is not None
    assert cleared.action is FailsafeAction.NONE
    assert cleared.condition is FailsafeCondition.GPS_LOST

    assert manager.evaluate(DRONE, _telemetry(), 2.0) is None


# ---------------------------------------------------------------------------
# applying a decision
# ---------------------------------------------------------------------------


def _guarded_drone():
    registry = AuthorityRegistry()
    registry.register(DRONE)
    registry.grant(DRONE, "test")

    drone = AegisNativeDrone(
        DRONE,
        "I-001",
        DroneRole.INTERCEPTOR,
        Capability.RF_JAMMER,
    )

    return AuthorityGuard(drone, registry), registry, drone


async def test_applying_a_decision_takes_authority_and_commits_home():
    guard, registry, drone = _guarded_drone()

    manager = _manager()
    decision = manager.evaluate(
        DRONE, _telemetry(battery_pct=15.0), 0.0
    )

    await apply_decision(decision, guard, registry)

    assert registry.get(DRONE) is CommandAuthority.SAFE
    assert drone.current_state is DroneState.RETURNING


async def test_warning_does_not_take_authority():
    guard, registry, _ = _guarded_drone()

    manager = _manager()
    decision = manager.evaluate(
        DRONE, _telemetry(battery_pct=25.0), 0.0
    )

    await apply_decision(decision, guard, registry)

    assert registry.get(DRONE) is CommandAuthority.AEGIS


async def test_applying_a_decision_aborts_that_interceptors_engagements():
    guard, registry, _ = _guarded_drone()

    fleet = FleetManager()
    engagements = EngagementManager(fleet)

    other_track = UnifiedTrack(
        track_id="T-other",
        iff_status=IffStatus.HOSTILE,
        threat_score=0.9,
    )

    def _queue(track_id: str, interceptor_id: str):
        track = UnifiedTrack(
            track_id=track_id,
            iff_status=IffStatus.HOSTILE,
            threat_score=0.9,
        )
        record = engagements.queue(
            track, interceptor_id, CountermeasureType.RF_JAM
        )
        engagements.approve(record.engagement_id)
        return record

    mine = _queue("T-1", DRONE)
    theirs = _queue("T-2", "interceptor_02")
    del other_track

    manager = _manager()
    decision = manager.evaluate(
        DRONE, _telemetry(battery_pct=5.0), 0.0
    )

    await apply_decision(decision, guard, registry, engagements)

    assert (
        engagements.get(mine.engagement_id).state
        is EngagementState.ABORTED
    )
    assert (
        engagements.get(theirs.engagement_id).state
        is EngagementState.APPROVED
    )
    assert "failsafe" in (
        engagements.get(mine.engagement_id).result_summary
    )
