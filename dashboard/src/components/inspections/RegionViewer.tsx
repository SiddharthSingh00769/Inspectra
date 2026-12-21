"use client";

import { useState } from "react";
import { zoomStyle } from "./zoom";
import Image from "next/image";

import { SegmentedControl } from "@/components/dashboard/SegmentedControl";
import { formatLabel } from "@/components/dashboard/QueryState";
import { resolveImageUrl } from "@/lib/api";
import { DEFECT_COLORS } from "@/lib/stats";
import type {
  CVCandidate,
  Defect,
  RegionImage,
} from "@/types/inspection";

type OverlaySource = "AI" | "CV";
type SourceFilter = "both" | OverlaySource;

interface OverlayBox {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  source: OverlaySource;
  label: string;
  color: string;
  tooltip: string;
}

const CV_COLOR = "#facc15";

function getOverlayBoxes(
  region: RegionImage,
  defects: Defect[],
  cvCandidates: CVCandidate[],
  show: SourceFilter
): OverlayBox[] {
  const boxes: OverlayBox[] = [];

  if (show !== "CV") {
    for (const defect of defects) {
      if (defect.region_no !== region.region_no || defect.source !== "AI") {
        continue;
      }

      const [x1, y1, x2, y2] = defect.bbox;
      boxes.push({
        x1,
        y1,
        x2,
        y2,
        source: "AI",
        label: formatLabel(defect.class),
        color: DEFECT_COLORS[defect.class],
        tooltip: `${formatLabel(defect.class)} · AI confidence: ${(defect.confidence * 100).toFixed(1)}%`,
      });
    }
  }

  if (show !== "AI") {
    for (const candidate of cvCandidates) {
      if (candidate.region_no !== region.region_no) continue;

      const [boardX1, boardY1, boardX2, boardY2] = candidate.bbox_mm;
      // bbox_px is in the aligned reference frame; bbox_mm maps the box back
      // onto the captured image using its reported camera position.
      const scale = region.px_per_mm;
      boxes.push({
        x1: (boardX1 - region.scan_x_mm) * scale,
        y1: boardY1 * scale,
        x2: (boardX2 - region.scan_x_mm) * scale,
        y2: boardY2 * scale,
        source: "CV",
        label: "CV difference",
        color: CV_COLOR,
        tooltip: `CV difference · strength: ${(candidate.confidence * 100).toFixed(1)}% (not model confidence)`,
      });
    }
  }

  return boxes;
}

function RegionTile({
  regionNumber,
  region,
  defects,
  cvCandidates,
  sourceFilter,
}: {
  regionNumber: number;
  region?: RegionImage;
  defects: Defect[];
  cvCandidates: CVCandidate[];
  sourceFilter: SourceFilter;
}) {
  const [failed, setFailed] = useState(false);
  const boxes = region
    ? getOverlayBoxes(region, defects, cvCandidates, sourceFilter)
    : [];
  const [selected, select] = useState<number | null>(null);
  const focus = selected == null ? undefined : boxes[selected];
  const legend = Array.from(
    new Map(
      boxes.map((box) => [
        `${box.source}-${box.label}`,
        { label: box.label, color: box.color },
      ])
    ).values()
  );

  return (
    <div className="rounded-xl border border-foreground/7 bg-muted/50 p-3 transition-colors hover:border-foreground/15">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <p className="flex items-center gap-2 text-sm font-medium">
          <span className="rounded-md bg-primary/15 px-1.5 py-0.5 text-xs font-semibold text-primary">R{regionNumber}</span>
          Region {regionNumber}
          {boxes.length > 0 && (
            <span className="rounded-full bg-decision-fail/15 px-2 text-xs text-decision-fail">
              {boxes.length} mark{boxes.length === 1 ? "" : "s"}
            </span>
          )}
        </p>
        {region && (
          <p className="text-xs text-muted-foreground">
            x = {region.scan_x_mm.toFixed(2)} mm
            {Math.abs(region.scan_x_mm - region.planned_x_mm) >= 0.01 &&
              ` (planned ${region.planned_x_mm.toFixed(2)})`}{" "}
            · {region.width_px}×{region.height_px} px
          </p>
        )}
      </div>

      {region?.image_url && !failed ? (
        <div
          className="relative w-full overflow-hidden rounded-lg border border-foreground/10 bg-muted/70"
          style={{ aspectRatio: `${region.width_px} / ${region.height_px}` }}
        >
          <div className="absolute inset-0" style={zoomStyle(focus && [focus.x1, focus.y1, focus.x2, focus.y2], region.width_px, region.height_px)}>
          <Image
            src={resolveImageUrl(region.image_url)}
            alt={`PCB inspection region ${regionNumber}`}
            fill
            unoptimized
            sizes="(min-width: 640px) 50vw, 100vw"
            className="object-contain"
            onError={() => setFailed(true)}
          />
          <svg
            aria-label={`Defect overlays for region ${regionNumber}`}
            className="pointer-events-none absolute inset-0 h-full w-full"
            viewBox={`0 0 ${region.width_px} ${region.height_px}`}
            preserveAspectRatio="none"
          >
            {boxes.map((box, index) => (
              <g role="button" tabIndex={0} aria-label={box.tooltip} aria-pressed={index === selected}
                className="cursor-zoom-in" onClick={() => select(index === selected ? null : index)}
                onKeyDown={e => {
                  if (e.key === " " || e.key === "Enter") {
                    e.preventDefault();
                    select(index === selected ? null : index);
                  }
                }} key={`${box.source}-${box.label}-${index}`}>
                <title>{box.tooltip}</title>
                <rect
                  x={box.x1}
                  y={box.y1}
                  width={box.x2 - box.x1}
                  height={box.y2 - box.y1}
                  fill={box.color}
                  fillOpacity="0.12"
                  stroke={box.color}
                  strokeWidth={4}
                  vectorEffect="non-scaling-stroke"
                  pointerEvents="all"
                  aria-label={box.tooltip}
                />
              </g>
            ))}
          </svg>
          </div>
        </div>
      ) : (
        <div className="flex aspect-video items-center justify-center rounded-lg border border-dashed border-foreground/10 bg-foreground/2 text-sm text-muted-foreground">
          Region image not available
        </div>
      )}

      {region && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          {legend.length > 0 ? (
            <ul className="flex flex-wrap gap-x-3 gap-y-1" aria-label="Overlay legend">
              {legend.map((item) => (
                <li
                  key={item.label}
                  className="flex items-center gap-1.5 text-xs text-muted-foreground"
                >
                  <span
                    aria-hidden="true"
                    className="inline-block size-2.5 rounded-sm"
                    style={{ backgroundColor: item.color }}
                  />
                  {item.label}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-muted-foreground">
              No {sourceFilter === "both" ? "" : `${sourceFilter} `}detections in this region.
            </p>
          )}
          {boxes.length > 0 && (
            <p className="text-xs text-muted-foreground">
              {focus ? <>{focus.tooltip} <button className="p-2 text-primary underline" onClick={() => select(null)}>Reset zoom</button></> : "Select a box to zoom in."}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

export function RegionViewer({
  regions,
  totalRegions,
  defects,
  cvCandidates,
}: {
  regions: RegionImage[];
  totalRegions: number;
  defects: Defect[];
  cvCandidates: CVCandidate[];
}) {
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("both");
  const regionNumbers = Array.from({ length: totalRegions }, (_, i) => i + 1);
  const filters: { value: SourceFilter; label: string }[] = [
    { value: "both", label: "Both" },
    { value: "AI", label: "AI" },
    { value: "CV", label: "CV" },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <span className="text-xs font-medium tracking-wide text-muted-foreground uppercase">Overlays</span>
        <SegmentedControl
          label="Choose defect overlays"
          value={sourceFilter}
          onChange={setSourceFilter}
          segments={filters}
        />
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        {regionNumbers.map((regionNumber) => (
          <RegionTile
            key={regionNumber + sourceFilter}
            regionNumber={regionNumber}
            region={regions.find((item) => item.region_no === regionNumber)}
            defects={defects}
            cvCandidates={cvCandidates}
            sourceFilter={sourceFilter}
          />
        ))}
      </div>
    </div>
  );
}
