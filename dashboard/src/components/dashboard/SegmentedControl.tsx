"use client";

import { cn } from "cn";

export interface Segment<T extends string> {
  value: T;
  label: React.ReactNode;
  /** Optional count shown in a small chip. */
  count?: number;
  /** Tailwind text colour for the active state, e.g. "text-decision-pass". */
  tone?: string;
}

/** A pill-shaped toggle group: one option is always selected. */
export function SegmentedControl<T extends string>({
  value,
  onChange,
  segments,
  label,
  className,
}: {
  value: T;
  onChange: (value: T) => void;
  segments: Segment<T>[];
  label: string;
  className?: string;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className={cn(
        "inline-flex max-w-full flex-wrap items-center gap-1 rounded-xl border border-foreground/7 bg-muted/50 p-1",
        className
      )}
    >
      {segments.map((segment) => {
        const active = segment.value === value;

        return (
          <button
            key={segment.value}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => onChange(segment.value)}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-lg px-3 text-xs font-medium transition-all outline-none focus-visible:ring-2 focus-visible:ring-ring/60",
              active
                ? cn(
                    "bg-foreground/10 shadow-sm ring-1 ring-foreground/10",
                    segment.tone ?? "text-foreground"
                  )
                : "text-muted-foreground hover:bg-foreground/5 hover:text-foreground"
            )}
          >
            {segment.label}
            {segment.count !== undefined && (
              <span
                className={cn(
                  "rounded-md px-1.5 py-px text-[10px] tabular-nums",
                  active ? "bg-foreground/10" : "bg-foreground/5"
                )}
              >
                {segment.count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}
