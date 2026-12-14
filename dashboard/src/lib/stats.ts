import type {
  Decision,
  DefectClass,
  InspectionSummary,
} from "@/types/inspection";

/** One colour per defect class, shared by charts and image overlays. */
export const DEFECT_COLORS: Record<DefectClass, string> = {
  open: "#f87171",
  short: "#fb923c",
  mousebite: "#facc15",
  spur: "#4ade80",
  spurious_copper: "#22d3ee",
  missing_hole: "#f472b6",
  pin_hole: "#a78bfa",
};

export const DECISION_COLORS: Record<Decision, string> = {
  PASS: "var(--color-decision-pass)",
  FAIL: "var(--color-decision-fail)",
  REVIEW: "var(--color-decision-review)",
};

export interface DecisionBucket {
  /** Start of the bucket, ISO string. */
  time: string;
  PASS: number;
  FAIL: number;
  REVIEW: number;
  total: number;
}

export interface DecisionSeries {
  buckets: DecisionBucket[];
  /** Bucket length in ms. */
  stepMs: number;
  /** "per minute", "per hour", ... for chart captions. */
  unit: string;
}

const MINUTE = 60_000;
const STEPS: { ms: number; unit: string }[] = [
  { ms: MINUTE, unit: "per minute" },
  { ms: 5 * MINUTE, unit: "per 5 minutes" },
  { ms: 15 * MINUTE, unit: "per 15 minutes" },
  { ms: 60 * MINUTE, unit: "per hour" },
  { ms: 6 * 60 * MINUTE, unit: "per 6 hours" },
  { ms: 24 * 60 * MINUTE, unit: "per day" },
];

/** Local start of the bucket that contains `timestamp`. */
function bucketStart(timestamp: number, stepMs: number): number {
  const date = new Date(timestamp);
  if (stepMs >= 24 * 60 * MINUTE) {
    date.setHours(0, 0, 0, 0);
    return date.getTime();
  }
  // Align to the local hour first, so buckets line up with the clock
  // in every time zone (e.g. India is UTC+5:30).
  const minutes = date.getHours() * 60 + date.getMinutes();
  const stepMinutes = stepMs / MINUTE;
  date.setHours(0, Math.floor(minutes / stepMinutes) * stepMinutes, 0, 0);
  return date.getTime();
}

/**
 * Completed inspections over time. The bucket size is chosen from the
 * time span the data covers (one minute up to one day), so a short run
 * still shows a shape; empty buckets in between are filled with zeros.
 */
export function decisionsOverTime(
  inspections: InspectionSummary[],
  maxBuckets = 30,
  /** Optional window (ms timestamps): only these inspections, axis spanning from..to. */
  range?: { from: number; to: number }
): DecisionSeries {
  const done = inspections
    .filter((item) => item.status === "done" && item.decision !== null)
    .map((item) => ({ time: Date.parse(item.created_at), decision: item.decision as Decision }))
    .filter((item) => Number.isFinite(item.time))
    .filter((item) => !range || (item.time >= range.from && item.time <= range.to));

  if (done.length === 0) return { buckets: [], stepMs: MINUTE, unit: "per minute" };

  const first = range ? range.from : Math.min(...done.map((item) => item.time));
  const last = range ? range.to : Math.max(...done.map((item) => item.time));
  const step =
    STEPS.find((candidate) => (last - first) / candidate.ms < maxBuckets) ??
    STEPS[STEPS.length - 1];

  const buckets = new Map<number, DecisionBucket>();
  const end = bucketStart(last, step.ms);

  for (let t = bucketStart(first, step.ms); t <= end; t += step.ms) {
    buckets.set(t, { time: new Date(t).toISOString(), PASS: 0, FAIL: 0, REVIEW: 0, total: 0 });
  }

  for (const item of done) {
    const bucket = buckets.get(bucketStart(item.time, step.ms));
    if (!bucket) continue;
    bucket[item.decision] += 1;
    bucket.total += 1;
  }

  return { buckets: Array.from(buckets.values()), stepMs: step.ms, unit: step.unit };
}

/** Axis / tooltip label for a bucket start. */
export function formatBucket(value: string, stepMs: number): string {
  const date = new Date(value);
  if (stepMs >= 24 * 60 * MINUTE) {
    return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  if (stepMs >= 60 * MINUTE) {
    return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", hour12: false });
  }
  return date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
}

/** Share of `part` in `total` as a whole percentage (0 when total is 0). */
export function percent(part: number, total: number): number {
  return total > 0 ? Math.round((part / total) * 100) : 0;
}
