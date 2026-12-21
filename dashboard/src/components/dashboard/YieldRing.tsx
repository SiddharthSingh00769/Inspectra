"use client";

import { useState } from "react";
import { cn } from "cn";

import { CountUp } from "@/components/dashboard/Motion";
import { DECISION_COLORS, percent } from "@/lib/stats";
import type { Decision } from "@/types/inspection";
import { VISIBLE_DECISIONS as ORDER } from "@/lib/decisions";

const RADIUS = 42;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;
const GAP = 1.2; // gap between segments, in % of the ring

/**
 * Donut of visible decisions. The centre shows the pass rate, or the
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
    <div className={cn("flex size-full items-center justify-center gap-3 [container-type:size] min-[34rem]:flex-col [@media(max-height:500px)]:gap-1", className)}>
      <div className="relative size-[min(100cqh,36cqw)] shrink-0 min-[34rem]:size-[min(100cqw,calc(100cqh-5.5rem),18rem)] [@media(max-height:500px)]:size-[min(100cqw,calc(100cqh-3.5rem))]">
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
          <span className="text-[clamp(1rem,7cqw,1.5rem)] font-semibold md:text-[clamp(1rem,min(12cqw,10cqh),2.75rem)]" style={{ color: DECISION_COLORS[focus] }}>
            <CountUp value={percent(counts[focus], total)} suffix="%" />
          </span>
          <span className="text-[0.625rem] tracking-wide text-muted-foreground uppercase md:text-xs [@media(max-height:650px)]:hidden">
            {focus === "PASS" ? "pass rate" : focus.toLowerCase()}
          </span>
        </div>
      </div>

      <ul className="w-full min-w-0 max-w-xs space-y-1">
        {ORDER.map((key) => (
          <li key={key}>
            <button
              type="button"
              onPointerEnter={() => setActive(key)}
              onPointerLeave={() => setActive(null)}
              onFocus={() => setActive(key)}
              onBlur={() => setActive(null)}
              className={cn(
                "flex w-full items-center gap-2 rounded-lg px-1.5 py-1.5 text-left text-xs transition-colors lg:text-sm [@media(max-height:500px)]:py-0.5",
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
