import type { RegionImage } from "@/types/inspection";

export function RegionViewer({
  regions,
}: {
  regions: RegionImage[];
}) {
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      {[1, 2, 3, 4].map((regionNumber) => {
        const region = regions.find(
          (item) => item.region_no === regionNumber
        );

        return (
          <div key={regionNumber} className="rounded-lg border p-3">
            <p className="mb-3 text-sm font-medium">
              Region {regionNumber}
            </p>

            {region?.image_url ? (
              <img
                src={region.image_url}
                alt={`PCB inspection region ${regionNumber}`}
                className="aspect-video w-full rounded-md border object-contain"
              />
            ) : (
              <div className="flex aspect-video items-center justify-center rounded-md bg-muted text-sm text-muted-foreground">
                Region image not available
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}