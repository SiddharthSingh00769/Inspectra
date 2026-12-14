"use client";

/**
 * Virtual machine controller for the Live Monitoring 3D simulation.
 *
 * Physical behaviour (conveyor, IR sensors, camera flash, reject arm) is
 * simulated here; inspection behaviour is not. Two sources can drive a cycle:
 *
 * - "queue": photos queued in this browser. The existing photo queue
 *   (inspectAll) submits each photo only when the virtual PCB has stopped
 *   under the fixed camera, and the next PCB waits for virtual sorting.
 * - "follow": inspections submitted by another client, such as the CSV
 *   simulator. The machine mirrors the backend's live progress for that
 *   exact progress token; it never submits anything itself.
 *
 * A PCB is sorted only on a terminal PASS or FAIL that belongs to its own
 * inspection. REVIEW, errors and unknown outcomes stop for attention.
 * The rendering (MachineScene) only draws this state.
 */

import { useSyncExternalStore } from "react";
import { inspectAll, type Photo } from "@/lib/photo-queue";
import type { LivePhotoProgress } from "@/lib/api";
import type { InspectionDetail } from "@/types/inspection";

export type MachinePhase =
  | "idle" | "feeding" | "positioning" | "capturing" | "inspecting"
  | "result" | "transporting" | "sorting" | "attention";
export type SortDecision = "PASS" | "FAIL";
export type SimulationMode = "queue" | "follow" | null;

export interface SimulationState {
  /** Physical phase of the virtual machine. */
  phase: MachinePhase;
  /** performance.now() when the phase began, and its planned duration (0: waits). */
  phaseStartedAt: number;
  phaseDuration: number;
  mode: SimulationMode;
  running: boolean;
  paused: boolean;
  stopping: boolean;
  /** Increments for every new virtual PCB, so stale work is ignored. */
  cycle: number;
  photoKey: string | null;
  token: string | null;
  inspectionId: string | null;
  boardId: string | null;
  imageUrl: string | null;
  filename: string | null;
  decision: SortDecision | null;
  total: number;
  completed: number;
  pass: number;
  fail: number;
  /** PCBs that ended in REVIEW or an error, never sorted virtually. */
  unsorted: number;
  message: string;
}

/** Physical timings (ms). Backend processing time is never simulated. */
export const TIMING = {
  feeding: 1700,
  positioning: 200,
  capturing: 550,
  result: 700,
  transporting: 1300,
  sorting: 1500,
} as const;

const IDLE_MESSAGE = "Press Start to run photos queued in this browser, or to follow PCBs submitted by the CSV simulator.";
const initial: SimulationState = {
  phase: "idle", phaseStartedAt: 0, phaseDuration: 0, mode: null,
  running: false, paused: false, stopping: false, cycle: 0,
  photoKey: null, token: null, inspectionId: null, boardId: null, imageUrl: null, filename: null,
  decision: null, total: 0, completed: 0, pass: 0, fail: 0, unsorted: 0, message: IDLE_MESSAGE,
};

let current = initial;
const listeners = new Set<() => void>();
function update(change: Partial<SimulationState>) {
  current = { ...current, ...change };
  listeners.forEach((listener) => listener());
}
function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
export function useMachineSimulation() {
  return useSyncExternalStore(subscribe, () => current, () => initial);
}
export function getMachineSimulation() {
  return current;
}

const now = () => (typeof performance === "undefined" ? Date.now() : performance.now());
const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
const TERMINAL_LIVE = ["done", "error", "not_identified", "upload_failed"];

function enter(phase: MachinePhase, duration: number, change: Partial<SimulationState> = {}) {
  update({ ...change, phase, phaseStartedAt: now(), phaseDuration: duration });
}

/** Runs one timed physical segment; false if the cycle was replaced meanwhile. */
async function segment(cycle: number, phase: MachinePhase, duration: number, message: string) {
  if (current.cycle !== cycle) return false;
  enter(phase, duration, { message });
  await sleep(duration);
  return current.cycle === cycle;
}

/** Feeding, IR detection and stopping, then the camera capture indication. */
async function arrive(cycle: number) {
  return await segment(cycle, "feeding", TIMING.feeding, "Conveyor running: PCB entering the machine.")
    && await segment(cycle, "positioning", TIMING.positioning, "Positioning IR detected the PCB: the ESP32 stopped the conveyor and triggered the ESP32-CAM.")
    && await segment(cycle, "capturing", TIMING.capturing, "Conveyor stopped. The stationary ESP32-CAM is capturing the complete PCB.");
}

/** Conveyor restart, exit IR sensor and reject-arm sorting for a real decision. */
async function depart(cycle: number, decision: SortDecision, inspectionId: string) {
  if (current.cycle !== cycle) return false;
  update({ decision, inspectionId });
  const ok = await segment(cycle, "result", TIMING.result, `Actual ${decision} decision received for ${inspectionId}.`)
    && await segment(cycle, "transporting", TIMING.transporting, "Conveyor restarted: moving the PCB to the exit IR sensor.")
    && await segment(cycle, "sorting", TIMING.sorting, decision === "FAIL"
      ? "Exit IR detected the PCB: conveyor stopped, the MG996R reject arm pushes it into the FAIL tray."
      : "Exit IR detected the PCB: PASS, so the conveyor keeps running into the PASS tray.");
  if (!ok) return false;
  update({ completed: current.completed + 1, pass: current.pass + (decision === "PASS" ? 1 : 0),
    fail: current.fail + (decision === "FAIL" ? 1 : 0) });
  clearCycle(`Virtually sorted ${inspectionId} into the ${decision} tray.`);
  return true;
}

function clearCycle(message: string) {
  enter("idle", 0, { photoKey: null, token: null, inspectionId: null, boardId: null,
    imageUrl: null, filename: null, decision: null, message });
}

function attention(message: string) {
  enter("attention", 0, { unsorted: current.unsorted + 1, message });
}

function newCycle(change: Partial<SimulationState>) {
  const cycle = current.cycle + 1;
  update({ cycle, photoKey: null, token: null, inspectionId: null, boardId: null, imageUrl: null,
    filename: null, decision: null, ...change });
  return cycle;
}

/** Never use a decision unless it is terminal and belongs to this queue item. */
export function decisionForCycle(photo: Photo, result: InspectionDetail | null): SortDecision | null {
  const inspectionId = photo.response?.inspection_id ?? photo.trackingInspectionId;
  if (!inspectionId || result?.inspection_id !== inspectionId ||
      result.status !== "done" || result.stitched_image?.status !== "uploaded") return null;
  return result.decision === "PASS" || result.decision === "FAIL" ? result.decision : null;
}

/** The image shown for the active PCB (set once per cycle). */
export function setCycleImage(cycle: number, imageUrl: string) {
  if (current.cycle === cycle && current.phase !== "idle" && !current.imageUrl) update({ imageUrl });
}

// ------------------------------------------------------------------ controls

export function pauseSimulation() {
  if (current.mode === "queue" && current.running && !current.stopping) {
    update({ paused: true, message: "Pause requested: the current PCB finishes safely; the next photo is not submitted." });
  }
}

export function stopSimulation() {
  if (current.running) {
    const busy = current.phase !== "idle" && current.phase !== "attention";
    update({ stopping: true, paused: false, message: busy
      ? "Stopping the virtual machine after the current PCB settles. The backend inspection is not cancelled."
      : "Virtual machine stopped." });
    if (current.mode === "follow" && !busy) finishFollow();
    return;
  }
  if (current.phase === "attention") {
    newCycle({});
    enter("idle", 0, { mode: null, message: "Virtual machine reset. Check the previous inspection before continuing." });
  }
}

/**
 * Start: runs this browser's queued photos if there are any, otherwise
 * follows PCBs submitted by another client (CSV simulator).
 */
export function startSimulation(photos: Photo[], queueRunning: boolean, otherInspectionRunning: boolean,
  live: LivePhotoProgress | null = null, ownTokens: ReadonlySet<string> = new Set()) {
  if (current.running) {
    if (current.mode === "queue" && current.paused && !current.stopping) {
      if (otherInspectionRunning) {
        update({ message: "Another inspection is active. Wait before resuming the virtual batch." });
        return;
      }
      update({ paused: false, message: "Resuming the virtual batch." });
    }
    return;
  }
  if (current.phase === "attention") {
    update({ message: "Check the current inspection, then press Stop to reset the virtual machine before starting again." });
    return;
  }
  const queued = photos.filter((photo) => photo.state === "queued").length;
  if (!queued) {
    startFollow(live, ownTokens);
    return;
  }
  if (queueRunning || otherInspectionRunning) {
    update({ message: "Another inspection is active. Wait for it to finish before starting the simulation." });
    return;
  }
  startQueue(queued);
}

// ------------------------------------------------------------------ queue mode

function startQueue(total: number) {
  update({ ...initial, cycle: current.cycle, mode: "queue", running: true, total, message: "Starting the virtual batch." });
  void inspectAll(undefined, {
    async beforePhoto(photo) {
      while (current.paused && !current.stopping) await sleep(100);
      if (current.stopping) return false;
      const cycle = newCycle({ photoKey: photo.key, imageUrl: photo.url, filename: photo.file.name,
        boardId: photo.boardId || null });
      if (!await arrive(cycle)) return false;
      // Stop requested during arrival: the photo is not submitted.
      if (current.stopping) return false;
      enter("inspecting", 0, { message: "Original photo submitted. The PCB stays under the camera while the backend inspects it." });
      return true;
    },
    async afterPhoto(photo, result) {
      const cycle = current.cycle;
      const inspectionId = photo.response?.inspection_id ?? photo.trackingInspectionId ?? null;
      update({ inspectionId, boardId: photo.response?.board_id ?? current.boardId });
      const decision = decisionForCycle(photo, result);
      if (!decision) {
        attention(result?.decision === "REVIEW"
          ? "REVIEW: operator attention required. The PCB was not sorted virtually."
          : "The inspection, identification, image upload or connection needs attention. No decision was assumed and the photo was not resubmitted.");
        return false;
      }
      if (!await depart(cycle, decision, result!.inspection_id)) return false;
      if (current.paused) update({ message: "Current PCB sorted. Simulation paused before the next PCB." });
      return !current.stopping;
    },
  }).catch(() => attention("The virtual batch stopped unexpectedly. Check the current inspection before retrying."))
    .finally(() => {
      const keep = current.phase === "attention";
      if (!keep) newCycle({});
      enter(keep ? "attention" : "idle", 0, { running: false, paused: false, stopping: false, mode: keep ? "queue" : null,
        message: keep ? current.message : current.completed === current.total ? "Virtual batch complete." : "Virtual machine stopped." });
    });
}

// ------------------------------------------------------------------ follow mode

let followSeen = new Set<string>();
let followOwn: ReadonlySet<string> = new Set();
let followLive: LivePhotoProgress | null = null;
let followBusy = false;

function startFollow(live: LivePhotoProgress | null, ownTokens: ReadonlySet<string>) {
  followSeen = new Set();
  followOwn = ownTokens;
  followLive = null;
  followBusy = false;
  update({ ...initial, cycle: current.cycle + 1, mode: "follow", running: true,
    message: "Machine ready: it starts automatically when a PCB arrives for inspection." });
  // A result that already finished before Start is not replayed.
  if (live && TERMINAL_LIVE.includes(live.phase)) followSeen.add(live.token);
  observeLive(live, ownTokens);
}

/**
 * Automatic operation: follows every inspection the backend runs (a single
 * photo or a batch). Idempotent, so remounting the card changes nothing.
 */
export function autoFollow(live: LivePhotoProgress | null) {
  if (current.running) return;
  startFollow(live, new Set());
}

let followBatch: string | null = null;
/** A new inspection batch starts a fresh count and empty trays. */
export function observeBatch(batchId: string | null | undefined) {
  if (!batchId || batchId === followBatch) return;
  const first = followBatch === null;
  followBatch = batchId;
  if (!first && current.mode === "follow") update({ completed: 0, pass: 0, fail: 0, unsorted: 0 });
}

function finishFollow() {
  newCycle({});
  enter("idle", 0, { mode: null, running: false, paused: false, stopping: false,
    message: `Virtual machine stopped. ${current.completed} PCB(s) virtually sorted.` });
}

/**
 * Called with each backend live-progress update (the same data the
 * pipeline card shows). Only used while following.
 */
export function observeLive(live: LivePhotoProgress | null, ownTokens: ReadonlySet<string> = followOwn) {
  followOwn = ownTokens;
  if (current.mode !== "follow" || !current.running) return;
  if (!live || !live.token) return;
  // Photos queued in this browser are manual inspections, not this machine's.
  if (ownTokens.has(live.token)) return;
  followLive = live;
  if (live.token === current.token) {
    update({ inspectionId: live.inspection_id ?? current.inspectionId, boardId: live.board_id ?? current.boardId });
    void settleFollow();
    return;
  }
  if (followSeen.has(live.token)) return;
  // A PCB first seen already finished (e.g. on page load) is not replayed.
  if (TERMINAL_LIVE.includes(live.phase)) { followSeen.add(live.token); return; }
  if (followBusy) return; // the next PCB waits for this one
  if (current.stopping) return;
  void beginFollow(live);
}

async function beginFollow(live: LivePhotoProgress) {
  followSeen.add(live.token);
  if (followSeen.size > 200) followSeen = new Set([...followSeen].slice(-100));
  const replaced = current.phase === "attention" || current.phase === "inspecting";
  const cycle = newCycle({ token: live.token, inspectionId: live.inspection_id, boardId: live.board_id,
    filename: live.board_name ?? live.board_id ?? "Incoming PCB" });
  followBusy = true;
  try {
    if (replaced) update({ message: "Previous PCB removed for operator review; next PCB entering." });
    if (!await arrive(cycle)) return;
    enter("inspecting", 0, { message: "PCB stopped under the camera while the backend inspects the submitted photo." });
  } finally {
    followBusy = false;
  }
  await settleFollow();
}

/**
 * Reconciles a following PCB from its own inspection record when the live
 * progress no longer refers to it (missed updates, throttled tab, backend
 * restart). Only a terminal record with this exact inspection ID counts.
 */
export function settleFromInspection(cycle: number, inspection: Pick<InspectionDetail, "inspection_id" | "status" | "decision" | "error" | "stitched_image">) {
  if (current.mode !== "follow" || current.cycle !== cycle || current.phase !== "inspecting" || followBusy) return;
  if (!current.token || inspection.inspection_id !== current.inspectionId) return;
  const upload = inspection.stitched_image?.status;
  const phase = inspection.status === "error" ? "error"
    : inspection.status === "done" && upload === "uploaded" ? "done"
    : inspection.status === "done" && upload === "failed" ? "upload_failed" : null;
  if (!phase) return;
  followLive = {
    token: current.token, phase, identification_method: "automatic", board_id: current.boardId,
    inspection_id: inspection.inspection_id, decision: inspection.decision ?? null, error: inspection.error ?? null,
  };
  void settleFollow();
}

/** A following PCB whose inspection can no longer be found is taken off the machine, unsorted. */
export function abandonCycle(cycle: number) {
  if (current.mode !== "follow" || current.cycle !== cycle || current.phase !== "inspecting" || followBusy) return;
  newCycle({});
  enter("idle", 0, { unsorted: current.unsorted + 1,
    message: "Lost track of the previous PCB's progress; it was not sorted virtually." });
}

/** Sorts or stops the following cycle once its own live progress is terminal. */
async function settleFollow() {
  const live = followLive;
  if (followBusy || current.phase !== "inspecting" || !live || live.token !== current.token) return;
  if (!TERMINAL_LIVE.includes(live.phase)) return;
  const cycle = current.cycle;
  followBusy = true;
  try {
    if (live.phase === "done" && (live.decision === "PASS" || live.decision === "FAIL") && live.inspection_id) {
      await depart(cycle, live.decision, live.inspection_id);
    } else if (live.phase === "done" && live.decision === "REVIEW") {
      attention("REVIEW: operator attention required. The PCB was not sorted virtually.");
    } else {
      attention(live.phase === "not_identified" ? "PCB not identified. It was not sorted virtually."
        : live.phase === "upload_failed" ? "Annotated image upload failed. The PCB was not sorted virtually."
        : `Inspection error: ${live.error ?? "unknown"}. No decision was assumed.`);
    }
  } finally {
    followBusy = false;
  }
  if (current.stopping) {
    finishFollow();
    return;
  }
  if (getMachineSimulation().phase === "idle") {
    update({ message: `${current.message} Waiting for the next PCB.` });
  }
  // A PCB that arrived while this one was sorting starts now.
  observeLive(followLive);
}
