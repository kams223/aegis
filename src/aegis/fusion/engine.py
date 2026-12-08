"""Multi-sensor fusion engine for the Aegis counter-drone system.

Orchestrates the complete fusion cycle:
  1. Predict all existing tracks forward
  2. Associate incoming detections to tracks (Hungarian)
  3. Update matched tracks with new measurements
  4. Initiate new tracks for unmatched detections
  5. Coast unmatched tracks (predict without measurement)

Designed to be plugged into AegisRuntime as the fusion_callback.
"""

import time
from collections.abc import Callable

import numpy as np

from aegis.core.types import Detection3D, IffStatus, UnifiedTrack
from aegis.fusion.association import (
    associate_detections_to_tracks,
    measurement_covariance,
)
from aegis.fusion.kalman import KalmanFilter3D
from aegis.fusion.track_manager import TrackManager
from aegis.iff.classifier import IffClassifier


def _mahalanobis_squared(
    detection: Detection3D,
    kalman_filter: KalmanFilter3D,
) -> float:
    """Return squared Mahalanobis distance from a detection to a track."""

    innovation = (
        np.array([detection.x, detection.y, detection.z])
        - kalman_filter.position
    )

    covariance = (
        kalman_filter.H
        @ kalman_filter.P
        @ kalman_filter.H.T
        + measurement_covariance(detection)
    )

    try:
        return float(
            innovation.T @ np.linalg.inv(covariance) @ innovation
        )

    except np.linalg.LinAlgError:
        return float("inf")


def _nearest_gated_track(
    detection: Detection3D,
    track_ids: list[str],
    kalman_filters: dict[str, KalmanFilter3D],
    gate_threshold: float,
) -> str | None:
    """Return the closest track whose gate contains *detection*."""

    best_id: str | None = None
    best_distance = gate_threshold

    for track_id in track_ids:
        kalman_filter = kalman_filters.get(track_id)

        if kalman_filter is None:
            continue

        distance = _mahalanobis_squared(detection, kalman_filter)

        if distance < best_distance:
            best_distance = distance
            best_id = track_id

    return best_id


class FusionEngine:
    """Multi-sensor fusion engine.

    Call process_cycle() each fusion step with detections from all
    sensors. The engine manages track lifecycle internally.
    """

    def __init__(
        self,
        track_manager: TrackManager | None = None,
        iff_classifier: IffClassifier | None = None,
        dt: float = 0.1,
        gate_threshold: float = 9.0,
    ) -> None:
        self._track_manager = track_manager or TrackManager(dt=dt)
        self._iff_classifier = iff_classifier
        self._dt = dt
        self._gate_threshold = gate_threshold

    # ------------------------------------------------------------------
    # properties
    # ------------------------------------------------------------------

    @property
    def track_manager(self) -> TrackManager:
        return self._track_manager

    @property
    def tracks(self) -> dict[str, UnifiedTrack]:
        return self._track_manager.tracks

    # ------------------------------------------------------------------
    # main cycle
    # ------------------------------------------------------------------

    def process_cycle(
        self,
        detections: list[Detection3D],
        now_utc: float | None = None,
    ) -> dict[str, UnifiedTrack]:
        """Execute one complete fusion cycle.

        Parameters
        ----------
        detections : list[Detection3D]
            All detections from all sensors this cycle.
        now_utc : float | None
            Current UTC timestamp.

        Returns the updated track dictionary.
        """
        if now_utc is None:
            now_utc = time.time()

        # 1. predict all tracks forward
        self._track_manager.predict_all()

        # 2. associate detections → tracks
        matches, unmatched_det, unmatched_trk = (
            associate_detections_to_tracks(
                detections=detections,
                tracks=self._track_manager.tracks,
                kalman_filters=self._track_manager.kalman_filters,
                gate_threshold=self._gate_threshold,
            )
        )

        # 3. update matched tracks
        #
        # A second sensor reporting the same object in the same cycle must
        # refine the existing track rather than create a duplicate one, so
        # unmatched detections that fall inside the gate of an already
        # matched track are folded into that track's update.
        updates: dict[str, list[Detection3D]] = {}

        for det_idx, track_id in matches:
            updates.setdefault(track_id, []).append(detections[det_idx])

        new_detection_indices: list[int] = []

        for det_idx in unmatched_det:
            detection = detections[det_idx]

            absorbing_track = _nearest_gated_track(
                detection=detection,
                track_ids=list(updates),
                kalman_filters=self._track_manager.kalman_filters,
                gate_threshold=self._gate_threshold,
            )

            if absorbing_track is None:
                new_detection_indices.append(det_idx)
            else:
                updates[absorbing_track].append(detection)

        for track_id, track_detections in updates.items():
            for detection in track_detections:
                self._track_manager.update_track(track_id, detection)

            self._adopt_friendly_identification(
                track_id, track_detections
            )

        # 4. initiate new tracks for detections no track could absorb
        born_this_cycle: list[str] = []

        for det_idx in new_detection_indices:
            detection = detections[det_idx]

            # Several sensors can report the same object before any track
            # exists for it. Fold a detection into a track created moments
            # ago in this same cycle rather than starting a parallel one.
            sibling = _nearest_gated_track(
                detection=detection,
                track_ids=born_this_cycle,
                kalman_filters=self._track_manager.kalman_filters,
                gate_threshold=self._gate_threshold,
            )

            if sibling is not None:
                self._track_manager.update_track(
                    sibling, detection
                )
                continue

            # IFF classification
            iff_status = IffStatus.UNKNOWN
            if self._iff_classifier is not None:
                iff_status = (
                    self._iff_classifier.classify_detection(detection)
                )

            track_id = self._track_manager.initiate_track(
                detection, iff_status=iff_status
            )
            born_this_cycle.append(track_id)

        # 5. coast unmatched tracks
        for track_id in unmatched_trk:
            self._track_manager.coast_track(track_id)

        return self._track_manager.tracks

    # ------------------------------------------------------------------
    # identification
    # ------------------------------------------------------------------

    def _adopt_friendly_identification(
        self,
        track_id: str,
        detections: list[Detection3D],
    ) -> None:
        """Let a beacon upgrade a track that was born unidentified.

        Identification must not depend on which sensor happened to create
        the track. If the sensor that saw the object first carried no
        beacon — a radar miss, or an acoustic fix outside the beacon
        radius — the track used to stay UNKNOWN for its whole life, which
        could later get a friendly designated hostile.

        A verified friendly beacon on any associated detection therefore
        promotes the track. It never clears an existing HOSTILE
        designation: that is an operator decision, not a sensor one.
        """

        if self._iff_classifier is None:
            return

        track = self._track_manager.tracks.get(track_id)

        if track is None:
            return

        if track.iff_status in (
            IffStatus.FRIENDLY_AEGIS,
            IffStatus.FRIENDLY_REGISTERED,
            IffStatus.HOSTILE,
        ):
            return

        for detection in detections:
            status = self._iff_classifier.classify_detection(
                detection
            )

            if status in (
                IffStatus.FRIENDLY_AEGIS,
                IffStatus.FRIENDLY_REGISTERED,
            ):
                track.iff_status = status
                return

    # ------------------------------------------------------------------
    # AegisRuntime callback
    # ------------------------------------------------------------------

    def make_callback(self) -> Callable:
        """Return a callback compatible with AegisRuntime."""

        def callback(
            detections: list[Detection3D],
            tracks: dict[str, UnifiedTrack],
            now_utc: float,
        ) -> None:
            self.process_cycle(detections, now_utc)
            # sync runtime tracks with track manager
            tracks.clear()
            tracks.update(self._track_manager.tracks)

        return callback