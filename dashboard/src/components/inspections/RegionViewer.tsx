"use client";

import { useState } from "react";
import Image from "next/image";

import { resolveImageUrl } from "@/lib/api";
import type { RegionImage } from "@/types/inspection";

function RegionTile({
  regionNumber,
  region,
}: {
  regionNumber: number;
  region?: RegionImage;
}) {
  const [failed, setFailed] = useState(false);

  return (
    <div className="rounded-lg border p-3">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <p className="text-sm font-medium">Region {regionNumber}</p>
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
        <div className="relative aspect-video w-full overflow-hidden rounded-md border bg-muted">
          <Image
            src={resolveImageUrl(region.image_url)}
            alt={`PCB inspection region ${regionNumber}`}
            fill
            unoptimized
            sizes="(min-width: 640px) 50vw, 100vw"
            className="object-contain"
            onError={() => setFailed(true)}
          />
        </div>
      ) : (
        <div className="flex aspect-video items-center justify-center rounded-md bg-muted text-sm text-muted-foreground">
          Region image not available
        </div>
      )}
    </div>
  );
}

export function RegionViewer({
  regions,
  totalRegions,
}: {
  regions: RegionImage[];
  totalRegions: number;
}) {
  const regionNumbers = Array.from({ length: totalRegions }, (_, i) => i + 1);

  return (
    <div className="grid gap-4 sm:grid-cols-2">
      {regionNumbers.map((regionNumber) => (
        <RegionTile
          key={regionNumber}
          regionNumber={regionNumber}
          region={regions.find((item) => item.region_no === regionNumber)}
        />
      ))}
    </div>
  );
}
