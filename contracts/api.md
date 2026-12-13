# Inspectra API Documentation

**Project:** Inspectra – PCB Inspection System  
**Version:** 1.0.0  
**Backend:** FastAPI  
**Database:** AWS DynamoDB (source of truth; see [1.3](#13-persistence-and-restarts))  
**Image Storage:** AWS S3, bucket `inspectra-pcb-storage-2026` (local `storage/` folder is only a cache)  
**API Base URL:** `http://127.0.0.1:8000`

Example responses for every endpoint are in [`mocks/`](mocks/).

---

## 1. Overview

The Inspectra backend provides APIs for PCB registration, inspection processing, image uploads, defect detection results, conveyor segregation and dashboard analytics.

The backend communicates with:

- **Simulation (M1):** Receives PCB inspection requests and camera-region images.
- **AI (M2):** Receives YOLO model predictions and decision logic.
- **Cloud + CV (M3):** Retrieves golden-reference images, runs OpenCV comparison and manages AWS resources.
- **Frontend (M6):** Provides inspection results, history and dashboard statistics.

### 1.1 Conventions

- **Timestamps** are UTC ISO-8601 with a `Z` suffix and no fractional seconds: `2026-12-04T10:00:00Z`.
- **Regions are per board.** The camera moves along X only. When a board is registered, the backend works out its *scan plan* from the board's size and the camera calibration in `config/machine.yaml` (see [1.2](#12-scan-plan)). `total_regions` therefore differs between boards; region numbers run from `1` to the board's `total_regions`.
- **Image sizes are free.** Region and reference images may have any pixel size at or above the board's minimum (`processing.min_px_per_mm`). They are resampled to the canonical resolution (`processing.px_per_mm`) and aligned before comparison.
- **Coordinates:** board millimetres have their origin at the board's top-left corner, X along the direction of camera travel.
- **Storage keys** (`s3_key`, `reference_regions`, `annotated_images`) are S3 object keys in the bucket, laid out per board and per inspection:
  - `boards/{board_id}/golden/`: the golden image (`golden.<ext>`) and the straightened board (`golden_board.png`);
  - `boards/{board_id}/references/region_{n}.<ext>`: golden references;
  - `inspections/{id}/regions/region_{n}.<ext>`: the camera's region images;
  - `inspections/{id}/annotated/region_{n}.png`: annotated results;
  - `inspections/{id}/{node}_log.csv`: machine-node logs (3.9a);
  - `identifications/{id}/`: overview frames, the stitched overview, photos.
- **Image URLs:** a stored file is served at `GET /files/{storage_key}`, for example `/files/inspections/INS-001/regions/region_1.jpg` (3.11). Responses that include images also give the ready-made URL.
- **Errors** are returned as `{"detail": "<message>"}` with a 4xx status code. Request-validation errors use `422`.

### 1.2 Scan plan

For a board of `W x H` mm and a camera field of view `FOV_x x FOV_y` mm (`resolution_px x mm_per_px`):

- The board must fit the field of view vertically (`H <= FOV_y`); otherwise registration fails with `422`.
- Neighbouring frames must overlap so the region images can be **stitched** into one board image. The plan keeps at least `min_overlap` even when two neighbouring frames are off by up to `max_position_error_mm` (belt overshoot): `max_step = FOV_x * (1 - min_overlap) - max_position_error_mm`.
- The camera aims **relative to the board**: `inspection.scan_plan.camera_targets(plan, board_offset_mm, repeatability_mm)` adds the measured belt overshoot to every planned position, and moves the first and last frames outwards by the X axis's repeatability, so the board's edges are always inside a frame. Aiming at the plan alone would leave the first 0-3 mm of every board uninspected.
- `total_regions` = `1` if `W <= FOV_x`, else `ceil((W - FOV_x) / max_step) + 1`.
- Frames are spaced evenly: `step_mm = (W - FOV_x) / (total_regions - 1)` and region `n` is taken at `x_mm = (n - 1) * step_mm`. The last frame ends exactly at the board edge. `overlap` is the planned overlap (`1 - step_mm / FOV_x`).
- On upload, the backend checks the **actual** overlap between a frame and its already-uploaded neighbours (from their `scan_x_mm`) and rejects the frame (`422`) if it is below `min_overlap`.
- [`inspection/stitch.py`](../inspection/stitch.py) joins the region images: it places each at its `scan_x_mm`, refines the placement by matching the shared overlap strip, and blends the seams.
- Each region covers the board window `[x_mm, x_mm + width_mm] x [0, H]`.

All modules use the same implementation: [`inspection/scan_plan.py`](../inspection/scan_plan.py) (`python -m inspection.scan_plan 53 27` prints a plan). Example for a 53 x 27 mm board ([`mocks/scan_plan.json`](mocks/scan_plan.json), shortened):

```json
{
  "board_width_mm": 53,
  "board_height_mm": 27,
  "total_regions": 2,
  "step_mm": 17.0,
  "overlap": 0.5278,
  "camera": {
    "resolution_px": [800, 1280],
    "mm_per_px": 0.045,
    "fov_width_mm": 36.0,
    "fov_height_mm": 57.6,
    "canonical_px_per_mm": 40,
    "min_px_per_mm": 20,
    "max_position_error_mm": 3
  },
  "regions": [
    {
      "region_no": 1,
      "x_mm": 0.0,
      "width_mm": 36.0,
      "overlap_with_previous": 0.0,
      "min_width_px": 720,
      "min_height_px": 540,
      "canonical_width_px": 1440,
      "canonical_height_px": 1080
    }
  ]
}
```

| Region field | Meaning |
|---|---|
| `x_mm` | Planned camera position (left edge of the window) |
| `width_mm` | Window width (the field of view, or the board width for a one-frame board) |
| `overlap_with_previous` | Overlap with region `n - 1` |
| `min_width_px`, `min_height_px` | Smallest accepted image for this region |
| `canonical_width_px`, `canonical_height_px` | Size after resampling to `canonical_px_per_mm` |

### 1.3 Persistence and restarts

Dashboard-facing inspection reads (`GET /inspections`, `GET /inspections/{id}`
and `GET /stats`) read DynamoDB directly, using strongly consistent reads.
They do not substitute the backend's in-memory working state when the cloud
is unavailable; they return `503` instead. A change that has not yet been
persisted is not visible there until its write succeeds. List and statistics
requests scan the table, which incurs read capacity on each request; scans are
not transactionally consistent snapshots across concurrent writes.

The registered PCB list uses `GET /boards?source=cloud`, which scans the
Boards table with strongly consistent reads and returns `503` on read failure.
The default `GET /boards` continues to read the machine's in-memory working
cache; changing the registered list does not remove a cached design used by
an active inspection. The dashboard refreshes the cloud-backed list every
three seconds, consuming DynamoDB read capacity.

Golden-image duplicate checks and automatic identification also select their
candidate designs from the current `Boards` table. A board deleted from
DynamoDB is not a candidate for new checks, even while an older in-memory copy
is still held for active work. Manual photo selection also requires a current
cloud record. If DynamoDB cannot be read, these operations return `503`
instead of matching against stale designs.

Board and inspection records are stored in DynamoDB. Golden-board files and
the annotated stitched inspection image are stored in S3; individual inspection
region images and per-region annotated images are kept on the backend's local
storage. Identification records may be memory-only as described below.

| Table | Key | Holds |
|-------|-----|-------|
| `Boards` | `board_id` | registered designs: size, scan plan, golden-reference keys and metadata, golden-image analysis |
| `Inspections` | `inspection_id` | the whole inspection: status, scan plan, region metadata, decision, defects, CV candidates, model version, timings, sorting, `machine_logs`, error |
| `InspectraIdentifications` | `identification_id` | overview sweeps and photo identifications. **Optional, not yet created**: while it does not exist, identifications are kept in memory only (see below) |
| `InspectraMachineEvents` | `inspection_id` + `event_key` | machine-node events (3.9a) |

- **Creating** a board, inspection or identification answers `503` if DynamoDB did not store it, and `409` if a record with that ID already exists (also one this process has not seen): nothing is accepted that a restart would lose, and nothing is overwritten.
- **Uploaded images** (golden image, references, region images, overview frames) are stored in S3 before they are recorded; if S3 refuses one the upload answers `503` and can be sent again.
- **Changes** to existing records (status, results, sorting, log status) and **files the backend makes** (annotated images) are retried in the background when DynamoDB or S3 fails, from the latest state; a delayed retry never overwrites a newer change. The result of an inspection is never dropped because a write failed.
- **On startup** the backend reloads every record from DynamoDB. Inspections that were `inspecting` when it stopped become `error` with an explanation and FAILED machine events; they are not rerun automatically, but their images are in S3, so `POST /inspections/{id}/run` runs them again. Identifications that were `processing` become `failed`. Machine-log and file uploads still pending are retried. `GET /health` reports this under `storage` (`records_loaded`, `unsaved_changes`, `recovery`).
- **Identifications without their table.** `InspectraIdentifications` (partition key `identification_id`, String; no sort key, no index; on-demand capacity) does not exist yet. Until it is created, identification records are kept in memory only: identification and photo inspection work normally, nothing is reported as saved, no writes are retried, and `GET /health` lists `"memory_only": {"identification": "<reason>"}`. After a restart those identifications are gone (`404`); the boards and inspections they led to are not. Set `INSPECTRA_IDENTIFICATIONS_TABLE` to another table name, or to an empty value to run memory-only on purpose.
- **Large records.** DynamoDB refuses items over 400 KB. A record above ~350 KB keeps its largest fields in S3 as JSON (`{boards|inspections|identifications}/{id}/record/{field}.json`) with `{"__s3_json__": "<key>"}` in their place; they are read back when the record is loaded. If S3 cannot be read the load is retried, never completed without them.
- **A registration that fails** (from a golden image) removes its board record and the files it had stored, locally and in S3; only that request wrote under its freshly assigned ID. A design is never inspectable before all its golden references are stored.
- **Images in the dashboard** are served by the backend (`GET /files/{key}`, 3.11): from the local cache, or downloaded from S3 into it when missing. The bucket stays private; no presigned URLs are needed.
- Run **one** backend process: each keeps a cache of the records it works on.

**S3 layout** (bucket `INSPECTRA_S3_BUCKET`, default `inspectra-pcb-storage-2026`):

```text
boards/{board_id}/golden/golden.{ext}            original golden image
boards/{board_id}/golden/golden_board.png        straightened, at camera.canonical_px_per_mm
boards/{board_id}/references/region_{n}.{ext}    golden reference per camera region
inspections/{id}/regions/region_{n}.{ext}        captured region images
inspections/{id}/annotated/region_{n}.png        annotated results
inspections/{id}/stitched.png                    the input regions stitched (3.9a)
inspections/{id}/{node}_log.csv                  machine-node logs (3.9a)
identifications/{id}/...                         overview frames, overview / board images, photo
{kind}s/{id}/record/{field}.json                 fields of records too large for DynamoDB
```

## 2. Common Data Structures

### 2.1 Board

Represents a registered PCB.

```json
{
  "board_id": "PCB-001",
  "board_name": "Test PCB",
  "width_mm": 53,
  "height_mm": 27,
  "total_regions": 5,
  "reference_regions": [
    "boards/PCB-001/references/region_1.png",
    "boards/PCB-001/references/region_2.png",
    "boards/PCB-001/references/region_3.png",
    "boards/PCB-001/references/region_4.png",
    "boards/PCB-001/references/region_5.png"
  ],
  "status": "registered",
  "created_at": "2026-12-04T10:00:00Z",
  "scan_plan": { "...": "see 1.2" }
}
```

`board_id` is assigned by the backend (`PCB-0001`, `PCB-0002`, ...) unless a client supplies one; it may contain only letters, digits, `-` and `_` (maximum 64 characters). `total_regions` and `scan_plan` are computed by the backend.

Boards also carry:

- `width_mm`, `height_mm`, `total_regions` and `scan_plan`: always set. Every design is registered with its physical size; the machine never sets or changes it (its overview only checks incoming boards against it).
- `description`: optional free text, or `null`.
- `references_complete` (all regions have a golden reference: the design can be inspected) and `identifiable` (compared with unknown boards).
- `registered_from`: `"region_images"` or `"golden_image"`.
- `golden`: `null`, or for a board registered from one golden image: `image_url`, `board_image_url`, `analysis` (3.1b), `features`, `max_inspectable_mm`, `full_detail_mm`, `detected_px` (the board in the image, `[width, height]` px) and `px_per_mm` (`{"width": ..., "height": ...}`, the image's detail along each axis).
- `created_at`: the registration time.

### 2.2 ReferenceRegion

Represents one golden-reference camera region.

```json
{
  "board_id": "PCB-001",
  "region_no": 1,
  "planned_x_mm": 0.0,
  "scan_x_mm": 0.0,
  "width_px": 688,
  "height_px": 1080,
  "px_per_mm": 40.0,
  "s3_key": "boards/PCB-001/references/region_1.png"
}
```

`width_px` and `height_px` are read from the image. `px_per_mm` = `width_px / width_mm` of the region, i.e. the image is taken to span the region's window horizontally.

### 2.3 RegionImage

Represents an image captured during PCB inspection.

```json
{
  "inspection_id": "INS-001",
  "region_no": 1,
  "planned_x_mm": 0.0,
  "scan_x_mm": 0.0,
  "width_px": 800,
  "height_px": 1280,
  "px_per_mm": 22.222,
  "s3_key": "inspections/INS-001/regions/region_1.jpg"
}
```

`planned_x_mm` comes from the scan plan; `scan_x_mm` is the position the camera actually stopped at (reported by the simulator / encoder), so belt overshoot is known.

### 2.4 InspectionRequest

```json
{
  "board_id": "PCB-001"
}
```

### 2.5 Defect

Represents a detected PCB defect.

```json
{
  "class": "open",
  "bbox": [120, 240, 180, 300],
  "bbox_mm": [2.58, 5.16, 3.87, 6.45],
  "confidence": 0.92,
  "source": "AI",
  "region_no": 1
}
```

Fields:

- `class`: Defect category. Must be one of the identifiers below.
- `bbox`: Bounding box coordinates `[x1, y1, x2, y2]` in pixels of the uploaded region image. M2 and M3 report this.
- `bbox_mm`: The same box on the board in mm, added by the backend: `x = scan_x_mm + x_px / px_per_mm`, `y = y_px / px_per_mm`. The same defect seen in two overlapping regions (same class, `bbox_mm` IoU ≥ 0.5) is reported once, keeping the higher confidence.
- `confidence`: Detection confidence, from `0` to `1`.
- `source`: `AI` or `CV`.
- `region_no`: Camera scanning region.

Supported defect classes. All modules must use these exact identifiers:

| `class` | Meaning |
|---|---|
| `open` | Open circuit |
| `short` | Short circuit |
| `mousebite` | Mousebite |
| `spur` | Spur |
| `spurious_copper` | Spurious copper |
| `pin_hole` | Pin-hole / missing hole |

### 2.6 Timings

All values are in milliseconds.

| Field | Meaning |
|---|---|
| `upload_ms` | Total server time spent receiving and storing the region images |
| `cv_inspection_ms` | OpenCV comparison time (M3) |
| `ai_inspection_ms` | YOLO inference time (M2) |
| `total_inspection_ms` | CV + AI + decision logic |

### 2.7 InspectionResult

```json
{
  "inspection_id": "INS-001",
  "board_id": "PCB-001",
  "decision": "FAIL",
  "defects": [],
  "timings": {
    "upload_ms": 480,
    "cv_inspection_ms": 250,
    "ai_inspection_ms": 450,
    "total_inspection_ms": 700
  },
  "model_version": "v1"
}
```

Possible decisions:

- `PASS`: no defects.
- `FAIL`: at least one defect with confidence ≥ `decision.fail_confidence` (from `config/machine.yaml`, currently `0.5`).
- `REVIEW`: only low-confidence defects.

`REVIEW` boards are sent to the FAIL tray and flagged on the dashboard.

### 2.8 Inspection Status

| Status | Meaning |
|---|---|
| `receiving` | Waiting for region images |
| `inspecting` | Inspection running |
| `done` | Result available |
| `error` | Inspection failed; see `error`. Can be retried with `POST /inspections/{id}/run` |

---

# 3. API Endpoints

## 3.1 Register a PCB

**Endpoint:** `POST /boards`

**Purpose:** Registers a new PCB and its golden-reference information.

**Request Body:**

```json
{
  "board_name": "Test PCB",
  "width_mm": 53,
  "height_mm": 27
}
```

`board_id` is optional and normally left out: the backend assigns the next free `PCB-NNNN` and returns it. A client that names its designs may still send one (`409` if taken).

`reference_regions` (list of storage keys) is optional. If you include it, it must have exactly one entry per region of the board's scan plan. Usually you leave it out and upload the reference images afterwards with [3.3](#33-upload-golden-reference-image).

**Success Response: `201 Created`**

```json
{
  "message": "Board registered successfully",
  "board_id": "PCB-001",
  "status": "registered",
  "total_regions": 5,
  "scan_plan": { "...": "see 1.2" }
}
```

**Errors:** `409` if the board is already registered. `422` if the board is taller than the camera's field of view or wider than the X axis can scan. `400` if `reference_regions` has the wrong number of entries.

---

## 3.1a Preview a Scan Plan

**Endpoint:** `GET /scan-plan?width_mm=53&height_mm=27`

**Purpose:** Returns the scan plan a board of this size would get, without registering it (used by the registration form). Response: a scan plan as in [1.2](#12-scan-plan). `422` if the board cannot be scanned.

**Endpoint:** `GET /camera`

**Purpose:** Returns the camera calibration (`camera` object of [1.2](#12-scan-plan)). See [`mocks/camera.json`](mocks/camera.json).

---

## 3.1b Register from One Golden Image

This is how the dashboard registers a design: from one image of a defect-free board, **of any pixel size**, and the board's **physical width and height in mm**, both required. Manufacturers know their boards' dimensions; an image's pixels have no physical size, so the size is never estimated from the image, a file's dpi or the machine. (Machines may still use 3.1 + 3.3: typed size, one reference per camera position.)

Width is the board's horizontal side in the image. The board must lie on a plain, contrasting background or fill the image (cropped to its outline).

**Checks** (`inspection/golden_reference.py`), the same for analyse and register:

1. **Dimensions:** `width_mm` and `height_mm` present, numeric, finite and greater than 0 (`422` otherwise).
2. **Boundary** (`locate_board`): the board's outline against the background; when the outline is broken (dark parts on a dark background, connectors overhanging the edge), the board's solder-mask colour; for an image cropped to the board, the whole image, with a warning to check the preview. A board running off the image, or no clear board, is refused (`422`).
3. **Proportions** (`resolve_scale`): `image_ratio = board_px width / height` and `pcb_ratio = width_mm / height_mm` must agree within 3%: `abs(image_ratio - pcb_ratio) / pcb_ratio <= 0.03`. Otherwise `422`: check the dimensions, or upload the correct image. The image is never stretched to fit.
4. **Detail** (`check_resolution`): `px_per_mm_x = board_px width / width_mm` and `px_per_mm_y = board_px height / height_mm` must both be at least `camera.min_px_per_mm` (20), else `422`. Below the camera's own detail (`min(native_px_per_mm, canonical_px_per_mm)`, 22.2 px/mm) there is a warning: fine features are softer than in the camera's images, so some good boards may go to `REVIEW`. An enlarged image passes the check but adds no detail.
5. **Scan plan** (`inspection/scan_plan.py`): from the size; a board the camera cannot scan (taller than the field of view, wider than the X travel) is `422`.

### Analyse: `POST /boards/golden/analyze` (multipart) → `200`

Fields: `file` (image), `width_mm`, `height_mm` (all required). Registers nothing: the registration screen shows the result, with the outline drawn on the image, for the operator to confirm.

```json
{
  "analysis": {
    "located_by": "detected",
    "image_px": [1400, 760], "board_px": [1280, 640], "angle_deg": 1.5,
    "corners_px": [[60, 58], [1340, 91], [1323, 731], [43, 698]], "rectangularity": 0.99,
    "width_mm": 40.0, "height_mm": 20.0,
    "px_per_mm": 32.0, "px_per_mm_x": 32.0, "px_per_mm_y": 32.0,
    "image_ratio": 2.0, "aspect_error_percent": 0.0, "aspect_tolerance_percent": 3.0,
    "scale_source": "user_dimensions", "measured": true, "aspect": 2.0, "warnings": []
  },
  "board_preview": "data:image/jpeg;base64,...",
  "max_inspectable_mm": [64.0, 32.0],
  "full_detail_mm": [57.6, 28.8],
  "scan_plan": { "...": "see 1.2" },
  "plan_error": null,
  "features": {
    "layout_keypoints": 412, "appearance_px": [320, 160],
    "identification_px_per_mm": 8.0, "aspect": 2.0, "distinctive": true
  },
  "similar_designs": [
    { "board_id": "PCB-0003", "board_name": "Controller", "score": 0.97,
      "same_size": true, "likely_same_design": true }
  ],
  "warnings": ["Looks like the same design as PCB-0003 (...)"],
  "ready": true
}
```

- `located_by`: `cropped` (the image is the board) or `detected` (found on a background). `corners_px` are the board's corners in the uploaded image (`image_px`), for drawing the outline; `board_px` is the board's size after straightening.
- `px_per_mm` is the lower of `px_per_mm_x` and `px_per_mm_y`.
- `features`: what identification ([3.12](#312-identify-an-unknown-board-extension)) compares new boards with: ORB layout keypoints, a grey-level appearance image and the size. `distinctive` is false below 40 keypoints.
- `similar_designs`: registered designs this board resembles, scored the way identification scores candidates. A `likely_same_design` entry is a warning, not an error: two registrations of one design make identification `UNCERTAIN`.
- `ready`: the design can be registered.

### Register: `POST /boards/golden` (multipart) → `201`

Fields: `board_name`, `file`, `width_mm`, `height_mm` (required) and `description` (optional, up to 500 characters). After the checks above, the backend:

1. assigns the `board_id`;
2. stores the original image (`boards/{id}/golden/golden.<ext>`) and the straightened board normalised to `canonical_px_per_mm` (`boards/{id}/golden/golden_board.png`; a 100 x 50 mm board is 4000 x 2000 px) in S3;
3. makes the scan plan from the size;
4. cuts one golden reference per region (`boards/{id}/references/region_{n}.png`) at the lower of the image's and the camera's resolution (no upscaling; every comparison resamples to `canonical_px_per_mm`), stores each locally and uploads it to S3 under the same key;
5. keeps the identification profile.

Nothing is kept if any step fails. Response: the Board (2.1, with `registered_from: "golden_image"`, `description` and `golden`) plus `similar_designs` and `warnings`.

```bash
curl -F board_name="Arduino UNO" -F width_mm=68.6 -F height_mm=53.3 -F description="R3" \
     -F file=@uno.jpg http://127.0.0.1:8000/boards/golden
```

**Errors:** `422` for missing or invalid dimensions, proportions more than 3% off, too little detail, a board not found or running off the image, or a board the machine cannot scan; `400`/`413` for bad uploads as in 3.5.

---

## 3.2 Get Registered PCBs

**Endpoint:** `GET /boards`

**Purpose:** Retrieves all registered PCB records (oldest first).

**Query Parameters (optional):** `limit` (1–1000) and `offset` (default 0) return one page; `total` is always the number of all boards.

**Success Response: `200 OK`**

```json
{
  "boards": [
    {
      "board_id": "PCB-001",
      "board_name": "Test PCB",
      "width_mm": 53,
      "height_mm": 27,
      "total_regions": 5,
      "reference_regions": [],
      "status": "registered",
      "created_at": "2026-12-04T10:00:00Z",
      "scan_plan": { "...": "see 1.2" }
    }
  ],
  "total": 1
}
```

Also available:

- `GET /boards/{board_id}`: one board, same fields. `404` if unknown.
- `GET /boards/{board_id}/scan-plan`: the board's scan plan only. A camera client can use this to determine capture positions.

---

## 3.3 Upload Golden-Reference Image

**Endpoint:** `POST /boards/{board_id}/references`

**Purpose:** Stores the golden-reference image for one camera region of a registered board. Uploading the same region again replaces the earlier image.

**Request:** `multipart/form-data`. Same fields as [3.5](#35-upload-camera-region-images).

**Success Response: `201 Created`**

```json
{
  "board_id": "PCB-001",
  "region_no": 1,
  "planned_x_mm": 0.0,
  "scan_x_mm": 0.0,
  "width_px": 688,
  "height_px": 1080,
  "px_per_mm": 40.0,
  "s3_key": "boards/PCB-001/references/region_1.png",
  "image_url": "/files/boards/PCB-001/references/region_1.png",
  "status": "uploaded"
}
```

A reference image covers exactly the board area of its region: the region's width by the board's full height, top row = the board's top edge (no belt above or below). Camera frames may be taller; the backend finds the reference inside them.

The board's `reference_regions` list is updated automatically. `python -m inspection.reference_builder` cuts these crops from one golden-board image and can upload them (`--api`).

**Errors:** as in [3.5](#35-upload-camera-region-images).

---

## 3.4 Create a New Inspection

**Endpoint:** `POST /inspections`

**Purpose:** Creates a new inspection session for a registered PCB.

**Request Body:**

```json
{
  "board_id": "PCB-001"
}
```

**Success Response: `201 Created`**

```json
{
  "inspection_id": "INS-001",
  "board_id": "PCB-001",
  "status": "receiving",
  "regions_received": 0,
  "total_regions": 5,
  "created_at": "2026-12-04T10:30:00Z",
  "scan_plan": { "...": "see 1.2" }
}
```

The backend generates a unique `inspection_id`, for example `INS-1A2B3C4D`. `total_regions` and `scan_plan` are the board's; the inspection keeps its own copy.

**Unknown boards (extension):** instead of `board_id`, give the identification that found the board (3.12):

```json
{
  "identification_id": "IDN-3F2A9C1B7D4E"
}
```

The board is then the identified design: a `MATCH`, or the operator's choice after `UNCERTAIN` / `UNKNOWN`. The response adds `identification_id` and `board_offset_mm`, where the overview measured the board's leading edge (machine mm, 0 = stopper). The camera aims each region at `scan_plan.camera_targets(plan, board_offset_mm, x_repeatability_mm)` and keeps reporting `scan_x_mm` relative to the board, as before. `board_id` may be given as well, but it must agree. Both fields are `null` for inspections opened by `board_id`. `GET /inspections/{id}` returns them too.

**Errors:** `404` if the board or identification does not exist; `409` if the identification is not settled (no golden reference is ever picked automatically), names another board, or already opened an inspection; `422` if neither field is given.

---

## 3.5 Upload Camera Region Images

**Endpoint:** `POST /inspections/{id}/regions`

**Purpose:** Receives and stores one camera-region image.

**Path Parameter:**

- `id`: Inspection ID.

**Request:** `multipart/form-data`

| Field | Type | Description |
|---|---|---|
| `region_no` | Integer | Region number from the board's scan plan (1–`total_regions`) |
| `scan_x_mm` | Float, optional | Position the camera actually stopped at. Defaults to the planned `x_mm`. Must be within `processing.max_position_error_mm` (3 mm) of the plan |
| `file` | File | Captured PCB region image: JPG, JPEG, PNG or WEBP, at most 15 MB, any pixel size of at least `min_width_px x min_height_px` for the region |

The file's content must match its extension. A non-image file renamed to `.png` is rejected. The old `overlap` field is no longer used (overlap comes from the scan plan); it is ignored if sent.

**Success Response: `200 OK`**

```json
{
  "inspection_id": "INS-001",
  "region_no": 1,
  "planned_x_mm": 0.0,
  "scan_x_mm": 0.0,
  "width_px": 800,
  "height_px": 1280,
  "px_per_mm": 22.222,
  "s3_key": "inspections/INS-001/regions/region_1.jpg",
  "status": "uploaded",
  "regions_received": 1,
  "total_regions": 5
}
```

The camera client uploads one image per planned region for each PCB inspection. Uploading the same region again replaces the earlier image.

**Errors:** `404` if the inspection is unknown. `409` if the inspection is no longer `receiving`. `400` if the region is not in the plan, `scan_x_mm` is too far from the plan, or the file type or content is invalid. `422` if the image is smaller than the region's minimum, or if it overlaps an already uploaded neighbouring region by less than `min_overlap` (retake it closer to the planned position). `413` if the file is too large.

---

## 3.6 Start PCB Inspection

**Endpoint:** `POST /inspections/{id}/run`

**Purpose:** Starts the inspection after all region images have been received. The inspection runs in the background. Poll [3.7](#37-get-inspection-details) until `status` is `done` or `error`.

**Path Parameter:**

- `id`: Inspection ID.

**Request Body:** none.

**Success Response: `202 Accepted`**

```json
{
  "inspection_id": "INS-001",
  "board_id": "PCB-001",
  "status": "inspecting",
  "message": "Inspection started",
  "regions_received": 5,
  "total_regions": 5
}
```

**Backend processing sequence:**

1. Retrieve the region images.
2. Retrieve the corresponding golden-reference images.
3. Normalise each region image to `processing.px_per_mm` and align it to its reference (`inspection/preprocess.py`). A camera frame may cover more than its reference (the field of view is taller than the board); only the part the reference covers is compared. If a region cannot be aligned, the run still completes and the board goes to `REVIEW` with a reason.
4. Run OpenCV comparison on each region (`inspection/inspection.py`, M3): the difference from the reference above `max(Otsu, 30 grey levels)` gives `cv_candidates`.
5. Run YOLO model inference on each region (M2), tiling the normalised region into 640 px tiles.
6. Convert every detection to board mm (`bbox_mm`) and merge duplicates from overlapping regions. CV boxes are located from the region's planned position (`planned_x_mm`), since alignment has removed the overshoot; AI boxes from `scan_x_mm`. The stitched board image (`inspection/stitch.py`) can be used for a whole-board view.
7. Decide (placeholder until M2's final rule):
   - any AI defect with `confidence >= decision.fail_confidence` -> `FAIL`;
   - otherwise any lower-confidence AI defect, any CV candidate that no AI defect overlaps, or any region that could not be aligned -> `REVIEW`, each listed in `review_reasons`;
   - otherwise `PASS`.
8. Save the inspection result and one annotated image per region (`inspections/{id}/annotated/region_<n>.png`: CV candidates in yellow, AI defects in red, drawn on the aligned region at `processing.px_per_mm`).

Step 5 is currently a stub (`model_version: "stub-v1"`; `mock.decision` in `machine.yaml` forces its outcome, `null` picks one at random). Steps 3, 4, 6 and 8 are implemented.

**Errors:** `400` if not all of the board's planned region images have been uploaded, or if the board is missing the golden reference for any planned region (checked before the run starts). `409` if the inspection is already `inspecting` or `done`. An inspection in `error` status can be run again.

---

## 3.7 Get Inspection Details

**Endpoint:** `GET /inspections/{id}`

**Purpose:** Retrieves the current inspection status, final decision, defects and image information.

**Path Parameter:**

- `id`: Inspection ID.

**Success Response: `200 OK`** (see [`mocks/inspection_detail.json`](mocks/inspection_detail.json) for the full example)

```json
{
  "inspection_id": "INS-001",
  "board_id": "PCB-001",
  "status": "done",
  "regions_received": 5,
  "total_regions": 5,
  "decision": "FAIL",
  "review_reasons": [],
  "defects": [
    {
      "class": "open",
      "bbox": [120, 240, 180, 300],
      "bbox_mm": [2.58, 5.16, 3.87, 6.45],
      "confidence": 0.92,
      "source": "AI",
      "region_no": 1
    }
  ],
  "cv_candidates": [
    {
      "class": "visual_difference",
      "bbox_px": [103, 206, 155, 258],
      "bbox_mm": [2.575, 5.15, 3.875, 6.45],
      "area_px": 2304.0,
      "mean_difference": 112.4,
      "confidence": 0.4408,
      "region_no": 1,
      "source": "CV"
    }
  ],
  "timings": {
    "upload_ms": 480,
    "cv_inspection_ms": 250,
    "ai_inspection_ms": 450,
    "total_inspection_ms": 700
  },
  "model_version": "v1",
  "annotated_images": [
    "inspections/INS-001/annotated/region_1.png"
  ],
  "annotated_image_urls": [
    "/files/inspections/INS-001/annotated/region_1.png"
  ],
  "regions": [
    {
      "region_no": 1,
      "planned_x_mm": 0.0,
      "scan_x_mm": 0.0,
      "width_px": 800,
      "height_px": 1280,
      "px_per_mm": 22.222,
      "s3_key": "inspections/INS-001/regions/region_1.jpg",
      "image_url": "/files/inspections/INS-001/regions/region_1.jpg",
      "uploaded_at": "2026-12-04T10:30:01Z"
    }
  ],
  "scan_plan": { "...": "see 1.2" },
  "error": null,
  "sorted_tray": "FAIL",
  "created_at": "2026-12-04T10:30:00Z",
  "completed_at": "2026-12-04T10:30:30Z",
  "sorted_at": "2026-12-04T10:31:00Z"
}
```

`decision`, `model_version`, `completed_at`, `sorted_tray` and `sorted_at` are `null` until the matching step has happened. `timings` is `{}` until the inspection is `done`.

- `defects`: AI-classified defects. `bbox` is in pixels of the uploaded region image.
- `cv_candidates`: unclassified differences from the golden reference found by OpenCV, duplicates from overlapping regions merged. `bbox_px` is in pixels of the region **aligned to its reference at `processing.px_per_mm`** (not of the uploaded image); `bbox_mm` is on the board. `confidence` is `mean_difference / 255`, a difference strength, not a model confidence. `fragments` (default 1) is how many difference regions, closer than `cv.group_distance_mm` (0.25 mm), were joined into the candidate: the pieces of one scratch or burn. Regions farther apart stay separate candidates.
- Alignment (`inspection/preprocess.py`): ORB features on colour-independent structure images, RANSAC, a similarity or a full affine (scale per axis, shear) whichever fits clearly better, within plausible limits; ECC on grey levels as the fallback. A region that cannot be aligned, or whose capture covers less than its reference, is a `review_reasons` entry.
- A region whose golden reference does not look like the board under any lighting (per-channel lighting fit outside gain 0.6-1.6 / offset 80, or 90 % of pixels still more than `cv.max_reference_residual` levels apart after it) adds a `review_reasons` entry saying so: the differences may come from the reference rather than the board, and the golden should be registered again with the same camera and lighting.
- `review_reasons`: why the decision is `REVIEW` (empty otherwise), e.g. `"Region 3 could not be aligned: ..."` or `"2 visual difference(s) from the golden reference not classified by the AI (region 3)"`.
- `annotated_images`: storage keys of the annotated region images, one per region, in region order; `annotated_image_urls` are the matching URLs.

---

## 3.8 Get Inspection History

**Endpoint:** `GET /inspections`

**Purpose:** Retrieves inspection records for the dashboard history page, newest first.

**Query Parameters:**

| Parameter | Description |
|---|---|
| `board_id` | Filter by PCB ID |
| `decision` | Filter by `PASS`, `FAIL` or `REVIEW` |
| `from` | Start, inclusive: a date (`2026-12-04`) or a date-time (`2026-12-04T10:00:00Z`) |
| `to` | End, inclusive. A bare date covers the whole day |
| `limit`, `offset` | Optional paging of the newest-first results (`limit` 1–1000); `total` counts every match |

**Example Request:**

```http
GET /inspections?board_id=PCB-001&decision=FAIL&from=2026-12-04&to=2026-12-04
```

**Success Response: `200 OK`**

```json
{
  "inspections": [
    {
      "inspection_id": "INS-001",
      "board_id": "PCB-001",
      "decision": "FAIL",
      "status": "done",
      "defect_count": 2,
      "model_version": "v1",
      "created_at": "2026-12-04T10:30:00Z"
    }
  ],
  "total": 1
}
```

**Errors:** `400` for an unparseable `from` or `to` value.

---

## 3.9 Record PCB Segregation

**Endpoint:** `POST /inspections/{id}/sorted`

**Purpose:** Records the tray in which the simulated conveyor system placed the inspected PCB. Can be recorded only once per inspection.

**Path Parameter:**

- `id`: Inspection ID.

**Request Body:**

```json
{
  "tray": "FAIL"
}
```

Possible tray values:

- `PASS`
- `FAIL`

`REVIEW` decisions must be routed to the `FAIL` tray.

**Success Response: `200 OK`**

```json
{
  "inspection_id": "INS-001",
  "decision": "FAIL",
  "sorted_tray": "FAIL",
  "status": "sorting_recorded",
  "sorted_at": "2026-12-04T10:31:00Z",
  "machine_logs": {
    "status": "uploaded",
    "total_files": 4,
    "uploaded_files": {
      "input": {
        "local_path": "storage/machine_logs/INS-001/input_log.csv",
        "s3_key": "inspections/INS-001/input_log.csv",
        "s3_uri": "s3://inspectra-pcb-storage-2026/inspections/INS-001/input_log.csv",
        "events": 1
      }
    },
    "failed_files": {},
    "event_counts": { "conveyor": 2, "camera": 7, "tray": 2, "input": 1 },
    "missing_events": [],
    "error": null,
    "attempted_at": "2026-12-04T10:31:01Z"
  }
}
```

(`uploaded_files` lists all four nodes; one is shown.)

**Sorting is not needed for the machine logs.** They are uploaded automatically when the inspection completes (see [3.9a](#39a-machine-node-event-logs)). Recording the tray adds the tray node's `pcb_sorted` event and uploads the four CSVs again, overwriting the same keys, so they include the sort. **The sort is recorded whatever happens to the logs**: an S3 or DynamoDB failure only shows in `machine_logs`:

- `status`: `uploaded` (all four files in S3, every expected event present), `incomplete` (all four in S3, but expected events are missing, listed in `missing_events` as `node:operation`), or `failed` (at least one file not uploaded, listed in `failed_files` with the reason; or events still not saved to DynamoDB, in which case nothing is built or uploaded and `error` says so).
- `uploaded_files` lists only files S3 accepted; `total_files` is their number.

`GET /inspections/{id}` returns the same `machine_logs` object: `null` until the inspection is `done` and its automatic upload has run (a moment after `done`), and for inspections that ended in `error`.

**Errors:** `409` if the inspection is not `done` or was already sorted (sorting happens once; retry a failed log upload with 3.9b). `400` if the tray does not match the decision.

---

## 3.9a Machine-Node Event Logs

The backend records one event per workflow step, per machine node, in the DynamoDB table `InspectraMachineEvents` (partition key `inspection_id`, sort key `event_key` = `timestamp#event_id`). **These are backend workflow events, not hardware signals**: no sensor, camera, motor or actuator confirms them. Events the backend records itself carry `"source": "backend_workflow"` in `details`.

| Node | Operation | Status | When |
|------|-----------|--------|------|
| `input` | `inspection_created` | SUCCESS | `POST /inspections` (also via `/inspections/from-photo`) |
| `camera` | `image_captured` | SUCCESS | each region image stored; `details.image_source` is `region_upload` or `photo` (cut from one photo). Rejected uploads are not logged. |
| `conveyor` | `conveyor_started` | SUCCESS | `POST /inspections/{id}/run` accepted |
| `camera` | `inspection_processing_started` | STARTED | background processing begins |
| `camera` | `inspection_processing_completed` | SUCCESS / FAILED | result stored / processing failed (`details.error`) |
| `conveyor` | `conveyor_stopped` | SUCCESS / FAILED | after processing ends |
| `tray` | `tray_assigned` | SUCCESS | result stored: the tray the decision routes the board to (`details.tray`, REVIEW → FAIL, `physical_sorting_confirmed: false`) |
| `tray` | `pcb_sorted` | SUCCESS | only if `POST /inspections/{id}/sorted` is called (optional) |

A re-run after an error logs the run events again. Timestamps are UTC with microseconds (`2026-12-04T10:31:00.123456Z`) and strictly increasing, so events read back in the order they happened.

**Logging never changes an inspection.** If DynamoDB cannot be reached, the request succeeds as usual; the event is kept in memory and retried (same `event_id`, conditional write, so never stored twice) before the next event of that inspection and before its logs are built. Pending events are kept in memory only: they are lost if the backend stops before DynamoDB is reachable again.

**CSV logs.** Four files per inspection, `input_log.csv`, `camera_log.csv`, `conveyor_log.csv` and `tray_log.csv`, with columns `timestamp, event_id, inspection_id, node_id, operation, status, details` (`details` as JSON). Each file has its header even when its node has no events; an empty file means no events, never success. They are written to `{storage}/machine_logs/{inspection_id}/` and uploaded to `s3://{bucket}/inspections/{inspection_id}/{node}_log.csv` (bucket `INSPECTRA_S3_BUCKET`, default `inspectra-pcb-storage-2026`, region `ap-south-1`) **automatically, for every inspection that completes (`done`)**, in the background right after its result is stored; no operator action is needed. Each upload rebuilds them from DynamoDB and overwrites the same keys. Inspections that end in `error` get the FAILED events above but no upload.

**Stitched input image.** With the CSVs, every completed inspection's input region images (as uploaded, at the camera positions they report) are stitched into one board image at `camera.canonical_px_per_mm` (`inspection/stitch.py`), saved as `{storage}/inspections/{inspection_id}/stitched.png` (served at `/files/inspections/{inspection_id}/stitched.png`) and uploaded to `s3://{bucket}/inspections/{inspection_id}/stitched.png`. `GET /inspections/{id}` reports it as `stitched_image`, `null` until the upload has run:

```json
"stitched_image": {
  "status": "uploaded",
  "s3_key": "inspections/INS-001/stitched.png",
  "s3_uri": "s3://inspectra-pcb-storage-2026/inspections/INS-001/stitched.png",
  "image_url": "/files/inspections/INS-001/stitched.png",
  "stitching_status": "ok",
  "width_px": 2120,
  "height_px": 1080,
  "error": null,
  "attempted_at": "2026-12-10T10:00:00Z"
}
```

`status` is `uploaded` or `failed` (with `error`). `stitching_status`: `ok`, `low_quality` (a joint placed from the camera positions alone) or `failed` (neighbouring frames overlap too little). A failure never changes the inspection's result.

---

## 3.9b Retry the Log Upload

**Endpoint:** `POST /inspections/{id}/machine-logs`

Builds the four CSVs again and uploads them, for a completed (`done`) inspection whose `machine_logs.status` is `failed` or `incomplete`. Saves pending events first and records no new event, so retrying duplicates nothing. The stitched image is uploaded again too if it is not in S3 yet (the saved PNG is reused).

**Success Response: `200 OK`:** `{"inspection_id": "INS-001", "machine_logs": { ... as in 3.9 }, "stitched_image": { ... }}`. A retry that fails again is still `200`, with `status: "failed"`.

**Errors:** `404` unknown inspection; `409` if it is not `done`.

---

## 3.9c Machine Events API

For machine nodes or tools that report their own events. The backend records the workflow events in 3.9a itself; normal operation needs no call here.

`POST /machine-events` (`201`):

```json
{
  "inspection_id": "INS-001",
  "node_id": "camera",
  "operation": "image_captured",
  "status": "SUCCESS",
  "details": { "region_no": 1 }
}
```

`node_id` is `input`, `camera`, `conveyor` or `tray`; `status` is `STARTED`, `SUCCESS` or `FAILED`; `operation` 1–100 characters. The backend sets `event_id` and `timestamp` and returns `{"message": ..., "event": {...}}`. Errors: `422` invalid fields, `503` DynamoDB unavailable (retry), `409` duplicate event.

`GET /machine-events/{inspection_id}?node_id=camera` (`node_id` optional): `{"inspection_id", "node_id", "total_events", "events": [...]}`, oldest first. Errors: `422` invalid `node_id`, `503` DynamoDB unavailable.

---

## 3.10 Get Dashboard Statistics

**Endpoint:** `GET /stats`

**Purpose:** Provides aggregated statistics over completed (`done`) inspections for the dashboard. Every defect class is always present, with `0` when there are no defects. `defects_by_region` lists regions `1` to the largest `total_regions` among completed inspections (empty when there are none), since boards have different region counts.

**Success Response: `200 OK`**

```json
{
  "total_inspections": 100,
  "pass_count": 70,
  "fail_count": 25,
  "review_count": 5,
  "defects_by_class": {
    "open": 12,
    "short": 8,
    "mousebite": 6,
    "spur": 4,
    "spurious_copper": 3,
    "pin_hole": 2
  },
  "defects_by_region": {
    "1": 10,
    "2": 8,
    "3": 9,
    "4": 8,
    "5": 6
  },
  "average_inspection_time_ms": 700
}
```

`average_inspection_time_ms` is the mean of `timings.total_inspection_ms`.

---

## 3.11 Get Stored Image

**Endpoint:** `GET /files/{storage_key}`

**Purpose:** Serves a stored file (region, reference, golden, annotated image or log) by its storage key: from the backend's local cache, or downloaded from S3 when the cache does not have it (e.g. after a restart on another machine). `404` for unknown keys and for paths outside the storage layout. Clients should use the `image_url` / `annotated_image_urls` values from responses rather than building these paths themselves.

---

## 3.12 Identify an Unknown Board (extension)

When a board arrives without its design being known, the machine first sweeps the camera over it with the same camera and X axis, then identifies it against the registered designs. Only then does it open the inspection. The board stays still on the fixture for both stages.

**Coordinates.** Machine X = 0 is the stopper, the board's nominal leading edge. The board is centred in Y by the side guides, and the camera does not move in Y. A board taller than the field of view (57.6 mm) cannot be measured: the result is `unsupported`, because a raster scan would need a Y axis.

**Axis range.** The camera (the frame's left edge) may be anywhere from `camera.x_min_mm` to `camera.x_min_mm + camera.x_travel_mm` (`x_max_mm`): -5 to 295 mm with the current configuration. Every move of the overview sweep and the detailed scan stays inside it, and the simulated camera refuses moves outside it. **Not verified on hardware:** -5 mm assumes the axis reaches 5 mm before the stopper; if it cannot, `x_min_mm` must be 0 and the stopper moved along the axis instead.

### Start: `POST /identifications` → `201`

No body. The response carries `identification_id`, `status: "receiving"` and the `overview_plan`, which depends on the calibration and not on any board:

```json
{
  "start_x_mm": -5.0, "step_mm": 25.8, "min_x_mm": -5.0, "max_x_mm": 295.0, "max_frames": 26,
  "fov_width_mm": 36.0, "fov_height_mm": 57.6, "max_board_width_mm": 330.0
}
```

The sweep (`inspection/overview_scanner.py`):

1. The camera starts at `start_x_mm` (inside the axis range) and captures a frame.
2. Each frame is checked: the reported position within `overview.max_position_deviation_mm` (1 mm) of its target, inside the axis range, and overlapping the previous frame by at least `camera.min_overlap`. Otherwise the sweep stops: `position_error`, `out_of_travel` or `insufficient_overlap`.
3. The next target is the **reported** position plus `step_mm` (`camera.max_step_mm`, the detailed plan's safe step), never beyond `max_x_mm`.
4. It stops when a frame shows the board's far edge followed, over the board's whole height, by at least `overview.end_margin_mm` of background. Dark parts close to the belt's colour do not end the board unless they cover its whole height. When the background after the edge is shorter than `overview.confirm_margin_mm` (10 mm), one more frame, with the edge well inside it, must show the edge at the same place (`complete`); if it shows the board running on, the sweep goes on.
5. Other endings: `no_board`, `starts_before_scan` (board cut off at the first frame's left edge), `incomplete` (axis end reached first, or frames disagree).

A sweep that does not end `complete` is repeated once (`overview.max_attempts` = 2). If the repeat also fails, the board is held for the operator (FAIL tray) and is never identified. `max_frames` bounds `frame_no` (confirmation frames included).

### Frames: `POST /identifications/{id}/frames` (multipart)

| Field | Type | Notes |
|---|---|---|
| `frame_no` | int | 1, 2, ... in sweep order |
| `camera_x_mm` | float | reported position, machine mm (the encoder's on a machine; simulated in the simulator) |
| `position_source` | string, optional | `encoder` or `simulated`; recorded with the frame |
| `file` | image | the whole field of view (any size with the sensor's aspect ratio, ≥ `min_px_per_mm`) |

**Errors:** `400` for a bad `frame_no`, a position outside the axis range (± `overview.max_position_deviation_mm`) or an unreadable image; `422` if the frame is not a whole camera frame, or overlaps a neighbouring frame by less than `camera.min_overlap`; `409` once the identification has run.

### Run: `POST /identifications/{id}/run` → `200`

Optional body, the machine's verdict on its sweep:

```json
{ "sweep": { "status": "complete", "reason": "Board's far edge found in frame 3 at 53.02 mm", "attempts": 1 } }
```

**Only a complete sweep is identified.** The backend replays the sweep rules over the received frames itself (`assess_sweep`), whether or not a verdict is sent. If the machine reports any status other than `complete`, or the frames do not show the board from its leading edge to a (confirmed) far edge, the run is refused with `422`. The identification then has `status: "sweep_failed"`, `result: null`, no `board_id`, and a `sweep` object: `status`, `reason`, `attempts`, `found_by` (`machine` or `backend`) and `verified_by_backend`. It can never open an inspection, be resolved by an operator or be run again. The board must be swept again or held.

Otherwise the run is synchronous, in about a second. It stitches the frames at their reported positions and refines each joint on image content (`inspection/stitch.py`). It then measures the board (`inspection/board_boundary.py`) and compares it with every design that has all its golden references (`inspection/board_identifier.py`). The measured size is checked against each design's registered size; it never changes it. The response's `sweep` has `status: "complete"` and `verified_by_backend: true`.

```json
{
  "identification_id": "IDN-3F2A9C1B7D4E",
  "status": "done",
  "frames_received": 6,
  "overview": {
    "boundary": {
      "status": "ok", "x_start_mm": 1.03, "x_end_mm": 54.12,
      "width_mm": 53.09, "height_mm": 26.96, "angle_deg": -0.4,
      "width_uncertainty_mm": 0.29, "height_uncertainty_mm": 0.16,
      "confidence": 1.0, "reasons": []
    },
    "stitching": { "status": "ok", "verified_joints": 4, "max_correction_mm": 0.06, "origin_mm": [-5.0, 0.0], "px_per_mm": 20 }
  },
  "result": {
    "result": "MATCH", "board_id": "PCB-001", "confidence": 0.99,
    "method": "size check + grey-level correlation + ORB layout",
    "reasons": [],
    "candidates": [{ "board_id": "PCB-001", "score": 0.99, "appearance": 0.99, "layout": 1.0,
                     "rotated_180": false, "width_difference_mm": 0.09,
                     "height_difference_mm": -0.04, "dimensions_consistent": true }]
  },
  "board_id": "PCB-001",
  "matched_board": { "...": "the registered board, as in 3.2: size, scan_plan, reference_regions" },
  "skipped_boards": [],
  "overview_image_url": "/files/identifications/IDN-.../overview.png",
  "board_image_url": "/files/identifications/IDN-.../board.png"
}
```

**Boundary `status`:** `ok`, `low_confidence`, `not_found`, `incomplete` (the start or end was not imaged), or `unsupported`. A size is reported only when the board was actually measured.

**`result.result`:**

| Result | Meaning | Next step |
|---|---|---|
| `MATCH` | Best score ≥ `identification.match_score`, ahead of the runner-up by ≥ `min_margin`; the size is consistent with the registration (within `dimension_tolerance_mm` + 2σ); not rotated; measurement `ok` | `POST /inspections {"identification_id": ...}` |
| `UNCERTAIN` | Look-alike designs, a score between the thresholds, a size that differs from the registration, a board loaded 180° round, or an overview that could not be measured | operator: `resolve`, or reload the board |
| `UNKNOWN` | No design scores ≥ `unknown_score` | operator: register the design, or `resolve` |

`board_id` is set only for a `MATCH`, or after `resolve`. The best guess behind an `UNCERTAIN` result is listed in `candidates` for the operator, never used automatically. For a known board, its registered size is authoritative; the measured size only cross-checks it. Thresholds are in the `identification` section of `machine.yaml`. Errors while processing set `status: "failed"` and `error`.

### Read: `GET /identifications/{id}`

Returns the same body as run.

### Operator decision: `POST /identifications/{id}/resolve`

```json
{ "board_id": "PCB-001" }
```

Sets `resolved_board_id` and `matched_board`, and the identification can then open an inspection. **Errors:** `404` if the board does not exist; `409` if the board's golden references are incomplete, the identification has not run or was already used, or the measured board's size does not match the chosen design's registered size.

---

## 3.13 Inspect a Board from a Photo

**Endpoint:** `POST /inspections/from-photo` (multipart) → `200`

Inspects a board from one photo, the way the machine would. The board is found in the photo as in 3.1b and identified among the registered designs (3.12). On a `MATCH`, or with the operator's `board_id`, the photo is mapped onto that design's registered size, cut into its camera regions, and inspected against its golden references in the background. Poll `GET /inspections/{inspection_id}` (3.7) for the result.

| Field | Required | Notes |
|---|---|---|
| `file` | yes | JPG, PNG or WEBP, up to 15 MB; the whole board on a plain background |
| `width_mm`, `height_mm` | no | The board's size: then checked in mm against the design's registration, otherwise only its proportions are. Never changes the registration |
| `board_id` | no | The operator's choice when identification is not a `MATCH`; refused if the photo's proportions (or size) do not fit it |
| `progress_token` | no | Unique client-generated token (up to 256 characters) for observing preparation while this request is running |

Response: the identification (as 3.12, with `source: "photo"` and `photo_url`), `board_preview`, `photo` (the analysis), `inspection_id` (`null` when no design was chosen), `board_id` and `warnings`.

With a `progress_token`, poll `GET /photo-progress/{token}` for the current preparation phase: `identifying`, `preparing_regions`, `starting_inspection`, `not_identified`, or `error`. Region preparation may include `regions_received` and `total_regions`; `starting_inspection` also includes `inspection_id`. A 404 means preparation has not started or the transient progress record has expired. Progress expires one hour after its last update and is removed on access or when another update is recorded. It is kept in backend memory and does not replace the cloud inspection record.

**Errors:** `404` unknown `board_id`; `409` the photo was identified as another design than `board_id`, or does not fit it; `422` board not found or cut off, or less than 20 px/mm at the design's size.
