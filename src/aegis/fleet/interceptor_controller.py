"""Interceptor controller — track, engage, hand off, and confirm kill.

Interceptor drones are the fist of Aegis. They:
  1. Receive engagement orders from the task assigner
  2. Compute and fly intercept paths to the target
  3. Track the target with continuous position updates
  4. Execute the assigned countermeasure when in range
  5. Hand off terminal pursuit to the onboard edge at close range
  6. Confirm kill and report back

The controller never commands a vehicle outside Aegis authority, never
pursues an engagement that has not been approved, and never releases a
countermeasure itself: MAVLinkDrone.engage_target raises by design.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

from aegis.core.types import (
    CountermeasureType,
    DroneState,
    EngagementState,
    IffStatus,
    TrackStatus,
    UnifiedTrack,
)
from aegis.fleet.authority import AuthorityRegistry
from aegis.fleet.drone_interface import DroneInterface
from aegis.fleet.fleet_manager import FleetManager, TaskType
from aegis.fleet.models import GuidancePhase, TerminalPursuitCue

if TYPE_CHECKING:
    from aegis.engagement.manager import EngagementManager

logger = logging.getLogger(__name__)


class InterceptorController:
    """Manage interceptor drone engagement behavior."""

    # set by the runtime when a survey is configured; absent means the
    # ground is unknown and nothing is clamped
    terrain = None
    safety_margin_m = 30.0

    def __init__(
        self,
        fleet: FleetManager,
        engagement_speed_mps: float = 15.0,
        engagement_range_m: float = 12.0,
        handoff_range_m: float = 50.0,
        authority: AuthorityRegistry | None = None,
        engagement_manager: EngagementManager | None = None,
        handoff_ranges: Mapping[str, float] | None = None,
        engagement_speeds: Mapping[str, float] | None = None,
        coast_grace_cycles: int = 3,
    ) -> None:
        if engagement_speed_mps <= 0:
            raise ValueError("engagement_speed_mps must be positive")

        if engagement_range_m <= 0:
            raise ValueError("engagement_range_m must be positive")

        if coast_grace_cycles < 0:
            raise ValueError(
                "coast_grace_cycles must be zero or more"
            )

        def validate_handoff(value: float, label: str) -> None:
            if value < 0:
                raise ValueError(
                    f"{label} must be zero or more"
                )

            # Zero means the vehicle has no terminal edge loop; C2 flies
            # it in MID_COURSE all the way to the engagement envelope.
            if 0.0 < value <= engagement_range_m:
                raise ValueError(
                    f"{label} must be zero or greater than "
                    "engagement_range_m"
                )

        validate_handoff(handoff_range_m, "handoff_range_m")

        self._handoff_ranges = dict(handoff_ranges or {})
        self._engagement_speeds = dict(
            engagement_speeds or {}
        )

        for drone_id, value in self._handoff_ranges.items():
            validate_handoff(
                float(value),
                f"handoff_ranges[{drone_id!r}]",
            )

        for drone_id, value in self._engagement_speeds.items():
            if float(value) <= 0:
                raise ValueError(
                    f"engagement_speeds[{drone_id!r}] "
                    "must be positive"
                )

        self._fleet = fleet
        self._engagement_speed = engagement_speed_mps
        self._engagement_range = engagement_range_m
        self._handoff_range = handoff_range_m
        self._authority = authority
        self._engagement_manager = engagement_manager
        self._coast_grace_cycles = int(coast_grace_cycles)
        self._guidance_phase: dict[str, GuidancePhase] = {}
        self._consecutive_coast_cycles: dict[str, int] = {}

    @property
    def engagement_range_m(self) -> float:
        """Range at which the interceptor executes its countermeasure."""

        return self._engagement_range

    @property
    def engagement_speed_mps(self) -> float:
        return self._engagement_speed

    @property
    def coast_grace_cycles(self) -> int:
        return self._coast_grace_cycles

    @property
    def handoff_range_m(self) -> float:
        return self._handoff_range

    def handoff_range_for(self, drone_id: str) -> float:
        """Return the terminal-handoff range for one interceptor."""

        return float(
            self._handoff_ranges.get(drone_id, self._handoff_range)
        )

    def engagement_speed_for(self, drone_id: str) -> float:
        """Return the mid-course intercept speed for one interceptor."""

        return float(
            self._engagement_speeds.get(
                drone_id, self._engagement_speed
            )
        )

    @property
    def guidance_phase(self) -> dict[str, GuidancePhase]:
        return self._guidance_phase

    # ------------------------------------------------------------------
    # the 10 Hz tick
    # ------------------------------------------------------------------

    async def execute_task(
        self,
        drone_id: str,
        tracks: dict[str, UnifiedTrack],
    ) -> None:
        """Execute the current engagement task."""
        drone = self._fleet.get(drone_id)
        if drone is None:
            return

        # authority is checked before anything else, including revoke:
        # the guard refuses gated commands, and a dropped authority must
        # never leave a terminal loop running.
        if (
            self._authority is not None
            and not self._authority.is_commandable(drone_id)
        ):
            logger.warning(
                "%s: terminal guidance aborted (authority lost)",
                drone_id,
            )
            self._guidance_phase[drone_id] = GuidancePhase.ABORTED
            self._reset_coast_grace(drone_id)
            await self._revoke(drone_id, drone)
            return

        task = self._fleet.get_task(drone_id)

        if task is None or task.task_type != TaskType.ENGAGE:
            if (
                self._guidance_phase.get(drone_id)
                is GuidancePhase.TERMINAL_HANDOFF
            ):
                await self._revoke(drone_id, drone)
            self._guidance_phase[drone_id] = GuidancePhase.MID_COURSE
            self._reset_coast_grace(drone_id)
            await self._standby(drone)
            return

        target_id = task.target_id

        if target_id is None:
            logger.warning(
                "%s: terminal guidance aborted (task has no target)",
                drone_id,
            )
            self._guidance_phase[drone_id] = GuidancePhase.ABORTED
            self._reset_coast_grace(drone_id)
            await self._revoke(drone_id, drone)
            self._fleet.clear_task(drone_id)
            return

        track = tracks.get(target_id)

        if track is None:
            logger.warning(
                "%s: terminal guidance aborted (target %s missing)",
                drone_id,
                target_id,
            )
            self._guidance_phase[drone_id] = GuidancePhase.ABORTED
            self._reset_coast_grace(drone_id)
            await self._revoke(drone_id, drone)
            self._fleet.clear_task(drone_id)
            return

        previous = self._guidance_phase.get(
            drone_id, GuidancePhase.MID_COURSE
        )
        in_terminal = previous is GuidancePhase.TERMINAL_HANDOFF

        if track.status is TrackStatus.DELETED:
            logger.warning(
                "%s: terminal guidance aborted (target %s is %s)",
                drone_id,
                target_id,
                track.status.value,
            )
            self._guidance_phase[drone_id] = GuidancePhase.ABORTED
            self._reset_coast_grace(drone_id)
            await self._revoke(drone_id, drone)
            return

        if track.status is TrackStatus.COASTING:
            if not in_terminal:
                logger.warning(
                    "%s: terminal guidance aborted "
                    "(target %s is %s)",
                    drone_id,
                    target_id,
                    track.status.value,
                )
                self._guidance_phase[drone_id] = (
                    GuidancePhase.ABORTED
                )
                self._reset_coast_grace(drone_id)
                await self._revoke(drone_id, drone)
                return

            consecutive = (
                self._consecutive_coast_cycles.get(drone_id, 0)
                + 1
            )
            self._consecutive_coast_cycles[drone_id] = consecutive

            if consecutive <= self._coast_grace_cycles:
                # The edge loop owns the last few metres and can coast
                # on its own LOS rate estimate. Keep the terminal phase
                # (and its cue) alive for up to 300 ms at 10 Hz, well
                # inside the 500 ms edge deadman watchdog.
                self._guidance_phase[drone_id] = (
                    GuidancePhase.TERMINAL_HANDOFF
                )
                logger.debug(
                    "%s: terminal handoff holding through coasting "
                    "(%d/%d)",
                    drone_id,
                    consecutive,
                    self._coast_grace_cycles,
                )
                return

            logger.warning(
                "%s: terminal guidance aborted (target %s is %s)",
                drone_id,
                target_id,
                track.status.value,
            )
            self._guidance_phase[drone_id] = GuidancePhase.ABORTED
            self._reset_coast_grace(drone_id)
            await self._revoke(drone_id, drone)
            return

        self._reset_coast_grace(drone_id)

        # engagement approval gate: a task alone is not authority to
        # engage. QUEUED/AWAITING_HUMAN hold; ABORTED/FAILED/SUCCESS stop.
        if self._engagement_manager is not None:
            record = self._record_for(target_id)

            if record is None or record.state in (
                EngagementState.QUEUED,
                EngagementState.AWAITING_HUMAN,
            ):
                logger.debug(
                    "%s: terminal guidance holding (engagement %s is %s)",
                    drone_id,
                    record.engagement_id if record else "missing",
                    record.state.value if record else "missing",
                )
                self._guidance_phase[drone_id] = GuidancePhase.ABORTED
                self._reset_coast_grace(drone_id)
                await self._revoke(drone_id, drone)
                await self._hold(drone)
                return

            if record.state in (
                EngagementState.ABORTED,
                EngagementState.FAILED,
                EngagementState.SUCCESS,
            ):
                logger.warning(
                    "%s: terminal guidance aborted (engagement %s is %s)",
                    drone_id,
                    record.engagement_id,
                    record.state.value,
                )
                self._guidance_phase[drone_id] = GuidancePhase.ABORTED
                self._reset_coast_grace(drone_id)
                await self._revoke(drone_id, drone)
                self._fleet.clear_task(drone_id)
                return

        try:
            telemetry = await drone.get_telemetry()
        except Exception as error:  # noqa: BLE001 - an unreadable vehicle holds
            logger.warning(
                "%s: terminal guidance aborted (telemetry unavailable: %s)",
                drone_id,
                error,
            )
            self._guidance_phase[drone_id] = GuidancePhase.ABORTED
            self._reset_coast_grace(drone_id)
            await self._revoke(drone_id, drone)
            return

        cm = task.parameters.get(
            "countermeasure", CountermeasureType.RF_JAM
        )

        # update track engagement state
        track.assigned_interceptor_id = drone_id
        track.engagement_state = EngagementState.IN_PROGRESS

        dx = track.x - telemetry.x
        dy = track.y - telemetry.y
        dz = track.z - telemetry.z
        dist = math.sqrt(dx**2 + dy**2 + dz**2)

        left_terminal = False
        handoff_range = self.handoff_range_for(drone_id)
        engagement_speed = self.engagement_speed_for(drone_id)

        if in_terminal and (
            handoff_range <= 0.0
            or dist > handoff_range * 1.25
        ):
            # hysteresis: fall back to mid-course and stop the edge loop
            await self._revoke(drone_id, drone)
            in_terminal = False
            left_terminal = True
            self._guidance_phase[drone_id] = GuidancePhase.MID_COURSE
            self._reset_coast_grace(drone_id)

        if (
            handoff_range > 0.0
            and not in_terminal
            and dist <= handoff_range
        ):
            in_terminal = True

        if in_terminal:
            self._guidance_phase[drone_id] = (
                GuidancePhase.TERMINAL_HANDOFF
            )

            # the edge flies the last few metres; when it is inside the
            # terminal envelope the C2 executes the approved countermeasure
            if dist <= self._engagement_range:
                await self._engage(drone, target_id, cm)
                track.engagement_state = EngagementState.SUCCESS
                await self._revoke(drone_id, drone)
                self._reset_coast_grace(drone_id)
                self._fleet.clear_task(drone_id)
                return

            cue = self._terminal_cue(
                track, telemetry, dist
            )

            try:
                await drone.send_terminal_cue(cue)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "terminal cue failed for %s", drone_id
                )
                self._guidance_phase[drone_id] = (
                    GuidancePhase.ABORTED
                )
                self._reset_coast_grace(drone_id)
                await self._revoke(drone_id, drone)

            return

        self._guidance_phase[drone_id] = GuidancePhase.MID_COURSE
        self._reset_coast_grace(drone_id)

        if dist < self._engagement_range and not left_terminal:
            # engage!
            await self._engage(drone, target_id, cm)
            # in production: wait for kill confirmation
            track.engagement_state = EngagementState.SUCCESS
            self._fleet.clear_task(drone_id)
        else:
            # intercept
            await drone.track_target(target_id)
            # compute lead intercept
            if dist > 0:
                lead_time = dist / engagement_speed
                ip_x = track.x + track.vx * lead_time
                ip_y = track.y + track.vy * lead_time
                ip_z = track.z + track.vz * lead_time
                await drone.goto(
                    ip_x,
                    ip_y,
                    self._above_terrain(ip_x, ip_y, ip_z),
                    speed=engagement_speed,
                )

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _reset_coast_grace(self, drone_id: str) -> None:
        self._consecutive_coast_cycles.pop(drone_id, None)

    async def _engage(
        self,
        drone: DroneInterface,
        target_id: str,
        countermeasure: CountermeasureType,
    ) -> None:
        """Execute or hand off the approved countermeasure.

        Aegis itself never actuates an effector.  ``MAVLinkDrone`` raises
        ``NotImplementedError`` at that product boundary; reaching the
        engagement envelope still completes the terminal handoff and is
        recorded as success, while the actual device remains external.
        """

        try:
            await drone.engage_target(target_id, countermeasure)
        except NotImplementedError:
            logger.warning(
                "%s: engagement envelope reached for %s; "
                "handed off at the external effector boundary",
                getattr(drone, "drone_id", "?"),
                target_id,
            )

    def _record_for(self, track_id: str):
        assert self._engagement_manager is not None

        active = [
            record
            for record in self._engagement_manager.get_active()
            if record.track_id == track_id
        ]

        if active:
            return active[-1]

        return self._engagement_manager.get_by_track(track_id)

    def _terminal_cue(
        self,
        track: UnifiedTrack,
        telemetry,
        dist: float,
    ) -> TerminalPursuitCue:
        if dist > 0.0:
            ux = (track.x - telemetry.x) / dist
            uy = (track.y - telemetry.y) / dist
            uz = (track.z - telemetry.z) / dist
            rel_vx = track.vx - telemetry.vx
            rel_vy = track.vy - telemetry.vy
            rel_vz = track.vz - telemetry.vz
            closing_speed = -(
                rel_vx * ux + rel_vy * uy + rel_vz * uz
            )
        else:
            closing_speed = 0.0

        return TerminalPursuitCue(
            track_id=track.track_id,
            target_enu_pos=(track.x, track.y, track.z),
            target_enu_vel=(track.vx, track.vy, track.vz),
            closing_speed_mps=float(closing_speed),
            min_altitude_enu=float(
                self._above_terrain(track.x, track.y, -1e6)
            ),
            grant_ttl_ms=500,
            timestamp_monotonic=time.monotonic(),
        )

    async def _hold(self, drone: DroneInterface) -> None:
        """Hold station at the current position, above the terrain."""

        try:
            telemetry = await drone.get_telemetry()
        except Exception:  # noqa: BLE001
            return

        z = self._above_terrain(
            telemetry.x, telemetry.y, telemetry.z
        )

        try:
            await drone.loiter(
                telemetry.x, telemetry.y, z, radius=50.0
            )
        except Exception:  # noqa: BLE001
            logger.exception("hold command failed")

    async def _revoke(
        self, drone_id: str, drone: DroneInterface
    ) -> None:
        try:
            await drone.revoke_terminal_cue()
        except Exception:  # noqa: BLE001
            logger.exception(
                "revoke terminal cue failed for %s", drone_id
            )

    def _above_terrain(self, x: float, y: float, z: float) -> float:
        """Never command a descent into ground the survey can see.

        Outside coverage the height is unknown, so the command stands:
        the terrain mask refuses to invent a hill it did not survey.
        """

        if self.terrain is None:
            return z

        ground = self.terrain.height_at(x, y)

        if ground is None:
            return z

        return max(z, ground + self.safety_margin_m)

    async def _standby(self, drone: DroneInterface) -> None:
        """Keep interceptor airborne and ready."""
        if drone.current_state not in (
            DroneState.PATROL,
            DroneState.TAKEOFF,
            DroneState.TRACKING,
            DroneState.ENGAGING,
        ):
            try:
                telemetry = await drone.get_telemetry()
            except Exception:  # noqa: BLE001
                return

            await drone.loiter(
                telemetry.x,
                telemetry.y,
                self._above_terrain(
                    telemetry.x, telemetry.y, 50.0
                ),
                radius=100.0,
            )
