"use client";

import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, PlusCircle } from "lucide-react";

import { ApiError, createBoard, uploadReference } from "@/lib/api";
import { useBoards, useScanPlanPreview } from "@/hooks/use-inspection";
import type { ScanPlan } from "@/types/board";
import {
  ReferenceUpload,
  validateImageSize,
  type ImageSelection,
  type UploadState,
} from "@/components/registration/ReferenceUpload";
import { ScanPlanPreview } from "@/components/registration/ScanPlanPreview";
import {
  ErrorState,
  Loading,
  PageHeader,
  formatDate,
} from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import {
  Field,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field";

/** Same rule as the backend's board_id validation. */
const BOARD_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;
type RegistrationField = "boardName" | "boardId" | "width" | "height";

const idle: UploadState = { state: "idle" };

/** Returns value once it has stopped changing for delayMs. */
function useDebounced<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);

  return debounced;
}

export default function RegistrationPage() {
  const queryClient = useQueryClient();

  const [boardName, setBoardName] = useState("");
  const [boardId, setBoardId] = useState("");
  const [width, setWidth] = useState("");
  const [height, setHeight] = useState("");

  // Keyed by region number, since the region count depends on the size.
  const [selections, setSelections] = useState<Record<number, ImageSelection>>({});
  const [statuses, setStatuses] = useState<Record<number, UploadState>>({});

  // Set once POST /boards succeeds: the board's own plan. Board fields
  // are then locked and submitting again only retries failed uploads.
  const [registered, setRegistered] = useState<{ id: string; plan: ScanPlan } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<
    Partial<Record<RegistrationField, string>>
  >({});
  const [successId, setSuccessId] = useState<string | null>(null);

  const widthMm = useDebounced(Number(width), 300);
  const heightMm = useDebounced(Number(height), 300);

  const preview = useScanPlanPreview(widthMm, heightMm);

  const sizeEntered = widthMm > 0 && heightMm > 0;
  const plan: ScanPlan | undefined =
    registered?.plan ?? (sizeEntered && !preview.isError ? preview.data : undefined);

  const boardLocked = registered !== null || submitting;

  function statusOf(regionNo: number): UploadState {
    return statuses[regionNo] ?? idle;
  }

  function setStatus(regionNo: number, status: UploadState) {
    setStatuses((current) => ({ ...current, [regionNo]: status }));
  }

  function clearFieldError(field: RegistrationField) {
    setFieldErrors((current) => {
      if (!current[field]) return current;
      const next = { ...current };
      delete next[field];
      return next;
    });
  }

  function resetForm() {
    setBoardName("");
    setBoardId("");
    setWidth("");
    setHeight("");
    setSelections({});
    setStatuses({});
    setRegistered(null);
    setFormError(null);
    setFieldErrors({});
  }

  function validate(currentPlan: ScanPlan | undefined): string | null {
    if (!currentPlan) {
      return preview.isError
        ? "This board cannot be scanned; see the message under the size fields."
        : "Waiting for the scan plan. Try again in a moment.";
    }

    const missing = currentPlan.regions
      .filter((region) => !selections[region.region_no])
      .map((region) => region.region_no);

    if (missing.length > 0) {
      return `Choose a reference image for region ${missing.join(", ")}.`;
    }

    for (const region of currentPlan.regions) {
      const error = validateImageSize(selections[region.region_no], region);
      if (error) return error;
    }

    return null;
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    setFieldErrors({});
    setSuccessId(null);

    const validationErrors: Partial<Record<RegistrationField, string>> = {};
    if (!boardName.trim()) {
      validationErrors.boardName = "Enter a PCB name.";
    }
    if (!BOARD_ID_PATTERN.test(boardId.trim())) {
      validationErrors.boardId =
        "Use 1–64 letters, digits, hyphens, or underscores.";
    }
    if (!(Number.isFinite(Number(width)) && Number(width) > 0)) {
      validationErrors.width = "Enter a width greater than 0 mm.";
    }
    if (!(Number.isFinite(Number(height)) && Number(height) > 0)) {
      validationErrors.height = "Enter a height greater than 0 mm.";
    }
    if (Object.keys(validationErrors).length > 0) {
      setFieldErrors(validationErrors);
      return;
    }

    // Only trust a plan made for exactly the size typed now (not a
    // debounced or previous one still on screen).
    const planIsCurrent =
      registered !== null ||
      (Number(width) === widthMm &&
        Number(height) === heightMm &&
        !preview.isPlaceholderData &&
        !preview.isFetching);

    const error = validate(planIsCurrent ? plan : undefined);
    if (error) {
      setFormError(error);
      return;
    }

    setSubmitting(true);

    try {
      let board = registered;

      if (board === null) {
        const created = await createBoard({
          board_id: boardId.trim(),
          board_name: boardName.trim(),
          width_mm: Number(width),
          height_mm: Number(height),
        });
        board = { id: created.board_id, plan: created.scan_plan };
        setRegistered(board);
        await queryClient.invalidateQueries({ queryKey: ["boards"] });
      }

      let failed = 0;

      for (const region of board.plan.regions) {
        const regionNo = region.region_no;

        if (statusOf(regionNo).state === "done") continue;

        const selection = selections[regionNo];

        if (!selection) {
          failed += 1;
          setStatus(regionNo, { state: "error", message: "Choose an image." });
          continue;
        }

        setStatus(regionNo, { state: "uploading" });

        try {
          await uploadReference({
            board_id: board.id,
            region_no: regionNo,
            file: selection.file,
          });
          setStatus(regionNo, { state: "done" });
        } catch (uploadError) {
          failed += 1;
          setStatus(regionNo, {
            state: "error",
            message:
              uploadError instanceof Error ? uploadError.message : "Upload failed",
          });
        }
      }

      await queryClient.invalidateQueries({ queryKey: ["boards"] });

      if (failed > 0) {
        setFormError(
          `PCB ${board.id} is registered, but ${failed} reference image(s) failed to upload. Fix them and press "Retry failed uploads".`
        );
        return;
      }

      setSuccessId(board.id);
      resetForm();
    } catch (createError) {
      if (createError instanceof ApiError && createError.status === 409) {
        setFieldErrors({
          boardId: `PCB ID "${boardId}" is already registered. Choose another ID.`,
        });
      } else {
        setFormError(
          createError instanceof Error
            ? createError.message
            : "Registration failed."
        );
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        icon={PlusCircle}
        title="PCB Registration"
        description="Register a PCB and upload a golden reference image for each camera position. The number of images depends on the board's size."
      />

      {successId && (
        <div className="flex items-start gap-3 rounded-xl border border-decision-pass/30 bg-decision-pass/10 p-4 text-sm text-decision-pass">
          <CheckCircle2 className="h-5 w-5 shrink-0" />
          <p>PCB {successId} registered with all reference images.</p>
        </div>
      )}

      <Card className="w-full max-w-4xl">
        <CardHeader>
          <CardTitle className="text-base">New PCB</CardTitle>
        </CardHeader>

        <CardContent>
          <form
            onSubmit={handleSubmit}
            className="space-y-6"
            noValidate
            aria-label="Register a PCB"
          >
            <FieldGroup className="grid gap-4 sm:grid-cols-2">
              <Field data-invalid={Boolean(fieldErrors.boardName)}>
                <FieldLabel htmlFor="board-name">PCB Name</FieldLabel>
                <Input
                  id="board-name"
                  required
                  disabled={boardLocked}
                  aria-invalid={Boolean(fieldErrors.boardName)}
                  value={boardName}
                  onChange={(e) => {
                    setBoardName(e.target.value);
                    clearFieldError("boardName");
                  }}
                  placeholder="Enter PCB name"
                  className="h-10 sm:h-8"
                />
                <FieldError>{fieldErrors.boardName}</FieldError>
              </Field>

              <Field data-invalid={Boolean(fieldErrors.boardId)}>
                <FieldLabel htmlFor="board-id">PCB ID</FieldLabel>
                <Input
                  id="board-id"
                  required
                  disabled={boardLocked}
                  aria-invalid={Boolean(fieldErrors.boardId)}
                  value={boardId}
                  onChange={(e) => {
                    setBoardId(e.target.value);
                    clearFieldError("boardId");
                  }}
                  placeholder="PCB-001"
                  autoCapitalize="characters"
                  autoComplete="off"
                  className="h-10 sm:h-8"
                />
                <FieldError>{fieldErrors.boardId}</FieldError>
              </Field>
            </FieldGroup>

            <FieldGroup className="grid grid-cols-2 gap-4">
              <Field data-invalid={Boolean(fieldErrors.width)}>
                <FieldLabel htmlFor="width">
                  Width (mm, along camera travel)
                </FieldLabel>
                <Input
                  id="width"
                  required
                  disabled={boardLocked}
                  aria-invalid={Boolean(fieldErrors.width)}
                  type="number"
                  inputMode="decimal"
                  min="0.1"
                  step="0.1"
                  value={width}
                  onChange={(e) => {
                    setWidth(e.target.value);
                    clearFieldError("width");
                  }}
                  className="h-10 sm:h-8"
                />
                <FieldError>{fieldErrors.width}</FieldError>
              </Field>

              <Field data-invalid={Boolean(fieldErrors.height)}>
                <FieldLabel htmlFor="height">Height (mm)</FieldLabel>
                <Input
                  id="height"
                  required
                  disabled={boardLocked}
                  aria-invalid={Boolean(fieldErrors.height)}
                  type="number"
                  inputMode="decimal"
                  min="0.1"
                  step="0.1"
                  value={height}
                  onChange={(e) => {
                    setHeight(e.target.value);
                    clearFieldError("height");
                  }}
                  className="h-10 sm:h-8"
                />
                <FieldError>{fieldErrors.height}</FieldError>
              </Field>
            </FieldGroup>

            <div>
              <p className="text-sm font-medium">Scan plan</p>

              <div className="mt-2">
                {!sizeEntered && !registered ? (
                  <p className="text-xs text-muted-foreground">
                    Enter the board size to see how many images it needs.
                  </p>
                ) : preview.isError && !registered ? (
                  <ErrorState error={preview.error} />
                ) : plan ? (
                  <ScanPlanPreview plan={plan} />
                ) : (
                  <Loading label="Planning scan..." />
                )}
              </div>
            </div>

            {plan && (
              <div>
                <p className="text-sm font-medium">Golden reference images</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  One defect-free image per camera position (JPG, PNG or WEBP,
                  max 15 MB), showing the window given on each tile.
                </p>

                <div className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
                  {plan.regions.map((region) => (
                    <ReferenceUpload
                      key={region.region_no}
                      region={region}
                      selection={selections[region.region_no] ?? null}
                      onSelect={(selection) => {
                        setSelections((current) => {
                          const next = { ...current };
                          if (selection) next[region.region_no] = selection;
                          else delete next[region.region_no];
                          return next;
                        });
                        setStatus(region.region_no, idle);
                      }}
                      status={statusOf(region.region_no)}
                      disabled={submitting}
                    />
                  ))}
                </div>
              </div>
            )}

            {formError && <ErrorState error={new Error(formError)} />}

            <div className="flex flex-col gap-3 sm:flex-row">
              <Button
                type="submit"
                disabled={submitting}
                className="h-10 w-full sm:w-auto sm:min-w-48"
              >
                {submitting
                  ? "Registering..."
                  : registered
                    ? "Retry failed uploads"
                    : "Register PCB"}
              </Button>

              {registered && !submitting && (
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
              const complete = board.reference_regions.length >= board.total_regions;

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
                      {board.width_mm} × {board.height_mm} mm ·{" "}
                      {board.total_regions} camera position
                      {board.total_regions === 1 ? "" : "s"} · registered{" "}
                      {formatDate(board.created_at)}
                    </p>
                  </div>
                  <span
                    className={`text-xs font-medium ${
                      complete ? "text-decision-pass" : "text-decision-review"
                    }`}
                  >
                    {board.reference_regions.length}/{board.total_regions} references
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
