"""Drone classifier — identify drone type, size, and characteristics.

Classifies detected drones based on observable features:
- Size class (micro, mini, small, medium, large)
- Rotor configuration (quad, hexa, octo, fixed-wing)
- Payload estimation
- RF fingerprint matching
"""

import math
from dataclasses import dataclass
from enum import Enum

from aegis.core.types import Detection3D, UnifiedTrack


class DroneSizeClass(Enum):
    MICRO = "micro"  # < 250g, e.g., Tiny Whoop
    MINI = "mini"  # < 2kg, e.g., DJI Mini
    SMALL = "small"  # < 25kg, e.g., DJI Mavic, FPV
    MEDIUM = "medium"  # < 150kg, e.g., DJI Agras
    LARGE = "large"  # > 150kg, e.g., military UAS
    UNKNOWN = "unknown"


class DroneType(Enum):
    MULTIROTOR = "multirotor"
    FIXED_WING = "fixed_wing"
    VTOL = "vtol"
    HELICOPTER = "helicopter"
    FPV_RACING = "fpv_racing"
    UNKNOWN = "unknown"


@dataclass
class DroneClassification:
    """Classification result for one track."""

    track_id: str
    size_class: DroneSizeClass = DroneSizeClass.UNKNOWN
    drone_type: DroneType = DroneType.UNKNOWN
    estimated_mass_kg: float | None = None
    has_payload: bool = False
    payload_risk: float = 0.0  # 0.0-1.0
    rf_protocol: str | None = None
    classification_confidence: float = 0.0


class DroneClassifier:
    """Classify drone tracks based on observable characteristics."""

    # approximate dimension → size class mapping
    DIMENSION_THRESHOLDS = {
        DroneSizeClass.MICRO: (0.0, 0.3),
        DroneSizeClass.MINI: (0.3, 0.5),
        DroneSizeClass.SMALL: (0.5, 2.0),
        DroneSizeClass.MEDIUM: (2.0, 8.0),
        DroneSizeClass.LARGE: (8.0, float("inf")),
    }

    def classify(
        self, track: UnifiedTrack
    ) -> DroneClassification:
        """Classify one track based on its accumulated observations."""
        classification = DroneClassification(track_id=track.track_id)

        # size class from velocity + observation patterns
        speed = math.sqrt(
            track.vx**2 + track.vy**2 + track.vz**2
        )

        # heuristic classification
        if speed > 40:
            classification.drone_type = DroneType.FIXED_WING
            classification.size_class = DroneSizeClass.LARGE
        elif speed > 25:
            classification.drone_type = DroneType.FPV_RACING
            classification.size_class = DroneSizeClass.SMALL
        elif speed < 2:
            classification.drone_type = DroneType.MULTIROTOR
            classification.size_class = DroneSizeClass.SMALL
        else:
            classification.drone_type = DroneType.MULTIROTOR
            classification.size_class = DroneSizeClass.SMALL

        # payload risk (heuristic)
        if classification.size_class in (
            DroneSizeClass.MEDIUM,
            DroneSizeClass.LARGE,
        ):
            classification.has_payload = True
            classification.payload_risk = 0.7
        elif classification.drone_type == DroneType.FPV_RACING:
            classification.has_payload = True
            classification.payload_risk = 0.5

        # confidence
        classification.classification_confidence = (
            0.5 + track.observation_count * 0.02
        )
        classification.classification_confidence = min(
            1.0,
            classification.classification_confidence,
        )

        return classification

    def classify_from_detection(
        self, detection: Detection3D
    ) -> DroneClassification:
        """Quick-classify from a single detection."""
        classification = DroneClassification(
            track_id=detection.sensor_id
        )
        classification.drone_type = DroneType.UNKNOWN
        classification.size_class = DroneSizeClass.UNKNOWN
        classification.classification_confidence = detection.confidence
        return classification