"""Object detection, kept behind a seam.

Aegis does not depend on a model framework. A detector turns an image
into 2D boxes; the stereo camera adapter turns boxes into positions.
Swapping YOLO for something else changes this file, not the geometry.

`UltralyticsDetector` imports its dependency lazily, so the rest of Aegis
- and its test suite - builds without torch or ultralytics installed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Detection2D:
    """One detected object in pixels, centred."""

    u_px: float
    v_px: float
    label: str = "object"
    confidence: float = 0.0
    width_px: float = 0.0
    height_px: float = 0.0

    def to_record(self, timestamp_utc: float | None = None) -> dict:
        """The wire shape the stereo camera adapter reads."""

        return {
            "timestamp_utc": (
                time.time() if timestamp_utc is None else timestamp_utc
            ),
            "u_px": self.u_px,
            "v_px": self.v_px,
            "label": self.label,
            "confidence": self.confidence,
        }


class Detector(Protocol):
    """What Aegis needs from a detector. Nothing more."""

    name: str

    def detect(self, image: Any) -> list[Detection2D]:
        ...


class StubDetector:
    """Deterministic detections for tests and demos.

    A real detector's output depends on pixels; this one depends on what
    you told it, which is what makes downstream tests reproducible.
    """

    name = "stub"

    def __init__(self, detections: list[Detection2D] | None = None):
        self._detections = list(detections or [])
        self.calls = 0

    def detect(self, image: Any) -> list[Detection2D]:
        self.calls += 1

        return list(self._detections)


class UltralyticsDetector:
    """YOLO through ultralytics, imported only when used."""

    name = "ultralytics"

    def __init__(
        self,
        model_path: str = "yolo11n.pt",
        *,
        confidence: float = 0.35,
        device: str | None = None,
    ) -> None:
        try:
            from ultralytics import YOLO

        except ImportError as error:  # pragma: no cover - environment
            raise ImportError(
                "ultralytics is required for UltralyticsDetector: "
                "pip install ultralytics"
            ) from error

        self._model = YOLO(model_path)
        self._confidence = confidence
        self._device = device

    def detect(self, image: Any) -> list[Detection2D]:
        results = self._model.predict(
            image,
            conf=self._confidence,
            device=self._device,
            verbose=False,
        )

        detections: list[Detection2D] = []

        for result in results:
            names = getattr(result, "names", {}) or {}
            boxes = getattr(result, "boxes", None)

            if boxes is None:
                continue

            for box in boxes:
                x1, y1, x2, y2 = (
                    float(value) for value in box.xyxy[0].tolist()
                )
                class_id = int(box.cls[0].item())

                detections.append(
                    Detection2D(
                        u_px=0.5 * (x1 + x2),
                        v_px=0.5 * (y1 + y2),
                        label=str(names.get(class_id, class_id)),
                        confidence=float(box.conf[0].item()),
                        width_px=x2 - x1,
                        height_px=y2 - y1,
                    )
                )

        return detections


def build_detector(name: str, **kwargs) -> Detector:
    """Construct a detector by name, for configuration."""

    if name == "stub":
        return StubDetector(kwargs.get("detections"))

    if name in ("ultralytics", "yolo"):
        return UltralyticsDetector(
            kwargs.get("model", "yolo11n.pt"),
            confidence=float(kwargs.get("confidence", 0.35)),
        )

    raise ValueError(f"unknown detector {name!r}")
