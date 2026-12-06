"use client";

import Link from "next/link";
import { useParams } from "next/navigation";

import { useInspection } from "@/hooks/use-inspection";
import { ApiError } from "@/lib/api";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import {
  ErrorState,
  Loading,
  formatDate,
  formatLabel,
} from "@/components/dashboard/QueryState";
import { DefectTable } from "@/components/inspections/DefectTable";
import { RegionViewer } from "@/components/inspections/RegionViewer";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

const TIMING_LABELS: Record<string, string> = {
  upload_ms: "Upload",
  cv_inspection_ms: "CV inspection",
  ai_inspection_ms: "AI inspection",
  total_inspection_ms: "Total inspection",
};

function BackLink() {
  return (
    <Link href="/results" className="text-sm text-blue-600 hover:underline">
      ← Back to results
    </Link>
  );
}

function Field({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <p className="text-sm text-muted-foreground">{label}</p>
      <p className="truncate font-semibold">{value}</p>
    </div>
  );
}

export default function InspectionDetailPage() {
  const params = useParams<{ inspectionId: string }>();
  const { data, isLoading, isError, error, refetch } = useInspection(
    params.inspectionId
  );

  if (isLoading) return <Loading label="Loading inspection details..." />;

  if (isError && error instanceof ApiError && error.status === 404) {
    return (
      <div className="space-y-4">
        <p>Inspection not found.</p>
        <BackLink />
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="space-y-4">
        <ErrorState error={error} onRetry={() => refetch()} />
        <BackLink />
      </div>
    );
  }

  const timings = Object.entries(data.timings);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <BackLink />
          <h1 className="mt-2 text-xl font-bold break-all sm:text-2xl">
            Inspection {data.inspection_id}
          </h1>
          <p className="text-sm text-muted-foreground">PCB: {data.board_id}</p>
        </div>

        <DecisionBadge decision={data.decision} status={data.status} />
      </div>

      {data.status === "error" && data.error && (
        <ErrorState error={new Error(`Inspection failed: ${data.error}`)} />
      )}

      {data.decision === "REVIEW" && (data.review_reasons ?? []).length > 0 && (
        <Card className="border-l-4 border-l-decision-review bg-decision-review/5">
          <CardHeader>
            <CardTitle className="text-decision-review">
              Why this board needs review
            </CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="list-disc space-y-1 pl-5 text-sm">
              {data.review_reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Inspection Summary</CardTitle>
        </CardHeader>
        <CardContent className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          <Field label="Status" value={<span className="capitalize">{data.status}</span>} />
          <Field
            label="Regions received"
            value={`${data.regions_received}/${data.total_regions}`}
          />
          <Field label="Defects detected" value={data.defects.length} />
          <Field
            label="CV differences"
            value={(data.cv_candidates ?? []).length}
          />
          <Field label="Model version" value={data.model_version ?? "—"} />
          <Field label="Created" value={formatDate(data.created_at)} />
          <Field
            label="Completed"
            value={data.completed_at ? formatDate(data.completed_at) : "—"}
          />
          <Field label="Sorted tray" value={data.sorted_tray ?? "—"} />
          <Field
            label="Sorted at"
            value={data.sorted_at ? formatDate(data.sorted_at) : "—"}
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Scanned Regions</CardTitle>
        </CardHeader>
        <CardContent>
          <RegionViewer
            regions={data.regions}
            totalRegions={data.total_regions}
            defects={data.defects}
            cvCandidates={data.cv_candidates ?? []}
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Detected Defects</CardTitle>
        </CardHeader>
        <CardContent>
          <DefectTable defects={data.defects} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Inspection Timings</CardTitle>
        </CardHeader>
        <CardContent>
          {timings.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              Timings are available once the inspection is done.
            </p>
          ) : (
            <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
              {timings.map(([key, value]) => (
                <div key={key}>
                  <p className="text-sm text-muted-foreground capitalize">
                    {TIMING_LABELS[key] ?? formatLabel(key)}
                  </p>
                  <p className="mt-1 text-lg font-semibold sm:text-xl">
                    {value} ms
                  </p>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
