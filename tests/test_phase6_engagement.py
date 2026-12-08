"""Phase 6 tests: engagement manager, ROE, human override, effectors."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aegis.core.types import (
    CountermeasureType,
    EngagementState,
    IffStatus,
    ThreatLevel,
    UnifiedTrack,
)
from aegis.fleet.fleet_manager import FleetManager
from aegis.engagement.manager import EngagementManager
from aegis.engagement.roe import ROEConfig, ROEEngine, EngagementDecision
from aegis.engagement.human_override import HumanOverride
from aegis.engagement.effectors.stubs import (
    RFJammer,
    NetLauncher,
    KineticEffector,
)


def test_engagement_manager():
    fm = FleetManager()
    em = EngagementManager(fm)

    track = UnifiedTrack(
        track_id="T-001", x=200, y=100, z=50,
        iff_status=IffStatus.HOSTILE, threat_score=0.8,
    )

    record = em.queue(track, "i-01", CountermeasureType.KINETIC)
    assert record.state == EngagementState.QUEUED
    assert record.track_id == "T-001"

    em.approve(record.engagement_id)
    record = em.get(record.engagement_id)
    assert record is not None
    assert record.state == EngagementState.APPROVED

    em.in_progress(record.engagement_id)
    em.complete(record.engagement_id, True, "Target neutralized")
    record = em.get(record.engagement_id)
    assert record is not None
    assert record.state == EngagementState.SUCCESS
    assert record.result_summary == "Target neutralized"

    assert len(em.get_active()) == 0
    print("  PASS test_engagement_manager")


def test_roe():
    config = ROEConfig(
        require_human_confirmation=True,
        max_simultaneous_engagements=3,
        altitude_ceiling_kinetic_m=500,
        min_threat_for_engagement=0.5,
        # this case exercises the threat and kinetic rules only; airspace
        # enforcement has its own tests in test_roe_geofence.py
        engagement_zones_only=False,
    )
    roe = ROEEngine(config)

    track = UnifiedTrack(
        track_id="T-001", x=200, y=100, z=100,
        iff_status=IffStatus.HOSTILE, threat_score=0.8,
    )
    track.vx = track.vy = track.vz = 0

    # human confirmation required → needs human
    decision = roe.evaluate(track, CountermeasureType.KINETIC, 1)
    assert decision == EngagementDecision.NEEDS_HUMAN

    # low threat → denied
    track.threat_score = 0.3
    decision = roe.evaluate(track, CountermeasureType.RF_JAM, 0)
    assert decision == EngagementDecision.DENIED

    print("  PASS test_roe")


def test_human_override():
    fm = FleetManager()
    em = EngagementManager(fm)
    ho = HumanOverride(em)

    track = UnifiedTrack(
        track_id="T-001", x=200, y=100, z=50,
        iff_status=IffStatus.HOSTILE, threat_score=0.8,
    )
    record = em.queue(track, "i-01", CountermeasureType.RF_JAM)

    pending = ho.request_approval(record.engagement_id)
    assert pending.engagement_id == record.engagement_id
    assert ho.pending_count == 1

    record = em.get(record.engagement_id)
    assert record is not None
    assert record.state == EngagementState.AWAITING_HUMAN

    ho.approve(record.engagement_id)
    assert ho.pending_count == 0
    record = em.get(record.engagement_id)
    assert record is not None
    assert record.state == EngagementState.APPROVED

    print("  PASS test_human_override")


def test_effectors():
    import asyncio

    async def _test():
        for eff in [RFJammer(), NetLauncher(), KineticEffector()]:
            assert eff.state.value == "idle"
            await eff.arm()
            assert eff.is_ready()
            result = await eff.activate({})
            assert result is True
            await eff.disarm()
        print("  PASS test_effectors")

    asyncio.run(_test())


if __name__ == "__main__":
    print("Aegis Phase 6 Engagement Tests")
    print("=" * 40)
    test_engagement_manager()
    test_roe()
    test_human_override()
    test_effectors()
    print("=" * 40)
    print("ALL PHASE 6 TESTS PASSED")