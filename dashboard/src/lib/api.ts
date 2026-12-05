import type {
  DashboardStats,
  InspectionDetail,
  InspectionFilters,
  InspectionHistory,
} from "@/types/inspection";
import type {
  BoardCreate,
  BoardList,
  CreateBoardResponse,
  ReferenceUpload,
  ReferenceUploadResponse,
  ScanPlan,
} from "@/types/board";
import type { LiveStatus } from "@/types/dashboard";

/** Backend base URL, e.g. http://127.0.0.1:8000 (no trailing slash). */
export const API_URL = (
  process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000"
).replace(/\/$/, "");

/**
 * When true, read the contract mocks in public/mock instead of
 * calling the backend. Useful for UI work without the API running.
 */
export const USE_MOCKS = process.env.NEXT_PUBLIC_USE_MOCKS === "true";

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;

  try {
    response = await fetch(`${API_URL}${path}`, { cache: "no-store", ...init });
  } catch {
    throw new ApiError(
      `Cannot reach the Inspectra backend at ${API_URL}`,
      0
    );
  }

  if (!response.ok) {
    let detail = response.statusText;

    try {
      const body = await response.json();
      if (typeof body?.detail === "string") {
        detail = body.detail;
      } else if (Array.isArray(body?.detail)) {
        // FastAPI validation errors (422).
        detail = body.detail
          .map((item: { loc?: unknown[]; msg?: string }) =>
            `${item.loc?.slice(1).join(".") ?? ""}: ${item.msg ?? ""}`
          )
          .join("; ");
      }
    } catch {
      // Non-JSON error body: keep the status text.
    }

    throw new ApiError(detail || `Request failed: ${path}`, response.status);
  }

  return response.json() as Promise<T>;
}

async function mock<T>(file: string): Promise<T> {
  const response = await fetch(`/mock/${file}`);

  if (!response.ok) {
    throw new ApiError(`Mock file not found: ${file}`, response.status);
  }

  return response.json() as Promise<T>;
}

/** Turns a backend image path ("/files/...") into a full URL. */
export function resolveImageUrl(url: string): string {
  if (/^https?:\/\//.test(url)) return url;
  return `${API_URL}${url.startsWith("/") ? "" : "/"}${url}`;
}

// ------------------------------------------------------------
// Endpoints (contracts/api.md)
// ------------------------------------------------------------

export async function getHealth(): Promise<boolean> {
  if (USE_MOCKS) return true;

  try {
    await request<{ status: string }>("/health");
    return true;
  } catch {
    return false;
  }
}

export function getDashboardStats(): Promise<DashboardStats> {
  return USE_MOCKS ? mock("stats.json") : request("/stats");
}

export async function getInspections(
  filters: InspectionFilters = {}
): Promise<InspectionHistory> {
  if (USE_MOCKS) {
    const data = await mock<InspectionHistory>("inspection_history.json");
    const inspections = data.inspections
      .filter((item) => !filters.board_id || item.board_id === filters.board_id)
      .filter((item) => !filters.decision || item.decision === filters.decision)
      .sort((a, b) => b.created_at.localeCompare(a.created_at));
    return { inspections, total: inspections.length };
  }

  const params = new URLSearchParams();

  for (const [key, value] of Object.entries(filters)) {
    if (value) params.set(key, value);
  }

  const query = params.toString();

  return request(`/inspections${query ? `?${query}` : ""}`);
}

export async function getInspectionById(
  id: string
): Promise<InspectionDetail> {
  if (USE_MOCKS) {
    const history = await mock<InspectionHistory>("inspection_history.json");
    const summary = history.inspections.find((x) => x.inspection_id === id);

    if (!summary) throw new ApiError("Inspection not found", 404);

    const detail = await mock<InspectionDetail>("inspection_detail.json");
    return { ...detail, ...summary };
  }

  return request(`/inspections/${encodeURIComponent(id)}`);
}

export function getBoards(): Promise<BoardList> {
  return USE_MOCKS ? mock("boards.json") : request("/boards");
}

/**
 * GET /scan-plan: how many images a board of this size needs and where
 * the camera stops. Rejects (422) boards the camera cannot cover.
 */
export async function getScanPlanPreview(
  widthMm: number,
  heightMm: number
): Promise<ScanPlan> {
  if (USE_MOCKS) {
    // The mock is the plan for a 53 x 27 mm board.
    return mock("scan_plan.json");
  }

  const params = new URLSearchParams({
    width_mm: String(widthMm),
    height_mm: String(heightMm),
  });

  return request(`/scan-plan?${params}`);
}

/** POST /boards */
export async function createBoard(board: BoardCreate): Promise<CreateBoardResponse> {
  if (USE_MOCKS) {
    const scanPlan = await getScanPlanPreview(board.width_mm, board.height_mm);
    return {
      message: "Board registered successfully",
      board_id: board.board_id,
      status: "registered",
      total_regions: scanPlan.total_regions,
      scan_plan: scanPlan,
    };
  }

  return request("/boards", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(board),
  });
}

/** POST /boards/{board_id}/references (multipart) */
export async function uploadReference(
  upload: ReferenceUpload
): Promise<ReferenceUploadResponse> {
  if (USE_MOCKS) {
    const response = await mock<ReferenceUploadResponse>("upload_reference.json");
    return { ...response, board_id: upload.board_id, region_no: upload.region_no };
  }

  const form = new FormData();
  form.set("region_no", String(upload.region_no));
  if (upload.scan_x_mm !== undefined) {
    form.set("scan_x_mm", String(upload.scan_x_mm));
  }
  form.set("file", upload.file);

  return request(`/boards/${encodeURIComponent(upload.board_id)}/references`, {
    method: "POST",
    body: form,
  });
}

/**
 * The backend has no live endpoint, so the live view combines
 * /health with the most recent inspection.
 */
export async function getLiveStatus(): Promise<LiveStatus> {
  const online = await getHealth();

  const empty: LiveStatus = {
    machine_status: online ? "ONLINE" : "OFFLINE",
    inspection_id: null,
    board_id: null,
    status: null,
    regions_received: 0,
    total_regions: 0,
    last_decision: null,
  };

  if (!online) return empty;

  const { inspections } = await getInspections();

  if (inspections.length === 0) return empty;

  const latest = await getInspectionById(inspections[0].inspection_id);

  const lastDone = inspections.find((item) => item.status === "done");

  return {
    ...empty,
    inspection_id: latest.inspection_id,
    board_id: latest.board_id,
    status: latest.status,
    regions_received: latest.regions_received,
    total_regions: latest.total_regions,
    last_decision: lastDone?.decision ?? null,
  };
}
