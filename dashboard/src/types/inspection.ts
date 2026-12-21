// Types mirror contracts/api.md. Keep them in sync with the backend.

import type { RegionGeometry, ScanPlan } from "./board";

export type Decision = "PASS" | "FAIL" | "REVIEW";

export type InspectionStatus = "receiving" | "inspecting" | "done" | "error";

export type DefectClass =
  | "open"
  | "short"
  | "mousebite"
  | "spur"
  | "spurious_copper"
  | "missing_hole"
  | "pin_hole";

export const DEFECT_CLASSES: DefectClass[] = [
  "open",
  "short",
  "mousebite",
  "spur",
  "spurious_copper",
  "missing_hole",
  "pin_hole",
];

export interface Defect {
  class: DefectClass;
  /** [x1, y1, x2, y2] in pixels of the region image. */
  bbox: [number, number, number, number];
  /** The same box on the board, in mm (added by the backend). */
  bbox_mm?: [number, number, number, number];
  confidence: number;
  source: "CV" | "AI";
  region_no: number;
}

/** An unclassified difference from the golden reference found by OpenCV. */
export interface CVCandidate {
  class: "visual_difference";
  /** [x1, y1, x2, y2] in pixels of the region aligned to its reference (processing px/mm). */
  bbox_px: [number, number, number, number];
  /** The same box on the board, in mm. */
  bbox_mm: [number, number, number, number];
  area_px: number;
  mean_difference: number;
  /** mean_difference / 255: difference strength, not a model confidence. */
  confidence: number;
  region_no: number;
  source: "CV";
}

export interface RegionImage extends RegionGeometry {
  s3_key: string;
  image_url: string | null;
  uploaded_at: string;
}

/** All values in milliseconds. Empty until the inspection is done. */
export interface Timings {
  upload_ms?: number;
  cv_inspection_ms?: number;
  ai_inspection_ms?: number;
  total_inspection_ms?: number;
}

export interface FailureDetails {
  failure_stage?: "identification" | "comparison";
  failure_reason?: string;
}

/** GET /inspections/{id} */
export interface InspectionDetail extends FailureDetails {
  inspection_id: string;
  comparison_mode?: "whole_board" | "regions";
  identification_id?: string | null;
  board_id: string;
  status: InspectionStatus;
  regions_received: number;
  total_regions: number;
  decision: Decision | null;
  /** Additional review notes, including reasons stored by older inspections. */
  review_reasons: string[];
  defects: Defect[];
  cv_candidates: CVCandidate[];
  timings: Timings;
  model_version: string | null;
  /** Storage keys, one annotated image per region. */
  annotated_images: string[];
  annotated_image_urls: string[];
  /** Temporary local preview, available before the S3 image is uploaded. */
  annotated_preview_url?: string | null;
  comparison_preview?: {
    aligned: boolean;
    ai_boxes?: Defect["bbox"][];
    heatmap_png?: string;
    step?: number;
  } | null;
  regions: RegionImage[];
  scan_plan: ScanPlan;
  error: string | null;
  sorted_tray: "PASS" | "FAIL" | null;
  created_at: string;
  completed_at: string | null;
  sorted_at: string | null;
  /** Outcome of the node CSV upload, set once the board is sorted. */
  machine_logs?: MachineLogs | null;
  /** The annotated regions stitched into one board PNG, uploaded to S3 on completion. */
  stitched_image?: StitchedImage | null;
}

/** inspections/{id}/stitched.png: the board as captured, one image. */
export interface StitchedImage {
  status: "uploaded" | "failed";
  /** "annotated": inspections/{id}/annotated_stitched.png; older records: the input. */
  content?: "annotated";
  s3_key: string;
  s3_uri: string | null;
  /** Local copy ("/files/..."); null if stitching failed. */
  image_url: string | null;
  stitching_status: "ok" | "low_quality" | "failed" | null;
  width_px: number | null;
  height_px: number | null;
  error: string | null;
  attempted_at: string;
}

export type MachineNode = "input" | "camera" | "conveyor" | "tray";

/**
 * The four node CSVs (inspections/{id}/{node}_log.csv in S3), built from
 * the backend's workflow events (not hardware signals) after sorting.
 * "incomplete": uploaded, but expected events are missing.
 */
export interface MachineLogs {
  status: "uploaded" | "incomplete" | "failed";
  total_files: number;
  uploaded_files: Partial<
    Record<MachineNode, { s3_key: string; s3_uri: string; events: number }>
  >;
  failed_files: Partial<Record<MachineNode, string>>;
  event_counts: Partial<Record<MachineNode, number>>;
  missing_events: string[];
  error: string | null;
  attempted_at: string;
}

/** POST /inspections/{id}/sorted */
export interface SortingResponse {
  inspection_id: string;
  decision: Decision;
  sorted_tray: "PASS" | "FAIL";
  status: "sorting_recorded";
  sorted_at: string;
  machine_logs: MachineLogs | null;
}

/** One row of GET /inspections */
export interface InspectionSummary extends FailureDetails {
  inspection_id: string;
  board_id: string;
  decision: Decision | null;
  status: InspectionStatus;
  defect_count: number;
  model_version: string | null;
  created_at: string;
}

export interface InspectionHistory {
  inspections: InspectionSummary[];
  total: number;
}

export interface InspectionFilters {
  board_id?: string;
  decision?: Decision;
  from?: string;
  to?: string;
}

/** GET /stats */
export interface DashboardStats {
  total_inspections: number;
  pass_count: number;
  fail_count: number;
  review_count: number;
  defects_by_class: Record<DefectClass, number>;
  defects_by_region: Record<string, number>;
  average_inspection_time_ms: number;
}

/** How identification scored one registered design. */
export interface IdentificationCandidate {
  board_id: string;
  score: number;
  appearance: number;
  layout: number;
  rotated_180: boolean;
  dimensions_consistent: boolean | null;
  size_checked_by: "mm" | "proportions";
}

/** Which registered design a board is. */
export interface IdentificationResult {
  /** SKIPPED: the operator selected the PCB type (POST /inspections/from-photo). */
  result: "MATCH" | "UNCERTAIN" | "UNKNOWN" | "SKIPPED";
  board_id: string | null;
  confidence: number | null;
  reasons: string[];
  candidates: IdentificationCandidate[];
}

/** POST /inspections/from-photo */
export interface PhotoInspectionResponse extends FailureDetails {
  identification_id: string;
  source: "photo";
  result: IdentificationResult;
  /** JPEG data URL of the board as found in the photo, straightened. */
  board_preview: string;
  /** null: no design was chosen, nothing is inspected. */
  inspection_id: string | null;
  board_id?: string | null;
  warnings: string[];
}
