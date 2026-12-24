"""Benchmark detector latency and guard Aegis pipeline regressions.

Latency mode times real Ultralytics inference for .pt/.onnx weights on one
or more images.  The optional pipeline mode builds a candidate pipeline
configuration, runs ``aegis.pipeline.run_pipeline`` on a validation video,
and compares the resulting manifest against a baseline manifest.  The
regression gate uses track-stability ratio (stable / total tracks) and
average processing FPS.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence


IMAGE_SUFFIXES = frozenset(
    {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}
)
DEFAULT_IMGSZ = 640
DEFAULT_WARMUP = 3
DEFAULT_ITERATIONS = 20
DEFAULT_FPS_DROP_PCT = 10.0
DEFAULT_STABILITY_DROP_PCT = 5.0
REPO_ROOT = Path(__file__).resolve().parents[2]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def discover_images(source: Path) -> list[Path]:
    """Return deterministic image paths from one file or directory."""

    source = Path(source)
    if source.is_file():
        if source.suffix.lower() not in IMAGE_SUFFIXES:
            raise ValueError(f"not an image file: {source}")
        return [source]
    if not source.is_dir():
        raise FileNotFoundError(f"image source not found: {source}")

    images = sorted(
        path
        for path in source.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    )
    if not images:
        raise ValueError(f"no images found under {source}")
    return images


def summarize_latency(times_ms: Sequence[float]) -> dict[str, float]:
    """Summarize per-inference timings."""

    if not times_ms:
        raise ValueError("at least one latency sample is required")
    ordered = sorted(float(value) for value in times_ms)
    mean_ms = sum(ordered) / len(ordered)
    rank = max(0, math.ceil(0.95 * len(ordered)) - 1)
    p95_ms = ordered[rank]
    return {
        "mean_ms": round(mean_ms, 3),
        "p95_ms": round(p95_ms, 3),
        "fps": round(1000.0 / mean_ms, 3) if mean_ms > 0 else 0.0,
        "samples": len(ordered),
    }


def measure_latency(
    predict: Callable[[Path], Any],
    images: Sequence[Path],
    *,
    warmup: int = DEFAULT_WARMUP,
    iterations: int = DEFAULT_ITERATIONS,
    synchronize: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Time a per-image prediction callback, cycling through images."""

    if not images:
        raise ValueError("at least one benchmark image is required")
    if iterations <= 0:
        raise ValueError("iterations must be positive")
    if warmup < 0:
        raise ValueError("warmup cannot be negative")

    ordered_images = list(images)
    for index in range(warmup):
        if synchronize is not None:
            synchronize()
        predict(ordered_images[index % len(ordered_images)])

    samples: list[float] = []
    for index in range(iterations):
        image = ordered_images[index % len(ordered_images)]
        if synchronize is not None:
            synchronize()
        started = time.perf_counter()
        predict(image)
        if synchronize is not None:
            synchronize()
        samples.append((time.perf_counter() - started) * 1000.0)

    return {
        "latency": summarize_latency(samples),
        "warmup": warmup,
        "iterations": iterations,
        "images": len(ordered_images),
    }


def _cuda_synchronize(device: str | None) -> Callable[[], Any] | None:
    if not device or str(device).lower() in {"cpu", "mps"}:
        return None
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            return torch.cuda.synchronize
    except Exception:
        pass
    return None


def _load_predictor(
    model_path: Path,
    *,
    imgsz: int,
    device: str | None,
) -> tuple[Callable[[Path], Any], Callable[[], Any] | None]:
    from ultralytics import YOLO  # type: ignore[import-not-found]

    model = YOLO(str(model_path))

    def predict(image: Path) -> Any:
        return model.predict(
            source=str(image),
            imgsz=int(imgsz),
            device=device,
            verbose=False,
        )

    return predict, _cuda_synchronize(device)


def benchmark_latency(
    model_path: Path,
    images: Sequence[Path],
    *,
    imgsz: int = DEFAULT_IMGSZ,
    device: str | None = None,
    warmup: int = DEFAULT_WARMUP,
    iterations: int = DEFAULT_ITERATIONS,
) -> dict[str, Any]:
    model_path = Path(model_path)
    if not model_path.is_file():
        raise FileNotFoundError(f"model not found: {model_path}")
    if model_path.suffix.lower() not in {".pt", ".onnx", ".engine"}:
        raise ValueError(
            "latency benchmark supports .pt, .onnx, or .engine weights"
        )

    predict, synchronize = _load_predictor(
        model_path,
        imgsz=imgsz,
        device=device,
    )
    measured = measure_latency(
        predict,
        images,
        warmup=warmup,
        iterations=iterations,
        synchronize=synchronize,
    )
    return {
        **measured["latency"],
        "warmup": measured["warmup"],
        "iterations": measured["iterations"],
        "images": measured["images"],
        "model": str(model_path),
        "format": model_path.suffix.lower().lstrip("."),
        "imgsz": int(imgsz),
        "device": device or "auto",
        "model_sha256": sha256_file(model_path),
    }


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def manifest_metrics(manifest: dict[str, Any]) -> dict[str, Any]:
    """Extract FPS and stable-track ratio from an Aegis run manifest."""

    performance = manifest.get("performance", {})
    if not isinstance(performance, dict):
        performance = {}
    processing = performance.get("processing_metrics", {})
    if not isinstance(processing, dict):
        processing = {}
    results = processing.get("results", {})
    if not isinstance(results, dict):
        results = {}
    quality = performance.get("quality_counts", {})
    if not isinstance(quality, dict):
        quality = {}

    fps = _number(results.get("average_processing_fps"))
    stable = _number(quality.get("stable"))
    total = _number(quality.get("total"))
    stable_ratio = (
        stable / total
        if stable is not None and total is not None and total > 0.0
        else None
    )

    return {
        "average_processing_fps": fps,
        "stable_tracks": None if stable is None else int(stable),
        "total_tracks": None if total is None else int(total),
        "stable_track_ratio": stable_ratio,
    }


def _regression_comparison(
    *,
    name: str,
    baseline: float | None,
    candidate: float | None,
    threshold_pct: float,
    higher_is_better: bool,
) -> dict[str, Any]:
    if baseline is None or candidate is None:
        return {
            "name": name,
            "available": False,
            "baseline": baseline,
            "candidate": candidate,
            "threshold_pct": threshold_pct,
            "higher_is_better": higher_is_better,
            "regressed": False,
            "drop_pct": None,
        }

    if higher_is_better:
        drop_pct = (
            ((baseline - candidate) / baseline) * 100.0
            if baseline > 0.0
            else 0.0
        )
        regressed = baseline > 0.0 and drop_pct > threshold_pct
    else:
        drop_pct = (
            ((candidate - baseline) / abs(baseline)) * 100.0
            if baseline != 0.0
            else 0.0
        )
        regressed = baseline != 0.0 and drop_pct > threshold_pct

    return {
        "name": name,
        "available": True,
        "baseline": baseline,
        "candidate": candidate,
        "threshold_pct": threshold_pct,
        "higher_is_better": higher_is_better,
        "regressed": bool(regressed),
        "drop_pct": round(drop_pct, 3),
    }


def compare_manifest_regressions(
    baseline_manifest: dict[str, Any],
    candidate_manifest: dict[str, Any],
    *,
    max_fps_drop_pct: float = DEFAULT_FPS_DROP_PCT,
    max_stability_drop_pct: float = DEFAULT_STABILITY_DROP_PCT,
) -> dict[str, Any]:
    """Compare FPS and track stability; fail closed on missing metrics."""

    if not math.isfinite(max_fps_drop_pct) or max_fps_drop_pct < 0.0:
        raise ValueError("max_fps_drop_pct must be finite and non-negative")
    if (
        not math.isfinite(max_stability_drop_pct)
        or max_stability_drop_pct < 0.0
    ):
        raise ValueError(
            "max_stability_drop_pct must be finite and non-negative"
        )

    baseline = manifest_metrics(baseline_manifest)
    candidate = manifest_metrics(candidate_manifest)

    fps_comparison = _regression_comparison(
        name="average_processing_fps",
        baseline=baseline["average_processing_fps"],
        candidate=candidate["average_processing_fps"],
        threshold_pct=float(max_fps_drop_pct),
        higher_is_better=True,
    )
    stability_comparison = _regression_comparison(
        name="stable_track_ratio",
        baseline=baseline["stable_track_ratio"],
        candidate=candidate["stable_track_ratio"],
        threshold_pct=float(max_stability_drop_pct),
        higher_is_better=True,
    )

    comparisons = {
        "average_processing_fps": fps_comparison,
        "stable_track_ratio": stability_comparison,
    }
    regressions = [
        comparison
        for comparison in comparisons.values()
        if comparison["regressed"]
    ]
    missing = [
        comparison["name"]
        for comparison in comparisons.values()
        if not comparison["available"]
    ]

    return {
        "baseline_run_id": baseline_manifest.get("run_id"),
        "candidate_run_id": candidate_manifest.get("run_id"),
        "baseline": baseline,
        "candidate": candidate,
        "thresholds": {
            "max_fps_drop_pct": float(max_fps_drop_pct),
            "max_stability_drop_pct": float(
                max_stability_drop_pct
            ),
        },
        "comparisons": comparisons,
        "regressions": regressions,
        "missing_metrics": missing,
        "passed": not regressions and not missing,
    }


# Friendly aliases for callers that compare manifests directly.
compare_manifests = compare_manifest_regressions
measure_inference_latency = benchmark_latency


def build_candidate_pipeline_config(
    base_config_path: Path,
    *,
    candidate_model: Path,
    video: Path,
    workdir: Path,
    device: str | None = None,
    imgsz: int | None = None,
    confidence: float | None = None,
) -> Path:
    """Write a pipeline config that keeps all candidate outputs in workdir."""

    base_config_path = Path(base_config_path)
    video = Path(video)
    workdir = Path(workdir)
    candidate_model = Path(candidate_model)
    if not base_config_path.is_file():
        raise FileNotFoundError(
            f"pipeline configuration not found: {base_config_path}"
        )
    if not video.is_file():
        raise FileNotFoundError(f"validation video not found: {video}")
    if not candidate_model.is_file():
        raise FileNotFoundError(
            f"candidate model not found: {candidate_model}"
        )

    config = json.loads(
        base_config_path.read_text(encoding="utf-8")
    )
    if not isinstance(config, dict):
        raise ValueError("pipeline configuration root must be an object")
    input_config = config.setdefault("input", {})
    model_config = config.setdefault("model", {})
    output_config = config.setdefault("output", {})
    if not all(
        isinstance(section, dict)
        for section in (input_config, model_config, output_config)
    ):
        raise ValueError(
            "pipeline configuration sections must be objects"
        )

    workdir.mkdir(parents=True, exist_ok=True)
    input_config["video_path"] = str(video.resolve())
    model_config["model_path"] = str(candidate_model.resolve())
    if device is not None:
        model_config["device"] = str(device)
    if imgsz is not None:
        model_config["image_size"] = int(imgsz)
    if confidence is not None:
        model_config["confidence_threshold"] = float(confidence)

    output_config.update(
        {
            "video_path": str(workdir / "tracked_output.mp4"),
            "observations_path": str(workdir / "track_observations.csv"),
            "summaries_path": str(workdir / "track_summaries.csv"),
            "quality_path": str(workdir / "track_quality.csv"),
            "processing_metrics_path": str(
                workdir / "processing_metrics.json"
            ),
            "database_path": str(workdir / "world_model.sqlite3"),
        }
    )

    config_path = workdir / "pipeline.json"
    config_path.write_text(
        json.dumps(config, indent=2) + "\n",
        encoding="utf-8",
    )
    return config_path


def run_pipeline(
    config_path: Path,
    *,
    workdir: Path,
    timeout_s: float = 1800.0,
) -> dict[str, Any]:
    """Run the Aegis pipeline CLI and locate its candidate manifest."""

    config_path = Path(config_path)
    workdir = Path(workdir)
    environment = os.environ.copy()
    src_directory = str(REPO_ROOT / "src")
    existing = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = (
        src_directory + os.pathsep + existing
        if existing
        else src_directory
    )
    environment["PYTHONUTF8"] = "1"

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "aegis.pipeline.run_pipeline",
            "--config",
            str(config_path),
        ],
        cwd=str(REPO_ROOT),
        env=environment,
        capture_output=True,
        text=True,
        timeout=float(timeout_s),
        check=False,
    )
    manifest_path = workdir / "aegis_run_manifest.json"
    return {
        "command": [
            sys.executable,
            "-m",
            "aegis.pipeline.run_pipeline",
            "--config",
            str(config_path),
        ],
        "exit_code": int(completed.returncode),
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "manifest_path": str(manifest_path),
    }


def _read_manifest(path: Path) -> dict[str, Any]:
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"manifest root must be an object: {path}")
    return loaded


def parse_arguments(
    arguments: list[str] | None = None,
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark detector inference latency and optionally gate an "
            "Aegis pipeline run against a baseline manifest."
        )
    )
    parser.add_argument(
        "model",
        nargs="?",
        type=Path,
        help="Candidate .pt, .onnx, or .engine weights.",
    )
    parser.add_argument(
        "--model",
        "--weights",
        dest="model_option",
        type=Path,
        help="Candidate weights; alternative to the positional argument.",
    )
    parser.add_argument(
        "--images",
        "--image-dir",
        "--images-dir",
        dest="images",
        type=Path,
        help="Image file or directory used for latency measurement.",
    )
    parser.add_argument("--imgsz", type=int, default=DEFAULT_IMGSZ)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--warmup", type=int, default=DEFAULT_WARMUP)
    parser.add_argument(
        "--iterations",
        type=int,
        default=DEFAULT_ITERATIONS,
    )
    parser.add_argument(
        "--skip-latency",
        action="store_true",
        help="Skip model loading; useful for manifest-only comparisons.",
    )
    parser.add_argument(
        "--video",
        "--validation-video",
        dest="video",
        type=Path,
        help="Validation video for an optional Aegis pipeline run.",
    )
    parser.add_argument(
        "--run-pipeline",
        action="store_true",
        help="Require and run the Aegis pipeline on --video.",
    )
    parser.add_argument(
        "--pipeline-config",
        type=Path,
        default=Path("configs/pipeline.json"),
    )
    parser.add_argument(
        "--candidate-manifest",
        type=Path,
        help="Use an already-produced candidate manifest instead of running.",
    )
    parser.add_argument(
        "--baseline",
        "--baseline-manifest",
        dest="baseline",
        type=Path,
        help="Baseline aegis_run_manifest.json for the regression gate.",
    )
    parser.add_argument(
        "--workdir",
        type=Path,
        help="Directory for candidate pipeline outputs.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=1800.0,
        help="Subprocess timeout for the optional pipeline run.",
    )
    parser.add_argument(
        "--max-fps-drop-pct",
        "--max-fps-regression-pct",
        dest="max_fps_drop_pct",
        type=float,
        default=DEFAULT_FPS_DROP_PCT,
    )
    parser.add_argument(
        "--max-stability-drop-pct",
        "--max-stability-regression-pct",
        dest="max_stability_drop_pct",
        type=float,
        default=DEFAULT_STABILITY_DROP_PCT,
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Benchmark JSON output path.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the benchmark summary as JSON.",
    )
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    parsed = parse_arguments(arguments)
    if parsed.model is not None and parsed.model_option is not None:
        print(
            "ERROR: pass the model either positionally or with --model, "
            "not both",
            file=sys.stderr,
        )
        return 2
    selected_model = parsed.model or parsed.model_option
    if selected_model is None:
        print("ERROR: a candidate model is required", file=sys.stderr)
        return 2
    model = Path(selected_model)
    if not model.is_file():
        print(f"ERROR: model not found: {model}", file=sys.stderr)
        return 2

    if parsed.candidate_manifest and parsed.video:
        print(
            "ERROR: use either --video or --candidate-manifest, not both",
            file=sys.stderr,
        )
        return 2
    if parsed.run_pipeline and parsed.video is None:
        print(
            "ERROR: --run-pipeline requires --video",
            file=sys.stderr,
        )
        return 2
    if parsed.video is None and parsed.candidate_manifest is None and (
        parsed.baseline is not None
    ):
        print(
            "ERROR: --baseline requires --video or --candidate-manifest",
            file=sys.stderr,
        )
        return 2

    latency: dict[str, Any] | None = None
    try:
        if not parsed.skip_latency:
            if parsed.images is None:
                print(
                    "ERROR: --images is required unless --skip-latency "
                    "is used",
                    file=sys.stderr,
                )
                return 2
            images = discover_images(parsed.images)
            latency = benchmark_latency(
                model,
                images,
                imgsz=parsed.imgsz,
                device=parsed.device,
                warmup=parsed.warmup,
                iterations=parsed.iterations,
            )
    except ImportError:
        print(
            "ERROR: ultralytics is required for latency benchmarking: "
            "pip install ultralytics",
            file=sys.stderr,
        )
        return 2
    except (FileNotFoundError, OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    baseline: dict[str, Any] | None = None
    candidate_manifest: dict[str, Any] | None = None
    candidate_manifest_path = parsed.candidate_manifest
    pipeline_result: dict[str, Any] | None = None
    comparison: dict[str, Any] | None = None

    if parsed.baseline is not None:
        try:
            baseline = _read_manifest(parsed.baseline)
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(f"ERROR: baseline manifest: {error}", file=sys.stderr)
            return 2

    if parsed.video is not None:
        workdir = parsed.workdir or Path(
            tempfile.mkdtemp(prefix="aegis-vision-benchmark-")
        )
        try:
            config_path = build_candidate_pipeline_config(
                parsed.pipeline_config,
                candidate_model=model,
                video=parsed.video,
                workdir=workdir,
                device=parsed.device,
                imgsz=parsed.imgsz,
            )
            pipeline_result = run_pipeline(
                config_path,
                workdir=workdir,
                timeout_s=parsed.timeout,
            )
        except (
            FileNotFoundError,
            OSError,
            ValueError,
            subprocess.TimeoutExpired,
        ) as error:
            print(f"ERROR: pipeline setup: {error}", file=sys.stderr)
            return 2

        if pipeline_result["exit_code"] != 0:
            print(
                "ERROR: candidate pipeline failed with exit code "
                f"{pipeline_result['exit_code']}",
                file=sys.stderr,
            )
            if pipeline_result["stderr"]:
                print(pipeline_result["stderr"], file=sys.stderr)
            return 1
        candidate_manifest_path = Path(
            pipeline_result["manifest_path"]
        )

    if candidate_manifest_path is not None:
        try:
            candidate_manifest = _read_manifest(
                candidate_manifest_path
            )
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(
                f"ERROR: candidate manifest: {error}",
                file=sys.stderr,
            )
            return 1

    if baseline is not None and candidate_manifest is not None:
        comparison = compare_manifest_regressions(
            baseline,
            candidate_manifest,
            max_fps_drop_pct=parsed.max_fps_drop_pct,
            max_stability_drop_pct=(
                parsed.max_stability_drop_pct
            ),
        )

    benchmark: dict[str, Any] = {
        "schema_version": 1,
        "finished_at_utc": utc_now(),
        "model": str(model),
        "model_format": model.suffix.lower().lstrip("."),
        "model_sha256": sha256_file(model),
        "latency": latency,
    }
    if pipeline_result is not None or candidate_manifest is not None:
        benchmark["pipeline"] = {
            "result": pipeline_result,
            "candidate_manifest": (
                None
                if candidate_manifest_path is None
                else str(candidate_manifest_path)
            ),
            "baseline_manifest": (
                None if parsed.baseline is None else str(parsed.baseline)
            ),
            "comparison": comparison,
        }
    benchmark["passed"] = (
        comparison is None or bool(comparison.get("passed"))
    )

    output = parsed.output
    if output is None:
        output = (
            Path("outputs/benchmarks")
            / f"{model.stem}_{model.suffix.lstrip('.')}_benchmark.json"
        )
    benchmark["output"] = str(output)
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(benchmark, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except OSError as error:
        print(f"ERROR: could not write benchmark: {error}", file=sys.stderr)
        return 1

    if parsed.json:
        print(json.dumps(benchmark, indent=2, sort_keys=True))
    else:
        print(f"Benchmark: {output}")
        if latency is not None:
            print(
                "Latency: "
                f"mean={latency['mean_ms']} ms "
                f"p95={latency['p95_ms']} ms "
                f"fps={latency['fps']} "
                f"({latency['images']} images, "
                f"{latency['iterations']} iterations)"
            )
        if comparison is not None:
            print(
                f"Regression gate: {'PASS' if comparison['passed'] else 'FAIL'}"
            )
            for item in comparison["regressions"]:
                print(
                    f"  REGRESSION {item['name']}: "
                    f"drop={item['drop_pct']}% "
                    f"(limit {item['threshold_pct']}%)"
                )
            for item in comparison["missing_metrics"]:
                print(f"  MISSING METRIC: {item}")
        elif parsed.baseline is not None:
            print("Regression gate: not evaluated")

    if comparison is not None and not comparison["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
