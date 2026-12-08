"use client";

import { useState } from "react";
import { FileSpreadsheet, RotateCcw, Split } from "lucide-react";

import { ApiError, recordSorting, retryMachineLogs } from "@/lib/api";
import { formatDate } from "@/components/dashboard/QueryState";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { InspectionDetail, MachineLogs, MachineNode } from "@/types/inspection";

const NODES: MachineNode[] = ["input", "camera", "conveyor", "tray"];

const LOG_STATUS: Record<MachineLogs["status"], { label: string; className: string }> = {
  uploaded: { label: "Uploaded to S3", className: "text-decision-pass" },
  incomplete: { label: "Uploaded, events missing", className: "text-decision-review" },
  failed: { label: "Upload failed", className: "text-decision-fail" },
};

function message(error: unknown): string {
  return error instanceof ApiError || error instanceof Error ? error.message : String(error);
}

/**
 * Shows the node CSV logs the backend uploads by itself when an
 * inspection completes, with a retry when that upload did not succeed.
 * Recording the tray is optional (the machine or simulator normally does
 * it); it adds the sort to the same logs.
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

  // The backend's rule: REVIEW boards go to the FAIL tray.
  const tray = inspection.decision === "PASS" ? "PASS" : "FAIL";
  const logs = inspection.machine_logs ?? null;

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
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
          <Split className="size-4" /> Sorting and machine logs
        </CardTitle>
        <p className="text-xs text-muted-foreground">
          The logs record the backend&apos;s workflow steps per node, not sensor or
          motor signals.
        </p>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        {!inspection.sorted_tray ? (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-muted-foreground">
              Routed to the{" "}
              <span className="font-semibold text-foreground">{tray}</span> tray
              {inspection.decision === "REVIEW" && " (REVIEW boards go to FAIL)"}.
              Optional: confirm once the board is physically in it.
            </p>
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => run(() => recordSorting(inspection.inspection_id, tray))}
            >
              Confirm {tray} tray
            </Button>
          </div>
        ) : (
          <p className="text-muted-foreground">
            Sorted into the{" "}
            <span className="font-semibold text-foreground">{inspection.sorted_tray}</span> tray
            {inspection.sorted_at && ` · ${formatDate(inspection.sorted_at)}`}.
          </p>
        )}

        {!logs ? (
          <p className="text-muted-foreground">
            {inspection.machine_logs === null
              ? "Uploading the machine logs…"
              : "No machine logs for this inspection."}
          </p>
        ) : (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="flex items-center gap-2">
                <FileSpreadsheet className="size-4 text-muted-foreground" />
                <span className={`font-semibold ${LOG_STATUS[logs.status].className}`}>
                  {LOG_STATUS[logs.status].label}
                </span>
                <span className="text-muted-foreground">
                  {logs.total_files} / 4 files · {formatDate(logs.attempted_at)}
                </span>
              </p>
              {logs.status !== "uploaded" && (
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => run(() => retryMachineLogs(inspection.inspection_id))}
                >
                  <RotateCcw className="size-3.5" /> Retry upload
                </Button>
              )}
            </div>

            <ul className="grid gap-2 sm:grid-cols-4">
              {NODES.map((node) => {
                const file = logs.uploaded_files[node];
                const failed = logs.failed_files[node];
                return (
                  <li key={node} className="rounded-lg border border-white/7 bg-black/20 px-3 py-2">
                    <p className="font-mono text-xs">{node}_log.csv</p>
                    <p className="text-xs text-muted-foreground">
                      {logs.event_counts[node] ?? 0} events ·{" "}
                      {file ? "in S3" : failed ? "failed" : "not uploaded"}
                    </p>
                  </li>
                );
              })}
            </ul>

            {logs.missing_events.length > 0 && (
              <p className="text-xs text-decision-review">
                Expected events missing: {logs.missing_events.join(", ")}
              </p>
            )}
            {logs.error && <p className="text-xs text-decision-fail break-words">{logs.error}</p>}
          </div>
        )}

        {error && <p className="text-xs text-decision-fail break-words">{error}</p>}
      </CardContent>
    </Card>
  );
}
