import type { Decision } from "@/types/inspection";

export const VISIBLE_DECISIONS: readonly Decision[] = ["PASS", "FAIL"];

export function visibleDecision(decision: Decision | null | undefined) {
  return decision && VISIBLE_DECISIONS.includes(decision) ? decision : null;
}

export function decisionCount(pass: number, fail: number) {
  return pass + fail;
}
