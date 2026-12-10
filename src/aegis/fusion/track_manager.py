"""Track lifecycle manager for the Aegis fusion engine.

Manages the full lifecycle of UnifiedTrack objects:
  TENTATIVE → CONFIRMED → COASTING → DELETED
"""

import time
import uuid

import numpy as np

from aegis.core.types import (
    Detection3D,
    IffStatus,
    TrackStatus,
    UnifiedTrack,
)
from aegis.fusion.association import measurement_covariance
from aegis.fusion.kalman import KalmanFilter3D


def _generate_track_id() -> str:
    timestamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    suffix = uuid.uuid4().hex[:6]
    return f"T-{timestamp}-{suffix}"


class TrackManager:
    """Manages the set of active fused tracks."""

    def __init__(
        self,
        confirmation_count: int = 5,
        coast_cycles: int = 10,
        deletion_cycles: int = 30,
        dt: float = 0.1,
        process_noise: float = 1.0,
        measurement_noise_m: float = 10.0,
    ) -> None:
        self._confirmation_count = confirmation_count
        self._coast_cycles = coast_cycles
        self._deletion_cycles = deletion_cycles
        self._dt = dt
        self._process_noise = process_noise
        self._measurement_noise_m = measurement_noise_m

        self.tracks: dict[str, UnifiedTrack] = {}
        self.kalman_filters: dict[str, KalmanFilter3D] = {}
        self._missed_cycles: dict[str, int] = {}

    def initiate_track(
        self,
        detection: Detection3D,
        iff_status: IffStatus = IffStatus.UNKNOWN,
    ) -> str:
        track_id = _generate_track_id()
        track = UnifiedTrack(
            track_id=track_id,
            status=TrackStatus.TENTATIVE,
            x=detection.x,
            y=detection.y,
            z=detection.z,
            label=detection.label,
            label_confidence=detection.confidence,
            iff_status=iff_status,
            first_seen_utc=detection.timestamp_utc,
            last_seen_utc=detection.timestamp_utc,
            observation_count=1,
            contributing_sensors={detection.sensor_id},
        )
        kf = KalmanFilter3D(
            dt=self._dt,
            process_noise=self._process_noise,
            measurement_noise_m=self._measurement_noise_m,
        )
        kf.x = np.array([detection.x, detection.y, detection.z, 0, 0, 0])
        self.tracks[track_id] = track
        self.kalman_filters[track_id] = kf
        self._missed_cycles[track_id] = 0
        return track_id

    def confirm_observation(
        self,
        track_id: str,
        sensor_id: str,
        now_utc: float,
    ) -> bool:
        """Record a bearing-only sensor confirming this track.

        Nothing about the state estimate changes: a bearing carries no
        range, and using the track's own position as a measurement would
        count the ranging sensor's evidence twice. What does change is
        ``contributing_sensors``, which is the record that a camera, not
        only the radar, saw this object.
        """

        track = self.tracks.get(track_id)

        if track is None:
            return False

        track.contributing_sensors.add(sensor_id)

        return True

    def update_track(
        self, track_id: str, detection: Detection3D
    ) -> None:
        track = self.tracks.get(track_id)
        kf = self.kalman_filters.get(track_id)
        if track is None or kf is None:
            return
        m = np.array([detection.x, detection.y, detection.z])
        kf.update(
            m, measurement_cov=measurement_covariance(detection)
        )
        track.x, track.y, track.z = kf.position
        track.vx, track.vy, track.vz = kf.velocity
        track.var_x, track.var_y, track.var_z = kf.position_covariance
        track.var_vx, track.var_vy, track.var_vz = kf.velocity_covariance
        track.last_seen_utc = detection.timestamp_utc
        track.observation_count += 1
        track.contributing_sensors.add(detection.sensor_id)
        if detection.confidence > track.label_confidence:
            track.label = detection.label
            track.label_confidence = detection.confidence
        if (
            track.status == TrackStatus.TENTATIVE
            and track.observation_count >= self._confirmation_count
        ):
            track.status = TrackStatus.CONFIRMED
        if track.status == TrackStatus.COASTING:
            track.status = TrackStatus.CONFIRMED
        self._missed_cycles[track_id] = 0

    def predict_all(self, dt: float | None = None) -> None:
        for tid, kf in self.kalman_filters.items():
            track = self.tracks.get(tid)
            if track is None or track.status == TrackStatus.DELETED:
                continue
            kf.predict(dt)
            track.x, track.y, track.z = kf.position
            track.vx, track.vy, track.vz = kf.velocity

    def coast_track(self, track_id: str) -> None:
        track = self.tracks.get(track_id)
        if track is None or track.status == TrackStatus.DELETED:
            return
        if track.status in (TrackStatus.CONFIRMED, TrackStatus.COASTING):
            track.status = TrackStatus.COASTING
            self._missed_cycles[track_id] = (
                self._missed_cycles.get(track_id, 0) + 1
            )
            if self._missed_cycles[track_id] >= self._deletion_cycles:
                track.status = TrackStatus.DELETED
        elif track.status == TrackStatus.TENTATIVE:
            self._missed_cycles[track_id] = (
                self._missed_cycles.get(track_id, 0) + 1
            )
            if (
                self._missed_cycles[track_id] >= self._coast_cycles
            ):
                track.status = TrackStatus.DELETED

    def delete_track(self, track_id: str) -> None:
        track = self.tracks.get(track_id)
        if track is not None:
            track.status = TrackStatus.DELETED

    def get_active_tracks(self) -> list[UnifiedTrack]:
        return [
            t
            for t in self.tracks.values()
            if t.status != TrackStatus.DELETED
        ]

    def get_confirmed_tracks(self) -> list[UnifiedTrack]:
        return [
            t
            for t in self.tracks.values()
            if t.status == TrackStatus.CONFIRMED
        ]

    def count_by_status(self) -> dict[str, int]:
        counts = {
            "tentative": 0,
            "confirmed": 0,
            "coasting": 0,
            "deleted": 0,
        }
        for t in self.tracks.values():
            counts[t.status.value] += 1
        return counts

    @property
    def active_count(self) -> int:
        return sum(
            1
            for t in self.tracks.values()
            if t.status != TrackStatus.DELETED
        )