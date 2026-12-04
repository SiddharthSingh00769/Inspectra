"use client";

import { useState } from "react";
import { Upload } from "lucide-react";

export function ReferenceUpload() {
  const [file, setFile] = useState<File | null>(null);

  return (
    <div className="rounded-xl border-2 border-dashed p-8 text-center">
      <Upload className="mx-auto h-8 w-8 text-muted-foreground" />

      <p className="mt-3 font-medium">
        Upload golden reference image
      </p>

      <p className="mt-1 text-sm text-muted-foreground">
        Select a defect-free PCB image
      </p>

      <input
        type="file"
        accept="image/*"
        className="mx-auto mt-4 block max-w-full text-sm"
        onChange={(event) =>
          setFile(event.target.files?.[0] ?? null)
        }
      />

      {file && (
        <p className="mt-3 text-sm text-green-600">
          Selected: {file.name}
        </p>
      )}
    </div>
  );
}