"use client";

import { useSyncExternalStore } from "react";

import { createPhotoBatch, getInspectionById, getPhotoProgress, inspectFromPhoto, type PhotoBatch } from "@/lib/api";
import type { InspectionDetail, PhotoInspectionResponse } from "@/types/inspection";

/**
 * The Inspect Photos queue. It lives outside the page, so the photos (and
 * the inspection run working through them) survive switching to another
 * tab and back, including after inspections finish. Clear all removes
 * the queue; a full page reload also starts empty.
 *
 * Photos are inspected strictly one at a time: the next photo is sent
 * only once the previous inspection is complete and stored in the cloud
 * (see isStored), or has failed.
 */

export type PhotoState = "queued" | "uploading" | "inspecting" | "not_identified" | "error";

export interface Photo {
  key: string;
  file: File;
  url: string;
  state: PhotoState;
  /** Design to inspect it as; "" = identify automatically. */
  boardId: string;
  response?: PhotoInspectionResponse;
  progressToken?: string;
  /** Existing inspection recovered by progress token after an ambiguous submission. */
  trackingInspectionId?: string;
  batchId?: string;
  batchItem?: number;
  error?: string;
  /** "inspecting" only: the inspection is stored in the cloud (isStored) or failed. */
  finished?: boolean;
  /** Last terminal inspection status, independent of cloud image upload. */
  inspectionStatus?: "done" | "error";
}

interface QueueState {
  photos: Photo[];
  running: boolean;
}

const EMPTY: QueueState = { photos: [], running: false };

let state: QueueState = EMPTY;
const listeners = new Set<() => void>();

function setState(change: Partial<QueueState>) {
  state = { ...state, ...change };
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function usePhotoQueue(): QueueState {
  return useSyncExternalStore(subscribe, () => state, () => EMPTY);
}

export function addPhotos(added: Photo[]) {
  setState({ photos: [...state.photos, ...added] });
}

export function updatePhoto(key: string, change: Partial<Photo>) {
  setState({
    photos: state.photos.map((photo) => (photo.key === key ? { ...photo, ...change } : photo)),
  });
}

export function removePhoto(key: string) {
  const photo = state.photos.find((item) => item.key === key);
  if (photo) URL.revokeObjectURL(photo.url);
  setState({ photos: state.photos.filter((item) => item.key !== key) });
}

export function clearPhotos() {
  state.photos.forEach((photo) => URL.revokeObjectURL(photo.url));
  setState({ photos: [] });
}


/**
 * An inspection is complete and stored in the cloud once it is done and
 * its annotated stitched image has been uploaded to S3 (stitched_image is
 * set last; GET /inspections/{id}), or once it has failed. A failed upload
 * also counts: the backend retries it in the background.
 */
export function isStored(inspection: Pick<InspectionDetail, "status" | "stitched_image">) {
  return (
    inspection.status === "error" ||
    (inspection.status === "done" && inspection.stitched_image != null)
  );
}

/** Called when a photo's inspection is stored in the cloud (isStored). */
export function markFinished(key: string) {
  const photo = state.photos.find((item) => item.key === key);
  if (photo && !photo.finished) updatePhoto(key, { finished: true });
}

const POLL_MS = 3_000;
// Stop waiting for the cloud upload this long after the decision (the
// backend retries failed uploads on its own), or after this long overall.
const STORE_GRACE_MS = 120_000;
const MAX_WAIT_MS = 15 * 60_000;

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Waits until the photo's inspection is stored in the cloud (or failed). */
async function waitUntilStored(key: string, inspectionId: string): Promise<InspectionDetail | null> {
  const started = Date.now();
  let doneAt: number | null = null;
  let terminal: InspectionDetail | null = null;

  while (Date.now() - started < MAX_WAIT_MS) {
    if (!state.photos.some((photo) => photo.key === key)) return null; // removed meanwhile
    try {
      const inspection = await getInspectionById(inspectionId);
      if (inspection.inspection_id !== inspectionId) throw new Error("Inspection response does not match the active photo");
      if (inspection.status === "done" || inspection.status === "error") {
        const photo = state.photos.find((item) => item.key === key);
        if (photo && photo.inspectionStatus !== inspection.status) {
          updatePhoto(key, { inspectionStatus: inspection.status });
        }
      }
      if (isStored(inspection)) { terminal = inspection; break; }
      if (inspection.status === "done") {
        doneAt ??= Date.now();
        if (Date.now() - doneAt > STORE_GRACE_MS) break;
      }
    } catch {
      // Network hiccup: keep waiting.
    }
    await sleep(POLL_MS);
  }

  markFinished(key);
  return terminal;
}

async function inspectOne(key: string, recoverAmbiguous = false): Promise<InspectionDetail | null> {
  const photo = state.photos.find((item) => item.key === key);
  if (!photo) return null; // removed meanwhile
  const progressToken = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
  updatePhoto(key, { state: "uploading", error: undefined, response: undefined, trackingInspectionId: undefined, finished: false, inspectionStatus: undefined, progressToken });
  try {
    const response = await inspectFromPhoto(photo.file, photo.boardId || undefined, progressToken, photo.batchId, photo.batchItem);
    updatePhoto(key, {
      response,
      state: response.inspection_id ? "inspecting" : "not_identified",
    });
    if (response.inspection_id) return await waitUntilStored(key, response.inspection_id);
  } catch (error) {
    if (recoverAmbiguous) {
      try {
        const progress = await getPhotoProgress(progressToken);
        if (progress.inspection_id) {
          updatePhoto(key, { state: "inspecting", trackingInspectionId: progress.inspection_id });
          return await waitUntilStored(key, progress.inspection_id);
        }
      } catch {
        // A missing/unreachable token does not establish whether the POST was accepted.
      }
    }
    updatePhoto(key, {
      state: "error",
      error: recoverAmbiguous ? `Submission outcome is unknown. Check progress token ${progressToken} before retrying.` : error instanceof Error ? error.message : "Upload failed.",
    });
  }
  return null;
}

/** Optional gates used by the virtual machine; the normal queue is unchanged. */
export interface PhotoQueueCoordinator {
  beforePhoto: (photo: Photo) => Promise<boolean>;
  afterPhoto: (photo: Photo, result: InspectionDetail | null) => Promise<boolean>;
}

/**
 * The photos queued now, one at a time: each is a full identification
 * and inspection, and the next starts once it is stored in the cloud.
 */
export async function inspectAll(onBatchCreated?: (batch: PhotoBatch) => void, coordinator?: PhotoQueueCoordinator) {
  if (state.running) return;
  setState({ running: true });
  try {
    const keys = state.photos.filter((photo) => photo.state === "queued").map((photo) => photo.key);
    try {
      const batch = await createPhotoBatch(keys.length);
      if (batch.batch_id) keys.forEach((key, index) => updatePhoto(key, { batchId: batch.batch_id!, batchItem: index }));
      onBatchCreated?.(batch);
    } catch {
      // A counter outage must not stop the existing inspection workflow.
    }
    for (const key of keys) {
      const photo = state.photos.find((item) => item.key === key);
      if (!photo || photo.state !== "queued") continue;
      if (coordinator && !await coordinator.beforePhoto(photo)) break;
      const result = await inspectOne(key, Boolean(coordinator));
      if (coordinator && !await coordinator.afterPhoto(state.photos.find((item) => item.key === key) ?? photo, result)) break;
    }
  } finally {
    setState({ running: false });
  }
}

export async function retryPhoto(key: string) {
  if (state.running) return;
  setState({ running: true });
  try {
    await inspectOne(key);
  } finally {
    setState({ running: false });
  }
}
