"use client";

import Image from "next/image";
import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ScanSearch } from "lucide-react";

import { registerFromGolden } from "@/lib/api";
import { useGoldenAnalysis } from "@/hooks/use-inspection";
import { useDebounced } from "@/hooks/use-debounced";
import type { GoldenReport, GoldenUpload, ScaleSource } from "@/types/board";
import {
  ACCEPTED_EXTENSIONS,
  validateImageFile,
} from "@/components/registration/ReferenceUpload";
import { ScanPlanPreview } from "@/components/registration/ScanPlanPreview";
import { ErrorState, Loading } from "@/components/dashboard/QueryState";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field";

export interface Registered {
  boardId: string;
  boardName: string;
  /** false: the machine measures the size on the first board. */
  sizeKnown: boolean;
  warnings: string[];
}

const SCALE_SOURCES: Record<ScaleSource, string> = {
  user_dimensions: "from the width and height you entered",
  user_width: "height measured from the image, using the width you entered",
  user_height: "width measured from the image, using the height you entered",
  file_dpi: "measured from the scanner resolution stored in the file",
  machine: "measured by the machine's camera",
};

function mm([width, height]: [number, number]): string {
  return `${width.toFixed(0)} × ${height.toFixed(0)} mm`;
}

function positive(value: number): number | undefined {
  return Number.isFinite(value) && value > 0 ? value : undefined;
}

/**
 * Registration from one whole-board golden image of any pixel size. The
 * backend finds the board in the image and extracts the features
 * identification compares new boards with. Pixels have no physical
 * size, so the board's size comes from a typed side or a scanner's dpi
 * when given, otherwise from the machine's calibrated camera on the
 * first board of the design; the per-camera-position references are cut
 * from the image once the size is known. The PCB ID is assigned by the
 * backend.
 */
export function GoldenRegistration({
  onRegistered,
}: {
  onRegistered: (registered: Registered) => void;
}) {
  const queryClient = useQueryClient();

  const [boardName, setBoardName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [width, setWidth] = useState("");
  const [height, setHeight] = useState("");
  const [nameError, setNameError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // Remounts the file input to clear it after registering.
  const [inputKey, setInputKey] = useState(0);

  const widthMm = useDebounced(positive(Number(width)), 400);
  const heightMm = useDebounced(positive(Number(height)), 400);

  const upload: GoldenUpload | null = file
    ? { file, width_mm: widthMm, height_mm: heightMm }
    : null;
  const fileKey = file ? `${file.name}:${file.size}:${file.lastModified}` : "";

  const analysis = useGoldenAnalysis(upload, fileKey);
  const report = analysis.data;
  // A report for exactly this file and these sizes (not the last one
  // kept on screen while the new one loads).
  const current = Boolean(report) && !analysis.isPlaceholderData && !analysis.isFetching;

  function chooseFile(next: File | null) {
    setSubmitError(null);
    if (next === null) {
      setFile(null);
      setFileError(null);
      return;
    }
    const error = validateImageFile(next);
    setFileError(error);
    setFile(error ? null : next);
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitError(null);

    const name = boardName.trim();
    if (!name) {
      setNameError("Enter a PCB name.");
      return;
    }
    if (!upload || !report?.ready || !current) return;

    setSubmitting(true);

    try {
      const created = await registerFromGolden({ ...upload, board_name: name });
      await queryClient.invalidateQueries({ queryKey: ["boards"] });
      onRegistered({
        boardId: created.board_id,
        boardName: created.board_name,
        sizeKnown: created.size_status !== "awaiting_machine",
        warnings: created.warnings,
      });
      setBoardName("");
      setFile(null);
      setWidth("");
      setHeight("");
      setInputKey((key) => key + 1);
      queryClient.removeQueries({ queryKey: ["golden-analysis"] });
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : "Registration failed.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-6" noValidate aria-label="Register a PCB from its golden image">
      <FieldGroup className="grid gap-4 sm:grid-cols-2">
        <Field data-invalid={Boolean(nameError)}>
          <FieldLabel htmlFor="golden-name">PCB Name</FieldLabel>
          <Input
            id="golden-name"
            required
            disabled={submitting}
            aria-invalid={Boolean(nameError)}
            value={boardName}
            onChange={(e) => {
              setBoardName(e.target.value);
              setNameError(null);
            }}
            placeholder="Enter PCB name"
            className="h-10 sm:h-8"
          />
          <FieldError>{nameError}</FieldError>
        </Field>

        <Field data-invalid={Boolean(fileError)}>
          <FieldLabel htmlFor="golden-file">Golden reference image</FieldLabel>
          <Input
            key={inputKey}
            id="golden-file"
            type="file"
            accept={ACCEPTED_EXTENSIONS.join(",")}
            disabled={submitting}
            aria-invalid={Boolean(fileError)}
            onChange={(e) => chooseFile(e.target.files?.[0] ?? null)}
            className="h-10 cursor-pointer sm:h-8"
          />
          <FieldDescription>
            A defect-free board, any image size, cropped to its outline or on
            a plain contrasting background. Width is the image&apos;s
            horizontal side.
          </FieldDescription>
          <FieldError>{fileError}</FieldError>
        </Field>
      </FieldGroup>

      <FieldGroup className="grid gap-4 sm:grid-cols-2">
        <Field>
          <FieldLabel htmlFor="golden-width">Width (mm, optional)</FieldLabel>
          <Input
            id="golden-width"
            type="number"
            inputMode="decimal"
            min="0.1"
            step="0.1"
            disabled={submitting}
            value={width}
            onChange={(e) => setWidth(e.target.value)}
            placeholder="Measured by the machine"
            className="h-10 sm:h-8"
          />
        </Field>
        <Field>
          <FieldLabel htmlFor="golden-height">Height (mm, optional)</FieldLabel>
          <Input
            id="golden-height"
            type="number"
            inputMode="decimal"
            min="0.1"
            step="0.1"
            disabled={submitting}
            value={height}
            onChange={(e) => setHeight(e.target.value)}
            placeholder="Measured by the machine"
            className="h-10 sm:h-8"
          />
        </Field>
      </FieldGroup>

      <p className="text-xs text-muted-foreground">
        The size is optional. An image&apos;s pixels have no physical size, so
        if you leave it empty the machine measures the board with its
        calibrated camera when the first board of this design passes through,
        and sets up its camera positions and golden references then. If you
        know one side, enter it and the other is measured from the image.
      </p>

      {file && (
        <AnalysisPanel
          report={report}
          loading={analysis.isLoading}
          refreshing={Boolean(report) && !current}
          error={analysis.isError ? analysis.error : null}
        />
      )}

      {submitError && <ErrorState error={new Error(submitError)} />}

      <Button
        type="submit"
        disabled={submitting || !report?.ready || !current}
        className="h-10 w-full sm:w-auto sm:min-w-48"
      >
        {submitting ? "Registering..." : "Register PCB"}
      </Button>
    </form>
  );
}

function AnalysisPanel({
  report,
  loading,
  refreshing,
  error,
}: {
  report: GoldenReport | undefined;
  loading: boolean;
  refreshing: boolean;
  error: Error | null;
}) {
  if (loading) return <Loading label="Finding the board in the image..." />;
  if (error) return <ErrorState error={error} />;
  if (!report) return null;

  const { analysis, features } = report;

  return (
    <div
      className={`space-y-4 rounded-xl border border-white/7 bg-black/20 p-3 sm:p-4 ${
        refreshing ? "opacity-60" : ""
      }`}
      aria-busy={refreshing}
    >
      <p className="flex items-center gap-2 text-sm font-medium">
        <ScanSearch className="size-4" /> What the machine found
      </p>

      <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="relative h-44 w-full overflow-hidden rounded-lg border border-white/7 bg-black/40">
          <Image
            src={report.board_preview}
            alt="The board as found in the image, straightened"
            fill
            unoptimized
            className="object-contain"
          />
        </div>

        <dl className="grid grid-cols-2 content-start gap-x-4 gap-y-2 text-xs">
          <div className="col-span-2">
            <dt className="text-muted-foreground">Board size</dt>
            <dd className="text-sm font-semibold tabular-nums">
              {analysis.measured && analysis.width_mm !== null && analysis.height_mm !== null
                ? `${analysis.width_mm.toFixed(2)} × ${analysis.height_mm.toFixed(2)} mm`
                : "Measured by the machine on the first board"}
            </dd>
            <dd className="text-muted-foreground">
              {analysis.scale_source
                ? SCALE_SOURCES[analysis.scale_source]
                : `proportions ${analysis.aspect.toFixed(3)} : 1 (width : height), checked on every board`}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">Board in image</dt>
            <dd>
              {analysis.located_by === "cropped"
                ? "Image is the board"
                : `Found on background${
                    Math.abs(analysis.angle_deg) > 0.2
                      ? `, straightened ${analysis.angle_deg.toFixed(1)}°`
                      : ""
                  }`}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">Board pixels</dt>
            <dd className="tabular-nums">
              {analysis.board_px[0]} × {analysis.board_px[1]}
              {analysis.px_per_mm !== null && ` (${analysis.px_per_mm.toFixed(1)} px/mm)`}
            </dd>
          </div>
          {!analysis.measured && (
            <div className="col-span-2">
              <dt className="text-muted-foreground">Image detail</dt>
              <dd>
                Enough for a board up to {mm(report.max_inspectable_mm)}; full
                inspection detail up to {mm(report.full_detail_mm)}
              </dd>
            </div>
          )}
          {features && (
            <div className="col-span-2">
              <dt className="text-muted-foreground">Identification features</dt>
              <dd>
                {features.layout_keypoints} layout features
                {features.distinctive ? " · distinctive" : " · few: may be hard to tell apart"}
              </dd>
            </div>
          )}
        </dl>
      </div>

      {report.warnings.length > 0 && (
        <ul className="space-y-1.5">
          {report.warnings.map((warning) => (
            <li key={warning} className="flex items-start gap-2 text-xs text-decision-review">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              {warning}
            </li>
          ))}
        </ul>
      )}

      {report.similar_designs.length > 0 && (
        <div className="text-xs">
          <p className="text-muted-foreground">Resembles registered designs:</p>
          <ul className="mt-1 space-y-0.5">
            {report.similar_designs.map((design) => (
              <li key={design.board_id}>
                {design.board_id} · {design.board_name} · score {design.score.toFixed(2)}
                {design.likely_same_design && (
                  <span className="text-decision-review"> · likely the same design</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {report.plan_error && <ErrorState error={new Error(report.plan_error)} />}

      {report.size_status === "awaiting_machine" && (
        <p className="text-xs text-muted-foreground">
          The camera positions and the golden reference for each are set up from
          this image when the machine has measured the first board of this design.
        </p>
      )}

      {report.scan_plan && (
        <div className="space-y-2">
          <p className="text-xs text-muted-foreground">
            Golden references are cut from the image for each camera position:
          </p>
          <ScanPlanPreview plan={report.scan_plan} />
        </div>
      )}
    </div>
  );
}
