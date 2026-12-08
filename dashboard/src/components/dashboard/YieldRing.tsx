"use client";

import { useState } from "react";
import { cn } from "cn";

import { CountUp } from "@/components/dashboard/Motion";
import { DECISION_COLORS, percent } from "@/lib/stats";
import type { Decision } from "@/types/inspection";

const ORDER: Decision[] = ["PASS", "REVIEW", "FAIL"];
const RADIUS = 42;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;
const GAP = 1.2; // gap between segments, in % of the ring

/**
 * Donut of PASS / REVIEW / FAIL. The centre shows the pass rate, or the
 * share of the segment (or legend row) under the pointer.
 */
export function YieldRing({
  counts,
  className,
}: {
  counts: Record<Decision, number>;
  className?: string;
}) {
  const [active, setActive] = useState<Decision | null>(null);
  const total = ORDER.reduce((sum, key) => sum + counts[key], 0);
  const visible = ORDER.filter((key) => counts[key] > 0);
  const focus: Decision = active ?? "PASS";

  const gap = visible.length > 1 ? GAP : 0;
  const shares = visible.map((key) => (counts[key] / total) * 100);
  const segments = visible.map((key, index) => ({
    key,
    // Sum of the shares before this one.
    start: shares.slice(0, index).reduce((sum, share) => sum + share, 0),
    length: Math.max(0, shares[index] - gap),
  }));

  return (
    <div className={cn("flex flex-col items-center gap-5 sm:flex-row sm:gap-7", className)}>
      <div className="relative size-44 shrink-0">
        <svg viewBox="0 0 100 100" className="size-full -rotate-90">
          <circle
            cx="50"
            cy="50"
            r={RADIUS}
            fill="none"
            stroke="oklch(1 0 0 / 7%)"
            strokeWidth="9"
          />
          {segments.map((segment) => (
            <circle
              key={segment.key}
              cx="50"
              cy="50"
              r={RADIUS}
              fill="none"
              stroke={DECISION_COLORS[segment.key]}
              strokeWidth={active === segment.key ? 11.5 : 9}
              strokeLinecap="round"
              strokeDasharray={`${(segment.length / 100) * CIRCUMFERENCE} ${CIRCUMFERENCE}`}
              strokeDashoffset={-(segment.start / 100) * CIRCUMFERENCE}
              opacity={active && active !== segment.key ? 0.35 : 1}
              className="cursor-pointer transition-all duration-300"
              onPointerEnter={() => setActive(segment.key)}
              onPointerLeave={() => setActive(null)}
            />
          ))}
        </svg>
        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-3xl font-semibold" style={{ color: DECISION_COLORS[focus] }}>
            <CountUp value={percent(counts[focus], total)} suffix="%" />
          </span>
          <span className="text-[11px] tracking-wide text-muted-foreground uppercase">
            {focus === "PASS" ? "pass rate" : focus.toLowerCase()}
          </span>
        </div>
      </div>

      <ul className="w-full space-y-1.5">
        {ORDER.map((key) => (
          <li key={key}>
            <button
              type="button"
              onPointerEnter={() => setActive(key)}
              onPointerLeave={() => setActive(null)}
              onFocus={() => setActive(key)}
              onBlur={() => setActive(null)}
              className={cn(
                "flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left text-sm transition-colors",
                active === key ? "bg-foreground/6" : "hover:bg-foreground/4"
              )}
            >
              <span className="size-2.5 rounded-full" style={{ background: DECISION_COLORS[key] }} />
              <span className="flex-1 font-medium">{key}</span>
              <span className="tabular-nums text-muted-foreground">{counts[key]}</span>
              <span className="w-10 text-right text-xs tabular-nums text-muted-foreground">
                {percent(counts[key], total)}%
              </span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
