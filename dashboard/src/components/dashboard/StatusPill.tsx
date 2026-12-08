import { cn } from "cn";

type Tone = "online" | "offline" | "busy" | "idle";

const TONES: Record<Tone, { dot: string; pill: string }> = {
  online: {
    dot: "bg-decision-pass",
    pill: "border-decision-pass/25 bg-decision-pass/10 text-decision-pass",
  },
  offline: {
    dot: "bg-decision-fail",
    pill: "border-decision-fail/25 bg-decision-fail/10 text-decision-fail",
  },
  busy: {
    dot: "bg-primary",
    pill: "border-primary/25 bg-primary/10 text-primary",
  },
  idle: {
    dot: "bg-muted-foreground",
    pill: "border-foreground/10 bg-foreground/5 text-muted-foreground",
  },
};

/** A dot that pulses while something is live. */
export function PulseDot({
  tone = "online",
  pulse = true,
  className,
}: {
  tone?: Tone;
  pulse?: boolean;
  className?: string;
}) {
  return (
    <span className={cn("relative inline-flex size-2 shrink-0", className)}>
      {pulse && (
        <span
          className={cn("absolute inset-0 rounded-full animate-ping-soft", TONES[tone].dot)}
        />
      )}
      <span className={cn("relative size-2 rounded-full", TONES[tone].dot)} />
    </span>
  );
}

export function StatusPill({
  tone,
  children,
  pulse,
  className,
}: {
  tone: Tone;
  children: React.ReactNode;
  pulse?: boolean;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-2 rounded-full border px-2.5 py-1 text-xs font-medium",
        TONES[tone].pill,
        className
      )}
    >
      <PulseDot tone={tone} pulse={pulse ?? (tone === "online" || tone === "busy")} />
      {children}
    </span>
  );
}
