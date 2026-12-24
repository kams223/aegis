"""Prepare public UAV/drone datasets for single-class YOLO training.

The tool accepts one or more source directories containing either YOLO
``.txt`` labels or COCO detection JSON.  It keeps every drone box, maps
all UAV/quadcopter/multirotor classes to class 0, and writes an empty
label file for images that contain no drone (including bird-only images)
so those examples remain hard negatives during training.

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
TOLERANCE = 1e-6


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


def _collect_records(
    sources: Sequence[Path],
    *,
    drone_class: int,
    audit: dict[str, Any],
) -> list[_ImageRecord]:
    records: list[_ImageRecord] = []

    for source_index, source in enumerate(sources, start=1):
        source = source.resolve()
        if not source.is_dir():
            raise ValueError(f"dataset source is not a directory: {source}")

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
        else:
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
        records = _collect_records(
            source_paths,
            drone_class=drone_class,
            audit=audit,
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
        if temporary_source is not None:
            temporary_source.cleanup()


def parse_arguments(
    arguments: list[str] | None = None,
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Normalize public YOLO/COCO UAV datasets into a deterministic "
            "single-class YOLO dataset."
        )
    )
    parser.add_argument(
        "sources",
        nargs="*",
        type=Path,
        help=(
            "Downloaded YOLO (.txt) or COCO (.json) dataset directories."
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
    for split in ("train", "val", "test"):
        stats = report["splits"].get(split, {})
        print(
            f"  {split}: {stats.get('images', 0)} images, "
            f"{stats.get('drone_boxes', 0)} drone boxes, "
            f"{stats.get('negative_images', 0)} negatives"
        )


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
        )
    except (
        FileExistsError,
        OSError,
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
