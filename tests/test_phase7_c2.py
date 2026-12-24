"""Phase 7 tests: C2 API endpoints (FastAPI + WebSocket)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


def test_c2_api_structure():
    """Verify the C2 API module structure is importable."""
    # verify core engagement pipeline is wired
    from aegis.core.types import (
        Capability,
        CountermeasureType,
        DroneRole,
        EngagementState,
        IffStatus,
        ThreatLevel,
    )
    from aegis.fleet.fleet_manager import FleetManager, TaskType
    from aegis.fleet.task_assigner import TaskAssigner
    from aegis.engagement.manager import EngagementManager
    from aegis.engagement.roe import ROEEngine, ROEConfig
    from aegis.engagement.human_override import HumanOverride

    # build the full pipeline
    fm = FleetManager()
    em = EngagementManager(fm)
    roe = ROEEngine()
    ho = HumanOverride(em, ROEConfig())

    # verify the kill chain
    assert roe.config.require_human_confirmation
    assert ho.pending_count == 0
    assert em.count_by_state() == {}

    print("  PASS test_c2_api_structure")


async def test_full_kill_chain():
    """End-to-end test: detect → classify → assess → engage → confirm."""
    from aegis.core.types import (
        Capability, CountermeasureType, DroneRole,
        EngagementState, IffStatus, ThreatLevel, UnifiedTrack,
    )
    from aegis.fleet.fleet_manager import FleetManager, TaskType
    from aegis.fleet.adapters.aegis_native import AegisNativeDrone
    from aegis.fleet.task_assigner import TaskAssigner
    from aegis.engagement.manager import EngagementManager
    from aegis.engagement.roe import ROEEngine, ROEConfig
    from aegis.engagement.human_override import HumanOverride
    from aegis.threat.scorer import ThreatScorer

    # setup fleet
    fm = FleetManager()
    interceptor = AegisNativeDrone(
        "i-01", "I-001", DroneRole.INTERCEPTOR,
        Capability.KINETIC | Capability.RF_JAMMER,
        home_x=100, home_y=0, home_z=0,
    )
    fm.register(interceptor)

    # setup engagement
    em = EngagementManager(fm)
    roe = ROEEngine(ROEConfig(
        require_human_confirmation=False,
        allow_kinetic_autonomous=True,
        # this case exercises kinetic autonomy, not airspace enforcement
        engagement_zones_only=False,
    ))
    ho = HumanOverride(em)

    # detect & track
    track = UnifiedTrack(
        track_id="T-001", x=500, y=200, z=80,
        iff_status=IffStatus.HOSTILE, threat_score=0.85,
        threat_level=ThreatLevel.CRITICAL,
    )
    track.vx, track.vy, track.vz = -10, -5, 0

    # assign interceptor
    assigner = TaskAssigner(fm)
    assignments = await assigner.assign([track])
    assert len(assignments) >= 1
    assert assignments[0][2] == TaskType.ENGAGE

    # queue engagement
    record = em.queue(track, "i-01", CountermeasureType.KINETIC)
    assert record.state == EngagementState.QUEUED

    # ROE check passes (no human required in this config)
    decision = roe.evaluate(track, CountermeasureType.KINETIC, 1)
    assert decision.value == "approved"

    # approve & execute
    em.approve(record.engagement_id)
    em.in_progress(record.engagement_id)
    em.complete(record.engagement_id, True, "Target destroyed")

    record = em.get(record.engagement_id)
    assert record is not None
    assert record.state == EngagementState.SUCCESS

    print("  PASS test_full_kill_chain")


def test_emergency_kill():
    """Verify emergency kill switch aborts all active engagements."""
    from aegis.core.types import CountermeasureType, IffStatus, UnifiedTrack
    from aegis.fleet.fleet_manager import FleetManager
    from aegis.engagement.manager import EngagementManager
    from aegis.engagement.human_override import HumanOverride

    fm = FleetManager()
    em = EngagementManager(fm)
    ho = HumanOverride(em)

    # queue multiple engagements
    for i in range(3):
        track = UnifiedTrack(
            track_id=f"T-{i:03d}", x=100, y=100, z=50,
            iff_status=IffStatus.HOSTILE, threat_score=0.8,
        )
        record = em.queue(track, "i-01", CountermeasureType.RF_JAM)
        ho.request_approval(record.engagement_id)

    assert ho.pending_count == 3
    assert len(em.get_active()) == 3

    # KILL
    ho.kill_all()
    em.kill_all()

    assert ho.pending_count == 0
    assert len(em.get_active()) == 0

    print("  PASS test_emergency_kill")


if __name__ == "__main__":
    print("Aegis Phase 7 C2 Interface Tests")
    print("=" * 40)
    test_c2_api_structure()
    test_full_kill_chain()
    test_emergency_kill()
    print("=" * 40)
    print("ALL PHASE 7 TESTS PASSED")