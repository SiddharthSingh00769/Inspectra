"use client";

import Link from "next/link";
import {
  Activity,
  Check,
  CircleAlert,
  CircleCheck,
  Clock3,
  type LucideIcon,
} from "lucide-react";

import { useLiveStatus } from "@/hooks/use-inspection";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { MachineStatus } from "@/components/dashboard/MachineStatus";
import { Progress } from "@/components/ui/progress";
import { ErrorState, Loading, PageHeader } from "@/components/dashboard/QueryState";
import type { InspectionStatus } from "@/types/inspection";

const stageDetails: Record<
  InspectionStatus,
  { label: string; description: string; className: string; icon: LucideIcon }
> = {
  receiving: {
    label: "Scanning regions",
    description: "Camera region images are being received.",
    className: "border-blue-200 bg-blue-50 text-blue-800",
    icon: Activity,
  },
  inspecting: {
    label: "Processing",
    description: "The inspection is comparing images and evaluating results.",
    className: "border-violet-200 bg-violet-50 text-violet-800",
    icon: Activity,
  },
  done: {
    label: "Completed",
    description: "The inspection has finished.",
    className: "border-green-200 bg-green-50 text-green-800",
    icon: CircleCheck,
  },
  error: {
    label: "Error",
    description: "The inspection needs attention.",
    className: "border-red-200 bg-red-50 text-red-800",
    icon: CircleAlert,
  },
};

function MetricCard({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <Card>
      <CardContent className="min-w-0 p-4 sm:p-5">
        <p className="text-sm text-muted-foreground">{label}</p>
        <div className="mt-2 min-h-8">{children}</div>
      </CardContent>
    </Card>
  );
}

export default function LivePage() {
  const { data, isLoading, isError, error, refetch } = useLiveStatus();

  return (
    <div className="space-y-6">
      <PageHeader
        title="Live Monitoring"
        description="Latest inspection status and region progress. Refreshes every 2 seconds."
      />

      {isLoading ? (
        <Loading label="Loading live status..." />
      ) : isError ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : data ? (
        <>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4 sm:gap-4">
            <MetricCard label="Latest PCB">
              <p className="truncate text-lg font-bold sm:text-xl">
                {data.board_id ?? "—"}
              </p>
            </MetricCard>

            <MetricCard label="Inspection stage">
              {data.status ? (
                <StageIndicator status={data.status} />
              ) : (
                <div className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
                  <Clock3 className="size-4" />
                  Waiting
                </div>
              )}
            </MetricCard>

            <MetricCard label="Last completed decision">
              {data.last_decision ? (
                <DecisionBadge decision={data.last_decision} />
              ) : (
                <span className="text-sm text-muted-foreground">
                  No completed decision
                </span>
              )}
            </MetricCard>

            <MetricCard label="Machine">
              <MachineStatus status={data.machine_status} compact />
            </MetricCard>
          </div>

          <Card>
            <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
              <div className="min-w-0">
                <CardTitle>Latest inspection progress</CardTitle>
                {data.inspection_id && (
                  <p className="mt-1 break-all text-sm text-muted-foreground">
                    {data.inspection_id}
                    {data.board_id ? ` · ${data.board_id}` : ""}
                  </p>
                )}
              </div>
              {data.inspection_id && (
                <Link
                  href={`/results/${data.inspection_id}`}
                  className="shrink-0 text-sm font-medium text-blue-600 hover:underline"
                >
                  View inspection
                </Link>
              )}
            </CardHeader>

            <CardContent className="space-y-5">
              {data.inspection_id === null ? (
                <div className="rounded-lg border border-dashed p-6 text-center">
                  <p className="font-medium">
                    {data.machine_status === "ONLINE"
                      ? "No inspections yet"
                      : "Backend is offline"}
                  </p>
                  <p className="mt-1 text-sm text-muted-foreground">
                    {data.machine_status === "ONLINE"
                      ? "Inspection progress will appear here when the first run starts."
                      : "Reconnect the backend to resume live monitoring."}
                  </p>
                </div>
              ) : (
                <InspectionProgress
                  status={data.status}
                  regionsReceived={data.regions_received}
                  totalRegions={data.total_regions}
                />
              )}
            </CardContent>
          </Card>
        </>
      ) : null}
    </div>
  );
}

function StageIndicator({ status }: { status: InspectionStatus }) {
  const stage = stageDetails[status];
  const Icon = stage.icon;
  const isActive = status === "receiving" || status === "inspecting";

  return (
    <div
      className={`inline-flex max-w-full items-center gap-2 rounded-md border px-2.5 py-1.5 text-sm font-semibold ${stage.className}`}
      aria-live="polite"
    >
      <Icon className={`size-4 shrink-0 ${isActive ? "animate-pulse" : ""}`} />
      <span className="truncate">{stage.label}</span>
    </div>
  );
}

function InspectionProgress({
  status,
  regionsReceived,
  totalRegions,
}: {
  status: InspectionStatus | null;
  regionsReceived: number;
  totalRegions: number;
}) {
  const total = Math.max(0, totalRegions);
  const received = Math.min(total, Math.max(0, regionsReceived));
  const percent = total > 0 ? Math.round((received / total) * 100) : 0;
  const regionNumbers = Array.from({ length: total }, (_, index) => index + 1);
  const stage = status ? stageDetails[status] : null;

  return (
    <>
      {stage && (
        <div className={`rounded-lg border p-3 sm:p-4 ${stage.className}`}>
          <div className="flex items-start gap-3">
            <stage.icon className="mt-0.5 size-4 shrink-0" />
            <div>
              <p className="text-sm font-semibold">{stage.label}</p>
              <p className="mt-0.5 text-sm opacity-90">{stage.description}</p>
            </div>
          </div>
        </div>
      )}

      <div className="space-y-2" aria-live="polite">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <p className="text-sm font-medium">Camera regions received</p>
          <p className="text-sm tabular-nums text-muted-foreground">
            {received} / {total} ({percent}%)
          </p>
        </div>
        <Progress
          value={percent}
          aria-label={`Camera regions received: ${received} of ${total}`}
        />
      </div>

      {total === 0 ? (
        <p className="text-sm text-muted-foreground">
          No region progress is available for this inspection.
        </p>
      ) : (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 sm:gap-3 lg:grid-cols-4 xl:grid-cols-6">
          {regionNumbers.map((region) => {
            const isReceived = region <= received;
            const isScanning =
              status === "receiving" && region === received + 1;

            return (
              <div
                key={region}
                className={`min-w-0 rounded-lg border p-3 sm:p-4 ${
                  isReceived
                    ? "border-green-200 bg-green-50 text-green-900"
                    : isScanning
                      ? "border-blue-200 bg-blue-50 text-blue-900"
                      : "bg-muted/30 text-muted-foreground"
                }`}
              >
                <div className="flex items-center gap-2">
                  {isReceived ? (
                    <Check className="size-4 shrink-0" aria-hidden="true" />
                  ) : isScanning ? (
                    <Activity
                      className="size-4 shrink-0 animate-pulse"
                      aria-hidden="true"
                    />
                  ) : (
                    <span
                      className="size-4 shrink-0 rounded-full border"
                      aria-hidden="true"
                    />
                  )}
                  <p className="truncate text-sm font-semibold">
                    Region {region}
                  </p>
                </div>
                <p className="mt-2 pl-6 text-xs">
                  {isReceived
                    ? "Received"
                    : isScanning
                      ? "Scanning"
                      : "Pending"}
                </p>
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}
