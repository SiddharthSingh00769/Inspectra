"use client";

import { useQuery } from "@tanstack/react-query";
import { getInspections } from "@/lib/api";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export default function HistoryPage() {
  const { data = [], isLoading } = useQuery({
    queryKey: ["inspections"],
    queryFn: getInspections,
  });

  if (isLoading) return <p>Loading history...</p>;

  const sorted = [...data].sort(
    (a, b) =>
      new Date(b.created_at).getTime() -
      new Date(a.created_at).getTime()
  );

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Inspection History</h1>
        <p className="text-sm text-muted-foreground">
          Browse previous PCB inspections.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Previous Inspections</CardTitle>
        </CardHeader>
        <CardContent>
          <InspectionTable inspections={sorted} />
        </CardContent>
      </Card>
    </div>
  );
}