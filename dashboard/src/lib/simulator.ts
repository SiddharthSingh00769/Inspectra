"use client";

import { useEffect, useRef, useState } from "react";

import type { Decision } from "@/types/inspection";

/**
 * Live state of the M1 simulator, served by `python -m sim visual --view 3d`
 * (sim/state_server.py). All positions are belt millimetres; a board's
 * x_mm is its trailing (left) edge and the belt moves towards +x.
 */

export const SIM_URL = (
  process.env.NEXT_PUBLIC_SIM_URL ?? "http://127.0.0.1:8765"
).replace(/\/$/, "");

/**
 * The simulator to follow: ?sim=http://host:port on the page URL (e.g. a
 * simulator started with --port), else NEXT_PUBLIC_SIM_URL.
 */
export function simulatorUrl(param: string | null): string {
  if (!param) return SIM_URL;
  try {
    const url = new URL(param);
    if (url.protocol !== "http:" && url.protocol !== "https:") return SIM_URL;
    return url.origin;
  } catch {
    return SIM_URL;
  }
}

export type SimBoardState =
  | "TO_STATION"
  | "SCANNING"
  | "TO_SORTER"
  | "AT_SORTER"
  | "PASS_EXIT"
  | "REJECTING"
  | "REJECTED"
  | "CONFIRMING";

export interface SimCamera {
  /** Left edge of the camera window, in board mm. */
  x_mm: number;
  fov_width_mm: number;
  /**
   * "overview": the identification sweep of a board whose design the
   * machine does not know yet; "inspection": the region scan of the
   * identified design.
   */
  stage: "overview" | "inspection";
  phase: string;
  /** Regions captured (inspection stage). */
  captured: number;
  /** Regions in the plan; null during the sweep (it ends at the board's far edge). */
  total: number | null;
  regions: { region_no: number; x_mm: number; width_mm: number }[];
  /** Overview frames taken so far, in board mm. */
  overview_frames: { frame_no: number; x_mm: number; width_mm: number }[];
}

/** What the station knows about a board's design. */
export interface SimIdentification {
  status: "sweeping" | "identifying" | "done" | "failed";
  result: "MATCH" | "UNCERTAIN" | "UNKNOWN" | null;
  /** Identified design (MATCH only). */
  board_id: string | null;
  confidence: number | null;
  /** Size measured in the overview, mm. */
  width_mm: number | null;
  height_mm: number | null;
  reasons: string[];
  identification_id: string | null;
}

export interface SimBoard {
  sample_id: string;
  /** The board's true design: simulator ground truth, never sent to the machine. */
  board_id: string;
  x_mm: number;
  width_mm: number;
  height_mm: number;
  state: SimBoardState;
  decision: Decision | null;
  tray: "PASS" | "FAIL" | null;
  inspecting: boolean;
  overshoot_mm: number;
  inspection_id: string | null;
  /** Not identified: not inspected, held for the operator (FAIL tray). */
  held: boolean;
  identification: SimIdentification | null;
  image_url: string;
  camera: SimCamera | null;
  /** What the station is doing, in words (photo line only). */
  note?: string;
}

export interface SimSorted {
  sample_id: string;
  tray: "PASS" | "FAIL";
  decision: Decision;
  held: boolean;
  identified_as: string | null;
  /** null for a held board (never inspected). */
  inspection_id: string | null;
  image_url: string;
  width_mm: number;
  height_mm: number;
}

export interface SimLayout {
  ir_mm: number;
  stop_mm: number;
  sort_mm: number;
  exit_mm: number;
  belt_speed_mm_s: number;
  fov_height_mm: number;
  max_position_error_mm: number;
}

export interface SimSnapshot {
  connected: boolean;
  ready: boolean;
  backend?: string;
  layout: SimLayout;
  clock_s: number;
  state: "READY" | "RUNNING" | "COMPLETE" | "ERROR";
  paused: boolean;
  error: string;
  belt_running: boolean;
  servo: { state: string; extension: number };
  total_boards: number;
  fed: number;
  completed: number;
  pass_count: number;
  fail_count: number;
  review_count: number;
  /** Boards arrive without their design and are identified first. */
  identify: boolean;
  identified_count: number;
  held_count: number;
  capture_count: number;
  last_decision: string;
  last_tray: string;
  boards: SimBoard[];
  sorted: SimSorted[];
}

export interface SimulatorFeed {
  snapshot: SimSnapshot | null;
  /** Latest snapshot and when it arrived, for the 3D render loop. */
  liveRef: React.RefObject<{ snapshot: SimSnapshot | null; at: number }>;
  connected: boolean;
  everConnected: boolean;
}

const POLL_MS = 60;

/** Polls the simulator's /state (about 16 times a second). */
export function useSimulatorFeed(baseUrl: string = SIM_URL): SimulatorFeed {
  const [snapshot, setSnapshot] = useState<SimSnapshot | null>(null);
  const [connected, setConnected] = useState(false);
  const [everConnected, setEverConnected] = useState(false);
  const liveRef = useRef<{ snapshot: SimSnapshot | null; at: number }>({
    snapshot: null,
    at: 0,
  });

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;

    async function poll() {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 1500);

      try {
        const response = await fetch(`${baseUrl}/state`, {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!response.ok) throw new Error(String(response.status));
        const data = (await response.json()) as SimSnapshot;

        if (cancelled) return;

        failures = 0;
        if (data.ready) {
          liveRef.current = { snapshot: data, at: performance.now() };
          setSnapshot(data);
        }
        setConnected(true);
        setEverConnected(true);
      } catch {
        if (cancelled) return;
        failures += 1;
        if (failures >= 3) setConnected(false);
      } finally {
        clearTimeout(timeout);
        if (!cancelled) {
          // Back off while the simulator is not running.
          timer = setTimeout(poll, failures >= 3 ? 1500 : POLL_MS);
        }
      }
    }

    poll();

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [baseUrl]);

  return { snapshot, liveRef, connected, everConnected };
}

export async function sendSimulatorAction(
  action: "start" | "pause",
  baseUrl: string = SIM_URL
) {
  const response = await fetch(`${baseUrl}/control`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action }),
  });

  if (!response.ok) {
    throw new Error(`Simulator refused ${action} (${response.status})`);
  }
}
