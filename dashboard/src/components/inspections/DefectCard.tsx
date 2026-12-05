import type { Defect } from "@/types/inspection";
import { formatLabel } from "@/components/dashboard/QueryState";

/** "x 2.58–3.87, y 5.16–6.45 mm" for a board box in mm. */
export function formatBoardPosition(bbox: Defect["bbox_mm"]): string | null {
  if (!bbox) return null;
  const [x1, y1, x2, y2] = bbox.map((value) => value.toFixed(2));
  return `x ${x1}–${x2}, y ${y1}–${y2} mm`;
}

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

      {defect.bbox_mm && (
        <p className="mt-1 text-xs break-words text-muted-foreground">
          On board: {formatBoardPosition(defect.bbox_mm)}
        </p>
      )}

      <p className="mt-1 text-xs break-words text-muted-foreground">
        Bounding box (px): {defect.bbox.join(", ")}
      </p>
    </div>
  );
}
