"""Truth-based synthetic camera for SITL and end-to-end verification.

This is deliberately not a sensor model and not a detector: it projects the
C2 cue's target position into the vehicle's forward optical frame using the
same pinhole and attitude convention as the real onboard pipeline.  It
exists only so the companion daemon's 50 Hz loop can be exercised in a
headless SITL run without a physical camera or YOLO model.
"""

from __future__ import annotations

import math
import random
import time
from typing import Any

from aegis.core.pinhole import (
    PinholeIntrinsics,
    enu_to_optical,
)
from aegis.core.types import DroneTelemetry
from aegis.perception.onboard_camera import PixelDetection


class SimulatedOnboardCamera:
    """A synthetic pixel source aimed at the current terminal cue target."""

    def __init__(
        self,
        intrinsics: PinholeIntrinsics,
        *,
        sigma_px: float = 0.0,
    ) -> None:
        self.intrinsics = intrinsics
        self.sigma_px = float(sigma_px)
        self.last_error: BaseException | None = None
        self._rng = random.Random(11)
        self._telemetry: DroneTelemetry | None = None
        self._target: tuple[float, float, float] | None = None

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_context(
        self,
        telemetry: DroneTelemetry,
        cue: Any,
    ) -> None:
        """Prime the next detection with the vehicle state and cue target."""

        self._telemetry = telemetry
        target = getattr(cue, "target_enu_pos", None)

        if (
            target is not None
            and isinstance(target, (tuple, list))
            and len(target) == 3
        ):
            self._target = (
                float(target[0]),
                float(target[1]),
                float(target[2]),
            )
        else:
            self._target = None

    def latest_detection(self) -> PixelDetection | None:
        telemetry = self._telemetry
        target = self._target

        if telemetry is None or target is None:
            return None

        dx = target[0] - telemetry.x
        dy = target[1] - telemetry.y
        dz = target[2] - telemetry.z
        length = math.sqrt(dx * dx + dy * dy + dz * dz)

        if length <= 1e-9:
            return None

        optical = enu_to_optical(
            (dx / length, dy / length, dz / length),
            roll_deg=telemetry.roll,
            pitch_deg=telemetry.pitch,
            heading_deg=telemetry.heading,
        )

        if optical[2] <= 1e-6:
            return None

        u_px = (
            self.intrinsics.fx * optical[0] / optical[2]
            + self.intrinsics.cx
        )
        v_px = (
            self.intrinsics.fy * optical[1] / optical[2]
            + self.intrinsics.cy
        )

        if self.sigma_px > 0.0:
            u_px += self._rng.gauss(0.0, self.sigma_px)
            v_px += self._rng.gauss(0.0, self.sigma_px)

        return PixelDetection(
            u_px=u_px,
            v_px=v_px,
            width_px=0.0,
            height_px=0.0,
            confidence=0.9,
            label="drone",
            timestamp_monotonic=time.monotonic(),
            timestamp_utc=time.time(),
        )


SimulatedOnboardCameraPipeline = SimulatedOnboardCamera

__all__ = (
    "SimulatedOnboardCamera",
    "SimulatedOnboardCameraPipeline",
)
