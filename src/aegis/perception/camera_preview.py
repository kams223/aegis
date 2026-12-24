"""JPEG preview encoding for onboard camera frames."""

from __future__ import annotations

import io
from typing import Any, Iterable


def _field(detection: Any, name: str, default: Any = 0.0) -> Any:
    if isinstance(detection, dict):
        return detection.get(name, default)
    return getattr(detection, name, default)


def encode_jpeg(
    frame: Any,
    detections: Iterable[Any] = (),
    *,
    annotate: bool = True,
    quality: int = 80,
) -> bytes:
    """Encode a BGR frame as JPEG, optionally drawing detection boxes.

    Pillow is imported lazily so the rest of the perception stack keeps
    working without image preview support installed.
    """

    try:
        import numpy as np
        from PIL import Image, ImageDraw
    except ImportError as error:  # pragma: no cover - dependency guard
        raise RuntimeError(
            "camera previews require numpy and Pillow"
        ) from error

    image = getattr(frame, "image", frame)
    array = np.asarray(image)

    if array.ndim == 2:
        array = np.stack((array, array, array), axis=-1)
    if array.ndim != 3 or array.shape[2] not in (3, 4):
        raise ValueError("frame must be an HxWx3 or HxWx4 image")
    if array.shape[2] == 4:
        array = array[..., :3]
    if array.dtype != np.uint8:
        array = np.clip(array, 0, 255).astype(np.uint8)

    # OpenCV and the frame-source contract use BGR; Pillow expects RGB.
    rgb = np.ascontiguousarray(array[..., ::-1])
    preview = Image.fromarray(rgb)

    if annotate:
        draw = ImageDraw.Draw(preview)
        width, height = preview.size
        colour = (88, 166, 255)
        reticle = (63, 185, 80)

        # A fixed centre reticle makes the view useful even without a
        # detection; boxes are drawn over it for the current frame.
        draw.line(
            (width / 2 - 14, height / 2, width / 2 + 14, height / 2),
            fill=reticle,
            width=2,
        )
        draw.line(
            (width / 2, height / 2 - 14, width / 2, height / 2 + 14),
            fill=reticle,
            width=2,
        )

        for detection in detections:
            u = float(_field(detection, "u_px", 0.0))
            v = float(_field(detection, "v_px", 0.0))
            box_width = float(_field(detection, "width_px", 0.0))
            box_height = float(_field(detection, "height_px", 0.0))
            label = str(_field(detection, "label", "object"))
            confidence = float(_field(detection, "confidence", 0.0))

            if box_width > 0.0 and box_height > 0.0:
                left = u - box_width / 2.0
                top = v - box_height / 2.0
                right = u + box_width / 2.0
                bottom = v + box_height / 2.0
                draw.rectangle(
                    (left, top, right, bottom),
                    outline=colour,
                    width=2,
                )
                label_at = (left, max(0.0, top - 14.0))
            else:
                radius = 10.0
                draw.ellipse(
                    (
                        u - radius,
                        v - radius,
                        u + radius,
                        v + radius,
                    ),
                    outline=colour,
                    width=2,
                )
                label_at = (u - radius, max(0.0, v - radius - 14.0))

            draw.text(
                label_at,
                f"{label} {confidence:.2f}",
                fill=colour,
            )

    buffer = io.BytesIO()
    preview.save(buffer, format="JPEG", quality=int(quality))
    return buffer.getvalue()
