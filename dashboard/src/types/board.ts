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
  /** Assigned by the backend (PCB-0001, ...); never typed by a user. */
  board_id: string;
  board_name: string;
  /**
   * null while the size is awaiting the machine: a design registered
   * from a golden image of unknown scale is measured on its first board.
   */
  width_mm: number | null;
  height_mm: number | null;
  size_status?: "known" | "awaiting_machine";
  size_source?: ScaleSource | null;
  total_regions: number | null;
  reference_regions: string[];
  /** All golden references present: the design can be inspected. */
  references_complete?: boolean;
  /** Compared with unknown boards by identification. */
  identifiable?: boolean;
  /** How the golden references were provided. */
  registered_from?: "region_images" | "golden_image";
  /** The whole-board golden image, when registered from one. */
  golden?: GoldenRecord | null;
  status: "registered";
  created_at: string;
  scan_plan: ScanPlan | null;
}

export interface BoardList {
  boards: Board[];
  total: number;
}

/** POST /boards request body (the PCB ID is assigned by the backend). */
export interface BoardCreate {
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

/** Where a board's size (pixels -> mm) came from. */
export type ScaleSource =
  | "user_dimensions"
  | "user_width"
  | "user_height"
  | "file_dpi"
  /** Measured by the machine's calibrated camera on the first board. */
  | "machine";

/** The board found in a whole-board golden image, and its size. */
export interface GoldenAnalysis {
  /** cropped: the image is the board; detected: found on a background. */
  located_by: "cropped" | "detected";
  image_px: [number, number];
  board_px: [number, number];
  angle_deg: number;
  corners_px: number[][];
  rectangularity: number | null;
  /** null until the size is known (typed, scanner dpi, or the machine). */
  width_mm: number | null;
  height_mm: number | null;
  px_per_mm: number | null;
  scale_source: ScaleSource | null;
  file_dpi: [number, number] | null;
  measured: boolean;
  /** Width / height of the board. */
  aspect: number;
  warnings: string[];
}

/** What identification extracts from the golden board. */
export interface DesignFeatures {
  layout_keypoints: number;
  appearance_px: [number, number];
  identification_px_per_mm: number;
  /** Width / height, checked against every board identified as it. */
  aspect: number;
  distinctive: boolean;
}

/** A registered design the golden board resembles. */
export interface SimilarDesign {
  board_id: string;
  board_name: string;
  score: number;
  same_size: boolean;
  likely_same_design: boolean;
}

/** POST /boards/golden/analyze */
export interface GoldenReport {
  analysis: GoldenAnalysis;
  /** JPEG data URL of the board as found (cut out, straightened). */
  board_preview: string;
  /** awaiting_machine: measured on the first board of the design. */
  size_status: "known" | "awaiting_machine";
  /** Largest board the image has enough detail for, [width, height] mm. */
  max_inspectable_mm: [number, number];
  /** Largest board it shows in full inspection detail, [width, height] mm. */
  full_detail_mm: [number, number];
  scan_plan: ScanPlan | null;
  plan_error: string | null;
  features: DesignFeatures | null;
  similar_designs: SimilarDesign[];
  warnings: string[];
  /** The design can be registered. */
  ready: boolean;
}

/** Form fields of POST /boards/golden and /boards/golden/analyze. */
export interface GoldenUpload {
  file: File;
  board_name?: string;
  width_mm?: number;
  height_mm?: number;
}

export interface GoldenRecord {
  image_url: string;
  board_image_url: string;
  analysis: GoldenAnalysis;
  features: DesignFeatures;
  max_inspectable_mm: [number, number] | null;
  full_detail_mm: [number, number] | null;
  /** The identification whose measurement sized the design. */
  sized_by_identification: string | null;
  /** Why the machine's measurement could not size it (e.g. too little detail). */
  sizing_error: string | null;
}

/** POST /boards/golden */
export interface RegisterFromGoldenResponse extends Board {
  message: string;
  similar_designs: SimilarDesign[];
  warnings: string[];
}
