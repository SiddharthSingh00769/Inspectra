"use client";

import { useMemo, useState } from "react";
import { ClipboardList, Search, X } from "lucide-react";

import { useDashboardStats, useInspections } from "@/hooks/use-inspection";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { ErrorState, PageHeader } from "@/components/dashboard/QueryState";
import { SegmentedControl, type Segment } from "@/components/dashboard/SegmentedControl";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import type { Decision } from "@/types/inspection";

type Filter = "ALL" | Decision;

export default function ResultsPage() {
  const [search, setSearch] = useState("");
  const [decision, setDecision] = useState<Filter>("ALL");
  const stats = useDashboardStats().data;

  // Decision filtering is done by the backend.
  const { data, isLoading, isError, error, refetch } = useInspections(
    decision === "ALL" ? {} : { decision }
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

  const segments: Segment<Filter>[] = [
    { value: "ALL", label: "All", count: stats?.total_inspections },
    { value: "PASS", label: "Pass", count: stats?.pass_count, tone: "text-decision-pass" },
    { value: "FAIL", label: "Fail", count: stats?.fail_count, tone: "text-decision-fail" },
    { value: "REVIEW", label: "Review", count: stats?.review_count, tone: "text-decision-review" },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        icon={ClipboardList}
        title="Inspection Results"
        description="Every inspected board. Filter by decision, search by ID, click a row for details."
      />

      {isError && data && <p role="status" className="text-sm text-decision-review">Could not refresh results. Showing the last successful update; retrying automatically.</p>}

      <Card>
        <CardContent className="space-y-4">
          <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
            <SegmentedControl
              label="Filter by decision"
              value={decision}
              onChange={setDecision}
              segments={segments}
            />

            <div className="relative w-full lg:max-w-xs">
              <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                placeholder="Search PCB or inspection ID…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="h-9 pr-8 pl-9 text-sm"
                aria-label="Search inspections"
              />
              {search && (
                <button
                  type="button"
                  onClick={() => setSearch("")}
                  aria-label="Clear search"
                  className="absolute top-1/2 right-2 -translate-y-1/2 rounded-md p-1 text-muted-foreground hover:bg-foreground/10 hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              )}
            </div>
          </div>

          {isLoading ? (
            <p role="status" className="text-sm text-muted-foreground">Loading results…</p>
          ) : isError && !data ? (
            <ErrorState error={error} onRetry={() => refetch()} />
          ) : (
            <>
              <InspectionTable inspections={filtered} />
              <p className="text-xs text-muted-foreground">
                Showing {filtered.length} of {data?.inspections.length ?? 0} inspections
              </p>
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
