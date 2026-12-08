"""Tests for airspace enforcement in the rules of engagement.

`engagement_zones_only` used to be a field nobody read. These tests pin
the behaviour: action is permitted only inside an authorized volume, and
the absence of an airspace model denies rather than allows.
"""

import pytest

from aegis.core.types import (
    CountermeasureType,
    IffStatus,
    UnifiedTrack,
)
from aegis.engagement.roe import (
    EngagementDecision,
    ROEConfig,
    ROEEngine,
)
from aegis.threat.airspace import (
    AirspaceMonitor,
    AirspaceZone,
    ZoneType,
)

SQUARE = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0), (0.0, 100.0)]


def _zone(
    zone_type: ZoneType,
    vertices=None,
    min_altitude_m: float = 0.0,
    max_altitude_m: float = float("inf"),
) -> AirspaceZone:
    return AirspaceZone(
        name=zone_type.value,
        zone_type=zone_type,
        vertices=list(vertices or SQUARE),
        min_altitude_m=min_altitude_m,
        max_altitude_m=max_altitude_m,
    )


def _monitor(*zones: AirspaceZone) -> AirspaceMonitor:
    monitor = AirspaceMonitor()

    for zone in zones:
        monitor.add_zone(zone)

    return monitor


def _track(
    x: float = 50.0,
    y: float = 50.0,
    z: float = 80.0,
    threat_score: float = 0.9,
) -> UnifiedTrack:
    return UnifiedTrack(
        track_id="T-1",
        x=x,
        y=y,
        z=z,
        threat_score=threat_score,
        iff_status=IffStatus.HOSTILE,
    )


def _engine(
    monitor: AirspaceMonitor | None,
    zones_only: bool = True,
    require_human: bool = False,
) -> ROEEngine:
    return ROEEngine(
        ROEConfig(
            require_human_confirmation=require_human,
            engagement_zones_only=zones_only,
            allow_kinetic_autonomous=False,
        ),
        airspace_monitor=monitor,
    )


# ---------------------------------------------------------------------------
# permitted airspace
# ---------------------------------------------------------------------------


def test_engagement_inside_a_protected_volume_is_permitted():
    engine = _engine(_monitor(_zone(ZoneType.NO_FLY)))

    decision = engine.evaluate(
        _track(), CountermeasureType.RF_JAM, 0
    )

    assert decision is EngagementDecision.APPROVED


def test_engagement_inside_an_engagement_volume_is_permitted():
    engine = _engine(_monitor(_zone(ZoneType.ENGAGEMENT)))

    decision = engine.evaluate(
        _track(), CountermeasureType.RF_JAM, 0
    )

    assert decision is EngagementDecision.APPROVED


def test_authorized_airspace_helper_reports_membership():
    engine = _engine(_monitor(_zone(ZoneType.NO_FLY)))

    assert engine.is_inside_authorized_airspace(_track()) is True
    assert (
        engine.is_inside_authorized_airspace(_track(x=500.0))
        is False
    )


# ---------------------------------------------------------------------------
# denied airspace
# ---------------------------------------------------------------------------


def test_engagement_outside_authorized_airspace_is_denied():
    engine = _engine(_monitor(_zone(ZoneType.NO_FLY)))

    decision = engine.evaluate(
        _track(x=500.0), CountermeasureType.RF_JAM, 0
    )

    assert decision is EngagementDecision.DENIED


def test_restricted_and_civilian_zones_do_not_authorize():
    for zone_type in (
        ZoneType.RESTRICTED,
        ZoneType.CIVILIAN_CORRIDOR,
    ):
        engine = _engine(_monitor(_zone(zone_type)))

        decision = engine.evaluate(
            _track(), CountermeasureType.RF_JAM, 0
        )

        assert decision is EngagementDecision.DENIED


def test_altitude_bounds_are_respected():
    engine = _engine(
        _monitor(
            _zone(ZoneType.NO_FLY, max_altitude_m=100.0)
        )
    )

    assert (
        engine.evaluate(
            _track(z=200.0), CountermeasureType.RF_JAM, 0
        )
        is EngagementDecision.DENIED
    )


def test_missing_airspace_model_fails_closed():
    engine = _engine(None)

    decision = engine.evaluate(
        _track(), CountermeasureType.RF_JAM, 0
    )

    assert decision is EngagementDecision.DENIED


def test_denial_ignores_threat_score():
    engine = _engine(_monitor(_zone(ZoneType.NO_FLY)))

    decision = engine.evaluate(
        _track(x=500.0, threat_score=1.0),
        CountermeasureType.RF_JAM,
        0,
    )

    assert decision is EngagementDecision.DENIED


# ---------------------------------------------------------------------------
# opt-out
# ---------------------------------------------------------------------------


def test_rule_can_be_disabled_for_direct_library_use():
    engine = _engine(None, zones_only=False)

    decision = engine.evaluate(
        _track(x=500.0), CountermeasureType.RF_JAM, 0
    )

    assert decision is EngagementDecision.APPROVED


def test_human_confirmation_still_applies_inside_airspace():
    engine = _engine(
        _monitor(_zone(ZoneType.NO_FLY)), require_human=True
    )

    decision = engine.evaluate(
        _track(), CountermeasureType.RF_JAM, 0
    )

    assert decision is EngagementDecision.NEEDS_HUMAN


def test_can_engage_uses_the_airspace_rule():
    monitor = _monitor(_zone(ZoneType.NO_FLY))

    inside = _engine(monitor, zones_only=True)
    outside = _engine(monitor, zones_only=True)

    # can_engage asks the RF-jam question with zero active engagements
    assert inside.can_engage(_track(), 0) is True
    assert outside.can_engage(_track(x=500.0), 0) is False


def test_kinetic_still_needs_a_human_inside_airspace():
    engine = _engine(_monitor(_zone(ZoneType.NO_FLY)))

    decision = engine.evaluate(
        _track(), CountermeasureType.KINETIC, 0
    )

    assert decision is EngagementDecision.NEEDS_HUMAN
