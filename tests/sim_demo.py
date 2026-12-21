"""Aegis Counter-Drone System — Full Simulation Demo.

Scenario: Hostile drone approaches protected airspace from NE at 15 m/s.
Ground radar detects it at 3km. Fusion tracks it. IFF classifies hostile.
Threat scorer rates CRITICAL. Sentinel investigates, interceptor engages.
Operator approves. Target destroyed.

Run: python tests/sim_demo.py

DEPRECATED: superseded by ``python -m aegis.runtime``, which runs the same
loop with scenarios, an explicit hostile-designation policy, and a report.
This script is kept for reference and is not part of the test suite.
"""

import asyncio, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aegis.core.types import (
    Capability, CountermeasureType, Detection3D, DroneRole,
    EngagementState, IffStatus,
)
from aegis.core.pinhole import PinholeIntrinsics
from aegis.fusion.transforms import SensorExtrinsics
from aegis.fusion.track_manager import TrackManager
from aegis.fusion.engine import FusionEngine
from aegis.iff.registry import FriendlyRegistry
from aegis.iff.classifier import IffClassifier
from aegis.threat.scorer import ThreatScorer
from aegis.threat.airspace import AirspaceMonitor, AirspaceZone, ZoneType
from aegis.threat.trajectory import TrajectoryPredictor
from aegis.fleet.fleet_manager import FleetManager, TaskType
from aegis.fleet.task_assigner import TaskAssigner
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.fleet.sentinel_controller import SentinelController
from aegis.fleet.interceptor_controller import InterceptorController
from aegis.engagement.manager import EngagementManager
from aegis.engagement.roe import ROEConfig, ROEEngine
from aegis.engagement.human_override import HumanOverride
from aegis.engagement.countermeasures import CountermeasureSelector
from aegis.engagement.callback import EngagementCallback
from aegis.sensors.registry import SensorRegistry
from aegis.sensors.ground.radar import SimulatedGroundRadar
from aegis.sensors.ground.camera import SimulatedGroundCamera
from aegis.sensors.ground.rf_monitor import SimulatedGroundRFMonitor
from aegis.sensors.ground.acoustic import SimulatedAcousticArray
from aegis.runtime.health import HealthMonitor
class SimulationDemo:

    def __init__(self):
        self.health = HealthMonitor()
        self.airspace = AirspaceMonitor()
        self.airspace.add_zone(AirspaceZone(
            name="HQ", zone_type=ZoneType.NO_FLY,
            vertices=[(-500, -500), (500, -500), (500, 500), (-500, 500)],
        ))
        self._setup_sensors()
        self.iff_registry = FriendlyRegistry()
        self.iff_classifier = IffClassifier(self.iff_registry)
        self.track_manager = TrackManager(
            confirmation_count=3, dt=0.1, process_noise=30.0,
        )
        self.fusion = FusionEngine(
            self.track_manager, self.iff_classifier,
            dt=0.1, gate_threshold=50.0,
        )
        self.scorer = ThreatScorer(
            trajectory_predictor=TrajectoryPredictor(),
            airspace_monitor=self.airspace,
        )
        self.fleet = FleetManager()
        self._setup_fleet()
        self.engagement_mgr = EngagementManager(self.fleet)
        self.roe_config = ROEConfig(
            require_human_confirmation=True,
            allow_kinetic_autonomous=False,
            # this demo's target starts outside its own HQ zone, so the
            # airspace rule is switched off here; the runtime simulator
            # (python -m aegis.runtime) exercises it properly
            engagement_zones_only=False,
        )
        self.roe = ROEEngine(self.roe_config)
        self.human_override = HumanOverride(
            self.engagement_mgr, self.roe_config,
        )
        self.task_assigner = TaskAssigner(self.fleet)
        self.cm_selector = CountermeasureSelector()
        self.engagement_cb = EngagementCallback(
            self.fleet, self.engagement_mgr, self.roe_config,
            self.task_assigner, self.cm_selector, self.airspace,
        )
        # approve through the callback's queue, not a separate instance
        self.human_override = self.engagement_cb.human_override
        self.cycle = 0
        self.hx, self.hy, self.hz = 2000.0, 1500.0, 80.0
        self.hvx, self.hvy, self.hvz = -15.0, -10.0, 0.0
    def _setup_sensors(self):
        self.radar = SimulatedGroundRadar(
            "radar_01", SensorExtrinsics(position=(0, 0, 10)),
            max_range_m=5000,
        )
        self.camera = SimulatedGroundCamera(
            "camera_01",
            SensorExtrinsics(position=(50, 0, 8), yaw_deg=45),
            PinholeIntrinsics(1000, 1000, 960, 540),
        )
        self.rf = SimulatedGroundRFMonitor(
            "rf_01", SensorExtrinsics(position=(0, 0, 5)),
        )
        self.acoustic = SimulatedAcousticArray(
            "acoustic_01", SensorExtrinsics(position=(0, 0, 2)),
        )

    def _setup_fleet(self):
        self.sentinel = AegisNativeDrone(
            "sentinel_01", "S-001", DroneRole.SENTINEL,
            Capability.EO_CAMERA | Capability.IFF_BEACON,
            home_x=300, home_y=0, home_z=0,
        )
        self.fleet.register(self.sentinel)
        self.iff_registry.register(
            "sentinel_01", "S-001", DroneRole.SENTINEL,
            IffStatus.FRIENDLY_AEGIS, shared_secret="key-s1",
        )
        self.interceptor = AegisNativeDrone(
            "interceptor_01", "I-001", DroneRole.INTERCEPTOR,
            Capability.KINETIC | Capability.RF_JAMMER |
            Capability.NET_LAUNCHER,
            home_x=200, home_y=0, home_z=0,
        )
        self.fleet.register(self.interceptor)
        self.iff_registry.register(
            "interceptor_01", "I-001", DroneRole.INTERCEPTOR,
            IffStatus.FRIENDLY_AEGIS, shared_secret="key-i1",
        )
        self.sentinel_ctrl = SentinelController(self.fleet)
        self.sentinel_ctrl.define_patrol_sector(
            "sentinel_01", 400, 200, 200,
        )
        self.interceptor_ctrl = InterceptorController(self.fleet)
    async def run(self, max_cycles=25):
        print("\n" + "="*55)
        print("  AEGIS COUNTER-DRONE SYSTEM — SIMULATION DEMO")
        print("="*55)
        print(f"  Hostile: ({self.hx:.0f}, {self.hy:.0f}, {self.hz:.0f})m")
        print(f"  Speed: {(self.hvx**2+self.hvy**2)**0.5:.0f} m/s")
        print("-"*55)

        await self.sentinel.connect()
        await self.interceptor.connect()
        await self.sentinel.arm()
        await self.interceptor.arm()
        await self.sentinel.takeoff(200)
        await self.interceptor.takeoff(100)
        for sensor in (self.radar, self.camera, self.rf, self.acoustic):
            await sensor.open()
        await asyncio.sleep(2)

        for cycle in range(max_cycles):
            self.cycle = cycle
            await self._run_cycle()
            await asyncio.sleep(0.3)

        await self._print_summary()
        await self.sentinel.disconnect()
        await self.interceptor.disconnect()

    async def _run_cycle(self):
        self.hx += self.hvx * 0.3
        self.hy += self.hvy * 0.3
        self.hz = max(10, self.hz)
        target = (self.hx, self.hy, self.hz)

        if self.hx > -500:
            self.radar.inject_targets([target])
            self.rf.inject_targets([target])
            self.acoustic.inject_targets([target])
        if self.hx < 1500:
            self.camera.inject_observation(u=480, v=270)

        all_dets = []
        for s in [self.radar, self.camera, self.rf, self.acoustic]:
            all_dets.extend(await s.poll())

        self.fusion.process_cycle(all_dets)

        for t in self.track_manager.get_active_tracks():
            # DEMO SHORTCUT: this script has exactly one contact, and the
            # simulated operator designates it hostile once it is
            # confirmed. That is a scripted decision, not an inference —
            # `python -m aegis.runtime --designate zone` implements
            # designation as an explicit, logged policy instead.
            if t.iff_status == IffStatus.UNKNOWN and t.observation_count >= 5:
                t.iff_status = IffStatus.HOSTILE
            a = self.scorer.score(t)
            t.threat_score = a.threat_score
            t.threat_level = a.threat_level

        await self.engagement_cb.process_cycle(
            list(self.track_manager.get_active_tracks()),
            self.fleet.all_drones,
        )

        await self.sentinel_ctrl.execute_task(
            "sentinel_01", self.track_manager.tracks,
        )
        await self.interceptor_ctrl.execute_task(
            "interceptor_01", self.track_manager.tracks,
        )

        # Simulated operator: approves anything that has waited 3 s.
        # This is a stand-in for a person at a console, not a policy —
        # `python -m aegis.runtime --operator approve` logs every such
        # decision explicitly.
        for p in self.human_override.get_pending():
            if time.time() - p.queued_at_utc > 3.0:
                self.human_override.approve(p.engagement_id)

        if self.cycle % 4 == 0 or self.cycle < 3:
            self._print_status()

        for r in self.engagement_mgr._records.values():
            if r.state == EngagementState.SUCCESS:
                break

    def _print_status(self):
        tracks = self.track_manager.get_active_tracks()
        t_str = ""
        if tracks:
            t = tracks[0]
            t_str = (f"track={t.status.value} iff={t.iff_status.value} "
                     f"score={t.threat_score:.2f} obs={t.observation_count}")
        eng = len(self.engagement_mgr._records)
        pen = self.human_override.pending_count
        print(f"  [{self.cycle:02d}] pos=({self.hx:.0f},{self.hy:.0f}) "
              f"{t_str} | s={self.sentinel.current_state.value} "
              f"i={self.interceptor.current_state.value} "
              f"pen={pen} eng={eng}")

        for r in self.engagement_mgr._records.values():
            if r.state == EngagementState.SUCCESS:
                print(f"  >>> {r.engagement_id}: {r.result_summary} <<<")

    async def _print_summary(self):
        print("-"*55 + "\nFINAL REPORT")
        for t in self.track_manager.get_active_tracks():
            print(f"  {t.track_id}: score={t.threat_score:.2f} "
                  f"pos=({t.x:.0f},{t.y:.0f},{t.z:.0f})")
        print(f"  Sentinel: {self.sentinel.current_state.value}")
        print(f"  Interceptor: {self.interceptor.current_state.value}")
        print(f"  Engagements: {len(self.engagement_mgr._records)}")
        for r in self.engagement_mgr._records.values():
            print(f"    {r.engagement_id}: {r.state.value} — {r.result_summary}")
        any_ok = any(
            r.state == EngagementState.SUCCESS
            for r in self.engagement_mgr._records.values()
        )
        print(f"  RESULT: {'THREAT NEUTRALIZED' if any_ok else 'THREAT ACTIVE'}")
        print("="*55)


async def main():
    demo = SimulationDemo()
    await demo.run(25)


if __name__ == "__main__":
    asyncio.run(main())