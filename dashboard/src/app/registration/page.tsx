"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";

import { ApiError, TOTAL_REGIONS, createBoard, uploadReference } from "@/lib/api";
import { useBoards } from "@/hooks/use-inspection";
import {
  ReferenceUpload,
  type UploadState,
} from "@/components/registration/ReferenceUpload";
import {
  ErrorState,
  Loading,
  PageHeader,
  formatDate,
} from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

/** Same rule as the backend's board_id validation. */
const BOARD_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

const REGION_NUMBERS = Array.from({ length: TOTAL_REGIONS }, (_, i) => i + 1);

const idle: UploadState = { state: "idle" };

/**
 * Default camera X positions: regions of equal width that cover the
 * board with the given fractional overlap between neighbours.
 */
function defaultScanPositions(widthMm: number, overlap: number): string[] {
  if (!(widthMm > 0) || !(overlap >= 0 && overlap < 1)) {
    return REGION_NUMBERS.map(() => "");
  }

  const regionWidth = widthMm / (TOTAL_REGIONS - (TOTAL_REGIONS - 1) * overlap);
  const step = regionWidth * (1 - overlap);

  return REGION_NUMBERS.map((_, i) => (i * step).toFixed(2));
}

export default function RegistrationPage() {
  const queryClient = useQueryClient();

  const [boardName, setBoardName] = useState("");
  const [boardId, setBoardId] = useState("");
  const [width, setWidth] = useState("");
  const [height, setHeight] = useState("");
  const [overlap, setOverlap] = useState("0.2");

  const [files, setFiles] = useState<(File | null)[]>(REGION_NUMBERS.map(() => null));
  const [scanOverrides, setScanOverrides] = useState<Record<number, string>>({});
  const [statuses, setStatuses] = useState<UploadState[]>(REGION_NUMBERS.map(() => idle));

  // Set once POST /boards succeeds; board fields are then locked and
  // submitting again only retries the failed reference uploads.
  const [registeredId, setRegisteredId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [successId, setSuccessId] = useState<string | null>(null);

  const defaults = defaultScanPositions(Number(width), Number(overlap));
  const scanPositions = REGION_NUMBERS.map(
    (_, i) => scanOverrides[i] ?? defaults[i]
  );

  const boardLocked = registeredId !== null || submitting;

  function setStatus(index: number, status: UploadState) {
    setStatuses((current) => current.map((s, i) => (i === index ? status : s)));
  }

  function resetForm() {
    setBoardName("");
    setBoardId("");
    setWidth("");
    setHeight("");
    setOverlap("0.2");
    setFiles(REGION_NUMBERS.map(() => null));
    setScanOverrides({});
    setStatuses(REGION_NUMBERS.map(() => idle));
    setRegisteredId(null);
    setFormError(null);
  }

  function validate(): string | null {
    if (!BOARD_ID_PATTERN.test(boardId)) {
      return "PCB ID may only contain letters, digits, - and _ (max 64 characters).";
    }

    const overlapValue = Number(overlap);
    if (!(overlapValue >= 0 && overlapValue < 1)) {
      return "Overlap must be at least 0 and less than 1.";
    }

    const missing = REGION_NUMBERS.filter((_, i) => !files[i]);
    if (missing.length > 0) {
      return `Choose a reference image for region ${missing.join(", ")}.`;
    }

    if (scanPositions.some((value) => value === "" || Number(value) < 0)) {
      return "Every region needs a scan position of 0 mm or more.";
    }

    return null;
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    setSuccessId(null);

    const error = validate();
    if (error) {
      setFormError(error);
      return;
    }

    setSubmitting(true);

    try {
      let id = registeredId;

      if (id === null) {
        const created = await createBoard({
          board_id: boardId.trim(),
          board_name: boardName.trim(),
          width_mm: Number(width),
          height_mm: Number(height),
        });
        id = created.board_id;
        setRegisteredId(id);
        await queryClient.invalidateQueries({ queryKey: ["boards"] });
      }

      let failed = 0;

      for (const [index, regionNo] of REGION_NUMBERS.entries()) {
        if (statuses[index].state === "done") continue;

        setStatus(index, { state: "uploading" });

        try {
          await uploadReference({
            board_id: id,
            region_no: regionNo,
            scan_x_mm: Number(scanPositions[index]),
            overlap: Number(overlap),
            file: files[index]!,
          });
          setStatus(index, { state: "done" });
        } catch (uploadError) {
          failed += 1;
          setStatus(index, {
            state: "error",
            message:
              uploadError instanceof Error ? uploadError.message : "Upload failed",
          });
        }
      }

      await queryClient.invalidateQueries({ queryKey: ["boards"] });

      if (failed > 0) {
        setFormError(
          `PCB ${id} is registered, but ${failed} reference image(s) failed to upload. Fix them and press "Retry failed uploads".`
        );
        return;
      }

      setSuccessId(id);
      resetForm();
    } catch (createError) {
      setFormError(
        createError instanceof ApiError && createError.status === 409
          ? `PCB ID "${boardId}" is already registered. Choose another ID.`
          : createError instanceof Error
            ? createError.message
            : "Registration failed."
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="PCB Registration"
        description={`Register a PCB and upload a golden reference image for each of its ${TOTAL_REGIONS} camera regions.`}
      />

      {successId && (
        <div className="flex items-start gap-3 rounded-lg border border-green-200 bg-green-50 p-4 text-sm text-green-800">
          <CheckCircle2 className="h-5 w-5 shrink-0" />
          <p>PCB {successId} registered with all reference images.</p>
        </div>
      )}

      <Card className="w-full max-w-4xl">
        <CardHeader>
          <CardTitle>New PCB</CardTitle>
        </CardHeader>

        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-6" noValidate>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="board-name">PCB Name</Label>
                <Input
                  id="board-name"
                  required
                  disabled={boardLocked}
                  value={boardName}
                  onChange={(e) => setBoardName(e.target.value)}
                  placeholder="Enter PCB name"
                  className="h-10 sm:h-8"
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="board-id">PCB ID</Label>
                <Input
                  id="board-id"
                  required
                  disabled={boardLocked}
                  value={boardId}
                  onChange={(e) => setBoardId(e.target.value)}
                  placeholder="PCB-001"
                  autoCapitalize="characters"
                  autoComplete="off"
                  className="h-10 sm:h-8"
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
              <div className="space-y-2">
                <Label htmlFor="width">Width (mm)</Label>
                <Input
                  id="width"
                  required
                  disabled={boardLocked}
                  type="number"
                  inputMode="decimal"
                  min="0.1"
                  step="0.1"
                  value={width}
                  onChange={(e) => setWidth(e.target.value)}
                  className="h-10 sm:h-8"
                />
              </div>

              <div className="space-y-2">
                <Label htmlFor="height">Height (mm)</Label>
                <Input
                  id="height"
                  required
                  disabled={boardLocked}
                  type="number"
                  inputMode="decimal"
                  min="0.1"
                  step="0.1"
                  value={height}
                  onChange={(e) => setHeight(e.target.value)}
                  className="h-10 sm:h-8"
                />
              </div>

              <div className="col-span-2 space-y-2 sm:col-span-1">
                <Label htmlFor="overlap">Region overlap (0–1)</Label>
                <Input
                  id="overlap"
                  required
                  disabled={submitting || statuses.some((s) => s.state === "done")}
                  type="number"
                  inputMode="decimal"
                  min="0"
                  max="0.99"
                  step="0.05"
                  value={overlap}
                  onChange={(e) => setOverlap(e.target.value)}
                  className="h-10 sm:h-8"
                />
              </div>
            </div>

            <div>
              <p className="text-sm font-medium">Golden reference images</p>
              <p className="mt-1 text-xs text-muted-foreground">
                One defect-free image per region (JPG, PNG or WEBP, max 15 MB).
                Scan positions are filled in from the width and overlap; adjust
                them if your camera uses different positions.
              </p>

              <div className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                {REGION_NUMBERS.map((regionNo, index) => (
                  <ReferenceUpload
                    key={regionNo}
                    regionNo={regionNo}
                    file={files[index]}
                    onFileChange={(file) => {
                      setFiles((current) =>
                        current.map((f, i) => (i === index ? file : f))
                      );
                      setStatus(index, idle);
                    }}
                    scanX={scanPositions[index]}
                    onScanXChange={(value) =>
                      setScanOverrides((current) => ({ ...current, [index]: value }))
                    }
                    status={statuses[index]}
                    disabled={submitting}
                  />
                ))}
              </div>
            </div>

            {formError && <ErrorState error={new Error(formError)} />}

            <div className="flex flex-col gap-3 sm:flex-row">
              <Button
                type="submit"
                disabled={submitting}
                className="h-10 w-full sm:w-auto sm:min-w-48"
              >
                {submitting
                  ? "Registering..."
                  : registeredId
                    ? "Retry failed uploads"
                    : "Register PCB"}
              </Button>

              {registeredId && !submitting && (
                <Button
                  type="button"
                  variant="outline"
                  className="h-10 w-full sm:w-auto"
                  onClick={resetForm}
                >
                  Start a new PCB
                </Button>
              )}
            </div>
          </form>
        </CardContent>
      </Card>

      <RegisteredBoards />
    </div>
  );
}

function RegisteredBoards() {
  const { data, isLoading, isError, error, refetch } = useBoards();

  return (
    <Card className="w-full max-w-4xl">
      <CardHeader>
        <CardTitle>Registered PCBs</CardTitle>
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
              const complete = board.reference_regions.length >= TOTAL_REGIONS;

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
                      {board.width_mm} × {board.height_mm} mm · registered{" "}
                      {formatDate(board.created_at)}
                    </p>
                  </div>
                  <span
                    className={`text-xs font-medium ${
                      complete ? "text-green-700" : "text-amber-700"
                    }`}
                  >
                    {board.reference_regions.length}/{TOTAL_REGIONS} references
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
