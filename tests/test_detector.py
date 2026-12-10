"""Tests for the detector seam."""

import pytest

from aegis.perception.detector import (
    Detection2D,
    StubDetector,
    UltralyticsDetector,
    build_detector,
)


def test_a_detection_serialises_to_the_wire_shape():
    record = Detection2D(
        u_px=640.0, v_px=360.0, label="drone", confidence=0.8
    ).to_record(1000.0)

    assert record["u_px"] == pytest.approx(640.0)
    assert record["v_px"] == pytest.approx(360.0)
    assert record["label"] == "drone"
    assert record["timestamp_utc"] == pytest.approx(1000.0)


def test_the_stub_returns_what_it_was_given():
    detector = StubDetector(
        [Detection2D(u_px=10.0, v_px=20.0, label="drone")]
    )

    detections = detector.detect("ignored")

    assert len(detections) == 1
    assert detections[0].u_px == pytest.approx(10.0)
    assert detector.calls == 1


def test_the_stub_is_copied_not_shared():
    detector = StubDetector([Detection2D(u_px=1.0, v_px=2.0)])

    first = detector.detect("a")
    second = detector.detect("b")

    assert first is not second
    assert first[0] is second[0]


def test_an_empty_stub_detects_nothing():
    assert StubDetector().detect("image") == []


def test_ultralytics_is_imported_lazily():
    """Aegis must build and test without torch installed."""

    if _ultralytics_available():
        pytest.skip("ultralytics is installed here")

    with pytest.raises(ImportError, match="pip install ultralytics"):
        UltralyticsDetector()


def test_build_detector_by_name():
    assert isinstance(build_detector("stub"), StubDetector)

    with pytest.raises(ValueError, match="unknown detector"):
        build_detector("magic")


def _ultralytics_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("ultralytics") is not None
