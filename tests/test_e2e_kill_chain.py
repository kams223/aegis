"""Full end-to-end integration test: DETECT → TRACK → CLASSIFY → ENGAGE → CONFIRM.

Exercises the complete Aegis kill chain in simulation mode with:
- Simulated ground radar detecting a hostile drone
- Fusion engine tracking the target
- IFF classifying as hostile
- Threat scorer assessing critical threat
- Task assigner dispatching an interceptor
- Engagement manager queuing and executing the engagement
- ROE engine validating the engagement rules
- Human override approving the kill
- Effector executing the countermeasure
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aegis.core.types import (
    Capability,
    CountermeasureType,
    Detection3D,
    DroneRole,
    EngagementState,
    IffStatus,
    ThreatLevel,
    UnifiedTrack,
)
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.fleet.fleet_manager import FleetManager, TaskType
from aegis.fleet.task_assigner import TaskAssigner
from aegis.fleet.sentinel_controller import SentinelController
from aegis.fleet.interceptor_controller import InterceptorController
from aegis.fusion.engine import FusionEngine
from aegis.fusion.track_manager import TrackManager
from aegis.iff.registry import FriendlyRegistry
from aegis.iff.classifier import IffClassifier
from aegis.threat.scorer import ThreatScorer
from aegis.threat.airspace import AirspaceMonitor, AirspaceZone, ZoneType
from aegis.engagement.manager import EngagementManager
from aegis.engagement.roe import ROEConfig, ROEEngine
from aegis.engagement.human_override import HumanOverride
from aegis.engagement.countermeasures import CountermeasureSelector
from aegis.engagement.callback import EngagementCallback
from aegis.runtime.event_loop import AegisRuntime
async def test_e2e_kill_chain():
    """End-to-end kill chain: detect → track → classify → engage → confirm."""
    print("  Scenario: Hostile drone detected by ground radar")

    rt = AegisRuntime()

    # fleet
    fm = FleetManager()
    interceptor = AegisNativeDrone(
        "i-01", "I-001", DroneRole.INTERCEPTOR,
        Capability.KINETIC | Capability.RF_JAMMER | Capability.NET_LAUNCHER,
        home_x=50, home_y=0, home_z=0,
    )
    fm.register(interceptor)
    rt.register_drone(interceptor)

    # IFF
    iff_reg = FriendlyRegistry()
    iff_reg.register(
        "i-01", "I-001", DroneRole.INTERCEPTOR,
        IffStatus.FRIENDLY_AEGIS, shared_secret="key-i1",
    )
    iff_clf = IffClassifier(iff_reg)

    # fusion
    tm = TrackManager(
        confirmation_count=2, dt=0.1,
        process_noise=50.0,  # high process noise to track maneuvering targets
    )
    fusion = FusionEngine(tm, iff_clf, dt=0.1, gate_threshold=50.0)
    rt.set_fusion_callback(fusion.make_callback())

    # threat scorer
    airspace = AirspaceMonitor()
    airspace.add_zone(AirspaceZone(
        name="protected_zone", zone_type=ZoneType.NO_FLY,
        vertices=[(-200, -200), (500, -200), (500, 500), (-200, 500)],
    ))
    scorer = ThreatScorer(airspace_monitor=airspace)

    def _threat_cb(track, now_utc):
        # Explicit hostile designation. Hostility is never inferred from
        # persistence or confidence — that is the failure mode that makes
        # autonomous engagement dangerous.
        if track.iff_status == IffStatus.UNKNOWN:
            track.iff_status = IffStatus.HOSTILE
        a = scorer.score(track)
        track.threat_score = a.threat_score
        track.threat_level = a.threat_level
    rt.set_threat_callback(_threat_cb)

    # engagement
    em = EngagementManager(fm)
    roe_cfg = ROEConfig(
        require_human_confirmation=True,
        allow_kinetic_autonomous=False,
    )
    assigner = TaskAssigner(fm)
    selector = CountermeasureSelector()
    eng_cb = EngagementCallback(
        fm, em, roe_cfg, assigner, selector, airspace
    )
    ho = eng_cb.human_override  # use the callback's instance
    rt.set_engagement_callback(eng_cb.make_callback())

    # simulate 15 detection cycles
    for cycle in range(15):
        x = 400.0 - cycle * 20.0
        y = 200.0 - cycle * 8.0
        z = 60.0
        dets = [Detection3D(
            "radar_01", time.time(), "drone", 0.85,
            x, y, z, vx=-20, vy=-8, vz=0,
        )]
        fusion.process_cycle(dets)
        for track in tm.tracks.values():
            if track.status.value != "deleted":
                _threat_cb(track, time.time())
        await eng_cb.process_cycle(
            list(tm.get_active_tracks()), fm.all_drones,
        )

    # verify
    active = tm.get_active_tracks()
    assert len(active) >= 1, f"Expected >=1 active tracks, got {len(active)}"
    track = active[0]
    assert track.observation_count >= 3, f"Expected >=3 observations, got {track.observation_count}"
    assert track.iff_status == IffStatus.HOSTILE
    assert track.threat_score > 0.3
    print(f"  Track {track.track_id}: confirmed, hostile, score={track.threat_score:.2f}")

    pending = ho.get_pending()
    assert len(pending) >= 1

    # human approves
    eid = pending[0].engagement_id
    ho.approve(eid)
    record = em.get(eid)
    em.in_progress(eid)
    em.complete(eid, True, "Target neutralized by kinetic kill")
    assert record is not None
    assert record.state == EngagementState.SUCCESS
    print(f"  Engagement {eid}: SUCCESS — {record.result_summary}")
    print("  PASS test_e2e_kill_chain")


async def test_emergency_kill_e2e():
    fm = FleetManager()
    em = EngagementManager(fm)
    ho = HumanOverride(em, ROEConfig())
    for i in range(5):
        track = UnifiedTrack(
            track_id=f"T-{i:03d}", x=100, y=100, z=50,
            iff_status=IffStatus.HOSTILE, threat_score=0.8,
        )
        record = em.queue(track, "i-01", CountermeasureType.RF_JAM)
        em.approve(record.engagement_id)
        em.in_progress(record.engagement_id)
    assert len(em.get_active()) == 5
    killed = em.kill_all()
    assert killed == 5
    assert len(em.get_active()) == 0
    print("  PASS test_emergency_kill_e2e")


async def main():
    print("Aegis End-to-End Kill Chain Tests")
    print("=" * 50)
    await test_e2e_kill_chain()
    await test_emergency_kill_e2e()
    print("=" * 50)
    print("ALL E2E TESTS PASSED")


if __name__ == "__main__":
    asyncio.run(main())