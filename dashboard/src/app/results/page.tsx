"use client";

import { useMemo, useState } from "react";

import { useInspections } from "@/hooks/use-inspection";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { ErrorState, Loading, PageHeader } from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import type { Decision } from "@/types/inspection";

const DECISION_FILTERS = ["ALL", "PASS", "FAIL", "REVIEW"] as const;

export default function ResultsPage() {
  const [search, setSearch] = useState("");
  const [decision, setDecision] =
    useState<(typeof DECISION_FILTERS)[number]>("ALL");

  // Decision filtering is done by the backend.
  const { data, isLoading, isError, error, refetch } = useInspections(
    decision === "ALL" ? {} : { decision: decision as Decision }
  );

  const filtered = useMemo(() => {
    const term = search.trim().toLowerCase();
    const items = data?.inspections ?? [];

    if (!term) return items;

    return items.filter(
      (item) =>
        item.board_id.toLowerCase().includes(term) ||
        item.inspection_id.toLowerCase().includes(term)
    );
  }, [data, search]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Inspection Results"
        description="View and filter PCB inspection results."
      />

      <Card>
        <CardHeader>
          <CardTitle>All Inspections</CardTitle>
        </CardHeader>

        <CardContent className="space-y-5">
          <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center">
            <Input
              placeholder="Search PCB or inspection ID..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="h-10 w-full sm:h-8 sm:max-w-sm"
            />

            <div className="grid grid-cols-4 gap-2 sm:flex">
              {DECISION_FILTERS.map((value) => (
                <Button
                  key={value}
                  variant={decision === value ? "default" : "outline"}
                  onClick={() => setDecision(value)}
                  className="h-10 sm:h-8"
                >
                  {value}
                </Button>
              ))}
            </div>
          </div>

          {isLoading ? (
            <Loading label="Loading results..." />
          ) : isError ? (
            <ErrorState error={error} onRetry={() => refetch()} />
          ) : (
            <InspectionTable inspections={filtered} />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
