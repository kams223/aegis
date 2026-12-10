# Aegis

[![Aegis Tests](https://github.com/kams223/aegis/actions/workflows/tests.yml/badge.svg)](https://github.com/kams223/aegis/actions/workflows/tests.yml)

Aegis is a software-first situational-awareness research platform for detecting, tracking, analyzing, auditing, and visualizing objects in recorded video.

The current offline MVP processes a video with a pretrained object detector, assigns persistent tracking IDs, builds a structured world model, evaluates track stability, records reproducibility and performance metadata, exposes read-only API endpoints, and provides browser dashboards for inspection and run comparison.

## Responsible Scope

Aegis currently supports benign perception, research, monitoring, robotics education, and human-supervised decision support.

It does not implement:

- Autonomous engagement
- Weapon control
- Target selection
- Physical countermeasures
- Consequential autonomous decisions

Detection and tracking outputs are uncertain model predictions. They must not be treated as verified facts.

## Current Features

- Recorded MP4 ingestion
- Pretrained YOLO object detection
- ByteTrack persistent multi-object tracking
- Backend-independent frame, detection, and tracking contracts
- Ultralytics tracking isolated behind an Aegis adapter
- Annotated output video
- Frame-level observation logging
- Per-track temporal summaries
- Stable, tentative, and weak quality classifications
- Validated JSON pipeline configuration
- Unified command-line pipeline
- Atomic processing-metrics reports
- Auditable latest-run manifest
- Persistent archived run history
- SQLite-backed pipeline run and evaluated-track storage
- Automatic evaluated-track persistence after successful runs
- Idempotent JSON-manifest and evaluated-track import tools
- Historical per-run track and statistics API
- SHA-256 input-video fingerprints
- Run-to-run performance comparison
- Read-only FastAPI service
- Interactive situational-awareness dashboard
- Historical world-model dashboard with per-run track inspection
- Dedicated run-comparison dashboard
- Automated unit, API, pipeline, and dashboard tests
- GitHub Actions continuous integration

## Architecture

```text
Recorded Video
      |
      v
VideoFileSource
      |
      v
Frame (image + FrameMetadata)
      |
      v
TrackingSession (Aegis-owned interface)
      |
      v
+-------------------------------------------------------+
| UltralyticsTrackingSession (vendor implementation)     |
|                                                       |
| YOLO + ByteTrack -> convert tracking data + plot image |
+-------------------------------------------------------+
      |
      v
TrackingFrameOutput
      |
      +--------------------------+---------------------------+
      |                          |                           |
      v                          v                           v
returned_box_count         annotated_image             TrackedObjectBatch
      |                          |                           |
      v                          v                           v
Processing Metrics        Aegis overlays                 TrackLogger
                                 |                           |
                                 v                           v
                           Annotated MP4          Frame-Level Observation CSV
                                                             |
                                                             v
                                                       TrackSummarizer
                                                             |
                                                             v
                                                     Per-Track Summaries
                                                             |
                                                             v
                                                    TrackQualityEvaluator
                                                             |
                                                             v
                                                      Evaluated Tracks
                                                             |
                                                             v
                                                     SQLite World Model
                                                             |
                                                             v
                                                          FastAPI
                                                             |
                                                             v
                                                         Dashboards
```

### Perception and Tracking Boundary

Aegis owns backend-independent data contracts. `VideoFileSource` returns
`Frame` objects containing an image and `FrameMetadata`. `TrackingSession`
defines the Aegis tracking interface; `UltralyticsTrackingSession` is its
current concrete backend, combining YOLO inference and ByteTrack tracking.

Ultralytics-native Results, Boxes, tensors, and plotting stay inside that
adapter. Downstream processing receives `TrackingFrameOutput`, containing
`returned_box_count`, `annotated_image`, and a `TrackedObjectBatch` of
`TrackedObject` values composed with `ObjectDetection`. The backend-box
count can exceed the number of assigned tracks; an empty tracked batch is
valid. Processing adds Aegis overlays to the annotated image before writing
the MP4. Processing metrics also include processed-frame, written-observation,
unique-track, and timing statistics.

`TrackLogger` consumes Aegis batches. World-model summarization, persistence,
the API, and dashboards do not depend on Ultralytics result types. Successful
pipeline runs attempt to persist evaluated tracks to SQLite and record whether
publication succeeded; dashboards access published tracks through FastAPI. CSV outputs, processing metrics, and run manifests remain
available alongside SQLite persistence.

The `Detector` protocol remains available for backend-independent
detection-only operations returning `DetectionBatch` values, but no standalone
detection backend is currently used by the production pipeline.

**Aegis owns the contracts; inference libraries are replaceable implementation
details.** A future backend must implement those contracts and preserve their
expected coordinate, metadata, counting, and tracking-session semantics.

## Track Quality Levels

Aegis assigns one temporal quality level to every summarized track:

- `stable`: persistent track with sufficient average confidence
- `tentative`: potentially useful track requiring more evidence
- `weak`: short-lived or low-confidence track

Track stability measures temporal persistence. It does not prove that the predicted object label is correct.

## Technology Stack

- Python 3.12
- OpenCV
- Ultralytics YOLO
- ByteTrack
- SQLite
- FastAPI
- Uvicorn
- HTML, CSS, and JavaScript
- pytest
- GitHub Actions

## Project Structure

```text
aegis/
├── .github/
│   └── workflows/
│       └── tests.yml
├── configs/
│   └── pipeline.json
├── data/
│   └── videos/
├── outputs/
│   ├── data/
│   │   └── runs/
│   └── videos/
├── src/
│   └── aegis/
│       ├── api/
│       │   └── static/
│       ├── core/
│       ├── perception/
│       ├── pipeline/
│       ├── sensors/
│       ├── storage/
│       ├── tracking/
│       └── world_model/
├── tests/
├── pytest.ini
├── requirements.txt
└── requirements-dev.txt
```

Input videos, generated artifacts, downloaded model weights, cache directories, and local runtime data are excluded from Git.

## Development Environment

The current development environment is:

```text
Windows 11
└── WSL2
    └── Ubuntu 24.04
```

Project directory:

```text
/home/ali/Projects/aegis
```

Virtual environment:

```text
/home/ali/venvs/aegis
```

## Installation

Enter WSL:

```powershell
wsl
```

Open the project:

```bash
cd /home/ali/Projects/aegis
```

Create the virtual environment if necessary:

```bash
python3 -m venv /home/ali/venvs/aegis
```

Activate it:

```bash
source /home/ali/venvs/aegis/bin/activate
```

Upgrade pip and install application dependencies:

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Install development and test dependencies:

```bash
python -m pip install -r requirements-dev.txt
```

Configure the source path:

```bash
export PYTHONPATH="/home/ali/Projects/aegis/src"
```

Confirm the environment:

```bash
python -c "import cv2, torch, ultralytics; print('OpenCV:', cv2.__version__); print('PyTorch:', torch.__version__); print('Ultralytics:', ultralytics.__version__); print('CUDA:', torch.cuda.is_available())"
```

## Input Video

Place the input video at:

```text
data/videos/test.mp4
```

The configured input path can be changed in:

```text
configs/pipeline.json
```

Input videos are not stored in Git.

## Pipeline Configuration

The offline workflow is configured through:

```text
configs/pipeline.json
```

The configuration includes:

- Input-video path
- Detection model
- Tracker configuration
- Confidence threshold
- Inference image size
- Inference device
- Annotated-video output
- Observation output
- Summary output
- Quality output
- Processing-metrics output
- Stable-track thresholds

Current example:

```json
{
  "input": {
    "video_path": "data/videos/test.mp4"
  },
  "model": {
    "model_path": "yolo11n.pt",
    "tracker_config": "bytetrack.yaml",
    "confidence_threshold": 0.35,
    "image_size": 640,
    "device": "cpu"
  },
  "output": {
    "video_path": "outputs/videos/aegis_tracking_output.mp4",
    "observations_path": "outputs/data/aegis_track_observations.csv",
    "summaries_path": "outputs/data/aegis_track_summaries.csv",
    "quality_path": "outputs/data/aegis_track_quality.csv",
    "processing_metrics_path": "outputs/data/aegis_processing_metrics.json"
  },
  "quality": {
    "minimum_stable_observations": 5,
    "minimum_stable_duration": 0.2,
    "minimum_stable_confidence": 0.5
  }
}
```

All configured output paths must be unique.

## Run the Complete Pipeline

Activate the environment:

```bash
cd /home/ali/Projects/aegis

source /home/ali/venvs/aegis/bin/activate

export PYTHONPATH="/home/ali/Projects/aegis/src"
```

Run the configured pipeline:

```bash
python -m aegis.pipeline.run_pipeline \
  --config configs/pipeline.json
```

Display command-line help:

```bash
python -m aegis.pipeline.run_pipeline --help
```

The pipeline executes three stages:

1. Video detection, tracking, annotation, and observation logging
2. Per-track world-model summarization
3. Track-quality evaluation

The pipeline stops if any stage fails.

## Generated Artifacts

A successful run creates:

```text
outputs/videos/aegis_tracking_output.mp4
outputs/data/aegis_track_observations.csv
outputs/data/aegis_track_summaries.csv
outputs/data/aegis_track_quality.csv
outputs/data/aegis_processing_metrics.json
outputs/data/aegis_run_manifest.json
outputs/data/aegis_world_model.sqlite3
outputs/data/runs/<run-id>.json
```

### Annotated video

`aegis_tracking_output.mp4` contains bounding boxes, labels, persistent IDs, frame numbers, active-track counts, and unique-track counts.

### Frame-level observations

`aegis_track_observations.csv` contains one row per confirmed tracked object per frame.

Recorded fields include:

- Frame number
- Timestamp
- Track ID
- Predicted label
- Confidence
- Bounding-box coordinates
- Center position
- Width and height

### Per-track summaries

`aegis_track_summaries.csv` contains one record per persistent track, including duration, observation count, average confidence, start and end position, and image-space displacement.

### Track-quality results

`aegis_track_quality.csv` contains stable, tentative, or weak classifications and human-readable quality reasons.

### Processing metrics

`aegis_processing_metrics.json` records:

- Processing status
- Video dimensions
- Source FPS
- Frames processed
- Frame detections
- Tracked observations
- Unique tracks
- Processing duration
- Average processing FPS
- Failure information when applicable

### Run manifest

`aegis_run_manifest.json` represents the latest run.

It records:

- Unique run ID
- Schema version
- Start and finish timestamps
- Configuration path
- Input metadata
- Input SHA-256 fingerprint
- Model and tracker settings
- Output paths
- Stage results
- Quality thresholds
- Performance metrics
- Quality counts
- Exit status

### Archived run history

Every run is also preserved under:

```text
outputs/data/runs/
```

Archived manifests allow historical inspection and performance comparison without overwriting prior run records.

The SQLite world model is stored at:

```text
outputs/data/aegis_world_model.sqlite3
```

It persists run manifests, stage records, and evaluated tracks. Successful pipeline runs update both the JSON manifests and SQLite storage. The API prefers SQLite when it is available and retains JSON and CSV fallbacks for compatibility.

Existing archived JSON manifests can be imported idempotently:

```bash
python -m aegis.storage.import_run_history \
  --config configs/pipeline.json
```

The latest evaluated-track CSV can also be imported idempotently:

```bash
python -m aegis.storage.import_evaluated_tracks \
  --config configs/pipeline.json
```

## Run the API and Dashboards

Activate the environment and start the composed server:

```bash
cd /home/ali/Projects/aegis

source /home/ali/venvs/aegis/bin/activate

export PYTHONPATH="/home/ali/Projects/aegis/src"

python -m uvicorn aegis.api.server:app \
  --host 127.0.0.1 \
  --port 8000
```

Keep the terminal open while using the API.

Open these addresses:

- Main dashboard: <http://localhost:8000/dashboard/>
- Historical world model: <http://localhost:8000/dashboard/history.html>
- Run comparison: <http://localhost:8000/dashboard/compare.html>
- API documentation: <http://localhost:8000/docs>
- Health: <http://localhost:8000/health>
- Statistics: <http://localhost:8000/statistics>
- Tracks: <http://localhost:8000/tracks>
- Run history: <http://localhost:8000/runs>
- Latest run: <http://localhost:8000/runs/latest>

Stop the server with:

```text
Ctrl+C
```

The server binds to `127.0.0.1`, so it is intended for local development access.

## API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/` | Service information |
| GET | `/health` | Data and manifest availability |
| GET | `/statistics` | Aggregate world-model statistics |
| GET | `/tracks` | Filtered track list |
| GET | `/tracks/{track_id}` | One track by persistent ID |
| GET | `/runs` | Compact archived-run history |
| GET | `/runs/latest` | Complete latest-run manifest |
| GET | `/runs/{run_id}` | Complete archived manifest |
| GET | `/runs/{run_id}/statistics` | Aggregate evaluated-track statistics for one run |
| GET | `/runs/{run_id}/tracks` | Filtered evaluated tracks for one run |
| GET | `/runs/{run_id}/tracks/{track_id}` | One evaluated track from one run |
| GET | `/run-comparisons` | Compare two archived runs |
| GET | `/dashboard/` | Main situational-awareness dashboard |
| GET | `/dashboard/history.html` | Historical world-model dashboard |
| GET | `/dashboard/compare.html` | Run-comparison dashboard |
| GET | `/docs` | Interactive OpenAPI documentation |

Example stable-track query:

```text
http://localhost:8000/tracks?quality=stable&minimum_confidence=0.5
```

Example historical track query with filtering and pagination:

```text
http://localhost:8000/runs/<run-id>/tracks?quality=stable&dominant_label=airplane&minimum_confidence=0.5&limit=25&offset=0
```

Historical track queries support:

- `quality`: `stable`, `tentative`, or `weak`
- `dominant_label`: exact predicted-label match
- `minimum_confidence`: value from `0.0` through `1.0`
- `limit`: results returned per page
- `offset`: number of matching tracks skipped

Responses include `total_matching`, `returned`, `offset`, `limit`, `has_previous`, and `has_next`.

Example comparison request:

```bash
curl -sS \
  --get \
  --data-urlencode "baseline=<baseline-run-id>" \
  --data-urlencode "candidate=<candidate-run-id>" \
  "http://127.0.0.1:8000/run-comparisons" \
  | python -m json.tool
```

Run identifiers are validated before archived files are accessed.

## Performance Comparison

The comparison engine evaluates:

- Average processing FPS
- Video-processing duration
- Complete pipeline duration
- Initialization overhead
- Frames processed
- Frame detections
- Tracked observations
- Unique tracks

For each metric, it reports:

- Baseline value
- Candidate value
- Absolute change
- Percentage change
- `improved`, `regressed`, `unchanged`, `changed`, or `unavailable`

Higher FPS is considered better. Lower duration and overhead are considered better. Detection and tracking counts are reported as changed or unchanged without assuming that a higher count is necessarily better.

At least two schema-version 3 runs with processing metrics are required for a complete comparison.

## Run Tests

Activate the environment:

```bash
cd /home/ali/Projects/aegis

source /home/ali/venvs/aegis/bin/activate

export PYTHONPATH="/home/ali/Projects/aegis/src"
```

Run the complete suite:

```bash
python -m pytest -v
```

Run selected test areas:

```bash
python -m pytest tests/test_pipeline.py -v
python -m pytest tests/test_api.py -v
python -m pytest tests/test_dashboard.py -v
python -m pytest tests/test_historical_dashboard.py -v
python -m pytest tests/test_run_manifest.py -v
python -m pytest tests/test_run_comparison.py -v
python -m pytest tests/test_run_comparison_api.py -v
python -m pytest tests/test_comparison_dashboard.py -v
```

GitHub Actions executes the lightweight test suite on pushes to `main` and on pull requests.

Full model inference is excluded from CI because it requires model weights, larger dependencies, input video, and substantially more processing time.

### Deterministic synthetic observation tests

The existing tests exercise public camera and radar observation contracts with
explicit synthetic inputs and no physical devices. Run this focused command from
the repository root using the existing development environment:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B -m pytest -p no:cacheprovider -q \
tests/test_synthetic_observation_replay.py \
tests/test_observation_delivery_replay.py \
tests/test_observation_history.py \
tests/test_derived_evidence.py
```

In the representative replay fixture, camera tracking input at timestamp `2`
uses an explicitly selected image point `(320, 240)` in a 640×480 image to derive
direction `(0, 0, 1)`. A scripted radar observation at timestamp `5`, with range
`10` metres and zero azimuth and elevation, yields point `(10, 0, 0)`. An explicit
identity rotation and translation `(1, 2, 3)` metres yield `(11, 2, 3)`. Supplied
clock mappings produce camera interval `[101.75, 102.25]` and radar interval
`[204.75, 205.25]`. Caller-controlled history order is radar first, camera second;
raw timestamp order remains `(5, 2)`.

Inspect `_inputs`, `_replay`, and the assertions in
`tests/test_synthetic_observation_replay.py` for these values. The other listed
files cover delivery order and failures, history retention, and derivation
consistency. These are deterministic software-processing tests: they establish
no physical sensor accuracy or physical synchronization. Spatial transforms and
clock mappings are supplied explicitly, camera depth is not inferred, and no
automatic cross-sensor association occurs. Passing tests do not demonstrate
operational tracking or deployment readiness.

For inspection in your own Python session, the following assumes `history`
already contains a validated `ObservationHistory`. The pytest command above
runs tests; it does not create a reusable `history` variable in your shell.

```python
print({"record_count": len(history.records)})
for position, evidence in enumerate(history.records):
    source = evidence.source_observation
    print({
        "position": position,
        "sensor_id": source.sensor_id,
        "observation_id": source.observation_id,
        "source_local_id": source.source_local_id,
        "measurement_seconds": source.measurement_time.seconds,
        "clock_domain": source.measurement_time.clock_domain,
        "reference_frame_id": source.reference_frame.frame_id,
        "measurement_type": type(source.measurement).__name__,
        "has_projection": evidence.spatial_projection is not None,
        "has_transformation": evidence.spatial_transform is not None,
        "has_mapped_time": evidence.mapped_time is not None,
    })
```

Rows follow caller-controlled history order, and repeated records remain repeated
occurrences. Equal observation IDs do not establish identical sources, and absent
optional fields do not automatically indicate failure. This read-only inspection
view is not a lossless provenance serialization; it performs no sensor fusion,
object association, clock synchronization, or physical localization.

Run the fixed standalone demonstration from the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B examples/synthetic_observation_demo.py
```

It constructs the scenario twice using existing observation and evidence
contracts, checks deterministic values and source references, and prints source
metadata, derived values, and `DETERMINISTIC SYNTHETIC DEMO: PASS`. No physical
camera or radar devices are required. This software demonstration is not a
physics simulator; it performs no sensor association, automatic synchronization,
physical localization, or operational tracking.

### Synthetic Observation Inspector

Generate an offline HTML report from the fixed software-only demonstration:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B \
examples/synthetic_observation_demo.py --html \
> /tmp/aegis-synthetic-observations.html
```

Open the saved HTML file in a browser using its **Open File** action. No server,
JavaScript, network connection or additional packages are required. The default
invocation still prints the existing JSON and PASS line; `--html` prints only HTML.

The report shows source observation counts, evidence/history occurrence counts,
sensor and observation IDs, optional source-local IDs, raw timestamps and clock
domains, reference frames, measurement values with units, stored geometry and its
frames, and explicitly mapped intervals with their target clock domains. Expand
an entry's details to inspect selected image points, calibration, transform and
clock-mapping inputs. Provenance begins at the normalized observation.

Rows retain caller-selected history order, including repeated evidence references
as separate occurrences. Counts of occurrences do not imply independent
acquisitions. Explicit source counts describe input collections, not unique IDs
or inferred missing observations. Optional values show `Unavailable (not supplied)`;
modality-specific inapplicable fields show `Not applicable`. Zero remains a value.

Raw times from different clocks are not automatically aligned. Displayed mapped
intervals are conditional on supplied mappings. This is synthetic software data,
not a physical sensor simulation or accuracy claim; the report performs no object
association, clock synchronization, physical localization or geometry derivation.
Rendering reads existing objects without mutation and escapes dynamic HTML text.

### Synthetic scenario analysis workspace

The HTML inspector also includes a delivery-order timeline, separate visual axes
for each raw clock domain, separate conditional mapped-interval axes, and
informational/warning diagnostics. Entries in every lane retain delivery order;
no timestamp sorting, deduplication or clock alignment occurs. Single-value axes
show a centered mark, and the original numeric values remain visible.

Compare the fixed demonstration with an explicitly constructed reordered,
repeated, partial-evidence variant:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B \
examples/synthetic_observation_demo.py --html --compare \
> /tmp/aegis-synthetic-comparison.html
```

Open the saved file in a browser. Both scenarios appear side by side, with
positional differences in IDs, metadata, measurement values, order, geometry,
clock mappings and repeated-reference patterns. Equal IDs never imply shared
physical objects. `--compare` requires `--html`; the original default JSON output
is unchanged. All visuals are static HTML/CSS/SVG, without scripts or network assets.

For explicit scenarios built using public contracts, use the example-local API
from the repository root (`PYTHONPATH=src`):

```python
from examples.synthetic_observation_analysis import SyntheticScenario, diagnose_scenario
from examples.synthetic_observation_inspector import render_synthetic_workspace_html

# history and batches are caller-constructed ObservationHistory/ObservationBatch values.
scenario = SyntheticScenario("Explicit synthetic input", history, 1, 1, batches)
findings = diagnose_scenario(scenario)
document = render_synthetic_workspace_html(scenario, comparison=another_scenario)
```

The two integers are explicit camera/radar source counts, validated against batch
contents when batches are supplied. `source_batches=None` means unavailable;
`source_batches=()` supplies an empty collection and requires zero source counts.
An empty batch finding identifies its batch position; no scan cadence or missing
observations are inferred. Source inventories and delivery occurrences are separate.

Diagnostics identify source batch/observation positions or history occurrences.
They report repeated IDs as warnings, repeated evidence references as informational
(not independent acquisitions), optional metadata/geometry/mappings as informational,
and decreasing raw times within one clock domain as warnings rather than invalidity.
Different clock domains require explicit interpretation. `Invalid` is reserved for
checked existing public-contract violations; this is not a complete revalidator
or a reliability score. Rendering rejects checked invalid histories before returning
HTML. Missing measurement timestamps are not supported by existing derived-evidence
contracts; no new missing-time format is introduced. Scenarios are supplied as
constructed values: there is no input deserializer, code loader, registry or plugin.

### Deterministic replay inspection (Phases 46–48)

Generate a self-contained replay report:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B \
examples/synthetic_observation_demo.py --html --replay \
> /tmp/aegis-synthetic-replay.html
```

Open the saved file in a browser. Previous, Next, Reset and numbered Jump links
navigate pre-rendered states using local URL fragments; the selected card is
highlighted. No JavaScript, server, network access or persistent browser state is
required. All cards, observation details, timelines and diagnostics stay readable.
Supported modes are the unchanged default JSON/PASS output, `--html`,
`--html --compare`, `--html --replay`, and `--html --compare --replay`.
Both optional flags require `--html`; comparison has separate left/right replay
cards.

The immutable example-local `ReplayState` starts before the first occurrence.
Forward selects the next record; backward from zero returns to the initial state.
Previous at initial and Next at the last occurrence do nothing. Empty histories
remain initial. Jump accepts only existing zero-based integer positions; invalid
indices raise `IndexError`, and non-integer indices raise `TypeError`. Reset
returns to initial. The visited prefix includes the selected occurrence, so
backward/reset shorten it; this represents a cursor frontier, not accumulated
click history or independent acquisitions.

Selected cards display original metadata, measurements, optional geometry and
mapped intervals, derivation inputs, and applicable occurrence/source diagnostics.
Source inventory references use object identity, never matching IDs. Unavailable
optional values remain explicit. Earlier and future occurrences are separate,
and repeated evidence retains each delivery position. Raw clock domains remain
separate; no association, synchronization, tracking or physical accuracy is
inferred. This is only synthetic software inspection. Pre-rendering all states
uses quadratic report space, appropriate for small developer fixtures; automatic
playback, live acquisition and persistence are outside scope.

### Reproducible synthetic validation (Phases 49–51)

Generate either opt-in report from the fixed synthetic demonstration:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B \
examples/synthetic_observation_demo.py --validate-json \
> /tmp/aegis-synthetic-validation.json

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B \
examples/synthetic_observation_demo.py --validate-html \
> /tmp/aegis-synthetic-validation.html
```

Open the HTML file with the browser's Open File action. The dashboard shows the
schema-v1 manifest, source inventory, separate raw/mapped clock domains, counts,
checks and diagnostic severity summary, followed by the existing timeline,
provenance details and replay controls. Everything works offline without
JavaScript. The two validation modes are mutually exclusive and cannot be combined
with `--html`, `--compare` or `--replay`. All five existing output modes are unchanged.

Reports check source counts and source-reference retention, the metadata invariants
covered by existing diagnostics, equality against a second constructed scenario,
and the fixed fixture's explicit delivery, stored geometry and mapped-interval
expectations. Informational diagnostics and warnings do not cause failure.
Every check says `passed`, `failed` or `not_evaluated`; any failure makes the scoped
overall result `failed`, otherwise any unevaluated check makes it `not_evaluated`.
Only all evaluated checks passing yields `passed`. Empty history has no source
lineage to evaluate. Missing inventory/reference is never reported as a pass.

The example-local `build_validation_manifest(scenario, reference=second_scenario,
builtin_expectations=True)` accepts constructed values only. Omit the fixed profile
for other scenarios; its checks then remain explicitly unevaluated. Source batch
and observation order, history occurrences and repeated-reference positions are
retained. `null` represents absent metadata; non-finite source timestamps use
`null` with an explicit representation status. No clocks are aligned or sources
associated by matching IDs. JSON uses fixed field insertion order, UTF-8 text,
strict finite JSON numbers and no current timestamps, paths or environment data.
The CLI emits only the requested document after scenario assertions, with no PASS
marker; failed software checks are recorded in the report rather than hidden.

Physical accuracy, detection precision/recall, false-positive rates, latency,
real-world performance and operational readiness remain explicitly unevaluated.
The diagnostic check is not complete production-contract revalidation. Reports
neither run pytest nor embed test totals, and deterministic software validation
must not be interpreted as physical-system validation. HTML escapes dynamic text
and retains a failed manifest even if the existing inspector rejects its input.


### Strict validation runs (Phase 53)

Add `--strict` to either validation command above, for example
`examples/synthetic_observation_demo.py --validate-json --strict` or
`examples/synthetic_observation_demo.py --validate-html --strict`, using the same
Python environment and redirection. The complete report is emitted before exit:
0 means the listed checks passed, 1 means at least one failed, and 2 means checks
remain unevaluated. Invalid CLI usage also exits 2 and emits no report.
`--strict` requires a validation mode. Non-strict modes retain their original exit
behavior and report bytes; these codes do not establish physical-system readiness.

Missing or malformed scalar timestamp/frame metadata produces a failed manifest
with existing Invalid diagnostics. Missing timestamps use `null` and
`invalid_measurement_time`; no timestamp or clock domain is fabricated. Invalid
clock identifiers are excluded from the clock summary but retained in observation
metadata. The example-local `ValidationInputError` intentionally rejects opaque
objects and mutable containers in metadata identifiers or time/frame wrappers,
because they cannot be represented meaningfully as scalar report metadata.
This is not a complete validator for deliberately corrupted production objects.

Python bytecode is ignored and untracked. CI sets `PYTHONDONTWRITEBYTECODE=1`,
runs tests with `-B`, and checks the Git index for tracked `.pyc` or `__pycache__`
paths without modifying files.

### Report preparation (Phase 54)

Each scenario's diagnostics are computed once per report and shared by its
summary and replay cards. Report-local indexes preserve finding order and source
references by identity; no mutable global cache is used. Comparison sides retain
separate replay controls. HTML sections are composed as escaped body fragments
inside a shared document wrapper. CLI output bytes and validation schema/exit
semantics remain unchanged. Pre-rendered replay still uses quadratic report space
for earlier/future occurrence lists and is intended for small synthetic fixtures.


### Local JSON synthetic scenarios (Phase 55)

Select a deterministic local fixture without changing any no-scenario CLI mode:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B \
examples/synthetic_observation_demo.py --scenario examples/scenarios/baseline.json --html --replay \
> /tmp/aegis-json-scenario.html

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B \
examples/synthetic_observation_demo.py --scenario examples/scenarios/metadata_edge_cases.json --validate-json --strict \
> /tmp/aegis-metadata-validation.json
```

Open saved HTML with the browser's Open File action. `--scenario PATH` alone emits
schema-v1 validation JSON without a PASS marker. `--html` optionally accepts
`--replay`; validation modes and `--strict` retain their existing rules.
`--scenario --compare` is rejected before reading the file: the current comparison
variant is defined only for the built-in fixture. Files are read/parsed once;
no second construction or fixed-fixture validation profile is inferred. Thus valid
loaded fixtures report `not_evaluated` and strict exit 2; diagnosed invalid metadata
reports `failed` and strict exit 1. The unchanged built-in strict pass exits 0.
Non-strict reports exit 0; file/schema failures exit 2 with empty stdout.

The closed JSON schema requires these top-level fields (unknown fields fail):

- `schema_version`: integer 1; `scenario_id`: nonblank label; `description`: explanatory text.
- `sources`: ordered objects with unique `source_id` and `sensor_id`, `kind` (`camera` or
  `radar`), explicit `clock_domain` and `reference_frame` strings. Every source becomes
  one batch, including sources with no observations.
- `observations`: ordered objects with unique `observation_id`, resolved `source_id`,
  finite `measurement_seconds`, `measurement`, and optional nonblank `source_local_id`
  (or null). Per-source batch order follows this array.
- `deliveries`: ordered observation-ID strings; repeats reuse the exact same evidence
  and source objects. IDs are evidence references, never physical associations.

Radar measurements require `range_m` and `azimuth_rad`; `elevation_rad` and
`radial_velocity_mps` may be omitted or null. Camera measurements require `class_id`,
`label`, `confidence`, `x1`, `y1`, `x2`, `y2`, `image_width`, `image_height`, using the
existing `ImageTrackMeasurement` contract and pixel units. Numbers exclude booleans
and non-finite values; dimensions are positive integers. Raw negative timestamps
remain legal. Existing public constructor checks remain authoritative.

Optional `derivation` explicitly requests existing public geometry/time helpers.
Radar `project_spatial` defaults to false. Camera `image_point` ([u,v] pixels) and
`intrinsics` appear together; intrinsics specify `fx_px`, `fy_px`, `cx_px`, `cy_px`,
`optical_frame`, `calibration_id`, using the source's explicit frame and dimensions.
Optional `transform` specifies `source_frame`, `target_frame`, a 3×3
`rotation_target_from_source`, and `translation_target_from_source_m`.
Optional `clock_mapping` uses the seven `BoundedClockMapping` field names:
`source_clock_domain`, `target_clock_domain`, `scale`, `offset_seconds`,
`valid_from_source_seconds`, `valid_until_source_seconds`, `error_bound_seconds`.
No geometry or mapping is inferred when omitted.

For intentional negative fixtures only, `metadata_overrides` accepts null for
`measurement_time`/`reference_frame`, or blank strings for `clock_domain`, `frame_id`,
`sensor_id`, `source_local_id`. Base metadata must still be explicit and valid.
The loader first constructs normal public objects, then applies these closed faults
only to its newly owned fixture objects; the resulting envelopes are deliberately
invalid diagnostic inputs. Overrides cannot accompany derivations or conflicting
missing-wrapper/inner-field overrides. They do not change IDs or measurements.
Use validation reports for these fixtures; ordinary inspection rejects them.

`examples/scenarios/baseline.json` reproduces built-in measurement, geometry,
mapping and radar-before-camera semantics with explicit JSON IDs.
`repeated_delivery.json` adds six ordered deliveries, repeats, multiple clocks,
a decreasing radar timestamp and an explicitly empty batch.
`metadata_edge_cases.json` exercises absent and blank metadata, including repeats.
Descriptions remain in the fixture files; reports use `scenario_id` as their label.

The example-local `load_scenario(path)` returns a `SyntheticScenario`;
`scenario_from_document(document)` constructs one from an already parsed JSON tree
without I/O or input mutation. `ScenarioLoadError` identifies loading failures,
distinct from Invalid diagnostic findings. Duplicate JSON members, unresolved
references, unsupported versions/kinds, unknown fields and invalid UTF-8 fail.
Input is limited to 1 MiB and 256 entries per source/observation/delivery array.
No executable configuration, dynamic imports, network access or automatic file
writes are supported. This remains synthetic software inspection, not a physics
simulator or physical-system readiness assessment.

### Explicit profiles and batch reports (Phase 56)

Run a bounded, explicitly supplied local batch; no discovery or output file writes
occur unless your shell redirects stdout:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B -m examples.synthetic_observation_batch \
--manifest examples/synthetic_validation_batch.json --format json --strict

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B -m examples.synthetic_observation_batch \
--manifest examples/synthetic_validation_fault_batch.json --format html --strict \
> /tmp/aegis-batch-validation.html
```

Open saved HTML with the browser's Open File action. Reports are static and usable
without JavaScript or networks. The fault batch exits 1 after its complete report,
even though its negative-test profile agrees with the expected Invalid diagnostics.

Profile schema v1 is a closed object: `schema_version` (integer 1), `profile_id`,
`scenario_id` (the scenario's exact label), `description`, and `expectations`.
The supported expectation keys, evaluated in this fixed order, are `source_count`,
`observation_count`, `delivery_count`, `repeated_reference_count`,
`source_clock_domains`, `diagnostic_counts`, `metadata_validity`. Counts are
nonnegative integers, excluding booleans. Domains are unique nonblank strings,
compared in first source-inventory observation order; an empty batch has no raw
observation clock to report. Diagnostic counts optionally declare any of
`Informational`, `Warning`, `Invalid`, checked in that order. Metadata validity is
`passed`, `failed` or `not_evaluated`, from the existing diagnostic metadata check.
Only declared expectations are checked. An empty profile or unavailable requested
inventory yields `not_evaluated`; a mismatch yields `failed`. Matching an expected
`failed` metadata status establishes profile agreement only. Three reviewed
profiles live in `examples/profiles/`, corresponding to the three existing scenarios.

Batch manifest schema v1 requires `schema_version` (integer 1), `batch_id`,
`description`, and ordered `entries`, each with `scenario` and optional `profile`
relative file paths. Duplicate members, unknown fields, unsupported versions,
non-finite values and invalid types fail. Manifest/profile inputs are limited to
1 MiB, batches to 32 entries, domain lists to 256 items; scenario limits remain
unchanged. Paths resolve against the manifest directory. Absolute paths, URLs,
backslashes, dot/parent traversal and symlink escapes are rejected; symlinks staying
inside that directory are allowed. Use trusted local files that do not change
while loading; concurrent replacement of files is outside this example's scope.

Each entry reports successful scenario/profile loading, metadata validity,
inventory integrity, diagnostic counts, profile checks and failed expectations,
and retains the unchanged original schema-v1 validation manifest. Batch scope is
only the existing source-count/source-lineage/metadata checks and explicitly
supplied profile assertions. Original unevaluated reconstruction, built-in and
physical capabilities remain visible; they are not claimed as evaluated by a
profile. Missing profiles remain `not_evaluated`. An invalid metadata result always
fails the entry regardless of profile agreement. Any failed entry fails the batch;
otherwise any unevaluated entry (or an empty batch) makes it `not_evaluated`;
only fully evaluated scoped entries pass.

`--strict` is optional: exit 0 passed, 1 failed, 2 not_evaluated. Non-strict reports
exit 0. Invalid invocation, malformed manifest/scenario/profile, missing files or
profile/scenario ID mismatch exits 2 with a deterministic indexed error on stderr
and no partial stdout report. All entries are prepared before output. Input errors
are distinct from reportable expectation mismatches. No single-scenario CLI output
or exit code changes. No fixed built-in profile is applied to file-loaded scenarios.
The example-local APIs are `load_profile`, `evaluate_profile`, `run_batch`,
`render_batch_json`, and `render_batch_html`. They introduce no production API or
runtime dependencies and make no physical-performance or operational-readiness
claims.

### Synthetic regression baselines (Phase 57)

Compare an explicitly supplied approved baseline with a fresh Phase 56 batch:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B -m examples.synthetic_observation_regression \
--manifest examples/synthetic_validation_batch.json --baseline /tmp/reviewed-baseline.json \
--format json --strict
```

Use `--format html` for a static, escaped offline difference table with no
JavaScript or external assets. Reports go to stdout; comparison never writes files,
scans directories or retrieves baselines from a network. Existing demonstration,
scenario and batch commands remain unchanged.

Generate a candidate only with an explicit new destination:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B -m examples.synthetic_observation_regression \
--manifest examples/synthetic_validation_batch.json --generate-candidate \
--baseline-id local-software-v1 --description "Candidate for human review" \
--output /tmp/candidate-baseline.json
```

Generation emits no stdout and writes only a candidate, using exclusive creation
(`O_CREAT | O_EXCL`, mode 0600). Existing files are never overwritten. The parent
directory must exist; URLs, backslashes, null bytes, dot/parent traversal, repeated
slashes and symlinks in the destination or its parents are rejected. Use trusted
local directories that remain stable during generation. Atomic name creation does
not promise crash-safe publication of complete contents; review the resulting file
before approval. No directories are created automatically.

Baseline schema v1 is a closed object with `schema_version` (integer 1),
`baseline_id`, `description`, `source_batch_id`, `approval`, `report_digest`, and
`report`. IDs and descriptions are nonblank UTF-8 strings. `approval` has exactly
`status`, `approved_by`, and `approval_note`. Generated candidates have status
`candidate` and null approval fields: **NOT APPROVED**. Candidates may be inspected
and loaded, but comparison reports `not_evaluated` without authoritative differences.
A reviewer must inspect the scenario/profile inputs, semantic snapshot, digest,
and any failed or unavailable validation outcomes. If they approve that reference,
they explicitly edit approval status to `approved` and supply their own nonblank
`approved_by` and `approval_note`. No approver or timestamp is generated and no
automatic promotion command exists. Approval is a human-authored declaration,
not a verified identity, cryptographic signature or physical-system authorization.
Test approval identities in tests are labeled `TEST-FIXTURE-ONLY`.

`report` is the closed semantic snapshot, not the entire presentation report:
`schema_version`, `batch_id`, ordered `entries`, and `overall_status`. Each entry
contains `position`, `scenario_id`, `profile_id`, `scenario_loading`,
`profile_loading`, `metadata_validation_status`, `inventory_integrity_status`,
`profile_evaluation_status`, `diagnostic_counts`, `profile_checks`, `loading_error`,
and `final_status`. The three diagnostic severity counts are nonnegative integers,
excluding booleans. Profile checks preserve the existing fixed expectation order
and contain exactly `id`, `status`, `expected`, and `actual`, with existing profile
value types; unavailable actual values are null. Entries retain array order and
positions; no sorting, identity deduplication or physical association is inferred.
Descriptions, HTML formatting, redundant failed-expectation lists and nested
scenario inspection manifests are outside this comparison scope. There are no
generated timestamps, absolute paths or host-specific fields in the snapshot.

The digest is lowercase SHA-256 of the snapshot's UTF-8 bytes from
`json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
allow_nan=False)`, with **no trailing newline**, BOM or Unicode normalization.
Object member order and whitespace are immaterial; array order and exact text
remain significant. The loader validates the closed snapshot before hashing.
`source_batch_id` must equal the stored snapshot's `batch_id`. Inputs and generated
artifacts are limited to 1 MiB, entries to 32, checks to the seven existing keys,
and domain values to the existing 256-item limit. Unsupported versions, unknown or
missing fields, wrong types, duplicate members, non-finite numbers, invalid UTF-8,
incorrect digests and malformed local files are rejected.

Comparison uses stable JSON Pointer paths and schema-ordered depth-first traversal.
Differences report category, baseline/current values, and `added`, `removed` or
`changed`. Arrays compare by index, so an insertion or reorder can produce several
field changes; added/removed tail items have explicit classifications. Null remains
a real value; classification distinguishes it from an absent item. A different
current batch ID is a reported `batch_identity` change, not silently accepted as
the same batch. Object member order does not alter difference ordering.

Regression schema v1 reports baseline and batch IDs, approval status,
`comparison_status`, underlying baseline/current report statuses, difference count,
differences, and a summary showing each side's metadata validity, profile agreement
and entry result. `unchanged` means the scoped approved snapshot reproduced;
`changed` means semantic differences; `not_evaluated` means the candidate was not
approved. Failed validation remains visible even when comparison is unchanged.
An approved negative-test reference may contain failed metadata: reproducing it
does not make that metadata valid. Unavailable validation also remains visible
independently of whether the available snapshot changed.

Strict comparison exits 0 for unchanged, 1 for changed, and 2 for not evaluated.
These are regression comparison codes, not validation success codes. Non-strict
successfully rendered reports exit 0. Invalid input or invocation exits 2 with an
error on stderr and no partial report. Generation requires output, ID and description,
supports JSON only, and cannot use `--strict`. Optimized Python is rejected because
the existing synthetic validation requires assertion checks.

The example-local APIs are `semantic_report`, `canonical_report`, `report_digest`,
`candidate_baseline`, `write_candidate`, `load_baseline`, `compare_reports`,
`render_json`, and `render_html`. Inputs are defensively copied. This is scoped
synthetic software reproducibility, not complete production-contract validation,
physical sensor-performance assessment or operational readiness.

### Recorded sensor metadata datasets (Phase 58)

Validate explicit local JSON metadata without opening or decoding recordings:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B -m examples.recorded_sensor_metadata \
--dataset examples/recorded_datasets/valid.json --format json --strict

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B -m examples.recorded_sensor_metadata \
--dataset examples/recorded_datasets/quality_failures.json --format html --strict
```

Reports go to stdout, with no automatic writes, network access, external processes,
live acquisition, video decoding or pixel inspection. JSON and static escaped HTML
contain no generated timestamps, absolute paths, random IDs or external assets.
The existing video processing, synthetic scenario, batch and regression commands
are unchanged. This example introduces no production sensor/fusion contracts.

Dataset schema v1 is closed: `schema_version` (integer 1, excluding bool),
`dataset_id`, `description`, `sources`, and `records`. Each source has exactly
`source_id`, `source_kind` (`camera`, `radar`, or `metadata`), `clock_domain`, and
`recording_reference`. Each record has exactly `record_id`, `source_id`,
`sequence_index`, `timestamp`, and `metadata`. Source and record IDs are unique
within the dataset; every record refers to a declared source. Array order is the
supplied delivery order and is preserved without sorting, repair or deduplication.

`timestamp` has exactly `value` (finite signed int/float, excluding bool) and `unit`
(`s`, `ms`, `us`, or `ns`). Values are numeric offsets within the source's explicit
timebase; calendar strings and implicit units are unsupported. Absolute numeric
value is limited to 10^18 in the declared unit. Comparison uses exact rational
conversion of the parsed number's decimal string, without float unit-rounding or
clock alignment. Original numeric values and units remain unchanged in loaded data.
Negative offsets are valid. Comparisons are within each source in delivery order,
even when several sources declare the same domain; cross-source arrival ordering
is not a temporal association. Supported clock labels are `recording:<timebase-id>`
with a nonblank suffix. `unknown` explicitly makes required timestamp checks
unavailable; other labels produce an unsupported-domain failure. These names are
declarations, not evidence of synchronized clocks or known physical accuracy.

Metadata supports only four optional keys: `complete` (bool), `byte_count`
(nonnegative integer up to 2^63-1), `content_digest` (64 lowercase SHA-256 hex
characters), and `note` (nonblank UTF-8 text). These are declarations only: content
digests and byte counts are not verified against recording bytes. Missing `complete`
leaves the required completeness check unevaluated; false explicitly fails it.
Malformed optional fields are structural loading errors. Coordinates, object
classes, confidence, tracks, trajectories and assessment fields are unsupported.

Limits: JSON input 1 MiB; at most 16 sources and 4096 records. IDs and clock-domain
strings allow at most 128 Unicode characters, descriptions 1024, recording
references 256, and notes 256. Sequence indices are zero-based nonnegative integers
up to 2^31-1. Duplicate JSON keys, unknown fields, unsupported versions, invalid
UTF-8, non-finite numbers, wrong types, duplicate IDs and unresolved sources fail
loading. Empty arrays are structurally valid but cannot establish a validation pass.

References resolve relative to the resolved dataset JSON directory, which is the
authorized dataset directory for that invocation. They must identify existing
regular local files inside that directory. Absolute paths, URLs, drive paths,
backslashes, null bytes, dot/parent traversal, repeated slashes and symlink escapes
are rejected. Internal symlinks are allowed. Only path resolution and file-type
checks occur: referenced contents are never opened. Dataset inputs and directories
must remain trusted and stable while loading; concurrent replacement is outside
this example's guarantees. The explicit JSON path itself selects the dataset root.

Quality diagnostics use deterministic order: source-clock checks in source array
order, record checks in global delivery order, then source summaries/gaps in source
order and ascending sequence ranges. Each has `code`, `severity`, `source_id`,
`record_id`, `record_index`, and `explanation`; IDs/index are null for checks without
a specific record. Duplicate sequence indices are Invalid. Decreasing sequence
indices, missing zero-based sequence ranges and repeated source timestamps are
Warnings. Timestamp regressions and incomplete declarations are Invalid. Missing
completeness, unknown clocks and fewer than two records for a source leave required
checks unavailable. Gap detection reports bounded ranges rather than enumerating
potentially billions of missing indices; no trailing gap after the maximum declared
index can be inferred. Mixed units are compared exactly within each source only.

Report schema v1 contains `schema_version`, `dataset_id`, `source_inventory`,
`record_count`, `per_source_counts`, `timestamp_domains`, `diagnostics`, `status`,
and `unevaluated_checks`. Domain inventory follows first source occurrence and
explicitly states per-source comparison scope. Status precedence is `failed`,
then `not_evaluated`, then `passed`; warnings alone do not fail evaluated checks.
Required unavailable checks prevent passing. Recording-content verification and
physical accuracy are listed separately as unevaluated and outside the required
metadata-only scope. Strict exits are 0 passed, 1 failed, 2 not evaluated. Non-strict
successfully rendered reports exit 0. Structural/input/CLI errors exit 2 with clear
stderr and empty stdout, including when a later record or reference is invalid.

The three small fixtures in `examples/recorded_datasets/` are entirely synthetic,
metadata-only and contain no personal, target or operational recording data.
`valid.json` passes; `quality_warnings.json` passes with declared ordering/time
warnings; `quality_failures.json` fails declared quality checks. `placeholder.txt`
is harmless explanatory text shared only for reference-existence checks.
The example-local APIs are `load_dataset`, `dataset_from_document`,
`validate_dataset`, `render_json`, and `render_html`. Loaded dataclasses and their
tuples contain immutable scalars and never retain caller-owned mutable structures.
Metadata consistency does not establish physical measurement accuracy or readiness.

### Recording byte integrity declarations (Phase 59)

Verify bounded bytes without decoding or interpreting recording content:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
/home/ali/venvs/aegis/bin/python -B -m examples.recorded_sensor_integrity \
--dataset examples/recorded_datasets/quality_warnings.json \
--manifest examples/recorded_datasets/integrity_match.json --format json --strict
```

Use `--format html` for a static escaped offline table. Both formats go to stdout;
no report files or recording files are written. No media libraries, inference,
network access, external processes or hardware acquisition are involved. Phase 58
metadata quality and all existing CLI outputs remain separate and unchanged.

Integrity manifest schema v1 is closed: `schema_version` (integer 1), `manifest_id`,
`dataset_reference`, and ordered `entries`. Each entry has exactly `source_id`,
`recording_reference`, `expected_size_bytes`, and `expected_sha256`. Sizes are
nonnegative integers excluding booleans; SHA-256 text is exactly 64 lowercase hex
characters. IDs are bounded to 128 characters, references to 256, manifests to
1 MiB and entries to 16. Duplicate JSON keys, unknown/missing fields, unsupported
versions, invalid UTF-8, non-finite values and incorrect types are rejected. Source
IDs and recording-reference strings must each be unique. Expected values are
declarations, not approval, authentication or proof of recording origin.

The explicit Phase 58 dataset path defines the reference root as its resolved
parent directory. `dataset_reference` must name that exact JSON path relative to
the root. Entries must correspond exactly to every dataset source and its declared
recording reference; missing, extra or mismatched associations are input errors
before recording bytes are read. Manifest order is preserved in report entries.
Datasets sharing one recording-reference string between sources cannot satisfy
this integrity schema's uniqueness rule; no association is silently deduplicated.

Only relative local paths are allowed: no URLs, absolute paths, drive syntax,
backslashes, null bytes, empty components, dot/parent traversal or repeated slashes.
Integrity verification refuses all symlinks in references, including internal ones;
this is stricter than unchanged Phase 58 existence checks. A pinned root descriptor
and directory-relative no-follow opens anchor every path component. Special files,
including devices, sockets, pipes and directories in file positions, are refused
before opening/reading their contents. File descriptor type/identity is checked
again immediately after open. Platforms lacking no-follow directory-descriptor
support produce `not_evaluated`; no unsafe path-based fallback is used.

Limits are 16 MiB per recording and 64 MiB aggregate. Declared sizes exceeding
these limits are rejected as input errors. Actual regular-file sizes are checked
before streaming, and eligible files' aggregate size is preflighted before any
recording reads. Oversized actual files or aggregates remain `not_evaluated`.
Streaming reads use at most 64 KiB chunks. Every returned byte counts toward both
limits, including optional one-byte EOF probes; probes are omitted when no budget
remains. No entire recording is retained in memory. Empty files are valid and use
the standard SHA-256 digest of empty bytes.

Verification compares the descriptor's pre/post identity, mode, size, modification
and change metadata, then rechecks the current named reference. These filesystem
metadata values are used internally and never emitted in reports. Short reads,
unexpected growth, observable mutation or reference replacement leave the digest
unavailable and the entry `not_evaluated`. Missing files, permission/I/O errors,
unsupported file types and unavailable descriptor support have stable diagnostic
codes without host-specific exception text. A stable, fully read file is `verified`
only when both observed size and SHA-256 agree; disagreements are `mismatch`.

The existing Phase 58 loader requires recording references to exist when loading
the dataset. Initially missing recordings therefore remain invalid input, exit 2
with empty stdout. Files that disappear or become unavailable after loading are
reportable `not_evaluated` entries. No missing-file example manifest is shipped
because it would conflict with those unchanged loading rules; adversarial tests
exercise disappearance after loading. The three synthetic manifest fixtures use
the existing harmless placeholder and show matching bytes, incorrect size and
incorrect digest without changing any Phase 58 fixture.

Report schema v1 contains `schema_version`, `manifest_id`, `dataset_id`,
`verification_status`, `file_count`, `verified_count`, `mismatch_count`,
`not_evaluated_count`, `entries`, `diagnostics`, and `limitations`. Each entry has
source/reference identities, expected and actual sizes/digests, `bytes_read`,
`integrity_status`, and `diagnostic_codes`. Actual size is the observed preflight
size; `bytes_read` separately records consumed bytes, even for interrupted reads.
Unknown sizes/digests are null. Digests are emitted only after stable completion.
Diagnostics follow manifest index and then detection order. Overall precedence is
`mismatch > not_evaluated > verified`; an empty file inventory is `not_evaluated`.
Strict exits are 0 verified, 1 mismatch, 2 not evaluated. Non-strict rendered reports
exit 0. Invalid inputs/invocations exit 2 with clear stderr and no partial stdout.

Use stable trusted directories and input JSON files. Descriptor anchoring and
observable change checks reduce time-of-check/time-of-use risks but do not provide
an atomic filesystem snapshot. Path replacement after the final check, ancestor
directory changes, hard-link provenance, coarse filesystem metadata, or changes
that evade observable metadata are outside the guarantees. A pathname can change
between type-check and open; the descriptor is revalidated before any content read.
Byte equality does not authenticate provenance, physical accuracy or operational
readiness. No timestamps are aligned and no sensor measurements are interpreted.

The example-local APIs are `load_manifest`, `manifest_from_document`,
`verify_dataset`, `run_verification`, `render_json`, and `render_html`. Immutable
manifest values and the Phase 58 loaded dataset are read without input mutation.

## Unified recorded dataset validation (Phase 60)

The example-local `examples.recorded_dataset_pipeline` coordinator loads a
Phase 58 dataset and Phase 59 integrity manifest once, then calls their existing
metadata-validation and file-verification APIs independently. It preserves
record and source order without repairing data or decoding recording content.
Existing commands and fixtures retain their behavior.

```bash
PYTHONPATH=src python -B -m examples.recorded_dataset_pipeline \
  --dataset examples/recorded_datasets/quality_warnings.json \
  --manifest examples/recorded_datasets/integrity_match.json \
  --format json --strict
```

Use `--format html` for an escaped static offline report. Neither mode writes
files, accesses the network, or launches external processes. Example recordings
are harmless synthetic placeholder bytes. Checksum agreement verifies expected
bytes only; it does not authenticate provenance or establish physical accuracy.

The closed version-1 unified report contains `schema_version`, `dataset_id`,
`manifest_id`, `metadata_status`, `integrity_status`, `overall_status`,
`metadata_summary`, `integrity_summary`, `source_inventory`, `diagnostics`, and
`unevaluated_checks`. Each summary retains the complete original stage report
under `report`, with `unavailable_reason` null when execution completed. Reports
are defensively copied. Source inventory follows dataset order; each original
stage report retains its own ordering. Unified diagnostics follow metadata then
integrity, preserving each stage's diagnostic order and stable indices.

Metadata statuses remain `passed`, `failed`, or `not_evaluated`. Integrity
statuses remain `verified`, `mismatch`, or `not_evaluated`. Overall status is
`failed` if metadata failed or integrity mismatched; otherwise `not_evaluated`
if either stage was not evaluated; otherwise `passed`. Warnings alone do not
fail the pipeline. Original optional checks outside the metadata stage's scope
remain visible and do not override the separate integrity result. Source rows
show counts, metadata diagnostics and stage availability rather than inventing
per-source metadata verdicts.

Malformed inputs, wrong dataset references, and missing or mismatched source
associations are input errors with exit 2, empty stdout and clear stderr. An
initially missing recording is rejected by the existing dataset loader. A
recording unavailable after loading produces the original integrity stage's
`not_evaluated` result while retaining metadata results. Explicit stage
unavailability (`NotImplementedError`) or incomplete integrity I/O (`OSError`)
retains the other stage and records a null report with a deterministic reason;
unexpected programming errors are not swallowed.

Strict exits are 0 for overall `passed`, 1 for `failed`, and 2 for
`not_evaluated`. Successfully rendered non-strict reports exit 0. JSON uses
sorted object keys, compact separators, unescaped Unicode, finite numbers only,
and one final LF; arrays retain meaningful order. HTML has no JavaScript or
external assets and includes both complete stage reports.

Input and recording limits remain those enforced by the existing APIs: 1 MiB
JSON inputs, at most 16 dataset sources and 4096 records, 16 MiB per recording,
64 MiB aggregate declared/observed recording bytes, and 64 KiB streaming chunks.
Existing relative-path confinement, descriptor-based regular-file checks and
conservative symlink rejection remain in force. Verification is not a locked
filesystem snapshot; the original observable-mutation checks and documented
residual time-of-check/time-of-use limitations still apply.

## Offline platform foundation (Phase 61)

`aegis.platform` is an isolated, standard-library-only foundation for a future
shared web/desktop console and read-only investigation assistant. It adds no
drivers, device discovery, hardware connections, LLM integration or network
services. Existing production modules, recorded-data validators and CLIs are
unchanged. Its observation records are display metadata, not fusion inputs,
geographic positions, tracks, threat scores or control commands.

```bash
PYTHONPATH=src python -B -m examples.platform_snapshot_demo --format json
PYTHONPATH=src python -B -m examples.platform_snapshot_demo --format html
```

The deterministic fixture includes one AEGIS-native aerial Sentinel, one
simulated ground Sentinel, one third-party device, two synthetic display
observations, a harmless camera evidence reference, an unusual annotation
alert, a read-only investigation and an illustrative human review. All IDs,
reviewer information and times are synthetic. The demo opens no evidence,
decodes no media, writes no files and uses no wall clock. HTML is escaped,
static and offline without scripts or external assets. JSON has sorted keys,
compact separators, finite numbers, UTF-8-compatible Unicode and one final LF.
Valid demo invocations exit 0; invalid arguments exit 2 with empty stdout.

Contracts in `aegis.platform.contracts` are frozen dataclasses with immutable
nested tuples. Each record has explicit `schema_version=1`; decoded documents
must include every field, including explicit nulls, with no unknown fields.
`to_document` returns an owned JSON-compatible copy, `from_document` validates
closed schemas, and `parse_json` consumes bounded in-memory UTF-8 bytes only,
rejecting duplicate keys, non-finite numbers and malformed input.

Device contracts declare category (`aegis_native`, `third_party`, `simulated`),
type (`aerial`, `ground`, `other`), adapter ID/version, connection status,
health snapshot, capabilities and source references. Capability declarations
are limited to recorded metadata/integrity, health snapshots, display
observations and camera evidence, with explicit `supported`, `unsupported` or
`unknown` support. They do not authorize any operation. Connection states are
`offline`, `recorded` or `unknown`. `build_registry` accepts supplied tuple
records, rejects duplicate device/source IDs and preserves caller order.

Display observations include an opaque observation/source identity, explicit
timestamp value/unit/clock domain, category, declared/uncertain/missing quality,
annotation, review status and evidence ID. Uncertain or missing quality requires
an explanatory note. No coordinate or physical measurement fields exist.
Clocks are neither converted nor assumed synchronized; an observation must
name its declared source clock. Sentinel monitoring preserves aerial/ground
identity, connectivity, sensor availability, optional battery percentage,
maintenance state, camera reference and human inspection state. Missing battery
is null, not zero; availability and health are supplied declarations only.

Evidence paths use bounded relative local references with no absolute paths,
URLs, traversal, backslashes, ambiguous percent/query/fragment syntax or control
characters. This layer performs lexical validation only: references are not
opened, resolved, decoded or authenticated. A future reader must apply the
existing recorded-data root confinement and descriptor-based checks before
opening any reference; symlink safety is not established by this contract.

`investigate` supports exactly five read-only actions: inspect a supplied
dataset outcome, retrieve an existing evidence reference, summarize declared
device health, explain an observation, and compare supplied offline validation
statuses. It never retrieves file contents. Unsupported or mutating actions are
rejected. Missing supplied outcomes return `not_evaluated`; failed metadata or
mismatched integrity remains explicit even when a comparison is unchanged.
There is no automatic trust, approval, device dispatch or settings mutation.

`build_snapshot` combines a registry, evidence, observations, Sentinels, alerts,
requests/results, human review history, audits and supplied validation outcomes
into the closed `PlatformSnapshot` v1 schema. It rejects dangling or inconsistent
relationships, unsupported display/camera capabilities, mismatched source
clocks and fabricated investigation results. Arrays preserve supplied order.
Review history starts at `unreviewed`, may move to `under_review`, `reviewed` or
`dismissed`, and must explain the final declared status. Reviewed/dismissed
states are terminal in v1. Audit references must agree with the recorded event;
review audit actor/time must match the supplied human decision. These records
describe review, not authorization to control a physical system.

Bounds: each tuple and the registry-wide source inventory has at most 256
items; IDs and ordinary strings have at most 128 characters, annotations and
explanations at most 1024, and local paths at most 256. Numeric magnitudes are
bounded by 10^18, timestamps require `s`, `ms`, `us` or `ns`, battery percentages
require 0..100 or null, and JSON byte input is limited to 4 MiB. Booleans are
not accepted as numbers. IDs are opaque bounded ASCII tokens; text permits
Unicode without control characters or lone surrogates. No values are silently
repaired, reordered, deduplicated, interpolated or synchronized.

## Deterministic simulated monitoring adapter (Phase 62)

Replay supplied synthetic monitoring events into existing Phase 61 snapshots:

```bash
PYTHONPATH=src python -B -m examples.platform_monitoring_demo --format json
PYTHONPATH=src python -B -m examples.platform_monitoring_demo --format html
```

The small fixture shows aerial and ground Sentinels, a third-party device,
connectivity/health declarations, sensor availability, a harmless recording
reference, an uncertain display observation, a predefined descriptive alert,
read-only Copilot explanation and a synthetic operator interpretation review.
One contradictory connectivity event is deliberately rejected. JSON and static
escaped HTML include the initial snapshot ID, ordered event results, final
validated snapshot and session summary. Valid demo invocations exit 0 even when
individual events are rejected; invalid arguments/input exit 2 with empty stdout.
Neither the demo nor reducer opens evidence, decodes media, writes files, uses
wall-clock time or randomness, connects hardware, starts workers, accesses the
network or launches processes. No streaming server, command or control API exists.

`aegis.platform.monitoring` defines six closed frozen version-1 event contracts:
`ConnectivityEvent`, `HealthEvent`, `AvailabilityEvent`, `EvidenceEvent`,
`ObservationEvent` and `ReviewEvent`. Each carries event ID, explicit event type,
device ID, optional source ID, timestamp/unit/clock domain and a typed bounded
payload. Phase 61 health, availability, evidence, observation, alert, investigation
and human-review contracts are reused. `event_from_document` dispatches only those
six declared types and delegates strict decoding to existing contract helpers;
unknown fields/versions/types and malformed payloads are rejected.

`reduce_session(initial_snapshot, events)` accepts a validated Phase 61 snapshot
and a tuple of at most 256 typed events. It revalidates all input schemas before
reduction; malformed input fails the whole invocation without partial output.
Well-formed events with state or relationship conflicts are rejected individually
and processing continues. Every event is applied atomically through the existing
snapshot validator. Rejection leaves state and clock watermarks unchanged, while
the first occurrence reserves its event ID even if rejected. Duplicate occurrences
receive explicit `DUPLICATE_EVENT_ID` diagnostics, never silent deduplication.

Connectivity, health and availability updates name their expected prior state;
contradictory predecessors are rejected. Device connectivity and the supplied
Sentinel monitor change together. Devices without a supplied Sentinel monitor
cannot receive sensor-availability updates; this is explicitly `MONITOR_UNAVAILABLE`.
Unknown/unavailable Sentinel measurements cannot produce a declared-quality
observation: uncertainty or missing quality must remain explicit. Evidence IDs
and observation IDs cannot be overwritten. Evidence must exist before an
observation refers to it; arrays preserve caller order without sorting or repair.

An observation announcement may include at most one predefined alert and one
permitted investigation with explicit Copilot actor/audit IDs. It computes the
read-only explanation using Phase 61 `investigate` and adds all related records
atomically. Review events update only the referenced review status and append the
supplied human decision plus its audit record. Human confirmation concerns the
interpretation of metadata, never engagement approval. Existing results/history
are not silently rewritten: an update contradicting a stored investigation is
rejected by snapshot validation. Rejected candidates expose a stable diagnostic.

Device events use the device health clock; source events use that source's exact
declared clock. Observation, health and review payload timestamps must equal their
event timestamps. Timestamp values compare exactly across declared units using
rational arithmetic within each device/clock domain; different domains and devices
are never aligned. Initial health, observation and review timestamps seed known
watermarks. Equal timestamps are allowed; regressions are rejected. Only accepted
events advance the session watermark. Snapshot IDs remain caller-supplied, and
event positions distinguish output stages; no synthetic wall-clock ID is generated.

`aegis.platform.simulated_adapters` provides `aerial_sentinel_from_fixture`,
`ground_sentinel_from_fixture` and `third_party_from_fixture`. They decode supplied
closed device/monitor documents into existing immutable contracts and check their
declared category, identity, connectivity and source inventory. No discovery,
device-specific telemetry, configuration or acquisition occurs. Final evidence and
cross-record relationships remain subject to the existing snapshot validator.

Bounds and lexical evidence-path rules are inherited from Phase 61: 256-item
collections, 128-character ordinary strings/IDs, 1024-character explanatory text,
256-character local references, finite bounded numbers and explicit timestamp
units. In-memory JSON parsing remains bounded to 4 MiB. Paths are metadata only,
not proof of existence, confinement, symlink safety, provenance or authenticity.

Replay is a bounded single-call simulation, not a persistent service. Event-ID
uniqueness is session-local. Phase 61 snapshots do not retain timestamps for every
connectivity/evidence announcement; callers must retain the original ordered
events and their results if they need a complete replay history. The API does not provide resumable cursors,
live adapters, sensor decoding, tracking, localization, threat scoring or control.

## Offline sensor telemetry dashboard (Phase 75E)

The existing console includes **Sensor Lab → Sensor Telemetry** for local Phase 75D
inspection JSON: sensor histories, selected-time freshness, quality diagnostics,
and original/impaired comparison. See [launch instructions, bounds and limitations](simulation/SENSOR_TELEMETRY_DASHBOARD.md).

## Offline React monitoring console (Phase 63)

`web/monitoring-console/` is an isolated React + TypeScript application for the
deterministic Phase 62 session. It displays supplied final-state data and existing
event results without executing investigations, reading media or controlling
devices. The Python platform and all existing CLIs remain unchanged.

From the repository root, enter the frontend directory and use a local Node.js
installation (Node 22.22.2+ or Node 24.15+ LTS):

```bash
cd web/monitoring-console
npm ci
npm run typecheck
npm test
npm run fixture:check
npm run build
npm run dev
```

The development server binds to `127.0.0.1`; open its printed localhost address.
`npm run preview` serves the production build locally. Production output is static
HTML/CSS/JavaScript under `dist/`, with relative asset paths and no runtime backend.
Serve that directory using a local static host, or reuse the components in a future
Tauri webview. This phase does not implement the desktop shell. A static host is
needed for browser module loading; opening index.html directly with file:// is not
the supported browser path. No global packages or Python dependencies are needed.
Development-tool module requests differ from the production application; production
CSP disallows runtime connections; development HMR is disabled. The console loads
its fixture from the bundled
source import and has no API calls, telemetry, analytics, service workers or sync.

Regenerate the checked-in fixture only through an explicit developer command:

```bash
npm run fixture:generate
```

The script calls the unchanged Phase 62 demo, validates its MonitoringSession
contract and writes only the requested `src/data/session.json`. `fixture:check`
requires byte-identical output, including serialization and final newline.
No fields, session IDs, positions, live timestamps or intermediate snapshots are
invented. The developer export command writes explicitly; the running UI never
writes fixture or evidence files. Both commands use the existing AEGIS Python
environment shown in package.json; portable environments may invoke the script
directly with their own Python and `PYTHONPATH=../../src`.

Panels cover overview counts and simulation labeling; filterable device registry,
adapter/health/Sentinel declarations; non-geographic observation selection;
plain-text evidence metadata; existing alerts and Copilot explanations; ordered
event-result navigation; and existing human review/audit records with explicit
units and clocks. Decorative rings have no plotted positions or animation. Replay
does not reconstruct unavailable intermediate state. Device status is explicitly
the final snapshot, not live health. Unknown and unevaluated information remains
visible. Human review concerns interpretation only; there are no approval or
submission controls.

The frontend validates every nested version-1 record as a closed bounded schema,
rejects duplicate JSON keys, malformed identifiers/paths, duplicate identities,
inconsistent counts,
missing health, dangling references, incompatible clocks and contradictory review
history. Legitimate duplicate event occurrences must be explicitly rejected with
the Phase 62 duplicate-event diagnostic. Rejected events may reference unavailable
devices/sources as declared by the source report; applied events must resolve.
JSON text is bounded to 4 MiB and nesting to 32 levels. The validator owns its
returned data and does not repair inputs. Text is rendered
through React escaping; evidence paths never become executable links. Python
remains the authoritative platform validator: the console checks data shape and
relationships and does not rerun Copilot or prove report origin/authenticity.

Native buttons, labeled selectors, semantic headings/tables, a skip link, visible
focus, text status indicators and responsive layouts support keyboard and small
screens. Frontend tests cover malformed data, references, navigation boundaries,
empty states, uncertainty, escaping, deterministic rendering and absent network
effects. Python integration tests verify the authentic fixture and explicit export.
Dependencies and lockfile are confined here; node_modules, dist and caches are
ignored. No original dashboard files or Python production modules are modified.

## Troubleshooting

### `ModuleNotFoundError: No module named 'aegis'`

Set the Python source path:

```bash
export PYTHONPATH="/home/ali/Projects/aegis/src"
```

### API or dashboard does not load

Confirm the composed server is running:

```bash
python -m uvicorn aegis.api.server:app \
  --host 127.0.0.1 \
  --port 8000
```

Use `aegis.api.server:app`, not `aegis.api.app:app`, when the dashboard and comparison routes are required.

### `curl: Failed to connect`

The server is not running, was stopped with `Ctrl+C`, or is listening on another port.

### Dashboard displays stale JavaScript

Perform a hard refresh in the browser:

```text
Ctrl+Shift+R
```

### CUDA is unavailable

Check:

```bash
python -c "import torch; print(torch.cuda.is_available())"
```

The pipeline can run with:

```json
"device": "cpu"
```

CPU inference is expected to be slower than the source video frame rate.

### GitHub rejects authentication

Use the GitHub username when prompted:

```text
kams223
```

Use a valid personal access token as the password. GitHub does not accept an account password for Git operations over HTTPS.

### GitHub rejects workflow updates

The personal access token must include permission to update GitHub Actions workflow files.

### Comparison metrics are unavailable

Generate at least two new pipeline runs using the current manifest schema. Older archived manifests remain readable but may not contain processing metrics.

## Current Limitations

- The detector uses a general-purpose pretrained model.
- Predicted labels may be incorrect.
- Confidence does not guarantee semantic accuracy.
- Persistent false detections can become stable tracks.
- Tracking IDs can fragment or change after occlusion.
- Movement is measured in image pixels.
- The camera is not geometrically calibrated.
- Processing is offline rather than real time.
- CPU inference is slower than the source video frame rate.
- Initialization time varies with system state.
- Raw frame observations and per-track summaries remain CSV artifacts.
- Archived run data has no retention policy.
- The development API has no authentication.
- Radar, thermal, RF, acoustic, and Wi-Fi CSI inputs are not integrated.
- No cross-sensor fusion is implemented in the current MVP.

## Safety and Interpretation

Aegis outputs should be interpreted as model-generated sensor observations.

Human operators should consider:

- Model uncertainty
- False positives
- Missed detections
- Track fragmentation
- Class-label instability
- Camera perspective
- Environmental conditions
- Dataset bias
- System-load effects on performance

Track stability, confidence, and repeated observations do not independently establish identity, intent, threat, or ground truth.

## MVP Release Criteria

The offline MVP is ready for release when:

- The complete test suite passes.
- GitHub Actions passes on `main`.
- A configured video pipeline completes successfully.
- All generated artifacts are valid.
- The latest manifest is schema version 3.
- Archived manifests are preserved.
- Health, statistics, tracks, and run endpoints respond.
- Real run comparison succeeds.
- The latest, historical, and comparison dashboards load correctly.
- The repository is clean and synchronized.
- The database-world-model release commit is tagged `v0.2.0`.

## Future Roadmap

Potential post-MVP work includes:

- Specialized aerial-object datasets
- Detection accuracy evaluation
- Confusion matrices and labeled validation data
- Camera calibration
- Real-world trajectory estimation.
- Run-retention policies
- Live-camera ingestion
- GPU optimization
- Historical video replay
- Additional simulated sensor adapters
- Multi-sensor fusion research
- ROS 2 integration
- Authentication and authorization
- Deployment packaging
- Observability and structured logging

## Status

The current version demonstrates a complete offline vertical slice from recorded video through detection, persistent tracking, SQLite-backed world-model persistence, quality evaluation, auditable run history, historical track queries, performance comparison, tested APIs, and browser dashboards.


## Offline normalized SITL telemetry replay (Phase 70B)

The Flight Operations data-source selector defaults to the unchanged fictional
fleet. Its separate recorded-snapshot view imports only an explicitly selected
local UTF-8 JSON file (maximum 1 MiB). No vehicle, simulator, wire protocol,
network bridge, clock, camera or command connection is added.

The independent closed telemetry contract and normalization policy are version 1.
Replay documents declare at most eight source/session identities and 256 ordered
records. Identifiers are bounded to 128 characters, notes to 1024, nesting to 24,
and both input and output JSON to 1 MiB. Unknown fields/versions, duplicate keys,
non-finite numbers and incorrect types/units are rejected. Timestamp values are
unsigned decimal strings bounded to uint64; receipt/evaluation timestamps use
milliseconds in one explicitly shared receipt clock. Source timestamps may use
ms/us/ns in each declared source clock and are never aligned across sources.

Replay requires explicit evaluation time and per-field freshness intervals plus
reception timeout (positive integer milliseconds, maximum one hour). Values are
stale when age exceeds the interval; the exact boundary remains available at
that recorded evaluation. An invalid/conflicting/regressing/future record is
rejected atomically and never refreshes field or reception timestamps. Rejections
are reported in supplied order. Missing/null values are not zero; an explicitly
supplied missing record clears that field. Previous valid values survive rejected
updates and age normally. Unknown altitude references or absent reference IDs
cannot become accepted altitude. Mode fields remain raw; no mode, link-health,
physical accuracy or readiness interpretation is performed.

Snapshot v1 embeds its replay input and contains derived fields, reception states,
provenance and diagnostics. Import recomputes the complete snapshot and rejects
any mismatch. This establishes software reproducibility, not source authenticity.
Imported field states are historical states at evaluation, never current/live.
Canonical JSON sorts object keys lexically, preserves array ordering, uses compact
JSON and rejects non-finite values. The CLI appends one newline.

All six examples under `web/monitoring-console/examples/telemetry/` are explicitly
fictional normalized contract inputs, not captured MAVLink or genuine SITL output.
`px4.json` and `ardupilot.json` include declared zero scalars to test zero handling;
`missing.json`, `stale.json` and `conflict.json` exercise absent, aged and rejected
records; `unsupported.json` must fail strict input loading.

Using the existing Node toolchain from the console directory:

```bash
node scripts/replay_telemetry.mjs examples/telemetry/px4.json > /tmp/aegis-px4-snapshot.json
```

Output is stdout only; shell redirection is an explicit user write. The CLI reads
one explicit bounded regular local file, rejects symlinks, and emits empty stdout
with exit 2 for invalid input. No automatic report writes occur. A snapshot with
record rejections is rendered successfully with its rejection summary intact.
Select “Recorded offline SITL snapshot” and import that file in Flight Operations.
Only that user-selected file is read; input text is escaped, paths are not executed,
and the restrictive CSP, camera catalog and monitoring fixture remain unchanged.


## Strict fusion admission (SF-1)

The additive Python operations `validate_covariance` and `admit_batch` validate
normalized external-object measurements, declared marginal covariance, provenance
and selected-time eligibility before future estimation. They return structured
admitted/deferred/rejected/duplicate outcomes without changing existing evidence
contracts or the legacy scalar averaging prototype. Exact PSD/rank checks use
standard-library arithmetic; unknown uncertainty and correlation restrictions
remain explicit. Native aircraft telemetry remains on its separate Phase 75D/76A
inspection path. No association, state estimation, tracking or actuation is added.

See [SF1_ADMISSION.md](simulation/SF1_ADMISSION.md) for public examples, supported
measurements, covariance and timing policies, duplicate protection, limits and tests.

SF-2 adds deterministic, non-actuating timing and geometry integration for SF-1
external-object measurements: explicit clock mappings, passive coordinate
transforms, exact linear marginal covariance propagation and acquisition
completeness. See [SF-2 timing and geometry](simulation/SF2_TIMING_GEOMETRY.md)
for contracts, supported operations and limitations.

SF-3 provides a bounded, offline constant-velocity reference estimator for
synthetic trajectories with explicitly known correspondence, exact covariance
updates and reproducible ground-truth evaluation. See
[SF3_REFERENCE_ESTIMATOR.md](simulation/SF3_REFERENCE_ESTIMATOR.md) for the model,
SF-1/SF-2 adapter restrictions, analytical tests and scientific limitations.

---

## Real-Time Counter-Drone Runtime (DeepSeek Branch)

# Aegis

[![Aegis Tests](https://github.com/kams223/aegis/actions/workflows/tests.yml/badge.svg)](https://github.com/kams223/aegis/actions/workflows/tests.yml)

Aegis is an autonomous counter-drone (C-UAS) system. It detects uncooperative drones with a heterogeneous sensor mesh, fuses those observations into precise three-dimensional tracks, assesses them, and dispatches its own drones — Sentinels to investigate and confirm, Interceptors to pursue and neutralize.

The intended end-to-end loop is fully autonomous: **sense → fuse → localize → identify → assess → assign → investigate → intercept → counter → confirm → audit.**

> **Status: research prototype, simulation-only.**
> No live sensors are connected, no physical effector is driven, and no engagement can leave the process. Every capability below is marked *implemented*, *simulated*, or *planned*. Treat this README as the target architecture and the status table as the truth about the code.

---

## Contents

- [Mission](#mission)
- [Operating modes](#operating-modes)
- [System architecture](#system-architecture)
- [Multi-sensor detection](#multi-sensor-detection)
- [Sensor fusion and localization](#sensor-fusion-and-localization)
- [Identification and IFF](#identification-and-iff)
- [Threat assessment](#threat-assessment)
- [Drone support model](#drone-support-model)
- [Sentinel drones](#sentinel-drones)
- [Interceptor drones](#interceptor-drones)
- [Engagement and effectors](#engagement-and-effectors)
- [Operator console and audit](#operator-console-and-audit)
- [Offline validation pipeline](#offline-validation-pipeline)
- [Repository layout](#repository-layout)
- [Installation](#installation)
- [Running the system](#running-the-system)
- [Configuration](#configuration)
- [Status](#status)
- [Safety requirements](#safety-requirements)
- [Legal and regulatory constraints](#legal-and-regulatory-constraints)
- [Limitations](#limitations)
- [Known gaps](#known-gaps)
- [Roadmap](#roadmap)
- [Tests](#tests)

---

## Mission

Aegis defends a defined volume of airspace against drones that are unauthorized, uncooperative, or unidentified.

The system is built around one closed loop:

1. **Detect** — ground and airborne sensors watch the airspace continuously.
2. **Locate** — every observation is transformed into one shared 3D world frame (local ENU, metres).
3. **Fuse** — observations of the same object are combined into a single track with an estimated position, velocity, and covariance.
4. **Identify** — friendly drones are recognized by cryptographic beacon or registration; everything else is classified by observable characteristics.
5. **Assess** — threat is scored from identification, airspace context, trajectory, and behavior.
6. **Assign** — the fleet assigns the cheapest asset that can resolve the track.
7. **Investigate** — a Sentinel closes on the track to confirm identity and refine its position.
8. **Intercept** — an Interceptor receives the refined track, flies an intercept, and executes the selected countermeasure.
9. **Confirm** — the outcome is observed, recorded, and audited.

**Non-goals.** Aegis is not an air-traffic-control system, not a certified aviation product, not a general-purpose weapons platform, and not designed for use against manned aircraft. It is a defensive C-UAS research system operated under an explicit rules-of-engagement envelope.

## Operating modes

Autonomy is a configured property, not a single switch. Three modes are defined:

| Mode | Behavior | Default |
|---|---|---|
| **Advisory** | Detect, fuse, identify, and score only. No tasking, no engagement. | |
| **Supervised** | System assigns and proposes engagements; a human operator approves each one. | **✔** |
| **Autonomous** | System assigns and engages inside the approved ROE envelope without per-engagement approval. | |

Supervised is the default and the only mode that should be used until the safety requirements in [Safety requirements](#safety-requirements) are met. Autonomous mode is a policy setting (`require_human_confirmation = False`), not a separate build — so enabling it is a deliberate, reviewable act.

Kinetic countermeasures are additionally gated by their own policy flag and are never autonomous under the default configuration.

## System architecture

```text
                 ┌───────────────────── sensor mesh ─────────────────────┐
                 │ ground radar · EO/IR camera · RF monitor · acoustic   │
                 │ array · ADS-B receiver · drone mini-radar · RF sniffer │
                 │ · gimbal camera                                       │
                 └───────────────────────────┬───────────────────────────┘
                                             │ Detection3D
                                             v
                                  sensor registry + health
                                             │
                                             v
                          coordinate transforms → shared ENU frame
                                             │
                                             v
                    fusion: Kalman prediction · association · gating
                                             │
                                             v
                   unified tracks  TENTATIVE → CONFIRMED → COASTING
                                             │
                        ┌────────────────────┼────────────────────┐
                        v                    v                    v
                       IFF            airspace monitor      trajectory model
                        └────────────────────┼────────────────────┘
                                             v
                                    threat assessment
                                             │
                                             v
                                   fleet task assignment
                        ┌────────────────────┴────────────────────┐
                        v                                         v
              Sentinels                            Interceptors
         patrol · investigate ·                  pursue · engage ·
         confirm identity · relay                confirm outcome
                        │                                         │
                        └────────────────┬────────────────────────┘
                                         v
                              engagement lifecycle
                        ROE gate → approval → effector
                                         │
                                         v
                    operator console · console API · audit records
```

The two loops that matter operationally:

- **Detection loop** runs at the fusion rate (default 10 Hz) and is fully automatic.
- **Tasking loop** runs on the same cycle, but the *engagement* step is gated by policy and, in the default mode, by a human.

## Multi-sensor detection

Every sensor implements one contract (`SensorAdapter`): `open()`, `poll() → list[Detection3D]`, `get_info()`, `health_check()`. Adding a new modality means writing one adapter — nothing downstream changes.

| Modality | What it contributes | Adapter |
|---|---|---|
| Ground radar | Range, azimuth, elevation → 3D position; long range, all-weather | `sensors/ground/radar.py` |
| EO/IR camera | Bearing, classification features, visual confirmation | `sensors/ground/camera.py` |
| RF monitor | Presence and bearing of control/video links; protocol hints | `sensors/ground/rf_monitor.py` |
| Acoustic array | TDoA bearings; passive, works on RF-silent drones | `sensors/ground/acoustic.py` |
| ADS-B receiver | Cooperative identification of registered aircraft | `sensors/ground/adsb.py` |
| Drone mini-radar | Short-range detection from a Sentinel's vantage point | `sensors/drone_mounted/mini_radar.py` |
| Drone RF sniffer | Close-in RF characterization during investigation | `sensors/drone_mounted/rf_sniffer.py` |
| Gimbal camera | High-resolution bearing and identification at standoff | `sensors/drone_mounted/gimbal_camera.py` |
| Recorded replay | Any of the above, replayed from an NDJSON recording | `sensors/replay.py` |
| Raw radar feed | Polar measurements replayed through admission and geometry | `sensors/radar_feed.py` |

Sensor placement, mounting, and rate are described by `SensorExtrinsics` (position + yaw/pitch/roll) so that ground and airborne sensors share one geometry model. A drone-mounted sensor's extrinsics update from telemetry as the drone flies.

Sensor health is tracked centrally (`runtime/health.py`); a failing sensor degrades the picture rather than stopping it.

**Current state:** every adapter exists with a simulated backend that produces detections from injected ground-truth positions. The hardware-facing production classes are stubs that return no detections.

## Sensor fusion and localization

Fusion is what turns many imperfect observations into one usable track.

- **Shared frame.** All geometry resolves to local ENU metres relative to a configured origin, with WGS84 conversion for interoperability (`core/coordinates.py`).
- **Motion model.** A 6-state constant-velocity Kalman filter per track `[x, y, z, vx, vy, vz]`, with process and measurement noise configurable (`fusion/kalman.py`).
- **Association.** Detections are gated by squared Mahalanobis distance, then assigned to tracks one-to-one (`fusion/association.py`).
- **Track lifecycle.** `TENTATIVE → CONFIRMED → COASTING → DELETED`, with configurable confirmation count, coast allowance, and deletion timeout (`fusion/track_manager.py`).
- **Track state.** Each track carries position, velocity, per-axis covariance, label and label confidence, IFF status, threat score, observation count, first/last seen, and the set of contributing sensors.
- **Multi-sensor contribution.** A track accumulates evidence from every sensor that observes it; the highest-confidence label wins and sensors are added to the contributing set.

Positional uncertainty is a first-class output, not an afterthought: the covariance is reported per track and is consumed by the trajectory model and by the operator display.

## Identification and IFF

Every track is placed in one of five states before it can be acted on:

| Status | Meaning | Engagement implication |
|---|---|---|
| `FRIENDLY_AEGIS` | Aegis-native drone with a valid cryptographic beacon | Never engaged |
| `FRIENDLY_REGISTERED` | Third-party drone with a registered transponder / ADS-B identity | Never engaged |
| `NEUTRAL` | Cooperative aircraft in authorized airspace | Not engaged; monitored |
| `UNKNOWN` | No identification available | Investigation required |
| `HOSTILE` | Confirmed threat after investigation | Eligible for engagement |

Aegis-native drones continuously broadcast an HMAC-SHA256-signed heartbeat (identity, timestamp, position, nonce) with a short validity window, so a friendly cannot be spoofed by replaying an old beacon (`iff/crypto_beacon.py`). The friendly registry holds native assets and third-party registrations, including ICAO addresses and authorized operating zones (`iff/registry.py`).

**The rule that governs the rest of the system:** persistence and confidence never establish identity. A track becomes `HOSTILE` only through explicit identification logic — never because it has been seen many times, and never because it is moving fast.

## Threat assessment

Threat is a weighted composite over independent factors, each of which also produces a human-readable rationale (`threat/scorer.py`):

| Factor | Weight | Source |
|---|---|---|
| Identification | 0.30 | IFF status |
| Airspace violation | 0.25 | Polygon zones with altitude bounds; severity by zone type and proximity (`threat/airspace.py`) |
| Trajectory | 0.20 | Closest approach, closing rate, speed, loitering, vertical flight (`threat/trajectory.py`) |
| Size / payload | 0.15 | Drone classifier (`threat/classifier.py`) |
| Behavior | 0.10 | Velocity and track maturity |

The composite maps to `NONE / LOW / MEDIUM / HIGH / CRITICAL`. Each assessment carries a summary and per-factor rationales so an operator can see *why* a track scored as it did — a score nobody can explain is not usable in a supervisory loop.

## Drone support model

Aegis is designed for heterogeneous fleets. Anything that implements `DroneInterface` can be part of it.

**The contract** (`fleet/drone_interface.py`) is a uniform command surface:

- lifecycle: `connect`, `disconnect`, `arm`, `disarm`, `takeoff`, `land`, `return_to_home`
- movement: `goto(x, y, z, speed)`, `loiter(x, y, z, radius)`
- tactical: `track_target(target_id)`, `engage_target(target_id, countermeasure)`, `abort`
- formation: `set_formation(formation, index, leader_id)`
- telemetry: `get_telemetry()`, `get_onboard_sensors()`, `current_state`, `is_connected`

**Aegis-native drones** are one adapter among several: they speak the Aegis control link and expose a simulation backend today (`fleet/adapters/aegis_native.py`). The simulation backend models flight dynamics, waypoint progress, takeoff/land transitions, and returns plausible telemetry.

**MAVLink vehicles** join through `fleet/adapters/mavlink.py`, which covers PX4 and ArduPilot: arm, takeoff, `goto`, station-holding, return-to-home, land, and telemetry, all converted between Aegis ENU metres and MAVLink NED. It is selected per vehicle in configuration:

```json
{
  "drone_id": "interceptor_02",
  "adapter": "mavlink",
  "capabilities": ["RF_JAMMER", "NET_LAUNCHER"],
  "params": {
    "connection": "udp:127.0.0.1:14541",
    "target_system": 2
  }
}
```

Its `engage_target` raises `NotImplementedError`. Aegis authorizes a commit and hands off; it does not actuate a countermeasure. That is a product boundary, not an unfinished method.

DJI and other vendor adapters are still planned; they implement the same contract.

**Roles are configuration, not hardware.** A drone's role (`SENTINEL`, `INTERCEPTOR`, `THIRD_PARTY`) and its `Capability` flags decide what the task assigner will ask of it. A capable third-party drone can be an interceptor; an Aegis-native drone can be a sensor platform.

| Capability flag | Effect |
|---|---|
| `EO_CAMERA`, `IR_CAMERA`, `RADAR`, `RF_DETECTOR`, `LIDAR` | Can be tasked to sense and investigate |
| `RF_JAMMER`, `NET_LAUNCHER`, `KINETIC` | Can be tasked to engage, with the matching countermeasure |
| `IFF_BEACON`, `ENCRYPTED_LINK`, `GPS_DENIED_NAV` | Trust and resilience features |

Mixing vendors is expected: the fleet manager, task assigner, and controllers never branch on drone type.

**Command authority comes first.** Every vehicle is wrapped in an
authority guard (`fleet/authority.py`) when the system is built, and
starts `SAFE` — a vehicle appearing in the configuration is not flyable
until something grants control:

| Authority | Movement and tactical commands | Safety commands |
|---|---|---|
| `SAFE` | refused | `abort`, `land`, `return_to_home` always work |
| `MANUAL` | refused — a pilot has the sticks | always work |
| `AEGIS` | permitted | always work |

Starting a session is the act that grants `AEGIS`, ending it drops every
vehicle back to `SAFE`. A refused command raises `AuthorityDenied` and is
logged, so a controller that was never authorized is a visible error
rather than a silent no-op. Because the guard sits between the
controllers and the adapter, a new MAVLink or vendor adapter inherits the
rule without implementing it.

**Failsafe runs before tasking.** Every cycle, `runtime/failsafe.py`
reads each vehicle's telemetry and decides whether Aegis still trusts it:

| Condition | Base action | Escalates to |
|---|---|---|
| Heartbeat lost > 2 s | RTL | LAND |
| GPS fix below minimum | HOLD | RTL, then LAND |
| Battery ≤ 30% | WARN (flag only) | HOLD, then RTL |
| Battery ≤ 20% | RTL | LAND |
| Battery ≤ 10% | LAND | — |
| Outside the operating volume | RTL | LAND |

The most severe active condition wins. A condition that persists escalates
one step every 5 s, capped at LAND; clearing it resets the vehicle. When
an action fires, the vehicle's authority is dropped to `SAFE` first, its
engagements are aborted, and then the safety command is issued — all three
are things the authority guard permits while `SAFE`, by design. Because
the check runs before the engagement callback, a vehicle that failed its
health check cannot be tasked in that cycle.

Containment is configured with a top-level `operating_volume` block — a
polygon with altitude bounds, the same shape as a geofence:

```json
"operating_volume": {
  "name": "site_alpha",
  "vertices": [[-200, -200], [200, -200], [200, 200], [-200, 200]],
  "min_altitude_m": 0.0,
  "max_altitude_m": 60.0
}
```

Leave it out and the containment check is disabled; `configs/sitl.json`
declares one, `configs/runtime.json` does not. An `operating` zone is
rejected inside `geofences` — it is not a threat zone and must not feed
the threat scorer.

**System health gates what Aegis may attempt.** `runtime/degradation.py`
turns sensor health into an autonomy level, re-evaluated before every
decision cycle:

| Level | Trigger | Permitted |
|---|---|---|
| `FULL` | every configured sensor healthy | everything |
| `REDUCED` | at least one sensor lost | tasking; **no new hostile designation**; engagements need human review |
| `MINIMAL` | below the engagement minimum | investigation only; no new engagements |
| `BLIND` | no healthy sensors | nothing is tasked |

A sensor must stay unhealthy for `sensor_grace_s` before it counts as
lost, so a single dropped poll does not strip the system's authority. The
level and its reason appear in every run report, and a level change is
logged. The rule this enforces is that a thinner picture must never
produce more aggressive behaviour.

**Deployment gate.** Before a real airframe is handed over, the
configuration has to pass preflight:

```bash
python -m aegis.runtime --preflight --config configs/site.json
```

It exits non-zero when a blocking check fails, so it can gate a launch
script rather than rely on someone reading output.

| Blocking | Advisory |
|---|---|
| No sensors, or a replay recording that is missing | Simulated vehicles in the fleet |
| No vehicles | Engagement threshold above the sensor count |
| No `operating_volume` — containment disarmed | Console token unset |
| Autonomous kinetic release, fail-open timeout, or human confirmation disabled | No engagement or no-fly zone (ROE fails closed) |

`configs/sitl.json` passes. `configs/runtime.json` is refused: it declares
no containment volume, which is correct for a simulator configuration and
wrong for a field one.

**Recording a session.** `--record` writes every detection and every
decision as NDJSON, in the same shape the replay adapter reads:

```bash
python -m aegis.runtime --scenario intruder --record session.ndjson
```

Detections keep their full 3×3 covariance, so a recording can be fed back
through the ingest path with no conversion step. Decision events —
designations, failsafe actions, session boundaries — interleave with them
and the replay loader skips them. Lines are flushed as they are written,
so losing the aircraft does not cost the evidence leading up to it, and a
recording failure disables recording without interrupting the flight.

**Where evidence enters the tracker.** `runtime/ingest.py` is the single
crossing between the strict evidence contracts and the fast tracking path.
A radar detection goes through `admit_batch` — which demands an explicit
basis, a validated covariance, and a known delivery time — then through
`transform_measurement`, which projects it into the ENU frame and
propagates the declared covariance exactly. What comes out is one
`Detection3D` carrying a full 3×3 covariance.

It refuses rather than improvises:

| Condition | Result |
|---|---|
| No elevation angle | `deferred` (`MISSING_ELEVATION`) — no point is invented |
| No declared Cartesian covariance | `deferred` — the tracker never falls back to a shared floor on the evidence path |
| Older than `max_age_seconds` | `deferred` (`STALE_MEASUREMENT`) |
| Same observation twice | `duplicate` — the ledger is held per sensor |
| Foreign clock, no mapping | `deferred` (`CLOCK_MAPPING_REQUIRED`) |

A sensor whose clock is not the run clock supplies a
`BoundedClockMapping`. The detection then carries its **acquisition
interval** rather than a single instant, and the evidence is not
considered available until that interval closes — delivery earlier than
that is deferred as `TEMPORAL_AMBIGUITY` instead of being assumed. A
timestamp outside the mapping's validity window is rejected outright
rather than extrapolated.

The simulator keeps producing `Detection3D` directly; this path is for
real drivers, where the difference between "I measured it" and "I guessed
it" has to survive the whole chain.

`sensors/radar_feed.py` drives it today from a recording of polar
measurements, and is the template a hardware driver should copy: read the
protocol, build a `RadarPolarDetectionMeasurement`, and let admission and
geometry do the rest. Measurements that cannot be admitted are counted by
outcome (`transformed`, `deferred`, `rejected`) rather than silently
dropped.

To run that path in simulation, generate a feed from a scenario's ground
truth and point a `radar_feed` sensor at it:

```bash
python tools/make_feed.py --scenario intruder --duration 30 \
    --out feeds/intruder.ndjson
```

The generator adds range and bearing noise, so the run exercises
admission, the declared covariance, and the rigid transform rather than
replaying clean geometry.

**What a camera can honestly contribute.** A single camera measures a
direction, not a position, so `runtime/bearing.py` gives it two jobs that
do not require inventing a range:

- **confirmation** — if the ray passes within an angular gate of a track,
  the camera is recorded as a contributing sensor on that track. The
  state estimate is untouched, because using the radar's own position as
  a camera measurement would count the same evidence twice;
- **cross-range accuracy** — once a range exists, the camera's angle
  tightens the error across the ray while the ranging sensor keeps the
  error along it. `ray_aligned_covariance` returns that 3×3 in ENU.

Two bearings do intersect, but the resulting covariance is not linear.
Aegis does not estimate a position from rays alone, and says so rather
than pretending otherwise.

## Sentinel drones

Sentinels are the eyes of the fleet. They do not engage.

- **Patrol** assigned sectors at altitude, orbiting a defined point.
- **Investigate** an `UNKNOWN` track: fly to a standoff distance, bring onboard sensors to bear, and gather identifying evidence.
- **Confirm** identity — sensor imagery, RF signature, beacon presence — and update the track's classification.
- **Relay** precise, low-uncertainty positions to the fusion engine, which is what allows an interceptor to be vectored accurately.
- **Hand off** confirmed hostiles to interceptors.

The handoff is the point of the split: a Sentinel's close-range observation collapses the target's positional covariance, so the interceptor does not have to search. `fleet/sentinel_controller.py` implements patrol and investigate behaviour; the classification update is driven by the IFF layer.

## Interceptor drones

Interceptors are the effectors of the fleet. They receive an assignment, not a coordinate.

1. Receive an engagement order naming the track and the selected countermeasure.
2. Maintain continuous track updates from fusion.
3. Compute and fly a lead-pursuit intercept, updating as the target maneuvers.
4. Execute the countermeasure when inside effective range.
5. Report the outcome, which is written to the engagement record.

`fleet/interceptor_controller.py` implements the pursue-and-engage loop in simulation. `fleet/swarm_coordinator.py` handles multi-threat assignment, formation geometry (`line`, `vee`, `stack`), and friendly-vs-friendly deconfliction.

**Current state:** the intercept geometry and tasking are implemented; the final `engage_target` call reaches a simulation stub, and the "confirmed" outcome is set by the controller rather than observed from a sensor. Real kill/defeat confirmation is not implemented.

## Engagement and effectors

Engagements follow a strict, auditable lifecycle (`engagement/manager.py`):

```text
QUEUED → AWAITING_HUMAN → APPROVED → IN_PROGRESS → SUCCESS
                                   ↘             ↘ FAILED
                                    ABORTED (operator deny, kill switch, target lost)
```

**Rules of engagement** (`engagement/roe.py`) are evaluated before every queue:

| Policy | Meaning | Default |
|---|---|---|
| `min_threat_for_engagement` | Minimum threat score to consider action | 0.5 |
| `max_simultaneous_engagements` | Concurrency cap | 3 |
| `require_human_confirmation` | Every engagement needs operator approval | **true** |
| `human_response_timeout_s` | How long an approval request waits | 30 s |
| `auto_escalate_on_timeout` | What a timeout does | **false** (abort) |
| `engagement_zones_only` | Actions restricted to designated zones | true |
| `altitude_ceiling_kinetic_m` | Kinetic ceiling | 500 m |
| `allow_kinetic_autonomous` | Kinetic without human approval | **false** |

**Countermeasure selection** (`engagement/countermeasures.py`) chooses per target and per interceptor capability: RF jamming as the baseline, net capture for slow low-altitude targets, kinetic for high-speed or critical threats when the interceptor carries it. Each class also exposes an effectiveness estimate so the operator can see the expected outcome before approving.

**Effectors** (`engagement/effectors/`) implement one interface — `arm`, `disarm`, `activate(params)`, `abort`, `is_ready`, `remaining_uses` — with per-class state (`IDLE / ARMED / ACTIVE / COOLDOWN / ERROR`) and magazine accounting. Three classes are defined: RF jammer, net launcher, kinetic. All three are simulation stubs; no hardware driver exists.

**Operator control** (`engagement/human_override.py`): approve, deny, inspect pending requests, and an emergency `kill_all()` that aborts every active and pending engagement and is reachable from the console.

## Operator console and audit

The console is a supervised service over one live session. `runtime/service.py`
owns the running simulator and exposes the state and commands an operator
needs; `api/console_routes.py` is a thin HTTP shell over it.

Start the server, set the token, then open `/console`:

```bash
export AEGIS_CONSOLE_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000
```

- Console — <http://localhost:8000/console>
- API documentation — <http://localhost:8000/docs>

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/console/api/snapshot` | Tracks, fleet, engagements, health, session state |
| GET | `/console/api/sessions` | Recorded sessions, newest first |
| GET | `/console/api/sessions/{id}` | One session |
| GET | `/console/api/sessions/{id}/engagements` | Persisted engagements for a session |
| GET | `/console/api/sessions/{id}/events` | Persisted track events for a session |
| POST | `/console/api/session/start` | Start a scenario session |
| POST | `/console/api/engagements/{id}/approve` | Operator approves an engagement |
| POST | `/console/api/engagements/{id}/deny` | Operator denies an engagement |
| POST | `/console/api/emergency-stop` | Abort all engagements and stop the runtime |

**Authentication is mandatory on every route, including the read-only
ones**, because the snapshot is the full air picture. The bearer token is
read from the environment variable named by `console.token_env`
(`AEGIS_CONSOLE_TOKEN` by default); if it is unset the console answers
`503` rather than opening up. A missing secret fails closed.

**Every session is persisted** to `outputs/data/aegis_runtime_sessions.sqlite3`:
one row per session with its scenario, mode, operators, configuration
fingerprint, and outcome; one row per engagement, updated as it moves
through its lifecycle; and an append-only track-event log recording
`confirmed`, `designated`, `engaged`, and `deleted`. Stop the process
mid-engagement and the record survives — that is what makes the
engagement path auditable after the fact.

The world-model API and its dashboards described under
[Offline validation pipeline](#offline-validation-pipeline) are served
from the same process.

**Not yet implemented:** WebSocket streaming (the console polls at 1 Hz),
and retention — session rows accumulate. The world-model API remains
unauthenticated and should stay on loopback.

## Offline validation pipeline

Detection quality has to be measurable, so the repository keeps a complete offline path alongside the live system:

```bash
python -m aegis.pipeline.run_pipeline --config configs/pipeline.json
```

It runs three stages — detection and tracking over a recorded video, per-track summarization, track-quality evaluation — and produces:

```text
outputs/videos/aegis_tracking_output.mp4      annotated video
outputs/data/aegis_track_observations.csv     one row per track per frame
outputs/data/aegis_track_summaries.csv        one row per track
outputs/data/aegis_track_quality.csv          stable / tentative / weak
outputs/data/aegis_processing_metrics.json    throughput and timing
outputs/data/aegis_run_manifest.json          latest run, auditable
outputs/data/runs/<run-id>.json               archived run history
outputs/data/aegis_world_model.sqlite3        run, stage, and track records
```

Run manifests record a run ID, schema version, timestamps, the config path, input metadata, a SHA-256 fingerprint of the input video, model and tracker settings, stage results, quality counts, and performance metrics. Archived manifests are preserved per run, so any result can be reproduced and compared later.

This path is what makes the perception layer testable without launching drones. It is also the regression harness for sensor-adapter and tracker changes.

## Repository layout

```text
aegis/
├── configs/
│   └── pipeline.json              offline pipeline configuration
├── src/aegis/
│   ├── core/                      types, ENU/WGS84 transforms, pinhole model
│   ├── sensors/                   sensor contract, registry, ground + drone-mounted adapters
│   │   ├── ground/
│   │   └── drone_mounted/
│   ├── fusion/                    Kalman filter, association, track manager, fusion engine
│   ├── iff/                       crypto beacon, friendly registry, classifier
│   ├── threat/                    scorer, classifier, airspace monitor, trajectory model
│   ├── fleet/                     drone contract, fleet manager, task assigner,
│   │   │                          sentinel + interceptor controllers, swarm coordinator
│   │   └── adapters/              Aegis-native and third-party drone adapters
│   ├── engagement/                lifecycle manager, ROE, countermeasure selection,
│   │   │                          human override, engagement callback
│   │   └── effectors/             effector interface and RF / net / kinetic stubs
│   ├── runtime/                   event loop, system configuration, health monitor
│   ├── api/                       world-model API, console API, dashboards
│   ├── perception/                YOLO detection + ByteTrack over recorded video
│   ├── pipeline/                  offline stage runner, manifests, comparison
│   ├── world_model/               summaries, quality evaluation, track logging
│   ├── storage/                   SQLite repositories and importers
│   └── visualization/
├── tests/                         unit, API, pipeline, and integration tests
├── pytest.ini
├── requirements.txt
└── requirements-dev.txt
```

## Installation

The reference environment is Windows 11 → WSL2 → Ubuntu 24.04.

```bash
cd /home/ali/Projects/aegis
python3 -m venv /home/ali/venvs/aegis
source /home/ali/venvs/aegis/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt
export PYTHONPATH="/home/ali/Projects/aegis/src"
```

Verify the numerical stack:

```bash
python -c "import numpy, cv2, torch, ultralytics; print(numpy.__version__, cv2.__version__, torch.__version__)"
```

`numpy` is required by the fusion and transform layers. OpenCV, PyTorch, and Ultralytics are only needed for the offline video pipeline.

Optionally install the package itself, which also provides the
`aegis-sim` console script:

```bash
python -m pip install -e .
aegis-sim --scenario intruder
```

## Running the system

**Tests**

```bash
export PYTHONPATH="$PWD/src"
python -m pytest -v
```

**Offline pipeline** (recorded video)

```bash
python -m aegis.pipeline.run_pipeline --config configs/pipeline.json
```

**SITL (PX4 + Gazebo)**

```bash
tools/sitl/run_sitl.sh                                    # two vehicles
python tools/sitl/smoke.py --config configs/sitl.json     # fly a smoke sequence
```

`configs/sitl.json` points Aegis at two simulated vehicles on
`udp:127.0.0.1:14540` and `:14541`. The smoke script connects, proves the
authority guard refuses a command while the vehicle is `SAFE`, grants
control, arms, takes off, flies a square, and returns home. It streams
setpoints at 5 Hz because PX4 leaves offboard mode without them.

`tests/sitl` is collected only when `AEGIS_SITL=1`, so an ordinary test run
never depends on a simulator. See [tools/sitl/README.md](tools/sitl/README.md)
for prerequisites and the list of things the first real run must confirm —
**this path has never been executed**, so treat it as scaffolding.

**Gazebo demo — the whole job, watchable**

```bash
INSTANCES=4 tools/sitl/run_sitl.sh                 # world + 4 vehicles
python tools/demo/fly_hostiles.py --vehicles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543
python tools/demo/radar_bridge.py --hostiles udpin:0.0.0.0:14542 udpin:0.0.0.0:14543
python -m aegis.runtime --config configs/demo.json --scenario live \
    --operator approve --designate zone --record demo.ndjson
```

Two intruders approach, a ground radar sees them, Aegis tracks and
identifies them, declares them hostile inside the protected volume, and
flies the interceptor out. `tools/demo/README.md` has the full runbook,
the port map, and what each stage should print.

There is no radar in Gazebo, so `radar_bridge.py` reads the intruders'
true positions over MAVLink and emits polar measurements to the
`udp_radar` sensor — the same interface a real radar would use. That is
the honest seam: flight and decisions are real, the sensor is a bridge.

**API and dashboards**

```bash
python -m uvicorn aegis.api.server:app --host 127.0.0.1 --port 8000
```

- World-model dashboard — <http://localhost:8000/dashboard/>
- Historical inspection — <http://localhost:8000/dashboard/history.html>
- Run comparison — <http://localhost:8000/dashboard/compare.html>
- API documentation — <http://localhost:8000/docs>

**Simulator** (the main entry point)

```bash
python -m aegis.runtime --scenario intruder
```

This is the reference way to exercise the system. It builds a complete
loop — sensor mesh, fusion, identification, threat assessment, fleet
tasking, engagement — against scripted ground truth, and prints a report.
Nothing physical is touched.

```bash
# full chain, with both operator decisions made explicitly and logged
python -m aegis.runtime --scenario intruder --designate zone --operator approve

# observation only: no tasking, no engagement
python -m aegis.runtime --scenario swarm --mode advisory

# write the run report as JSON
python -m aegis.runtime --scenario mixed --json-out outputs/data/sim.json
```

| Option | Purpose |
|---|---|
| `--scenario` | `intruder`, `friendly`, `mixed`, `swarm`, `evasive` |
| `--mode` | `advisory` (observe), `supervised` (approve each engagement, default), `autonomous` (no per-engagement approval) |
| `--designate` | `none` (unidentified tracks are investigated only, default) or `zone` (declare uncooperative contacts inside the protected airspace hostile, logged per track) |
| `--operator` | `none` (approvals stay pending, default), `approve` / `deny` — a headless stand-in for a person at the console |
| `--duration` | run time in simulated seconds |
| `--json-out` | write the run report as JSON |
| `--log-level` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

Kinetic countermeasures are never autonomous in the simulator, whatever
the mode: `allow_kinetic_autonomous` is fixed off and the default fleet
carries an RF jammer and a net launcher.

Two properties are worth checking by running the two scenarios side by
side. `--scenario friendly --designate zone --operator approve` produces
a `friendly_aegis` track and **no engagement**, because the beacon
authenticates it. `--scenario swarm` produces three tracks, and only as
many engagements as the single interceptor can service.

**Motion models.** `intruder`, `friendly`, `mixed`, and `swarm` fly
straight lines, which flatters both the tracker and the threat scorer.
`evasive` does not: one contact weaves while closing, one loiters in a
slow circle, and one moves as a bounded random walk. The models are
`SinusoidalMotion`, `CircularMotion`, `RandomWalkMotion`, and
`LinearMotion` in `runtime/scenario.py`, and the random walk is seeded so
a run still reproduces.

**Metrics.** Every run is measured against the ground truth it was built
from, so the report states numbers instead of impressions:

```text
tracking           3 objects, 1.00 tracks/object, 4.3 m mean error
ENG-0001           net_capture  min range 58.6 m    range reached yes  duration 7.1 s
```

- **Mean position error** — how close the fused track stayed to the real
  object, in metres. Requires no calibrated camera and no ground-truth
  labels beyond the scenario itself.
- **Fragmentation** — track IDs per physical object. `1.00` means the
  tracker never lost and reacquired; anything above that is a tracking
  failure the status counts hide.
- **Intercept** — minimum and final interceptor-to-target range, whether
  the engagement range was actually reached, and the time from approval
  to completion.

These mirror the metrics the Autonomous Intercept Drone project reports
(relative distance convergence, hit radius) but are expressed in metres
and ground truth rather than image pixels, because Aegis has no seeker
camera.

**Script-level integration checks.** These drive the same components
without the runtime wrapper:

```bash
python tests/test_e2e_kill_chain.py      # detect → identify → assess → engage → confirm
python tests/test_phase7_c2.py           # C2 wiring and emergency abort
python tests/sim_demo.py                 # legacy scripted demo (deprecated)
```

## Configuration

Two configuration surfaces exist:

- **Live runtime** — `configs/runtime.json`, loaded by `SystemConfig.from_file` and validated into immutable dataclasses. It describes the ENU origin, the sensor mesh, the fleet, the protected airspace, the rules of engagement, fusion tuning, controller limits, and the console binding. Adding a sensor or a vehicle is a configuration change, not a code change; the composition root in `runtime/composition.py` maps each entry to an adapter.
- **Offline pipeline** — `configs/pipeline.json`: input video, model, tracker, confidence threshold, inference size, device, output paths, quality thresholds. All output paths must be unique; missing or invalid values fail fast with a clear message.

Configuration is JSON rather than YAML because the offline pipeline already works that way and it needs no extra dependency.

Validation is strict and path-aware — a bad document fails with the offending location:

```text
fleet[0].capabilities[1]: 'PHASER' is not a known capability
geofences[0].vertices: must have at least 3 points
schema_version: 99 is not supported. Supported: [1]
```

Select a different document per run:

```bash
python -m aegis.runtime --config configs/runtime.json --scenario intruder
```

Example pipeline configuration:

```json
{
  "input": { "video_path": "data/videos/test.mp4" },
  "model": {
    "model_path": "yolo11n.pt",
    "tracker_config": "bytetrack.yaml",
    "confidence_threshold": 0.35,
    "image_size": 640,
    "device": "cpu"
  },
  "output": {
    "video_path": "outputs/videos/aegis_tracking_output.mp4",
    "observations_path": "outputs/data/aegis_track_observations.csv",
    "summaries_path": "outputs/data/aegis_track_summaries.csv",
    "quality_path": "outputs/data/aegis_track_quality.csv",
    "processing_metrics_path": "outputs/data/aegis_processing_metrics.json"
  },
  "quality": {
    "minimum_stable_observations": 5,
    "minimum_stable_duration": 0.2,
    "minimum_stable_confidence": 0.5
  }
}
```

## Status

| Subsystem | State | Notes |
|---|---|---|
| Core types, ENU/WGS84 transforms, pinhole model | **Implemented** | Unit tested |
| Sensor contract, registry, health | **Implemented** | |
| Ground sensor adapters (radar, camera, RF, acoustic, ADS-B) | **Simulated** | Production backends return no detections |
| Drone-mounted sensors (mini-radar, RF sniffer, gimbal) | **Simulated** | |
| Camera extrinsics for a level ground camera | **Implemented** | `SensorExtrinsics.from_look_at`; the Euler constructor cannot express one |
| Kalman filter, track lifecycle | **Implemented** | Measurement noise is configurable; the old 1 m default made velocity estimates jitter |
| Detection association | **Partial** | Greedy, not optimal; coasting tracks are now re-associated |
| Cross-sensor track merging | **Partial** | Detections in one cycle fold into one track; a sensor that reports `covariance_m2` gets its own association gate and filter weight, the rest share a 20 m floor |
| Replay sensor adapter | **Implemented** | NDJSON recordings drive fusion at real time or faster; this is the contract a hardware driver must satisfy |
| IFF beacon and registry | **Implemented** | Beacon verification tested end to end in the simulator |
| Track-level friendly matching | **Partial** | Works via beacon on the detection; registry lookup by track ID still cannot match |
| Threat scoring | **Implemented (heuristic)** | Size and payload are inferred from speed, not measured |
| Fleet manager, task assigner | **Implemented** | Availability is released when an engagement completes |
| Command authority | **Implemented** | Vehicles start `SAFE`; movement commands are refused until Aegis is granted control, and safety commands are never gated |
| Failsafe supervision | **Implemented** | Heartbeat, GPS, battery, and containment checks; escalation to LAND; authority dropped and engagements aborted before the safety command |
| Degradation policy | **Implemented** | Sensor health maps to `FULL`/`REDUCED`/`MINIMAL`/`BLIND`; consulted before designation, engagement, and tasking |
| Evidence ingest bridge | **Implemented; driven by `radar_feed`** | Radar polar → `admit_batch` → `transform_measurement` → `Detection3D`; refuses rather than fabricating geometry or accuracy |
| Deployment preflight | **Implemented** | `--preflight` refuses a configuration with no containment volume, no sensors, or loosened engagement governance |
| Session capture | **Implemented** | `--record` writes detections and decisions as NDJSON that the replay adapter reads back |
| Camera contribution | **Partial** | A bearing confirms a track and tightens cross-range error once a range exists; no position is estimated from a single ray |
| Live Gazebo demo | **Implemented, unproven end to end** | `udp_radar` sensor, radar bridge, intruder flight script, and `configs/demo.json`; the orchestration has not been run |
| MAVLink vehicle adapter | **Implemented, untested on hardware** | PX4/ArduPilot commands and telemetry with explicit ENU↔NED conversion; `engage_target` raises by design |
| Sentinel controller | **Implemented** | Standoff investigate; confirmation deferred to IFF |
| Interceptor controller | **Simulated** | Engagement speed and range are configurable; the outcome is still set by the controller |
| Engagement lifecycle and ROE | **Implemented** | Policy evaluation unit tested; completed engagements are not re-queued |
| Effectors (RF, net, kinetic) | **Interface only** | No hardware driver; the simulator calls the drone adapter, not an effector |
| Runtime event loop | **Implemented** | Entry point `python -m aegis.runtime`; concurrent sensor polling with per-sensor timeouts |
| Runtime configuration | **Implemented** | `configs/runtime.json`, validated on load; fleet, mesh, zones, ROE, and controller limits are data |
| Operator console | **Implemented** | Token-gated API and page; sessions, engagements, and track events persisted to SQLite |
| Swarm formation and deconfliction | **Partial** | Geometry implemented; `set_formation` on drones is a no-op |
| Offline pipeline, world model, SQLite, dashboards | **Implemented** | The mature, well-tested part of the codebase |

## Safety requirements

Autonomy in this domain carries a failure mode that no amount of testing removes: a misidentification that results in action against something that is not a threat. The following are treated as requirements, not features. Each must hold before autonomous mode is considered.

| Requirement | Why | Code status |
|---|---|---|
| **Identification before action** — `UNKNOWN` is never engageable | Persistence is not identity | **Enforced** in the runtime: an unidentified track is investigated only, and hostility requires an explicit designation (zoned policy or operator action), logged per track |
| **No fail-open oversight** — a timeout aborts, never approves | Silence must not become consent | **Partial**: the runtime forces `auto_escalate_on_timeout` off, but `ROEEngine` still contains an auto-approve path a direct caller could enable |
| **Geofence enforcement** — actions only inside authorized zones | Prevents action over civilians and outside jurisdiction | **Enforced** in `ROEEngine`: engagement requires the track to be inside an `ENGAGEMENT` or `NO_FLY` volume, and a missing airspace model denies rather than allows |
| **Kinetic requires explicit human release** | Irreversible and lethal | **Enforced** by default; one flag disables it |
| **Measured vs. inferred separation** — inferred attributes cannot select a weapon class | A speed-based guess must not choose a lethal effect | **Not implemented** |
| **Effector interlocks** — arm, range check, magazine, abort | Prevents unintended or repeated actuation | **Interface only** |
| **Emergency stop** — one action aborts everything | The operator must always be able to stop it | **Implemented** |
| **Complete audit trail** — every decision and rationale persisted | Accountability and post-incident review | **Partial**: sessions, engagements, and track events are persisted; failsafe events are logged but not yet stored |
| **Operator authority** — deny always available and always effective | Human judgement overrides the system | **Implemented** |
| **Vehicle failsafe** — lost link, lost GPS, low battery, geofence breach | A vehicle Aegis cannot trust must not stay in the fight | **Implemented**: a base action per condition, escalation to LAND, authority dropped to `SAFE`, and that vehicle's engagements aborted |
| **Degradation policy** — sensor loss reduces autonomy, never increases it | Uncertainty must not increase aggression | **Implemented**: `FULL → REDUCED → MINIMAL → BLIND`, consulted before designation, engagement, and tasking |

Two failure modes deserve explicit mention because they are common in systems like this:

- **False-positive convergence.** A flock of birds, a manned aircraft, or a friendly with a failed beacon must degrade toward *investigate*, never toward *engage*. The burden of proof sits on the engagement, not on the target.
- **Automation complacency.** An operator who approves everything is not a safeguard. Approval latency, approval rate, and override rate should be monitored as safety indicators.

## Legal and regulatory constraints

Counter-UAS activity is heavily regulated and the rules differ by country. Before operating anything beyond simulation:

- **Radio interference** (jamming, spoofing) is generally restricted to authorized government actors and is illegal for private parties in most jurisdictions.
- **Kinetic action** against aircraft is, in most legal systems, reserved to state authority under defined conditions.
- **Airspace and aviation law** governs operating your own drones and constrains interference with others.
- **Spectrum law** governs transmit power, bands, and licensing.
- **Privacy and surveillance law** applies to camera, RF, and acoustic collection.
- **Export control** may apply to the system and its components.

Confirm the applicable authority, licensing, and rules of engagement for your jurisdiction before any live deployment. This repository does not grant any of them.

## Limitations

- Everything runs against simulated sensors; the MAVLink adapter has never been flown against a real autopilot.
- The drone classifier infers size and payload from speed; micro and mini classes are unreachable and payload is never measured.
- Detection association is greedy rather than optimal.
- Cross-sensor merging folds same-cycle detections into one track. Sensors that report `covariance_m2` get their own gate and filter weight; the rest share a 20 m noise floor, so an RF bearing without range will still spawn stray tracks.
- Threat weights are hand-set heuristics, not calibrated against labelled incident data.
- Effective range, engagement geometry, and countermeasure effectiveness are unvalidated assumptions.
- The offline detector is a general-purpose pretrained model; labels may be wrong and confidence is not semantic accuracy.
- Movement in the offline pipeline is measured in image pixels; the camera is not calibrated.
- Processing is offline rather than real time; CPU inference is slower than source frame rate.
- Archived run data has no retention policy.
- The world-model API is unauthenticated; only the operator console routes are token-gated. Keep both on loopback.

## Known gaps

Defects found during review that are still open, recorded here so they
are not lost:

- Track IDs are generated (`T-<timestamp>-<suffix>`) and cannot match the friendly registry, which is keyed by drone ID. Friendly identification therefore depends on the beacon carried by the detection, not on registry lookup at track level.
- `interceptor_controller` marks an engagement `SUCCESS` immediately after issuing `engage_target`, without confirmation from a sensor.
- `engagement/effectors` defines `RFJammer`, `NetLauncher`, and `KineticEffector` twice, in two modules, and nothing in `src/` instantiates them.
- `fusion/fusion_engine.py` defines a second, unrelated `FusionEngine`; `fusion/test_fusion.py` is a script that executes on import.
- Several modules reach into private drone attributes (`_x`, `_y`, `_z`) instead of telemetry.
- `engagement.callback` updates the track's engagement state only to `QUEUED`; the record moves on, the track does not.
- Sensor health is recorded, reported, and now constrains behaviour through the degradation policy; there is no automatic *repair*, so a lost sensor stays lost until it recovers.
- The console polls at 1 Hz; WebSocket streaming is not implemented.
- Runtime session rows accumulate without a retention policy.
- `tests/sim_demo.py` is a legacy script: it now runs, but it duplicates the simulator and keeps a scripted designation shortcut.

Fixed in recent passes: the `sim_demo.py` syntax error, async test
collection, the `httpx`/`httpx2` mismatch, tracked `.pyc` files, coasting
tracks being excluded from association, whole-cycle duplicate track
births, the impossible level-camera extrinsics, the 1 m Kalman
measurement-noise default, and the hard-coded fleet and mesh in the
runtime (now configuration-driven).

## Roadmap

**Correctness of the picture**

- Cross-sensor track initiation and merging: per-sensor measurement covariance instead of one shared figure.
- Optimal assignment instead of greedy.
- Measured attributes: range-gated size estimation, RF fingerprinting, calibrated camera geometry.
- Track-level IFF matching and beacon expiry handling.

**Trust and safety**

- Fail-closed approval timeouts; remove the auto-escalate path.
- Real effector interlocks, arm/range/magazine checks, and outcome observation.
- Persistent, tamper-evident engagement audit log.
- Degradation policy: sensor loss reduces autonomy rather than increasing it.

**Fleet and integration**

- MAVLink/PX4 adapter; vendor adapters for third-party interceptors.
- Authentication and authorization on the world-model API.
- Websocket streaming and session retention for the console.
- Health-driven degradation policy: sensor loss reduces autonomy.

**Validation**

- Recorded multi-sensor datasets with labelled ground truth.
- Detection and identification metrics: precision, recall, confusion, time-to-confirm.
- Scenario regression suite covering birds, manned aircraft, and beacon failure.

## Tests

```bash
export PYTHONPATH="$PWD/src"
python -m pytest -v
```

Async tests run under `pytest-asyncio` in `auto` mode, configured in
`pytest.ini`. CI installs `requirements-dev.txt`, compiles every module
(`compileall`), runs the suite, and smoke-tests the simulator entry
point.

Focused runs:

```bash
python -m pytest tests/test_runtime_cli.py -v
python -m pytest tests/test_pipeline.py tests/test_pipeline_config.py -v
python -m pytest tests/test_api.py tests/test_historical_track_api.py -v
python -m pytest tests/test_run_manifest.py tests/test_run_comparison.py -v
```

`tests/test_runtime_cli.py` covers the simulator end to end: a
designated intruder is engaged and resolved, a beacon-authenticated
friendly is never engaged, advisory mode produces no engagements, and
the loop stops when asked. It also pins the two fusion properties that
make a multi-sensor picture usable — one object seen by several sensors
is one track, and a coasting track is reacquired rather than duplicated.

The phase scripts also run standalone, without pytest:

```bash
python tests/test_phase1_core.py     # core types, coordinates, runtime skeleton
python tests/test_phase2_sensors.py  # sensor mesh
python tests/test_phase3_fusion.py   # fusion, IFF, beacon
python tests/test_phase4_threat.py   # threat assessment
python tests/test_phase5_fleet.py    # fleet and tasking
python tests/test_phase6_engagement.py # engagement, ROE, effectors
python tests/test_phase7_c2.py       # C2 wiring, emergency abort
python tests/test_e2e_kill_chain.py  # full chain
```

Full model inference is excluded from CI because it requires model weights, a recorded video, and substantially more processing time.
