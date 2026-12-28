"""Non-blocking onboard camera perception for Sentinel and Interceptor.

The pipeline deliberately separates frame capture and model inference from
the 50 Hz flight-control loop.  A background asyncio task reads frames and
runs the configured detector in a worker thread; the edge controller then
consumes the most recent pixel observation at its own cadence.  The module
does not import OpenCV or ultralytics until a real frame source/model is
actually used, so the rest of Aegis remains testable without those optional
dependencies.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from aegis.core.pinhole import (
    DEFAULT_ONBOARD_INTRINSICS,
    PinholeIntrinsics,
    image_point_to_camera_ray,
    optical_to_enu,
)
from aegis.core.types import DroneTelemetry
from aegis.runtime.triangulation import CameraBearing

logger = logging.getLogger(__name__)

# Common detector labels for small uncrewed aircraft.  Matching is
# case-insensitive and also accepts substrings such as "small drone".
DRONE_LABELS = frozenset(
    {
        "drone",
        "uav",
        "quadcopter",
        "multirotor",
        "aircraft",
        "airplane",
    }
)


@dataclass(frozen=True)
class PixelDetection:
    """One filtered camera detection with both time bases."""

    u_px: float
    v_px: float
    width_px: float
    height_px: float
    confidence: float
    label: str
    timestamp_monotonic: float
    timestamp_utc: float


class _MethodFrameSource:
    """Adapt an existing source object (``read``/``read_frame``/``get_frame``)."""

    def __init__(self, source: Any) -> None:
        self._source = source

        if callable(getattr(source, "read", None)):
            self._reader = source.read
        elif callable(getattr(source, "read_frame", None)):
            self._reader = source.read_frame
        elif callable(getattr(source, "get_frame", None)):
            self._reader = source.get_frame
        elif callable(source):
            self._reader = source
        else:
            raise TypeError(
                "frame source must be a callable or expose read(), "
                "read_frame() or get_frame()"
            )

    def read(self) -> Any:
        frame = self._reader()
        # Aegis Frame objects carry the image in ``image``; a raw
        # numpy array is returned unchanged.
        return getattr(frame, "image", frame)

    def close(self) -> None:
        for name in ("close", "release"):
            method = getattr(self._source, name, None)
            if callable(method):
                method()
                return


class _OpenCvFrameSource:
    """Lazily open an OpenCV VideoCapture (USB, RTSP or video file)."""

    def __init__(self, source: str | int) -> None:
        self._source = source
        self._capture: Any = None

    def read(self) -> Any:
        if self._capture is None:
            import cv2

            self._capture = cv2.VideoCapture(self._source)

        success, frame = self._capture.read()
        return frame if success else None

    def close(self) -> None:
        if self._capture is not None:
            self._capture.release()
            self._capture = None


def _resolve_frame_source(source: Any, frame_source: Any) -> Any:
    raw = frame_source if frame_source is not None else source

    if raw is None:
        return None

    if isinstance(raw, os.PathLike):
        raw = os.fspath(raw)

    if isinstance(raw, (str, int)) and not isinstance(raw, bool):
        if isinstance(raw, str) and raw.strip().isdigit():
            raw = int(raw.strip())
        return _OpenCvFrameSource(raw)

    if (
        callable(getattr(raw, "read", None))
        or callable(getattr(raw, "read_frame", None))
        or callable(getattr(raw, "get_frame", None))
        or callable(raw)
    ):
        return _MethodFrameSource(raw)

    raise TypeError(
        "frame source must be a callable, a source object, or an "
        "OpenCV source string/integer"
    )


class _StartHandle:
    """A scheduled camera task that is also safe to await.

    ``pipeline.start()`` schedules the background runner immediately.  A
    plain :class:`asyncio.Task` would make ``await pipeline.start()`` block
    until the camera stops, so the handle resolves immediately when awaited
    while delegating task operations (``cancel``, ``done``, ...) to the
    running task.
    """

    def __init__(self, task: asyncio.Task) -> None:
        self._task = task

    def __await__(self):
        async def _started() -> None:
            return None

        return _started().__await__()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._task, name)


class OnboardCameraPipeline:
    """Decouple camera capture + detection from the flight-control loop."""

    def __init__(
        self,
        detector: Any,
        source: Any = None,
        *,
        frame_source: Any = None,
        intrinsics: PinholeIntrinsics | None = None,
        sensor_id: str = "onboard_camera",
        min_confidence: float = 0.45,
        max_age_s: float = 0.3,
        camera_rate_hz: float = 20.0,
        mount_pitch_deg: float = 0.0,
        sigma_rad: float = 0.005,
        labels: Iterable[str] | None = None,
        roi_radius_px: float | None = None,
    ) -> None:
        if detector is None:
            raise ValueError("detector is required")
        if not 0.0 <= float(min_confidence) <= 1.0:
            raise ValueError("min_confidence must be between 0 and 1")
        if float(max_age_s) <= 0.0:
            raise ValueError("max_age_s must be positive")
        if float(camera_rate_hz) <= 0.0:
            raise ValueError("camera_rate_hz must be positive")
        if not -180.0 <= float(mount_pitch_deg) <= 180.0:
            raise ValueError(
                "mount_pitch_deg must be between -180 and 180"
            )
        if sigma_rad < 0.0:
            raise ValueError("sigma_rad must be nonnegative")
        if roi_radius_px is not None and float(roi_radius_px) <= 0.0:
            raise ValueError("roi_radius_px must be positive")

        self.detector = detector
        self._frame_source = _resolve_frame_source(source, frame_source)
        self.intrinsics = intrinsics or DEFAULT_ONBOARD_INTRINSICS
        self.sensor_id = sensor_id
        self.min_confidence = float(min_confidence)
        self.max_age_s = float(max_age_s)
        self.camera_rate_hz = float(camera_rate_hz)
        # Negative mount pitch points the camera below the airframe.
        self.mount_pitch_deg = float(mount_pitch_deg)
        self.sigma_rad = float(sigma_rad)
        self._labels = (
            frozenset(label.strip().lower() for label in labels)
            if labels is not None
            else None
        )
        self._roi_radius_px = (
            None if roi_radius_px is None else float(roi_radius_px)
        )

        self.latest: PixelDetection | None = None
        self.last_error: BaseException | None = None
        self._last_pixel: tuple[float, float] | None = None
        self._running = False
        self._task: asyncio.Task | None = None
        self._latest_frame: Any | None = None
        self._latest_detections: tuple[Any, ...] = ()
        self._frame_times: deque[float] = deque(maxlen=120)

    # ------------------------------------------------------------------
    # state / timing
    # ------------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def frame_source(self) -> Any:
        return self._frame_source

    @property
    def latest_frame(self) -> Any | None:
        """The most recent source image, ready for preview encoding."""

        return self._latest_frame

    @property
    def latest_detections(self) -> tuple[Any, ...]:
        """All raw detections from the most recent processed frame."""

        return self._latest_detections

    @property
    def fps(self) -> float:
        """Measured processing rate over the retained frame window."""

        times = self._frame_times
        if len(times) < 2:
            return 0.0
        span = times[-1] - times[0]
        if span <= 0.0:
            return 0.0
        return (len(times) - 1) / span

    @property
    def active(self) -> bool:
        """Whether the camera task is live or produced a recent frame."""

        if self._running:
            return True
        if not self._frame_times:
            return False
        return (time.monotonic() - self._frame_times[-1]) <= 1.0

    def detection_records(self) -> list[dict[str, Any]]:
        """Serialize current detections into the console wire shape."""

        records: list[dict[str, Any]] = []

        for detection in self._latest_detections:
            records.append(
                {
                    "label": str(
                        getattr(detection, "label", "object")
                    ),
                    "confidence": round(
                        float(getattr(detection, "confidence", 0.0)),
                        3,
                    ),
                    "u_px": round(
                        float(getattr(detection, "u_px", 0.0)), 2
                    ),
                    "v_px": round(
                        float(getattr(detection, "v_px", 0.0)), 2
                    ),
                    "width_px": round(
                        float(
                            getattr(detection, "width_px", 0.0)
                        ),
                        2,
                    ),
                    "height_px": round(
                        float(
                            getattr(detection, "height_px", 0.0)
                        ),
                        2,
                    ),
                }
            )

        return records

    def status(self) -> dict[str, Any]:
        """Return the snapshot camera status for the operator console."""

        return {
            "active": self.active,
            "fps": round(self.fps, 2),
            "last_error": (
                None
                if self.last_error is None
                else str(self.last_error)
            ),
            "detections": self.detection_records(),
        }

    @property
    def last_detection(self) -> PixelDetection | None:
        """Alias for the most recently stored detection."""

        return self.latest

    def latest_detection(
        self,
        max_age_s: float | None = None,
        *,
        now_monotonic: float | None = None,
    ) -> PixelDetection | None:
        """Return the latest detection if it is no older than the limit."""

        detection = self.latest

        if detection is None:
            return None

        limit = self.max_age_s if max_age_s is None else float(max_age_s)
        now = (
            time.monotonic()
            if now_monotonic is None
            else float(now_monotonic)
        )

        if now - detection.timestamp_monotonic > limit:
            return None

        return detection

    # ------------------------------------------------------------------
    # filtering + inference
    # ------------------------------------------------------------------

    def _is_relevant(self, detection: Any) -> bool:
        if float(detection.confidence) < self.min_confidence:
            return False

        label = str(getattr(detection, "label", "")).strip().lower()

        if self._labels is not None:
            return label in self._labels

        return (
            label in DRONE_LABELS
            or "drone" in label
            or "uav" in label
            or "quadcopter" in label
            or "multirotor" in label
        )

    def _select(self, detections: Iterable[Any]) -> Any | None:
        candidates = [
            detection
            for detection in detections
            if self._is_relevant(detection)
        ]

        if not candidates:
            return None

        if self._roi_radius_px is not None and self._last_pixel is not None:
            last_u, last_v = self._last_pixel
            near = [
                detection
                for detection in candidates
                if math.hypot(
                    float(detection.u_px) - last_u,
                    float(detection.v_px) - last_v,
                )
                <= self._roi_radius_px
            ]
            if near:
                candidates = near

        # Deterministic: highest confidence wins; ties keep detector order.
        return max(candidates, key=lambda item: float(item.confidence))

    def process_frame(
        self,
        frame: Any,
        *,
        timestamp_monotonic: float | None = None,
        timestamp_utc: float | None = None,
    ) -> PixelDetection | None:
        """Run the detector on one frame and store the selected detection.

        This method is synchronous and may block for the duration of the
        model call; use :meth:`step` or :meth:`start` from an event loop to
        keep inference off the control task.
        """

        if frame is None:
            return None

        now_monotonic = (
            time.monotonic()
            if timestamp_monotonic is None
            else float(timestamp_monotonic)
        )
        now_utc = (
            time.time() if timestamp_utc is None else float(timestamp_utc)
        )

        image = getattr(frame, "image", frame)
        self._latest_frame = image
        self._frame_times.append(now_monotonic)

        try:
            detections = tuple(self.detector.detect(image))
        except Exception:
            self._latest_detections = ()
            raise

        self._latest_detections = detections
        selected = self._select(detections)

        if selected is None:
            return None

        detection = PixelDetection(
            u_px=float(selected.u_px),
            v_px=float(selected.v_px),
            width_px=float(getattr(selected, "width_px", 0.0)),
            height_px=float(getattr(selected, "height_px", 0.0)),
            confidence=float(selected.confidence),
            label=str(selected.label),
            timestamp_monotonic=now_monotonic,
            timestamp_utc=now_utc,
        )

        if (
            self.latest is None
            or detection.timestamp_monotonic
            >= self.latest.timestamp_monotonic
        ):
            self.latest = detection
            self._last_pixel = (detection.u_px, detection.v_px)

        return detection

    def _read_image(self) -> Any:
        source = self._frame_source

        if source is None:
            return None

        if hasattr(source, "read"):
            return source.read()

        return source()

    async def step(self) -> PixelDetection | None:
        """Read and process one frame without blocking the event loop."""

        if self._frame_source is None:
            return None

        try:
            image = await asyncio.to_thread(self._read_image)
        except Exception as error:  # noqa: BLE001 - camera loss must not kill the loop
            self.last_error = error
            logger.exception("onboard camera frame read failed")
            return None

        self.last_error = None

        if image is None:
            return None

        try:
            return await asyncio.to_thread(self.process_frame, image)
        except Exception as error:  # noqa: BLE001 - inference failure must not kill the loop
            self.last_error = error
            logger.exception("onboard camera inference failed")
            return None

    async def poll(self) -> PixelDetection | None:
        """One-shot alias for :meth:`step`."""

        return await self.step()

    async def run_once(self) -> PixelDetection | None:
        """One-shot alias for :meth:`step`."""

        return await self.step()

    async def run(self) -> None:
        """Continuously capture and infer at the configured camera rate."""

        if self._frame_source is None:
            raise RuntimeError(
                "cannot run an OnboardCameraPipeline without a frame source"
            )

        period = 1.0 / self.camera_rate_hz
        self._running = True

        try:
            while self._running:
                started = time.monotonic()

                try:
                    await self.step()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - keep the runner alive
                    logger.exception("onboard camera loop iteration failed")

                elapsed = time.monotonic() - started
                await asyncio.sleep(max(0.0, period - elapsed))
        finally:
            self._running = False

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def start(self) -> _StartHandle:
        """Start the non-blocking camera loop in the current event loop."""

        if self._task is not None and not self._task.done():
            return _StartHandle(self._task)

        if self._frame_source is None:
            raise RuntimeError(
                "cannot start an OnboardCameraPipeline without a frame source"
            )

        self._running = True
        self._task = asyncio.create_task(
            self.run(), name=f"onboard-camera-{self.sensor_id}"
        )
        return _StartHandle(self._task)

    async def stop(self) -> None:
        """Stop the background loop and release the frame source."""

        self._running = False
        task = self._task
        self._task = None

        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - stopping must be safe
                logger.exception("onboard camera task failed while stopping")

        source = self._frame_source

        if source is not None:
            close = getattr(source, "close", None)
            if callable(close):
                try:
                    await asyncio.to_thread(close)
                except Exception:  # noqa: BLE001 - release is best effort
                    logger.exception("onboard camera source close failed")

    async def __aenter__(self) -> "OnboardCameraPipeline":
        self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.stop()

    # ------------------------------------------------------------------
    # geometry + Sentinel adapter
    # ------------------------------------------------------------------

    def to_enu_bearing(
        self,
        detection: PixelDetection,
        telemetry: DroneTelemetry,
        intrinsics: PinholeIntrinsics,
        sensor_id: str,
    ) -> CameraBearing:
        """Project a pixel detection through the vehicle attitude into ENU."""

        ray = image_point_to_camera_ray(
            detection.u_px, detection.v_px, intrinsics
        )
        direction = optical_to_enu(
            ray,
            roll_deg=telemetry.roll,
            # Flight-model pitch is nose-down positive; a negative gimbal
            # mount pitch points below the airframe.
            pitch_deg=telemetry.pitch - self.mount_pitch_deg,
            heading_deg=telemetry.heading,
        )

        return CameraBearing(
            sensor_id=sensor_id,
            origin=(telemetry.x, telemetry.y, telemetry.z),
            direction=direction,
            sigma_rad=self.sigma_rad,
            timestamp_utc=float(
                getattr(detection, "timestamp_utc", time.time())
            ),
        )

    def as_sentinel_observer(
        self, sensor_id: str | None = None
    ) -> Callable[[str, DroneTelemetry, Any], Any]:
        """Return the async observer expected by ``SentinelController``."""

        resolved_sensor_id = sensor_id or self.sensor_id

        async def observer(
            drone_id: str,
            telemetry: DroneTelemetry,
            track: Any,
        ) -> CameraBearing | None:
            detection = self.latest_detection()

            if detection is None:
                return None

            return self.to_enu_bearing(
                detection,
                telemetry,
                self.intrinsics,
                resolved_sensor_id,
            )

        return observer
