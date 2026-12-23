"""Phase 5 tests: fleet manager, task assigner, controllers, swarm."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aegis.core.types import (
    Capability,
    CountermeasureType,
    DroneRole,
    DroneState,
    EngagementState,
    IffStatus,
    ThreatLevel,
    UnifiedTrack,
)
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.fleet.fleet_manager import FleetManager, TaskType
from aegis.fleet.task_assigner import TaskAssigner
from aegis.fleet.sentinel_controller import SentinelController
from aegis.fleet.interceptor_controller import InterceptorController
from aegis.fleet.swarm_coordinator import SwarmCoordinator


def test_fleet_manager():
    fm = FleetManager()

    sentinel = AegisNativeDrone(
        "sentinel_01", "S-001", DroneRole.SENTINEL,
        Capability.EO_CAMERA | Capability.IFF_BEACON,
    )
    interceptor = AegisNativeDrone(
        "interceptor_01", "I-001", DroneRole.INTERCEPTOR,
        Capability.KINETIC | Capability.RF_JAMMER,
    )

    fm.register(sentinel)
    fm.register(interceptor)
    assert fm.drone_count == 2

    status = fm.get_status()
    assert status.sentinels == 1
    assert status.interceptors == 1
    assert status.available_sentinels == 1
    assert status.available_interceptors == 1

    # assign task
    fm.assign_task("sentinel_01", TaskType.INVESTIGATE, target_id="T-001")
    assert fm.has_task("sentinel_01")
    task = fm.get_task("sentinel_01")
    assert task is not None
    assert task.target_id == "T-001"

    # clear task
    fm.clear_task("sentinel_01")
    assert not fm.has_task("sentinel_01")

    print("  PASS test_fleet_manager")


async def test_task_assigner():
    fm = FleetManager()
    sentinel = AegisNativeDrone(
        "sentinel_01", "S-001", DroneRole.SENTINEL,
        Capability.EO_CAMERA, home_x=100, home_y=0, home_z=0,
    )
    interceptor = AegisNativeDrone(
        "interceptor_01", "I-001", DroneRole.INTERCEPTOR,
        Capability.KINETIC | Capability.RF_JAMMER,
        home_x=50, home_y=0, home_z=0,
    )
    fm.register(sentinel)
    fm.register(interceptor)

    assigner = TaskAssigner(fm)

    # unknown track → sentinel assigned
    unknown = UnifiedTrack(
        track_id="T-001", x=200, y=100, z=50,
        iff_status=IffStatus.UNKNOWN, threat_score=0.5,
    )
    unknown.vx, unknown.vy, unknown.vz = 0, 0, 0

    assignments = await assigner.assign([unknown])
    assert len(assignments) >= 1
    assert assignments[0][2] == TaskType.INVESTIGATE
    assert fm.has_task("sentinel_01")

    # hostile track → interceptor assigned
    hostile = UnifiedTrack(
        track_id="T-002", x=300, y=200, z=60,
        iff_status=IffStatus.HOSTILE, threat_score=0.8,
    )
    hostile.vx, hostile.vy, hostile.vz = -5, 0, 0

    assignments2 = await assigner.assign([hostile])
    assert len(assignments2) >= 1
    assert assignments2[0][2] == TaskType.ENGAGE

    print("  PASS test_task_assigner")


def test_swarm_coordinator():
    fm = FleetManager()
    i1 = AegisNativeDrone(
        "i-01", "I-001", DroneRole.INTERCEPTOR,
        Capability.KINETIC, home_x=0, home_y=0, home_z=50,
    )
    i2 = AegisNativeDrone(
        "i-02", "I-002", DroneRole.INTERCEPTOR,
        Capability.KINETIC, home_x=50, home_y=0, home_z=50,
    )
    fm.register(i1)
    fm.register(i2)

    swarm = SwarmCoordinator(fm)

    # no conflict (drones are far apart)
    conflicts = swarm.check_conflicts()
    assert len(conflicts) == 0

    # formation positions
    positions = swarm.compute_formation_positions(
        "i-01", ["i-02"], formation="line", spacing_m=50.0
    )
    assert "i-02" in positions

    # swarm response
    tracks = [
        UnifiedTrack(
            track_id="T-001", x=200, y=0, z=50,
            iff_status=IffStatus.HOSTILE, threat_score=0.9,
        ),
        UnifiedTrack(
            track_id="T-002", x=300, y=0, z=50,
            iff_status=IffStatus.HOSTILE, threat_score=0.7,
        ),
    ]
    for t in tracks:
        t.vx, t.vy, t.vz = 0, 0, 0

    assignments = swarm.assign_swarm_response(tracks)
    assert len(assignments) == 2

    print("  PASS test_swarm_coordinator")


if __name__ == "__main__":
    print("Aegis Phase 5 Fleet Management Tests")
    print("=" * 40)
    test_fleet_manager()
    asyncio.run(test_task_assigner())
    test_swarm_coordinator()
    print("=" * 40)
    print("ALL PHASE 5 TESTS PASSED")