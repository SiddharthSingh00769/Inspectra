import { visibleDecision } from "@/lib/decisions";
import type { LivePhotoProgress } from "@/lib/api";

export interface PipelineStep {
  name: string;
  detail: string;
  state: "pending" | "active" | "done" | "error";
  skipped?: boolean;
}

/** Keep fast completed stages visible briefly without hiding the real stage. */
export function pipelineDisplay(steps: PipelineStep[], cursor: number) {
  const failure = steps.findIndex((step) => step.state === "error");
  const shown = failure >= 0 ? failure : cursor;
  return steps.map((step, index) => ({
    complete: index < shown && step.state === "done",
    transition: index === shown && step.state === "done",
    active: step.state === "active",
    failed: step.state === "error",
  }));
}

/** Derive the visible stages from backend activity, without inventing work. */
export function sharedPipelineSteps(photo: LivePhotoProgress): PipelineStep[] {
  const decision = visibleDecision(photo.decision);
  const unconfirmed = photo.failure_stage === "identification";
  const positions: Record<string, number> = {
    identifying: 0, preparing_image: 1, starting_inspection: unconfirmed ? 3 : 2, comparing: 2,
    deciding: 3, annotating: 3, saving_result: 3, uploading: 4, upload_failed: 4, done: 6,
  };
  const failure = photo.phase === "error" || photo.phase === "not_identified" || photo.phase === "upload_failed";
  const position = photo.phase === "not_identified" ? 0
    : photo.phase === "error" ? (positions[photo.error_phase ?? ""] ?? 0)
    : (positions[photo.phase] ?? 0);
  const details = [
    unconfirmed ? "PCB type could not be confirmed" : photo.identification_method === "selected"
      ? "Verify the selected PCB type against the photo"
      : position > 0 ? "PCB type identified automatically" : "Finding and identifying the PCB type",
    unconfirmed ? "No reference image selected for comparison" : "Straighten the complete board image",
    unconfirmed ? "CV comparison and AI detection skipped" :
      photo.phase === "starting_inspection" ? "Starting comparison with the golden reference" : "Compare the board with the golden reference",
    photo.decision === "FAIL" && photo.failure_reason ? photo.failure_reason :
      decision ? `Decision: ${decision}` : photo.decision ? "Inspection processed" : "Prepare the inspection decision",
    photo.phase === "done" ? "Annotated image saved to cloud" : "Upload the annotated image to the cloud",
    photo.phase === "done" ? (decision ? `Inspection finished: ${decision}` : "Inspection finished") : "Waiting for the annotated image upload",
  ];
  const names = ["Photo & identification", "Prepare board image", "Compare images", "Inspection result", "Upload annotated image", "Inspection complete"];
  if (failure) {
    details[position] = photo.phase === "not_identified"
      ? `PCB not identified: ${photo.identification_result ?? "no confident match"}`
      : (photo.error || (photo.phase === "upload_failed" ? "Image upload failed" : "Inspection failed"));
  }
  return names.map((name, index) => ({
    name, detail: details[index],
    skipped: unconfirmed && (index === 1 || index === 2),
    state: index < position ? "done" : index === position ? (failure ? "error" : "active") : "pending",
  }));
}
