import type { Decision } from "./inspection";

export interface LiveStatus {
  board_id: string;
  current_stage: string;
  current_region: number;
  total_regions: number;
  conveyor_status: "RUNNING" | "STOPPED";
  machine_status: "ONLINE" | "OFFLINE";
  last_decision: Decision | null;
}