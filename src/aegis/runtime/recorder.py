"""Record a live session so it can be replayed offline.

The capture is NDJSON with a type discriminator. Detection lines use the
exact shape :class:`~aegis.sensors.replay.ReplayAdapter` reads, so a
recorded flight can drive the fusion layer again with no conversion step.
Event lines carry the decisions around those detections.

Two properties matter more than completeness:

* every line is flushed as it is written, so losing the aircraft does not
  cost the evidence leading up to it;
* a recording failure is logged and disables recording. It never stops a
  flight.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from aegis.core.types import Detection3D

logger = logging.getLogger(__name__)

DETECTION = "detection"
EVENT = "event"


@dataclass
class RecorderCounts:
    detections: int = 0
    events: int = 0
    dropped: int = 0


class SessionRecorder:
    """Append-only NDJSON recorder for one session."""

    def __init__(self, path: str | Path, *, flush: bool = True) -> None:
        self.path = Path(path)
        self.flush = flush
        self.counts = RecorderCounts()
        self.failed = False
        self._handle = None

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def open(self) -> SessionRecorder:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open(
            mode="w", encoding="utf-8"
        )

        return self

    def close(self) -> None:
        if self._handle is None:
            return

        try:
            self._handle.flush()
            self._handle.close()

        except OSError as error:  # noqa: BLE001
            logger.error("closing the recording failed: %s", error)

        finally:
            self._handle = None

    def __enter__(self) -> SessionRecorder:
        return self.open()

    def __exit__(self, *exception) -> bool:
        self.close()
        return False

    # ------------------------------------------------------------------
    # writing
    # ------------------------------------------------------------------

    def record_detection(
        self,
        detection: Detection3D,
        timestamp_utc: float | None = None,
    ) -> None:
        """Write one detection in the shape the replay adapter reads."""

        payload: dict = {
            "type": DETECTION,
            "timestamp_utc": float(
                detection.timestamp_utc
                if timestamp_utc is None
                else timestamp_utc
            ),
            "sensor_id": detection.sensor_id,
            "x": float(detection.x),
            "y": float(detection.y),
            "z": float(detection.z),
            "label": detection.label,
            "confidence": float(detection.confidence),
        }

        if detection.covariance_m2 is not None:
            payload["covariance_m2"] = [
                float(value) for value in detection.covariance_m2
            ]

        if detection.covariance_3x3 is not None:
            payload["covariance_3x3"] = [
                [float(value) for value in row]
                for row in detection.covariance_3x3
            ]

        if self._write(payload):
            self.counts.detections += 1

    def record_event(
        self,
        kind: str,
        now_utc: float | None = None,
        **fields,
    ) -> None:
        """Write one decision or state change."""

        payload: dict = {"type": EVENT, "kind": str(kind)}

        if now_utc is not None:
            payload["timestamp_utc"] = float(now_utc)

        payload.update(fields)

        if self._write(payload):
            self.counts.events += 1

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    def _write(self, payload: dict) -> bool:
        if self.failed:
            return False

        if self._handle is None:
            try:
                self.open()

            except OSError as error:
                self._fail(error)
                return False

        try:
            self._handle.write(
                json.dumps(payload, sort_keys=True) + "\n"
            )

            if self.flush:
                self._handle.flush()

            return True

        except (OSError, TypeError, ValueError) as error:
            self._fail(error)
            return False

    def _fail(self, error: Exception) -> None:
        self.failed = True
        self.counts.dropped += 1
        logger.error("session recording disabled: %s", error)
