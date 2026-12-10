"use client";

import { useState } from "react";
import { History as HistoryIcon } from "lucide-react";

import { useBoards, useInspections } from "@/hooks/use-inspection";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { ErrorState, Loading, PageHeader } from "@/components/dashboard/QueryState";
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

const ALL_BOARDS = "*";
const PAGE_SIZE = 10;

export default function HistoryPage() {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [boardFilter, setBoardFilter] = useState(ALL_BOARDS);
  const [page, setPage] = useState(1);

  const boards = useBoards({ refresh: true });
  const { data, isLoading, isError, error, refetch } = useInspections({
    board_id: boardFilter === ALL_BOARDS ? undefined : boardFilter,
    from: from || undefined,
    to: to || undefined,
  });
  const inspections = data?.inspections ?? [];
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
    setPage(1);
  }

  return (
    <div className="space-y-6">
      <PageHeader
        icon={HistoryIcon}
        title="Inspection History"
        description="Browse previous inspections by board and date range."
      />

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Previous inspections</CardTitle>
        </CardHeader>
        <CardContent className="space-y-5">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1.5">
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
                  className="h-10 w-full rounded-md sm:h-8"
                >
                  <SelectValue placeholder="All boards" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL_BOARDS}>All boards</SelectItem>
                  {(boards.data?.boards ?? []).map((board) => (
                    <SelectItem key={board.board_id} value={board.board_id}>
                      {board.board_id} · {board.board_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1.5">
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
            <div className="space-y-1.5">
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

            {(from || to || boardFilter !== ALL_BOARDS) && (
              <div className="flex items-end">
                <Button
                  type="button"
                  variant="outline"
                  className="h-10 w-full sm:h-8 lg:w-auto"
                  onClick={clearFilters}
                >
                  Clear filters
                </Button>
              </div>
            )}
          </div>

          {boards.isError && (
            <ErrorState
              error={boards.error}
              onRetry={() => boards.refetch()}
            />
          )}

          {isLoading ? (
            <Loading label="Loading history..." />
          ) : isError ? (
            <ErrorState error={error} onRetry={() => refetch()} />
          ) : (
            <>
              <InspectionTable inspections={pageInspections} />
              <div
                className="flex flex-col gap-3 border-t pt-4 sm:flex-row sm:items-center sm:justify-between"
                aria-label="History pagination"
              >
                <p className="text-sm text-muted-foreground" aria-live="polite">
                  Showing {firstResult}–{lastResult} of {inspections.length}{" "}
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
