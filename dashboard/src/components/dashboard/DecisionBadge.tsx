import { Badge } from "@/components/ui/badge";
import type { Decision, InspectionStatus } from "@/types/inspection";

const styles: Record<Decision, string> = {
  PASS: "bg-green-100 text-green-700 hover:bg-green-100",
  FAIL: "bg-red-100 text-red-700 hover:bg-red-100",
  REVIEW: "bg-amber-100 text-amber-700 hover:bg-amber-100",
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
