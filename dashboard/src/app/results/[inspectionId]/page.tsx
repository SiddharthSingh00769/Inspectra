"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import {
  ArrowLeft,
  Bug,
  CalendarClock,
  Cpu,
  Images,
  ScanSearch,
  Split,
  TriangleAlert,
  type LucideIcon,
} from "lucide-react";
import { cn } from "cn";

import { useInspection } from "@/hooks/use-inspection";
import { BoardComparison } from "@/components/inspections/BoardComparison";
import { ApiError } from "@/lib/api";
import { SHOW_REVIEW, visibleDecision } from "@/lib/decisions";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { PipelineSteps } from "@/components/dashboard/PipelineSteps";
import {
  EmptyState,
  ErrorState,
  formatDate,
} from "@/components/dashboard/QueryState";
import { DefectTable } from "@/components/inspections/DefectTable";
import { RegionViewer } from "@/components/inspections/RegionViewer";
import { SortingCard } from "@/components/inspections/SortingCard";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { Decision, Timings } from "@/types/inspection";

const HERO_GLOW: Record<Decision, string> = {
  PASS: "from-decision-pass/20",
  FAIL: "from-decision-fail/20",
  REVIEW: "from-decision-review/20",
};

function BackLink() {
  return (
    <Link
      href="/history"
      className="inline-flex items-center gap-1.5 text-sm text-muted-foreground transition-colors hover:text-primary"
    >
      <ArrowLeft className="size-4" /> Back to history
    </Link>
  );
}

function Stat({
  icon: Icon,
  label,
  value,
}: {
  icon: LucideIcon;
  label: string;
  value: React.ReactNode;
}) {
  return (
    <div className="flex min-w-0 items-center gap-2 rounded-xl bg-muted/60 px-3 py-2.5 sm:gap-3">
      <div className="hidden size-8 shrink-0 items-center justify-center rounded-lg bg-foreground/5 sm:flex">
        <Icon className="size-4 text-muted-foreground" />
      </div>
      <div className="min-w-0">
        <p className="text-xs text-muted-foreground">{label}</p>
        <p className="text-base font-semibold break-words">{value}</p>
      </div>
    </div>
  );
}

const TIMING_PARTS: { key: keyof Timings; label: string; color: string }[] = [
  { key: "upload_ms", label: "Upload", color: "var(--color-chart-3)" },
  { key: "cv_inspection_ms", label: "CV inspection", color: "var(--color-primary)" },
  { key: "ai_inspection_ms", label: "AI inspection", color: "var(--color-chart-2)" },
];

/** One bar split into the stages, with the total on the right. */
function TimingBar({ timings }: { timings: Timings }) {
  const parts = TIMING_PARTS.filter((part) => (timings[part.key] ?? 0) > 0);
  const sum = parts.reduce((total, part) => total + (timings[part.key] ?? 0), 0);
  const total = timings.total_inspection_ms ?? sum;

  if (parts.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        Timings are available once the inspection is done.
      </p>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex items-baseline justify-between">
        <p className="text-sm text-muted-foreground">Total inspection</p>
        <p className="text-2xl font-semibold tabular-nums">
          {total} <span className="text-sm font-normal text-muted-foreground">ms</span>
        </p>
      </div>
      <div className="flex h-3 overflow-hidden rounded-full bg-foreground/6">
        {parts.map((part) => (
          <div
            key={part.key}
            title={`${part.label}: ${timings[part.key]} ms`}
            className="h-full transition-all duration-700 first:rounded-l-full last:rounded-r-full hover:brightness-125"
            style={{
              width: `${((timings[part.key] ?? 0) / sum) * 100}%`,
              background: part.color,
            }}
          />
        ))}
      </div>
      <ul className="grid gap-2 sm:grid-cols-3">
        {parts.map((part) => (
          <li key={part.key} className="flex items-center gap-2 text-xs">
            <span className="size-2.5 rounded-sm" style={{ background: part.color }} />
            <span className="text-muted-foreground">{part.label}</span>
            <span className="ml-auto font-medium tabular-nums">{timings[part.key]} ms</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function InspectionDetailPage() {
  const params = useParams<{ inspectionId: string }>();
  const { data, isLoading, isError, error, refetch } = useInspection(
    params.inspectionId,
    { refreshAlways: true }
  );

  if (isLoading) return <p role="status" className="text-sm text-muted-foreground">Loading inspection details…</p>;

  if (!data && isError && error instanceof ApiError && error.status === 404) {
    return (
      <div className="space-y-4">
        <BackLink />
        <EmptyState icon={ScanSearch} title="Inspection not found" description="It may have been removed, or the backend was restarted." />
      </div>
    );
  }

  if (!data) {
    return (
      <div className="space-y-4">
        <ErrorState error={error} onRetry={() => refetch()} />
        <BackLink />
      </div>
    );
  }

  const cvCount = (data.cv_candidates ?? []).length;
  const decision = visibleDecision(data.decision);
  const unconfirmed = data.failure_stage === "identification";
  const annotatedImage = data.stitched_image?.image_url ?? data.annotated_preview_url ?? data.annotated_image_urls?.[0];

  return (
    <div className="space-y-6">
      <BackLink />

      {isError && <p role="status" className="text-sm text-decision-review">Could not refresh this inspection. Showing the last successful update; retrying automatically.</p>}

      <Card className="relative">
        <div
          aria-hidden="true"
          className={cn(
            "pointer-events-none absolute inset-0 bg-gradient-to-br via-transparent to-transparent",
            decision ? HERO_GLOW[decision] : "from-primary/15"
          )}
        />
        <CardContent className="relative space-y-6 py-2">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
                Inspection
              </p>
              <h1 className="mt-1 font-mono text-2xl font-semibold break-all sm:text-3xl">
                {data.inspection_id}
              </h1>
              <p className="mt-1 text-sm text-muted-foreground">
                {unconfirmed && data.board_id !== "UNIDENTIFIED" ? "Selected PCB" : "PCB"}{" "}
                <span className="font-medium text-foreground">{data.board_id}</span>
                {" · "}
                {formatDate(data.created_at)}
              </p>
            </div>
            <DecisionBadge decision={data.decision} status={data.status} size="lg" />
          </div>

          {data.decision === "FAIL" && data.failure_reason && (
            <div className="rounded-xl border border-decision-fail/30 bg-decision-fail/10 p-4 text-sm">
              <p className="flex items-center gap-2 font-semibold text-decision-fail">
                <TriangleAlert className="size-4" />
                {unconfirmed ? "PCB identification failed" : "Defect check failed"}
              </p>
              <p className="mt-1">{data.failure_reason}</p>
            </div>
          )}

          <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-4">
            <Stat icon={Images} label={data.comparison_mode === "whole_board" ? "Board image" : "Regions"} value={data.comparison_mode === "whole_board" ? (data.regions_received ? "Received" : "Waiting") : `${data.regions_received} / ${data.total_regions}`} />
            <Stat icon={Bug} label="AI detections" value={unconfirmed ? "Skipped" : data.defects.length} />
            <Stat icon={ScanSearch} label="CV differences" value={unconfirmed ? "Skipped" : cvCount} />
            <Stat icon={Split} label="Sorted tray" value={data.sorted_tray ?? "—"} />
          </div>
          <details>
            <summary className="cursor-pointer text-sm font-medium text-muted-foreground hover:text-foreground">Model, status and timestamps</summary>
            <div className="mt-3 grid gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
            <Stat icon={Cpu} label="Model" value={data.model_version ?? "—"} />
            <Stat icon={CalendarClock} label="Completed" value={data.completed_at ? formatDate(data.completed_at) : "—"} />
            <Stat icon={CalendarClock} label="Sorted at" value={data.sorted_at ? formatDate(data.sorted_at) : "—"} />
            <Stat icon={Cpu} label="Status" value={<span className="capitalize">{data.status}</span>} />
            </div>
          </details>

          <PipelineSteps status={data.status} sorted={Boolean(data.sorted_tray)} compact />
        </CardContent>
      </Card>

      {data.status === "error" && data.error && (
        <ErrorState error={new Error(`Inspection failed: ${data.error}`)} />
      )}

      <SortingCard inspection={data} onChange={() => refetch()} />

      {SHOW_REVIEW && data.decision === "REVIEW" && (data.review_reasons ?? []).length > 0 && (
        <div className="rounded-2xl border border-decision-review/30 bg-decision-review/10 p-4">
          <p className="flex items-center gap-2 text-sm font-semibold text-decision-review">
            <TriangleAlert className="size-4" /> Why this board needs review
          </p>
          <ul className="mt-2 list-disc space-y-1 pl-6 text-sm">
            {data.review_reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </div>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="text-xl">{data.comparison_mode === "whole_board" ? "Inspected board" : "Scanned regions"}</CardTitle>
          <p className="text-xs text-muted-foreground">
            {unconfirmed ? "The PCB type could not be confirmed. CV comparison and AI detection were skipped." :
              data.comparison_mode === "whole_board" ? "The saved photo shows AI detections in red and OpenCV differences in yellow." : "AI defects are drawn in their class colour, OpenCV differences in yellow."}
          </p>
        </CardHeader>
        <CardContent>
          {data.comparison_mode === "whole_board" ? (
            annotatedImage ? (
              <div className="space-y-3">
                {data.stitched_image?.status !== "uploaded" && <p role="status" className="text-xs text-muted-foreground">{data.stitched_image?.status === "failed" ? "Showing the local image; cloud upload failed and may be retried." : "Annotation complete. Saving the image to the cloud…"}</p>}
                <BoardComparison key={data.inspection_id} inspection={data} imageUrl={annotatedImage}/>
              </div>
            ) : <p className="text-sm text-muted-foreground">The annotated board image will appear as soon as it is ready.</p>
          ) : <RegionViewer
            regions={data.regions}
            totalRegions={data.total_regions}
            defects={data.defects}
            cvCandidates={data.cv_candidates ?? []}
          />}
        </CardContent>
      </Card>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle className="text-xl">AI detections</CardTitle>
          </CardHeader>
          <CardContent>
            {unconfirmed ? <p className="text-sm text-muted-foreground">Skipped because PCB identification failed.</p> :
              <DefectTable defects={data.defects} />}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-xl">Timings</CardTitle>
          </CardHeader>
          <CardContent>
            <TimingBar timings={data.timings} />
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
