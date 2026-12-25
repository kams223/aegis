# Aegis vision dataset and detector tooling

This directory contains the public-drone dataset preparation, YOLO11n
training/export, and offline-pipeline benchmark workflow. It is a
training-time toolkit: it does not add terminal guidance, seeker fusion,
or effector control to Aegis.

Large datasets and model binaries are deliberately not stored in Git.
`data/datasets/`, `runs/`, `*.pt`, `*.onnx`, `*.engine`, and
`*_ncnn_model/` are ignored.

## Install

From the repository root:

```bash
python -m pip install -r requirements.txt
python -m pip install -e .
python -m pip install onnx onnxslim
# Requirements include scipy and OpenCV for MP4/MAT preparation.
# Only for legacy MATLAB MCOS groundTruth files:
python -m pip install mcos-decoder
# Optional, only if exporting NCNN:
python -m pip install ncnn
```

TensorRT export requires a CUDA-capable NVIDIA host with a matching
TensorRT installation. The YOLO training/export commands themselves are
run through Ultralytics from `requirements.txt`.

## Download public datasets

Download into the ignored `data/datasets/` tree. Check each dataset's
license/data-use agreement before training or redistribution.

### Anti-UAV

```bash
mkdir -p data/datasets
git clone https://github.com/zsx060/Anti-UAV-datasets.git data/datasets/anti-uav
```

The official repository links the Anti-UAV300/410/600 downloads
(Google Drive/Baidu/ModelScope). Download Anti-UAV300 RGB and/or IR
archives from that repository into `data/datasets/anti-uav/raw/` and
extract them there. If only video/tracking annotations are supplied,
export frames and per-frame YOLO `.txt` or COCO JSON annotations before
using this tool.

### Drone-vs-Bird

```bash
git clone https://github.com/wosdetc/challenge.git data/datasets/drone-vs-bird
```

Download the challenge data after accepting the repository's data-use
agreement and place the extracted train/test annotations and images
under `data/datasets/drone-vs-bird/`. The challenge annotations and
sequence scripts are in the repository; convert any tracking annotations
to YOLO `.txt` or COCO JSON if needed.

### Roboflow UAV exports

Use the Roboflow SDK, replacing the workspace/project/version with the
dataset card's values:

```bash
python -m pip install roboflow
python - <<'PY'
from roboflow import Roboflow

rf = Roboflow(api_key="YOUR_ROBOFLOW_API_KEY")
project = rf.workspace("YOUR_WORKSPACE").project("YOUR_PROJECT")
dataset = project.version(1).download("yolov8")
print(dataset.location)
PY
```

Move the downloaded directory to `data/datasets/roboflow-uav/`. The
Roboflow YOLO export's `data.yaml` and `labels/*.txt` files are accepted
directly. A YOLOv8 YOLO export is also valid for YOLO11 training.

### DroneDetectionThesis MP4 + MATLAB labels

The Halmstad Drone-detection-dataset pairs each MP4 with a MATLAB
`*_LABELS.mat` file:

```bash
git clone https://github.com/DroneDetectionThesis/Drone-detection-dataset.git \
  data/datasets/drone-detection-thesis
```

The visible and infrared videos are typically under
`Data/Video_V/` and `Data/Video_IR/`, with pairs such as
`V_DRONE_001.mp4` + `V_DRONE_001_LABELS.mat` or
`IR_DRONE_001.mp4` + `IR_DRONE_001_LABELS.mat`. The checked-in `.mat`
files may use MATLAB Computer Vision Toolbox `groundTruth` MCOS objects.
If `scipy.io.loadmat` cannot decode the object itself, the tool attempts
an optional `mcos-decoder` fallback; `scipy` and `mcos-decoder` can be
installed with the commands above. A MATLAB-exported numeric/cell/struct
label file works without the fallback.

## Prepare, normalize, and audit

YOLO, COCO, and MP4 + MATLAB sources can be supplied together. COCO
JSON is detected automatically (objects with `images`, `annotations`,
and `categories`). MP4 videos are paired with same-stem
`*_LABELS.mat` files and extracted at the requested stride.

```bash
python tools/vision/prepare_dataset.py \
  data/datasets/anti-uav/yolo-export \
  data/datasets/drone-vs-bird/yolo-export \
  data/datasets/roboflow-uav \
  --output data/datasets/prepared-uav \
  --seed 0
```

Behavior:

- All class names that identify `drone`, `uav`, `quadcopter`, or
  `multirotor` (including common plurals) become class `0: drone`.
- Non-drone labels (birds, people, objects) are dropped. If an image has
  no remaining drone box, its normalized `.txt` file is written empty.
  This preserves bird-only and background images as hard negatives.
- If a YOLO source has no `data.yaml`/`classes.txt`, use
  `--drone-class ID` to select the source class that means drone. Prefer
  supplying class names so bird and other non-drone classes are audited.
- MP4 ingestion supports numeric `[N,4]` / `[frames,4]` pixel
  `[x, y, w, h]` arrays, cell arrays, bounding-box structs, and
  `groundTruth`-style structs with `LabelData`/`LabelNames`.
- Video filenames beginning with `--positive-prefixes` (default
  `V_DRONE,IR_DRONE`) contribute drone boxes. Matching is
  case-insensitive and prefix-based. Other videos (for example `V_BIRD`,
  `IR_BIRD`, `V_HELICOPTER`, `V_AIRPLANE`) are extracted as hard-negative
  background frames with empty `.txt` labels.
- `--video-stride N` extracts frames `0, N, 2N, ...` (default 10).
  `--max-videos N` caps the selected videos **per source directory**.
  The audit records `videos_total`, `videos_selected`, `videos_processed`,
  `videos_skipped`, `video_frames_sampled`, positive/negative frame
  counts, and missing/invalid label files.
- Short example:
  ```bash
  python tools/vision/prepare_dataset.py \
    data/datasets/drone-detection-thesis/Data \
    --output data/datasets/prepared-thesis \
    --video-stride 10 \
    --max-videos 40
  ```
  With the defaults this keeps up to 40 MP4/MAT pairs per source
  directory, extracts every tenth frame, and writes empty labels for the
  bird/helicopter/airplane hard negatives.
- Corrupt images are skipped, out-of-bounds boxes are rejected, and
  malformed rows are reported.
- Small-object bins are `< 24x24 px`, `24-64 px`, and `> 64 px`, using
  `max(box width, box height)` at the source image resolution.
- `dataset.yaml`, `images/{train,val,test}`, `labels/{train,val,test}`,
  and `dataset_audit.json` are written deterministically. The audit
  records counts for corrupt images, missing COCO images, out-of-bounds
  boxes, dropped bird/non-drone boxes, negative/bird-only/background
  images, size bins, class mappings, and per-split counts.

The default split is deterministic with seed `0`: 70% train, 20% val,
10% test. Use `--train-fraction`, `--val-fraction`, `--test-fraction`,
and `--seed` to change it. Add `--force` to replace a non-empty output
directory.

### Synthetic smoke dataset

This writes a tiny prepared dataset without downloading anything. With
no `--output`, it uses a fresh temporary directory and prints its path:

```bash
python tools/vision/prepare_dataset.py --synthetic-smoke --output /tmp/aegis-vision-smoke
```

On Windows PowerShell:

```powershell
python tools/vision/prepare_dataset.py --synthetic-smoke --output "$env:TEMP\aegis-vision-smoke"
```

The synthetic source includes drone positives at several scales plus
bird-only and empty-background negatives, so it exercises the same
normalization, audit, negative-label, and split code paths.

## Train YOLO11n

```bash
python tools/vision/train_detector.py \
  --data data/datasets/prepared-uav/dataset.yaml \
  --model yolo11n.pt \
  --imgsz 640 \
  --epochs 100 \
  --batch 16 \
  --device 0 \
  --project runs/vision/train \
  --name uav-yolo11n
```

`--device cpu` is useful for a first local smoke run. The training recipe
always applies the small-object augmentations:

```python
mosaic = 1.0
scale = 0.5
copy_paste = 0.15
hsv_v = 0.4
```

After training, `best.pt` is loaded and validated. The script writes
`runs/vision/train/<name>/metrics_summary.json` with:

- `mAP50`, `mAP50-95`, `precision`, `recall`
- `small_object_recall` (validation matching for ground-truth boxes
  smaller than 24 px; `null` when no small validation boxes exist or the
  extra evaluation cannot run)
- the ONNX/NCNN/TensorRT artifact paths
- augmentation and export options

### Export for Raspberry Pi 5 and Jetson

ONNX is exported automatically from the best checkpoint:

```bash
python tools/vision/train_detector.py \
  --data data/datasets/prepared-uav/dataset.yaml \
  --epochs 100 --device 0 --name uav-yolo11n
```

- ONNX uses opset 17 and static `640x640` input by default.
  Add `--dynamic` for a dynamic-shape ONNX graph.
- Raspberry Pi 5 ARM CPU:
  ```bash
  python tools/vision/train_detector.py \
    --data data/datasets/prepared-uav/dataset.yaml \
    --epochs 100 --device 0 --name uav-yolo11n --export-ncnn
  ```
  Use `runs/vision/train/uav-yolo11n/weights/best_ncnn_model/` or
  `runs/vision/train/uav-yolo11n/weights/best.onnx`. NCNN is usually the
  preferred ARM-CPU format; benchmark both on the target board.
- Jetson Orin/Nano TensorRT:
  ```bash
  python tools/vision/train_detector.py \
    --data data/datasets/prepared-uav/dataset.yaml \
    --epochs 100 --device 0 --name uav-yolo11n --export-engine
  ```
  `best.engine` is only built when CUDA is available. If it is not
  available, the summary records the skip and keeps the ONNX export.
  TensorRT engines are tied to the target CUDA/TensorRT stack; rebuild
  them on the Jetson rather than copying a desktop engine.
- CPU/portable fallback: `best.onnx` is the most portable artifact.
- Keep `best.pt`, `best.onnx`, `best.engine`, and the NCNN directory in
  the ignored `runs/` tree. Do not commit them.

## Plug the result into Aegis

Offline pipeline:

```json
"model": {
  "model_path": "runs/vision/train/uav-yolo11n/weights/best.pt",
  "tracker_config": "bytetrack.yaml",
  "confidence_threshold": 0.35,
  "image_size": 640,
  "device": "cpu"
}
```

Set `model.model_path` in `configs/pipeline.json` to either `best.pt` or
`best.onnx`, then keep `image_size` at the export size (640 by default).
Use the same path for `aegis.pipeline.run_pipeline`:

```bash
python -m aegis.pipeline.run_pipeline --config configs/pipeline.json
```

SITL onboard cameras: update both camera entries in
`configs/sitl-full.json`:

```json
"onboard_cameras": {
  "sentinel_1": {
    "source": "none",
    "model_path": "runs/vision/train/uav-yolo11n/weights/best.pt"
  },
  "interceptor_1": {
    "source": "none",
    "model_path": "runs/vision/train/uav-yolo11n/weights/best.pt"
  }
}
```

The checked-in C2 configuration keeps `source: "none"`; set it to the
camera index or stream when frames are actually attached. The edge
companion that runs the visual terminal loop must be given the same
`model_path` in its own configuration. Use `best.pt` there unless the
edge runtime has been validated with ONNX/NCNN.

These tools only change detector weights and their evaluation artifacts;
Aegis authority, ROE approval, and human-supervised engagement boundaries
are unchanged.

## Benchmark latency and guard offline-pipeline regressions

Host latency (use a folder of held-out validation images):

```bash
python tools/vision/benchmark_detector.py \
  runs/vision/train/uav-yolo11n/weights/best.onnx \
  --images data/datasets/prepared-uav/images/val \
  --imgsz 640 \
  --device cpu \
  --iterations 30 \
  --warmup 5 \
  --output outputs/benchmarks/uav-yolo11n-onnx.json
```

The JSON contains `mean_ms`, `p95_ms`, and `fps` for the selected host
and device. Run the same command for `.pt` and `.onnx` (and `.engine`
when available) to estimate Jetson versus Raspberry Pi headroom. These
are host measurements; ROM/CPU/GPU/thermal differences mean the target
board must still be measured directly. NCNN is a directory format, so
benchmark it with the NCNN runtime on the target board rather than this
CLI's model-loading latency path.

Save a known-good manifest, then run a candidate through the Aegis
offline pipeline and gate the result:

```bash
cp outputs/data/aegis_run_manifest.json outputs/benchmarks/baseline_manifest.json

python tools/vision/benchmark_detector.py \
  runs/vision/train/uav-yolo11n/weights/best.pt \
  --skip-latency \
  --video data/videos/test.mp4 \
  --pipeline-config configs/pipeline.json \
  --baseline outputs/benchmarks/baseline_manifest.json \
  --max-fps-drop-pct 10 \
  --max-stability-drop-pct 5 \
  --workdir outputs/benchmarks/candidate-run \
  --output outputs/benchmarks/uav-yolo11n-regression.json
```

`--video` builds a candidate-only pipeline configuration, runs
`aegis.pipeline.run_pipeline`, and reads the resulting
`aegis_run_manifest.json`. The regression gate compares:

- average processing FPS (default allowed drop: 10%)
- track stability ratio, `stable / total` track-quality counts (default
  allowed relative drop: 5%)

The CLI exits `1` if either metric regresses beyond its threshold, if
the candidate pipeline fails, or if either metric is unavailable. To
compare manifests already on disk without running the pipeline, use
`--skip-latency --baseline BASELINE.json --candidate-manifest
CANDIDATE.json`. `--baseline-manifest` and `--model` are accepted as
long-form aliases.

## Tests

```bash
python -m pytest tests/test_vision_training_tools.py
```

The test suite covers YOLO and COCO normalization, bird-only negatives,
MAT/MP4 pair extraction, dataset health and size audits, synthetic smoke
preparation, the training/export wrapper, versioned latency summaries,
and regression gate arithmetic. The video/MAT test skips cleanly when
`scipy` or `cv2` is absent; the real Ultralytics smoke training test
skips cleanly when `ultralytics` (or the ONNX exporter) is not
installed.
