"""Hungarian algorithm data association for multi-sensor fusion.

Matches incoming Detection3D objects to existing UnifiedTrack objects
using a cost matrix based on Mahalanobis distance. Unmatched detections
initiate new tracks; unmatched tracks begin coasting.
"""

import math

import numpy as np

from aegis.core.types import Detection3D, TrackStatus, UnifiedTrack
from aegis.fusion.kalman import KalmanFilter3D


# Association assumes one measurement-noise floor for every sensor. That
# is a simplification: a radar localises to a few metres and an acoustic
# array to tens. Detections that report their own covariance override it,
# so the assumption only applies to sensors that stay silent about their
# accuracy.
ASSOCIATION_MEASUREMENT_SIGMA_M = 20.0


def measurement_covariance(
    detection: Detection3D,
) -> np.ndarray:
    """Return the 3x3 measurement covariance for one detection.

    A full matrix wins over per-axis variances, which win over the shared
    floor. Anything declared is used as given: a sensor that under-reports
    its error gets a tighter gate, which is the failure mode we want to be
    visible rather than silently absorbed.
    """

    if detection.covariance_3x3 is not None:
        matrix = np.asarray(
            detection.covariance_3x3, dtype=np.float64
        )

        if matrix.shape != (3, 3):
            raise ValueError(
                "covariance_3x3 must be a 3x3 matrix"
            )

        if not np.all(np.isfinite(matrix)):
            raise ValueError(
                "covariance_3x3 must be finite"
            )

        return matrix

    if detection.covariance_m2 is not None:
        variance = np.asarray(
            detection.covariance_m2, dtype=np.float64
        )

        if variance.shape != (3,):
            raise ValueError(
                "covariance_m2 must hold three variances"
            )

        if np.any(variance <= 0.0):
            raise ValueError(
                "covariance_m2 variances must be positive"
            )

        return np.diag(variance)

    return np.eye(3) * (ASSOCIATION_MEASUREMENT_SIGMA_M ** 2)


def associate_detections_to_tracks(
    detections: list[Detection3D],
    tracks: dict[str, UnifiedTrack],
    kalman_filters: dict[str, KalmanFilter3D],
    gate_threshold: float = 9.0,  # chi-squared, 3-DOF, 99.7%
) -> tuple[
    list[tuple[int, str]],  # matches: (det_idx, track_id)
    list[int],  # unmatched detections (indices)
    list[str],  # unmatched tracks (track_ids)
]:
    """Assign detections to existing tracks via the Hungarian algorithm.

    Parameters
    ----------
    detections : list[Detection3D]
        Incoming detections from all sensors this cycle.
    tracks : dict[str, UnifiedTrack]
        Existing tracks. Coasting tracks remain candidates: a track that
        missed a cycle is still the same object, and excluding it would
        spawn a duplicate track the moment a sensor sees it again.
    kalman_filters : dict[str, KalmanFilter3D]
        Kalman filter per track (for Mahalanobis gate).
    gate_threshold : float
        Chi-squared threshold for the validation gate (3 DOF).

    Returns
    -------
    matches : list[tuple[int, str]]
        (detection_index, track_id) pairs.
    unmatched_detections : list[int]
        Indices of detections with no matching track.
    unmatched_tracks : list[str]
        Track IDs with no matching detection.
    """
    if not detections:
        return [], [], list(tracks.keys())

    if not tracks:
        return [], list(range(len(detections))), []

    active_tracks = {
        tid: t
        for tid, t in tracks.items()
        if t.status
        in (
            TrackStatus.TENTATIVE,
            TrackStatus.CONFIRMED,
            TrackStatus.COASTING,
        )
    }

    if not active_tracks:
        return [], list(range(len(detections))), []

    track_ids = list(active_tracks.keys())
    n_det = len(detections)
    n_trk = len(track_ids)

    # build cost matrix
    cost = np.full((n_det, n_trk), 1e9)

    for i, det in enumerate(detections):
        det_pos = np.array([det.x, det.y, det.z])
        for j, tid in enumerate(track_ids):
            kf = kalman_filters.get(tid)
            if kf is None:
                continue
            # Mahalanobis distance, gated against this sensor's own
            # measurement accuracy when it reports one
            innovation = det_pos - kf.position
            S = kf.H @ kf.P @ kf.H.T + measurement_covariance(det)
            try:
                mahal = (
                    innovation.T @ np.linalg.inv(S) @ innovation
                )
                if mahal < gate_threshold:
                    cost[i, j] = mahal
            except np.linalg.LinAlgError:
                cost[i, j] = 1e9

    # Hungarian algorithm (greedy fallback if scipy unavailable)
    matches, unmatched_det, unmatched_trk = _hungarian(
        cost, n_det, n_trk, gate_threshold
    )

    matched_pairs = [
        (d, track_ids[t])
        for d, t in matches
        if cost[d, t] < gate_threshold
    ]

    return matched_pairs, unmatched_det, [
        track_ids[t] for t in unmatched_trk
    ]


def _hungarian(
    cost: np.ndarray,
    n_rows: int,
    n_cols: int,
    max_cost: float,
) -> tuple[
    list[tuple[int, int]],
    list[int],
    list[int],
]:
    """Greedy Hungarian-style assignment (suboptimal but fast).

    Sorts all feasible pairs by cost and greedily assigns.
    Sufficient for real-time sensor fusion where optimality
    is less critical than latency.
    """
    # collect all feasible pairs
    pairs: list[tuple[float, int, int]] = []
    for i in range(n_rows):
        for j in range(n_cols):
            if cost[i, j] < max_cost:
                pairs.append((cost[i, j], i, j))

    pairs.sort(key=lambda x: x[0])

    assigned_rows: set[int] = set()
    assigned_cols: set[int] = set()
    matches: list[tuple[int, int]] = []

    for _, i, j in pairs:
        if i not in assigned_rows and j not in assigned_cols:
            matches.append((i, j))
            assigned_rows.add(i)
            assigned_cols.add(j)

    unmatched_rows = [
        i for i in range(n_rows) if i not in assigned_rows
    ]
    unmatched_cols = [
        j for j in range(n_cols) if j not in assigned_cols
    ]

    return matches, unmatched_rows, unmatched_cols


def mahalanobis_distance(
    detection: Detection3D,
    track: UnifiedTrack,
) -> float:
    """Compute the squared Mahalanobis distance between a detection
    and a track's estimated position."""
    dx = detection.x - track.x
    dy = detection.y - track.y
    dz = detection.z - track.z

    var_x = max(track.var_x, 1e-6)
    var_y = max(track.var_y, 1e-6)
    var_z = max(track.var_z, 1e-6)

    return (dx * dx) / var_x + (dy * dy) / var_y + (dz * dz) / var_z