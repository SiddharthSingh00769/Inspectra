import type { Decision, FailureDetails } from "@/types/inspection";

export const VISIBLE_DECISIONS: readonly Decision[] = ["PASS", "FAIL"];

export function visibleDecision(decision: Decision | null | undefined) {
  return decision && VISIBLE_DECISIONS.includes(decision) ? decision : null;
}

export function decisionCount(pass: number, fail: number) {
  return pass + fail;
}

/** Preserve the recorded order, including older records with only a primary reason. */
export function failureReasons(result: FailureDetails & { decision?: Decision | null }) {
  if (result.decision !== "FAIL") return [];
  const reasons = [result.failure_reason, ...(result.failure_reasons ?? [])];
  return Array.from(new Set(reasons.filter((reason): reason is string => !!reason?.trim())));
}
