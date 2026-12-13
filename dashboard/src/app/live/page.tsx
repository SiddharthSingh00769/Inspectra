"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Activity, ArrowRight, Check, CircleAlert, Clock3, Cpu, Fingerprint, Images, LoaderCircle, Radio } from "lucide-react";
import { cn } from "cn";

import { useBoards, useLiveStatus } from "@/hooks/use-inspection";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { MachineStatus } from "@/components/dashboard/MachineStatus";
import { usePhotoQueue } from "@/lib/photo-queue";
import { StatusPill } from "@/components/dashboard/StatusPill";
import { CountUp } from "@/components/dashboard/Motion";
import { getPhotoProgress, type PhotoProgress } from "@/lib/api";
import {
  ErrorState,
  PageHeader,
} from "@/components/dashboard/QueryState";
import type { InspectionStatus } from "@/types/inspection";
import type { LiveStatus } from "@/types/dashboard";

const STAGE_TEXT: Record<InspectionStatus, { label: string; description: string }> = {
  receiving: {
    label: "Preparing image",
    description: "Waiting for the board image to arrive from the inspection system.",
  },
  inspecting: {
    label: "Processing",
    description: "The board image is being compared with the golden reference.",
  },
  done: {
    label: "Completed",
    description: "A decision has been made for this board.",
  },
  error: {
    label: "Error",
    description: "The inspection needs attention.",
  },
};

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
    <div className="rounded-2xl border border-foreground/7 bg-card/80 p-4 shadow-lg shadow-black/20 sm:p-5">
      <div className="flex items-center gap-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">
        <Icon className="size-3.5" />
        {label}
      </div>
      <div className="mt-3 min-h-8">{children}</div>
    </div>
  );
}

/** Circular progress with the count in the middle. */
function ProgressRing({ value, total }: { value: number; total: number }) {
  const radius = 40;
  const circumference = 2 * Math.PI * radius;
  const share = total > 0 ? value / total : 0;

  return (
    <div className="relative size-28 shrink-0">
      <svg viewBox="0 0 100 100" className="size-full -rotate-90">
        <defs>
          <linearGradient id="ring-grad" x1="0" x2="1" y1="0" y2="1">
            <stop offset="0%" stopColor="var(--color-primary)" />
            <stop offset="100%" stopColor="var(--color-chart-2)" />
          </linearGradient>
        </defs>
        <circle cx="50" cy="50" r={radius} fill="none" stroke="oklch(1 0 0 / 7%)" strokeWidth="8" />
        <circle
          cx="50"
          cy="50"
          r={radius}
          fill="none"
          stroke="url(#ring-grad)"
          strokeWidth="8"
          strokeLinecap="round"
          strokeDasharray={`${share * circumference} ${circumference}`}
          className="transition-all duration-700"
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-2xl font-semibold">
          <CountUp value={Math.round(share * 100)} suffix="%" />
        </span>
        <span className="text-[10px] text-muted-foreground tabular-nums">
          {value}/{total} stages
        </span>
      </div>
    </div>
  );
}

export default function LivePage() {
  const queue = usePhotoQueue();
  const photo = queue.photos.find((item) => item.state === "uploading" || (item.state === "inspecting" && !item.finished))
    ?? (queue.running ? queue.photos.find((item) => item.state === "queued") : undefined);
  const uploading = photo?.state === "uploading" || photo?.state === "queued";
  const progress = useQuery({
    queryKey: ["photo-progress", photo?.progressToken],
    queryFn: () => getPhotoProgress(photo!.progressToken!),
    enabled: Boolean(photo?.progressToken && !photo.finished),
    retry: false,
    refetchInterval: 1_000,
    refetchIntervalInBackground: true,
  });
  const preferredId = photo?.response?.inspection_id ?? undefined;
  const { data, isLoading, isError, error, refetch } = useLiveStatus(preferredId);
  const boards = useBoards({ refresh: true, cloud: true });
  const currentData = !uploading && (!preferredId || data?.inspection_id === preferredId) ? data ?? null : null;
  const busy = uploading || currentData?.status === "receiving" || currentData?.status === "inspecting";
  const fallback: LiveStatus = {
    machine_status: "OFFLINE", inspection_id: null, board_id: null, status: null,
    regions_received: 0, total_regions: 0, received_regions: [], sorted_tray: null,
    error: null, decision: null, stitched_status: null, last_decision: null,
    identification_method: "unknown",
  };
  const view = currentData ?? { ...fallback, machine_status: data?.machine_status ?? fallback.machine_status };
  const currentBoardId = uploading ? photo?.boardId : (photo?.response?.board_id ?? view.board_id);
  const boardName = boards.data?.boards.find((board) => board.board_id === currentBoardId)?.board_name;
  const queueResult = photo?.response?.result.result;
  const method = uploading ? (photo?.boardId ? "selected" : "automatic") :
    queueResult === "SKIPPED" ? "selected" : queueResult === "MATCH" ? "automatic" : view.identification_method;
  const waiting = Boolean(preferredId && !currentData);
  const steps = pipelineSteps(currentData, Boolean(uploading), method, photo ? progress.data : undefined);
  const completedStages = steps.filter((step) => step.state === "done").length;
  const completedPhotos = queue.photos.filter((item) => item.inspectionStatus === "done").length;

  return (
    <div className="space-y-6">
      <PageHeader
        icon={Activity}
        title="Live Monitoring"
        description="Current photo and latest backend inspection, refreshed approximately every 3 seconds."
        actions={
          <StatusPill tone={busy ? "busy" : "idle"} pulse={busy}>
            {data?.machine_status === "OFFLINE" ? "Backend offline" : busy ? "Inspection running" : data?.status === "error" ? "Needs attention" : "No active inspection"}
          </StatusPill>
        }
      />

      {
        <>
          {isError && !data && <ErrorState error={error} onRetry={() => refetch()} />}
          {isError && data && <p role="status" className="text-sm text-decision-review">Could not refresh activity. Showing the last successful update; retrying automatically.</p>}
          <div className="grid gap-3 sm:grid-cols-2 sm:gap-4 xl:grid-cols-5">
            <Metric label="Photos inspected" icon={Images}>
              <p className="text-lg font-semibold tabular-nums" aria-live="polite">{completedPhotos} / {queue.photos.length} completed</p>
              <p className="mt-1 text-xs text-muted-foreground">Photos in this browser&apos;s queue</p>
            </Metric>
            <Metric label="Inspection ID" icon={Fingerprint}>
              <p className="break-all font-mono text-lg font-semibold">{preferredId ?? progress.data?.inspection_id ?? (uploading ? "Not assigned yet" : view.inspection_id ?? "—")}</p>
            </Metric>

            <Metric label="Stage" icon={Activity}>
              {uploading ? (
                <StatusPill tone="busy" pulse>{progress.data?.phase === "preparing_image" ? "Preparing board image" : progress.data?.phase === "starting_inspection" ? "Starting inspection" : "Photo and identification"}</StatusPill>
              ) : waiting || isLoading ? (
                <span className="text-sm text-muted-foreground">Loading inspection…</span>
              ) : view.status ? (
                <StatusPill
                  tone={view.status === "error" ? "offline" : view.status === "done" ? "online" : "busy"}
                  pulse={busy}
                  className="text-sm"
                >
                  {STAGE_TEXT[view.status].label}
                </StatusPill>
              ) : (
                <span className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Clock3 className="size-4" /> Waiting
                </span>
              )}
            </Metric>

            <Metric label="PCB type" icon={Cpu}>
              <p className="break-words text-lg font-semibold">
                {boardName ?? (currentBoardId && boards.isLoading ? "Loading name…" : currentBoardId ? "Name unavailable" : uploading ? "Awaiting identification" : "Not available")}
              </p>
            </Metric>

            <Metric label="Backend connection" icon={Radio}>
              {data ? <MachineStatus status={view.machine_status} compact /> : <span className="text-sm text-muted-foreground">{isError ? "Unavailable" : "Checking…"}</span>}
            </Metric>
          </div>

          <Card className="relative">
            <div aria-hidden="true" className="bg-dots pointer-events-none absolute inset-0 opacity-50" />
            <CardHeader className="relative flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
              <div className="min-w-0">
                <CardTitle className="text-base">Inspection pipeline</CardTitle>
                <p className="mt-1 text-xs text-muted-foreground">Progress reported by the backend; physical machine activity may happen between updates.</p>
                {!uploading && (preferredId ?? view.inspection_id) && (
                  <p className="mt-1 font-mono text-xs break-all text-muted-foreground">
                    {preferredId ?? view.inspection_id}
                  </p>
                )}
              </div>
              {!uploading && (preferredId ?? view.inspection_id) && (
                <Link
                  href={`/results/${preferredId ?? view.inspection_id}`}
                  className="inline-flex shrink-0 items-center gap-1 text-sm font-medium text-primary hover:underline"
                >
                  View inspection <ArrowRight className="size-4" />
                </Link>
              )}
            </CardHeader>

            <CardContent className="relative space-y-6">
              <LivePipeline steps={steps} />
              <div className="flex flex-col gap-5 rounded-2xl border border-foreground/7 bg-muted/50 p-4 sm:flex-row sm:items-center">
                <ProgressRing key={photo?.key ?? view.inspection_id ?? "idle"} value={completedStages} total={steps.length} />
                <div className="min-w-0 flex-1" role="status">
                  <p className="text-xs text-muted-foreground">Stage completion · each stage counts equally; sorting remains pending until confirmed.</p>
                  {uploading ? (
                    <p className="mt-1 text-sm">{progress.data?.phase === "preparing_image" ? "Preparing the complete board image for comparison." : progress.data?.phase === "starting_inspection" ? "Starting the comparison." : photo?.boardId ? "Finding the board; the selected PCB type skips identification." : "Finding and identifying the board."}</p>
                  ) : waiting || (isLoading && !data) ? (
                    <p className="mt-1 text-sm text-muted-foreground">Waiting for the latest inspection status…</p>
                  ) : view.status ? (
                    <>
                      <p className="text-sm font-semibold">{STAGE_TEXT[view.status].label}</p>
                      <p className="mt-1 text-sm text-muted-foreground">
                        {view.status === "error" && view.error ? view.error : view.status === "done" ? (view.sorted_tray ? `Sorting recorded: ${view.sorted_tray} tray.` : "Decision ready. Sorting has not been recorded.") : STAGE_TEXT[view.status].description}
                      </p>
                    </>
                  ) : (
                    <p className="mt-1 text-sm text-muted-foreground">Waiting for an inspection to start.</p>
                  )}
                </div>
              </div>
            </CardContent>
          </Card>
        </>
      }
    </div>
  );
}

function pipelineSteps(data: LiveStatus | null, uploading: boolean, method: LiveStatus["identification_method"], progress?: PhotoProgress) {
  const status = data?.status;
  const received = data?.regions_received ?? progress?.regions_received ?? 0;
  const total = data?.total_regions ?? progress?.total_regions ?? 0;
  const completed = status === "done";
  const preparing = progress?.phase === "preparing_image" || progress?.phase === "preparing_regions";
  const starting = progress?.phase === "starting_inspection";
  const identified = Boolean(data?.inspection_id) || preparing || starting;
  return [
    { name: "Photo & identification", detail: method === "selected" ? "PCB type selected; automatic identification skipped" : method === "automatic" ? (identified ? "PCB type identified automatically" : "Finding and identifying the PCB type") : "Identification method unavailable", state: identified ? "done" : uploading ? "active" : "pending" },
    { name: "Prepare board image", detail: total && received >= total ? "Board image ready" : preparing ? "Straightening the complete board image" : "Waiting for the board image", state: status === "receiving" || (!data && preparing) ? "active" : (starting || (total > 0 && received >= total)) ? "done" : "pending" },
    { name: "Compare images", detail: status === "error" ? (data?.error || "Inspection failed") : starting && !data ? "Starting comparison with the golden board" : "Compare the board with the golden reference", state: status === "error" ? "error" : status === "inspecting" || (!data && starting) ? "active" : completed ? "done" : "pending" },
    { name: "Inspection result", detail: completed ? `Decision: ${data?.decision ?? "unavailable"}` : "Waiting for a decision", state: completed ? "done" : "pending" },
    { name: "Save annotated image", detail: data?.stitched_status === "uploaded" ? "Uploaded to cloud" : data?.stitched_status === "failed" ? "Upload failed; retry may be needed" : "Waiting for cloud image", state: data?.stitched_status === "uploaded" ? "done" : data?.stitched_status === "failed" ? "error" : completed ? "active" : "pending" },
    { name: "Sorting confirmation", detail: data?.sorted_tray ? `Recorded in ${data.sorted_tray} tray` : "Not yet recorded; photo inspections may not be sorted", state: data?.sorted_tray ? "done" : "pending" },
  ];
}

function LivePipeline({ steps }: { steps: ReturnType<typeof pipelineSteps> }) {
  return (
    <ol className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" aria-label="Inspection pipeline">
      {steps.map((step, index) => {
        const complete = step.state === "done";
        const active = step.state === "active";
        const failed = step.state === "error";
        return (
          <li key={step.name} className={cn(
            "min-w-0 rounded-xl border p-3 transition-colors",
            complete ? "border-decision-pass/25 bg-decision-pass/5" : active ? "border-primary/60 bg-primary/10 ring-1 ring-primary/20" : failed ? "border-decision-fail/40 bg-decision-fail/10" : "border-foreground/8 bg-muted/20"
          )} aria-current={active ? "step" : undefined}>
            <div className="flex items-center gap-2.5">
            <span className={cn(
              "flex size-9 shrink-0 items-center justify-center rounded-full border text-sm font-semibold",
              complete ? "border-decision-pass/50 bg-decision-pass/20 text-decision-pass" :
              active ? "border-primary bg-primary text-primary-foreground shadow-[0_0_24px_-4px] shadow-primary/60" :
              failed ? "border-decision-fail/50 bg-decision-fail/15 text-decision-fail" : "border-foreground/15 bg-card text-muted-foreground"
            )}>
              {complete ? <Check className="size-5" aria-hidden="true" /> : active ? <LoaderCircle className="size-5 motion-safe:animate-spin" aria-hidden="true" /> : failed ? <CircleAlert className="size-5" aria-hidden="true" /> : index + 1}
            </span>
            <div className="min-w-0">
                <p className={cn("text-sm font-semibold", active && "text-primary")}>{index + 1}. {step.name}</p>
                <span className={cn("text-[11px] font-semibold", complete ? "text-decision-pass" : active ? "text-primary" : failed ? "text-decision-fail" : "text-muted-foreground")}>
                  {complete ? "Completed" : active ? "In progress now" : failed ? "Needs attention" : "Upcoming"}
                </span>
            </div>
            </div>
            <p className="mt-2 text-xs leading-relaxed text-muted-foreground">{step.detail}</p>
          </li>
        );
      })}
    </ol>
  );
}
