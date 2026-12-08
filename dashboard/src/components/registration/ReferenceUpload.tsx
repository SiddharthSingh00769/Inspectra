"use client";

import { useEffect, useMemo, useState } from "react";
import Image from "next/image";
import { CheckCircle2, Loader2, Upload, XCircle } from "lucide-react";

import type { ScanRegion } from "@/types/board";

export const ACCEPTED_EXTENSIONS = [".jpg", ".jpeg", ".png", ".webp"];
export const MAX_FILE_SIZE = 15 * 1024 * 1024; // matches the backend limit

export type UploadState =
  | { state: "idle" }
  | { state: "uploading" }
  | { state: "done" }
  | { state: "error"; message: string };

/** A chosen reference image and its pixel size. */
export interface ImageSelection {
  file: File;
  width: number;
  height: number;
}

/** Returns an error message, or null if the file type and size are fine. */
export function validateImageFile(file: File): string | null {
  const name = file.name.toLowerCase();

  if (!ACCEPTED_EXTENSIONS.some((ext) => name.endsWith(ext))) {
    return "Use a JPG, PNG or WEBP image.";
  }

  if (file.size > MAX_FILE_SIZE) {
    return "Image must be 15 MB or smaller.";
  }

  return null;
}

/** Returns an error message if the image is too small for the region. */
export function validateImageSize(
  selection: ImageSelection,
  region: ScanRegion
): string | null {
  if (
    selection.width < region.min_width_px ||
    selection.height < region.min_height_px
  ) {
    return `Image is ${selection.width}×${selection.height} px; region ${region.region_no} needs at least ${region.min_width_px}×${region.min_height_px} px.`;
  }

  return null;
}

async function readImageSize(file: File): Promise<{ width: number; height: number }> {
  const bitmap = await createImageBitmap(file);
  const size = { width: bitmap.width, height: bitmap.height };
  bitmap.close();
  return size;
}

interface ReferenceUploadProps {
  region: ScanRegion;
  selection: ImageSelection | null;
  onSelect: (selection: ImageSelection | null) => void;
  status: UploadState;
  disabled?: boolean;
}

export function ReferenceUpload({
  region,
  selection,
  onSelect,
  status,
  disabled = false,
}: ReferenceUploadProps) {
  const [fileError, setFileError] = useState<string | null>(null);

  const file = selection?.file ?? null;

  const previewUrl = useMemo(
    () => (file ? URL.createObjectURL(file) : null),
    [file]
  );

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  // The plan can change after a file was chosen (board size edited).
  const sizeError = selection ? validateImageSize(selection, region) : null;

  const inputId = `reference-${region.region_no}`;
  const locked = disabled || status.state === "done" || status.state === "uploading";
  const hasError = status.state === "error" || Boolean(fileError || sizeError);

  return (
    <div
      className={`rounded-xl border-2 border-dashed p-3 sm:p-4 ${
        status.state === "done"
          ? "border-decision-pass/40 bg-decision-pass/8"
          : hasError
            ? "border-decision-fail/40 bg-decision-fail/8"
            : "border-foreground/12 bg-foreground/2 hover:border-primary/40"
      }`}
    >
      <div className="mb-1 flex items-center justify-between gap-2">
        <p className="text-sm font-semibold">Region {region.region_no}</p>
        <StatusIcon status={status} />
      </div>

      <p className="mb-3 text-xs text-muted-foreground">
        Camera at {region.x_mm.toFixed(2)} mm · covers{" "}
        {region.x_mm.toFixed(1)}–{(region.x_mm + region.width_mm).toFixed(1)} mm
      </p>

      <label
        htmlFor={inputId}
        className={`relative flex aspect-video w-full flex-col items-center justify-center overflow-hidden rounded-md bg-muted text-center ${
          locked ? "cursor-default" : "cursor-pointer hover:bg-muted/70"
        }`}
      >
        {previewUrl ? (
          <Image
            src={previewUrl}
            alt={`Reference image for region ${region.region_no}`}
            fill
            unoptimized
            className="object-contain"
          />
        ) : (
          <>
            <Upload className="h-6 w-6 text-muted-foreground" />
            <span className="mt-2 px-2 text-xs text-muted-foreground">
              Tap to choose a defect-free image
            </span>
          </>
        )}
      </label>

      <input
        id={inputId}
        type="file"
        accept={ACCEPTED_EXTENSIONS.join(",")}
        className="sr-only"
        disabled={locked}
        onChange={async (event) => {
          const selected = event.target.files?.[0] ?? null;
          event.target.value = ""; // allow re-selecting the same file

          if (!selected) return;

          const error = validateImageFile(selected);

          if (error) {
            setFileError(error);
            onSelect(null);
            return;
          }

          try {
            const size = await readImageSize(selected);
            setFileError(null);
            onSelect({ file: selected, ...size });
          } catch {
            setFileError("This image could not be read.");
            onSelect(null);
          }
        }}
      />

      <p className="mt-2 truncate text-xs text-muted-foreground">
        {selection
          ? `${selection.file.name} · ${selection.width}×${selection.height} px`
          : `No file selected · min ${region.min_width_px}×${region.min_height_px} px`}
      </p>

      {(fileError || sizeError) && (
        <p className="mt-1 text-xs text-decision-fail">{fileError ?? sizeError}</p>
      )}
      {status.state === "error" && (
        <p className="mt-1 text-xs break-words text-decision-fail">{status.message}</p>
      )}
    </div>
  );
}

function StatusIcon({ status }: { status: UploadState }) {
  switch (status.state) {
    case "uploading":
      return <Loader2 className="h-4 w-4 animate-spin text-primary" aria-label="Uploading" />;
    case "done":
      return <CheckCircle2 className="h-4 w-4 text-decision-pass" aria-label="Uploaded" />;
    case "error":
      return <XCircle className="h-4 w-4 text-decision-fail" aria-label="Upload failed" />;
    default:
      return null;
  }
}
