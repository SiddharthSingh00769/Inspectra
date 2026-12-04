"use client";

import { useEffect, useMemo, useState } from "react";
import Image from "next/image";
import { CheckCircle2, Loader2, Upload, XCircle } from "lucide-react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export const ACCEPTED_EXTENSIONS = [".jpg", ".jpeg", ".png", ".webp"];
export const MAX_FILE_SIZE = 15 * 1024 * 1024; // matches the backend limit

export type UploadState =
  | { state: "idle" }
  | { state: "uploading" }
  | { state: "done" }
  | { state: "error"; message: string };

/** Returns an error message, or null if the file is acceptable. */
export function validateImage(file: File): string | null {
  const name = file.name.toLowerCase();

  if (!ACCEPTED_EXTENSIONS.some((ext) => name.endsWith(ext))) {
    return "Use a JPG, PNG or WEBP image.";
  }

  if (file.size > MAX_FILE_SIZE) {
    return "Image must be 15 MB or smaller.";
  }

  return null;
}

interface ReferenceUploadProps {
  regionNo: number;
  file: File | null;
  onFileChange: (file: File | null) => void;
  scanX: string;
  onScanXChange: (value: string) => void;
  status: UploadState;
  disabled?: boolean;
}

export function ReferenceUpload({
  regionNo,
  file,
  onFileChange,
  scanX,
  onScanXChange,
  status,
  disabled = false,
}: ReferenceUploadProps) {
  const [fileError, setFileError] = useState<string | null>(null);

  const previewUrl = useMemo(
    () => (file ? URL.createObjectURL(file) : null),
    [file]
  );

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  const inputId = `reference-${regionNo}`;
  const locked = disabled || status.state === "done" || status.state === "uploading";

  return (
    <div
      className={`rounded-xl border-2 border-dashed p-3 sm:p-4 ${
        status.state === "done"
          ? "border-green-300 bg-green-50/50"
          : status.state === "error"
            ? "border-red-300 bg-red-50/50"
            : ""
      }`}
    >
      <div className="mb-3 flex items-center justify-between gap-2">
        <p className="text-sm font-semibold">Region {regionNo}</p>
        <StatusIcon status={status} />
      </div>

      <label
        htmlFor={inputId}
        className={`relative flex aspect-video w-full flex-col items-center justify-center overflow-hidden rounded-md bg-muted text-center ${
          locked ? "cursor-default" : "cursor-pointer hover:bg-muted/70"
        }`}
      >
        {previewUrl ? (
          <Image
            src={previewUrl}
            alt={`Reference image for region ${regionNo}`}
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
        onChange={(event) => {
          const selected = event.target.files?.[0] ?? null;
          event.target.value = ""; // allow re-selecting the same file

          if (!selected) return;

          const error = validateImage(selected);
          setFileError(error);
          onFileChange(error ? null : selected);
        }}
      />

      <p className="mt-2 truncate text-xs text-muted-foreground">
        {file ? file.name : "No file selected"}
      </p>

      {fileError && <p className="mt-1 text-xs text-red-600">{fileError}</p>}
      {status.state === "error" && (
        <p className="mt-1 text-xs break-words text-red-600">{status.message}</p>
      )}

      <div className="mt-3 space-y-1.5">
        <Label htmlFor={`${inputId}-x`} className="text-xs">
          Scan position X (mm)
        </Label>
        <Input
          id={`${inputId}-x`}
          type="number"
          inputMode="decimal"
          step="0.01"
          min="0"
          required
          value={scanX}
          disabled={locked}
          onChange={(e) => onScanXChange(e.target.value)}
          className="h-10 sm:h-8"
        />
      </div>
    </div>
  );
}

function StatusIcon({ status }: { status: UploadState }) {
  switch (status.state) {
    case "uploading":
      return <Loader2 className="h-4 w-4 animate-spin text-blue-600" aria-label="Uploading" />;
    case "done":
      return <CheckCircle2 className="h-4 w-4 text-green-600" aria-label="Uploaded" />;
    case "error":
      return <XCircle className="h-4 w-4 text-red-600" aria-label="Upload failed" />;
    default:
      return null;
  }
}
