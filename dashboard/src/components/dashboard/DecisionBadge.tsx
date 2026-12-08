import { cn } from "cn";
import type { Decision, InspectionStatus } from "@/types/inspection";

const styles: Record<Decision, { pill: string; dot: string }> = {
  PASS: {
    pill: "border-decision-pass/30 bg-decision-pass/12 text-decision-pass",
    dot: "bg-decision-pass",
  },
  FAIL: {
    pill: "border-decision-fail/30 bg-decision-fail/12 text-decision-fail",
    dot: "bg-decision-fail",
  },
  REVIEW: {
    pill: "border-decision-review/30 bg-decision-review/12 text-decision-review",
    dot: "bg-decision-review",
  },
};

const pendingLabels: Record<InspectionStatus, string> = {
  receiving: "RECEIVING",
  inspecting: "INSPECTING",
  done: "PENDING",
  error: "ERROR",
};

const base =
  "inline-flex h-6 w-fit shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-[11px] font-semibold tracking-wide whitespace-nowrap";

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
  const large = size === "lg" && "h-8 px-3.5 text-sm";

  if (decision) {
    return (
      <span className={cn(base, styles[decision].pill, large)}>
        <span className={cn("size-1.5 rounded-full", styles[decision].dot)} />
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
