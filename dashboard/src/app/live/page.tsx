"use client";

import Link from "next/link";
import "./live.css";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Activity, ArrowRight, Check, CircleAlert, Clock3, Cpu, Fingerprint, LoaderCircle, Minus } from "lucide-react";
import { cn } from "cn";

import { useBoards, useInspection, useLiveStatus } from "@/hooks/use-inspection";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { usePhotoQueue } from "@/lib/photo-queue";
import { StatusPill } from "@/components/dashboard/StatusPill";
import { getCurrentPhotoBatch, getPhotoChanges, getPhotoProgress, type PhotoProgress } from "@/lib/api";
import { failureReasons, visibleDecision } from "@/lib/decisions";
import { photoPlayback } from "@/lib/photo-playback";
import { pipelineDisplay, sharedPipelineSteps, type PipelineStep } from "@/lib/live-pipeline";
import { MachineSimulationCard } from "@/components/simulation/MachineSimulationCard";
import { useMachineSimulation } from "@/lib/machine-simulation";
import {
  ErrorState,
  PageHeader,
} from "@/components/dashboard/QueryState";
import type { InspectionDetail, InspectionStatus } from "@/types/inspection";
import type { LiveStatus } from "@/types/dashboard";

const STAGE_TEXT: Record<InspectionStatus, string> = {
  receiving: "Preparing image",
  inspecting: "Processing",
  done: "Completed",
  error: "Error",
};

// Keep completed stages across client-side navigation without storing PCB data.
const seenPipelineStages = new Map<string, Set<string>>();

function Metric({
  label,
  icon: Icon,
  children,
}: {
  label: string;
  icon: typeof Activity;
  children: React.ReactNode;
}) {
  return (
    <div className="min-w-0 rounded-xl border border-foreground/8 bg-card p-2 sm:px-4 sm:py-[clamp(0.5rem,1.6dvh,1.25rem)]">
      <div className="flex items-center gap-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">
        <Icon className="size-3.5" />
        {label}
      </div>
      <div className="mt-1 min-w-0 max-sm:[&>*]:text-xs [&>p]:truncate">{children}</div>
    </div>
  );
}

export default function LivePage() {
  const [showProcessMonitoring, setShowProcessMonitoring] = useState(false);
  const queue = usePhotoQueue();
  const simulation = useMachineSimulation();
  const photo = simulation.mode === "queue" && simulation.running
    ? queue.photos.find((item) => item.key === simulation.photoKey)
    : queue.photos.find((item) => item.state === "uploading" || (item.state === "inspecting" && !item.finished))
      ?? (queue.running ? queue.photos.find((item) => item.state === "queued") : undefined)
      ?? [...queue.photos].reverse().find((item) => item.finished && item.response?.inspection_id);
  const localUploading = photo?.state === "uploading" || photo?.state === "queued";
  const sharedQuery = useQuery({
    queryKey: ["shared-live-photo"],
    queryFn: async () => {
      const after = photoPlayback.cursor;
      const changes = await getPhotoChanges(after);
      photoPlayback.receive(changes, after);
      return changes.cursor;
    },
    refetchInterval: (query) => query.state.error ? 10_000 : 1_000,
    refetchIntervalInBackground: true,
    retry: false,
  });
  const playback = useSyncExternalStore(photoPlayback.subscribe, photoPlayback.snapshot, () => null);
  const shared = playback?.photo ?? null;
  // Until this browser's new upload reaches the server, do not show the
  // previous shared photo as if it were the one being submitted.
  const live = playback?.settled && localUploading && photo?.progressToken !== shared?.token ? null : shared;
  const simulationPreparing = Boolean(!live && simulation.running && simulation.photoKey && photo?.state === "queued");
  const uploading = live ? (live.phase === "identifying" || live.phase === "preparing_image") : localUploading;
  const progress = useQuery({
    queryKey: ["photo-progress", photo?.progressToken],
    queryFn: () => getPhotoProgress(photo!.progressToken!),
    enabled: Boolean(!live && photo?.progressToken && !photo.finished),
    retry: false,
    refetchInterval: 1_000,
    refetchIntervalInBackground: true,
  });
  const preferredId = live ? live.inspection_id ?? undefined : photo?.response?.inspection_id ?? photo?.trackingInspectionId ?? undefined;
  const { data, dataUpdatedAt: liveUpdatedAt, isLoading, isError, error, refetch } = useLiveStatus(preferredId, { enabled: !live });
  const observedId = live ? undefined : preferredId ?? (!uploading ? data?.inspection_id ?? undefined : undefined);
  const { data: inspectionDetail, dataUpdatedAt: detailUpdatedAt } = useInspection(observedId ?? "", { refreshAlways: true });
  const boards = useBoards({ refresh: true, cloud: true });
  const fallback: LiveStatus = {
    machine_status: "OFFLINE", inspection_id: null, board_id: null, status: null,
    regions_received: 0, total_regions: 0, received_regions: [], sorted_tray: null,
    error: null, decision: null, stitched_status: null, last_decision: null,
    identification_method: "unknown",
  };
  const latestLive = !uploading && (!preferredId || data?.inspection_id === preferredId) ? data ?? null : null;
  const currentData = !uploading && inspectionDetail && inspectionDetail.inspection_id === observedId &&
    (!latestLive || detailUpdatedAt >= liveUpdatedAt)
    ? mergeLiveInspection(latestLive ?? { ...fallback, machine_status: data?.machine_status ?? "OFFLINE" }, inspectionDetail)
    : latestLive;
  const savingImage = live ? live.phase === "uploading" : currentData?.status === "done" && currentData.stitched_status == null;
  const uploadFailed = live ? live.phase === "upload_failed" : currentData?.status === "done" && currentData.stitched_status === "failed";
  const busy = live ? !["done", "error", "not_identified", "upload_failed"].includes(live.phase)
    : uploading || savingImage || currentData?.status === "receiving" || currentData?.status === "inspecting";
  const baseView = currentData ?? { ...fallback, machine_status: data?.machine_status ?? fallback.machine_status };
  const view: LiveStatus = live ? {
    ...baseView, machine_status: sharedQuery.isError ? baseView.machine_status : "ONLINE",
    inspection_id: live.inspection_id, board_id: live.board_id,
    status: live.phase === "error" || live.phase === "not_identified" ? "error"
      : ["uploading", "upload_failed", "done"].includes(live.phase) ? "done"
      : uploading ? "receiving" : "inspecting",
    decision: live.decision, error: live.error,
    failure_stage: live.failure_stage, failure_reason: live.failure_reason, failure_reasons: live.failure_reasons,
    stitched_status: live.phase === "done" ? "uploaded" : live.phase === "upload_failed" ? "failed" : null,
    identification_method: live.identification_method,
  } : baseView;
  const decision = visibleDecision(view.decision);
  const currentBoardId = live ? live.board_id : uploading ? photo?.boardId : (photo?.response?.board_id ?? view.board_id);
  const boardName = live?.board_name ?? boards.data?.boards.find((board) => board.board_id === currentBoardId)?.board_name;
  const queueResult = photo?.response?.result.result;
  const method = live ? live.identification_method : uploading ? (photo?.boardId ? "selected" : "automatic") :
    queueResult === "SKIPPED" ? "selected" : queueResult === "MATCH" ? "automatic" : view.identification_method;
  const waiting = !live && Boolean(preferredId && !currentData);
  const steps = simulationPreparing
    ? pipelineSteps(null, false, method).map((step) => ({ ...step, state: "pending" as const }))
    : live ? sharedPipelineSteps(live) : pipelineSteps(currentData, Boolean(uploading), method, photo ? progress.data : undefined, waiting);
  const liveStep = live ? steps.find((step) => step.state === "active" || step.state === "error") : undefined;
  const pipelineId = live && photo?.progressToken === live.token
    ? photo.key : live?.token ?? photo?.key ?? view.inspection_id ?? "idle";
  const showResult = Boolean(decision && (live || view.status === "done") && !uploading && !waiting);
  const reasons = failureReasons(view);
  const batch = useQuery({
    queryKey: ["current-photo-batch"],
    queryFn: getCurrentPhotoBatch,
  });

  return (
    <div className="live-page flex h-full flex-col overflow-hidden">
      <div className="live-heading">
        <PageHeader
          icon={Activity}
          title="Live Monitoring"
          description="Follow the current PCB from identification through annotated image upload."
          actions={
            <>
              <StatusPill tone={busy ? "busy" : "idle"} pulse={busy}>
                {view.machine_status === "OFFLINE" ? "Backend offline" : savingImage ? "Saving annotated image" : busy ? "Inspection running" : uploadFailed || view.status === "error" ? "Needs attention" : "No active inspection"}
              </StatusPill>
              <Button variant="outline" onClick={() => setShowProcessMonitoring((visible) => !visible)}
                aria-expanded={showProcessMonitoring} aria-controls="process-monitoring">
                {showProcessMonitoring ? "Hide Process Monitoring" : "Show Process Monitoring"}
              </Button>
            </>
          }
        />
      </div>

      {!live && isError && !data && <ErrorState error={error} onRetry={() => refetch()} />}
      {!live && isError && data && <p role="status" className="text-sm text-decision-review">Could not refresh activity. Showing the last successful update; retrying automatically.</p>}
      {live && sharedQuery.isError && <p role="status" className="text-sm text-decision-review">Live connection interrupted. Showing the last reported stage while reconnecting.</p>}
      {showResult && (
        <div role="status" className={cn(
          "flex shrink-0 items-center gap-3 rounded-xl border border-l-4 px-3 py-2",
          decision === "FAIL"
            ? "border-decision-fail/25 border-l-decision-fail bg-decision-fail/10"
            : "border-decision-pass/25 border-l-decision-pass bg-decision-pass/10"
        )}>
          <DecisionBadge decision={decision} />
          <div className="max-h-[clamp(3rem,10dvh,7rem)] min-w-0 space-y-1 overflow-auto text-sm font-medium break-words max-sm:text-xs">
            {reasons.length ? reasons.map(reason => <p key={reason}>{reason}</p>) :
              <p>{decision === "PASS" ? "Board passed inspection" : "Board failed inspection"}</p>}
          </div>
        </div>
      )}
      <div className="live-metrics grid grid-cols-3 gap-2 sm:gap-4">
        <Metric label="Inspection ID" icon={Fingerprint}>
          <p className="break-all font-mono text-lg font-semibold">{live ? live.inspection_id ?? "Not assigned yet" : preferredId ?? progress.data?.inspection_id ?? (uploading ? "Not assigned yet" : view.inspection_id ?? "—")}</p>
        </Metric>

        <Metric label="Stage" icon={Activity}>
          {live ? (
            <StatusPill tone={liveStep?.state === "error" ? "offline" : busy ? "busy" : "online"} pulse={busy}>
              {liveStep?.name ?? "Completed"}
            </StatusPill>
          ) : uploading ? (
            <StatusPill tone="busy" pulse>{simulationPreparing ? "Waiting for virtual capture" : progress.data?.phase === "preparing_image" ? "Preparing board image" : progress.data?.phase === "starting_inspection" ? "Starting inspection" : "Photo and identification"}</StatusPill>
          ) : savingImage ? (
            <StatusPill tone="busy" pulse>Saving annotated image</StatusPill>
          ) : uploadFailed ? (
            <StatusPill tone="offline">Image upload failed</StatusPill>
          ) : waiting || isLoading ? (
            <span className="text-sm text-muted-foreground">Loading inspection…</span>
          ) : view.status ? (
            <StatusPill
              tone={view.status === "error" ? "offline" : view.status === "done" ? "online" : "busy"}
              pulse={busy}
              className="text-sm"
            >
              {STAGE_TEXT[view.status]}
            </StatusPill>
          ) : (
            <span className="flex items-center gap-2 text-sm text-muted-foreground">
              <Clock3 className="size-4" /> Waiting
            </span>
          )}
        </Metric>

        <Metric label="PCB type" icon={Cpu}>
          <p title={boardName ?? undefined} className="break-words text-lg font-semibold">
            {boardName ?? (currentBoardId && boards.isLoading ? "Loading name…" : currentBoardId ? "Name unavailable" : uploading ? "Awaiting identification" : "Not available")}
          </p>
        </Metric>

      </div>

      <div className="live-panels grid min-h-0 flex-1">
        <div id="process-monitoring" className="min-h-0 min-w-0" hidden={!showProcessMonitoring}>
          <MachineSimulationCard live={shared} connected={!sharedQuery.isError && !sharedQuery.isPending}
            batch={batch.data} boards={boards.data?.boards} visible={showProcessMonitoring} />
        </div>

        <Card className="live-pipeline min-h-0 min-w-0">
          <CardHeader className="flex items-center justify-between gap-2">
            <CardTitle className="text-base">Inspection pipeline</CardTitle>
            {!uploading && (preferredId ?? view.inspection_id) && (
              <Link
                href={`/results/${preferredId ?? view.inspection_id}`}
                className="inline-flex shrink-0 items-center gap-1 text-sm font-medium text-primary hover:underline"
              >
                View inspection <ArrowRight className="size-4" />
              </Link>
            )}
          </CardHeader>

          <CardContent className="live-body flex min-h-0 flex-1 flex-col">
            <LivePipeline
              key={pipelineId}
              identity={pipelineId}
              steps={steps}
              bannerReason={showResult && reasons.length ? reasons.join(" ") : undefined}
              ordered={Boolean(live)}
              finished={live ? live.phase === "done" : Boolean(currentData?.status === "done" && currentData.stitched_status === "uploaded")}
            />
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

/** Keep the pipeline aligned with the freshest detail response for this inspection. */
function mergeLiveInspection(live: LiveStatus, inspection: InspectionDetail): LiveStatus {
  return {
    ...live,
    inspection_id: inspection.inspection_id,
    board_id: inspection.board_id,
    status: inspection.status,
    decision: inspection.decision,
    failure_stage: inspection.failure_stage,
    failure_reason: inspection.failure_reason,
    failure_reasons: inspection.failure_reasons,
    error: inspection.error,
    regions_received: inspection.regions_received,
    total_regions: inspection.total_regions,
    received_regions: inspection.regions.map((region) => region.region_no),
    sorted_tray: inspection.sorted_tray,
    stitched_status: inspection.stitched_image?.status ?? null,
  };
}

function pipelineSteps(data: LiveStatus | null, uploading: boolean, method: LiveStatus["identification_method"], progress?: PhotoProgress, awaitingInspection = false): PipelineStep[] {
  const status = data?.status;
  const decision = visibleDecision(data?.decision);
  const received = data?.regions_received ?? progress?.regions_received ?? 0;
  const total = data?.total_regions ?? progress?.total_regions ?? 0;
  const completed = status === "done";
  if (completed && data?.failure_stage === "identification") {
    return sharedPipelineSteps({
      token: data.inspection_id ?? "", board_id: data.board_id, inspection_id: data.inspection_id,
      phase: data.stitched_status === "uploaded" ? "done" : data.stitched_status === "failed" ? "upload_failed" : "uploading",
      decision: data.decision, failure_stage: data.failure_stage, failure_reason: data.failure_reason, failure_reasons: data.failure_reasons,
      identification_method: method === "selected" ? "selected" : "automatic", error: data.error,
    });
  }
  const uploaded = completed && data?.stitched_status === "uploaded";
  const preparing = progress?.phase === "preparing_image" || progress?.phase === "preparing_regions";
  const starting = progress?.phase === "starting_inspection" || awaitingInspection;
  const identified = Boolean(data?.inspection_id) || preparing || starting;
  return [
    { name: "Photo & identification", detail: method === "selected" ? "Verify the selected PCB type against the photo" : method === "automatic" ? (identified ? "PCB type identified automatically" : "Finding and identifying the PCB type") : "Identification method unavailable", state: identified ? "done" : uploading ? "active" : "pending" },
    { name: "Prepare board image", detail: completed || (total > 0 && received >= total) ? "Board image ready" : preparing ? "Straightening the complete board image" : "Waiting for the board image", state: completed || starting || (total > 0 && received >= total) ? "done" : status === "receiving" || (!data && preparing) ? "active" : "pending" },
    { name: "Compare images", detail: status === "error" ? (data?.error || "Inspection failed") : starting && !data ? "Starting comparison with the golden board" : "Compare the board with the golden reference", state: status === "error" ? "error" : status === "inspecting" || (!data && starting) ? "active" : completed ? "done" : "pending" },
    { name: "Inspection result", detail: completed ? (decision ? `Decision: ${decision}` : "Inspection processed") : "Waiting for a decision", state: completed ? "done" : "pending" },
    { name: "Upload annotated image", detail: !completed ? "Waiting for the inspection image" : uploaded ? "Annotated image saved to cloud" : data?.stitched_status === "failed" ? "Image upload failed; retry may be needed" : "Uploading annotated image to the cloud", state: uploaded ? "done" : completed && data?.stitched_status === "failed" ? "error" : completed ? "active" : "pending" },
    { name: "Inspection complete", detail: uploaded ? (decision ? `Inspection finished: ${decision}` : "Inspection finished") : completed ? "Waiting for the annotated image upload" : "Waiting for the inspection result", state: uploaded ? "done" : "pending" },
  ];
}

function LivePipeline({ steps, identity, ordered, finished, bannerReason }: {
  steps: PipelineStep[];
  identity: string;
  ordered: boolean;
  finished: boolean;
  bannerReason?: string;
}) {
  const [completed, setCompleted] = useState(() => {
    const seen = seenPipelineStages.get(identity);
    if (!seen && finished) return steps.length;
    let count = 0;
    if (!seen) {
      // On first viewing an existing inspection, start at its actual stage.
      while (count < steps.length && steps[count].state === "done") count++;
      return count;
    }
    while (count < steps.length && seen.has(steps[count].name)) count++;
    return count;
  });
  const startedAt = useRef<number | null>(null);
  const currentState = steps[completed]?.state;
  const currentName = steps[completed]?.name;

  useEffect(() => { startedAt.current = null; }, [completed]);
  useEffect(() => {
    if (ordered || !currentName) return;
    if (currentState === "active" && startedAt.current === null) startedAt.current = performance.now();
    if (currentState !== "done") return;
    const elapsed = startedAt.current === null ? 0 : performance.now() - startedAt.current;
    const timer = window.setTimeout(() => {
      if (identity !== "idle") {
        const seen = seenPipelineStages.get(identity) ?? new Set<string>();
        for (let index = 0; index < completed; index++) seen.add(steps[index].name);
        seen.add(currentName);
        seenPipelineStages.set(identity, seen);
        if (seenPipelineStages.size > 100) {
          const oldest = seenPipelineStages.keys().next().value;
          if (oldest) seenPipelineStages.delete(oldest);
        }
      }
      setCompleted((value) => value + 1);
    }, Math.max(0, (completed >= 3 ? 350 : 0) - elapsed));
    return () => window.clearTimeout(timer);
  }, [ordered, completed, currentState, currentName, identity, steps]);

  const display = pipelineDisplay(steps, ordered ? steps.length : completed);
  const transitioning = display.some((step) => step.transition);
  const count = display.filter(step => step.complete).length;
  const percent = Math.round(count / steps.length * 100);
  const error = steps.find(step => step.state === "error");

  return (
    <>
      <div className="live-progress flex shrink-0 items-center gap-3 text-xs font-medium tabular-nums">
        <span className="text-muted-foreground">{count} of {steps.length} stages</span>
        <div role="progressbar" aria-label="Inspection progress" aria-valuenow={percent}
          className="h-2 flex-1 overflow-hidden rounded-full bg-foreground/10">
          <div className={cn("h-full rounded-full motion-safe:transition-[width] motion-safe:duration-300",
            error ? "bg-decision-fail" : "bg-primary")} style={{ width: percent + "%" }} />
        </div>
        <span className="min-w-9 text-right font-bold">{percent}%</span>
      </div>
      {error && <p role="alert" className="max-h-[15cqh] overflow-auto text-xs text-decision-fail">{error.detail}</p>}
      <ol className="grid min-h-0 flex-1 motion-safe:animate-in motion-safe:fade-in motion-safe:duration-300" aria-label="Inspection pipeline">
        {steps.map((step, index) => {
          const { complete, active, failed, transition } = display[index];
          return (
            <li key={step.name} data-connected={complete && !step.skipped} className={cn(
              "flex min-h-0 min-w-0 flex-col justify-center rounded-xl border transition-colors",
                step.skipped ? "border-foreground/8 bg-muted/20" : complete ? "border-decision-pass/25 bg-decision-pass/5" : active ? "border-primary bg-primary/15 ring-1 ring-primary shadow-[inset_4px_0_0_var(--primary)]" : failed ? "border-decision-fail/40 bg-decision-fail/10" : transition ? "border-decision-pass/25 bg-decision-pass/5" : "border-foreground/8 bg-muted/20"
            )} aria-current={active ? "step" : undefined}>
              <div className="flex items-center gap-2.5">
              <span className={cn(
                "relative flex size-10 shrink-0 items-center justify-center rounded-full border text-sm font-semibold",
                step.skipped ? "border-foreground/15 text-muted-foreground" : complete ? "border-decision-pass/50 bg-decision-pass/20 text-decision-pass" :
                active ? "border-primary bg-primary text-primary-foreground shadow-[0_0_24px_-4px] shadow-primary/60" :
                failed ? "border-decision-fail/50 bg-decision-fail/15 text-decision-fail" : "border-foreground/15 bg-card text-muted-foreground"
              )}>
                {step.skipped ? <Minus className="size-[1.375rem]" aria-hidden="true" /> : complete ? <Check className="size-[1.375rem]" aria-hidden="true" /> : transition || (active && !transitioning) ? <LoaderCircle className="size-[1.375rem] motion-safe:animate-spin" aria-hidden="true" /> : failed ? <CircleAlert className="size-[1.375rem]" aria-hidden="true" /> : <span aria-hidden="true">{index + 1}</span>}
              </span>
              <div className="min-w-0">
                  <p className={cn("text-sm font-semibold", active && "text-primary")}>{step.name}</p>
                  <span className={cn("text-xs font-semibold", step.skipped ? "text-muted-foreground" : complete || transition ? "text-decision-pass" : active ? "text-primary" : failed ? "text-decision-fail" : "text-muted-foreground")}>
                    {step.skipped ? "Skipped" : complete ? "Completed" : active ? "In progress" : failed ? "Needs attention" : step.state === "done" ? "Completed · updating display" : "Upcoming"}
                  </span>
              </div>
              </div>
              {!failed && <p className="mt-1 overflow-auto text-xs text-muted-foreground">
                {step.detail === bannerReason ? "Decision: FAIL" : step.detail}
              </p>}
            </li>
          );
        })}
      </ol>
    </>
  );
}
