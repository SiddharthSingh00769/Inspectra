"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";

import { getInspectionById } from "@/lib/api";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { DefectTable } from "@/components/inspections/DefectTable";
import { RegionViewer } from "@/components/inspections/RegionViewer";

import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

export default function InspectionDetailPage() {
  const params = useParams<{ inspectionId: string }>();

  const { data, isLoading } = useQuery({
    queryKey: ["inspection", params.inspectionId],
    queryFn: () => getInspectionById(params.inspectionId),
  });

  if (isLoading) return <p>Loading inspection details...</p>;

  if (!data) {
    return (
      <div className="space-y-4">
        <p>Inspection not found.</p>
        <Link href="/results" className="text-blue-600 underline">
          Back to results
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link
            href="/results"
            className="text-sm text-blue-600 hover:underline"
          >
            ← Back to results
          </Link>
          <h1 className="mt-2 text-2xl font-bold">
            Inspection {data.inspection_id}
          </h1>
          <p className="text-sm text-muted-foreground">
            PCB: {data.board_id}
          </p>
        </div>

        <DecisionBadge decision={data.decision} />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Inspection Summary</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-4 sm:grid-cols-3">
          <div>
            <p className="text-sm text-muted-foreground">Status</p>
            <p className="font-semibold">{data.status}</p>
          </div>
          <div>
            <p className="text-sm text-muted-foreground">Defects detected</p>
            <p className="font-semibold">{data.defects.length}</p>
          </div>
          <div>
            <p className="text-sm text-muted-foreground">Model version</p>
            <p className="font-semibold">{data.model_version}</p>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Scanned Regions</CardTitle>
        </CardHeader>
        <CardContent>
          <RegionViewer regions={data.regions} />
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
        <CardContent className="grid gap-4 sm:grid-cols-4">
          {Object.entries(data.timings).map(([key, value]) => (
            <div key={key}>
              <p className="text-sm capitalize text-muted-foreground">
                {key.replace("_", " ")}
              </p>
              <p className="mt-1 text-xl font-semibold">{value} ms</p>
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}