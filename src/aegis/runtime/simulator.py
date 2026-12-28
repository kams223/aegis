"""Driver for the Aegis simulator.

Runs a scripted :class:`~aegis.runtime.scenario.Scenario` against a
configured system. The wiring itself lives in
:mod:`aegis.runtime.composition`; this module owns the parts that are
specific to simulation — advancing the scripted world, injecting ground
truth into synthetic sensors, applying the operator policies, and
reporting.

Everything here is simulated. Sensors receive injected ground truth,
drones are simulation backends, and no effector hardware is present. The
purpose is to exercise the real decision path end to end without any
physical system attached.
"""

from __future__ import annotations

import asyncio
import random

import logging
import math
from dataclasses import dataclass, field, replace
from typing import Any

from aegis.core.types import (
    DroneRole,
    EngagementState,
    IffStatus,
    ThreatLevel,
    UnifiedTrack,
)
from aegis.engagement.callback import EngagementCallback
from aegis.fleet.adapters.aegis_native import AegisNativeDrone
from aegis.iff.crypto_beacon import generate_beacon
from aegis.runtime.composition import build_system
from aegis.runtime.config import (
    SystemConfig,
    load_default_config,
)
from aegis.runtime.degradation import DegradationPolicy
from aegis.runtime.operator import OperatorIntentStore
from aegis.runtime.recorder import SessionRecorder
from aegis.runtime.onboard_observer import simulated_camera_bearing
from aegis.world_model.terrain import TerrainGrid
from aegis.runtime.evaluation import (
    MetricsCollector,
    SimulationMetrics,
)
from aegis.runtime.event_loop import AegisRuntime
from aegis.runtime.failsafe import FailsafeManager, apply_decision
from aegis.runtime.scenario import Scenario

logger = logging.getLogger(__name__)

MODES = ("advisory", "supervised", "autonomous")
OPERATOR_POLICIES = ("none", "approve", "deny")
DESIGNATION_POLICIES = ("none", "zone")

# A detection this close to a beacon-bearing target is treated as having
# received that target's beacon. This models an RF receiver attached to
# the same platform; it is a simulation shortcut, not a sensor model.
BEACON_ATTACH_RADIUS_M = 30.0

# A track is matched to the nearest ground-truth target when a
# countermeasure lands. This is a simulation shortcut, not a sensor.
EFFECT_MATCH_RADIUS_M = 150.0


@dataclass
class SimulationReport:
    """Outcome of one simulated run."""

    scenario: str
    mode: str
    operator: str
    requested_duration_s: float
    simulated_duration_s: float
    cycles: int
    average_cycle_ms: float
    max_cycle_ms: float
    sensors: int
    drones: int
    tracks_total: int
    tracks_confirmed: int
    iff_counts: dict[str, int] = field(default_factory=dict)
    max_threat_score: float = 0.0
    max_threat_level: str = ThreatLevel.NONE.name
    engagement_states: dict[str, int] = field(default_factory=dict)
    effects: dict[str, int] = field(default_factory=dict)
    healthy: bool = True
    unhealthy_components: list[str] = field(default_factory=list)
    failsafe_events: list[dict] = field(default_factory=list)
    autonomy: dict = field(default_factory=dict)
    metrics: SimulationMetrics | None = None

    def identified_as_hostile(self) -> bool:
        """Return whether any track ever reached HOSTILE."""

        return self.iff_counts.get(IffStatus.HOSTILE.value, 0) > 0

    def to_dict(self) -> dict:
        return {
            "scenario": self.scenario,
            "mode": self.mode,
            "operator": self.operator,
            "requested_duration_s": round(
                self.requested_duration_s, 3
            ),
            "simulated_duration_s": round(
                self.simulated_duration_s, 3
            ),
            "cycles": self.cycles,
            "average_cycle_ms": round(
                self.average_cycle_ms, 3
            ),
            "max_cycle_ms": round(self.max_cycle_ms, 3),
            "sensors": self.sensors,
            "drones": self.drones,
            "tracks": {
                "total": self.tracks_total,
                "confirmed": self.tracks_confirmed,
                "iff": self.iff_counts,
            },
            "threat": {
                "max_score": self.max_threat_score,
                "max_level": self.max_threat_level,
            },
            "engagements": self.engagement_states,
            "effects": self.effects,
            "failsafe": self.failsafe_events,
            "autonomy": self.autonomy,
            "health": {
                "healthy": self.healthy,
                "unhealthy": self.unhealthy_components,
            },
            "metrics": (
                None
                if self.metrics is None
                else self.metrics.to_dict()
            ),
        }

    def summary_lines(self) -> list[str]:
        """Human-readable summary for the terminal."""

        iff_summary = ", ".join(
            f"{name}={count}"
            for name, count in sorted(self.iff_counts.items())
        ) or "none"

        engagement_summary = ", ".join(
            f"{name}={count}"
            for name, count in sorted(
                self.engagement_states.items()
            )
        ) or "none"

        lines = [
            f"scenario           {self.scenario}",
            (
                f"mode               {self.mode} "
                f"(operator: {self.operator})"
            ),
            (
                f"simulated          {self.simulated_duration_s:.1f} s "
                f"over {self.cycles} cycles "
                f"({self.average_cycle_ms:.1f} ms avg, "
                f"{self.max_cycle_ms:.1f} ms max)"
            ),
            f"sensors / drones   {self.sensors} / {self.drones}",
            (
                f"tracks             {self.tracks_total} total, "
                f"{self.tracks_confirmed} confirmed"
            ),
            f"identification     {iff_summary}",
            (
                f"peak threat        {self.max_threat_score:.2f} "
                f"({self.max_threat_level})"
            ),
            f"engagements        {engagement_summary}",
            (
                "effects            "
                + (
                    ", ".join(
                        f"{name}={count}"
                        for name, count in sorted(
                            self.effects.items()
                        )
                    )
                    or "none"
                )
            ),
            (
                f"autonomy           "
                f"{self.autonomy.get('level', 'FULL')} "
                f"({self.autonomy.get('healthy_sensors', '?')}/"
                f"{self.autonomy.get('required_sensors', '?')} sensors)"
            ),
        ]

        if self.failsafe_events:
            lines.append(
                f"failsafe           {len(self.failsafe_events)} "
                "event(s)"
            )
            for event in self.failsafe_events:
                lines.append(
                    f"  {event.get('drone_id', '?'):<16} "
                    f"{event.get('condition') or '-':<18} "
                    f"{event.get('action', '?'):<5} "
                    f"{event.get('detail', '')}"
                )

        if self.metrics is not None:
            lines.extend(self.metrics.summary_lines())

        lines.append(
            "health             "
            + (
                "all components healthy"
                if self.healthy
                else "degraded: "
                + ", ".join(self.unhealthy_components)
            )
        )

        return lines


class SimulationRunner:
    """Run one scripted scenario against a configured system."""

    def __init__(
        self,
        scenario: Scenario,
        mode: str = "supervised",
        operator: str = "none",
        designate: str = "none",
        config: SystemConfig | None = None,
        recorder: SessionRecorder | None = None,
        onboard_observer=None,
    ) -> None:
        if mode not in MODES:
            raise ValueError(
                f"Unknown mode {mode!r}. Available: "
                f"{', '.join(MODES)}"
            )

        if operator not in OPERATOR_POLICIES:
            raise ValueError(
                f"Unknown operator policy {operator!r}. "
                f"Available: {', '.join(OPERATOR_POLICIES)}"
            )

        if designate not in DESIGNATION_POLICIES:
            raise ValueError(
                f"Unknown designation policy {designate!r}. "
                f"Available: {', '.join(DESIGNATION_POLICIES)}"
            )

        self.scenario = scenario
        self.mode = mode
        self.operator = operator
        self.designate = designate
        self.recorder = recorder
        self._onboard_observer = onboard_observer
        self._observer_rng = random.Random(11)

        self._designated: set[str] = set()
        self._threat_levels: dict[str, str] = {}
        self._assessments: dict[str, object] = {}

        self.config = config or load_default_config()

        # terrain is optional: without a survey there is nothing to mask
        self.terrain = (
            TerrainGrid.from_file(self.config.terrain.path)
            if self.config.terrain is not None
            else None
        )
        self.blocked_by_terrain = 0
        self._period = 1.0 / self.config.fusion_rate_hz

        self.components = build_system(self.config)

        self._configured_observer = (
            self.components.sentinel_controller.onboard_observer
            if self.components.sentinel_controller is not None
            else None
        )

        # simulated sentinels get a camera source unless a real gimbal
        # observer was supplied explicitly or configured in onboarding
        self._wire_sentinel_observer()

        # the controllers must not fly into ground the survey can see
        if self.terrain is not None:
            controller = self.components.interceptor_controller
            controller.terrain = self.terrain
            controller.safety_margin_m = (
                self.config.terrain.safety_margin_m
            )

            sentinel = self.components.sentinel_controller

            if sentinel is not None:
                sentinel.terrain = self.terrain
                sentinel.safety_margin_m = (
                    self.config.terrain.safety_margin_m
                )
        self._register_scenario_assets()

        self.runtime = AegisRuntime(self.config)
        self._register_components()

        self.degradation = DegradationPolicy(
            health=self.runtime.health,
            thresholds=self.config.degradation,
            required_sensors=len(self.config.sensors),
        )

        self._configure_engagement_policy()

        # operator intent outranks automatic tasking, but only for the
        # track and drone a person named
        self.operator_intents = OperatorIntentStore(
            self.components.fleet,
            self.components.engagements,
            self.engagement_callback._roe,
            self.components.selector,
            authority=self.components.authority,
            degradation=self.degradation,
        )

        self.metrics = MetricsCollector(
            scenario=self.scenario,
            engagement_range_m=(
                self.components.interceptor_controller.engagement_range_m
            ),
        )

        self.failsafe = FailsafeManager(
            containment_zone=self.config.operating_volume
        )

        self._wire_callbacks()

    # ------------------------------------------------------------------
    # sentinel onboard observer
    # ------------------------------------------------------------------

    def bind_onboard_observer(self, observer) -> None:
        """Bind a real gimbal-camera observer, or restore the default."""

        self._onboard_observer = observer

        if self.components.sentinel_controller is not None:
            self.components.sentinel_controller.set_onboard_observer(
                observer
                or self._configured_observer
                or self._simulated_onboard_observer
            )

    # explicit alias for binding a gimbal camera source
    bind_gimbal_camera = bind_onboard_observer

    def _wire_sentinel_observer(self) -> None:
        sentinel = self.components.sentinel_controller

        if sentinel is None:
            return

        sentinel.set_onboard_observer(
            self._onboard_observer
            or self._configured_observer
            or self._simulated_onboard_observer
        )

    async def _simulated_onboard_observer(
        self, drone_id, telemetry, track
    ):
        """Gimbal bearing from scripted truth, or the track when live."""

        targets = self.scenario.observable_targets

        if targets:
            nearest = min(
                targets,
                key=lambda target: math.dist(
                    (track.x, track.y, track.z),
                    target.position,
                ),
            )
            target_position = nearest.position
        else:
            # live scenario: there is no scripted truth to read, so the
            # simulated gimbal is assumed to be pointed at the track
            target_position = (track.x, track.y, track.z)

        return simulated_camera_bearing(
            origin=(telemetry.x, telemetry.y, telemetry.z),
            target=target_position,
            sigma_rad=0.005,
            rng=self._observer_rng,
            sensor_id=f"{drone_id}_gimbal",
        )

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------

    def _register_scenario_assets(self) -> None:
        """Register cooperative targets declared by the scenario."""

        for target in self.scenario.targets:
            if target.beacon_secret is None:
                continue

            self.components.registry.register(
                drone_id=target.name,
                asset_id=f"SIM-{target.name}",
                role=DroneRole.THIRD_PARTY,
                iff_status=IffStatus.FRIENDLY_AEGIS,
                shared_secret=target.beacon_secret,
            )

    def _configure_engagement_policy(self) -> None:
        """Apply the autonomy mode on top of the configured ROE.

        The mode owns human approval. Kinetic release is never autonomous
        and a timeout never approves, whatever the configuration or mode
        say — those two are not policy settings, they are invariants.
        """

        self.roe = replace(
            self.components.roe,
            require_human_confirmation=(
                self.mode != "autonomous"
            ),
            allow_kinetic_autonomous=False,
            auto_escalate_on_timeout=False,
        )

        self.engagement_callback = EngagementCallback(
            fleet=self.components.fleet,
            engagement_manager=self.components.engagements,
            roe_config=self.roe,
            assigner=self.components.assigner,
            countermeasure_selector=self.components.selector,
            airspace_monitor=self.components.airspace,
            degradation=self.degradation,
        )

        self.operator_console = (
            self.engagement_callback.human_override
        )

    def _register_components(self) -> None:
        for sensor in self.components.sensors:
            self.runtime.register_sensor(sensor)

        for drone in self.components.drones.values():
            self.runtime.register_drone(drone)

    def _wire_callbacks(self) -> None:
        self.runtime.set_pre_cycle_callback(self._pre_cycle)
        self.runtime.set_fusion_callback(self._on_fusion)
        self.runtime.set_threat_callback(self._assess_track)

        if self.mode != "advisory":
            self.runtime.set_engagement_callback(
                self.engagement_callback.make_callback()
            )

        self.runtime.set_post_cycle_callback(self._post_cycle)

    # ------------------------------------------------------------------
    # cycle hooks
    # ------------------------------------------------------------------

    async def _pre_cycle(self, now_utc: float) -> None:
        """Reassess what Aegis may do, then advance the world.

        Health comes first: the degradation level decides what this cycle
        is allowed to attempt, and the failsafe decides which vehicles
        may be tasked at all.  Native vehicles are advanced by exactly
        one fusion period of physics, so their motion cannot depend on
        host timer jitter.
        """

        await self._step_native_drones(self._period)
        self.degradation.evaluate(now_utc)

        await self._run_failsafe(now_utc)

        self.scenario.advance(self._period)
        self._inject_ground_truth()

    @staticmethod
    def _native_drone(drone: Any) -> AegisNativeDrone | None:
        """Return the native simulation backend inside authority wrappers."""

        candidate = drone
        seen: set[int] = set()

        while candidate is not None and id(candidate) not in seen:
            if isinstance(candidate, AegisNativeDrone):
                return candidate
            seen.add(id(candidate))
            candidate = getattr(candidate, "_inner", None)

        return None

    async def _step_native_drones(self, dt: float) -> None:
        """Advance every deterministic native vehicle by *dt* seconds."""

        for drone in self.components.drones.values():
            native = self._native_drone(drone)
            if native is not None:
                await native.step_simulation(dt)

    def _inject_ground_truth(self) -> None:
        """Give every synthetic sensor this cycle's ground truth."""

        positions = self.scenario.positions

        for sensor in self.components.sensors:
            spec = self.components.sensor_configs[sensor.sensor_id]

            if spec.adapter in (
                "simulated_radar",
                "simulated_acoustic",
                "simulated_rf",
            ):
                sensor.inject_targets(positions)

            elif spec.adapter == "simulated_camera":
                self._inject_camera_observations(sensor, spec)

    def _inject_camera_observations(
        self, sensor, spec
    ) -> None:
        width = float(spec.params.get("image_width", 1920))
        height = float(spec.params.get("image_height", 1080))

        for target in self.scenario.observable_targets:
            pixel = sensor.enu_to_pixel(target.position)

            if pixel is None:
                continue

            u, v = pixel

            if not (0.0 <= u < width and 0.0 <= v < height):
                continue

            sensor.inject_observation(
                u=u,
                v=v,
                label=target.label,
                confidence=0.85,
                range_m=math.dist(spec.position, target.position),
            )

    def _attach_beacons(self, detections) -> None:
        """Mark detections close to a cooperative target as beacon-bearing."""

        cooperative = [
            target
            for target in self.scenario.observable_targets
            if target.beacon_secret is not None
        ]

        if not cooperative:
            return

        for detection in detections:
            for target in cooperative:
                distance = math.dist(
                    (detection.x, detection.y, detection.z),
                    target.position,
                )

                if distance > BEACON_ATTACH_RADIUS_M:
                    continue

                detection.metadata["beacon"] = generate_beacon(
                    drone_id=target.name,
                    shared_secret=target.beacon_secret,
                    x=target.position[0],
                    y=target.position[1],
                    z=target.position[2],
                )
                break

    def _visible(self, detections: list) -> list:
        """Drop detections the terrain hides from the sensor that saw them."""

        if self.terrain is None:
            return detections

        visible = []

        for detection in detections:
            sensor = self.components.sensor_configs.get(
                detection.sensor_id
            )

            if sensor is None:
                visible.append(detection)
                continue

            if self.terrain.line_of_sight(
                sensor.position,
                (detection.x, detection.y, detection.z),
            ):
                visible.append(detection)
            else:
                self.blocked_by_terrain += 1

        return visible

    def _on_fusion(
        self,
        detections: list,
        tracks: dict,
        now_utc: float,
    ) -> None:
        """Attach simulated beacons, then run the fusion cycle."""

        self._attach_beacons(detections)

        if self.terrain is not None:
            detections = self._visible(detections)

        if self.recorder is not None:
            for detection in detections:
                self.recorder.record_detection(detection, now_utc)

        self.components.fusion.process_cycle(
            detections, now_utc
        )

        tracks.clear()
        tracks.update(self.components.track_manager.tracks)

    def _assess_track(
        self, track: UnifiedTrack, now_utc: float
    ) -> None:
        assessment = self.components.scorer.score(track)

        track.threat_score = assessment.threat_score
        track.threat_level = assessment.threat_level
        self._assessments[track.track_id] = assessment

        self._maybe_designate(track, assessment)

        previous = self._threat_levels.get(track.track_id)

        if previous != assessment.threat_level.name:
            self._threat_levels[track.track_id] = (
                assessment.threat_level.name
            )
            logger.info(
                "track %s threat %s (score %.2f) iff=%s",
                track.track_id,
                assessment.threat_level.name,
                assessment.threat_score,
                track.iff_status.value,
            )

    def _maybe_designate(self, track: UnifiedTrack, assessment) -> None:
        """Apply the operator's hostile-designation policy.

        This is the headless stand-in for an operator deciding that an
        uncooperative contact inside the protected volume is a threat.
        Without a designation an unidentified track is only ever
        investigated, which is the safe default.
        """

        if self.designate != "zone":
            return

        # a thinner picture must not declare new threats
        if not self.degradation.permits_designation():
            return

        if track.iff_status != IffStatus.UNKNOWN:
            return

        if assessment.airspace_violation_score <= 0.0:
            return

        if not any(
            zone.allow_designation
            for zone in self.components.airspace.zones
            if zone.contains(track.x, track.y, track.z)
        ):
            return

        if (
            assessment.threat_score
            < self.roe.min_threat_for_engagement
        ):
            return

        track.iff_status = IffStatus.HOSTILE
        self._designated.add(track.track_id)

        if self.recorder is not None:
            self.recorder.record_event(
                "designation",
                track_id=track.track_id,
                threat=float(assessment.threat_score),
            )

        logger.warning(
            "SIMULATED OPERATOR DESIGNATION: track %s declared hostile "
            "(non-cooperative contact inside protected airspace, "
            "threat %.2f)",
            track.track_id,
            assessment.threat_score,
        )

    async def _post_cycle(
        self,
        tracks: list[UnifiedTrack],
        drones: dict,
        now_utc: float,
    ) -> None:
        self._apply_operator_policy()

        await self._execute_fleet_tasks()

        # sample after tasking moved the drones this cycle, so the range
        # that triggered completion is the range that gets recorded
        await self.metrics.observe(
            scenario=self.scenario,
            tracks=list(
                self.components.track_manager.tracks.values()
            ),
            fleet=self.components.fleet,
            elapsed_s=self.runtime.uptime_seconds,
        )

        await self._reconcile_engagements(now_utc)

    async def _run_failsafe(self, now_utc: float) -> None:
        """Watch telemetry and take over vehicles Aegis cannot trust."""

        authority = self.components.authority

        for drone_id, drone in self.components.drones.items():
            try:
                telemetry = await drone.get_telemetry()

            except Exception:  # noqa: BLE001 - a lost link is an input
                telemetry = None

            decision = self.failsafe.evaluate(
                drone_id, telemetry, now_utc
            )

            if decision is None:
                continue

            await apply_decision(
                decision,
                drone,
                authority,
                self.components.engagements,
            )

            if self.recorder is not None:
                self.recorder.record_event(
                    "failsafe",
                    now_utc,
                    decision=decision.to_dict(),
                )

    async def _execute_fleet_tasks(self) -> None:
        """Dispatch every configured vehicle to its role's controller."""

        if not self.degradation.permits_tasking():
            return

        track_table = self.components.track_manager.tracks
        authority = self.components.authority

        # operator intent is applied before the controllers read tasks,
        # so a human decision this cycle outranks automatic tasking
        self.operator_intents.apply(track_table)

        for drone_id, drone in self.components.drones.items():
            if drone.role is not DroneRole.SENTINEL:
                continue

            if not authority.is_commandable(drone_id):
                continue

            await self.components.sentinel_controller.execute_task(
                drone_id, track_table
            )

        for drone_id, drone in self.components.drones.items():
            if drone.role is not DroneRole.INTERCEPTOR:
                continue

            if not authority.is_commandable(drone_id):
                continue

            await self.components.interceptor_controller.execute_task(
                drone_id, track_table
            )

    # ------------------------------------------------------------------
    # operator policy
    # ------------------------------------------------------------------

    def _apply_operator_policy(self) -> None:
        """Simulate an operator decision for pending approvals.

        This is the headless stand-in for a person at the console. It is
        opt-in, and every decision it makes is logged as simulated.
        """

        pending = self.operator_console.get_pending()

        if not pending or self.operator == "none":
            return

        for request in pending:
            engagement_id = request.engagement_id

            if self.operator == "approve":
                self.operator_console.approve(engagement_id)
                logger.warning(
                    "SIMULATED OPERATOR APPROVAL for %s "
                    "(track %s) — no human was involved",
                    engagement_id,
                    request.track_id,
                )

            else:
                self.operator_console.deny(engagement_id)
                logger.warning(
                    "SIMULATED OPERATOR DENIAL for %s (track %s)",
                    engagement_id,
                    request.track_id,
                )

    # ------------------------------------------------------------------
    # engagement reconciliation
    # ------------------------------------------------------------------

    def _apply_countermeasure_effect(
        self, record, track
    ) -> str:
        """Apply the countermeasure's effect to the ground-truth target.

        The interceptor reports the command; this decides what the world
        does about it. Jamming stops the target responding, capture holds
        it, and a kinetic effect removes it from the sensed picture.
        """

        effects = {
            "rf_jam": "jammed",
            "net_capture": "captured",
            "kinetic": "destroyed",
        }
        effect = effects.get(record.countermeasure.value)

        if effect is None:
            return "no effect modelled"

        target = None
        nearest = EFFECT_MATCH_RADIUS_M

        for candidate in self.scenario.targets:
            if candidate.effect is not None:
                continue

            distance = math.dist(
                (track.x, track.y, track.z), candidate.position
            )

            if distance < nearest:
                nearest = distance
                target = candidate

        if target is None:
            return "no matching target in the truth picture"

        target.apply_effect(effect)

        logger.info(
            "countermeasure %s on track %s: target %s %s",
            record.countermeasure.value,
            track.track_id,
            target.name,
            effect,
        )

        return f"target {target.name} {effect}"

    async def _reconcile_engagements(self, now_utc: float) -> None:
        """Promote records to match what the interceptor controller did."""

        engagements = self.components.engagements
        fleet = self.components.fleet

        for record in engagements.get_active():
            track = self.components.track_manager.tracks.get(
                record.track_id
            )

            if track is None or track.status.value == "deleted":
                engagements.abort(
                    record.engagement_id, "target lost"
                )
                logger.info(
                    "engagement %s aborted: target lost",
                    record.engagement_id,
                )
                continue

            if (
                record.state == EngagementState.APPROVED
                and track.engagement_state
                == EngagementState.IN_PROGRESS
            ):
                engagements.in_progress(record.engagement_id)

            if track.engagement_state == EngagementState.SUCCESS:
                countermeasure = record.countermeasure

                effect = self._apply_countermeasure_effect(
                    record, track
                )

                engagements.complete(
                    record.engagement_id,
                    success=True,
                    summary=(
                        "simulated "
                        f"{countermeasure.value}: {effect}"
                    ),
                )

                logger.info(
                    "engagement %s complete: simulated %s "
                    "against track %s",
                    record.engagement_id,
                    countermeasure.value,
                    record.track_id,
                )

                self.metrics.complete(record, now_utc)

                interceptor = fleet.get(record.interceptor_id)

                if interceptor is not None:
                    # the interceptor is done; send it home and free it
                    fleet.clear_task(record.interceptor_id)
                    await interceptor.return_to_home()

    # ------------------------------------------------------------------
    # run
    # ------------------------------------------------------------------

    async def run(
        self,
        duration_s: float | None = None,
    ) -> SimulationReport:
        """Run the scenario and return a report."""

        duration = (
            self.scenario.duration_s
            if duration_s is None
            else duration_s
        )

        logger.info(
            "starting scenario '%s' for %.1f s in %s mode",
            self.scenario.name,
            duration,
            self.mode,
        )
        logger.info("scenario: %s", self.scenario.description)

        for drone_id, drone in self.components.drones.items():
            spec = self.components.drone_configs[drone_id]

            native = self._native_drone(drone)

            # SimulationRunner owns native physics. Stop the standalone
            # wall-clock loop before connect so no step is taken outside
            # the deterministic per-cycle schedule.
            if native is not None:
                await native.suspend_simulation()

            await drone.connect()

            # starting a session is the act that grants Aegis control
            self.components.authority.grant(
                drone_id, reason="session start"
            )

            for _ in range(40):
                await drone.arm()
                if (await drone.get_telemetry()).is_armed:
                    break
                await asyncio.sleep(0.1)

            await drone.takeoff(
                float(
                    spec.params.get("takeoff_altitude_m", 25.0)
                )
            )

        try:
            for pipeline in self.components.onboard_cameras.values():
                pipeline.start()

            await self.runtime.run_for(duration)

        finally:
            await self.runtime.stop()

            for pipeline in self.components.onboard_cameras.values():
                await pipeline.stop()

            self.components.authority.drop_all("session end")
            for drone in self.components.drones.values():
                await drone.disconnect()
                native = self._native_drone(drone)
                if native is not None:
                    await native.resume_simulation()

        return self.build_report(duration)

    def build_report(
        self, requested_duration_s: float
    ) -> SimulationReport:
        statistics = self.runtime.cycle_statistics

        tracks = list(
            self.components.track_manager.tracks.values()
        )

        iff_counts: dict[str, int] = {}

        for track in tracks:
            key = track.iff_status.value
            iff_counts[key] = iff_counts.get(key, 0) + 1

        effects: dict[str, int] = {}

        for target in self.scenario.targets:
            if target.effect is not None:
                effects[target.effect] = (
                    effects.get(target.effect, 0) + 1
                )

        max_score = 0.0
        max_level = ThreatLevel.NONE

        for track in tracks:
            if track.threat_score > max_score:
                max_score = track.threat_score
                max_level = track.threat_level

        return SimulationReport(
            scenario=self.scenario.name,
            mode=self.mode,
            operator=self.operator,
            requested_duration_s=requested_duration_s,
            simulated_duration_s=self.runtime.uptime_seconds,
            cycles=int(statistics["cycles"]),
            average_cycle_ms=statistics["average_cycle_ms"],
            max_cycle_ms=statistics["max_cycle_ms"],
            sensors=self.runtime.sensor_count,
            drones=self.runtime.drone_count,
            tracks_total=len(tracks),
            tracks_confirmed=len(
                self.components.track_manager.get_confirmed_tracks()
            ),
            iff_counts=iff_counts,
            max_threat_score=round(max_score, 3),
            max_threat_level=max_level.name,
            engagement_states=(
                self.components.engagements.count_by_state()
            ),
            effects=effects,
            healthy=self.runtime.health.is_healthy,
            unhealthy_components=[
                component.component_id
                for component in self.runtime.health.get_unhealthy()
            ],
            failsafe_events=[
                decision.to_dict()
                for decision in self.failsafe.events
            ],
            autonomy=self.degradation.permissions.to_dict(),
            metrics=self.metrics.build(),
        )
