"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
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

import {
  addPhotos,
  clearIfSettled,
  clearPhotos,
  inspectAll,
  isStored,
  markFinished,
  removePhoto,
  retryPhoto,
  updatePhoto,
  usePhotoQueue,
  type Photo,
} from "@/lib/photo-queue";
import { useBoards, useInspection } from "@/hooks/use-inspection";
import { getIotMessages } from "@/lib/api";
import {
  ACCEPTED_EXTENSIONS,
  validateImageFile,
} from "@/components/registration/ReferenceUpload";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { PageHeader } from "@/components/dashboard/QueryState";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { Board } from "@/types/board";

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
 * design. The photos are kept in lib/photo-queue, so switching tabs does
 * not lose them while any is still being inspected.
 */
export default function InspectPage() {
  const boards = useBoards({ refresh: true, cloud: true });
  const ready = (boards.data?.boards ?? []).filter((board) => board.references_complete);

  const { photos, running } = usePhotoQueue();
  const [defaultBoard, setDefaultBoard] = useState("");
  const [rejected, setRejected] = useState<string[]>([]);
  const [dragging, setDragging] = useState(false);
  const [inputKey, setInputKey] = useState(0);

  // Leaving the page keeps the photos while any is still being
  // inspected; once all have finished, they are cleared.
  useEffect(() => () => clearIfSettled(), []);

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
      added.push({
        key: `${file.name}:${file.size}:${file.lastModified}:${Math.random().toString(36).slice(2)}`,
        file,
        url,
        state: "queued",
        boardId: defaultBoard,
      });
    }
    setRejected(problems);
    addPhotos(added);
    setInputKey((k) => k + 1);
  }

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
              <span className="text-muted-foreground">PCB type:</span>
              <DesignSelect
                label="PCB type for the photos"
                boards={ready}
                value={defaultBoard}
                onChange={setDefaultBoard}
                disabled={running}
              />
            </div>
            <div className="flex gap-2">
              <Button
                variant="outline"
                disabled={running || photos.length === 0}
                onClick={clearPhotos}
              >
                Clear all
              </Button>
              <Button
                disabled={running || queued === 0}
                onClick={() => {
                  // Every waiting photo is inspected as the selected PCB type.
                  photos
                    .filter((photo) => photo.state === "queued")
                    .forEach((photo) => updatePhoto(photo.key, { boardId: defaultBoard }));
                  inspectAll();
                }}
              >
                {running ? (
                  <>
                    <Loader2 className="size-4 animate-spin" /> Inspecting...
                  </>
                ) : queued > 0 ? (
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

      {photos.length > 0 && (
        <div className="w-full max-w-4xl space-y-3">
          {photos.map((photo) => (
            <PhotoRow
              key={photo.key}
              photo={photo}
              running={running}
              onRetry={() => {
                updatePhoto(photo.key, { boardId: defaultBoard });
                retryPhoto(photo.key);
              }}
              onRemove={() => removePhoto(photo.key)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function PhotoRow({
  photo,
  running,
  onRetry,
  onRemove,
}: {
  photo: Photo;
  running: boolean;
  onRetry: () => void;
  onRemove: () => void;
}) {
  const { response } = photo;
  const busy = photo.state === "uploading";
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
              <Loader2 className="size-3.5 animate-spin" />{" "}
              {photo.boardId ? "Finding the board..." : "Finding and identifying the board..."}
            </p>
          )}

          {response && (
            <p className="text-xs text-muted-foreground">
              {response.result.result === "MATCH"
                ? "Identified as "
                : response.result.result === "SKIPPED"
                  ? "PCB type selected: "
                  : "Identification: "}
              <span className="font-medium text-foreground">
                {response.result.result === "MATCH" || response.result.result === "SKIPPED"
                  ? response.result.board_id
                  : response.board_id
                    ? `${response.result.result}, inspected as ${response.board_id}`
                    : response.result.result}
              </span>
              {response.result.result === "MATCH" &&
                response.result.confidence != null &&
                ` (confidence ${response.result.confidence.toFixed(2)})`}
              {response.result.result === "SKIPPED" && " (identification skipped)"}
            </p>
          )}

          {photo.state === "inspecting" && response?.inspection_id && (
            <InspectionLine id={response.inspection_id} photoKey={photo.key} />
          )}

          {photo.state === "not_identified" && response && (
            <div className="space-y-1 text-xs text-decision-review">
              <p>
                Not inspected: the photo was not recognised as a registered design.
                Select its PCB type above and press Inspect again.
              </p>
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
function InspectionLine({ id, photoKey }: { id: string; photoKey: string }) {
  const { data, isError, error } = useInspection(id);
  const stored = data ? isStored(data) : false;

  // Tells the queue this photo is finished, so leaving the page may clear it.
  useEffect(() => {
    if (stored) markFinished(photoKey);
  }, [stored, photoKey]);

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
      {data?.status === "done" && !stored && (
        <span className="inline-flex items-center gap-1.5 text-muted-foreground">
          <Loader2 className="size-3 animate-spin" /> Saving to cloud...
        </span>
      )}
      {data?.status === "done" && stored && (
        <span className="text-muted-foreground">Saved to cloud</span>
      )}
      <Link href={`/results/${id}`} className="inline-flex items-center gap-1 text-primary hover:underline">
        {id} <ExternalLink className="size-3" />
      </Link>
      {data?.status === "done" && <IotMessageLine id={id} />}
    </div>
  );
}

/**
 * The MQTT message for this inspection as received back through AWS IoT
 * Core (the same payload the AWS MQTT test client shows). Nothing is shown
 * when IoT is off on the backend.
 */
function IotMessageLine({ id }: { id: string }) {
  const { data } = useQuery({
    queryKey: ["iot-messages", id],
    queryFn: () => getIotMessages(id),
    // Polls until the message has come back, then stops.
    refetchInterval: (query) =>
      query.state.data && (!query.state.data.enabled || query.state.data.messages.length > 0)
        ? false
        : 2_000,
  });

  if (!data?.enabled) return null;
  const message = data.messages[data.messages.length - 1];

  if (!message) {
    return (
      <span className="basis-full inline-flex items-center gap-1.5 text-muted-foreground">
        <Loader2 className="size-3 animate-spin" /> Waiting for the AWS IoT Core message...
      </span>
    );
  }

  return (
    <div className="basis-full space-y-1">
      <p className="text-muted-foreground">
        AWS IoT Core message received on <span className="font-mono">{message.topic}</span> at{" "}
        {message.received_at}
        {!message.inspection_id_matches && (
          <span className="text-decision-fail"> (inspection ID in topic and payload differ)</span>
        )}
      </p>
      <pre className="overflow-x-auto rounded bg-muted p-2 font-mono text-[11px]">
        {JSON.stringify(message.payload, null, 2)}
      </pre>
    </div>
  );
}
