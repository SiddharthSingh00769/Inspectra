"use client";

import { useState } from "react";

import { useInspections } from "@/hooks/use-inspection";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { ErrorState, Loading, PageHeader } from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";

export default function HistoryPage() {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");

  // The backend filters by date and returns newest first.
  const { data, isLoading, isError, error, refetch } = useInspections({
    from: from || undefined,
    to: to || undefined,
  });

  return (
    <div className="space-y-6">
      <PageHeader
        title="Inspection History"
        description="Browse previous PCB inspections."
      />

      <Card>
        <CardHeader>
          <CardTitle>Previous Inspections</CardTitle>
        </CardHeader>
        <CardContent className="space-y-5">
          <div className="grid grid-cols-2 gap-3 sm:flex sm:items-end">
            <div className="space-y-1.5">
              <Label htmlFor="from">From</Label>
              <Input
                id="from"
                type="date"
                value={from}
                max={to || undefined}
                onChange={(e) => setFrom(e.target.value)}
                className="h-10 sm:h-8"
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="to">To</Label>
              <Input
                id="to"
                type="date"
                value={to}
                min={from || undefined}
                onChange={(e) => setTo(e.target.value)}
                className="h-10 sm:h-8"
              />
            </div>
            {(from || to) && (
              <Button
                variant="outline"
                className="col-span-2 h-10 sm:h-8"
                onClick={() => {
                  setFrom("");
                  setTo("");
                }}
              >
                Clear dates
              </Button>
            )}
          </div>

          {isLoading ? (
            <Loading label="Loading history..." />
          ) : isError ? (
            <ErrorState error={error} onRetry={() => refetch()} />
          ) : (
            <InspectionTable inspections={data?.inspections ?? []} />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
