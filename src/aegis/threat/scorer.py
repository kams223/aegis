"""Composite threat scorer for the Aegis counter-drone system.

Weighted scoring across IFF (0.30), airspace (0.25), trajectory
(0.20), size/payload (0.15), and behavior (0.10) factors.
"""

from aegis.core.types import (
    IffStatus,
    ThreatAssessment,
    ThreatLevel,
    UnifiedTrack,
)
from aegis.threat.airspace import AirspaceMonitor
from aegis.threat.classifier import DroneClassifier
from aegis.threat.trajectory import TrajectoryPredictor


class ThreatScorer:

    def __init__(
        self,
        trajectory_predictor=None,
        airspace_monitor=None,
        drone_classifier=None,
        weights=None,
    ):
        self._trajectory = trajectory_predictor or TrajectoryPredictor()
        self._airspace = airspace_monitor or AirspaceMonitor()
        self._classifier = drone_classifier or DroneClassifier()
        self._weights = weights or {
            "iff": 0.30,
            "airspace": 0.25,
            "trajectory": 0.20,
            "size": 0.15,
            "behavior": 0.10,
        }

    def score(self, track: UnifiedTrack) -> ThreatAssessment:
        iff_s, iff_r = self._score_iff(track)
        as_s, as_r = self._score_airspace(track)
        tr_s, tr_r = self._score_trajectory(track)
        sz_s, sz_r = self._score_size(track)
        bh_s, bh_r = self._score_behavior(track)

        composite = (
            iff_s * self._weights["iff"]
            + as_s * self._weights["airspace"]
            + tr_s * self._weights["trajectory"]
            + sz_s * self._weights["size"]
            + bh_s * self._weights["behavior"]
        )
        composite = max(0.0, min(1.0, composite))

        return ThreatAssessment(
            track_id=track.track_id,
            iff_status=track.iff_status,
            threat_level=self._to_threat_level(composite),
            threat_score=round(composite, 3),
            classification_score=sz_s,
            airspace_violation_score=as_s,
            trajectory_score=tr_s,
            size_score=sz_s,
            behavior_score=bh_s,
            classification_rationale=sz_r,
            airspace_rationale=as_r,
            trajectory_rationale=tr_r,
            summary="",
        )
    def _score_iff(self, track):
        mapping = {
            IffStatus.HOSTILE: (1.0, "Confirmed hostile"),
            IffStatus.UNKNOWN: (0.6, "Unidentified"),
            IffStatus.FRIENDLY_AEGIS: (0.0, "Aegis authenticated"),
            IffStatus.FRIENDLY_REGISTERED: (0.0, "Registered friendly"),
            IffStatus.NEUTRAL: (0.1, "Neutral / civilian"),
        }
        return mapping.get(track.iff_status, (0.5, "Unknown"))

    def _score_airspace(self, track):
        violations = self._airspace.check_track(track)
        if not violations:
            return 0.0, "No violations"
        worst = max(violations, key=lambda v: v.severity)
        return worst.severity, f"Violation: {worst.zone_name}"

    def _score_trajectory(self, track):
        pred = self._trajectory.predict(track)
        score = 0.0
        reasons = []
        if pred.is_approaching:
            score += 0.4; reasons.append("approaching")
        if pred.is_high_speed:
            score += 0.3; reasons.append("high speed")
        if pred.is_loitering:
            score += 0.2; reasons.append("loitering")
        if pred.trajectory_type == "vertical":
            score += 0.1; reasons.append("vertical")
        return min(1.0, score), "; ".join(reasons) if reasons else "benign"

    def _score_size(self, track):
        c = self._classifier.classify(track)
        scores = {"micro": 0.1, "mini": 0.2, "small": 0.4,
                  "medium": 0.7, "large": 0.9, "unknown": 0.5}
        score = scores.get(c.size_class.value, 0.5)
        if c.has_payload:
            score = min(1.0, score + c.payload_risk * 0.2)
        return score, f"{c.size_class.value} {c.drone_type.value}"

    def _score_behavior(self, track):
        speed = (track.vx**2 + track.vy**2 + track.vz**2) ** 0.5
        if speed > 40:
            return 0.6, "high-velocity"
        if track.observation_count < 3:
            return 0.3, "new contact"
        return 0.0, "normal"

    @staticmethod
    def _to_threat_level(score):
        if score >= 0.8: return ThreatLevel.CRITICAL
        if score >= 0.6: return ThreatLevel.HIGH
        if score >= 0.4: return ThreatLevel.MEDIUM
        if score >= 0.2: return ThreatLevel.LOW
        return ThreatLevel.NONE