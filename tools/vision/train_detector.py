"""Train a small-object-tuned YOLO11 detector and export edge formats.

The script is a thin, auditable wrapper around Ultralytics.  It keeps a
small-drone-friendly augmentation recipe, validates the best checkpoint,
exports ONNX (opset 17) and optionally NCNN/TensorRT, and writes a
``metrics_summary.json`` that benchmarks can compare across revisions.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from PIL import Image
except ImportError:  # pragma: no cover - dependency guard
    Image = None  # type: ignore[assignment]


_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


DEFAULT_AUGMENTATIONS: dict[str, float] = {
    "mosaic": 1.0,
    "scale": 0.5,
    "copy_paste": 0.15,
    "hsv_v": 0.4,
}
DEFAULT_MODEL = "yolo11n.pt"
DEFAULT_PROJECT = Path("runs/vision/train")
DEFAULT_NAME = "yolo11n"
DEFAULT_IMGSZ = 640
DEFAULT_EPOCHS = 100
SMALL_OBJECT_PX = 24.0


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_yolo(model_path: str) -> Any:
    from ultralytics import YOLO

    return YOLO(model_path)


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def metrics_from_validation(
    validation: Any,
) -> dict[str, float | None]:
    """Read the four headline detection metrics from Ultralytics."""

    results = getattr(validation, "results_dict", None)
    if not isinstance(results, dict):
        results = {} if results is None else dict(results)

    def pick(*keys: str) -> float | None:
        for key in keys:
            if key in results:
                value = _finite_float(results[key])
                if value is not None:
                    return value
        return None

    box = getattr(validation, "box", None)
    map50 = pick(
        "metrics/mAP50(B)",
        "metrics/mAP50",
        "mAP50",
    )
    if map50 is None:
        map50 = _finite_float(getattr(box, "map50", None))

    map50_95 = pick(
        "metrics/mAP50-95(B)",
        "metrics/mAP50-95",
        "mAP50-95",
    )
    if map50_95 is None:
        map50_95 = _finite_float(getattr(box, "map", None))

    precision = pick(
        "metrics/precision(B)",
        "metrics/precision",
        "precision",
    )
    if precision is None:
        precision = _finite_float(getattr(box, "mp", None))

    recall = pick(
        "metrics/recall(B)",
        "metrics/recall",
        "recall",
    )
    if recall is None:
        recall = _finite_float(getattr(box, "mr", None))

    return {
        "mAP50": map50,
        "mAP50-95": map50_95,
        "precision": precision,
        "recall": recall,
    }


def small_recall_from_results(validation: Any) -> float | None:
    """Use an explicit small-object recall field when Ultralytics supplies one."""

    results = getattr(validation, "results_dict", {})
    if not isinstance(results, dict):
        return None
    for key, value in results.items():
        lower = str(key).lower()
        if "small" in lower and "recall" in lower:
            number = _finite_float(value)
            if number is not None:
                return number
    return None


def _fallback_dataset_document(text: str) -> dict[str, Any]:
    """Read the path/val subset needed for small-object validation."""

    document: dict[str, Any] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith("#")
            or stripped.startswith("names:")
            or ":" not in stripped
        ):
            continue
        key, value = stripped.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key not in {"path", "train", "val", "test"} or not value:
            continue
        if value.startswith("["):
            try:
                import ast

                document[key] = ast.literal_eval(value)
                continue
            except (ValueError, SyntaxError):
                pass
        document[key] = value.strip("'\"")
    return document


def _load_dataset_yaml(data_yaml: Path) -> dict[str, Any]:
    try:
        text = Path(data_yaml).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise RuntimeError(
            f"cannot read dataset YAML {data_yaml}: {error}"
        ) from error

    try:
        import yaml  # type: ignore[import-not-found]

        parsed = yaml.safe_load(text)
    except ImportError:
        parsed = _fallback_dataset_document(text)
    except Exception as error:
        raise RuntimeError(
            f"cannot parse dataset YAML {data_yaml}: {error}"
        ) from error

    if not isinstance(parsed, dict):
        raise RuntimeError(f"dataset YAML is not an object: {data_yaml}")
    return parsed


def _dataset_root(data_yaml: Path, document: dict[str, Any]) -> Path:
    configured = document.get("path", str(Path(data_yaml).parent))
    root = Path(str(configured))
    if not root.is_absolute():
        root = (Path(data_yaml).parent / root).resolve()
    return root


def _images_for_entry(root: Path, entry: Any) -> list[Path]:
    if isinstance(entry, list):
        paths: list[Path] = []
        for item in entry:
            paths.extend(_images_for_entry(root, item))
        return paths

    path = Path(str(entry))
    if not path.is_absolute():
        path = root / path
    if path.is_dir():
        suffixes = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
        return sorted(
            item
            for item in path.rglob("*")
            if item.is_file() and item.suffix.lower() in suffixes
        )
    if path.is_file() and path.suffix.lower() == ".txt":
        result: list[Path] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            candidate = line.strip()
            if not candidate:
                continue
            candidate_path = Path(candidate)
            if not candidate_path.is_absolute():
                candidate_path = root / candidate_path
            if candidate_path.is_file():
                result.append(candidate_path)
        return result
    return []


def _label_path_for(image: Path, root: Path) -> Path | None:
    from tools.vision.prepare_dataset import label_path_for_image

    return label_path_for_image(image, root)


def _small_ground_truth(
    image: Path,
    label_path: Path,
    *,
    small_px: float = SMALL_OBJECT_PX,
) -> list[tuple[float, float, float, float]]:
    if Image is None:
        return []
    with Image.open(image) as loaded:
        width, height = loaded.size

    boxes: list[tuple[float, float, float, float]] = []
    for row in label_path.read_text(encoding="utf-8").splitlines():
        parts = row.split()
        if len(parts) < 5:
            continue
        try:
            class_id = int(float(parts[0]))
            x_center, y_center, box_width, box_height = (
                float(value) for value in parts[1:5]
            )
        except (TypeError, ValueError):
            continue
        if class_id != 0:
            continue
        pixel_width = box_width * width
        pixel_height = box_height * height
        if max(pixel_width, pixel_height) >= small_px:
            continue
        x1 = (x_center - box_width / 2.0) * width
        y1 = (y_center - box_height / 2.0) * height
        x2 = (x_center + box_width / 2.0) * width
        y2 = (y_center + box_height / 2.0) * height
        boxes.append((x1, y1, x2, y2))
    return boxes


def _iou(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> float:
    x1 = max(first[0], second[0])
    y1 = max(first[1], second[1])
    x2 = min(first[2], second[2])
    y2 = min(first[3], second[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if intersection <= 0.0:
        return 0.0
    area_first = max(0.0, first[2] - first[0]) * max(
        0.0, first[3] - first[1]
    )
    area_second = max(0.0, second[2] - second[0]) * max(
        0.0, second[3] - second[1]
    )
    union = area_first + area_second - intersection
    return intersection / union if union > 0.0 else 0.0


def _predicted_boxes(
    model: Any,
    image: Path,
    *,
    imgsz: int,
    device: str | None,
    confidence: float,
) -> list[tuple[float, float, float, float]]:
    results = model.predict(
        source=str(image),
        imgsz=imgsz,
        device=device,
        conf=confidence,
        verbose=False,
    )
    if results is None:
        return []
    if not isinstance(results, (list, tuple)):
        results = [results]

    boxes: list[tuple[float, float, float, float]] = []
    for result in results:
        native_boxes = getattr(result, "boxes", None)
        if native_boxes is None:
            continue
        xyxy = getattr(native_boxes, "xyxy", None)
        if xyxy is None:
            continue
        rows = xyxy.tolist() if hasattr(xyxy, "tolist") else xyxy
        for row in rows:
            if len(row) < 4:
                continue
            boxes.append(
                tuple(float(value) for value in row[:4])
            )
    return boxes


def compute_small_object_recall(
    model: Any,
    data_yaml: Path,
    *,
    imgsz: int,
    device: str | None = None,
    confidence: float = 0.25,
    iou_threshold: float = 0.5,
    max_images: int = 100,
) -> float | None:
    """Measure recall on ground-truth drone boxes smaller than 24 px.

    The metric is intentionally computed from the validation split rather
    than inferred from the dataset YAML audit.  A one-to-one greedy image-
    space IoU match is used at the configured threshold.  Returns ``None``
    when the split has no small objects, no validation images are readable,
    or the model cannot be queried.
    """

    try:
        document = _load_dataset_yaml(Path(data_yaml))
        root = _dataset_root(Path(data_yaml), document)
        images = _images_for_entry(root, document.get("val"))
    except (RuntimeError, OSError, UnicodeError):
        return None

    selected: list[tuple[Path, tuple[float, float, float, float]]] = []
    for image in images:
        label_path = _label_path_for(image, root)
        if label_path is None:
            continue
        try:
            boxes = _small_ground_truth(image, label_path)
        except (OSError, ValueError):
            continue
        selected.extend((image, box) for box in boxes)
        if len(selected) > max(0, max_images) * 8:
            break

    if not selected:
        return None

    # Group small boxes by image and cap the number of inference calls.
    grouped: dict[Path, list[tuple[float, float, float, float]]] = {}
    for image, box in selected:
        grouped.setdefault(image, []).append(box)
    image_limit = max(1, int(max_images))
    evaluated = list(grouped.items())[:image_limit]

    matched = 0
    total = 0
    try:
        for image, ground_truth in evaluated:
            total += len(ground_truth)
            predicted = _predicted_boxes(
                model,
                image,
                imgsz=imgsz,
                device=device,
                confidence=confidence,
            )
            available = set(range(len(predicted)))
            for target in ground_truth:
                if not available:
                    continue
                best_index = max(
                    available,
                    key=lambda index: _iou(
                        target, predicted[index]
                    ),
                )
                if _iou(target, predicted[best_index]) >= iou_threshold:
                    matched += 1
                    available.remove(best_index)
    except Exception:
        return None

    return matched / total if total else None


def _best_checkpoint(
    model: Any,
    project: Path,
    name: str,
) -> tuple[Path, Path]:
    trainer = getattr(model, "trainer", None)
    save_dir_value = getattr(trainer, "save_dir", None)
    save_dir = (
        Path(save_dir_value)
        if save_dir_value is not None
        else Path(project) / name
    )
    best_value = getattr(trainer, "best", None)
    if best_value is not None:
        best = Path(best_value)
        if best.is_file():
            return best, save_dir

    for candidate in (
        save_dir / "weights" / "best.pt",
        Path(project) / name / "weights" / "best.pt",
    ):
        if candidate.is_file():
            return candidate, candidate.parent.parent

    raise FileNotFoundError(
        "training completed but best.pt was not produced; "
        f"looked in {save_dir / 'weights'}"
    )


def _export_artifact(
    model: Any,
    *,
    format_name: str,
    imgsz: int,
    dynamic: bool = False,
    half: bool = False,
    opset: int | None = None,
) -> str:
    options: dict[str, Any] = {
        "format": format_name,
        "imgsz": imgsz,
        "dynamic": dynamic,
        "half": half,
    }
    if opset is not None:
        options["opset"] = opset
    exported = model.export(**options)
    return str(exported)


def export_artifacts(
    model: Any,
    *,
    imgsz: int,
    dynamic: bool = False,
    export_ncnn: bool = False,
    export_engine: bool = False,
    cuda_available: bool | None = None,
) -> dict[str, Any]:
    """Export the best model and report per-format success/skips."""

    artifacts: dict[str, str | None] = {"onnx": None}
    failures: dict[str, str] = {}
    skipped: dict[str, str] = {}

    try:
        artifacts["onnx"] = _export_artifact(
            model,
            format_name="onnx",
            imgsz=imgsz,
            dynamic=dynamic,
            opset=17,
        )
    except Exception as error:
        failures["onnx"] = f"{type(error).__name__}: {error}"

    if export_ncnn:
        try:
            artifacts["ncnn"] = _export_artifact(
                model,
                format_name="ncnn",
                imgsz=imgsz,
            )
        except Exception as error:
            failures["ncnn"] = f"{type(error).__name__}: {error}"

    if export_engine:
        available = (
            cuda_available
            if cuda_available is not None
            else _cuda_available()
        )
        if not available:
            skipped["engine"] = "CUDA is not available on this host"
        else:
            try:
                artifacts["engine"] = _export_artifact(
                    model,
                    format_name="engine",
                    imgsz=imgsz,
                    half=True,
                )
            except Exception as error:
                failures["engine"] = (
                    f"{type(error).__name__}: {error}"
                )

    return {
        "artifacts": artifacts,
        "failures": failures,
        "skipped": skipped,
    }


def _cuda_available() -> bool:
    try:
        import torch  # type: ignore[import-not-found]

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def train_detector(
    *,
    data: Path,
    model: str = DEFAULT_MODEL,
    imgsz: int = DEFAULT_IMGSZ,
    epochs: int = DEFAULT_EPOCHS,
    device: str | None = None,
    batch: int = 16,
    workers: int = 0,
    project: Path = DEFAULT_PROJECT,
    name: str = DEFAULT_NAME,
    seed: int = 0,
    export_ncnn: bool = False,
    export_engine: bool = False,
    dynamic_onnx: bool = False,
    summary_path: Path | None = None,
    skip_small_recall: bool = False,
    small_recall_max_images: int = 100,
    yolo_factory: Callable[[str], Any] | None = None,
    cuda_available: bool | None = None,
) -> dict[str, Any]:
    """Train, validate, export, and persist one detector revision."""

    data = Path(data)
    if not data.is_file():
        raise FileNotFoundError(f"dataset YAML not found: {data}")

    factory = yolo_factory or _load_yolo
    detector = factory(model)
    detector.train(
        data=str(data),
        epochs=int(epochs),
        imgsz=int(imgsz),
        device=device,
        batch=int(batch),
        workers=int(workers),
        project=str(project),
        name=name,
        exist_ok=True,
        seed=int(seed),
        deterministic=True,
        **DEFAULT_AUGMENTATIONS,
    )

    best_path, save_dir = _best_checkpoint(
        detector, Path(project), name
    )
    best_model = factory(str(best_path))

    validation = best_model.val(
        data=str(data),
        imgsz=int(imgsz),
        device=device,
        verbose=False,
    )
    metrics = metrics_from_validation(validation)
    small_recall = small_recall_from_results(validation)
    small_note: str | None = None
    if small_recall is None and not skip_small_recall:
        small_recall = compute_small_object_recall(
            best_model,
            data,
            imgsz=int(imgsz),
            device=device,
            max_images=small_recall_max_images,
        )
        if small_recall is None:
            small_note = (
                "small-object recall unavailable (no small validation boxes "
                "or validation inference failed)"
            )

    exported = export_artifacts(
        best_model,
        imgsz=int(imgsz),
        dynamic=dynamic_onnx,
        export_ncnn=export_ncnn,
        export_engine=export_engine,
        cuda_available=cuda_available,
    )

    summary_path = (
        Path(summary_path)
        if summary_path is not None
        else save_dir / "metrics_summary.json"
    )
    summary: dict[str, Any] = {
        "schema_version": 1,
        "status": "completed",
        "finished_at_utc": utc_now(),
        "model": str(model),
        "data": str(data),
        "imgsz": int(imgsz),
        "epochs": int(epochs),
        "device": device,
        "batch": int(batch),
        "workers": int(workers),
        "seed": int(seed),
        "augmentations": dict(DEFAULT_AUGMENTATIONS),
        "metrics": {
            **metrics,
            "small_object_recall": small_recall,
        },
        "mAP50": metrics["mAP50"],
        "mAP50-95": metrics["mAP50-95"],
        "precision": metrics["precision"],
        "recall": metrics["recall"],
        "small_object_recall": small_recall,
        "small_object_recall_note": small_note,
        "artifacts": {
            "best": str(best_path),
            **exported["artifacts"],
        },
        "export_options": {
            "onnx_opset": 17,
            "onnx_dynamic": bool(dynamic_onnx),
            "export_ncnn": bool(export_ncnn),
            "export_engine": bool(export_engine),
        },
        "export_failures": exported["failures"],
        "skipped_exports": exported["skipped"],
        "summary_path": str(summary_path),
    }
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return summary


def parse_arguments(
    arguments: list[str] | None = None,
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Train a small-object-tuned YOLO11 detector and export "
            "portable formats for Raspberry Pi and Jetson."
        )
    )
    parser.add_argument(
        "--data",
        required=True,
        type=Path,
        help="Prepared dataset.yaml from tools/vision/prepare_dataset.py.",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Ultralytics model or YAML (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument("--imgsz", type=int, default=DEFAULT_IMGSZ)
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS)
    parser.add_argument(
        "--device",
        default=None,
        help="Ultralytics device string, e.g. cpu, 0, or 0,1.",
    )
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument(
        "--project",
        type=Path,
        default=DEFAULT_PROJECT,
    )
    parser.add_argument("--name", default=DEFAULT_NAME)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--export-ncnn",
        action="store_true",
        help="Also export an NCNN model for Raspberry Pi ARM CPUs.",
    )
    parser.add_argument(
        "--export-engine",
        action="store_true",
        help="Also export a TensorRT engine when CUDA is available.",
    )
    parser.add_argument(
        "--dynamic",
        action="store_true",
        help="Use dynamic input shapes for ONNX instead of static 640x640.",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=None,
        help="Override the metrics_summary.json path.",
    )
    parser.add_argument(
        "--skip-small-recall",
        action="store_true",
        help="Do not run the extra small-object validation pass.",
    )
    parser.add_argument(
        "--small-recall-max-images",
        type=int,
        default=100,
    )
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    parsed = parse_arguments(arguments)

    try:
        summary = train_detector(
            data=parsed.data,
            model=parsed.model,
            imgsz=parsed.imgsz,
            epochs=parsed.epochs,
            device=parsed.device,
            batch=parsed.batch,
            workers=parsed.workers,
            project=parsed.project,
            name=parsed.name,
            seed=parsed.seed,
            export_ncnn=parsed.export_ncnn,
            export_engine=parsed.export_engine,
            dynamic_onnx=parsed.dynamic,
            summary_path=parsed.summary,
            skip_small_recall=parsed.skip_small_recall,
            small_recall_max_images=parsed.small_recall_max_images,
        )
    except ImportError:
        print(
            "ERROR: ultralytics is required for training: "
            "pip install ultralytics",
            file=sys.stderr,
        )
        return 2
    except (
        FileNotFoundError,
        OSError,
        RuntimeError,
        ValueError,
    ) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    print(f"Training summary: {summary['summary_path']}")
    print(
        "Metrics: "
        f"mAP50={summary['mAP50']} "
        f"mAP50-95={summary['mAP50-95']} "
        f"precision={summary['precision']} "
        f"recall={summary['recall']} "
        f"small_recall={summary['small_object_recall']}"
    )
    for name, path in summary["artifacts"].items():
        print(f"  {name}: {path}")
    for name, reason in summary["skipped_exports"].items():
        print(f"  skipped {name}: {reason}")
    for name, reason in summary["export_failures"].items():
        print(
            f"  EXPORT FAILED {name}: {reason}",
            file=sys.stderr,
        )

    return 0 if not summary["export_failures"] else 1


if __name__ == "__main__":
    sys.exit(main())
