# Inspectra API Documentation

**Project:** Inspectra – PCB Inspection System  
**Version:** 1.0.0  
**Backend:** FastAPI  
**Database:** AWS DynamoDB (in-memory store until integrated)  
**Image Storage:** AWS S3 (local `storage/` folder until integrated)  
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
- **Storage keys** (`s3_key`, `reference_regions`, `annotated_images`) are paths such as `inspections/INS-001/region_1.jpg`. They stay the same when storage moves to S3.
- **Image URLs:** while storage is local, a stored image is served at `GET /files/{storage_key}`, for example `/files/inspections/INS-001/region_1.jpg`. Responses that include images also give the ready-made URL.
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
  "total_regions": 5,
  "step_mm": 8.95,
  "overlap": 0.4797,
  "camera": {
    "resolution_px": [800, 1280],
    "mm_per_px": 0.0215,
    "fov_width_mm": 17.2,
    "fov_height_mm": 27.52,
    "canonical_px_per_mm": 40,
    "min_px_per_mm": 20,
    "max_position_error_mm": 3
  },
  "regions": [
    {
      "region_no": 1,
      "x_mm": 0.0,
      "width_mm": 17.2,
      "overlap_with_previous": 0.0,
      "min_width_px": 344,
      "min_height_px": 540,
      "canonical_width_px": 688,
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
    "references/PCB-001/region_1.png",
    "references/PCB-001/region_2.png",
    "references/PCB-001/region_3.png",
    "references/PCB-001/region_4.png",
    "references/PCB-001/region_5.png"
  ],
  "status": "registered",
  "created_at": "2026-12-04T10:00:00Z",
  "scan_plan": { "...": "see 1.2" }
}
```

`board_id` may contain only letters, digits, `-` and `_` (maximum 64 characters). `total_regions` and `scan_plan` are computed by the backend.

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
  "s3_key": "references/PCB-001/region_1.png"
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
  "px_per_mm": 46.512,
  "s3_key": "inspections/INS-001/region_1.jpg"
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
  "board_id": "PCB-001",
  "board_name": "Test PCB",
  "width_mm": 53,
  "height_mm": 27
}
```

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

## 3.2 Get Registered PCBs

**Endpoint:** `GET /boards`

**Purpose:** Retrieves all registered PCB records.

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
- `GET /boards/{board_id}/scan-plan`: the board's scan plan only. The simulator reads this to know where to stop the camera.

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
  "s3_key": "references/PCB-001/region_1.png",
  "image_url": "/files/references/PCB-001/region_1.png",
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

**Errors:** `404` if the board is not registered.

---

## 3.5 Upload Camera Region Images

**Endpoint:** `POST /inspections/{id}/regions`

**Purpose:** Receives one camera-region image captured by the simulator and stores it.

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
  "px_per_mm": 46.512,
  "s3_key": "inspections/INS-001/region_1.jpg",
  "status": "uploaded",
  "regions_received": 1,
  "total_regions": 5
}
```

The simulator uploads one image per planned region for each PCB inspection. Uploading the same region again replaces the earlier image.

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
      "px_per_mm": 46.512,
      "s3_key": "inspections/INS-001/region_1.jpg",
      "image_url": "/files/inspections/INS-001/region_1.jpg",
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
- `cv_candidates`: unclassified differences from the golden reference found by OpenCV, duplicates from overlapping regions merged. `bbox_px` is in pixels of the region **aligned to its reference at `processing.px_per_mm`** (not of the uploaded image); `bbox_mm` is on the board. `confidence` is `mean_difference / 255`, a difference strength, not a model confidence.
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
  "sorted_at": "2026-12-04T10:31:00Z"
}
```

**Errors:** `409` if the inspection is not `done` or was already sorted. `400` if the tray does not match the decision.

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

**Purpose:** Serves a stored image (region, reference or annotated) while storage is local. This will be replaced by S3 pre-signed URLs, so clients should use the `image_url` / `annotated_image_urls` values from responses rather than building these paths themselves.
