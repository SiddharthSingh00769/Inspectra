export type Decision = "PASS" | "FAIL" | "REVIEW";

export type DefectClass =
  | "open"
  | "short"
  | "mousebite"
  | "spur"
  | "spurious_copper"
  | "pin_hole";

export interface Defect {
  defect_id: string;
  class: DefectClass;
  confidence: number;
  source: "CV" | "AI";
  region_no: number;
  bbox: [number, number, number, number];
}

export interface RegionImage {
  region_no: number;
  image_url: string;
  scan_x_mm: number;
  overlap: number;
}

export interface Inspection {
  inspection_id: string;
  board_id: string;
  created_at: string;
  decision: Decision;
  status: "receiving" | "inspecting" | "done";
  defects: Defect[];
  regions: RegionImage[];
  timings: {
    upload_ms: number;
    cv_ms: number;
    ai_ms: number;
    total_ms: number;
  };
  model_version: string;
}

export interface DashboardStats {
  total_inspected: number;
  pass_count: number;
  fail_count: number;
  review_count: number;
  machine_status: "ONLINE" | "OFFLINE";
}