import { CircleCheck, CircleX, TriangleAlert } from "lucide-react";
import { cn } from "cn";
import type { Decision, InspectionStatus } from "@/types/inspection";
import { visibleDecision } from "@/lib/decisions";

const styles: Record<Decision, { pill: string }> = {
  PASS: {
    pill: "border-decision-pass/30 bg-decision-pass/12 text-decision-pass",
  },
  FAIL: {
    pill: "border-decision-fail/30 bg-decision-fail/12 text-decision-fail",
  },
  REVIEW: {
    pill: "border-decision-review/30 bg-decision-review/12 text-decision-review",
  },
};

const pendingLabels: Record<InspectionStatus, string> = {
  receiving: "RECEIVING",
  inspecting: "INSPECTING",
  done: "PENDING",
  error: "ERROR",
};

const base =
  "inline-flex h-8 w-fit shrink-0 items-center gap-2 rounded-lg border px-3 text-sm font-bold tracking-wide whitespace-nowrap";

/** Shows the decision, or the inspection status while there is none yet. */
export function DecisionBadge({
  decision,
  status,
  size = "default",
}: {
  decision: Decision | null;
  status?: InspectionStatus;
  size?: "default" | "lg";
}) {
  if (decision && !visibleDecision(decision)) return null;
  const large = size === "lg" && decision && "h-14 px-4 text-2xl sm:h-16 sm:px-5 sm:text-3xl";

  if (decision) {
    const Icon = { PASS: CircleCheck, FAIL: CircleX, REVIEW: TriangleAlert }[decision];
    return (
      <span className={cn(base, styles[decision].pill, large)}>
        <Icon aria-hidden className={size === "lg" ? "size-7" : "size-4"} />
        {decision}
      </span>
    );
  }

  const busy = status === "receiving" || status === "inspecting";

  return (
    <span
      className={cn(
        base,
        status === "error"
          ? "border-decision-fail/30 bg-decision-fail/12 text-decision-fail"
          : busy
            ? "border-primary/30 bg-primary/12 text-primary"
            : "border-foreground/10 bg-foreground/5 text-muted-foreground",
        large
      )}
    >
      <span
        className={cn(
          "size-1.5 rounded-full bg-current",
          busy && "animate-pulse"
        )}
      />
      {status ? pendingLabels[status] : "PENDING"}
    </span>
  );
}
