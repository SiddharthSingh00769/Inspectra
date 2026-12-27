"use client";

import { useState } from "react";
import { downloadHistoryReport, USE_MOCKS } from "@/lib/api";
import { Download, History as HistoryIcon, Search, X } from "lucide-react";

import { useBoards, useInspections } from "@/hooks/use-inspection";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { ErrorState, PageHeader } from "@/components/dashboard/QueryState";
import { SegmentedControl, type Segment } from "@/components/dashboard/SegmentedControl";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { Decision } from "@/types/inspection";

const ALL_BOARDS = "*";
const PAGE_SIZE = 10;
type DecisionFilter = "ALL" | Decision;
const segments: Segment<DecisionFilter>[] = [
  { value: "ALL", label: "All" },
  { value: "PASS", label: "Pass", tone: "text-decision-pass" },
  { value: "FAIL", label: "Fail", tone: "text-decision-fail" },
];

function ReportDownload({ ids }: { ids: string[] }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function download() {
    setBusy(true);
    setError("");
    try {
      await downloadHistoryReport(ids);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not download the PDF. Please retry.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col items-end gap-1">
      <Button disabled={busy || !ids.length} onClick={download} aria-busy={busy}>
        <Download aria-hidden="true" className="size-4" />
        {busy ? "Preparing PDF..." : `Download PDF (${ids.length})`}
      </Button>
      {error && <p role="alert" className="max-w-sm text-sm text-destructive">{error}</p>}
    </div>
  );
}

export default function HistoryPage() {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [boardFilter, setBoardFilter] = useState(ALL_BOARDS);
  const [decision, setDecision] = useState<DecisionFilter>("ALL");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);

  const boards = useBoards({ refresh: true, cloud: true });
  const { data, isLoading, isError, error, refetch } = useInspections({
    board_id: boardFilter === ALL_BOARDS ? undefined : boardFilter,
    from: from || undefined,
    to: to || undefined,
  });
  const term = search.trim().toLowerCase();
  const inspections = (data?.inspections ?? []).filter((item) =>
    (decision === "ALL" || item.decision === decision) &&
    (!term || item.inspection_id.toLowerCase().includes(term) || item.board_id.toLowerCase().includes(term))
  );
  const reportIds = inspections
    .filter((item) => item.status === "done" && item.decision)
    .map((item) => item.inspection_id);
  const totalPages = Math.max(1, Math.ceil(inspections.length / PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const pageInspections = inspections.slice(
    (currentPage - 1) * PAGE_SIZE,
    currentPage * PAGE_SIZE
  );
  const firstResult =
    inspections.length === 0 ? 0 : (currentPage - 1) * PAGE_SIZE + 1;
  const lastResult = Math.min(currentPage * PAGE_SIZE, inspections.length);

  function clearFilters() {
    setFrom("");
    setTo("");
    setBoardFilter(ALL_BOARDS);
    setDecision("ALL");
    setSearch("");
    setPage(1);
  }

  return (
    <div className="space-y-6">
      <PageHeader
        icon={HistoryIcon}
        title="Inspection History"
        description="Browse inspections by decision, PCB, date, or inspection ID. Select an inspection for details."
      />

      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3">
          <CardTitle className="text-base">Previous inspections</CardTitle>
          {!USE_MOCKS && <ReportDownload ids={reportIds} />}
        </CardHeader>
        <CardContent className="space-y-5">
          <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
            <SegmentedControl label="Filter by decision" value={decision} segments={segments} onChange={(value) => { setDecision(value); setPage(1); }} />
            <div className="relative w-full lg:max-w-xs">
              <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                aria-label="Search by inspection or PCB ID"
                placeholder="Search inspection or PCB ID..."
                value={search}
                onChange={(event) => { setSearch(event.target.value); setPage(1); }}
                className="h-9 pr-8 pl-9 text-sm"
              />
              {search && <button type="button" onClick={() => { setSearch(""); setPage(1); }} aria-label="Clear search" className="absolute top-1/2 right-2 -translate-y-1/2 rounded-md p-1 text-muted-foreground hover:bg-foreground/10 hover:text-foreground"><X className="size-3.5" /></button>}
            </div>
          </div>
          <div className="grid items-end gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="flex min-w-0 flex-col gap-1.5">
              <Label htmlFor="board-filter">Board</Label>
              <Select
                value={boardFilter}
                onValueChange={(value) => {
                  setBoardFilter(
                    typeof value === "string" ? value : ALL_BOARDS
                  );
                  setPage(1);
                }}
              >
                <SelectTrigger
                  id="board-filter"
                  aria-label="Filter by board"
                  disabled={boards.isLoading || boards.isError}
                  className="w-full rounded-md data-[size=default]:h-10 sm:data-[size=default]:h-8"
                >
                  <SelectValue placeholder="All boards" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL_BOARDS}>All boards</SelectItem>
                  {(boards.data?.boards ?? []).map((board) => (
                    <SelectItem key={board.board_id} value={board.board_id}>
                      {board.board_id} &middot; {board.board_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="flex min-w-0 flex-col gap-1.5">
              <Label htmlFor="from">From</Label>
              <Input
                id="from"
                type="date"
                value={from}
                max={to || undefined}
                onChange={(e) => {
                  setFrom(e.target.value);
                  setPage(1);
                }}
                className="h-10 sm:h-8"
              />
            </div>
            <div className="flex min-w-0 flex-col gap-1.5">
              <Label htmlFor="to">To</Label>
              <Input
                id="to"
                type="date"
                value={to}
                min={from || undefined}
                onChange={(e) => {
                  setTo(e.target.value);
                  setPage(1);
                }}
                className="h-10 sm:h-8"
              />
            </div>

            {(from || to || boardFilter !== ALL_BOARDS || decision !== "ALL" || search) && (
              <Button
                type="button"
                variant="outline"
                className="h-10 w-full sm:h-8 lg:w-auto lg:justify-self-start"
                onClick={clearFilters}
              >
                Clear filters
              </Button>
            )}
          </div>

          {boards.isError && (
            <ErrorState
              error={boards.error}
              onRetry={() => boards.refetch()}
            />
          )}

          {isLoading ? (
            <p role="status" className="text-sm text-muted-foreground">Loading history...</p>
          ) : isError && !data ? (
            <ErrorState error={error} onRetry={() => refetch()} />
          ) : (
            <>
              {isError && <p role="status" className="text-sm text-decision-review">Could not refresh history. Showing the last successful update; retrying automatically.</p>}
              <InspectionTable inspections={pageInspections} />
              <div
                className="flex flex-col gap-3 border-t pt-4 sm:flex-row sm:items-center sm:justify-between"
                aria-label="History pagination"
              >
                <p className="text-sm text-muted-foreground" aria-live="polite">
                  Showing {firstResult}-{lastResult} of {inspections.length}{" "}
                  inspections
                </p>
                <div className="flex items-center justify-between gap-3 sm:justify-end">
                  <span className="text-sm tabular-nums text-muted-foreground">
                    Page {currentPage} of {totalPages}
                  </span>
                  <div className="flex gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      disabled={currentPage <= 1}
                      onClick={() => setPage(currentPage - 1)}
                    >
                      Previous
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      disabled={currentPage >= totalPages}
                      onClick={() =>
                        setPage(Math.min(currentPage + 1, totalPages))
                      }
                    >
                      Next
                    </Button>
                  </div>
                </div>
              </div>
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
