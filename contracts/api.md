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
- **Region count** comes from `config/machine.yaml` (`camera.total_regions`, currently `4`). Region numbers run from `1` to that count.
- **Storage keys** (`s3_key`, `reference_regions`, `annotated_images`) are paths such as `inspections/INS-001/region_1.jpg`. They stay the same when storage moves to S3.
- **Image URLs:** while storage is local, a stored image is served at `GET /files/{storage_key}`, for example `/files/inspections/INS-001/region_1.jpg`. Responses that include images also give the ready-made URL.
- **Errors** are returned as `{"detail": "<message>"}` with a 4xx status code. Request-validation errors use `422`.

## 2. Common Data Structures

### 2.1 Board

Represents a registered PCB.

```json
{
  "board_id": "PCB-001",
  "board_name": "Test PCB",
  "width_mm": 53,
  "height_mm": 27,
  "reference_regions": [
    "references/PCB-001/region_1.jpg",
    "references/PCB-001/region_2.jpg",
    "references/PCB-001/region_3.jpg",
    "references/PCB-001/region_4.jpg"
  ],
  "status": "registered",
  "created_at": "2026-12-04T10:00:00Z"
}
```

`board_id` may contain only letters, digits, `-` and `_` (maximum 64 characters).

### 2.2 ReferenceRegion

Represents one golden-reference camera region.

```json
{
  "board_id": "PCB-001",
  "region_no": 1,
  "s3_key": "references/PCB-001/region_1.jpg",
  "scan_x_mm": 0,
  "overlap": 0.2
}
```

### 2.3 RegionImage

Represents an image captured during PCB inspection.

```json
{
  "inspection_id": "INS-001",
  "region_no": 1,
  "scan_x_mm": 0,
  "overlap": 0.2,
  "s3_key": "inspections/INS-001/region_1.jpg"
}
```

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
  "confidence": 0.92,
  "source": "AI",
  "region_no": 1
}
```

Fields:

- `class`: Defect category. Must be one of the identifiers below.
- `bbox`: Bounding box coordinates `[x1, y1, x2, y2]` in pixels of the corresponding region image.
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
  "height_mm": 27,
  "reference_regions": [
    "references/PCB-001/region_1.jpg",
    "references/PCB-001/region_2.jpg",
    "references/PCB-001/region_3.jpg",
    "references/PCB-001/region_4.jpg"
  ]
}
```

`reference_regions` is optional. If you include it, it must have exactly one entry per region. If you leave it out, upload the reference images afterwards with [3.3](#33-upload-golden-reference-image).

**Success Response: `201 Created`**

```json
{
  "message": "Board registered successfully",
  "board_id": "PCB-001",
  "status": "registered"
}
```

**Errors:** `409` if the board is already registered. `400` if `reference_regions` has the wrong number of entries.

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
      "reference_regions": [],
      "status": "registered",
      "created_at": "2026-12-04T10:00:00Z"
    }
  ],
  "total": 1
}
```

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
  "s3_key": "references/PCB-001/region_1.jpg",
  "scan_x_mm": 0,
  "overlap": 0.2,
  "image_url": "/files/references/PCB-001/region_1.jpg",
  "status": "uploaded"
}
```

The board's `reference_regions` list is updated automatically.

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
  "total_regions": 4,
  "created_at": "2026-12-04T10:30:00Z"
}
```

The backend generates a unique `inspection_id`, for example `INS-1A2B3C4D`.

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
| `region_no` | Integer | Camera region number (1–`total_regions`) |
| `scan_x_mm` | Float | Camera scanning position |
| `overlap` | Float | Region overlap, `0` ≤ value < `1` (0.2 = 20%) |
| `file` | File | Captured PCB region image: JPG, JPEG, PNG or WEBP, at most 15 MB |

The file's content must match its extension. A non-image file renamed to `.png` is rejected.

**Success Response: `200 OK`**

```json
{
  "inspection_id": "INS-001",
  "region_no": 1,
  "scan_x_mm": 0,
  "overlap": 0.2,
  "s3_key": "inspections/INS-001/region_1.jpg",
  "status": "uploaded",
  "regions_received": 1,
  "total_regions": 4
}
```

The simulator uploads one image per region for each PCB inspection. Uploading the same region again replaces the earlier image.

**Errors:** `404` if the inspection is unknown. `409` if the inspection is no longer `receiving`. `400` if the region, overlap, file type or content is invalid. `413` if the file is too large.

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
  "regions_received": 4,
  "total_regions": 4
}
```

**Backend processing sequence:**

1. Retrieve the region images.
2. Retrieve the corresponding golden-reference images.
3. Run OpenCV comparison on each region (M3).
4. Run YOLO model inference on each region (M2).
5. Combine CV and AI detections using the decision logic.
6. Generate the final PASS / FAIL / REVIEW decision.
7. Save the inspection result.
8. Save annotated images.

Steps 3 and 4 are currently stubs (`model_version: "stub-v1"`).

**Errors:** `400` if not all region images have been uploaded. `409` if the inspection is already `inspecting` or `done`. An inspection in `error` status can be run again.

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
  "regions_received": 4,
  "total_regions": 4,
  "decision": "FAIL",
  "defects": [
    {
      "class": "open",
      "bbox": [120, 240, 180, 300],
      "confidence": 0.92,
      "source": "AI",
      "region_no": 1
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
    "inspections/INS-001/annotated/region_1.jpg"
  ],
  "annotated_image_urls": [
    "/files/inspections/INS-001/annotated/region_1.jpg"
  ],
  "regions": [
    {
      "region_no": 1,
      "scan_x_mm": 0,
      "overlap": 0.2,
      "s3_key": "inspections/INS-001/region_1.jpg",
      "image_url": "/files/inspections/INS-001/region_1.jpg",
      "uploaded_at": "2026-12-04T10:30:01Z"
    }
  ],
  "error": null,
  "sorted_tray": "FAIL",
  "created_at": "2026-12-04T10:30:00Z",
  "completed_at": "2026-12-04T10:30:30Z",
  "sorted_at": "2026-12-04T10:31:00Z"
}
```

`decision`, `model_version`, `completed_at`, `sorted_tray` and `sorted_at` are `null` until the matching step has happened. `timings` is `{}` until the inspection is `done`.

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

**Purpose:** Provides aggregated statistics over completed (`done`) inspections for the dashboard. Every defect class and every region is always present, with `0` when there are no defects.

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
    "4": 8
  },
  "average_inspection_time_ms": 700
}
```

`average_inspection_time_ms` is the mean of `timings.total_inspection_ms`.

---

## 3.11 Get Stored Image

**Endpoint:** `GET /files/{storage_key}`

**Purpose:** Serves a stored image (region, reference or annotated) while storage is local. This will be replaced by S3 pre-signed URLs, so clients should use the `image_url` / `annotated_image_urls` values from responses rather than building these paths themselves.
