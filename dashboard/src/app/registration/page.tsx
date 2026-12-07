"use client";

import { useState } from "react";
import { AlertTriangle, CheckCircle2, PlusCircle } from "lucide-react";

import { useBoards } from "@/hooks/use-inspection";
import {
  GoldenRegistration,
  type Registered,
} from "@/components/registration/GoldenRegistration";
import type { Board } from "@/types/board";
import {
  ErrorState,
  Loading,
  PageHeader,
  formatDate,
} from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export default function RegistrationPage() {
  const [registered, setRegistered] = useState<Registered | null>(null);

  return (
    <div className="space-y-6">
      <PageHeader
        icon={PlusCircle}
        title="PCB Registration"
        description="Register a PCB design from one golden image. The PCB ID is assigned automatically."
      />

      {registered && (
        <div className="space-y-2 rounded-xl border border-decision-pass/30 bg-decision-pass/10 p-4 text-sm">
          <p className="flex items-start gap-3 text-decision-pass">
            <CheckCircle2 className="h-5 w-5 shrink-0" />
            <span>
              {registered.boardName} registered as{" "}
              <span className="font-semibold">{registered.boardId}</span>
              {registered.sizeKnown
                ? ", with all golden references."
                : ". The machine measures it on the first board of this design, then sets up its golden references."}
            </span>
          </p>
          {registered.warnings.map((warning) => (
            <p key={warning} className="flex items-start gap-2 pl-8 text-xs text-decision-review">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              {warning}
            </p>
          ))}
        </div>
      )}

      <Card className="w-full max-w-4xl">
        <CardHeader className="space-y-1.5">
          <CardTitle className="text-base">New PCB</CardTitle>
          <p className="text-xs text-muted-foreground">
            Upload one image of the whole defect-free board. The machine finds the
            board, measures it, extracts the features used to recognise this design
            and cuts the reference for each camera position.
          </p>
        </CardHeader>

        <CardContent>
          <GoldenRegistration onRegistered={setRegistered} />
        </CardContent>
      </Card>

      <RegisteredBoards />
    </div>
  );
}

function boardSummary(board: Board): string {
  if (board.width_mm === null || board.height_mm === null || board.total_regions === null) {
    return "size: measured on the first board";
  }
  const positions = `${board.total_regions} camera position${board.total_regions === 1 ? "" : "s"}`;
  const machine = board.size_source === "machine" ? " (measured by the machine)" : "";
  return `${board.width_mm} × ${board.height_mm} mm${machine} · ${positions}`;
}

function boardState(board: Board): { label: string; ready: boolean } {
  if (board.golden?.sizing_error) {
    return { label: "Image too coarse to inspect", ready: false };
  }
  if (board.total_regions === null) {
    return { label: "Awaiting first board", ready: false };
  }
  const complete = board.reference_regions.length >= board.total_regions;
  return {
    label: `${board.reference_regions.length}/${board.total_regions} references`,
    ready: complete,
  };
}

function RegisteredBoards() {
  const { data, isLoading, isError, error, refetch } = useBoards();

  return (
    <Card className="w-full max-w-4xl">
      <CardHeader>
        <CardTitle className="text-base">Registered PCBs</CardTitle>
      </CardHeader>
      <CardContent>
        {isLoading ? (
          <Loading label="Loading boards..." />
        ) : isError ? (
          <ErrorState error={error} onRetry={() => refetch()} />
        ) : !data || data.boards.length === 0 ? (
          <p className="text-sm text-muted-foreground">No PCBs registered yet.</p>
        ) : (
          <ul className="divide-y">
            {data.boards.map((board) => {
              const state = boardState(board);

              return (
                <li
                  key={board.board_id}
                  className="flex flex-col gap-1 py-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium">
                      {board.board_id} · {board.board_name}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {boardSummary(board)} ·{" "}
                      {board.registered_from === "golden_image"
                        ? "from golden image"
                        : "from region images"}{" "}
                      · registered {formatDate(board.created_at)}
                    </p>
                  </div>
                  <span
                    title={board.golden?.sizing_error ?? undefined}
                    className={`text-xs font-medium ${
                      state.ready ? "text-decision-pass" : "text-decision-review"
                    }`}
                  >
                    {state.label}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
