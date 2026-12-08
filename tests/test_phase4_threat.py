"""Phase 4 tests: trajectory prediction, airspace monitor, drone classifier, threat scorer."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from aegis.core.types import (
    IffStatus,
    ThreatLevel,
    UnifiedTrack,
)
from aegis.threat.trajectory import (
    TrajectoryPredictor,
    compute_intercept_point,
)
from aegis.threat.airspace import (
    AirspaceMonitor,
    AirspaceZone,
    ZoneType,
)
from aegis.threat.classifier import (
    DroneClassifier,
    DroneSizeClass,
    DroneType,
)
from aegis.threat.scorer import ThreatScorer


def test_trajectory_predictor():
    pred = TrajectoryPredictor()
    track = UnifiedTrack(track_id="T-001")
    track.x, track.y, track.z = 100, 200, 50
    track.vx, track.vy, track.vz = -5, 0, 0
    track.var_x, track.var_y, track.var_z = 1, 1, 1

    tp = pred.predict(track)
    assert tp.speed == 5.0
    assert tp.is_approaching  # moving toward origin
    assert not tp.is_high_speed
    assert tp.trajectory_type == "direct"
    assert tp.horizon_1s[0] == 95.0

    print("  PASS test_trajectory_predictor")


def test_intercept_point():
    track = UnifiedTrack(track_id="T-001")
    track.x, track.y, track.z = 500, 0, 100
    track.vx, track.vy, track.vz = -10, 0, 0
    pred = TrajectoryPredictor()
    tp = pred.predict(track)

    ip = compute_intercept_point(
        interceptor_pos=(0, 0, 0),
        interceptor_speed=20,
        target_track=track,
        prediction=tp,
    )
    assert ip is not None
    # interceptor starts at origin, target at 500m, interceptor faster
    assert ip[0] < 500  # intercepts before origin

    print("  PASS test_intercept_point")


def test_airspace_monitor():
    monitor = AirspaceMonitor()
    zone = AirspaceZone(
        name="no_fly_alpha",
        zone_type=ZoneType.NO_FLY,
        vertices=[(0, 0), (100, 0), (100, 100), (0, 100)],
    )
    monitor.add_zone(zone)

    track = UnifiedTrack(track_id="T-001")
    track.x, track.y, track.z = 50, 50, 30

    violations = monitor.check_track(track)
    assert len(violations) == 1
    assert violations[0].zone_name == "no_fly_alpha"
    assert violations[0].severity > 0.8

    # track outside zone
    track.x = 500
    violations2 = monitor.check_track(track)
    assert len(violations2) == 0

    print("  PASS test_airspace_monitor")


def test_drone_classifier():
    clf = DroneClassifier()

    # slow multirotor
    track = UnifiedTrack(track_id="T-001")
    track.vx, track.vy, track.vz = 1, 0, 0
    c = clf.classify(track)
    assert c.drone_type == DroneType.MULTIROTOR

    # fast → FPV racing
    track.vx, track.vy, track.vz = 30, 0, 0
    c = clf.classify(track)
    assert c.drone_type == DroneType.FPV_RACING

    # very fast → fixed wing
    track.vx, track.vy, track.vz = 50, 0, 0
    c = clf.classify(track)
    assert c.drone_type == DroneType.FIXED_WING

    print("  PASS test_drone_classifier")


def test_threat_scorer():
    from aegis.threat.airspace import AirspaceMonitor, AirspaceZone, ZoneType

    airspace = AirspaceMonitor()
    airspace.add_zone(
        AirspaceZone(
            name="protected_area",
            zone_type=ZoneType.NO_FLY,
            vertices=[(-100, -100), (300, -100), (300, 300), (-100, 300)],
        )
    )
    scorer = ThreatScorer(airspace_monitor=airspace)

    # hostile track inside no-fly zone, approaching origin
    track = UnifiedTrack(track_id="T-001")
    track.x, track.y, track.z = 200, 200, 50
    track.vx, track.vy, track.vz = -15, -10, 0
    track.iff_status = IffStatus.HOSTILE
    track.observation_count = 5

    assessment = scorer.score(track)
    assert assessment.iff_status == IffStatus.HOSTILE
    assert assessment.threat_score > 0.5
    assert assessment.threat_level in (
        ThreatLevel.HIGH,
        ThreatLevel.CRITICAL,
    )

    # friendly track
    track2 = UnifiedTrack(track_id="T-002")
    track2.x, track2.y, track2.z = 500, 500, 100
    track2.vx, track2.vy, track2.vz = 0, 0, 0
    track2.iff_status = IffStatus.FRIENDLY_AEGIS

    assessment2 = scorer.score(track2)
    assert assessment2.threat_score < 0.2
    assert assessment2.threat_level in (ThreatLevel.NONE, ThreatLevel.LOW)

    print("  PASS test_threat_scorer")


if __name__ == "__main__":
    print("Aegis Phase 4 Threat Assessment Tests")
    print("=" * 40)
    test_trajectory_predictor()
    test_intercept_point()
    test_airspace_monitor()
    test_drone_classifier()
    test_threat_scorer()
    print("=" * 40)
    print("ALL PHASE 4 TESTS PASSED")