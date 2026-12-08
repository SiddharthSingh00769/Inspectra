import type { Defect } from "@/types/inspection";
import { formatLabel } from "@/components/dashboard/QueryState";
import { DEFECT_COLORS } from "@/lib/stats";

/** "x 2.58–3.87, y 5.16–6.45 mm" for a board box in mm. */
export function formatBoardPosition(bbox: Defect["bbox_mm"]): string | null {
  if (!bbox) return null;
  const [x1, y1, x2, y2] = bbox.map((value) => value.toFixed(2));
  return `x ${x1}–${x2}, y ${y1}–${y2} mm`;
}

/** The defect class with its colour dot. */
export function DefectClassLabel({ defect }: { defect: Defect }) {
  return (
    <span className="flex items-center gap-2 font-medium capitalize">
      <span
        className="size-2.5 shrink-0 rounded-full ring-2 ring-foreground/10"
        style={{ background: DEFECT_COLORS[defect.class] }}
      />
      {formatLabel(defect.class)}
    </span>
  );
}

/** Confidence as a number and a thin bar. */
export function ConfidenceBar({ value }: { value: number }) {
  const pct = Math.round(value * 1000) / 10;

  return (
    <span className="flex items-center gap-2">
      <span className="h-1.5 w-16 overflow-hidden rounded-full bg-foreground/8">
        <span
          className="block h-full rounded-full bg-gradient-to-r from-primary to-chart-2"
          style={{ width: `${Math.min(100, pct)}%` }}
        />
      </span>
      <span className="text-xs tabular-nums">{pct.toFixed(1)}%</span>
    </span>
  );
}

export function DefectCard({ defect }: { defect: Defect }) {
  return (
    <div className="rounded-xl border border-foreground/7 bg-foreground/2 p-4">
      <div className="flex items-center justify-between gap-3">
        <DefectClassLabel defect={defect} />
        <ConfidenceBar value={defect.confidence} />
      </div>

      <p className="mt-2 text-sm text-muted-foreground">
        Region {defect.region_no} · Source: {defect.source}
      </p>

      {defect.bbox_mm && (
        <p className="mt-1 text-xs break-words text-muted-foreground">
          On board: {formatBoardPosition(defect.bbox_mm)}
        </p>
      )}

      <p className="mt-1 font-mono text-xs break-words text-muted-foreground">
        Box (px): {defect.bbox.join(", ")}
      </p>
    </div>
  );
}
