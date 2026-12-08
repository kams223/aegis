"""Intercept and tracking metrics for the simulator.

These metrics are borrowed in spirit from the Autonomous Intercept Drone
project — relative-distance convergence, line-of-sight bearing rate, and
a range-at-completion test — but expressed in Aegis's frame: metres and
ground truth, not image pixels, because Aegis has no seeker camera.

They answer three questions that a status report otherwise leaves open:

* How closely did the fused tracks follow the objects that were really
  there? (mean and worst position error against ground truth)
* How many track IDs did one physical object cost? (fragmentation — the
  metric that exposes a tracker that keeps losing and reacquiring)
* Did the interceptor actually close to engagement range, how close did
  it get, and how long did it take from approval?
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from aegis.core.types import (
    EngagementState,
    UnifiedTrack,
)

# A track is attributed to a target only when it is this close to the
# target's true position. Generous enough for a noisy acoustic estimate,
# tight enough that two separate contacts do not share a track.
TRUTH_MATCH_RADIUS_M = 80.0


@dataclass
class TargetTruthRecord:
    """How well the track picture represented one real object."""

    target: str
    label: str
    track_ids: set[str] = field(default_factory=set)
    samples: int = 0
    error_sum_m: float = 0.0
    max_error_m: float = 0.0
    first_tracked_s: float | None = None

    def observe(
        self,
        track_id: str,
        error_m: float,
        elapsed_s: float,
    ) -> None:
        self.track_ids.add(track_id)
        self.samples += 1
        self.error_sum_m += error_m
        self.max_error_m = max(self.max_error_m, error_m)

        if self.first_tracked_s is None:
            self.first_tracked_s = elapsed_s

    @property
    def mean_error_m(self) -> float:
        if not self.samples:
            return 0.0
        return self.error_sum_m / self.samples

    @property
    def fragment_count(self) -> int:
        return len(self.track_ids)


@dataclass
class InterceptRecord:
    """One engagement, measured from approval to completion."""

    engagement_id: str
    target_track: str
    target: str | None
    countermeasure: str
    approval_utc: float | None = None
    completion_utc: float | None = None
    minimum_range_m: float | None = None
    final_range_m: float | None = None
    engagement_range_m: float = 0.0
    reached_range: bool = False

    @property
    def duration_s(self) -> float | None:
        if self.approval_utc is None or self.completion_utc is None:
            return None
        return self.completion_utc - self.approval_utc


@dataclass
class SimulationMetrics:
    """Everything measured about one simulated run."""

    targets: list[TargetTruthRecord] = field(default_factory=list)
    intercepts: list[InterceptRecord] = field(default_factory=list)
    elapsed_s: float = 0.0

    @property
    def fragmentation(self) -> float:
        """Mean track IDs per target. 1.0 is a perfect tracker."""

        if not self.targets:
            return 0.0
        return sum(t.fragment_count for t in self.targets) / len(
            self.targets
        )

    @property
    def mean_position_error_m(self) -> float:
        samples = sum(t.samples for t in self.targets)
        if not samples:
            return 0.0
        return (
            sum(t.error_sum_m for t in self.targets) / samples
        )

    def to_dict(self) -> dict:
        return {
            "elapsed_s": round(self.elapsed_s, 3),
            "truth": [
                {
                    "target": t.target,
                    "label": t.label,
                    "track_ids": sorted(t.track_ids),
                    "fragmentation": t.fragment_count,
                    "samples": t.samples,
                    "mean_error_m": round(t.mean_error_m, 2),
                    "max_error_m": round(t.max_error_m, 2),
                    "first_tracked_s": (
                        None
                        if t.first_tracked_s is None
                        else round(t.first_tracked_s, 2)
                    ),
                }
                for t in self.targets
            ],
            "fragmentation": round(self.fragmentation, 2),
            "mean_position_error_m": round(
                self.mean_position_error_m, 2
            ),
            "intercepts": [
                {
                    "engagement_id": i.engagement_id,
                    "target": i.target,
                    "countermeasure": i.countermeasure,
                    "duration_s": (
                        None
                        if i.duration_s is None
                        else round(i.duration_s, 2)
                    ),
                    "minimum_range_m": (
                        None
                        if i.minimum_range_m is None
                        else round(i.minimum_range_m, 2)
                    ),
                    "final_range_m": (
                        None
                        if i.final_range_m is None
                        else round(i.final_range_m, 2)
                    ),
                    "engagement_range_m": i.engagement_range_m,
                    "reached_range": i.reached_range,
                }
                for i in self.intercepts
            ],
        }

    def summary_lines(self) -> list[str]:
        lines = [
            (
                "tracking           "
                f"{len(self.targets)} objects, "
                f"{self.fragmentation:.2f} tracks/object, "
                f"{self.mean_position_error_m:.1f} m mean error"
            )
        ]

        for intercept in self.intercepts:
            duration = (
                "n/a"
                if intercept.duration_s is None
                else f"{intercept.duration_s:.1f} s"
            )
            minimum = (
                "n/a"
                if intercept.minimum_range_m is None
                else f"{intercept.minimum_range_m:.1f} m"
            )

            lines.append(
                f"{intercept.engagement_id:<18} "
                f"{intercept.countermeasure:<12} "
                f"min range {minimum:<9} "
                f"range reached {'yes' if intercept.reached_range else 'no':<4} "
                f"duration {duration}"
            )

        return lines


class MetricsCollector:
    """Accumulate tracking and intercept metrics during a run."""

    def __init__(
        self,
        scenario,
        engagement_range_m: float,
    ) -> None:
        self._engagement_range = engagement_range_m
        self._records: dict[str, TargetTruthRecord] = {
            target.name: TargetTruthRecord(
                target=target.name, label=target.label
            )
            for target in scenario.targets
        }
        self._min_range: dict[str, float] = {}
        self._final_range: dict[str, float] = {}
        self._intercepts: dict[str, InterceptRecord] = {}
        self._elapsed_s = 0.0

    # ------------------------------------------------------------------
    # per-cycle sampling
    # ------------------------------------------------------------------

    async def observe(
        self,
        scenario,
        tracks: list[UnifiedTrack],
        fleet,
        elapsed_s: float,
    ) -> None:
        """Sample tracking error and interceptor range for this cycle."""

        self._elapsed_s = elapsed_s

        self._sample_truth(scenario, tracks, elapsed_s)
        await self._sample_ranges(tracks, fleet)

    def _sample_truth(
        self,
        scenario,
        tracks: list[UnifiedTrack],
        elapsed_s: float,
    ) -> None:
        if not scenario.targets:
            return

        for track in tracks:
            nearest = None
            nearest_error = TRUTH_MATCH_RADIUS_M

            for target in scenario.targets:
                error = math.dist(
                    (track.x, track.y, track.z), target.position
                )

                if error < nearest_error:
                    nearest_error = error
                    nearest = target

            if nearest is None:
                continue

            record = self._records.get(nearest.name)

            if record is None:
                continue

            record.observe(
                track_id=track.track_id,
                error_m=nearest_error,
                elapsed_s=elapsed_s,
            )

    async def _sample_ranges(
        self,
        tracks: list[UnifiedTrack],
        fleet,
    ) -> None:
        for track in tracks:
            if track.engagement_state not in (
                EngagementState.IN_PROGRESS,
                EngagementState.SUCCESS,
            ):
                continue

            interceptor_id = track.assigned_interceptor_id

            if interceptor_id is None:
                continue

            interceptor = fleet.get(interceptor_id)

            if interceptor is None:
                continue

            try:
                telemetry = await interceptor.get_telemetry()

            except Exception:  # noqa: BLE001 - metrics must not break a run
                continue

            distance = math.dist(
                (telemetry.x, telemetry.y, telemetry.z),
                (track.x, track.y, track.z),
            )

            previous = self._min_range.get(track.track_id)

            if previous is None or distance < previous:
                self._min_range[track.track_id] = distance

            self._final_range[track.track_id] = distance

    # ------------------------------------------------------------------
    # engagement completion
    # ------------------------------------------------------------------

    def complete(self, engagement, now_utc: float) -> None:
        """Freeze the measurements for one completed engagement."""

        track_id = engagement.track_id
        minimum = self._min_range.get(track_id)

        record = InterceptRecord(
            engagement_id=engagement.engagement_id,
            target_track=track_id,
            target=self._target_for_track(track_id),
            countermeasure=engagement.countermeasure.value,
            approval_utc=engagement.approved_at_utc,
            completion_utc=now_utc,
            minimum_range_m=minimum,
            final_range_m=self._final_range.get(track_id),
            engagement_range_m=self._engagement_range,
            reached_range=(
                minimum is not None
                and minimum <= self._engagement_range
            ),
        )

        self._intercepts[engagement.engagement_id] = record

    def _target_for_track(self, track_id: str) -> str | None:
        for record in self._records.values():
            if track_id in record.track_ids:
                return record.target
        return None

    # ------------------------------------------------------------------
    # results
    # ------------------------------------------------------------------

    def build(self) -> SimulationMetrics:
        return SimulationMetrics(
            targets=list(self._records.values()),
            intercepts=list(self._intercepts.values()),
            elapsed_s=self._elapsed_s,
        )
