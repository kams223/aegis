"""Prepare public UAV/drone datasets for single-class YOLO training.

The tool accepts one or more source directories containing YOLO
``.txt`` labels, COCO detection JSON, or paired MP4 videos and MATLAB
``*_LABELS.mat`` files.  It keeps every drone box, maps all
UAV/quadcopter/multirotor classes (or positive video prefixes) to class
0, and writes an empty label file for images that contain no drone
(including bird-only images and non-dronelike videos) so those examples
remain hard negatives during training.

A deterministic audit and train/val/test split are written alongside the
normalized dataset.  The ``--synthetic-smoke`` mode builds a tiny source
dataset in a temporary directory and runs the same normalization path so
the complete toolchain can be tested without downloading large datasets.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import numpy as np

try:
    from PIL import Image
except ImportError as error:  # pragma: no cover - dependency guard
    raise SystemExit(
        "Pillow is required for dataset preparation: pip install Pillow"
    ) from error


IMAGE_SUFFIXES = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".bmp",
        ".webp",
        ".tif",
        ".tiff",
    }
)
DRONE_TOKEN_ALIASES = frozenset(
    {
        "drone",
        "drones",
        "uav",
        "uavs",
        "quadcopter",
        "quadcopters",
        "multirotor",
        "multirotors",
        "quadrotor",
        "quadrotors",
        "quadrocopter",
        "multicopter",
    }
)
BIRD_TOKEN_ALIASES = frozenset({"bird", "birds", "avian"})
DEFAULT_TRAIN_FRACTION = 0.7
DEFAULT_VAL_FRACTION = 0.2
DEFAULT_TEST_FRACTION = 0.1
DEFAULT_VIDEO_STRIDE = 10
DEFAULT_POSITIVE_VIDEO_PREFIXES = "V_DRONE,IR_DRONE"
TOLERANCE = 1e-6

_BOX_FIELD_NAMES = frozenset(
    {
        "bbox",
        "bboxes",
        "boundingbox",
        "boundingboxes",
        "box",
        "boxes",
        "roi",
        "rois",
        "rectangle",
        "rect",
        "rects",
        "position",
        "positions",
    }
)
_FRAME_FIELD_NAMES = frozenset(
    {
        "frame",
        "frames",
        "frameindex",
        "frameidx",
        "framenumber",
        "framenum",
        "startframe",
    }
)
_LABEL_DATA_FIELD_NAMES = frozenset(
    {"labeldata", "labels", "annotations", "groundtruth"}
)
_LABEL_NAME_FIELD_NAMES = frozenset(
    {
        "labelnames",
        "labelname",
        "names",
        "classnames",
        "classname",
        "classes",
    }
)
_VIDEO_METADATA_KEYS = frozenset(
    {
        "header",
        "version",
        "globals",
        "functionworkspace",
        "labelnames",
        "names",
        "classnames",
        "timestamps",
        "time",
        "datasource",
        "numlabels",
        "selectedlabels",
        "labeldefinitions",
        "filegtruth",
    }
)


@dataclass
class _ImageRecord:
    """One accepted source image and its normalized class-0 boxes."""

    key: str
    image_path: Path
    source: Path
    width: int
    height: int
    boxes: list[tuple[float, float, float, float]]
    bird_only: bool
    background: bool


def _normalised_label(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", str(value).casefold())
    return " ".join(text.split())


def is_drone_label(value: str) -> bool:
    """Return true for common UAV/quadcopter/multirotor class names."""

    normalized = _normalised_label(value)
    if not normalized:
        return False
    tokens = set(normalized.split())
    return bool(tokens & DRONE_TOKEN_ALIASES) or any(
        token in normalized for token in ("drone", "quadcopter", "multirotor")
    )


def is_bird_label(value: str) -> bool:
    """Return true for bird labels used by Drone-vs-Bird style datasets."""

    tokens = set(_normalised_label(value).split())
    return bool(tokens & BIRD_TOKEN_ALIASES) or "bird" in tokens


def _mapping_from_names(
    names: dict[int, str] | None,
    *,
    fallback_class: int | None,
    category_ids: set[int] | None = None,
    warnings_list: list[str] | None = None,
) -> tuple[dict[int, int], set[int]]:
    """Build source-class -> unified-class and bird-class mappings."""

    warnings_list = warnings_list if warnings_list is not None else []

    if names:
        drone_ids = {
            class_id
            for class_id, name in names.items()
            if is_drone_label(name)
        }
        bird_ids = {
            class_id
            for class_id, name in names.items()
            if is_bird_label(name)
        }

        if drone_ids:
            return {class_id: 0 for class_id in drone_ids}, bird_ids

        if (
            fallback_class is not None
            and (category_ids is None or fallback_class in category_ids)
            and fallback_class in names
        ):
            warnings_list.append(
                "no drone-like class name found; using "
                f"configured drone class {fallback_class} "
                f"({names[fallback_class]!r})"
            )
            return {fallback_class: 0}, bird_ids

        warnings_list.append(
            "no drone-like class name found in source classes; "
            "no source class is treated as a drone"
        )
        return {}, bird_ids

    if fallback_class is not None:
        return {fallback_class: 0}, set()

    warnings_list.append(
        "no class names found; pass --drone-class to identify the drone class"
    )
    return {}, set()


def _names_mapping(value: Any) -> dict[int, str] | None:
    if isinstance(value, list):
        return {index: str(name) for index, name in enumerate(value)}
    if isinstance(value, dict):
        result: dict[int, str] = {}
        for key, name in value.items():
            try:
                result[int(key)] = str(name)
            except (TypeError, ValueError):
                continue
        return result
    return None


def _fallback_yaml_names(text: str) -> dict[int, str] | None:
    """Parse the small ``names:`` subset of YOLO data.yaml without PyYAML."""

    lines = text.splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("names:"):
            continue

        inline = stripped.split(":", 1)[1].strip()
        if inline:
            try:
                parsed = ast.literal_eval(inline)
            except (ValueError, SyntaxError):
                parsed = None
            mapping = _names_mapping(parsed)
            if mapping:
                return mapping

            if inline.startswith("[") and inline.endswith("]"):
                names = [
                    item.strip().strip("'\"")
                    for item in inline[1:-1].split(",")
                    if item.strip()
                ]
                if names:
                    return {
                        index: name
                        for index, name in enumerate(names)
                    }

        result: dict[int, str] = {}
        for following in lines[index + 1 :]:
            candidate = following.strip()
            if not candidate or candidate.startswith("#"):
                continue
            if candidate.startswith("- "):
                result[len(result)] = candidate[2:].strip().strip("'\"")
                continue
            match = re.match(r"(\d+)\s*:\s*(.+?)\s*$", candidate)
            if match:
                result[int(match.group(1))] = (
                    match.group(2).strip().strip("'\"")
                )
                continue
            if following.startswith((" ", "\t")):
                continue
            break
        return result or None

    return None


def _read_yaml_names(path: Path) -> dict[int, str] | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None

    try:
        import yaml  # type: ignore[import-not-found]

        parsed = yaml.safe_load(text)
        if isinstance(parsed, dict):
            mapping = _names_mapping(parsed.get("names"))
            if mapping:
                return mapping
    except Exception:
        pass

    return _fallback_yaml_names(text)


def _read_yolo_class_names(source: Path) -> tuple[dict[int, str] | None, str | None]:
    """Find class names from a YOLO data.yaml or common text sidecar."""

    yaml_candidates = [
        source / "data.yaml",
        source / "dataset.yaml",
        source / "data.yml",
        source / "dataset.yml",
    ]
    yaml_candidates.extend(
        sorted(
            path
            for path in source.glob("*.y*ml")
            if path not in yaml_candidates
        )
    )

    for path in yaml_candidates:
        if path.is_file():
            names = _read_yaml_names(path)
            if names:
                return names, path.name

    for filename in ("classes.txt", "names.txt", "obj.names", "labels.txt"):
        path = source / filename
        if not path.is_file():
            continue
        try:
            lines = [
                line.strip()
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        except (OSError, UnicodeError):
            continue
        if lines:
            return {
                index: name for index, name in enumerate(lines)
            }, filename

    return None, None


def _coco_categories(data: dict[str, Any]) -> dict[int, str]:
    categories = data.get("categories")
    if not isinstance(categories, list):
        return {}
    result: dict[int, str] = {}
    for category in categories:
        if not isinstance(category, dict):
            continue
        try:
            result[int(category["id"])] = str(
                category.get("name", category["id"])
            )
        except (KeyError, TypeError, ValueError):
            continue
    return result


def _find_coco_json(source: Path) -> list[tuple[Path, dict[str, Any]]]:
    found: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(source.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        if all(key in data for key in ("images", "annotations", "categories")):
            found.append((path, data))
    return found


def _image_files(source: Path) -> list[Path]:
    return sorted(
        path
        for path in source.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    )


def _display_path(path: Path, source: Path) -> str:
    try:
        return path.relative_to(source).as_posix()
    except ValueError:
        return str(path)


def _read_image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        image.verify()

    with Image.open(path) as image:
        image.load()
        width, height = image.size

    if width <= 0 or height <= 0:
        raise ValueError("image has non-positive dimensions")

    return int(width), int(height)


def label_path_for_image(image: Path, source: Path) -> Path | None:
    """Find the YOLO label sidecar for an image under *source*."""

    return _label_path_for(image, source)


def _label_path_for(image: Path, source: Path) -> Path | None:
    relative = image.relative_to(source)
    parts = list(relative.parts)
    candidates: list[Path] = []

    for index in range(len(parts) - 1, -1, -1):
        if parts[index].lower() in {"images", "image"}:
            replaced = parts.copy()
            replaced[index] = "labels"
            candidate = source.joinpath(*replaced)
            candidates.append(candidate.with_suffix(".txt"))
            break

    candidates.extend(
        [
            source / "labels" / relative.with_suffix(".txt"),
            image.with_suffix(".txt"),
            image.parent / "labels" / (image.stem + ".txt"),
            source / "labels" / (image.stem + ".txt"),
        ]
    )

    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_file():
            return candidate
    return None


def _empty_audit(sources: Sequence[Path]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "source_datasets": [str(source) for source in sources],
        "source_metadata": [],
        "images_total": 0,
        "images_accepted": 0,
        "images_skipped": 0,
        "corrupt_images": [],
        "missing_images": [],
        "dimension_mismatches": [],
        "unlabeled_images": 0,
        "drone_boxes": 0,
        "dropped_non_drone_boxes": 0,
        "dropped_bird_boxes": 0,
        "out_of_bounds_boxes": 0,
        "invalid_label_rows": 0,
        "crowd_annotations": 0,
        "negative_images": 0,
        "bird_only_negatives": 0,
        "background_negatives": 0,
        "videos_total": 0,
        "videos_selected": 0,
        "videos_processed": 0,
        "videos_skipped": 0,
        "video_frames_read": 0,
        "video_frames_sampled": 0,
        "video_positive_frames": 0,
        "video_negative_frames": 0,
        "corrupt_videos": [],
        "missing_label_files": [],
        "invalid_label_files": [],
        "video_source_metadata": [],
        "small_object_distribution": {
            "lt_24": 0,
            "24_to_64": 0,
            "gt_64": 0,
        },
        "splits": {},
        "warnings": [],
    }


def _record_box(
    audit: dict[str, Any],
    box: tuple[float, float, float, float],
    width: int,
    height: int,
) -> None:
    _, _, normalized_width, normalized_height = box
    size_px = max(
        normalized_width * width,
        normalized_height * height,
    )
    if size_px < 24.0:
        audit["small_object_distribution"]["lt_24"] += 1
    elif size_px <= 64.0:
        audit["small_object_distribution"]["24_to_64"] += 1
    else:
        audit["small_object_distribution"]["gt_64"] += 1


def _parse_yolo_box(
    parts: Sequence[str],
) -> tuple[tuple[float, float, float, float] | None, str | None]:
    if len(parts) < 5:
        return None, "invalid"

    try:
        x_center, y_center, width, height = (
            float(value) for value in parts[1:5]
        )
    except (TypeError, ValueError):
        return None, "invalid"

    values = (x_center, y_center, width, height)
    if not all(math.isfinite(value) for value in values):
        return None, "invalid"
    if width <= 0.0 or height <= 0.0:
        return None, "invalid"

    if (
        x_center - width / 2.0 < -TOLERANCE
        or y_center - height / 2.0 < -TOLERANCE
        or x_center + width / 2.0 > 1.0 + TOLERANCE
        or y_center + height / 2.0 > 1.0 + TOLERANCE
    ):
        return None, "out_of_bounds"

    x1 = max(0.0, x_center - width / 2.0)
    y1 = max(0.0, y_center - height / 2.0)
    x2 = min(1.0, x_center + width / 2.0)
    y2 = min(1.0, y_center + height / 2.0)

    normalized_width = x2 - x1
    normalized_height = y2 - y1
    if normalized_width <= 0.0 or normalized_height <= 0.0:
        return None, "invalid"

    return (
        (
            (x1 + x2) / 2.0,
            (y1 + y2) / 2.0,
            normalized_width,
            normalized_height,
        ),
        None,
    )


def _parse_coco_box(
    bbox: Any,
    width: int,
    height: int,
) -> tuple[tuple[float, float, float, float] | None, str | None]:
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None, "invalid"

    try:
        x, y, box_width, box_height = (
            float(value) for value in bbox
        )
    except (TypeError, ValueError):
        return None, "invalid"

    if not all(
        math.isfinite(value)
        for value in (x, y, box_width, box_height)
    ):
        return None, "invalid"
    if box_width <= 0.0 or box_height <= 0.0:
        return None, "invalid"

    if (
        x < -TOLERANCE
        or y < -TOLERANCE
        or x + box_width > width + TOLERANCE
        or y + box_height > height + TOLERANCE
    ):
        return None, "out_of_bounds"

    x1 = max(0.0, x)
    y1 = max(0.0, y)
    x2 = min(float(width), x + box_width)
    y2 = min(float(height), y + box_height)

    if x2 <= x1 or y2 <= y1:
        return None, "invalid"

    return (
        (
            (x1 + x2) / 2.0 / width,
            (y1 + y2) / 2.0 / height,
            (x2 - x1) / width,
            (y2 - y1) / height,
        ),
        None,
    )


class MatLabelError(ValueError):
    """Raised when a MATLAB label file has no usable bounding boxes."""


def _norm_field_name(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name).casefold())


def _field_value(record: Any, name: str) -> Any:
    if isinstance(record, dict):
        return record.get(name)
    try:
        return record[name]
    except (IndexError, KeyError, TypeError, ValueError):
        return getattr(record, name, None)


def _find_field(
    fields: Sequence[str] | None,
    candidates: frozenset[str],
) -> str | None:
    for field in fields or ():
        if _norm_field_name(field) in candidates:
            return field
    return None


def _decode_string(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    if isinstance(value, np.str_):
        return str(value)
    if isinstance(value, np.ndarray):
        if value.size == 0:
            return ""
        if value.dtype.kind in "US":
            return "".join(
                str(item) for item in value.reshape(-1)
            )
        if value.dtype.kind == "O":
            return "".join(
                _decode_string(item) for item in value.reshape(-1)
            )
        return ""
    if isinstance(value, (list, tuple)):
        return "".join(_decode_string(item) for item in value)
    return ""


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, bytes, np.str_)):
        decoded = _decode_string(value)
        return [decoded] if decoded else []
    if isinstance(value, np.ndarray):
        if value.dtype.names is not None:
            return []
        if value.size == 0:
            return []
        if value.dtype.kind in "US":
            items = [
                _decode_string(item)
                for item in value.reshape(-1)
            ]
            if (
                value.dtype.kind == "U"
                and value.dtype.itemsize <= 4
                and len(items) > 1
                and all(len(item) == 1 for item in items)
            ):
                return ["".join(items)]
            return [item for item in items if item]
        if value.dtype.kind == "O":
            result: list[str] = []
            for item in value.reshape(-1):
                result.extend(_string_list(item))
            return result
        return []
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            result.extend(_string_list(item))
        return result
    return []


def _bbox_from_row(row: Any) -> tuple[float, float, float, float] | None:
    try:
        values = np.asarray(row, dtype=float).reshape(-1)
    except (TypeError, ValueError):
        return None
    if values.size != 4:
        return None
    if not np.all(np.isfinite(values)):
        return None
    x, y, width, height = (float(value) for value in values)
    if width <= 0.0 or height <= 0.0:
        return None
    return x, y, width, height


def _scalar_number(value: Any) -> float | None:
    try:
        values = np.asarray(value, dtype=float).reshape(-1)
    except (TypeError, ValueError):
        return None
    if values.size != 1:
        return None
    number = float(values[0])
    return number if math.isfinite(number) else None


def _frame_boxes_from_value(value: Any) -> list[tuple[float, float, float, float]]:
    """Extract pixel boxes for one frame from a nested MATLAB value."""

    if value is None:
        return []
    if isinstance(value, (str, bytes, np.str_)):
        return []

    if isinstance(value, np.ndarray):
        if value.dtype.names is not None:
            return _boxes_from_struct_record(value)
        if value.dtype.kind in "iuf":
            array = np.squeeze(value)
            if array.size == 0:
                return []
            while array.ndim > 2 and 1 in array.shape:
                array = np.squeeze(array)
            if array.ndim == 0:
                return []
            if array.ndim == 1:
                if array.size == 4:
                    box = _bbox_from_row(array)
                    return [box] if box is not None else []
                if array.size > 4 and array.size % 4 == 0:
                    array = array.reshape(-1, 4)
                else:
                    return []
            if array.ndim != 2:
                return []
            if array.shape[1] == 4:
                rows = array
            elif array.shape[0] == 4:
                rows = array.T
            else:
                return []
            boxes: list[tuple[float, float, float, float]] = []
            for row in rows:
                box = _bbox_from_row(row)
                if box is not None:
                    boxes.append(box)
            return boxes
        if value.dtype.kind == "O":
            if value.size == 0:
                return []
            boxes: list[tuple[float, float, float, float]] = []
            for item in value.reshape(-1):
                boxes.extend(_frame_boxes_from_value(item))
            return boxes
        if value.dtype.kind in "US":
            return []
        return []

    if isinstance(value, (list, tuple)):
        try:
            array = np.asarray(value)
            if array.dtype.kind in "iuf" and array.size in (0, 4):
                return _frame_boxes_from_value(array)
        except (TypeError, ValueError):
            pass
        boxes: list[tuple[float, float, float, float]] = []
        for item in value:
            boxes.extend(_frame_boxes_from_value(item))
        return boxes

    if isinstance(value, dict):
        return _boxes_from_struct_record(value)

    return []


def _coord_group_fields(
    fields: Sequence[str],
) -> list[tuple[str, str, str, str, str]]:
    normalized = {
        _norm_field_name(field): field for field in fields
    }
    groups = [
        ("x", "y", "w", "h", "xywh"),
        ("left", "top", "width", "height", "xywh"),
        ("xmin", "ymin", "xmax", "ymax", "xyxy"),
        ("left", "top", "right", "bottom", "xyxy"),
    ]
    matches: list[tuple[str, str, str, str, str]] = []
    for first, second, third, fourth, kind in groups:
        if all(name in normalized for name in (first, second, third, fourth)):
            matches.append(
                (
                    normalized[first],
                    normalized[second],
                    normalized[third],
                    normalized[fourth],
                    kind,
                )
            )
    return matches


def _boxes_from_struct_record(
    record: Any,
) -> list[tuple[float, float, float, float]]:
    fields: Sequence[str] | None
    if isinstance(record, dict):
        fields = tuple(record.keys())
    else:
        fields = getattr(getattr(record, "dtype", None), "names", None)
    if not fields:
        return []

    boxes: list[tuple[float, float, float, float]] = []

    for first, second, third, fourth, kind in _coord_group_fields(
        fields
    ):
        values = [
            _scalar_number(
                _field_value(record, name)
            )
            for name in (first, second, third, fourth)
        ]
        if any(value is None for value in values):
            continue
        a, b, c, d = (
            float(value) for value in values if value is not None
        )
        if kind == "xywh":
            box = (a, b, c, d)
        else:
            box = (a, b, c - a, d - b)
        if box[2] > 0.0 and box[3] > 0.0:
            boxes.append(box)

    for field in fields:
        if _norm_field_name(field) not in _BOX_FIELD_NAMES:
            continue
        boxes.extend(
            _frame_boxes_from_value(
                _field_value(record, field)
            )
        )

    return boxes


def _label_names_from_record(
    record: Any,
    fields: Sequence[str] | None,
) -> list[str]:
    field = _find_field(fields, _LABEL_NAME_FIELD_NAMES)
    if field is None:
        return []
    return _string_list(_field_value(record, field))


def _frames_from_numeric(
    value: Any,
) -> list[list[tuple[float, float, float, float]]] | None:
    if not isinstance(value, np.ndarray):
        return None
    if value.dtype.kind not in "iuf":
        return None

    array = value
    if array.size == 0:
        if array.ndim >= 2 and (
            array.shape[-1] == 4 or array.shape[-2] == 4
        ):
            return []
        return None
    while array.ndim > 2 and 1 in array.shape:
        array = np.squeeze(array)
    if array.ndim == 1:
        if array.size == 4:
            box = _bbox_from_row(array)
            return [[box] if box is not None else []]
        return None
    if array.ndim != 2:
        return None
    if array.shape[1] == 4:
        rows = array
    elif array.shape[0] == 4:
        rows = array.T
    else:
        return None

    frames: list[list[tuple[float, float, float, float]]] = []
    for row in rows:
        box = _bbox_from_row(row)
        frames.append([box] if box is not None else [])
    return frames


def _frame_index(value: Any) -> int | None:
    number = _scalar_number(value)
    if number is None or number < 0.0 or not number.is_integer():
        return None
    return int(number)


def _frames_from_struct(
    value: np.ndarray,
    frame_count: int | None = None,
) -> list[list[tuple[float, float, float, float]]] | None:
    fields = value.dtype.names or ()
    if not fields:
        return None
    records = list(value.reshape(-1))

    label_data_field = _find_field(
        fields, _LABEL_DATA_FIELD_NAMES
    )
    if label_data_field is not None:
        if len(records) == 1:
            record = records[0]
            parsed = _frames_from_label_data(
                _field_value(record, label_data_field),
                _label_names_from_record(record, fields),
                frame_count=frame_count,
            )
            if parsed is not None:
                return parsed
        elif records:
            combined: list[
                list[tuple[float, float, float, float]]
            ] = []
            complete = True
            for record in records:
                parsed = _frames_from_label_data(
                    _field_value(record, label_data_field),
                    _label_names_from_record(record, fields),
                    frame_count=frame_count,
                )
                if parsed is None:
                    complete = False
                    break
                combined.extend(parsed)
            if complete:
                return combined

    box_fields = [
        field
        for field in fields
        if _norm_field_name(field) in _BOX_FIELD_NAMES
    ]
    coordinate_fields = _coord_group_fields(fields)

    if box_fields or coordinate_fields:
        frame_field = _find_field(fields, _FRAME_FIELD_NAMES)
        if frame_field is not None and len(records) > 1:
            grouped: dict[int, list[tuple[float, float, float, float]]] = {}
            indices: list[int] = []
            for record in records:
                index = _frame_index(
                    _field_value(record, frame_field)
                )
                if index is None:
                    grouped = {}
                    break
                indices.append(index)
                grouped.setdefault(index, []).extend(
                    _boxes_from_struct_record(record)
                )
            if grouped:
                if indices and min(indices) >= 1:
                    grouped = {
                        index - 1: boxes
                        for index, boxes in grouped.items()
                    }
                maximum = max(grouped) if grouped else -1
                return [
                    grouped.get(index, [])
                    for index in range(maximum + 1)
                ]

        return [
            _boxes_from_struct_record(record)
            for record in records
        ]

    if len(records) == 1:
        for field in fields:
            parsed = _frames_from_value(
                _field_value(records[0], field),
                frame_count=frame_count,
            )
            if parsed is not None:
                return parsed

    return None


def _frames_from_cell(
    value: np.ndarray,
    label_names: Sequence[str] | None = None,
    frame_count: int | None = None,
) -> list[list[tuple[float, float, float, float]]] | None:
    if value.dtype.kind != "O":
        return None
    if value.ndim == 0:
        return _frames_from_value(
            value.item(), frame_count=frame_count
        )
    while value.ndim > 2:
        value = value.reshape(value.shape[0], -1)

    if value.ndim == 1:
        matrix = value.reshape(-1, 1)
    else:
        matrix = value

    rows, columns = matrix.shape
    names = list(label_names or [])
    if names and len(names) == rows and len(names) != columns:
        matrix = matrix.T
        rows, columns = matrix.shape

    names_are_columns = bool(names and len(names) == columns)
    if (
        not names_are_columns
        and frame_count is not None
        and frame_count > 1
        and columns == frame_count
        and rows != frame_count
    ):
        matrix = matrix.T
        rows, columns = matrix.shape
    elif (
        not names
        and rows == 1
        and columns > 1
        and (frame_count is None or frame_count == columns)
    ):
        matrix = matrix.T
        rows, columns = matrix.shape

    selected_columns = list(range(columns))
    if names and len(names) == columns:
        drone_columns = [
            index
            for index, name in enumerate(names)
            if is_drone_label(name)
        ]
        if drone_columns:
            selected_columns = drone_columns

    frames: list[list[tuple[float, float, float, float]]] = []
    for row_index in range(rows):
        boxes: list[tuple[float, float, float, float]] = []
        for column_index in selected_columns:
            boxes.extend(
                _frame_boxes_from_value(
                    matrix[row_index, column_index]
                )
            )
        frames.append(boxes)
    return frames


def _frames_from_label_data(
    value: Any,
    label_names: Sequence[str] | None = None,
    frame_count: int | None = None,
) -> list[list[tuple[float, float, float, float]]] | None:
    names = list(label_names or [])
    if isinstance(value, np.ndarray):
        if value.dtype.names is not None:
            return _frames_from_struct(
                value, frame_count=frame_count
            )
        if value.dtype.kind in "iuf":
            array = value
            if array.ndim == 2 and names:
                classes = len(names)
                offset: int | None = None
                if array.shape[1] == 4 * classes:
                    offset = 0
                elif array.shape[1] == 1 + 4 * classes:
                    offset = 1
                if offset is not None:
                    selected = [
                        index
                        for index, name in enumerate(names)
                        if is_drone_label(name)
                    ] or list(range(classes))
                    frames: list[
                        list[tuple[float, float, float, float]]
                    ] = []
                    for row in array:
                        boxes = []
                        for class_index in selected:
                            start = offset + class_index * 4
                            box = _bbox_from_row(
                                row[start : start + 4]
                            )
                            if box is not None:
                                boxes.append(box)
                        frames.append(boxes)
                    return frames
            return _frames_from_numeric(array)
        if value.dtype.kind == "O":
            return _frames_from_cell(
                value, names, frame_count=frame_count
            )
        return None
    if isinstance(value, dict):
        return _frames_from_struct_dict(
            value, frame_count=frame_count
        )
    if isinstance(value, (list, tuple)):
        return _frames_from_cell(
            np.asarray(value, dtype=object),
            names,
            frame_count=frame_count,
        )
    return None


def _frames_from_struct_dict(
    value: dict[str, Any],
    frame_count: int | None = None,
) -> list[list[tuple[float, float, float, float]]] | None:
    fields = tuple(value.keys())
    label_data_field = _find_field(
        fields, _LABEL_DATA_FIELD_NAMES
    )
    if label_data_field is not None:
        return _frames_from_label_data(
            value[label_data_field],
            _label_names_from_record(value, fields),
            frame_count=frame_count,
        )

    box_fields = [
        field
        for field in fields
        if _norm_field_name(field) in _BOX_FIELD_NAMES
    ]
    if box_fields:
        boxes: list[tuple[float, float, float, float]] = []
        for field in box_fields:
            boxes.extend(_frame_boxes_from_value(value[field]))
        return [boxes]

    for field in fields:
        parsed = _frames_from_value(
            value[field], frame_count=frame_count
        )
        if parsed is not None:
            return parsed
    return None


def _frames_from_value(
    value: Any,
    frame_count: int | None = None,
) -> list[list[tuple[float, float, float, float]]] | None:
    if isinstance(value, np.ndarray):
        if value.dtype.names is not None:
            return _frames_from_struct(
                value, frame_count=frame_count
            )
        if value.dtype.kind in "iuf":
            return _frames_from_numeric(value)
        if value.dtype.kind == "O":
            return _frames_from_cell(
                value, frame_count=frame_count
            )
        if value.dtype.kind in "US":
            return None
        return None
    if isinstance(value, dict):
        return _frames_from_struct_dict(
            value, frame_count=frame_count
        )
    if isinstance(value, (list, tuple)):
        return _frames_from_cell(
            np.asarray(value, dtype=object),
            frame_count=frame_count,
        )
    return None


def _frames_from_mat_document(
    document: dict[str, Any],
    frame_count: int | None = None,
) -> list[list[tuple[float, float, float, float]]] | None:
    candidates: list[
        tuple[
            int,
            int,
            str,
            list[list[tuple[float, float, float, float]]],
        ]
    ] = []

    for key, value in sorted(document.items()):
        if str(key).startswith("__"):
            continue
        normalized = _norm_field_name(key)
        if normalized in _VIDEO_METADATA_KEYS:
            continue
        frames = _frames_from_value(
            value, frame_count=frame_count
        )
        if frames is None:
            continue
        box_count = sum(len(frame) for frame in frames)
        hint = 0
        if normalized in {
            "bboxes",
            "bbox",
            "boxes",
            "box",
            "labels",
            "labeldata",
            "groundtruth",
            "gt",
            "annotations",
        }:
            hint = 2
        elif any(
            token in normalized
            for token in ("box", "label", "annotation")
        ):
            hint = 1
        candidates.append((box_count, hint, str(key), frames))

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: (item[0], item[1], item[2])
    )
    return candidates[-1][3]


def _looks_like_mcos(document: dict[str, Any]) -> bool:
    if "__function_workspace__" in document:
        return True
    for value in document.values():
        if not isinstance(value, np.ndarray):
            continue
        names = value.dtype.names or ()
        if {"s0", "s1", "s2", "arr"} <= set(names):
            return True
    return False


def _frames_from_mcos_decoder(
    path: Path,
) -> list[list[tuple[float, float, float, float]]]:
    try:
        from mcos_decoder import load_groundtruth
    except ImportError as error:
        raise MatLabelError(
            "this MAT file uses a MATLAB MCOS groundTruth object that "
            "scipy.io.loadmat cannot decode; install mcos-decoder or "
            "export the labels with MATLAB"
        ) from error

    try:
        per_frame = load_groundtruth(str(path))
    except Exception as error:
        raise MatLabelError(
            f"mcos-decoder could not read {path.name}: {error}"
        ) from error

    frames: list[list[tuple[float, float, float, float]]] = []
    for item in per_frame:
        if item is None:
            frames.append([])
            continue
        frames.append(_frame_boxes_from_value(item))
    return frames


def load_mat_frame_boxes(
    path: Path,
    *,
    frame_count: int | None = None,
) -> list[list[tuple[float, float, float, float]]]:
    """Load per-frame pixel ``[x, y, w, h]`` boxes from a MATLAB file.

    The loader inspects the loaded variable names dynamically rather than
    depending on a single dataset-specific key.  Supported shapes include
    per-frame numeric ``[N, 4]`` arrays, MATLAB cell arrays, bounding-box
    structs, and a ``groundTruth``-style struct with ``LabelData`` and
    optional ``LabelNames``.
    """

    path = Path(path)
    try:
        from scipy.io import loadmat
    except ImportError as error:
        raise MatLabelError(
            "scipy is required for MATLAB label ingestion: "
            "pip install scipy"
        ) from error

    try:
        document = loadmat(str(path))
    except (OSError, ValueError) as error:
        raise MatLabelError(
            f"could not read MATLAB labels {path}: {error}"
        ) from error

    if not isinstance(document, dict):
        raise MatLabelError(
            f"MATLAB label file did not load as a mapping: {path}"
        )

    frames = _frames_from_mat_document(
        document, frame_count=frame_count
    )
    if frames is not None:
        return frames

    if _looks_like_mcos(document):
        return _frames_from_mcos_decoder(path)

    raise MatLabelError(
        f"no supported bounding-box array found in {path}; "
        "expected per-frame [N,4] boxes, a cell array, or a "
        "groundTruth/bounding-box struct"
    )


def _collect_yolo(
    source: Path,
    *,
    source_index: int,
    drone_class: int,
    audit: dict[str, Any],
) -> list[_ImageRecord]:
    names, names_source = _read_yolo_class_names(source)
    mapping, bird_ids = _mapping_from_names(
        names,
        fallback_class=drone_class,
        warnings_list=audit["warnings"],
    )
    audit["source_metadata"].append(
        {
            "path": str(source),
            "annotation_format": "yolo",
            "class_names": (
                {str(key): value for key, value in names.items()}
                if names
                else None
            ),
            "class_names_source": names_source,
            "drone_class_ids": sorted(mapping),
            "bird_class_ids": sorted(bird_ids),
        }
    )

    records: list[_ImageRecord] = []
    images = _image_files(source)

    if not images:
        audit["warnings"].append(
            f"no images found in YOLO source {source}"
        )

    for image_path in images:
        audit["images_total"] += 1

        try:
            width, height = _read_image_size(image_path)
        except (OSError, ValueError, Image.UnidentifiedImageError):
            audit["images_skipped"] += 1
            audit["corrupt_images"].append(
                _display_path(image_path, source)
            )
            continue

        label_path = _label_path_for(image_path, source)
        seen_drone = False
        seen_bird = False
        seen_other = False
        boxes: list[tuple[float, float, float, float]] = []

        if label_path is None:
            audit["unlabeled_images"] += 1
        else:
            try:
                rows = label_path.read_text(
                    encoding="utf-8"
                ).splitlines()
            except (OSError, UnicodeError):
                rows = []
                audit["invalid_label_rows"] += 1

            for row in rows:
                parts = row.split()
                if not parts:
                    continue

                try:
                    class_id = int(float(parts[0]))
                except (TypeError, ValueError):
                    audit["invalid_label_rows"] += 1
                    continue

                if class_id in mapping:
                    seen_drone = True
                    box, error = _parse_yolo_box(parts)
                    if error == "out_of_bounds":
                        audit["out_of_bounds_boxes"] += 1
                        continue
                    if error or box is None:
                        audit["invalid_label_rows"] += 1
                        continue
                    boxes.append(box)
                    audit["drone_boxes"] += 1
                    _record_box(audit, box, width, height)
                elif class_id in bird_ids:
                    seen_bird = True
                    audit["dropped_bird_boxes"] += 1
                    audit["dropped_non_drone_boxes"] += 1
                else:
                    seen_other = True
                    audit["dropped_non_drone_boxes"] += 1

        bird_only = seen_bird and not seen_drone and not seen_other
        background = not seen_bird and not seen_drone and not seen_other

        if not boxes:
            audit["negative_images"] += 1
            if bird_only:
                audit["bird_only_negatives"] += 1
            if background:
                audit["background_negatives"] += 1

        records.append(
            _ImageRecord(
                key=(
                    f"{source_index}:"
                    f"{_display_path(image_path, source)}"
                ),
                image_path=image_path,
                source=source,
                width=width,
                height=height,
                boxes=boxes,
                bird_only=bird_only,
                background=background,
            )
        )
        audit["images_accepted"] += 1

    return records


def _resolve_coco_image(
    source: Path,
    annotation_path: Path,
    file_name: str,
) -> Path | None:
    relative = Path(str(file_name).replace("\\", "/"))
    candidates = [
        source / relative,
        source / "images" / relative,
        annotation_path.parent / relative,
        source / "images" / relative.name,
        source / relative.name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _collect_coco(
    source: Path,
    annotation_path: Path,
    data: dict[str, Any],
    *,
    source_index: int,
    drone_class: int,
    audit: dict[str, Any],
) -> list[_ImageRecord]:
    categories = _coco_categories(data)
    mapping, bird_ids = _mapping_from_names(
        categories,
        fallback_class=drone_class,
        category_ids=set(categories),
        warnings_list=audit["warnings"],
    )
    audit["source_metadata"].append(
        {
            "path": str(source),
            "annotation_format": "coco",
            "annotation_file": str(annotation_path),
            "class_names": {
                str(key): value for key, value in categories.items()
            },
            "drone_class_ids": sorted(mapping),
            "bird_class_ids": sorted(bird_ids),
        }
    )

    annotations_by_image: dict[Any, list[dict[str, Any]]] = {}
    annotations = data.get("annotations")
    if isinstance(annotations, list):
        for annotation in annotations:
            if not isinstance(annotation, dict):
                continue
            annotations_by_image.setdefault(
                annotation.get("image_id"), []
            ).append(annotation)

    records: list[_ImageRecord] = []
    images = data.get("images")
    if not isinstance(images, list) or not images:
        audit["warnings"].append(
            f"no images listed in COCO annotation {annotation_path}"
        )
        return records

    for image_info in images:
        if not isinstance(image_info, dict):
            continue
        audit["images_total"] += 1
        file_name = str(image_info.get("file_name", ""))
        image_path = _resolve_coco_image(
            source, annotation_path, file_name
        )
        if image_path is None:
            audit["images_skipped"] += 1
            audit["missing_images"].append(file_name)
            continue

        try:
            width, height = _read_image_size(image_path)
        except (OSError, ValueError, Image.UnidentifiedImageError):
            audit["images_skipped"] += 1
            audit["corrupt_images"].append(
                _display_path(image_path, source)
            )
            continue

        try:
            declared_width = int(image_info.get("width", width))
            declared_height = int(image_info.get("height", height))
        except (TypeError, ValueError):
            declared_width, declared_height = width, height

        if (declared_width, declared_height) != (width, height):
            audit["dimension_mismatches"].append(
                {
                    "image": _display_path(image_path, source),
                    "declared": [declared_width, declared_height],
                    "actual": [width, height],
                }
            )

        seen_drone = False
        seen_bird = False
        seen_other = False
        boxes: list[tuple[float, float, float, float]] = []

        for annotation in annotations_by_image.get(
            image_info.get("id"), []
        ):
            if annotation.get("iscrowd"):
                audit["crowd_annotations"] += 1
                continue

            try:
                category_id = int(annotation["category_id"])
            except (KeyError, TypeError, ValueError):
                audit["invalid_label_rows"] += 1
                continue

            if category_id in mapping:
                seen_drone = True
                box, error = _parse_coco_box(
                    annotation.get("bbox"), width, height
                )
                if error == "out_of_bounds":
                    audit["out_of_bounds_boxes"] += 1
                    continue
                if error or box is None:
                    audit["invalid_label_rows"] += 1
                    continue
                boxes.append(box)
                audit["drone_boxes"] += 1
                _record_box(audit, box, width, height)
            elif category_id in bird_ids:
                seen_bird = True
                audit["dropped_bird_boxes"] += 1
                audit["dropped_non_drone_boxes"] += 1
            else:
                seen_other = True
                audit["dropped_non_drone_boxes"] += 1

        bird_only = seen_bird and not seen_drone and not seen_other
        background = not seen_bird and not seen_drone and not seen_other

        if not boxes:
            audit["negative_images"] += 1
            if bird_only:
                audit["bird_only_negatives"] += 1
            if background:
                audit["background_negatives"] += 1

        records.append(
            _ImageRecord(
                key=(
                    f"{source_index}:"
                    f"{_display_path(image_path, source)}"
                ),
                image_path=image_path,
                source=source,
                width=width,
                height=height,
                boxes=boxes,
                bird_only=bird_only,
                background=background,
            )
        )
        audit["images_accepted"] += 1

    return records


def _parse_positive_prefixes(
    value: str | Sequence[str],
) -> tuple[str, ...]:
    raw = (
        value.split(",")
        if isinstance(value, str)
        else list(value)
    )
    prefixes: list[str] = []
    for item in raw:
        prefix = str(item).strip().upper()
        if prefix and prefix not in prefixes:
            prefixes.append(prefix)
    if not prefixes:
        raise ValueError("at least one positive video prefix is required")
    return tuple(prefixes)


def _video_files(source: Path) -> list[Path]:
    return sorted(
        path
        for path in source.rglob("*")
        if path.is_file() and path.suffix.lower() == ".mp4"
    )


def _mat_label_path(video: Path) -> Path | None:
    expected = video.with_name(f"{video.stem}_LABELS.mat")
    if expected.is_file():
        return expected
    target = f"{video.stem}_LABELS.mat".casefold()
    if video.parent.is_dir():
        for candidate in sorted(video.parent.glob("*.mat")):
            if candidate.name.casefold() == target:
                return candidate
    return None


def _video_is_positive(
    video: Path,
    positive_prefixes: Sequence[str],
) -> bool:
    stem = video.stem.upper()
    return any(stem.startswith(prefix) for prefix in positive_prefixes)


def _require_opencv() -> Any:
    try:
        import cv2  # type: ignore[import-not-found]
    except ImportError as error:
        raise RuntimeError(
            "opencv-python is required for MP4 dataset ingestion: "
            "pip install opencv-python"
        ) from error
    return cv2


def _collect_videos(
    source: Path,
    *,
    source_index: int,
    video_scratch: Path,
    video_stride: int,
    max_videos: int | None,
    positive_prefixes: Sequence[str],
    audit: dict[str, Any],
) -> list[_ImageRecord]:
    videos = _video_files(source)
    if not videos:
        return []

    selected = videos[:max_videos] if max_videos is not None else videos
    audit["videos_total"] += len(videos)
    audit["videos_selected"] += len(selected)

    has_positive = any(
        _video_is_positive(video, positive_prefixes)
        for video in selected
    )
    if has_positive:
        try:
            import scipy.io  # noqa: F401  # type: ignore[import-not-found]
        except ImportError as error:
            raise RuntimeError(
                "scipy is required to parse *_LABELS.mat files: "
                "pip install scipy"
            ) from error

    cv2 = _require_opencv()
    video_scratch.mkdir(parents=True, exist_ok=True)
    records: list[_ImageRecord] = []

    video_metadata = {
        "path": str(source),
        "annotation_format": "video-mat",
        "video_stride": video_stride,
        "max_videos": max_videos,
        "positive_prefixes": list(positive_prefixes),
        "videos_total": len(videos),
        "videos_selected": len(selected),
    }
    audit["source_metadata"].append(video_metadata)
    audit["video_source_metadata"].append(video_metadata)

    for video_order, video in enumerate(selected, start=1):
        relative_video = _display_path(video, source)
        label_path = _mat_label_path(video)
        if label_path is None:
            audit["videos_skipped"] += 1
            audit["missing_label_files"].append(
                relative_video
            )
            audit["warnings"].append(
                f"missing MATLAB label file for {relative_video}"
            )
            continue

        positive = _video_is_positive(
            video, positive_prefixes
        )
        capture = cv2.VideoCapture(str(video))
        if not capture.isOpened():
            capture.release()
            audit["videos_skipped"] += 1
            audit["corrupt_videos"].append(relative_video)
            continue

        try:
            frame_count_hint = int(
                capture.get(cv2.CAP_PROP_FRAME_COUNT)
            )
        except (TypeError, ValueError):
            frame_count_hint = 0
        frame_count_hint = (
            frame_count_hint if frame_count_hint > 0 else None
        )

        labels: list[
            list[tuple[float, float, float, float]]
        ] | None = None
        if positive:
            try:
                labels = load_mat_frame_boxes(
                    label_path,
                    frame_count=frame_count_hint,
                )
            except MatLabelError as error:
                capture.release()
                audit["videos_skipped"] += 1
                audit["invalid_label_files"].append(
                    {
                        "video": relative_video,
                        "labels": _display_path(
                            label_path, source
                        ),
                        "error": str(error),
                    }
                )
                audit["warnings"].append(
                    f"could not parse labels for {relative_video}: "
                    f"{error}"
                )
                continue

        frames_read = 0
        frames_sampled = 0
        try:
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                frame_index = frames_read
                frames_read += 1
                audit["video_frames_read"] += 1

                if frame_index % video_stride != 0:
                    continue

                height, width = frame.shape[:2]
                raw_boxes: list[
                    tuple[float, float, float, float]
                ] = []
                if positive and labels is not None:
                    if frame_index < len(labels):
                        raw_boxes = labels[frame_index]

                boxes: list[
                    tuple[float, float, float, float]
                ] = []
                for raw_box in raw_boxes:
                    box, error = _parse_coco_box(
                        raw_box, width, height
                    )
                    if error == "out_of_bounds":
                        audit["out_of_bounds_boxes"] += 1
                        continue
                    if error or box is None:
                        audit["invalid_label_rows"] += 1
                        continue
                    boxes.append(box)
                    audit["drone_boxes"] += 1
                    _record_box(audit, box, width, height)

                background = not boxes
                if background:
                    audit["negative_images"] += 1
                    audit["background_negatives"] += 1
                if positive:
                    audit["video_positive_frames"] += 1
                else:
                    audit["video_negative_frames"] += 1

                safe_stem = re.sub(
                    r"[^A-Za-z0-9_.-]+",
                    "_",
                    video.stem,
                )
                frame_path = video_scratch / (
                    f"v{source_index:03d}_"
                    f"{video_order:04d}_{safe_stem}_"
                    f"{frame_index:06d}.jpg"
                )
                if not cv2.imwrite(str(frame_path), frame):
                    audit["warnings"].append(
                        f"could not write extracted frame "
                        f"{frame_index} from {relative_video}"
                    )
                    continue

                records.append(
                    _ImageRecord(
                        key=(
                            f"{source_index}:video:"
                            f"{relative_video}:{frame_index}"
                        ),
                        image_path=frame_path,
                        source=source,
                        width=int(width),
                        height=int(height),
                        boxes=boxes,
                        bird_only=False,
                        background=background,
                    )
                )
                audit["images_total"] += 1
                audit["images_accepted"] += 1
                audit["video_frames_sampled"] += 1
                frames_sampled += 1
        finally:
            capture.release()

        if frames_read == 0:
            audit["videos_skipped"] += 1
            audit["corrupt_videos"].append(relative_video)
        else:
            audit["videos_processed"] += 1
            if frames_sampled == 0:
                audit["warnings"].append(
                    f"no frames sampled from {relative_video}"
                )

    return records


def _collect_records(
    sources: Sequence[Path],
    *,
    drone_class: int,
    audit: dict[str, Any],
    video_scratch: Path,
    video_stride: int,
    max_videos: int | None,
    positive_prefixes: Sequence[str],
) -> list[_ImageRecord]:
    records: list[_ImageRecord] = []

    for source_index, source in enumerate(sources, start=1):
        source = source.resolve()
        if not source.is_dir():
            raise ValueError(f"dataset source is not a directory: {source}")

        records.extend(
            _collect_videos(
                source,
                source_index=source_index,
                video_scratch=video_scratch,
                video_stride=video_stride,
                max_videos=max_videos,
                positive_prefixes=positive_prefixes,
                audit=audit,
            )
        )

        videos = _video_files(source)
        coco_annotations = _find_coco_json(source)
        if coco_annotations:
            for annotation_path, data in coco_annotations:
                records.extend(
                    _collect_coco(
                        source,
                        annotation_path,
                        data,
                        source_index=source_index,
                        drone_class=drone_class,
                        audit=audit,
                    )
                )
        elif _image_files(source):
            records.extend(
                _collect_yolo(
                    source,
                    source_index=source_index,
                    drone_class=drone_class,
                    audit=audit,
                )
            )
        elif not videos:
            records.extend(
                _collect_yolo(
                    source,
                    source_index=source_index,
                    drone_class=drone_class,
                    audit=audit,
                )
            )

    return records


def _validate_fractions(
    train_fraction: float,
    val_fraction: float,
    test_fraction: float,
) -> tuple[float, float, float]:
    fractions = (
        float(train_fraction),
        float(val_fraction),
        float(test_fraction),
    )
    if any(not math.isfinite(value) or value < 0.0 for value in fractions):
        raise ValueError("split fractions must be finite and non-negative")
    if fractions[0] <= 0.0 or fractions[1] <= 0.0:
        raise ValueError("train and val fractions must be positive")
    if abs(sum(fractions) - 1.0) > 1e-6:
        raise ValueError("split fractions must sum to 1.0")
    return fractions


def _split_counts(
    total: int,
    train_fraction: float,
    val_fraction: float,
    test_fraction: float,
) -> tuple[int, int, int]:
    if total <= 0:
        return 0, 0, 0

    val_count = (
        round(total * val_fraction) if val_fraction > 0.0 else 0
    )
    test_count = (
        round(total * test_fraction) if test_fraction > 0.0 else 0
    )

    if total >= 3:
        if val_fraction > 0.0:
            val_count = max(1, val_count)
        if test_fraction > 0.0:
            test_count = max(1, test_count)

        while val_count + test_count > total - 1:
            if val_count > 1:
                val_count -= 1
            elif test_count > 1:
                test_count -= 1
            else:
                break

    train_count = max(1, total - val_count - test_count)
    while val_count + test_count + train_count > total:
        if val_count > 0:
            val_count -= 1
        elif test_count > 0:
            test_count -= 1
        else:
            break

    return train_count, val_count, test_count


def _split_assignment(
    records: Sequence[_ImageRecord],
    *,
    seed: int,
    train_fraction: float,
    val_fraction: float,
    test_fraction: float,
) -> dict[str, list[_ImageRecord]]:
    ordered = sorted(
        records,
        key=lambda record: (
            hashlib.sha256(
                f"{seed}:{record.key}".encode("utf-8")
            ).hexdigest(),
            record.key,
        ),
    )
    train_count, val_count, test_count = _split_counts(
        len(ordered),
        train_fraction,
        val_fraction,
        test_fraction,
    )
    return {
        "train": ordered[:train_count],
        "val": ordered[
            train_count : train_count + val_count
        ],
        "test": ordered[
            train_count + val_count : train_count +
            val_count + test_count
        ],
    }


def _write_dataset_yaml(output: Path) -> Path:
    dataset_yaml = output / "dataset.yaml"
    dataset_yaml.write_text(
        (
            f"path: {output.resolve().as_posix()}\n"
            "train: images/train\n"
            "val: images/val\n"
            "test: images/test\n"
            "nc: 1\n"
            "names:\n"
            "  0: drone\n"
        ),
        encoding="utf-8",
    )
    return dataset_yaml


def _write_split(
    assignments: dict[str, list[_ImageRecord]],
    output: Path,
    audit: dict[str, Any],
) -> None:
    for split in ("train", "val", "test"):
        image_directory = output / "images" / split
        label_directory = output / "labels" / split
        image_directory.mkdir(parents=True, exist_ok=True)
        label_directory.mkdir(parents=True, exist_ok=True)

        split_records = assignments[split]
        split_stats = {
            "images": len(split_records),
            "drone_boxes": sum(
                len(record.boxes) for record in split_records
            ),
            "negative_images": sum(
                not record.boxes for record in split_records
            ),
            "bird_only_negatives": sum(
                record.bird_only for record in split_records
            ),
        }
        audit["splits"][split] = split_stats

        for index, record in enumerate(split_records):
            suffix = record.image_path.suffix.lower() or ".jpg"
            output_stem = (
                f"{split}_{index:05d}_"
                f"{record.image_path.stem}"
            )
            image_name = output_stem + suffix
            label_name = output_stem + ".txt"
            shutil.copy2(
                record.image_path,
                image_directory / image_name,
            )
            lines = [
                (
                    "0 "
                    f"{box[0]:.6f} {box[1]:.6f} "
                    f"{box[2]:.6f} {box[3]:.6f}"
                )
                for box in record.boxes
            ]
            (label_directory / label_name).write_text(
                "\n".join(lines) + ("\n" if lines else ""),
                encoding="utf-8",
            )


def _synthetic_source(
    directory: Path,
    *,
    image_count: int = 12,
    seed: int = 0,
) -> Path:
    """Create a small raw YOLO dataset with bird-only hard negatives."""

    import random

    from PIL import ImageDraw

    rng = random.Random(seed)
    directory.mkdir(parents=True, exist_ok=True)
    image_directory = directory / "images"
    label_directory = directory / "labels"
    image_directory.mkdir(exist_ok=True)
    label_directory.mkdir(exist_ok=True)
    width, height = 160, 120
    count = max(12, int(image_count))

    for index in range(count):
        sky = RandomSky(rng).colour()
        image = Image.new("RGB", (width, height), sky)
        draw = ImageDraw.Draw(image)

        for _ in range(18):
            x = rng.randrange(width)
            y = rng.randrange(height)
            radius = rng.randrange(1, 4)
            draw.ellipse(
                (x, y, x + radius * 2, y + radius * 2),
                fill=tuple(
                    max(0, min(255, channel + 18))
                    for channel in sky
                ),
            )

        labels: list[tuple[int, float, float, float, float]] = []

        if index < 8:
            variant = index % 4
            if variant == 0:
                boxes = [(1, 0.20, 0.25, 10 / width, 10 / height)]
            elif variant == 1:
                boxes = [(1, 0.48, 0.42, 34 / width, 28 / height)]
            elif variant == 2:
                boxes = [(1, 0.55, 0.45, 80 / width, 60 / height)]
            else:
                boxes = [
                    (1, 0.28, 0.30, 14 / width, 14 / height),
                    (1, 0.68, 0.55, 44 / width, 38 / height),
                ]

            for class_id, x_center, y_center, box_width, box_height in boxes:
                labels.append(
                    (
                        class_id,
                        x_center,
                        y_center,
                        box_width,
                        box_height,
                    )
                )
                _draw_artificial_drone(
                    draw,
                    x_center,
                    y_center,
                    box_width,
                    box_height,
                    width,
                    height,
                )
        elif index < 10:
            # Bird-only frames are retained as empty negative labels.
            for _ in range(2):
                x_center = rng.uniform(0.2, 0.8)
                y_center = rng.uniform(0.2, 0.8)
                box_width = rng.uniform(0.04, 0.10)
                box_height = rng.uniform(0.03, 0.07)
                labels.append(
                    (0, x_center, y_center, box_width, box_height)
                )
                _draw_artificial_bird(
                    draw,
                    x_center,
                    y_center,
                    box_width,
                    box_height,
                    width,
                    height,
                )
        elif index == 10:
            pass  # Empty background frame.
        else:
            labels.append((0, 0.60, 0.40, 0.06, 0.04))
            _draw_artificial_bird(
                draw, 0.60, 0.40, 0.06, 0.04, width, height
            )

        image_path = image_directory / f"smoke_{index:03d}.jpg"
        image.save(image_path, format="JPEG", quality=92)

        label_lines = [
            (
                f"{class_id} {x_center:.6f} {y_center:.6f} "
                f"{box_width:.6f} {box_height:.6f}"
            )
            for class_id, x_center, y_center, box_width, box_height in labels
        ]
        (label_directory / f"smoke_{index:03d}.txt").write_text(
            "\n".join(label_lines) + ("\n" if label_lines else ""),
            encoding="utf-8",
        )

    (directory / "data.yaml").write_text(
        (
            "path: .\n"
            "train: images\n"
            "val: images\n"
            "names:\n"
            "  0: bird\n"
            "  1: drone\n"
        ),
        encoding="utf-8",
    )
    return directory


class RandomSky:
    """Small deterministic sky colour helper for smoke images."""

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng

    def colour(self) -> tuple[int, int, int]:
        blue = self._rng.randrange(190, 245)
        return (
            self._rng.randrange(125, 175),
            self._rng.randrange(165, 205),
            blue,
        )


def _draw_artificial_drone(
    draw: Any,
    x_center: float,
    y_center: float,
    box_width: float,
    box_height: float,
    image_width: int,
    image_height: int,
) -> None:
    x = x_center * image_width
    y = y_center * image_height
    half_width = max(2.0, box_width * image_width / 2.0)
    half_height = max(2.0, box_height * image_height / 2.0)
    draw.rectangle(
        (
            x - half_width,
            y - half_height,
            x + half_width,
            y + half_height,
        ),
        fill=(28, 31, 36),
    )
    draw.line(
        (x - half_width, y, x + half_width, y),
        fill=(95, 105, 118),
        width=max(1, int(half_width / 4)),
    )


def _draw_artificial_bird(
    draw: Any,
    x_center: float,
    y_center: float,
    box_width: float,
    box_height: float,
    image_width: int,
    image_height: int,
) -> None:
    x = x_center * image_width
    y = y_center * image_height
    half_width = max(2.0, box_width * image_width / 2.0)
    half_height = max(1.5, box_height * image_height / 2.0)
    draw.ellipse(
        (
            x - half_width,
            y - half_height,
            x + half_width,
            y + half_height,
        ),
        fill=(62, 57, 50),
    )


def generate_synthetic_yolo_dataset(
    directory: Path,
    *,
    image_count: int = 12,
    seed: int = 0,
) -> Path:
    """Public helper for creating the raw synthetic smoke dataset."""

    return _synthetic_source(
        Path(directory),
        image_count=image_count,
        seed=seed,
    )


def prepare_dataset(
    sources: Sequence[Path] | Path | str,
    output: Path,
    *,
    seed: int = 0,
    train_fraction: float = DEFAULT_TRAIN_FRACTION,
    val_fraction: float = DEFAULT_VAL_FRACTION,
    test_fraction: float = DEFAULT_TEST_FRACTION,
    drone_class: int = 0,
    force: bool = False,
    synthetic_smoke: bool = False,
    video_stride: int = DEFAULT_VIDEO_STRIDE,
    max_videos: int | None = None,
    positive_prefixes: str | Sequence[str] = (
        DEFAULT_POSITIVE_VIDEO_PREFIXES
    ),
) -> dict[str, Any]:
    """Normalize source datasets and write a deterministic prepared dataset."""

    output = Path(output)
    if isinstance(sources, (str, Path)):
        source_paths = [Path(sources)]
    else:
        source_paths = [Path(source) for source in sources]
    fractions = _validate_fractions(
        train_fraction, val_fraction, test_fraction
    )
    stride = int(video_stride)
    if stride < 1:
        raise ValueError("video_stride must be at least 1")
    video_cap = None if max_videos is None else int(max_videos)
    if video_cap is not None and video_cap < 1:
        raise ValueError("max_videos must be at least 1")
    prefixes = _parse_positive_prefixes(positive_prefixes)

    if not source_paths and not synthetic_smoke:
        raise ValueError("at least one dataset source is required")

    for source in source_paths:
        if output.resolve() == source.resolve() or source.resolve() in (
            output.resolve().parents
        ):
            raise ValueError(
                "output directory must not be a source directory or "
                "live inside a source directory"
            )

    temporary_source: tempfile.TemporaryDirectory[str] | None = None
    video_scratch: tempfile.TemporaryDirectory[str] | None = None
    try:
        if synthetic_smoke:
            temporary_source = tempfile.TemporaryDirectory(
                prefix="aegis-vision-smoke-source-"
            )
            generated = generate_synthetic_yolo_dataset(
                Path(temporary_source.name), seed=seed
            )
            source_paths.append(generated)

        if output.exists() and any(output.iterdir()):
            if not force:
                raise FileExistsError(
                    f"output directory is not empty: {output}; "
                    "pass --force to replace it"
                )
            if output.resolve() == Path(output.anchor):
                raise ValueError("refusing to replace a filesystem root")
            shutil.rmtree(output)
        output.mkdir(parents=True, exist_ok=True)

        audit = _empty_audit(source_paths)
        video_scratch = tempfile.TemporaryDirectory(
            prefix="aegis-vision-video-frames-"
        )
        records = _collect_records(
            source_paths,
            drone_class=drone_class,
            audit=audit,
            video_scratch=Path(video_scratch.name),
            video_stride=stride,
            max_videos=video_cap,
            positive_prefixes=prefixes,
        )

        if not records:
            raise ValueError(
                "no valid images were found in the configured sources"
            )
        if audit["drone_boxes"] == 0:
            audit["warnings"].append(
                "no valid drone boxes were found; all accepted images "
                "are negative examples"
            )

        assignments = _split_assignment(
            records,
            seed=seed,
            train_fraction=fractions[0],
            val_fraction=fractions[1],
            test_fraction=fractions[2],
        )
        _write_split(assignments, output, audit)
        dataset_yaml = _write_dataset_yaml(output)

        audit["dataset_yaml"] = str(dataset_yaml)
        audit["audit_report"] = str(output / "dataset_audit.json")
        audit["split_seed"] = seed
        audit["split_fractions"] = {
            "train": fractions[0],
            "val": fractions[1],
            "test": fractions[2],
        }
        audit["image_size_bins"] = {
            "lt_24": "< 24x24 px",
            "24_to_64": "24-64 px",
            "gt_64": "> 64 px",
            "definition": "max(box width, box height) at source resolution",
        }
        audit["synthetic_smoke"] = bool(synthetic_smoke)
        audit["video_settings"] = {
            "video_stride": stride,
            "max_videos": video_cap,
            "positive_prefixes": list(prefixes),
        }

        audit_path = output / "dataset_audit.json"
        audit_path.write_text(
            json.dumps(audit, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return {
            "dataset_yaml": str(dataset_yaml),
            "audit_path": str(audit_path),
            "output": str(output),
            "report": audit,
        }
    finally:
        if video_scratch is not None:
            video_scratch.cleanup()
        if temporary_source is not None:
            temporary_source.cleanup()


def parse_arguments(
    arguments: list[str] | None = None,
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Normalize public YOLO, COCO, or MP4 + *_LABELS.mat UAV "
            "datasets into a deterministic single-class YOLO dataset."
        )
    )
    parser.add_argument(
        "sources",
        nargs="*",
        type=Path,
        help=(
            "Downloaded YOLO (.txt), COCO (.json), or MP4 + "
            "*_LABELS.mat dataset directories."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        help=(
            "Prepared dataset directory. Required for normal datasets; "
            "defaults to a new temporary directory for --synthetic-smoke."
        ),
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=0,
        help="Seed for deterministic split assignment (default: 0).",
    )
    parser.add_argument(
        "--train-fraction",
        type=float,
        default=DEFAULT_TRAIN_FRACTION,
    )
    parser.add_argument(
        "--val-fraction",
        type=float,
        default=DEFAULT_VAL_FRACTION,
    )
    parser.add_argument(
        "--test-fraction",
        type=float,
        default=DEFAULT_TEST_FRACTION,
    )
    parser.add_argument(
        "--drone-class",
        type=int,
        default=0,
        help=(
            "Source class id to use when no drone-like class name is "
            "available (default: 0)."
        ),
    )
    parser.add_argument(
        "--video-stride",
        type=int,
        default=DEFAULT_VIDEO_STRIDE,
        help=(
            "Extract every Nth MP4 frame (default: "
            f"{DEFAULT_VIDEO_STRIDE})."
        ),
    )
    parser.add_argument(
        "--max-videos",
        type=int,
        default=None,
        help=(
            "Optional cap on MP4 videos selected per source directory."
        ),
    )
    parser.add_argument(
        "--positive-prefixes",
        default=DEFAULT_POSITIVE_VIDEO_PREFIXES,
        help=(
            "Comma-separated filename prefixes treated as drone "
            "positives (default: "
            f"{DEFAULT_POSITIVE_VIDEO_PREFIXES!r}). Other videos are "
            "hard-negative frames with empty labels."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace a non-empty output directory.",
    )
    parser.add_argument(
        "--synthetic-smoke",
        action="store_true",
        help=(
            "Generate a tiny YOLO dataset in a temporary source directory "
            "and prepare it into --output (or a new temp directory)."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the preparation summary as JSON.",
    )
    return parser.parse_args(arguments)


def _print_summary(result: dict[str, Any]) -> None:
    report = result["report"]
    print(f"Prepared dataset: {result['output']}")
    print(f"Dataset YAML: {result['dataset_yaml']}")
    print(f"Audit report: {result['audit_path']}")
    print(
        "Images: "
        f"{report['images_accepted']} accepted, "
        f"{report['images_skipped']} skipped"
    )
    print(
        "Drone boxes: "
        f"{report['drone_boxes']} | negatives: "
        f"{report['negative_images']} | bird-only negatives: "
        f"{report['bird_only_negatives']}"
    )
    print(
        "Box size bins: "
        f"<24px={report['small_object_distribution']['lt_24']} "
        f"24-64px={report['small_object_distribution']['24_to_64']} "
        f">64px={report['small_object_distribution']['gt_64']}"
    )
    print(
        "Health: "
        f"corrupt={len(report['corrupt_images'])} "
        f"out_of_bounds={report['out_of_bounds_boxes']} "
        f"invalid_rows={report['invalid_label_rows']}"
    )
    if report.get("videos_total"):
        print(
            "Videos: "
            f"total={report['videos_total']} "
            f"selected={report['videos_selected']} "
            f"processed={report['videos_processed']} "
            f"skipped={report['videos_skipped']} "
            f"frames={report['video_frames_sampled']} "
            f"(positive={report['video_positive_frames']}, "
            f"negative={report['video_negative_frames']})"
        )
    for split in ("train", "val", "test"):
        stats = report["splits"].get(split, {})
        print(
            f"  {split}: {stats.get('images', 0)} images, "
            f"{stats.get('drone_boxes', 0)} drone boxes, "
            f"{stats.get('negative_images', 0)} negatives"
        )
    warnings = report.get("warnings", [])
    if warnings:
        print(f"Warnings: {len(warnings)}")
        for warning in warnings[:5]:
            print(f"  {warning}")
        if len(warnings) > 5:
            print(f"  ... {len(warnings) - 5} more")


def main(arguments: list[str] | None = None) -> int:
    parsed = parse_arguments(arguments)

    if not parsed.sources and not parsed.synthetic_smoke:
        print(
            "ERROR: provide at least one source directory or "
            "--synthetic-smoke",
            file=sys.stderr,
        )
        return 2

    output = parsed.output
    if output is None:
        if not parsed.synthetic_smoke:
            print(
                "ERROR: --output is required unless --synthetic-smoke "
                "is used",
                file=sys.stderr,
            )
            return 2
        output = Path(
            tempfile.mkdtemp(prefix="aegis-vision-smoke-")
        )

    try:
        result = prepare_dataset(
            parsed.sources,
            output,
            seed=parsed.seed,
            train_fraction=parsed.train_fraction,
            val_fraction=parsed.val_fraction,
            test_fraction=parsed.test_fraction,
            drone_class=parsed.drone_class,
            force=parsed.force,
            synthetic_smoke=parsed.synthetic_smoke,
            video_stride=parsed.video_stride,
            max_videos=parsed.max_videos,
            positive_prefixes=parsed.positive_prefixes,
        )
    except (
        FileExistsError,
        OSError,
        RuntimeError,
        ValueError,
    ) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    if parsed.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        _print_summary(result)
        print(f"Dataset ready: {result['dataset_yaml']}")
        print(f"Audit report: {result['audit_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
