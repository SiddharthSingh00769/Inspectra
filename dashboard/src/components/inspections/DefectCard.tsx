import type { Defect } from "@/types/inspection";
import { formatLabel } from "@/components/dashboard/QueryState";

export function DefectCard({ defect }: { defect: Defect }) {
  return (
    <div className="rounded-lg border p-4">
      <div className="flex justify-between gap-3">
        <p className="font-medium capitalize">{formatLabel(defect.class)}</p>
        <span className="text-sm text-muted-foreground">
          {(defect.confidence * 100).toFixed(1)}%
        </span>
      </div>

      <p className="mt-2 text-sm text-muted-foreground">
        Region {defect.region_no} · Source: {defect.source}
      </p>

      <p className="mt-1 text-xs break-words text-muted-foreground">
        Bounding box: {defect.bbox.join(", ")}
      </p>
    </div>
  );
}
