"use client";

import { useState } from "react";
import { CheckCircle2, FileSpreadsheet, Loader2, RotateCcw, XCircle } from "lucide-react";

import { ApiError, retryMachineLogs } from "@/lib/api";
import { formatDate } from "@/components/dashboard/QueryState";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { InspectionDetail } from "@/types/inspection";

function message(error: unknown): string {
  return error instanceof ApiError || error instanceof Error ? error.message : String(error);
}

/**
 * The upload of the inspection's node logs and stitched input image to
 * S3, which the backend does by itself as soon as the inspection
 * completes: uploading, then uploaded with its time. A failed upload can
 * be retried (both are retried together).
 */
export function SortingCard({
  inspection,
  onChange,
}: {
  inspection: InspectionDetail;
  onChange: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (inspection.status !== "done" || !inspection.decision) return null;

  const logs = inspection.machine_logs ?? null;
  const stitched = inspection.stitched_image ?? null;
  const uploaded = logs?.status === "uploaded" && stitched?.status !== "failed";

  async function retry() {
    setBusy(true);
    setError(null);
    try {
      await retryMachineLogs(inspection.inspection_id);
    } catch (caught) {
      setError(message(caught));
    } finally {
      setBusy(false);
      onChange();
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <FileSpreadsheet className="size-4" /> Machine logs
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {!logs ? (
          <p className="flex items-center gap-2 text-muted-foreground">
            <Loader2 className="size-4 animate-spin" /> Uploading to S3…
          </p>
        ) : uploaded ? (
          <p className="flex items-center gap-2">
            <CheckCircle2 className="size-4 text-decision-pass" />
            <span className="font-semibold text-decision-pass">Uploaded to S3</span>
            <span className="text-muted-foreground">· {formatDate(logs.attempted_at)}</span>
          </p>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="flex items-center gap-2">
              <XCircle className="size-4 text-decision-fail" />
              <span className="font-semibold text-decision-fail">
                {logs.status === "incomplete"
                  ? "Uploaded with missing events"
                  : logs.status === "failed"
                    ? "Upload to S3 failed"
                    : "Stitched image upload to S3 failed"}
              </span>
              <span className="text-muted-foreground">· {formatDate(logs.attempted_at)}</span>
            </p>
            <Button variant="outline" size="sm" disabled={busy} onClick={retry}>
              <RotateCcw className="size-3.5" /> Retry upload
            </Button>
          </div>
        )}

        {error && <p className="text-xs text-decision-fail wrap-break-word">{error}</p>}
      </CardContent>
    </Card>
  );
}
