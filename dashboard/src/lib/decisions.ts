import type { Decision, InspectionHistory } from "@/types/inspection";

// Uncomment REVIEW here to restore it across the dashboard. The API and
// machine still receive the original decision, including older records.
export const VISIBLE_DECISIONS: readonly Decision[] = ["PASS", /* "REVIEW", */ "FAIL"];
export const SHOW_REVIEW = VISIBLE_DECISIONS.includes("REVIEW");

export function visibleDecision(decision: Decision | null | undefined) {
  return decision && VISIBLE_DECISIONS.includes(decision) ? decision : null;
}

export function visibleHistory(history: InspectionHistory): InspectionHistory {
  if (SHOW_REVIEW) return history;
  const inspections = history.inspections.filter(item => item.decision !== "REVIEW");
  return { inspections, total: inspections.length };
}

export function decisionCount(pass: number, fail: number, review: number) {
  return pass + fail + (SHOW_REVIEW ? review : 0);
}
