import type {
  DashboardStats,
  InspectionDetail,
  InspectionFilters,
  InspectionHistory,
  PhotoInspectionResponse,
  SortingResponse,
  StitchedImage,
} from "@/types/inspection";
import type {
  BoardCreate,
  BoardList,
  CreateBoardResponse,
  GoldenReport,
  GoldenUpload,
  ReferenceUpload,
  ReferenceUploadResponse,
  RegisterFromGoldenResponse,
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
    // No HTTP response at all: the network failed, the server is asleep
    // or down, or the browser blocked the response (CORS). An HTTP error
    // status is reported below with the backend's own message instead.
    throw new ApiError(
      `Cannot reach the Inspectra backend at ${API_URL}. It may still be ` +
        "starting up (try again in a minute), or the browser blocked the " +
        "request: the backend must allow this site's origin " +
        `(${typeof window === "undefined" ? "this site" : window.location.origin}) ` +
        "in INSPECTRA_CORS_ORIGINS.",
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

/**
 * POST /inspections/{id}/sorted: records the tray the board went into
 * (REVIEW goes to FAIL). Node CSVs are no longer generated
 * (machine_logs is null).
 */
export function recordSorting(
  id: string,
  tray: "PASS" | "FAIL"
): Promise<SortingResponse> {
  if (USE_MOCKS) {
    return Promise.reject(new ApiError("Sorting needs the backend (mock mode is on).", 503));
  }

  return request(`/inspections/${encodeURIComponent(id)}/sorted`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tray }),
  });
}

/** POST /inspections/{id}/machine-logs: retries a failed upload of the annotated stitched image. */
export function retryMachineLogs(
  id: string
): Promise<{ inspection_id: string; machine_logs: null; stitched_image: StitchedImage }> {
  if (USE_MOCKS) {
    return Promise.reject(new ApiError("Image upload needs the backend (mock mode is on).", 503));
  }

  return request(`/inspections/${encodeURIComponent(id)}/machine-logs`, {
    method: "POST",
  });
}

export function getBoards({ cloud = false } = {}): Promise<BoardList> {
  return USE_MOCKS ? mock("boards.json") : request(cloud ? "/boards?source=cloud" : "/boards");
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
      // The backend assigns the ID; the mock makes one up.
      board_id: `PCB-${String(Date.now() % 10_000).padStart(4, "0")}`,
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

function goldenForm(upload: GoldenUpload): FormData {
  const form = new FormData();
  form.set("file", upload.file);
  form.set("width_mm", String(upload.width_mm));
  form.set("height_mm", String(upload.height_mm));
  if (upload.board_name !== undefined) form.set("board_name", upload.board_name);
  if (upload.description) form.set("description", upload.description);
  return form;
}

/**
 * POST /inspections/from-photo: finds the board in the photo, identifies
 * its registered design and, on a MATCH (or with boardId, the operator's
 * choice), inspects it against that design's golden references in the
 * background. Poll the returned inspection_id for the decision.
 */
export async function inspectFromPhoto(
  file: File,
  boardId?: string,
  progressToken?: string,
): Promise<PhotoInspectionResponse> {
  if (USE_MOCKS) {
    throw new ApiError("Inspecting a photo needs the backend (mock mode is on).", 503);
  }

  const form = new FormData();
  form.set("file", file);
  if (boardId) form.set("board_id", boardId);
  if (progressToken) form.set("progress_token", progressToken);

  return request("/inspections/from-photo", { method: "POST", body: form });
}

export interface PhotoProgress {
  phase: "identifying" | "preparing_regions" | "starting_inspection" | "not_identified" | "error";
  regions_received?: number;
  total_regions?: number;
  inspection_id?: string;
}

export function getPhotoProgress(token: string): Promise<PhotoProgress> {
  return request(`/photo-progress/${encodeURIComponent(token)}`);
}

const GOLDEN_NEEDS_BACKEND =
  "Registering from a golden image needs the backend (mock mode is on).";

/**
 * POST /boards/golden/analyze: finds the board in a whole-board golden
 * image of any pixel size, checks its proportions against the typed width
 * and height (3 %) and its detail (20 px/mm), and extracts its features.
 * Registers nothing; a problem is an ApiError with what to fix.
 */
export async function analyzeGolden(upload: GoldenUpload): Promise<GoldenReport> {
  if (USE_MOCKS) throw new ApiError(GOLDEN_NEEDS_BACKEND, 503);

  return request("/boards/golden/analyze", { method: "POST", body: goldenForm(upload) });
}

/**
 * POST /boards/golden: registers the design (the backend assigns its
 * PCB ID) with its width and height, cuts the golden reference for each
 * camera position and extracts the features identification compares new
 * boards with.
 */
export async function registerFromGolden(
  upload: GoldenUpload & { board_name: string }
): Promise<RegisterFromGoldenResponse> {
  if (USE_MOCKS) throw new ApiError(GOLDEN_NEEDS_BACKEND, 503);

  return request("/boards/golden", { method: "POST", body: goldenForm(upload) });
}

/**
 * The backend has no live endpoint, so the live view combines
 * /health with the most recent inspection.
 */
export async function getLiveStatus(preferredId?: string): Promise<LiveStatus> {
  const online = await getHealth();

  const empty: LiveStatus = {
    machine_status: online ? "ONLINE" : "OFFLINE",
    inspection_id: null,
    board_id: null,
    status: null,
    regions_received: 0,
    total_regions: 0,
    received_regions: [],
    sorted_tray: null,
    error: null,
    decision: null,
    stitched_status: null,
    identification_method: "unknown",
    last_decision: null,
  };

  if (!online) return empty;

  const { inspections } = preferredId ? { inspections: [] } : await getInspections();

  if (!preferredId && inspections.length === 0) return empty;

  const selected = preferredId ?? inspections[0].inspection_id;
  const latest = await getInspectionById(selected);

  let identificationMethod: LiveStatus["identification_method"] = "unknown";
  if (latest.identification_id && !USE_MOCKS) {
    try {
      const identification = await request<{ result: { result: string } | null }>(
        `/identifications/${encodeURIComponent(latest.identification_id)}`
      );
      if (identification.result?.result === "SKIPPED") identificationMethod = "selected";
      else if (identification.result?.result === "MATCH") identificationMethod = "automatic";
    } catch {
      // Identification records may be memory-only and lost after restart.
    }
  }

  const lastDone = inspections.find((item) => item.status === "done");

  return {
    ...empty,
    inspection_id: latest.inspection_id,
    board_id: latest.board_id,
    status: latest.status,
    regions_received: latest.regions_received,
    total_regions: latest.total_regions,
    received_regions: latest.regions.map((region) => region.region_no),
    sorted_tray: latest.sorted_tray,
    error: latest.error,
    decision: latest.decision,
    stitched_status: latest.stitched_image?.status ?? null,
    identification_method: identificationMethod,
    last_decision: lastDone?.decision ?? null,
  };
}

/** A message received back from AWS IoT Core by the backend's MQTT client. */
export interface IotMessage {
  topic: string;
  payload: Record<string, unknown>;
  received_at: string;
  inspection_id_matches: boolean;
  duplicates: number;
}

/** The IoT Core messages for one inspection (enabled false: IoT is off). */
export function getIotMessages(
  inspectionId: string
): Promise<{ enabled: boolean; messages: IotMessage[] }> {
  return request(`/iot/messages?inspection_id=${encodeURIComponent(inspectionId)}`);
}
