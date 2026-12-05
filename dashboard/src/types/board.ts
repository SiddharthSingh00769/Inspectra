/** Camera calibration (GET /camera, scan_plan.camera). */
export interface CameraInfo {
  resolution_px: [number, number];
  mm_per_px: number;
  native_px_per_mm: number;
  fov_width_mm: number;
  fov_height_mm: number;
  min_overlap: number;
  x_travel_mm: number;
  canonical_px_per_mm: number;
  min_px_per_mm: number;
  max_position_error_mm: number;
}

/** One camera stop of a board's scan plan. */
export interface ScanRegion {
  region_no: number;
  /** Planned camera position = left edge of the window on the board. */
  x_mm: number;
  width_mm: number;
  overlap_with_previous: number;
  min_width_px: number;
  min_height_px: number;
  canonical_width_px: number;
  canonical_height_px: number;
}

/**
 * How many images a board needs and where the camera stops for each
 * (contracts/api.md 1.2). Computed by the backend from the board size.
 */
export interface ScanPlan {
  board_width_mm: number;
  board_height_mm: number;
  total_regions: number;
  step_mm: number;
  overlap: number;
  camera: CameraInfo;
  regions: ScanRegion[];
}

/** One board from GET /boards (see contracts/api.md). */
export interface Board {
  board_id: string;
  board_name: string;
  width_mm: number;
  height_mm: number;
  total_regions: number;
  reference_regions: string[];
  status: "registered";
  created_at: string;
  scan_plan: ScanPlan;
}

export interface BoardList {
  boards: Board[];
  total: number;
}

/** POST /boards request body. */
export interface BoardCreate {
  board_id: string;
  board_name: string;
  width_mm: number;
  height_mm: number;
}

export interface CreateBoardResponse {
  message: string;
  board_id: string;
  status: "registered";
  total_regions: number;
  scan_plan: ScanPlan;
}

/** POST /boards/{board_id}/references form fields. */
export interface ReferenceUpload {
  board_id: string;
  region_no: number;
  /** Defaults to the planned position when left out. */
  scan_x_mm?: number;
  file: File;
}

/** Geometry the backend reads from an uploaded region image. */
export interface RegionGeometry {
  region_no: number;
  planned_x_mm: number;
  scan_x_mm: number;
  width_px: number;
  height_px: number;
  px_per_mm: number;
}

export interface ReferenceUploadResponse extends RegionGeometry {
  board_id: string;
  s3_key: string;
  image_url: string;
  status: "uploaded";
}
