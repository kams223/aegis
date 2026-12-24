"""Engagement runtime callback — wires engagement decisions into the Aegis event loop.

This callback is registered with AegisRuntime.set_engagement_callback()
and runs once per fusion cycle. It evaluates all active tracks against
the ROE, assigns interceptors via the fleet task assigner, queues
engagements, and manages the human-in-the-loop workflow.
"""

import time
from collections.abc import Callable

from aegis.core.types import (
    CountermeasureType,
    IffStatus,
    UnifiedTrack,
)
from aegis.engagement.countermeasures import CountermeasureSelector
from aegis.engagement.manager import EngagementManager
from aegis.engagement.roe import ROEConfig, ROEEngine
from aegis.engagement.human_override import HumanOverride
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.fleet_manager import FleetManager, TaskType
from aegis.fleet.task_assigner import TaskAssigner
from aegis.runtime.degradation import DegradationPolicy
from aegis.threat.airspace import AirspaceMonitor


class EngagementCallback:
    """Bridges the fusion cycle to the engagement pipeline.

    Each cycle:
      1. Evaluate all hostile/unknown tracks against ROE
      2. Assign interceptors to eligible threats
      3. Queue engagements and request human approval if needed
      4. Check for approval timeouts
      5. Execute approved engagements via interceptor controllers
    """

    def __init__(
        self,
        fleet: FleetManager,
        engagement_manager: EngagementManager | None = None,
        roe_config: ROEConfig | None = None,
        assigner: TaskAssigner | None = None,
        countermeasure_selector: CountermeasureSelector | None = None,
        airspace_monitor: AirspaceMonitor | None = None,
        degradation: DegradationPolicy | None = None,
    ) -> None:
        self._fleet = fleet
        self._engagements = engagement_manager or EngagementManager(
            fleet
        )
        self._roe = ROEEngine(
            roe_config or ROEConfig(),
            airspace_monitor=airspace_monitor,
        )
        self._human = HumanOverride(
            self._engagements, self._roe.config
        )
        self._assigner = assigner or TaskAssigner(fleet)
        self._selector = countermeasure_selector or CountermeasureSelector()
        self._degradation = degradation

    # ------------------------------------------------------------------
    # runtime callback
    # ------------------------------------------------------------------

    def make_callback(self) -> Callable:
        """Return a callback compatible with AegisRuntime."""

        async def callback(
            tracks: list[UnifiedTrack],
            drones: dict[str, DroneInterface],
            now_utc: float,
        ) -> None:
            await self.process_cycle(tracks, drones)

        return callback

    # ------------------------------------------------------------------
    # cycle
    # ------------------------------------------------------------------

    async def process_cycle(
        self,
        tracks: list[UnifiedTrack],
        drones: dict[str, DroneInterface],
    ) -> None:
        """Execute one engagement decision cycle."""

        # A degraded picture must not produce fresh engagements. The
        # policy is consulted before anything is queued, not after.
        if (
            self._degradation is not None
            and not self._degradation.permits_new_engagement()
        ):
            return

        # 1. check approval timeouts
        self._human.check_timeouts()

        # 2. get eligible threats (hostile + high-threat unknown)
        eligible = [
            t
            for t in tracks
            if t.iff_status
            in (IffStatus.HOSTILE, IffStatus.UNKNOWN)
            and t.threat_score >= self._roe.config.min_threat_for_engagement
        ]

        if not eligible:
            return

        # 3. sort by threat score (highest first)
        eligible.sort(key=lambda t: t.threat_score, reverse=True)

        # 4. try to assign for each threat
        active_count = len(self._engagements.get_active())

        for track in eligible:
            if track.engagement_state is not None:
                # A track that has already been queued, approved, engaged,
                # or resolved is not re-queued. Repeated engagement of the
                # same object is a decision for the operator, not the loop.
                continue

            # assign interceptor
            assignments = await self._assigner.assign([track])
            if not assignments:
                continue

            drone_id, track_id, task_type = assignments[0]

            if task_type != TaskType.ENGAGE:
                continue  # sentinel investigating, not engaging

            # select countermeasure
            drone = drones.get(drone_id)
            if drone is None:
                continue

            cm = self._selector.select(track, drone)

            # ROE check
            decision = self._roe.evaluate(track, cm, active_count)
            if decision.value == "denied":
                continue

            # queue engagement
            record = self._engagements.queue(track, drone_id, cm)
            active_count += 1

            needs_human = decision.value == "needs_human"

            if (
                self._degradation is not None
                and self._degradation.requires_human_review()
            ):
                needs_human = True

            # human approval if needed
            if needs_human:
                self._human.request_approval(
                    record.engagement_id
                )
            else:
                self._engagements.approve(record.engagement_id)

    # ------------------------------------------------------------------
    # public API (for C2 interface)
    # ------------------------------------------------------------------

    @property
    def engagement_manager(self) -> EngagementManager:
        return self._engagements

    @property
    def human_override(self) -> HumanOverride:
        return self._human

    @property
    def roe_engine(self) -> ROEEngine:
        return self._roe

    def kill_all(self) -> int:
        """Emergency kill all active and pending engagements."""
        count = self._human.kill_all()
        count += self._engagements.kill_all()
        return count