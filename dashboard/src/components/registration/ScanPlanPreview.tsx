import type { ScanPlan } from "@/types/board";

/**
 * The board drawn to scale with each camera frame's window on it, so
 * the operator can see how many images are needed and how they overlap.
 */
export function ScanPlanPreview({ plan }: { plan: ScanPlan }) {
  const { board_width_mm: width, board_height_mm: height, camera } = plan;

  return (
    <div className="space-y-3 rounded-xl border border-foreground/7 bg-muted/50 p-3 sm:p-4">
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-4">
        <div>
          <dt className="text-muted-foreground">Images needed</dt>
          <dd className="text-sm font-semibold">{plan.total_regions}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Overlap</dt>
          <dd className="text-sm font-semibold">
            {plan.total_regions > 1 ? `${Math.round(plan.overlap * 100)}%` : "–"}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Camera step</dt>
          <dd className="text-sm font-semibold">
            {plan.total_regions > 1 ? `${plan.step_mm.toFixed(2)} mm` : "–"}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Field of view</dt>
          <dd className="text-sm font-semibold">
            {camera.fov_width_mm.toFixed(1)} × {camera.fov_height_mm.toFixed(1)} mm
          </dd>
        </div>
      </dl>

      <div
        className="relative w-full overflow-hidden rounded-md border-2 border-emerald-500/70 bg-emerald-950/60"
        style={{ aspectRatio: `${width} / ${height}`, maxHeight: "10rem" }}
        role="img"
        aria-label={`Board ${width} × ${height} mm scanned in ${plan.total_regions} frames`}
      >
        {plan.regions.map((region, index) => (
          <div
            key={region.region_no}
            className={`absolute inset-y-0 flex items-start justify-center border-x-2 pt-1 text-[10px] font-semibold ${
              index % 2 === 0
                ? "border-sky-400 bg-sky-400/15 text-sky-200"
                : "border-amber-400 bg-amber-400/15 text-amber-200"
            }`}
            style={{
              left: `${(region.x_mm / width) * 100}%`,
              width: `${(region.width_mm / width) * 100}%`,
            }}
          >
            {region.region_no}
          </div>
        ))}
      </div>

      <p className="text-xs text-muted-foreground">
        Board {width} × {height} mm. Reference images may be any size of at
        least {camera.min_px_per_mm} px/mm; they are resampled to{" "}
        {camera.canonical_px_per_mm} px/mm for comparison.
      </p>
    </div>
  );
}
