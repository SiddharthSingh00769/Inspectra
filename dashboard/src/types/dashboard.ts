import type { Decision, FailureDetails, InspectionStatus } from "./inspection";

export type MachineState = "ONLINE" | "OFFLINE";

/**
 * Live view of the machine. The backend has no live endpoint,
 * so this is derived from /health and the latest inspection.
 */
export interface LiveStatus extends FailureDetails {
  machine_status: MachineState;
  /** null when no inspection has run yet. */
  inspection_id: string | null;
  board_id: string | null;
  status: InspectionStatus | null;
  regions_received: number;
  total_regions: number;
  received_regions: number[];
  sorted_tray: "PASS" | "FAIL" | null;
  error: string | null;
  decision: Decision | null;
  stitched_status: "uploaded" | "failed" | null;
  identification_method: "automatic" | "selected" | "unknown";
  /** Decision of the most recent completed inspection. */
  last_decision: Decision | null;
}
