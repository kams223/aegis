"""Tests for the public-drone dataset preparation and detector toolchain."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vision import benchmark_detector  # noqa: E402
from tools.vision import prepare_dataset  # noqa: E402
from tools.vision import train_detector  # noqa: E402


IMAGE_SIZE = (200, 200)


def _image(path: Path, colour: tuple[int, int, int] = (150, 200, 230)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", IMAGE_SIZE, colour).save(path)


def _label(path: Path, rows: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )


def _box(
    class_id: int,
    x_center: float,
    y_center: float,
    width: float,
    height: float,
) -> str:
    return (
        f"{class_id} {x_center:.6f} {y_center:.6f} "
        f"{width:.6f} {height:.6f}"
    )


def _build_yolo_source(root: Path) -> Path:
    images = root / "images"
    labels = root / "labels"
    images.mkdir(parents=True)
    labels.mkdir(parents=True)

    _image(images / "small.jpg")
    _label(labels / "small.txt", [_box(1, 0.25, 0.25, 0.05, 0.05)])

    _image(images / "quad.jpg")
    _label(labels / "quad.txt", [_box(2, 0.50, 0.50, 0.20, 0.20)])

    _image(images / "large.jpg")
    _label(labels / "large.txt", [_box(1, 0.50, 0.50, 0.50, 0.50)])

    _image(images / "bird_only.jpg")
    _label(labels / "bird_only.txt", [_box(0, 0.50, 0.50, 0.10, 0.10)])

    _image(images / "empty.jpg")  # no label file: background negative

    _image(images / "oob.jpg")
    _label(labels / "oob.txt", [_box(1, 0.50, 0.50, 1.50, 1.00)])

    corrupt = images / "corrupt.jpg"
    corrupt.write_bytes(b"this is not a valid jpeg")

    (root / "data.yaml").write_text(
        (
            "path: .\n"
            "train: images\n"
            "val: images\n"
            "names:\n"
            "  0: bird\n"
            "  1: drone\n"
            "  2: quadcopter\n"
            "  3: person\n"
        ),
        encoding="utf-8",
    )
    return root


def _snapshot(root: Path) -> list[tuple[str, bytes]]:
    ignored = {"dataset.yaml", "dataset_audit.json"}
    return sorted(
        (
            path.relative_to(root).as_posix(),
            path.read_bytes(),
        )
        for path in root.rglob("*")
        if path.is_file() and path.name not in ignored
    )


def test_yolo_normalization_preserves_bird_negatives_and_audits_health(
    tmp_path: Path,
) -> None:
    source = _build_yolo_source(tmp_path / "raw-yolo")
    output = tmp_path / "prepared-yolo"

    result = prepare_dataset.prepare_dataset(
        source,
        output,
        seed=7,
    )
    report = result["report"]

    assert report["images_total"] == 7
    assert report["images_accepted"] == 6
    assert report["images_skipped"] == 1
    assert report["corrupt_images"] == ["images/corrupt.jpg"]
    assert report["drone_boxes"] == 3
    assert report["dropped_bird_boxes"] == 1
    assert report["out_of_bounds_boxes"] == 1
    assert report["negative_images"] == 3
    assert report["bird_only_negatives"] == 1
    assert report["background_negatives"] == 1
    assert report["unlabeled_images"] == 1
    assert report["small_object_distribution"] == {
        "lt_24": 1,
        "24_to_64": 1,
        "gt_64": 1,
    }
    assert report["source_metadata"][0]["drone_class_ids"] == [1, 2]
    assert report["source_metadata"][0]["class_names_source"] == "data.yaml"

    dataset_yaml = output / "dataset.yaml"
    assert dataset_yaml.is_file()
    yaml_text = dataset_yaml.read_text(encoding="utf-8")
    assert "names:\n  0: drone" in yaml_text

    audit_path = output / "dataset_audit.json"
    assert audit_path.is_file()
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["small_object_distribution"]["lt_24"] == 1

    output_images = list((output / "images").rglob("*.jpg"))
    assert len(output_images) == 6
    assert not any(
        "corrupt" in path.name for path in output_images
    )

    label_files = list((output / "labels").rglob("*.txt"))
    assert len(label_files) == 6
    class_ids = {
        line.split()[0]
        for path in label_files
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert class_ids == {"0"}

    empty_labels = [
        path
        for path in label_files
        if not path.read_text(encoding="utf-8").strip()
    ]
    assert len(empty_labels) == 3
    assert any("bird_only" in path.name for path in empty_labels)
    assert any("empty" in path.name for path in empty_labels)
    assert any("oob" in path.name for path in empty_labels)

    # The same inputs and seed produce identical split assignments and labels.
    second_output = tmp_path / "prepared-yolo-2"
    prepare_dataset.prepare_dataset([source], second_output, seed=7)
    assert _snapshot(output) == _snapshot(second_output)


def test_coco_conversion_keeps_bird_hard_negatives_and_missing_images(
    tmp_path: Path,
) -> None:
    source = tmp_path / "raw-coco"
    images = source / "images"
    images.mkdir(parents=True)
    _image(images / "a.jpg")
    _image(images / "b.jpg")
    _image(images / "c.jpg")

    annotations = source / "annotations"
    annotations.mkdir()
    (annotations / "instances.json").write_text(
        json.dumps(
            {
                "images": [
                    {
                        "id": 1,
                        "file_name": "a.jpg",
                        "width": 200,
                        "height": 200,
                    },
                    {
                        "id": 2,
                        "file_name": "b.jpg",
                        "width": 200,
                        "height": 200,
                    },
                    {
                        "id": 3,
                        "file_name": "c.jpg",
                        "width": 200,
                        "height": 200,
                    },
                    {
                        "id": 4,
                        "file_name": "missing.jpg",
                        "width": 200,
                        "height": 200,
                    },
                ],
                "annotations": [
                    {
                        "id": 1,
                        "image_id": 1,
                        "category_id": 2,
                        "bbox": [20, 20, 40, 40],
                    },
                    {
                        "id": 2,
                        "image_id": 1,
                        "category_id": 1,
                        "bbox": [120, 120, 20, 20],
                    },
                    {
                        "id": 3,
                        "image_id": 2,
                        "category_id": 1,
                        "bbox": [50, 50, 30, 30],
                    },
                    {
                        "id": 4,
                        "image_id": 3,
                        "category_id": 3,
                        "bbox": [10, 10, 10, 10],
                    },
                ],
                "categories": [
                    {"id": 1, "name": "bird"},
                    {"id": 2, "name": "drone"},
                    {"id": 3, "name": "uav"},
                ],
            }
        ),
        encoding="utf-8",
    )

    output = tmp_path / "prepared-coco"
    result = prepare_dataset.prepare_dataset([source], output)
    report = result["report"]

    assert report["images_total"] == 4
    assert report["images_accepted"] == 3
    assert report["images_skipped"] == 1
    assert report["missing_images"] == ["missing.jpg"]
    assert report["drone_boxes"] == 2
    assert report["dropped_bird_boxes"] == 2
    assert report["negative_images"] == 1
    assert report["bird_only_negatives"] == 1
    assert report["small_object_distribution"] == {
        "lt_24": 1,
        "24_to_64": 1,
        "gt_64": 0,
    }
    assert report["source_metadata"][0]["annotation_format"] == "coco"

    label_files = list((output / "labels").rglob("*.txt"))
    assert len(label_files) == 3
    for path in label_files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                assert line.startswith("0 ")
    assert sum(
        not path.read_text(encoding="utf-8").strip()
        for path in label_files
    ) == 1
    assert any(
        "b" in path.name
        for path in label_files
        if not path.read_text(encoding="utf-8").strip()
    )


def test_video_cli_flags_and_positive_prefix_defaults() -> None:
    defaults = prepare_dataset.parse_arguments([])
    assert defaults.video_stride == 10
    assert defaults.max_videos is None
    assert defaults.positive_prefixes == "V_DRONE,IR_DRONE"

    prefixes = prepare_dataset._parse_positive_prefixes(
        defaults.positive_prefixes
    )
    assert prepare_dataset._video_is_positive(
        Path("V_DRONE_001.mp4"), prefixes
    )
    assert prepare_dataset._video_is_positive(
        Path("IR_DRONE_001.mp4"), prefixes
    )
    assert not prepare_dataset._video_is_positive(
        Path("V_BIRD_001.mp4"), prefixes
    )

    custom = prepare_dataset.parse_arguments(
        [
            "data/datasets/video",
            "--video-stride",
            "5",
            "--max-videos",
            "3",
            "--positive-prefixes",
            "V_DRONE,CUSTOM_DRONE",
        ]
    )
    assert custom.video_stride == 5
    assert custom.max_videos == 3
    assert custom.positive_prefixes == "V_DRONE,CUSTOM_DRONE"


def test_mat_label_parser_reads_numeric_and_groundtruth_cells() -> None:
    numeric = np.array(
        [[8.0, 8.0, 16.0, 12.0], [0.0, 0.0, 0.0, 0.0]]
    )
    frames = prepare_dataset._frames_from_label_data(numeric)
    assert frames == [
        [(8.0, 8.0, 16.0, 12.0)],
        [],
    ]

    label_data = np.empty((2, 2), dtype=object)
    bird = np.array([[1.0, 1.0, 4.0, 4.0]])
    drone = np.array([[8.0, 8.0, 16.0, 12.0]])
    for row in range(2):
        label_data[row, 0] = bird
        label_data[row, 1] = drone.copy()

    selected = prepare_dataset._frames_from_label_data(
        label_data, ["bird", "drone"]
    )
    assert selected == [
        [(8.0, 8.0, 16.0, 12.0)],
        [(8.0, 8.0, 16.0, 12.0)],
    ]

    row_frames = np.empty((1, 3), dtype=object)
    for column in range(3):
        row_frames[0, column] = np.array(
            [[8.0, 8.0, 16.0, 12.0]]
        )
    assert prepare_dataset._frames_from_label_data(
        row_frames, frame_count=3
    ) == [
        [(8.0, 8.0, 16.0, 12.0)],
        [(8.0, 8.0, 16.0, 12.0)],
        [(8.0, 8.0, 16.0, 12.0)],
    ]

    document_frames = prepare_dataset._frames_from_mat_document(
        {
            "__header__": np.array([1]),
            "someBoxes": np.array(
                [[8.0, 8.0, 16.0, 12.0]]
            ),
        }
    )
    assert document_frames == [[(8.0, 8.0, 16.0, 12.0)]]

    ground_truth_frames = prepare_dataset._frames_from_mat_document(
        {
            "groundTruth": {
                "LabelData": np.array(
                    [[8.0, 8.0, 16.0, 12.0]]
                ),
                "TimeStamps": np.array([[0.0]]),
            }
        }
    )
    assert ground_truth_frames == [[(8.0, 8.0, 16.0, 12.0)]]


def test_mp4_mat_pairs_extract_positive_and_hard_negative_frames(
    tmp_path: Path,
) -> None:
    pytest.importorskip("scipy")
    from scipy.io import savemat

    cv2 = pytest.importorskip("cv2")

    source = tmp_path / "Data" / "Video_V"
    source.mkdir(parents=True)
    frame_count = 5
    width, height = 64, 48
    boxes_by_stem = {
        "V_DRONE_001": np.array(
            [[8.0, 8.0, 16.0, 12.0]] * frame_count
        ),
        "V_BIRD_001": np.array(
            [[20.0, 12.0, 8.0, 6.0]] * frame_count
        ),
    }

    for stem, boxes in boxes_by_stem.items():
        video_path = source / f"{stem}.mp4"
        writer = cv2.VideoWriter(
            str(video_path),
            cv2.VideoWriter_fourcc(*"mp4v"),
            10.0,
            (width, height),
        )
        if not writer.isOpened():
            writer.release()
            pytest.skip("OpenCV MP4 writer is unavailable")

        for index in range(frame_count):
            frame = np.zeros((height, width, 3), dtype=np.uint8)
            frame[:] = (180, 205, 230)
            if stem.startswith("V_DRONE"):
                cv2.rectangle(
                    frame,
                    (8, 8),
                    (24, 20),
                    (30, 30, 30),
                    -1,
                )
            else:
                cv2.ellipse(
                    frame,
                    (24, 15),
                    (4, 3),
                    0,
                    0,
                    360,
                    (30, 30, 30),
                    -1,
                )
            writer.write(frame)
        writer.release()

        savemat(
            str(source / f"{stem}_LABELS.mat"),
            {
                "groundTruth": {
                    "LabelData": boxes,
                    "TimeStamps": np.arange(
                        frame_count, dtype=float
                    ).reshape(-1, 1),
                }
            },
        )

    output = tmp_path / "prepared-video"
    result = prepare_dataset.prepare_dataset(
        source,
        output,
        video_stride=2,
        positive_prefixes="V_DRONE",
    )
    report = result["report"]

    assert report["videos_total"] == 2
    assert report["videos_selected"] == 2
    assert report["videos_processed"] == 2
    assert report["videos_skipped"] == 0
    assert report["video_frames_sampled"] == 6
    assert report["video_positive_frames"] == 3
    assert report["video_negative_frames"] == 3
    assert report["drone_boxes"] == 3
    assert report["negative_images"] == 3
    assert report["background_negatives"] == 3
    assert report["out_of_bounds_boxes"] == 0
    assert report["video_settings"] == {
        "video_stride": 2,
        "max_videos": None,
        "positive_prefixes": ["V_DRONE"],
    }

    labels = list((output / "labels").rglob("*.txt"))
    assert len(labels) == 6
    positive_labels = [
        path for path in labels if "V_DRONE_001" in path.name
    ]
    negative_labels = [
        path for path in labels if "V_BIRD_001" in path.name
    ]
    assert len(positive_labels) == 3
    assert len(negative_labels) == 3
    assert all(
        not path.read_text(encoding="utf-8").strip()
        for path in negative_labels
    )

    for path in positive_labels:
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        parts = lines[0].split()
        assert parts[0] == "0"
        assert float(parts[1]) == pytest.approx(0.25)
        assert float(parts[2]) == pytest.approx(14.0 / 48.0, abs=1e-5)
        assert float(parts[3]) == pytest.approx(0.25)
        assert float(parts[4]) == pytest.approx(0.25)


def test_yolo_class_name_fallback_accepts_inline_lists() -> None:
    assert prepare_dataset._fallback_yaml_names(
        "names: [bird, drone]\n"
    ) == {0: "bird", 1: "drone"}
    assert prepare_dataset._fallback_yaml_names(
        "names:\n- bird\n- drone\n"
    ) == {0: "bird", 1: "drone"}


def test_synthetic_smoke_without_output_uses_a_temporary_directory(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = prepare_dataset.main(
        ["--synthetic-smoke", "--json"]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    output = Path(payload["output"])
    try:
        assert output.is_dir()
        assert (output / "dataset.yaml").is_file()
        assert payload["report"]["synthetic_smoke"] is True
    finally:
        shutil.rmtree(output, ignore_errors=True)


def test_synthetic_smoke_cli_creates_ready_dataset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "smoke-dataset"
    exit_code = prepare_dataset.main(
        [
            "--synthetic-smoke",
            "--output",
            str(output),
            "--json",
        ]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    report = payload["report"]

    assert report["synthetic_smoke"] is True
    assert report["images_accepted"] == 12
    assert report["bird_only_negatives"] >= 1
    assert (output / "dataset.yaml").is_file()
    assert (output / "dataset_audit.json").is_file()


class _FakeValidation:
    results_dict = {
        "metrics/mAP50(B)": 0.91,
        "metrics/mAP50-95(B)": 0.63,
        "metrics/precision(B)": 0.88,
        "metrics/recall(B)": 0.77,
    }


class _FakeModel:
    def __init__(self, model_path: str) -> None:
        self.model_path = Path(model_path)
        self.train_kwargs: dict | None = None
        self.export_calls: list[dict] = []
        self.trainer = None

    def train(self, **kwargs):
        self.train_kwargs = kwargs
        save_dir = Path(kwargs["project"]) / kwargs["name"]
        best = save_dir / "weights" / "best.pt"
        best.parent.mkdir(parents=True, exist_ok=True)
        best.write_bytes(b"fake-checkpoint")
        self.trainer = SimpleNamespace(
            save_dir=save_dir,
            best=best,
        )
        return None

    def val(self, **kwargs):
        return _FakeValidation()

    def export(self, format: str, imgsz: int, **kwargs):
        self.export_calls.append(
            {"format": format, "imgsz": imgsz, **kwargs}
        )
        if format == "onnx":
            target = self.model_path.with_suffix(".onnx")
            target.write_bytes(b"onnx")
            return str(target)
        if format == "ncnn":
            target = self.model_path.parent / (
                self.model_path.stem + "_ncnn_model"
            )
            target.mkdir(parents=True, exist_ok=True)
            return str(target)
        if format == "engine":
            target = self.model_path.with_suffix(".engine")
            target.write_bytes(b"engine")
            return str(target)
        raise AssertionError(f"unexpected format {format}")


def test_training_wrapper_applies_small_object_recipe_and_exports(
    tmp_path: Path,
) -> None:
    data_yaml = tmp_path / "dataset.yaml"
    data_yaml.write_text("names: {0: drone}\n", encoding="utf-8")

    instances: list[_FakeModel] = []

    def factory(model_path: str) -> _FakeModel:
        instance = _FakeModel(model_path)
        instances.append(instance)
        return instance

    summary_path = tmp_path / "metrics_summary.json"
    summary = train_detector.train_detector(
        data=data_yaml,
        model="yolo11n.pt",
        imgsz=640,
        epochs=3,
        device="cpu",
        project=tmp_path / "runs",
        name="smoke",
        export_engine=True,
        cuda_available=False,
        skip_small_recall=True,
        summary_path=summary_path,
        yolo_factory=factory,
    )

    assert len(instances) == 2
    train_kwargs = instances[0].train_kwargs
    assert train_kwargs is not None
    assert train_kwargs["mosaic"] == 1.0
    assert train_kwargs["scale"] == 0.5
    assert train_kwargs["copy_paste"] == 0.15
    assert train_kwargs["hsv_v"] == 0.4
    assert train_kwargs["epochs"] == 3
    assert train_kwargs["imgsz"] == 640
    assert train_kwargs["data"] == str(data_yaml)

    assert summary["mAP50"] == pytest.approx(0.91)
    assert summary["mAP50-95"] == pytest.approx(0.63)
    assert summary["precision"] == pytest.approx(0.88)
    assert summary["recall"] == pytest.approx(0.77)
    assert summary["artifacts"]["best"].endswith("best.pt")
    assert summary["artifacts"]["onnx"].endswith("best.onnx")
    assert summary["export_options"]["onnx_opset"] == 17
    assert instances[1].export_calls[0]["opset"] == 17
    assert summary["skipped_exports"]["engine"] == (
        "CUDA is not available on this host"
    )
    assert summary_path.is_file()
    persisted = json.loads(
        summary_path.read_text(encoding="utf-8")
    )
    assert persisted["mAP50"] == pytest.approx(0.91)


def test_synthetic_smoke_training_export_skips_without_ultralytics(
    tmp_path: Path,
) -> None:
    pytest.importorskip("ultralytics")
    pytest.importorskip("onnx")

    output = tmp_path / "prepared"
    prepare_dataset.prepare_dataset(
        [],
        output,
        synthetic_smoke=True,
    )
    summary_path = tmp_path / "smoke_summary.json"
    exit_code = train_detector.main(
        [
            "--data",
            str(output / "dataset.yaml"),
            "--model",
            "yolo11n.yaml",
            "--imgsz",
            "64",
            "--epochs",
            "1",
            "--batch",
            "2",
            "--workers",
            "0",
            "--device",
            "cpu",
            "--project",
            str(tmp_path / "runs"),
            "--name",
            "smoke",
            "--summary",
            str(summary_path),
            "--skip-small-recall",
        ]
    )

    assert exit_code == 0
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["status"] == "completed"
    assert summary["artifacts"]["onnx"].endswith("best.onnx")


def test_export_artifacts_builds_ncnn_and_cuda_engine_paths(
    tmp_path: Path,
) -> None:
    model = _FakeModel(str(tmp_path / "best.pt"))
    result = train_detector.export_artifacts(
        model,
        imgsz=640,
        export_ncnn=True,
        export_engine=True,
        cuda_available=True,
    )
    assert result["artifacts"]["onnx"].endswith("best.onnx")
    assert result["artifacts"]["ncnn"].endswith("best_ncnn_model")
    assert result["artifacts"]["engine"].endswith("best.engine")
    assert result["failures"] == {}
    assert result["skipped"] == {}


class _FakeXYXY:
    def __init__(self, rows: list[list[float]]) -> None:
        self._rows = rows

    def tolist(self) -> list[list[float]]:
        return list(self._rows)


class _FakePredictionModel:
    def predict(self, **kwargs):
        return [
            SimpleNamespace(
                boxes=SimpleNamespace(
                    xyxy=_FakeXYXY([[45.0, 45.0, 55.0, 55.0]])
                )
            )
        ]


def test_small_object_recall_matches_small_validation_boxes(
    tmp_path: Path,
) -> None:
    root = tmp_path / "mini"
    _image(root / "images" / "val" / "frame.jpg")
    _label(
        root / "labels" / "val" / "frame.txt",
        [_box(0, 0.25, 0.25, 0.05, 0.05)],
    )
    data_yaml = root / "dataset.yaml"
    data_yaml.write_text(
        (
            f"path: {root.as_posix()}\n"
            "val: images/val\n"
            "names:\n"
            "  0: drone\n"
        ),
        encoding="utf-8",
    )

    recall = train_detector.compute_small_object_recall(
        _FakePredictionModel(),
        data_yaml,
        imgsz=640,
        device="cpu",
        max_images=10,
    )
    assert recall == pytest.approx(1.0)


def test_training_wrapper_reads_small_object_recall_when_supplied() -> None:
    validation = SimpleNamespace(
        results_dict={"metrics/recall_small(B)": 0.42}
    )
    assert train_detector.small_recall_from_results(validation) == (
        pytest.approx(0.42)
    )


def _manifest(fps: float, stable: int, total: int) -> dict:
    return {
        "performance": {
            "processing_metrics": {
                "results": {"average_processing_fps": fps}
            },
            "quality_counts": {
                "stable": stable,
                "tentative": 0,
                "weak": max(0, total - stable),
                "total": total,
            },
        }
    }


def test_benchmark_regression_gate_uses_fps_and_stability() -> None:
    baseline = _manifest(fps=30.0, stable=8, total=10)
    same = _manifest(fps=29.0, stable=8, total=10)
    passed = benchmark_detector.compare_manifest_regressions(
        baseline,
        same,
        max_fps_drop_pct=10.0,
        max_stability_drop_pct=5.0,
    )
    assert passed["passed"] is True
    assert passed["missing_metrics"] == []

    fps_regression = benchmark_detector.compare_manifest_regressions(
        baseline,
        _manifest(fps=20.0, stable=8, total=10),
        max_fps_drop_pct=10.0,
    )
    assert fps_regression["passed"] is False
    assert [item["name"] for item in fps_regression["regressions"]] == [
        "average_processing_fps"
    ]
    assert fps_regression["regressions"][0]["drop_pct"] == pytest.approx(
        33.333, abs=0.01
    )

    stability_regression = benchmark_detector.compare_manifest_regressions(
        baseline,
        _manifest(fps=30.0, stable=6, total=10),
        max_stability_drop_pct=5.0,
    )
    assert stability_regression["passed"] is False
    assert [item["name"] for item in stability_regression["regressions"]] == [
        "stable_track_ratio"
    ]
    assert stability_regression["regressions"][0]["drop_pct"] == pytest.approx(
        25.0
    )

    missing = benchmark_detector.compare_manifest_regressions(
        {},
        _manifest(fps=30.0, stable=8, total=10),
    )
    assert missing["passed"] is False
    assert missing["missing_metrics"] == [
        "average_processing_fps",
        "stable_track_ratio",
    ]


def test_benchmark_cli_compares_existing_manifests(
    tmp_path: Path,
) -> None:
    model = tmp_path / "best.onnx"
    model.write_bytes(b"model")
    baseline = tmp_path / "baseline.json"
    candidate = tmp_path / "candidate.json"
    baseline.write_text(
        json.dumps(_manifest(fps=30.0, stable=8, total=10)),
        encoding="utf-8",
    )
    candidate.write_text(
        json.dumps(_manifest(fps=29.0, stable=8, total=10)),
        encoding="utf-8",
    )
    output = tmp_path / "benchmark.json"

    exit_code = benchmark_detector.main(
        [
            str(model),
            "--skip-latency",
            "--baseline",
            str(baseline),
            "--candidate-manifest",
            str(candidate),
            "--output",
            str(output),
        ]
    )
    assert exit_code == 0
    benchmark = json.loads(output.read_text(encoding="utf-8"))
    assert benchmark["passed"] is True
    assert benchmark["latency"] is None
    assert benchmark["pipeline"]["comparison"]["passed"] is True
    assert benchmark["pipeline"]["candidate_manifest"] == str(candidate)

    regressed_candidate = tmp_path / "regressed.json"
    regressed_candidate.write_text(
        json.dumps(_manifest(fps=18.0, stable=5, total=10)),
        encoding="utf-8",
    )
    regressed_exit = benchmark_detector.main(
        [
            "--model",
            str(model),
            "--skip-latency",
            "--baseline",
            str(baseline),
            "--candidate-manifest",
            str(regressed_candidate),
            "--output",
            str(tmp_path / "regressed-benchmark.json"),
        ]
    )
    assert regressed_exit == 1


def test_benchmark_latency_summary_and_callback_measurement(
    tmp_path: Path,
) -> None:
    summary = benchmark_detector.summarize_latency([10, 20, 30, 40, 50])
    assert summary["mean_ms"] == pytest.approx(30.0)
    assert summary["p95_ms"] == pytest.approx(50.0)
    assert summary["fps"] == pytest.approx(1000.0 / 30.0, rel=1e-3)

    image = tmp_path / "frame.jpg"
    _image(image)
    calls: list[Path] = []

    def predict(path: Path) -> None:
        calls.append(path)

    measured = benchmark_detector.measure_latency(
        predict,
        [image],
        warmup=2,
        iterations=3,
    )
    assert len(calls) == 5
    assert measured["latency"]["samples"] == 3
    assert measured["latency"]["mean_ms"] >= 0.0
    assert measured["iterations"] == 3


def test_benchmark_latency_wrapper_returns_flat_host_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "best.onnx"
    model.write_bytes(b"model")
    image = tmp_path / "frame.jpg"
    _image(image)

    monkeypatch.setattr(
        benchmark_detector,
        "_load_predictor",
        lambda *args, **kwargs: (
            lambda path: None,
            None,
        ),
    )
    measured = benchmark_detector.benchmark_latency(
        model,
        [image],
        imgsz=320,
        warmup=0,
        iterations=2,
    )
    assert measured["format"] == "onnx"
    assert measured["images"] == 1
    assert measured["mean_ms"] >= 0.0
    assert measured["p95_ms"] >= measured["mean_ms"]
    assert measured["fps"] >= 0.0

    latency = benchmark_detector.measure_inference_latency
    assert latency is benchmark_detector.benchmark_latency


def test_benchmark_builds_candidate_pipeline_config(
    tmp_path: Path,
) -> None:
    base_config = tmp_path / "pipeline.json"
    base_config.write_text(
        json.dumps(
            {
                "input": {"video_path": "old.mp4"},
                "model": {
                    "model_path": "old.pt",
                    "tracker_config": "bytetrack.yaml",
                    "confidence_threshold": 0.35,
                    "image_size": 640,
                    "device": "cpu",
                },
                "output": {
                    "video_path": "old-out.mp4",
                    "observations_path": "old.csv",
                    "summaries_path": "old-summaries.csv",
                    "quality_path": "old-quality.csv",
                },
                "quality": {
                    "minimum_stable_observations": 5,
                    "minimum_stable_duration": 0.2,
                    "minimum_stable_confidence": 0.5,
                },
            }
        ),
        encoding="utf-8",
    )
    video = tmp_path / "validation.mp4"
    video.write_bytes(b"video")
    model = tmp_path / "best.onnx"
    model.write_bytes(b"model")
    workdir = tmp_path / "work"

    candidate = benchmark_detector.build_candidate_pipeline_config(
        base_config,
        candidate_model=model,
        video=video,
        workdir=workdir,
        device="cpu",
        imgsz=320,
    )
    loaded = json.loads(candidate.read_text(encoding="utf-8"))
    assert loaded["model"]["model_path"] == str(model.resolve())
    assert loaded["input"]["video_path"] == str(video.resolve())
    assert loaded["model"]["image_size"] == 320
    assert loaded["output"]["quality_path"] == str(
        workdir / "track_quality.csv"
    )
    assert loaded["output"]["database_path"] == str(
        workdir / "world_model.sqlite3"
    )
    assert len(set(loaded["output"].values())) == 6
