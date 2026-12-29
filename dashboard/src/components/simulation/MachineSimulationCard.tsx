"use client";

import dynamic from "next/dynamic";
import { Component, useEffect, useRef, type ReactNode } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useInspection } from "@/hooks/use-inspection";
import { resolveImageUrl, type LivePhotoProgress, type PhotoBatch } from "@/lib/api";
import { sharedPipelineSteps } from "@/lib/live-pipeline";
import {
  abandonCycle, autoFollow, observeBatch, observeLive, setCycleImage, settleFromInspection,
  useMachineSimulation, type MachinePhase,
} from "@/lib/machine-simulation";
import type { Board } from "@/types/board";

const MachineScene = dynamic(() => import("./MachineScene"), {
  ssr: false,
  loading: () => <p className="p-6 text-sm text-muted-foreground">Loading 3D scene…</p>,
});

class SceneBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    return this.state.failed
      ? <p className="p-6 text-sm text-muted-foreground">3D graphics are unavailable on this device. The rest of Live Monitoring still works.</p>
      : this.props.children;
  }
}

const PHASE_LABEL: Record<MachinePhase, string> = {
  idle: "Idle", feeding: "Conveyor running", positioning: "Positioning IR · conveyor stopped", capturing: "ESP32-CAM capture",
  inspecting: "Conveyor stopped · inspecting", result: "Decision received", transporting: "Conveyor running",
  sorting: "Exit IR · sorting", attention: "Operator attention",
};
const NO_TOKENS: ReadonlySet<string> = new Set();

/**
 * For a following cycle, the board image the backend received (as straightened
 * for comparison), copied to a local object URL so it stays available after the
 * backend removes its temporary input.
 */
function useFollowedImage(cycle: number, inspectionId: string | null, enabled: boolean) {
  const { data } = useInspection(enabled && inspectionId ? inspectionId : "");
  const source = data?.inspection_id === inspectionId ? data?.regions[0]?.image_url ?? null : null;
  const fetched = useRef<{ cycle: number; url: string | null } | null>(null);
  useEffect(() => {
    if (!enabled || !source || fetched.current?.cycle === cycle) return;
    const entry: { cycle: number; url: string | null } = { cycle, url: null };
    fetched.current = entry;
    fetch(resolveImageUrl(source), { cache: "no-store" })
      .then((response) => (response.ok ? response.blob() : Promise.reject(new Error(String(response.status)))))
      .then((blob) => {
        if (fetched.current !== entry) return;
        entry.url = URL.createObjectURL(blob);
        setCycleImage(cycle, entry.url);
      })
      .catch(() => { if (fetched.current === entry) fetched.current = null; /* retried on the next update */ });
  }, [cycle, source, enabled]);
  // The object URL lives exactly as long as its PCB cycle.
  useEffect(() => () => {
    const entry = fetched.current;
    if (entry?.cycle === cycle) {
      if (entry.url) URL.revokeObjectURL(entry.url);
      fetched.current = null;
    }
  }, [cycle]);
}

export function MachineSimulationCard({ live, connected, batch, boards, visible }: {
  live: LivePhotoProgress | null;
  connected: boolean;
  batch?: PhotoBatch;
  boards?: Board[];
  visible: boolean;
}) {
  const state = useMachineSimulation();

  // Runs by itself: follows every PCB the backend inspects (single photo or batch).
  useEffect(() => { autoFollow(live); }, [live]);
  useEffect(() => { observeBatch(batch?.batch_id); }, [batch?.batch_id]);
  // The machine follows the same backend progress as the pipeline card.
  useEffect(() => { observeLive(live, NO_TOKENS); }, [live]);

  useFollowedImage(state.cycle, state.inspectionId, state.mode === "follow");

  const cycleLive = live && state.token && live.token === state.token ? live : null;

  // If the live progress no longer refers to the PCB on the machine, its own
  // inspection record (same inspection ID) settles it instead.
  const orphaned = state.mode === "follow" && state.phase === "inspecting" && !cycleLive;
  const { data: record } = useInspection(orphaned && state.inspectionId ? state.inspectionId : "");
  useEffect(() => {
    if (orphaned && record) settleFromInspection(state.cycle, record);
  }, [orphaned, record, state.cycle]);
  // Without an inspection ID there is nothing to check: take it off after a while.
  useEffect(() => {
    if (!orphaned || state.inspectionId) return;
    const timer = setTimeout(() => abandonCycle(state.cycle), 30_000);
    return () => clearTimeout(timer);
  }, [orphaned, state.inspectionId, state.cycle]);
  const boardId = cycleLive?.board_id ?? state.boardId ?? null;
  const board = boards?.find((item) => item.board_id === boardId);
  const backendStage = cycleLive
    ? sharedPipelineSteps(cycleLive).find((step) => step.state === "active" || step.state === "error")?.name ?? "Inspection complete"
    : state.phase === "inspecting" ? "Waiting for backend progress" : null;

  const total = batch?.total ?? 0;
  const done = Math.min(batch?.completed ?? 0, total);
  const active = state.phase !== "idle" && state.phase !== "attention";
  const running = active || (total > 0 && done < total);
  const status = !connected ? { label: "Backend unavailable", tone: "bg-decision-review/15 text-decision-review" }
    : state.phase === "attention" ? { label: "Needs attention", tone: "bg-decision-review/15 text-decision-review" }
    : running ? { label: "Running", tone: "bg-primary/15 text-primary" }
    : { label: "Stopped", tone: "bg-muted text-muted-foreground" };
  // Scene labels only while the machine is running or needs attention.
  const showLabels = running || state.phase === "attention";

  return (
    <Card className="h-full">
      <CardHeader className="flex flex-row items-start justify-between gap-3">
        <div className="min-w-0">
          <CardTitle className="text-base">Process Monitoring</CardTitle>
          <p className="mt-1 text-xs text-muted-foreground">
            Virtual Machine Simulation · starts automatically when PCBs arrive for inspection. Movement, sensors and sorting are simulated; the photo, inspection and decision are real.
          </p>
        </div>
        <span className={`shrink-0 rounded-full px-2.5 py-1 text-xs font-semibold ${status.tone}`} role="status">{status.label}</span>
      </CardHeader>
      <CardContent className="flex min-h-0 flex-1 flex-col gap-2">
        <div className="relative min-h-0 flex-1 overflow-hidden rounded-xl border border-foreground/10 bg-[#0f1a28]" role="img"
          aria-label="Virtual conveyor with stationary ESP32-CAM, positioning and exit IR sensors, servo reject arm and PASS and FAIL trays">
          {visible && (
            <div className="absolute inset-x-0 top-1/2 aspect-video max-h-full w-full -translate-y-1/2">
              <SceneBoundary>
                <MachineScene state={state} widthMm={board?.width_mm} heightMm={board?.height_mm} />
              </SceneBoundary>
            </div>
          )}
          {showLabels && <>
          <div className="pointer-events-none absolute left-3 top-3 flex flex-wrap gap-2 text-xs font-medium">
            <span className="rounded-full bg-black/60 px-2.5 py-1 text-white">Machine: {PHASE_LABEL[state.phase]}</span>
            {backendStage && <span className="rounded-full bg-primary/85 px-2.5 py-1 text-primary-foreground">Backend: {backendStage}</span>}
            {state.decision && (
              <span className={state.decision === "PASS" ? "rounded-full bg-decision-pass px-2.5 py-1 text-white" : "rounded-full bg-decision-fail px-2.5 py-1 text-white"}>
                {state.decision}
              </span>
            )}
          </div>
          <p className="pointer-events-none absolute inset-x-3 bottom-8 text-sm text-white drop-shadow">
            {!connected ? "Backend progress is unavailable; the machine waits without assuming results." : state.message}
          </p>
          <div className="pointer-events-none absolute bottom-2 left-3 flex flex-wrap gap-x-3 text-xs text-white/70">
            <span>● green: positioning IR (stops conveyor, triggers ESP32-CAM)</span><span>● amber: exit IR (opposite reject arm)</span><span>end tray: PASS</span><span>rear tray: FAIL</span>
          </div>
          </>}
        </div>

          <dl className="grid grid-cols-3 gap-1 text-center">
            {[
              ["Batch total", total], ["Inspected", done], ["Remaining", Math.max(0, total - done)],
              ["PASS tray", state.pass], ["FAIL tray", state.fail], ["Not sorted", state.unsorted],
            ].map(([label, value]) => (
              <div key={label} className="rounded-lg border border-foreground/8 bg-muted/30 px-2 py-1.5">
                <dt className="text-xs text-muted-foreground">{label}</dt>
                <dd className="text-base font-semibold tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
      </CardContent>
    </Card>
  );
}
