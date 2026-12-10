"use client";

import Link from "next/link";
import { Activity, ArrowRight, Check, Clock3, Cpu, Radio } from "lucide-react";
import { cn } from "cn";

import { useLiveStatus } from "@/hooks/use-inspection";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { MachineStatus } from "@/components/dashboard/MachineStatus";
import { PipelineSteps } from "@/components/dashboard/PipelineSteps";
import { StatusPill } from "@/components/dashboard/StatusPill";
import { CountUp } from "@/components/dashboard/Motion";
import { Skeleton } from "@/components/ui/skeleton";
import {
  EmptyState,
  ErrorState,
  PageHeader,
} from "@/components/dashboard/QueryState";
import type { InspectionStatus } from "@/types/inspection";

const STAGE_TEXT: Record<InspectionStatus, { label: string; description: string }> = {
  receiving: {
    label: "Scanning regions",
    description: "Waiting for region images to arrive from the inspection system.",
  },
  inspecting: {
    label: "Processing",
    description: "The received images are being compared with the golden reference.",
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
          {value}/{total} regions
        </span>
      </div>
    </div>
  );
}

export default function LivePage() {
  const { data, isLoading, isError, error, refetch } = useLiveStatus();
  const busy = data?.status === "receiving" || data?.status === "inspecting";

  return (
    <div className="space-y-6">
      <PageHeader
        icon={Activity}
        title="Live Monitoring"
        description="Latest inspection activity, refreshed every 3 seconds."
        actions={
          <StatusPill tone={busy ? "busy" : "idle"} pulse={busy}>
            {data?.machine_status === "OFFLINE" ? "Backend offline" : busy ? "Inspection running" : data?.status === "error" ? "Needs attention" : "No active inspection"}
          </StatusPill>
        }
      />

      {isLoading ? (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {Array.from({ length: 4 }, (_, i) => (
            <Skeleton key={i} className="h-28 rounded-2xl" />
          ))}
        </div>
      ) : isError && !data ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : data ? (
        <>
          {isError && <p role="status" className="text-sm text-decision-review">Could not refresh activity. Showing the last successful update; retrying automatically.</p>}
          <div className="grid gap-3 sm:grid-cols-2 sm:gap-4 xl:grid-cols-4">
            <Metric label="Latest PCB" icon={Cpu}>
              <p className="truncate font-mono text-xl font-semibold">{data.board_id ?? "—"}</p>
            </Metric>

            <Metric label="Stage" icon={Activity}>
              {data.status ? (
                <StatusPill
                  tone={data.status === "error" ? "offline" : data.status === "done" ? "online" : "busy"}
                  pulse={busy}
                  className="text-sm"
                >
                  {STAGE_TEXT[data.status].label}
                </StatusPill>
              ) : (
                <span className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Clock3 className="size-4" /> Waiting
                </span>
              )}
            </Metric>

            <Metric label="Last decision" icon={Check}>
              {data.last_decision ? (
                <DecisionBadge decision={data.last_decision} size="lg" />
              ) : (
                <span className="text-sm text-muted-foreground">No completed decision</span>
              )}
            </Metric>

            <Metric label="Backend connection" icon={Radio}>
              <MachineStatus status={data.machine_status} compact />
            </Metric>
          </div>

          <Card className="relative">
            <div aria-hidden="true" className="bg-dots pointer-events-none absolute inset-0 opacity-50" />
            <CardHeader className="relative flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
              <div className="min-w-0">
                <CardTitle className="text-base">Inspection pipeline</CardTitle>
                <p className="mt-1 text-xs text-muted-foreground">Progress reported by the backend; physical machine activity may happen between updates.</p>
                {data.inspection_id && (
                  <p className="mt-1 font-mono text-xs break-all text-muted-foreground">
                    {data.inspection_id}
                    {data.board_id ? ` · ${data.board_id}` : ""}
                  </p>
                )}
              </div>
              {data.inspection_id && (
                <Link
                  href={`/results/${data.inspection_id}`}
                  className="inline-flex shrink-0 items-center gap-1 text-sm font-medium text-primary hover:underline"
                >
                  View inspection <ArrowRight className="size-4" />
                </Link>
              )}
            </CardHeader>

            <CardContent className="relative space-y-6">
              {data.inspection_id === null ? (
                <EmptyState
                  icon={data.machine_status === "ONLINE" ? Clock3 : Radio}
                  title={data.machine_status === "ONLINE" ? "No inspections yet" : "Backend is offline"}
                  description={
                    data.machine_status === "ONLINE"
                      ? "Progress will appear here when the first board arrives."
                      : "Reconnect the backend to resume live monitoring."
                  }
                />
              ) : (
                <>
                  <PipelineSteps status={data.status} sorted={Boolean(data.sorted_tray)} />

                  <div className="flex flex-col gap-5 rounded-2xl border border-foreground/7 bg-muted/50 p-4 sm:flex-row sm:items-center">
                    <ProgressRing value={Math.min(data.regions_received, data.total_regions)} total={data.total_regions} />
                    <div className="min-w-0 flex-1">
                      {data.status && (
                        <>
                          <p className="text-sm font-semibold">{STAGE_TEXT[data.status].label}</p>
                          <p className="mt-1 text-sm text-muted-foreground">
                            {data.status === "error" && data.error ? data.error : data.status === "done" ? (data.sorted_tray ? `Sorting recorded: ${data.sorted_tray} tray.` : "Decision ready. Sorting has not been recorded.") : STAGE_TEXT[data.status].description}
                          </p>
                        </>
                      )}
                    </div>
                  </div>

                  <RegionGrid
                    status={data.status}
                    received={data.regions_received}
                    receivedRegions={data.received_regions}
                    total={data.total_regions}
                  />
                </>
              )}
            </CardContent>
          </Card>
        </>
      ) : null}
    </div>
  );
}

function RegionGrid({
  status,
  received,
  receivedRegions,
  total,
}: {
  status: InspectionStatus | null;
  received: number;
  receivedRegions: number[];
  total: number;
}) {
  if (total <= 0) {
    return (
      <p className="text-sm text-muted-foreground">
        No region progress is available for this inspection.
      </p>
    );
  }

  return (
    <div>
      <p className="mb-3 text-xs font-medium tracking-wide text-muted-foreground uppercase">
        Region images · {received} of {total} received
      </p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 sm:gap-3 lg:grid-cols-4 xl:grid-cols-6">
        {Array.from({ length: total }, (_, index) => index + 1).map((region) => {
          const isReceived = receivedRegions.includes(region);

          return (
            <div
              key={region}
              className={cn(
                "relative min-w-0 overflow-hidden rounded-xl border p-3 transition-all duration-500 sm:p-4",
                isReceived && "border-decision-pass/30 bg-decision-pass/10",
                !isReceived && "border-foreground/7 bg-foreground/2 text-muted-foreground"
              )}
            >
              <div className="relative flex items-center gap-2">
                {isReceived ? (
                  <Check className="size-4 shrink-0 text-decision-pass" aria-hidden="true" />
                ) : (
                  <span className="size-4 shrink-0 rounded-full border border-foreground/20" aria-hidden="true" />
                )}
                <p className="truncate text-sm font-semibold">Region {region}</p>
              </div>
              <p className="relative mt-2 pl-6 text-xs text-muted-foreground">
                {isReceived ? "Received" : status === "error" ? "Not received" : "Pending"}
              </p>
            </div>
          );
        })}
      </div>
    </div>
  );
}
