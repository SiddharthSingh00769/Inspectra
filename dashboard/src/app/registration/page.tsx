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
        description="Register a PCB design from one golden image and its size in mm. The PCB ID is assigned automatically."
      />

      {registered && (
        <div className="space-y-2 rounded-xl border border-decision-pass/30 bg-decision-pass/10 p-4 text-sm">
          <p className="flex items-start gap-3 text-decision-pass">
            <CheckCircle2 className="h-5 w-5 shrink-0" />
            <span>
              {registered.boardName} registered as{" "}
              <span className="font-semibold">{registered.boardId}</span>
              {` (${registered.widthMm} × ${registered.heightMm} mm), with golden references for its ${registered.totalRegions} camera position${registered.totalRegions === 1 ? "" : "s"}. It is ready to inspect.`}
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
            Enter the board&apos;s width and height and upload one image of the whole
            defect-free board. The machine finds the board in the image, checks it
            against the size you entered, and shows you the outline to confirm.
            It then cuts the reference for each camera position and extracts the
            features used to recognise this design.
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
  const positions = `${board.total_regions} camera position${board.total_regions === 1 ? "" : "s"}`;
  return `${board.width_mm} × ${board.height_mm} mm · ${positions}`;
}

function boardState(board: Board): { label: string; ready: boolean } {
  const complete = board.reference_regions.length >= board.total_regions;
  return {
    label: `${board.reference_regions.length}/${board.total_regions} references`,
    ready: complete,
  };
}

function RegisteredBoards() {
  const { data, isLoading, isError, error, refetch } = useBoards({ refresh: true, cloud: true });

  return (
    <Card className="w-full max-w-4xl">
      <CardHeader>
        <CardTitle className="text-base">Registered PCBs</CardTitle>
      </CardHeader>
      <CardContent>
        {isLoading ? (
          <Loading label="Loading boards..." />
        ) : isError && !data ? (
          <ErrorState error={error} onRetry={() => refetch()} />
        ) : !data || data.boards.length === 0 ? (
          <p className="text-sm text-muted-foreground">{isError ? "Could not refresh boards; showing the last successful update." : "No PCBs registered yet."}</p>
        ) : (
          <>
          {isError && <p role="status" className="text-sm text-decision-review">Could not refresh boards; showing the last successful update.</p>}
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
                    {board.description && (
                      <p className="truncate text-xs text-muted-foreground">{board.description}</p>
                    )}
                    <p className="text-xs text-muted-foreground">
                      {boardSummary(board)} ·{" "}
                      {board.registered_from === "golden_image"
                        ? "from golden image"
                        : "from region images"}{" "}
                      · registered {formatDate(board.created_at)}
                    </p>
                  </div>
                  <span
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
          </>
        )}
      </CardContent>
    </Card>
  );
}
