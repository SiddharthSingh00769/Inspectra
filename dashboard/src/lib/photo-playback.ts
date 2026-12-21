import type { LivePhotoProgress, PhotoChanges } from "./api";

const terminal = (photo: LivePhotoProgress) =>
  ["done", "error", "not_identified", "upload_failed"].includes(photo.phase);

// Multiple backend updates can describe the same visible pipeline stage.
function stage(photo: LivePhotoProgress) {
  switch (photo.phase) {
    case "starting_inspection": return "comparing";
    case "annotating":
    case "saving_result": return "deciding";
    default: return photo.phase;
  }
}

/** One ordered feed for the pipeline, decision badge and virtual machine. */
export class PhotoPlayback {
  cursor = "";
  private queue = new Map<string, LivePhotoProgress[]>();
  private listeners = new Set<() => void>();
  private timer?: ReturnType<typeof setTimeout>;
  private visible: { photo: LivePhotoProgress; settled: boolean } | null = null;

  snapshot = () => this.visible;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  receive(changes: PhotoChanges, requestedAfter = this.cursor) {
    // A poll started before a newer SSE update must never roll the view back.
    if (requestedAfter !== this.cursor || changes.cursor === this.cursor) return;
    const [stream, sequence] = this.cursor.split(":");
    if (changes.reset) {
      const [newStream, newSequence] = changes.cursor.split(":");
      if (newStream === stream && Number(newSequence) < Number(sequence)) return;
      clearTimeout(this.timer);
      this.timer = undefined;
      this.queue.clear();
      this.cursor = changes.cursor;
      const photo = changes.photos[0];
      if (photo) this.queue.set(photo.token, []);
      this.show(photo ?? null, false);
      return;
    }
    if (this.cursor) {
      // Gaps, duplicate deliveries and server restarts are reconciled by the
      // next poll from the last contiguous cursor.
      if (changes.cursor !== `${stream}:${Number(sequence) + changes.photos.length}`) return;
    }
    this.cursor = changes.cursor;
    for (const photo of changes.photos) {
      let group = this.queue.get(photo.token);
      if (!group) {
        // On a fresh connection ignore late results for superseded PCBs.
        if (photo.phase !== "identifying") continue;
        group = [];
        this.queue.set(photo.token, group);
      }
      const last = group[group.length - 1];
      if (last && stage(last) === stage(photo)) group[group.length - 1] = photo;
      else group.push(photo);
    }
    this.advance();
  }

  private advance() {
    const current = this.visible?.photo;
    if (current && terminal(current) && !this.timer &&
        !this.queue.get(current.token)?.length && this.queue.size > 1) {
      this.queue.delete(current.token);
    }
    const group = this.queue.values().next().value;
    if (!group?.length) return;
    const next = group[0];
    const samePhoto = current?.token === next.token;
    const sameStage = current && samePhoto && stage(current) === stage(next);
    if (this.timer && !sameStage) return;
    group.shift();
    this.show(next, !sameStage || next.decision !== current?.decision);
    if (!this.timer && group.length) this.advance();
  }

  private show(photo: LivePhotoProgress | null, hold = true) {
    this.visible = photo ? { photo, settled: !hold && terminal(photo) } : null;
    if (hold && photo) {
      clearTimeout(this.timer);
      // Only the display waits. Network requests and inspection work continue.
      this.timer = setTimeout(() => {
        this.timer = undefined;
        if (terminal(photo)) this.show(photo, false);
        this.advance();
      }, terminal(photo) ? 550 : photo.decision ? 400 : 250);
    }
    this.listeners.forEach((listener) => listener());
  }
}

export const photoPlayback = new PhotoPlayback();
