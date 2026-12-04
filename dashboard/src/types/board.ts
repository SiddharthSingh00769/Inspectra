/** One board from GET /boards (see contracts/api.md). */
export interface Board {
  board_id: string;
  board_name: string;
  width_mm: number;
  height_mm: number;
  reference_regions: string[];
  status: "registered";
  created_at: string;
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
}

/** POST /boards/{board_id}/references form fields. */
export interface ReferenceUpload {
  board_id: string;
  region_no: number;
  scan_x_mm: number;
  overlap: number;
  file: File;
}

export interface ReferenceUploadResponse {
  board_id: string;
  region_no: number;
  s3_key: string;
  scan_x_mm: number;
  overlap: number;
  image_url: string;
  status: "uploaded";
}
