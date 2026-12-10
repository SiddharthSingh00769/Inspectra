import { Camera, Check, Cpu, Split, type LucideIcon } from "lucide-react";
import { cn } from "cn";

import type { InspectionStatus } from "@/types/inspection";

interface Step {
  label: string;
  hint: string;
  icon: LucideIcon;
}

const STEPS: Step[] = [
  { label: "Receive", hint: "Region images arrive", icon: Camera },
  { label: "Inspect", hint: "Compare with the reference", icon: Cpu },
  { label: "Sort", hint: "Tray recorded after inspection", icon: Split },
];

/** Index of the step in progress for an inspection status (4 = all done). */
function activeIndex(status: InspectionStatus | null, sorted: boolean): number {
  switch (status) {
    case "receiving":
      return 0;
    case "inspecting":
      return 1;
    case "done":
      return sorted ? 3 : 2;
    default:
      return -1;
  }
}

/**
 * The machine's four stages as a stepper: finished steps are green, the
 * current one glows, later ones are dim.
 */
export function PipelineSteps({
  status,
  sorted = false,
  compact = false,
}: {
  status: InspectionStatus | null;
  sorted?: boolean;
  compact?: boolean;
}) {
  const current = activeIndex(status, sorted);
  const failed = status === "error";

  return (
    <ol className="grid grid-cols-3 gap-2" aria-label="Inspection progress">
      {STEPS.map((step, index) => {
        const done = index < current;
        const active = index === current && !failed;
        const Icon = done ? Check : step.icon;

        return (
          <li key={step.label} className="relative flex flex-col items-center text-center">
            {index > 0 && (
              <span
                aria-hidden="true"
                className={cn(
                  "absolute top-5 right-1/2 h-px w-full -translate-y-1/2",
                  index <= current
                    ? "bg-gradient-to-r from-decision-pass/70 to-primary/70"
                    : "bg-foreground/10"
                )}
              />
            )}
            <span
              className={cn(
                "relative z-10 flex size-10 items-center justify-center rounded-xl ring-1 transition-all duration-500",
                done && "bg-decision-pass/15 text-decision-pass ring-decision-pass/30",
                active && "bg-primary/20 text-primary shadow-[0_0_24px_-4px] shadow-primary/60 ring-primary/50",
                !done && !active && "bg-foreground/4 text-muted-foreground ring-foreground/10",
              )}
            >
              <Icon className={cn("size-4.5", active && "animate-pulse")} />
            </span>
            {!compact && <span className="mt-1 text-[11px] text-muted-foreground">{done ? "Complete" : active ? (index === 2 ? "Awaiting confirmation" : "In progress") : failed ? "Unavailable" : "Pending"}</span>}
            <span
              className={cn(
                "mt-2 text-xs font-medium",
                active ? "text-primary" : done ? "text-foreground" : "text-muted-foreground"
              )}
            >
              {step.label}
            </span>
            {!compact && (
              <span className="mt-0.5 hidden text-[11px] leading-tight text-muted-foreground sm:block">
                {step.hint}
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}
