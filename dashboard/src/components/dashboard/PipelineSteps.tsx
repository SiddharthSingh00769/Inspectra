import { Camera, Check, Cpu, Radar, Split, type LucideIcon } from "lucide-react";
import { cn } from "cn";

import type { InspectionStatus } from "@/types/inspection";

interface Step {
  label: string;
  hint: string;
  icon: LucideIcon;
}

const STEPS: Step[] = [
  { label: "Detect", hint: "IR sensor sees the PCB", icon: Radar },
  { label: "Scan", hint: "Camera captures each region", icon: Camera },
  { label: "Inspect", hint: "OpenCV + AI compare to golden", icon: Cpu },
  { label: "Sort", hint: "Servo sends it to a tray", icon: Split },
];

/** Index of the step in progress for an inspection status (4 = all done). */
function activeIndex(status: InspectionStatus | null, sorted: boolean): number {
  switch (status) {
    case "receiving":
      return 1;
    case "inspecting":
      return 2;
    case "done":
      return sorted ? 4 : 3;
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
    <ol className="grid grid-cols-4 gap-2">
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
                failed && index === Math.max(current, 1) && "bg-decision-fail/15 text-decision-fail ring-decision-fail/40"
              )}
            >
              <Icon className={cn("size-4.5", active && "animate-pulse")} />
            </span>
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
