"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ExternalLink,
  ImagePlus,
  Loader2,
  RotateCcw,
  ScanSearch,
  Trash2,
  XCircle,
} from "lucide-react";

import type { PhotoProgress, PlaybackJob } from "@/lib/photo-playback";
import { useBoards, useInspection } from "@/hooks/use-inspection";
import {
  ACCEPTED_EXTENSIONS,
  validateImageFile,
} from "@/components/registration/ReferenceUpload";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { PageHeader } from "@/components/dashboard/QueryState";
import { PhotoLine3D } from "@/components/simulator/PhotoLine3D";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { Board } from "@/types/board";
import type { PhotoInspectionResponse } from "@/types/inspection";

/** on_line: on the 3D line, between identification and the inspection run. */
type PhotoState = "queued" | "uploading" | "on_line" | "inspecting" | "not_identified" | "error";

interface Photo {
  key: string;
  file: File;
  url: string;
  state: PhotoState;
  /** Design to inspect it as; "" = identify automatically. */
  boardId: string;
  response?: PhotoInspectionResponse;
  /** Created by the line once the design's golden references are fetched. */
  inspectionId?: string;
  /** What the line is doing with it, in words. */
  stage?: string;
  /** Times sent to the line (each send is a new job). */
  attempts: number;
  error?: string;
}

const STAGE_TEXT: Partial<Record<PhotoProgress["stage"], string>> = {
  identifying: "Sending the photo to identification…",
  sweep: "On the line: overview sweep…",
  references: "Identified: fetching its golden references and scan plan…",
  scanning: "Taking the scan plan's regions…",
};

const selectClass =
  "h-8 rounded-lg border border-input bg-transparent px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-50 dark:bg-input/30";

function DesignSelect({
  boards,
  value,
  onChange,
  disabled,
  label,
}: {
  boards: Board[];
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  label: string;
}) {
  return (
    <select
      aria-label={label}
      className={selectClass}
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">Identify automatically</option>
      {boards.map((board) => (
        <option key={board.board_id} value={board.board_id}>
          {board.board_id} · {board.board_name}
        </option>
      ))}
    </select>
  );
}

/**
 * Inspect boards from photos: each photo is identified among the
 * registered designs, cut into that design's camera regions and compared
 * with its golden references (POST /inspections/from-photo), one photo at
 * a time. A photo that is not recognised can be sent again as a chosen
 * design.
 */
export default function InspectPage() {
  const boards = useBoards();
  const ready = (boards.data?.boards ?? []).filter((board) => board.references_complete);

  const [photos, setPhotos] = useState<Photo[]>([]);
  const [defaultBoard, setDefaultBoard] = useState("");
  const [rejected, setRejected] = useState<string[]>([]);
  const [dragging, setDragging] = useState(false);
  const [inputKey, setInputKey] = useState(0);

  // Preview URLs are released when a photo is removed or the page closes.
  const urls = useRef(new Set<string>());
  useEffect(() => {
    const live = urls.current;
    return () => live.forEach((url) => URL.revokeObjectURL(url));
  }, []);

  function update(key: string, change: Partial<Photo>) {
    setPhotos((list) => list.map((photo) => (photo.key === key ? { ...photo, ...change } : photo)));
  }

  function addFiles(files: FileList | File[]) {
    const added: Photo[] = [];
    const problems: string[] = [];
    for (const file of Array.from(files)) {
      const error = validateImageFile(file);
      if (error) {
        problems.push(`${file.name}: ${error}`);
        continue;
      }
      const url = URL.createObjectURL(file);
      urls.current.add(url);
      added.push({
        key: `${file.name}:${file.size}:${file.lastModified}:${Math.random().toString(36).slice(2)}`,
        file,
        url,
        state: "queued",
        boardId: defaultBoard,
        attempts: 0,
      });
    }
    setRejected(problems);
    setPhotos((list) => [...list, ...added]);
    setInputKey((k) => k + 1);
  }

  function remove(key: string) {
    setPhotos((list) => {
      const photo = list.find((item) => item.key === key);
      if (photo) {
        URL.revokeObjectURL(photo.url);
        urls.current.delete(photo.url);
      }
      return list.filter((item) => item.key !== key);
    });
  }

  // Photos go onto the 3D line, which takes each through the machine's
  // steps in order; it reports back where each one is.
  const [jobs, setJobs] = useState<PlaybackJob[]>([]);

  function send(list: Photo[]) {
    const added: PlaybackJob[] = list.map((photo) => ({
      kind: "photo",
      key: `${photo.key}#${photo.attempts + 1}`,
      label: photo.file.name.replace(/\.[^.]+$/, ""),
      file: photo.file,
      boardId: photo.boardId || undefined,
    }));
    const keys = new Set(list.map((photo) => photo.key));
    setPhotos((all) =>
      all.map((photo) =>
        keys.has(photo.key)
          ? {
              ...photo,
              state: "uploading",
              attempts: photo.attempts + 1,
              stage: "Waiting for the line…",
              error: undefined,
              response: undefined,
              inspectionId: undefined,
            }
          : photo
      )
    );
    setJobs((current) => [...current, ...added]);
  }

  const onProgress = useCallback((jobKey: string, update: PhotoProgress) => {
    const key = jobKey.slice(0, jobKey.lastIndexOf("#"));
    setPhotos((all) =>
      all.map((photo) => {
        if (photo.key !== key) return photo;
        const next: Photo = { ...photo, stage: STAGE_TEXT[update.stage] };
        if (update.response) next.response = update.response;
        if (update.inspectionId) next.inspectionId = update.inspectionId;
        if (update.stage === "identifying") next.state = "uploading";
        if (update.stage === "sweep" || update.stage === "references" || update.stage === "scanning") {
          next.state = "on_line";
        }
        if (update.stage === "not_identified") next.state = "not_identified";
        if (update.stage === "inspecting") next.state = "inspecting";
        if (update.stage === "error") {
          next.state = "error";
          next.error = update.error;
        }
        return next;
      })
    );
  }, []);

  function inspectAll() {
    send(photos.filter((item) => item.state === "queued"));
  }

  function retry(photo: Photo) {
    send([photo]);
  }

  const running = photos.some((photo) => photo.state === "uploading" || photo.state === "on_line");

  const queued = photos.filter((photo) => photo.state === "queued").length;

  return (
    <div className="space-y-6">
      <PageHeader
        icon={ScanSearch}
        title="Inspect Photos"
        description="Upload photos of boards. Each is identified among the registered designs and inspected against its golden references."
      />

      <Card className="w-full max-w-4xl">
        <CardHeader className="space-y-1.5">
          <CardTitle className="text-base">Photos to inspect</CardTitle>
          <p className="text-xs text-muted-foreground">
            The whole board, photographed straight on, on a plain contrasting
            background, with at least 20 px per mm of board (a 68.6 mm wide
            board at least 1372 px across). JPG, PNG or WEBP, up to 15 MB each.
          </p>
        </CardHeader>
        <CardContent className="space-y-4">
          <label
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              addFiles(e.dataTransfer.files);
            }}
            className={`flex cursor-pointer flex-col items-center justify-center gap-2 rounded-xl border border-dashed p-6 text-center text-sm transition-colors ${
              dragging ? "border-primary bg-primary/10" : "border-foreground/15 hover:bg-foreground/5"
            }`}
          >
            <ImagePlus className="size-6 text-muted-foreground" />
            <span>
              Drop photos here, or <span className="text-primary underline">choose files</span>
            </span>
            <input
              key={inputKey}
              type="file"
              multiple
              accept={ACCEPTED_EXTENSIONS.join(",")}
              className="sr-only"
              onChange={(e) => e.target.files && addFiles(e.target.files)}
            />
          </label>

          {rejected.length > 0 && (
            <ul className="space-y-1 text-xs text-decision-fail">
              {rejected.map((problem) => (
                <li key={problem} className="flex items-start gap-2">
                  <XCircle className="mt-0.5 size-3.5 shrink-0" /> {problem}
                </li>
              ))}
            </ul>
          )}

          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-2 text-sm">
              <span className="text-muted-foreground">New photos:</span>
              <DesignSelect
                label="Design for new photos"
                boards={ready}
                value={defaultBoard}
                onChange={setDefaultBoard}
              />
            </div>
            <div className="flex gap-2">
              <Button
                variant="outline"
                disabled={running || photos.length === 0}
                onClick={() => photos.forEach((photo) => remove(photo.key))}
              >
                Clear all
              </Button>
              <Button disabled={queued === 0} onClick={inspectAll}>
                {queued > 0 ? (
                  `Inspect ${queued} photo${queued === 1 ? "" : "s"}`
                ) : (
                  "Inspect"
                )}
              </Button>
            </div>
          </div>

          {boards.isSuccess && ready.length === 0 && (
            <p className="flex items-start gap-2 text-xs text-decision-review">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              No design is ready to inspect against. Register one on the PCB
              Registration page first (after a backend restart, register it again).
            </p>
          )}
        </CardContent>
      </Card>

      {jobs.length > 0 && <PhotoLine3D jobs={jobs} onProgress={onProgress} />}

      {photos.length > 0 && (
        <div className="w-full max-w-4xl space-y-3">
          {photos.map((photo) => (
            <PhotoRow
              key={photo.key}
              photo={photo}
              boards={ready}
              running={running}
              onBoard={(boardId) => update(photo.key, { boardId })}
              onRetry={() => retry(photo)}
              onRemove={() => remove(photo.key)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function PhotoRow({
  photo,
  boards,
  running,
  onBoard,
  onRetry,
  onRemove,
}: {
  photo: Photo;
  boards: Board[];
  running: boolean;
  onBoard: (boardId: string) => void;
  onRetry: () => void;
  onRemove: () => void;
}) {
  const { response } = photo;
  const busy = photo.state === "uploading" || photo.state === "on_line";
  const canResend = photo.state === "queued" || photo.state === "not_identified" || photo.state === "error";

  return (
    <Card>
      <CardContent className="flex flex-col gap-4 sm:flex-row">
        {/* eslint-disable-next-line @next/next/no-img-element -- local blob preview */}
        <img
          src={response?.board_preview ?? photo.url}
          alt={`Photo ${photo.file.name}`}
          className="h-28 w-full shrink-0 rounded-lg border border-foreground/7 bg-muted/70 object-contain sm:w-40"
        />

        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex items-start justify-between gap-2">
            <p className="truncate text-sm font-medium" title={photo.file.name}>
              {photo.file.name}
            </p>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={`Remove ${photo.file.name}`}
              disabled={busy}
              onClick={onRemove}
            >
              <Trash2 className="size-4" />
            </Button>
          </div>

          {photo.state === "queued" && (
            <p className="text-xs text-muted-foreground">Waiting to be inspected.</p>
          )}

          {busy && (
            <p className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" /> {photo.stage ?? "On the line…"}
            </p>
          )}

          {response && (
            <p className="text-xs text-muted-foreground">
              {response.result.result === "MATCH" ? "Identified as " : "Identification: "}
              <span className="font-medium text-foreground">
                {response.result.result === "MATCH"
                  ? response.result.board_id
                  : response.board_id
                    ? `${response.result.result}, inspected as ${response.board_id}`
                    : response.result.result}
              </span>
              {response.result.result === "MATCH" &&
                ` (confidence ${response.result.confidence.toFixed(2)})`}
            </p>
          )}

          {photo.state === "inspecting" && photo.inspectionId && (
            <InspectionLine id={photo.inspectionId} />
          )}

          {photo.state === "not_identified" && response && (
            <div className="space-y-1 text-xs text-decision-review">
              <p>Not inspected: the photo was not recognised as a registered design.</p>
              {response.result.reasons.map((reason) => (
                <p key={reason} className="text-muted-foreground">
                  {reason}
                </p>
              ))}
            </div>
          )}

          {photo.state === "error" && (
            <p className="flex items-start gap-2 text-xs text-decision-fail">
              <XCircle className="mt-0.5 size-3.5 shrink-0" />
              {photo.error}
            </p>
          )}

          {response && response.warnings.length > 0 && (
            <ul className="space-y-1">
              {response.warnings.map((warning) => (
                <li key={warning} className="flex items-start gap-2 text-xs text-decision-review">
                  <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                  {warning}
                </li>
              ))}
            </ul>
          )}

          {canResend && (
            <div className="flex flex-wrap items-center gap-2">
              <DesignSelect
                label={`Design for ${photo.file.name}`}
                boards={boards}
                value={photo.boardId}
                onChange={onBoard}
                disabled={running}
              />
              {photo.state !== "queued" && (
                <Button variant="outline" size="sm" disabled={running} onClick={onRetry}>
                  <RotateCcw className="size-3.5" /> Inspect again
                </Button>
              )}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

/** The inspection's progress and decision, polled until it is done. */
function InspectionLine({ id }: { id: string }) {
  const { data, isError, error } = useInspection(id);

  if (isError) {
    return (
      <p className="text-xs text-decision-fail">
        {error instanceof Error ? error.message : "Could not load the inspection."}
      </p>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-3 text-xs">
      <DecisionBadge decision={data?.decision ?? null} status={data?.status ?? "inspecting"} />
      {data?.status === "done" && data.decision === "REVIEW" && data.review_reasons[0] && (
        <span className="text-muted-foreground">{data.review_reasons[0]}</span>
      )}
      {data?.status === "error" && <span className="text-decision-fail">{data.error}</span>}
      <Link href={`/results/${id}`} className="inline-flex items-center gap-1 text-primary hover:underline">
        {id} <ExternalLink className="size-3" />
      </Link>
    </div>
  );
}
