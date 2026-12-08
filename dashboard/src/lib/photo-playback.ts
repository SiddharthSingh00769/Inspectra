"use client";

import { useEffect, useRef, useState } from "react";

import {
  createInspectionFromIdentification,
  getBoard,
  getIdentification,
  getInspectionById,
  inspectFromPhoto,
  resolveImageUrl,
  runInspection,
  takePhotoRegion,
} from "@/lib/api";
import type {
  SimBoard,
  SimLayout,
  SimSnapshot,
  SimSorted,
  SimulatorFeed,
} from "@/lib/simulator";
import type { ScanPlan } from "@/types/board";
import type { Decision, InspectionDetail, PhotoInspectionResponse } from "@/types/inspection";

/**
 * The 3D line for photos, with no simulator process. A photo goes
 * through the machine's steps, in order, each one a backend call made
 * when the line gets there:
 *
 *   1. the board is fed and the camera sweeps it (overview frames);
 *   2. it is identified among the registered designs
 *      (POST /inspections/from-photo, inspect=false);
 *   3. the identified design's golden references and scan plan are
 *      fetched (GET /boards/{id});
 *   4. its inspection is created from the identification
 *      (POST /inspections {identification_id});
 *   5. the camera goes over the scan plan, and each region is taken as it
 *      reaches it (POST /inspections/{id}/photo-regions/{n});
 *   6. the inspection is run (POST /inspections/{id}/run), the board waits
 *      at the sorter for the decision and goes to the PASS or FAIL tray.
 *
 * The photo stands in for the camera: the identification is computed from
 * the photo (sent before the board appears, to know its size and look;
 * shown when the sweep ends) and the regions are cut from it. The belt,
 * camera and servo motion is a visualisation, not a hardware run.
 *
 * A "replay" job shows an inspection that already ran, with the same
 * steps and no backend calls but reads.
 *
 * Produces the same SimSnapshot as sim/state_server.py, so FactoryScene
 * renders it unchanged.
 */

/**
 * The machine layout, belt mm. Mirrors config/machine.yaml (conveyor:
 * ir_sensor_mm, ir_to_stop_mm, stop_to_reject_mm, belt_speed_mm_s) and
 * sim/integrated.py (EXIT_MM = SORT_MM + 120): the backend does not serve
 * the conveyor settings.
 */
export const PHOTO_LAYOUT: SimLayout = {
  ir_mm: 80,
  stop_mm: 180,
  sort_mm: 300,
  exit_mm: 420,
  belt_speed_mm_s: 50,
  fov_height_mm: 57.6,
  max_position_error_mm: 3,
};

export type PlaybackJob =
  /** A photo to put through the machine flow. */
  | { kind: "photo"; key: string; label: string; file: File; boardId?: string }
  /** An inspection that already ran, shown again. */
  | { kind: "replay"; key: string; inspectionId: string; label?: string };

/** Where a photo is in the flow, reported to the page that queued it. */
export interface PhotoProgress {
  stage:
    | "identifying"
    | "sweep"
    | "not_identified"
    | "references"
    | "scanning"
    | "inspecting"
    | "sorted"
    | "error";
  response?: PhotoInspectionResponse;
  inspectionId?: string;
  error?: string;
}

const CAMERA_SPEED_MM_S = 30; // camera.x_speed_mm_s
const SETTLE_S = 0.5; // camera.settle_s
const SERVO_S = 0.6; // servo.extend_s / return_s
const IDENTIFY_S = 0.8; // how long "identifying" is shown
const REFERENCES_S = 0.8; // how long "fetching golden references" is shown at least
const OVERVIEW_END_MARGIN_MM = 1; // overview.end_margin_mm
const TICK_MS = 60;
const POLL_MS = 1000;

type Phase =
  | "loading"
  | "to_station"
  | "sweep"
  | "identifying"
  | "references"
  | "creating"
  | "scanning"
  | "running"
  | "to_sorter"
  | "at_sorter"
  | "pass_exit"
  | "rejecting"
  | "rejected";

interface Overview {
  start: number;
  step: number;
  fov: number;
}

interface Active {
  job: PlaybackJob;
  phase: Phase;
  /** A backend call for this phase is in flight. */
  busy: boolean;
  /** Seconds spent in the current phase. */
  timer: number;
  label: string;
  imageUrl: string;
  x: number;
  width: number;
  height: number;
  identificationId: string | null;
  result: "MATCH" | "UNCERTAIN" | "UNKNOWN" | null;
  confidence: number | null;
  reasons: string[];
  /** The design identified (or chosen by the operator); null = held. */
  designId: string | null;
  held: boolean;
  overview: Overview;
  frameTargets: number[];
  frames: { frame_no: number; x_mm: number; width_mm: number }[];
  plan: ScanPlan | null;
  referencesReady: boolean;
  inspectionId: string | null;
  detail: InspectionDetail | null;
  cameraX: number;
  captured: number;
  settle: number;
  servo: number;
  note: string;
}

interface Line {
  clock: number;
  paused: boolean;
  belt: boolean;
  captures: number;
  active: Active | null;
  sorted: SimSorted[];
  done: Set<string>;
  pass: number;
  fail: number;
  review: number;
  identified: number;
  held: number;
  lastDecision: string;
  lastTray: string;
  error: string;
}

/** Called by the line; the hook binds these to backend calls and the page. */
interface Hooks {
  call: (active: Active, work: () => Promise<void>) => void;
  progress: (active: Active, update: PhotoProgress) => void;
  preview: (url: string | null) => void;
}

function decisionOf(active: Active): Decision | null {
  if (active.held) return null;
  const detail = active.detail;
  if (!detail) return null;
  if (detail.status === "done") return detail.decision;
  // An inspection that failed is not passed: an operator looks at it.
  if (detail.status === "error") return "REVIEW";
  return null;
}

/** Camera positions of the sweep: until the board's far edge is in a frame. */
function sweepTargets(overview: Overview, width: number): number[] {
  const targets: number[] = [];
  for (let x = overview.start; targets.length < 40; x += overview.step) {
    targets.push(x);
    if (x + overview.fov >= width + OVERVIEW_END_MARGIN_MM) break;
  }
  return targets;
}

/** Moves the camera towards target; true once it is there. */
function moveCamera(active: Active, target: number, dt: number): boolean {
  const distance = target - active.cameraX;
  const move = CAMERA_SPEED_MM_S * dt;
  if (Math.abs(distance) > move) {
    active.cameraX += Math.sign(distance) * move;
    return false;
  }
  active.cameraX = target;
  return true;
}

function enter(active: Active, phase: Phase) {
  active.phase = phase;
  active.timer = 0;
  active.settle = 0;
}

/** A step that failed: the board is held and goes to the FAIL tray. */
function fail(line: Line, hooks: Hooks, active: Active, message: string) {
  line.error = `${active.label}: ${message}`;
  active.held = true;
  active.note = "error";
  hooks.progress(active, { stage: "error", error: message, inspectionId: active.inspectionId ?? undefined });
  enter(active, "to_sorter");
}

/** One step of the line: moves the active board by dt seconds. */
function step(line: Line, dt: number, hooks: Hooks) {
  const active = line.active;
  line.belt = false;
  if (!active || line.paused) return;
  if (active.phase !== "loading") line.clock += dt;
  active.timer += dt;

  const layout = PHOTO_LAYOUT;
  const v = layout.belt_speed_mm_s;
  const photo = active.job.kind === "photo" ? active.job : null;

  switch (active.phase) {
    case "loading":
      return;

    case "to_station": {
      line.belt = true;
      const stopAt = layout.stop_mm - active.width;
      active.x = Math.min(stopAt, active.x + v * dt);
      if (active.x >= stopAt) {
        active.cameraX = active.overview.start;
        active.frameTargets = sweepTargets(active.overview, active.width);
        enter(active, "sweep");
      }
      return;
    }

    // 1. Overview sweep: the machine does not know the board's design yet.
    case "sweep": {
      const target = active.frameTargets[active.frames.length];
      if (target === undefined) {
        enter(active, "identifying");
        return;
      }
      if (!moveCamera(active, target, dt)) return;
      active.settle += dt;
      if (active.settle >= SETTLE_S) {
        active.frames.push({
          frame_no: active.frames.length + 1,
          x_mm: target,
          width_mm: active.overview.fov,
        });
        active.settle = 0;
        line.captures += 1;
      }
      return;
    }

    // 2. Identification: shown once the sweep is over.
    case "identifying":
      if (active.timer < IDENTIFY_S) return;
      if (active.held) {
        line.held += 1;
        active.note = "not identified";
        hooks.progress(active, { stage: "not_identified" });
        enter(active, "to_sorter");
        return;
      }
      line.identified += 1;
      hooks.progress(active, { stage: "references" });
      enter(active, "references");
      return;

    // 3. The identified design's golden references and scan plan.
    case "references":
      if (!active.referencesReady && !active.busy) {
        const designId = active.designId!;
        hooks.call(active, async () => {
          const board = await getBoard(designId);
          if (!board.references_complete) {
            throw new Error(`${designId} has no complete set of golden references`);
          }
          active.plan = active.plan ?? board.scan_plan;
          active.referencesReady = true;
        });
      }
      if (active.referencesReady && active.timer >= REFERENCES_S) {
        enter(active, photo ? "creating" : "scanning");
      }
      return;

    // 4. The inspection of the identified board.
    case "creating":
      if (!active.busy && !active.inspectionId) {
        const identificationId = active.identificationId!;
        hooks.call(active, async () => {
          const created = await createInspectionFromIdentification(identificationId);
          active.inspectionId = created.inspection_id;
          hooks.progress(active, { stage: "scanning", inspectionId: created.inspection_id });
          enter(active, "scanning");
        });
      }
      return;

    // 5. The region scan of the scan plan, one capture per region.
    case "scanning": {
      const regions = active.plan?.regions ?? [];
      const next = regions[active.captured];
      if (!next) {
        enter(active, photo ? "running" : "to_sorter");
        return;
      }
      if (active.busy || !moveCamera(active, next.x_mm, dt)) return;
      active.settle += dt;
      if (active.settle < SETTLE_S) return;

      if (photo) {
        const inspectionId = active.inspectionId!;
        hooks.call(active, async () => {
          const taken = await takePhotoRegion(inspectionId, next.region_no);
          active.captured += 1;
          active.settle = 0;
          line.captures += 1;
          hooks.preview(resolveImageUrl(taken.image_url));
        });
      } else {
        active.captured += 1;
        active.settle = 0;
        line.captures += 1;
        const image = active.detail?.regions.find((r) => r.region_no === next.region_no);
        hooks.preview(image ? resolveImageUrl(image.image_url) : null);
      }
      return;
    }

    // 6. Compare with the golden references, in the background.
    case "running":
      if (!active.busy) {
        const inspectionId = active.inspectionId!;
        hooks.call(active, async () => {
          await runInspection(inspectionId);
          hooks.progress(active, { stage: "inspecting", inspectionId });
          enter(active, "to_sorter");
        });
      }
      return;

    case "to_sorter": {
      line.belt = true;
      const sortAt = layout.sort_mm - active.width;
      active.x = Math.min(sortAt, active.x + v * dt);
      if (active.x >= sortAt) enter(active, "at_sorter");
      return;
    }

    case "at_sorter": {
      if (active.held) {
        enter(active, "rejecting");
        return;
      }
      const decision = decisionOf(active);
      if (!decision) return;
      enter(active, decision === "PASS" ? "pass_exit" : "rejecting");
      active.servo = 0;
      return;
    }

    case "pass_exit":
      line.belt = true;
      active.x += v * dt;
      if (active.x >= layout.exit_mm) finish(line, hooks, active, "PASS");
      return;

    case "rejecting":
      active.servo = Math.min(1, active.servo + dt / SERVO_S);
      if (active.servo >= 1) enter(active, "rejected");
      return;

    case "rejected":
      active.servo = Math.max(0, active.servo - dt / SERVO_S);
      if (active.servo <= 0) finish(line, hooks, active, "FAIL");
      return;
  }
}

function finish(line: Line, hooks: Hooks, active: Active, tray: "PASS" | "FAIL") {
  const decision = decisionOf(active) ?? "REVIEW";
  line.sorted.push({
    sample_id: active.label,
    tray,
    decision,
    held: active.held,
    identified_as: active.designId,
    inspection_id: active.inspectionId,
    image_url: active.imageUrl,
    width_mm: active.width,
    height_mm: active.height,
  });
  if (!active.held) {
    if (decision === "PASS") line.pass += 1;
    else if (decision === "FAIL") line.fail += 1;
    else line.review += 1;
  }
  line.lastDecision = active.held ? "HELD" : decision;
  line.lastTray = tray;
  line.done.add(active.job.key);
  if (active.note !== "error") {
    hooks.progress(active, { stage: "sorted", inspectionId: active.inspectionId ?? undefined });
  }
  line.active = null;
}

const SIM_STATE: Record<Phase, SimBoard["state"]> = {
  loading: "TO_STATION",
  to_station: "TO_STATION",
  sweep: "SCANNING",
  identifying: "SCANNING",
  references: "SCANNING",
  creating: "SCANNING",
  scanning: "SCANNING",
  running: "SCANNING",
  to_sorter: "TO_SORTER",
  at_sorter: "AT_SORTER",
  pass_exit: "PASS_EXIT",
  rejecting: "REJECTING",
  rejected: "REJECTED",
};

/** What the station is doing, in words (SimBoard.note). */
function noteOf(active: Active): string {
  if (active.note === "error") return "Step failed: held for an operator";
  const beforeResult = ["loading", "to_station", "sweep", "identifying"].includes(active.phase);
  if (active.held && !beforeResult) return "Not identified: held for an operator";
  switch (active.phase) {
    case "sweep":
      return `Overview sweep: frame ${active.frames.length + 1}`;
    case "identifying":
      return "Identifying the design…";
    case "references":
      return `Fetching ${active.designId}'s golden references and scan plan…`;
    case "creating":
      return "Creating the inspection…";
    case "scanning":
      return `Scanning region ${Math.min(active.captured + 1, active.plan?.total_regions ?? 0)} / ${active.plan?.total_regions ?? "?"}`;
    case "running":
      return "Starting the inspection…";
    default:
      return "";
  }
}

function snapshotOf(line: Line, total: number): SimSnapshot {
  const active = line.active;
  const boards: SimBoard[] = [];

  if (active && active.phase !== "loading") {
    const plan = active.plan;
    const decision = decisionOf(active);
    const atStation = SIM_STATE[active.phase] === "SCANNING" || active.phase === "to_station";
    const shownDecision = atStation ? null : decision;
    const sweeping = active.phase === "sweep";
    const identified = !["to_station", "sweep", "identifying"].includes(active.phase);
    const regions = (plan?.regions ?? []).slice(0, active.captured);
    const atCamera = atStation && active.phase !== "to_station";

    boards.push({
      sample_id: active.label,
      // Ground truth is unknown for a photo: the design it was identified as.
      board_id: active.designId ?? "",
      x_mm: active.x,
      width_mm: active.width,
      height_mm: active.height,
      state: SIM_STATE[active.phase],
      decision: shownDecision,
      tray: active.held ? (atStation ? null : "FAIL") : shownDecision ? (shownDecision === "PASS" ? "PASS" : "FAIL") : null,
      inspecting: !atStation && !active.held && !decision,
      overshoot_mm: 0,
      inspection_id: active.inspectionId,
      held: active.held && identified,
      identification: {
        status: sweeping ? "sweeping" : identified ? "done" : "identifying",
        result: identified ? active.result : null,
        board_id: identified ? active.designId : null,
        confidence: identified ? active.confidence : null,
        width_mm: identified ? active.width : null,
        height_mm: identified ? active.height : null,
        reasons: identified ? active.reasons : [],
        identification_id: active.identificationId,
      },
      image_url: active.imageUrl,
      camera: atCamera
        ? {
            x_mm: active.cameraX,
            fov_width_mm:
              active.phase === "sweep" || active.phase === "identifying"
                ? active.overview.fov
                : plan?.camera.fov_width_mm ?? active.overview.fov,
            // Overview until the design is known; then the region scan.
            stage: identified ? "inspection" : "overview",
            phase: active.settle > 0 ? "capturing" : "moving",
            captured: active.captured,
            total: identified ? plan?.total_regions ?? null : null,
            regions: regions.map((r) => ({ region_no: r.region_no, x_mm: r.x_mm, width_mm: r.width_mm })),
            overview_frames: identified ? [] : active.frames,
          }
        : null,
      note: noteOf(active),
    });
  }

  const servoOn = active?.phase === "rejecting" || active?.phase === "rejected";
  const finished = !active && line.done.size >= total && total > 0;

  return {
    connected: true,
    ready: true,
    backend: "photo line",
    layout: PHOTO_LAYOUT,
    clock_s: line.clock,
    state: finished ? "COMPLETE" : "RUNNING",
    paused: line.paused,
    error: line.error,
    belt_running: line.belt,
    servo: {
      state: active?.phase === "rejecting" ? "EXTENDING" : active?.phase === "rejected" ? "RETURNING" : "IDLE",
      extension: servoOn ? active!.servo : 0,
    },
    total_boards: total,
    fed: line.done.size + (active ? 1 : 0),
    completed: line.sorted.length,
    pass_count: line.pass,
    fail_count: line.fail,
    review_count: line.review,
    identify: true,
    identified_count: line.identified,
    held_count: line.held,
    capture_count: line.captures,
    last_decision: line.lastDecision,
    last_tray: line.lastTray,
    boards,
    sorted: line.sorted,
  };
}

/** Width / height of an image, for a board whose design is not known. */
function imageAspect(url: string): Promise<number> {
  return new Promise((resolve) => {
    const image = new Image();
    image.onload = () => resolve(image.naturalWidth / Math.max(1, image.naturalHeight));
    image.onerror = () => resolve(1.5);
    image.src = url;
  });
}

/** The overview sweep's limits; the camera's own when the backend gave none. */
function overviewOf(plan: ScanPlan | null, given?: PhotoInspectionResponse["overview_plan"]): Overview {
  if (given) return { start: given.start_x_mm, step: given.step_mm, fov: given.fov_width_mm };
  const camera = plan?.camera;
  const fov = camera?.fov_width_mm ?? 36;
  const step = camera ? fov * (1 - camera.min_overlap) - camera.max_position_error_mm : 25.8;
  return { start: -5, step, fov };
}

function newActive(job: PlaybackJob): Active {
  return {
    job,
    phase: "loading",
    busy: false,
    timer: 0,
    label: job.label ?? (job.kind === "replay" ? job.inspectionId : "photo"),
    imageUrl: "",
    x: 0,
    width: 0,
    height: 0,
    identificationId: null,
    result: null,
    confidence: null,
    reasons: [],
    designId: null,
    held: false,
    overview: { start: -5, step: 25.8, fov: 36 },
    frameTargets: [],
    frames: [],
    plan: null,
    referencesReady: false,
    inspectionId: null,
    detail: null,
    cameraX: 0,
    captured: 0,
    settle: 0,
    servo: 0,
    note: "",
  };
}

/** Loads what the board needs before it is fed onto the belt. */
async function prepare(active: Active, hooks: Hooks) {
  const job = active.job;

  if (job.kind === "photo") {
    hooks.progress(active, { stage: "identifying" });
    const response = await inspectFromPhoto(job.file, job.boardId, true);
    active.identificationId = response.identification_id;
    active.result = response.result.result;
    active.confidence = response.result.confidence;
    active.reasons = response.result.reasons.slice(0, 2);
    active.designId = response.board_id ?? null;
    active.held = !response.board_id;
    active.imageUrl = response.board_preview;
    active.overview = overviewOf(null, response.overview_plan);
    const matched = response.matched_board;
    if (matched) {
      active.width = matched.width_mm;
      active.height = matched.height_mm;
    } else {
      // Not identified: shown at a nominal size, in the photo's proportions.
      const aspect = await imageAspect(response.board_preview);
      active.width = 60;
      active.height = Math.min(PHOTO_LAYOUT.fov_height_mm - 4, 60 / aspect);
    }
    hooks.progress(active, { stage: "sweep", response });
    return;
  }

  const detail = await getInspectionById(job.inspectionId);
  active.detail = detail;
  active.inspectionId = detail.inspection_id;
  active.identificationId = detail.identification_id ?? null;
  active.designId = detail.board_id;
  active.result = "MATCH";
  active.plan = detail.scan_plan;
  active.width = detail.scan_plan.board_width_mm;
  active.height = detail.scan_plan.board_height_mm;
  active.overview = overviewOf(detail.scan_plan);
  active.imageUrl = detail.regions[0] ? resolveImageUrl(detail.regions[0].image_url) : "";
  if (detail.identification_id) {
    try {
      const identification = await getIdentification(detail.identification_id);
      if (identification.board_image_url) active.imageUrl = resolveImageUrl(identification.board_image_url);
    } catch {
      // The first region image stands in for the board.
    }
  }
}

export interface PhotoPlayback extends SimulatorFeed {
  /** The camera frame to show: the last region image captured. */
  previewUrl: string | null;
  control: (action: "start" | "pause") => void;
}

/**
 * Runs the given jobs on the 3D line, one board at a time, in order;
 * jobs added later join the queue. Starts on its own. onProgress hears
 * where each photo is in the flow (by job key).
 */
export function usePhotoPlayback(
  jobs: PlaybackJob[],
  onProgress?: (key: string, update: PhotoProgress) => void
): PhotoPlayback {
  const lineRef = useRef<Line>({
    clock: 0,
    paused: false,
    belt: false,
    captures: 0,
    active: null,
    sorted: [],
    done: new Set(),
    pass: 0,
    fail: 0,
    review: 0,
    identified: 0,
    held: 0,
    lastDecision: "",
    lastTray: "",
    error: "",
  });
  const jobsRef = useRef(jobs);
  const progressRef = useRef(onProgress);
  const liveRef = useRef<{ snapshot: SimSnapshot | null; at: number }>({
    snapshot: null,
    at: 0,
  });
  const [snapshot, setSnapshot] = useState<SimSnapshot | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);

  useEffect(() => {
    jobsRef.current = jobs;
    progressRef.current = onProgress;
  }, [jobs, onProgress]);

  useEffect(() => {
    let cancelled = false;
    let last = performance.now();
    let publishAt = 0;
    let pollAt = 0;
    let polling = false;
    const line = lineRef.current;

    const hooks: Hooks = {
      call(active, work) {
        active.busy = true;
        work()
          .catch((error) => {
            if (!cancelled && line.active === active) {
              fail(line, hooks, active, error instanceof Error ? error.message : "Backend call failed");
            }
          })
          .finally(() => {
            active.busy = false;
          });
      },
      progress(active, update) {
        if (!cancelled) progressRef.current?.(active.job.key, update);
      },
      preview(url) {
        if (!cancelled) setPreviewUrl(url);
      },
    };

    async function load(active: Active) {
      try {
        await prepare(active, hooks);
        if (cancelled || line.active !== active) return;
        active.x = -active.width;
        enter(active, "to_station");
        line.error = "";
      } catch (error) {
        if (cancelled || line.active !== active) return;
        // Not readable or refused: skip it rather than stall the line.
        const message = error instanceof Error ? error.message : "Could not load";
        line.error = `${active.label}: ${message}`;
        hooks.progress(active, { stage: "error", error: message });
        line.done.add(active.job.key);
        line.active = null;
      }
    }

    async function refresh(active: Active) {
      polling = true;
      try {
        const detail = await getInspectionById(active.inspectionId!);
        if (!cancelled) active.detail = detail;
      } catch {
        // Try again at the next poll.
      } finally {
        polling = false;
      }
    }

    const timer = setInterval(() => {
      const now = performance.now();
      const dt = Math.min((now - last) / 1000, 0.25);
      last = now;

      if (!line.active) {
        const next = jobsRef.current.find((job) => !line.done.has(job.key));
        if (next) {
          line.active = newActive(next);
          void load(line.active);
        }
      }

      // The decision, once the inspection runs (photo) or for a replay.
      const active = line.active;
      const status = active?.detail?.status;
      const started = active && active.inspectionId && !active.held &&
        ["to_sorter", "at_sorter"].includes(active.phase);
      if (started && status !== "done" && status !== "error" && !polling && now >= pollAt) {
        pollAt = now + POLL_MS;
        void refresh(active!);
      }

      step(line, dt, hooks);

      const total = new Set(jobsRef.current.map((job) => job.key)).size;
      const snap = snapshotOf(line, total);
      liveRef.current = { snapshot: snap, at: now };
      // The 3D scene reads liveRef every frame; the panels need less.
      if (now >= publishAt) {
        publishAt = now + 200;
        setSnapshot(snap);
      }
    }, TICK_MS);

    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  function control(action: "start" | "pause") {
    lineRef.current.paused = action === "pause";
  }

  return {
    snapshot,
    liveRef,
    connected: true,
    everConnected: true,
    previewUrl,
    control,
  };
}
