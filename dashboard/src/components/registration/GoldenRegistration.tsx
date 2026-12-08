"use client";

import Image from "next/image";
import { useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ScanSearch, XCircle } from "lucide-react";

import { registerFromGolden } from "@/lib/api";
import { useGoldenAnalysis } from "@/hooks/use-inspection";
import { useDebounced } from "@/hooks/use-debounced";
import type { GoldenAnalysis, GoldenReport, GoldenUpload } from "@/types/board";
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
  widthMm: number;
  heightMm: number;
  totalRegions: number;
  warnings: string[];
}

/** The backend's minimum image detail (processing.min_px_per_mm). */
const MIN_PX_PER_MM = 20;
const MAX_DESCRIPTION = 500;

/** A plain decimal number: 68, 68.6 or .5; no sign, exponent or spaces. */
const DECIMAL = /^(\d+(\.\d+)?|\.\d+)$/;

/**
 * A typed board side in mm: its value, or why it is not valid. The
 * backend checks the same (and the board's proportions); this only spares
 * a request for a value it would refuse.
 */
export function parseDimension(
  text: string,
  side: "width" | "height"
): { value?: number; error?: string } {
  const trimmed = text.trim();
  if (!trimmed) return { error: `Enter the board's ${side} in mm.` };
  if (!DECIMAL.test(trimmed)) return { error: "Enter a number in mm, such as 68.6." };
  const value = Number(trimmed);
  if (!Number.isFinite(value) || value <= 0) {
    return { error: `The ${side} must be greater than 0 mm.` };
  }
  return { value };
}

/** Keeps only digits and the first decimal point while typing. */
function decimalOnly(text: string): string {
  const cleaned = text.replace(/[^\d.]/g, "");
  const dot = cleaned.indexOf(".");
  return dot < 0 ? cleaned : cleaned.slice(0, dot + 1) + cleaned.slice(dot + 1).replace(/\./g, "");
}

/** An object URL for the chosen file, released when it changes. */
function useObjectUrl(file: File | null): string | null {
  const url = useMemo(() => (file ? URL.createObjectURL(file) : null), [file]);

  useEffect(() => {
    return () => {
      if (url) URL.revokeObjectURL(url);
    };
  }, [url]);

  return url;
}

/**
 * Registration of a PCB design from one whole-board golden image and its
 * physical width and height in mm. The image is analysed as soon as the
 * size is valid: the backend finds the board (its outline is drawn on the
 * image), checks its proportions against the size (3 % allowed) and its
 * detail (20 px/mm). The operator confirms the outline before the design
 * is registered; the PCB ID is assigned by the backend.
 */
export function GoldenRegistration({
  onRegistered,
}: {
  onRegistered: (registered: Registered) => void;
}) {
  const queryClient = useQueryClient();

  const [boardName, setBoardName] = useState("");
  const [description, setDescription] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [width, setWidth] = useState("");
  const [height, setHeight] = useState("");
  // Errors show once a field was left or a submit was tried.
  const [touched, setTouched] = useState({ name: false, width: false, height: false });
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // The analysis the operator confirmed (file and size), if any.
  const [confirmedKey, setConfirmedKey] = useState<string | null>(null);
  // Remounts the file input to clear it.
  const [inputKey, setInputKey] = useState(0);

  const name = boardName.trim();
  const nameError = name ? null : "Enter a PCB name.";
  const widthCheck = parseDimension(width, "width");
  const heightCheck = parseDimension(height, "height");

  const widthMm = useDebounced(widthCheck.value, 400);
  const heightMm = useDebounced(heightCheck.value, 400);

  const fileKey = file ? `${file.name}:${file.size}:${file.lastModified}` : "";
  const upload: GoldenUpload | null =
    file && widthMm !== undefined && heightMm !== undefined
      ? { file, width_mm: widthMm, height_mm: heightMm }
      : null;
  const analysisKey = upload ? `${fileKey}|${widthMm}|${heightMm}` : null;

  const imageUrl = useObjectUrl(file);
  const analysis = useGoldenAnalysis(upload, fileKey);
  const report = analysis.data;
  // A report for exactly this file and these sizes, and the sizes as
  // typed now (not one kept on screen while a new one loads).
  const current =
    Boolean(report) &&
    !analysis.isPlaceholderData &&
    !analysis.isFetching &&
    !analysis.isError &&
    widthMm === widthCheck.value &&
    heightMm === heightCheck.value;
  const confirmed = analysisKey !== null && confirmedKey === analysisKey;

  const canRegister =
    !submitting &&
    !nameError &&
    !widthCheck.error &&
    !heightCheck.error &&
    Boolean(report?.ready) &&
    current &&
    confirmed;

  function chooseFile(next: File | null) {
    setSubmitError(null);
    setConfirmedKey(null);
    if (next === null) {
      setFile(null);
      setFileError(null);
      return;
    }
    const error = validateImageFile(next);
    setFileError(error);
    setFile(error ? null : next);
  }

  function chooseAnotherImage() {
    chooseFile(null);
    setInputKey((key) => key + 1);
    queryClient.removeQueries({ queryKey: ["golden-analysis"] });
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitError(null);
    setTouched({ name: true, width: true, height: true });

    if (!file) setFileError((error) => error ?? "Choose the golden reference image.");
    if (!canRegister || !upload) return;

    setSubmitting(true);

    try {
      const created = await registerFromGolden({
        ...upload,
        board_name: name,
        description: description.trim() || undefined,
      });
      await queryClient.invalidateQueries({ queryKey: ["boards"] });
      onRegistered({
        boardId: created.board_id,
        boardName: created.board_name,
        widthMm: created.width_mm,
        heightMm: created.height_mm,
        totalRegions: created.total_regions,
        warnings: created.warnings,
      });
      setBoardName("");
      setDescription("");
      setWidth("");
      setHeight("");
      setTouched({ name: false, width: false, height: false });
      chooseAnotherImage();
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : "Registration failed.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-6" noValidate aria-label="Register a PCB from its golden image">
      <FieldGroup className="grid gap-4 sm:grid-cols-2">
        <Field data-invalid={touched.name && Boolean(nameError)}>
          <FieldLabel htmlFor="golden-name">PCB name</FieldLabel>
          <Input
            id="golden-name"
            required
            disabled={submitting}
            aria-invalid={touched.name && Boolean(nameError)}
            value={boardName}
            onChange={(e) => setBoardName(e.target.value)}
            onBlur={() => setTouched((t) => ({ ...t, name: true }))}
            placeholder="Enter PCB name"
            className="h-10 sm:h-8"
          />
          <FieldError>{touched.name ? nameError : null}</FieldError>
        </Field>

        <Field>
          <FieldLabel htmlFor="golden-description">Description (optional)</FieldLabel>
          <Input
            id="golden-description"
            disabled={submitting}
            maxLength={MAX_DESCRIPTION}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Revision, customer, notes"
            className="h-10 sm:h-8"
          />
        </Field>
      </FieldGroup>

      <FieldGroup className="grid gap-4 sm:grid-cols-2">
        <Field data-invalid={touched.width && Boolean(widthCheck.error)}>
          <FieldLabel htmlFor="golden-width">PCB width (mm)</FieldLabel>
          <Input
            id="golden-width"
            type="text"
            inputMode="decimal"
            autoComplete="off"
            required
            disabled={submitting}
            aria-invalid={touched.width && Boolean(widthCheck.error)}
            value={width}
            onChange={(e) => {
              setWidth(decimalOnly(e.target.value));
              setConfirmedKey(null);
            }}
            onBlur={() => setTouched((t) => ({ ...t, width: true }))}
            placeholder="e.g. 68.6"
            className="h-10 sm:h-8"
          />
          <FieldDescription>Along the image&apos;s horizontal side.</FieldDescription>
          <FieldError>{touched.width ? widthCheck.error : null}</FieldError>
        </Field>
        <Field data-invalid={touched.height && Boolean(heightCheck.error)}>
          <FieldLabel htmlFor="golden-height">PCB height (mm)</FieldLabel>
          <Input
            id="golden-height"
            type="text"
            inputMode="decimal"
            autoComplete="off"
            required
            disabled={submitting}
            aria-invalid={touched.height && Boolean(heightCheck.error)}
            value={height}
            onChange={(e) => {
              setHeight(decimalOnly(e.target.value));
              setConfirmedKey(null);
            }}
            onBlur={() => setTouched((t) => ({ ...t, height: true }))}
            placeholder="e.g. 53.3"
            className="h-10 sm:h-8"
          />
          <FieldDescription>Along the image&apos;s vertical side.</FieldDescription>
          <FieldError>{touched.height ? heightCheck.error : null}</FieldError>
        </Field>
      </FieldGroup>

      <Field data-invalid={Boolean(fileError)}>
        <FieldLabel htmlFor="golden-file">Golden reference image</FieldLabel>
        <Input
          key={inputKey}
          id="golden-file"
          type="file"
          required
          accept={ACCEPTED_EXTENSIONS.join(",")}
          disabled={submitting}
          aria-invalid={Boolean(fileError)}
          onChange={(e) => chooseFile(e.target.files?.[0] ?? null)}
          className="h-10 cursor-pointer sm:h-8"
        />
        <FieldDescription>
          The whole defect-free board, photographed straight on, on a plain
          contrasting background or cropped to its outline. It must show at
          least {MIN_PX_PER_MM} px per mm: a 68.6 mm wide board at least{" "}
          {Math.ceil(68.6 * MIN_PX_PER_MM)} px wide.
        </FieldDescription>
        <FieldError>{fileError}</FieldError>
      </Field>

      {file && !upload && (
        <p className="text-xs text-muted-foreground">
          Enter the width and height to check the image against them.
        </p>
      )}

      {upload && (
        <AnalysisPanel
          imageUrl={imageUrl}
          report={report}
          loading={analysis.isLoading || (analysis.isFetching && !report)}
          refreshing={Boolean(report) && !current && !analysis.isError}
          error={analysis.isError ? analysis.error : null}
          confirmed={confirmed}
          onConfirm={(value) => setConfirmedKey(value && analysisKey ? analysisKey : null)}
          onChooseAnother={chooseAnotherImage}
          disabled={submitting}
        />
      )}

      {submitError && <ErrorState error={new Error(submitError)} />}

      <Button
        type="submit"
        disabled={!canRegister}
        className="h-10 w-full sm:w-auto sm:min-w-48"
      >
        {submitting ? "Registering..." : "Register PCB"}
      </Button>
    </form>
  );
}

function AnalysisPanel({
  imageUrl,
  report,
  loading,
  refreshing,
  error,
  confirmed,
  onConfirm,
  onChooseAnother,
  disabled,
}: {
  imageUrl: string | null;
  report: GoldenReport | undefined;
  loading: boolean;
  refreshing: boolean;
  error: Error | null;
  confirmed: boolean;
  onConfirm: (confirmed: boolean) => void;
  onChooseAnother: () => void;
  disabled: boolean;
}) {
  const chooseAnother = (
    <Button type="button" variant="outline" onClick={onChooseAnother} disabled={disabled}>
      Choose another image
    </Button>
  );

  if (loading) return <Loading label="Finding the board in the image..." />;
  if (error) {
    return (
      <div className="space-y-3 rounded-xl border border-decision-fail/30 bg-decision-fail/10 p-3 sm:p-4">
        <p className="flex items-start gap-2 text-sm text-decision-fail">
          <XCircle className="mt-0.5 size-4 shrink-0" />
          <span>{error.message}</span>
        </p>
        <p className="text-xs text-muted-foreground">
          Check the width and height, or upload another image of the board.
        </p>
        {chooseAnother}
      </div>
    );
  }
  if (!report) return null;

  const { analysis, features } = report;

  return (
    <div
      className={`space-y-4 rounded-xl border border-foreground/7 bg-muted/50 p-3 sm:p-4 ${
        refreshing ? "opacity-60" : ""
      }`}
      aria-busy={refreshing}
    >
      <p className="flex items-center gap-2 text-sm font-medium">
        <ScanSearch className="size-4" /> Check what the machine found
      </p>

      <div className="grid gap-4 md:grid-cols-2">
        <figure className="space-y-1.5">
          {imageUrl && <BoundaryOverlay imageUrl={imageUrl} analysis={analysis} />}
          <figcaption className="text-xs text-muted-foreground">
            Your image; the outline is the board as detected
            {analysis.located_by === "cropped" ? " (the whole image)" : ""}.
          </figcaption>
        </figure>
        <figure className="space-y-1.5">
          <div className="relative h-48 w-full overflow-hidden rounded-lg border border-foreground/7 bg-muted/70">
            <Image
              src={report.board_preview}
              alt="The board as found in the image, straightened"
              fill
              unoptimized
              className="object-contain"
            />
          </div>
          <figcaption className="text-xs text-muted-foreground">
            The board cut out and straightened
            {Math.abs(analysis.angle_deg) > 0.2
              ? ` (turned ${analysis.angle_deg.toFixed(1)}°)`
              : ""}
            .
          </figcaption>
        </figure>
      </div>

      <Checks analysis={analysis} />

      {features && (
        <p className="text-xs text-muted-foreground">
          {features.layout_keypoints} layout features for identification
          {features.distinctive ? "" : ": few, so this design may be hard to tell apart"}.
        </p>
      )}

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

      {report.scan_plan && (
        <div className="space-y-2">
          <p className="text-xs text-muted-foreground">
            A golden reference is cut from the image for each camera position:
          </p>
          <ScanPlanPreview plan={report.scan_plan} />
        </div>
      )}

      {report.ready && (
        <div className="flex flex-col gap-3 border-t border-foreground/7 pt-3 sm:flex-row sm:items-center sm:justify-between">
          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-1 size-4 accent-primary"
              checked={confirmed}
              disabled={disabled || refreshing}
              onChange={(e) => onConfirm(e.target.checked)}
            />
            <span>
              The outline covers the whole board, and only the board.
              <span className="block text-xs text-muted-foreground">
                Required to register. If it does not, choose another image.
              </span>
            </span>
          </label>
          {chooseAnother}
        </div>
      )}
    </div>
  );
}

/** The uploaded image with the detected board outline drawn on it. */
function BoundaryOverlay({ imageUrl, analysis }: { imageUrl: string; analysis: GoldenAnalysis }) {
  const [width, height] = analysis.image_px;
  const corners =
    analysis.corners_px.length === 4
      ? analysis.corners_px
      : [
          [0, 0],
          [width, 0],
          [width, height],
          [0, height],
        ];
  const points = corners.map(([x, y]) => `${x},${y}`).join(" ");

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="h-48 w-full rounded-lg border border-foreground/7 bg-muted/70"
      role="img"
      aria-label={`Detected board outline, ${analysis.board_px[0]} × ${analysis.board_px[1]} px`}
    >
      <image href={imageUrl} width={width} height={height} />
      <polygon
        points={points}
        fill="rgb(34 197 94 / 0.12)"
        stroke="rgb(34 197 94)"
        strokeWidth={3}
        vectorEffect="non-scaling-stroke"
      />
      {corners.map(([x, y]) => (
        <circle key={`${x},${y}`} cx={x} cy={y} r={Math.max(width, height) / 120} fill="rgb(34 197 94)" />
      ))}
    </svg>
  );
}

function Pass({ ok }: { ok: boolean }) {
  return ok ? (
    <CheckCircle2 className="size-3.5 text-decision-pass" aria-label="passed" />
  ) : (
    <AlertTriangle className="size-3.5 text-decision-review" aria-label="lower detail" />
  );
}

/** Pixel size, proportions and detail, against the typed size. */
function Checks({ analysis }: { analysis: GoldenAnalysis }) {
  const [wPx, hPx] = analysis.board_px;
  const pcbRatio =
    analysis.width_mm && analysis.height_mm ? analysis.width_mm / analysis.height_mm : null;
  const xOk = (analysis.px_per_mm_x ?? 0) >= MIN_PX_PER_MM;
  const yOk = (analysis.px_per_mm_y ?? 0) >= MIN_PX_PER_MM;

  return (
    <dl className="grid gap-x-4 gap-y-3 text-xs sm:grid-cols-3">
      <div>
        <dt className="text-muted-foreground">Board in the image</dt>
        <dd className="text-sm font-semibold tabular-nums">
          {wPx} × {hPx} px
        </dd>
        <dd className="text-muted-foreground">
          {analysis.located_by === "cropped" ? "image taken as the board" : "found on its background"}
        </dd>
      </div>
      <div>
        <dt className="text-muted-foreground">Proportions (width ÷ height)</dt>
        <dd className="flex items-center gap-1.5 text-sm font-semibold tabular-nums">
          <Pass ok />
          image {analysis.image_ratio.toFixed(3)} · PCB {pcbRatio?.toFixed(3) ?? "–"}
        </dd>
        <dd className="text-muted-foreground">
          {analysis.aspect_error_percent?.toFixed(2) ?? "–"}% apart, up to{" "}
          {analysis.aspect_tolerance_percent}% allowed
        </dd>
      </div>
      <div>
        <dt className="text-muted-foreground">Image detail</dt>
        <dd className="flex items-center gap-1.5 text-sm font-semibold tabular-nums">
          <Pass ok={xOk && yOk} />
          {analysis.px_per_mm_x?.toFixed(1)} × {analysis.px_per_mm_y?.toFixed(1)} px/mm
        </dd>
        <dd className="text-muted-foreground">
          width × height, at least {MIN_PX_PER_MM} px/mm needed
        </dd>
      </div>
    </dl>
  );
}
