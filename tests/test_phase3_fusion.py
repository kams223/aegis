"""Phase 3 tests: data association, track manager, fusion engine, IFF."""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import numpy as np

from aegis.core.types import (
    Detection3D,
    DroneRole,
    IffStatus,
    TrackStatus,
    UnifiedTrack,
)
from aegis.fusion.association import (
    associate_detections_to_tracks,
    mahalanobis_distance,
)
from aegis.fusion.track_manager import TrackManager
from aegis.fusion.engine import FusionEngine
from aegis.iff.registry import FriendlyRegistry
from aegis.iff.crypto_beacon import generate_beacon, verify_beacon
from aegis.iff.classifier import IffClassifier


def test_association_empty():
    matches, unmatched_det, unmatched_trk = associate_detections_to_tracks(
        [], {}, {}
    )
    assert matches == []
    assert unmatched_det == []
    assert unmatched_trk == []
    print("  PASS test_association_empty")


def test_association_all_new():
    dets = [
        Detection3D("r1", time.time(), "drone", 0.9, 100, 200, 50),
        Detection3D("r1", time.time(), "drone", 0.8, 300, 400, 60),
    ]
    matches, unmatched_det, unmatched_trk = associate_detections_to_tracks(
        dets, {}, {}
    )
    assert matches == []
    assert unmatched_det == [0, 1]
    assert unmatched_trk == []
    print("  PASS test_association_all_new")


def test_track_manager_initiate():
    tm = TrackManager(confirmation_count=3)
    det = Detection3D("radar_01", time.time(), "drone", 0.9, 100, 200, 50)
    tid = tm.initiate_track(det)
    assert tid.startswith("T-")
    assert tm.tracks[tid].status == TrackStatus.TENTATIVE
    assert tm.tracks[tid].observation_count == 1
    assert tid in tm.kalman_filters
    print("  PASS test_track_manager_initiate")


def test_track_manager_lifecycle():
    tm = TrackManager(confirmation_count=3, coast_cycles=2, deletion_cycles=5)

    # create track
    det = Detection3D("r1", time.time(), "drone", 0.9, 100, 200, 50)
    tid = tm.initiate_track(det)

    # update 3 times → confirmed
    for i in range(4):
        det2 = Detection3D(
            "r1", time.time(), "drone", 0.9, 100 + i, 200 + i, 50
        )
        tm.predict_all()
        tm.update_track(tid, det2)

    assert tm.tracks[tid].status == TrackStatus.CONFIRMED
    assert tm.tracks[tid].observation_count == 5

    # coast until deletion
    for _ in range(6):
        tm.predict_all()
        tm.coast_track(tid)

    assert tm.tracks[tid].status == TrackStatus.DELETED
    print("  PASS test_track_manager_lifecycle")


def test_crypto_beacon():
    secret = "test-secret-key-12345"
    beacon = generate_beacon(
        "sentinel_01", secret, 100.0, 200.0, 50.0
    )
    assert "sentinel_01" in beacon

    valid, drone_id, payload = verify_beacon(beacon, secret)
    assert valid is True
    assert drone_id == "sentinel_01"
    assert payload is not None
    assert payload["x"] == 100.0

    # wrong secret → invalid
    valid2, _, _ = verify_beacon(beacon, "wrong-secret")
    assert valid2 is False
    print("  PASS test_crypto_beacon")


def test_friendly_registry():
    reg = FriendlyRegistry()
    reg.register(
        "sentinel_01",
        "S-001",
        DroneRole.SENTINEL,
        IffStatus.FRIENDLY_AEGIS,
        shared_secret="key-s1",
    )
    reg.register(
        "interceptor_01",
        "I-001",
        DroneRole.INTERCEPTOR,
        IffStatus.FRIENDLY_AEGIS,
        shared_secret="key-i1",
    )
    reg.register(
        "third_party_01",
        "T-001",
        DroneRole.THIRD_PARTY,
        IffStatus.FRIENDLY_REGISTERED,
        icao_address="ABC123",
    )

    assert reg.count() == 3
    record = reg.get("sentinel_01")
    assert record is not None
    assert record.iff_status == IffStatus.FRIENDLY_AEGIS

    found = reg.find_by_icao("ABC123")
    assert found is not None
    assert found.drone_id == "third_party_01"

    assert "sentinel_01" in reg.all_friendly_ids
    print("  PASS test_friendly_registry")


def test_iff_classifier():
    reg = FriendlyRegistry()
    reg.register(
        "sentinel_01",
        "S-001",
        DroneRole.SENTINEL,
        IffStatus.FRIENDLY_AEGIS,
        shared_secret="key-s1",
    )
    classifier = IffClassifier(reg)

    # ADS-B detection → NEUTRAL
    det = Detection3D(
        "adsb_01",
        time.time(),
        "aircraft",
        0.99,
        500,
        300,
        2000,
        metadata={"is_cooperative": True, "icao_address": "XYZ999"},
    )
    status = classifier.classify_detection(det)
    assert status == IffStatus.NEUTRAL

    # unknown detection
    det2 = Detection3D(
        "radar_01", time.time(), "unknown", 0.7, 600, 400, 80
    )
    status2 = classifier.classify_detection(det2)
    assert status2 == IffStatus.UNKNOWN

    print("  PASS test_iff_classifier")


def test_fusion_engine():
    tm = TrackManager(
        confirmation_count=3, dt=0.1, process_noise=0.5
    )
    engine = FusionEngine(track_manager=tm, dt=0.1)

    # feed detections over multiple cycles
    for cycle in range(10):
        dets = [
            Detection3D(
                "radar_01",
                time.time(),
                "drone",
                0.85,
                100.0 + cycle * 5,
                200.0 + cycle * 2,
                50.0,
            ),
        ]
        engine.process_cycle(dets)

    active = tm.get_active_tracks()
    assert len(active) >= 1
    track = active[0]
    assert track.status == TrackStatus.CONFIRMED
    assert track.observation_count >= 3
    assert "radar_01" in track.contributing_sensors

    print("  PASS test_fusion_engine")


if __name__ == "__main__":
    print("Aegis Phase 3 Fusion + IFF Tests")
    print("=" * 40)
    test_association_empty()
    test_association_all_new()
    test_track_manager_initiate()
    test_track_manager_lifecycle()
    test_crypto_beacon()
    test_friendly_registry()
    test_iff_classifier()
    test_fusion_engine()
    print("=" * 40)
    print("ALL PHASE 3 TESTS PASSED")
from aegis.fusion.engine import FusionEngine
from aegis.iff.registry import FriendlyRegistry
from aegis.iff.crypto_beacon import generate_beacon, verify_beacon
from aegis.iff.classifier import IffClassifier