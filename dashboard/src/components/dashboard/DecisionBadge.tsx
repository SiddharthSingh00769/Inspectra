import { Badge } from "@/components/ui/badge";
import type { Decision, InspectionStatus } from "@/types/inspection";

const styles: Record<Decision, string> = {
  PASS:
    "border-decision-pass/20 bg-decision-pass/10 text-decision-pass hover:bg-decision-pass/10",
  FAIL:
    "border-decision-fail/20 bg-decision-fail/10 text-decision-fail hover:bg-decision-fail/10",
  REVIEW:
    "border-decision-review/20 bg-decision-review/10 text-decision-review hover:bg-decision-review/10",
};

const pendingLabels: Record<InspectionStatus, string> = {
  receiving: "RECEIVING",
  inspecting: "INSPECTING",
  done: "PENDING",
  error: "ERROR",
};

/** Shows the decision, or the inspection status while there is none yet. */
export function DecisionBadge({
  decision,
  status,
}: {
  decision: Decision | null;
  status?: InspectionStatus;
}) {
  if (decision) {
    return <Badge className={styles[decision]}>{decision}</Badge>;
  }

  const label = status ? pendingLabels[status] : "PENDING";

  return (
    <Badge
      className={
        status === "error"
          ? "bg-red-50 text-red-600 hover:bg-red-50"
          : "bg-slate-100 text-slate-600 hover:bg-slate-100"
      }
    >
      {label}
    </Badge>
  );
}
