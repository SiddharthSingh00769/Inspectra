"use client";

import { useId } from "react";
import type { LucideIcon } from "lucide-react";
import { cn } from "cn";

import { CountUp } from "@/components/dashboard/Motion";

export type Tone = "primary" | "pass" | "fail" | "review" | "violet" | "neutral";

const TONES: Record<Tone, { text: string; tile: string; glow: string; stroke: string }> = {
  primary: {
    text: "text-primary",
    tile: "bg-primary/12 ring-primary/25",
    glow: "from-primary/15",
    stroke: "var(--color-primary)",
  },
  pass: {
    text: "text-decision-pass",
    tile: "bg-decision-pass/12 ring-decision-pass/25",
    glow: "from-decision-pass/15",
    stroke: "var(--color-decision-pass)",
  },
  fail: {
    text: "text-decision-fail",
    tile: "bg-decision-fail/12 ring-decision-fail/25",
    glow: "from-decision-fail/15",
    stroke: "var(--color-decision-fail)",
  },
  review: {
    text: "text-decision-review",
    tile: "bg-decision-review/12 ring-decision-review/25",
    glow: "from-decision-review/15",
    stroke: "var(--color-decision-review)",
  },
  violet: {
    text: "text-chart-2",
    tile: "bg-chart-2/12 ring-chart-2/25",
    glow: "from-chart-2/15",
    stroke: "var(--color-chart-2)",
  },
  neutral: {
    text: "text-muted-foreground",
    tile: "bg-foreground/5 ring-foreground/10",
    glow: "from-white/5",
    stroke: "var(--color-muted-foreground)",
  },
};

/** A tiny line chart of recent values; draws nothing for fewer than 2 points. */
export function Sparkline({
  values,
  color,
  className,
}: {
  values: number[];
  color: string;
  className?: string;
}) {
  const id = useId();
  if (values.length < 2) return null;

  const max = Math.max(1, ...values);
  const points = values.map((value, index) => [
    (index / (values.length - 1)) * 100,
    28 - (value / max) * 24,
  ]);
  const line = points.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(" ");

  return (
    <svg
      viewBox="0 0 100 30"
      preserveAspectRatio="none"
      className={cn("h-9 w-full overflow-visible", className)}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.35" />
          <stop offset="100%" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <polygon points={`0,30 ${line} 100,30`} fill={`url(#${id})`} />
      <polyline
        points={line}
        fill="none"
        stroke={color}
        strokeWidth="1.6"
        strokeLinejoin="round"
        strokeLinecap="round"
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}

interface KpiCardProps {
  title: string;
  value: number;
  icon: LucideIcon;
  /** Small text under the value. */
  description?: React.ReactNode;
  tone?: Tone;
  decimals?: number;
  suffix?: string;
  /** Recent values for a sparkline along the bottom. */
  trend?: number[];
  /** 0–100: draws a thin share bar under the value. */
  share?: number;
  className?: string;
}

export function KpiCard({
  title,
  value,
  icon: Icon,
  description,
  tone = "primary",
  decimals = 0,
  suffix = "",
  trend,
  share,
  className,
}: KpiCardProps) {
  const style = TONES[tone];

  return (
    <div
      className={cn(
        "group relative min-w-0 overflow-hidden rounded-2xl bg-card p-2.5 shadow-sm md:p-4 xl:p-5 [@media(max-height:700px)]:p-2",
        className
      )}
    >
      {/* Coloured glow in the corner, stronger on hover. */}
      <div
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute -top-16 -right-16 size-40 rounded-full bg-gradient-to-br to-transparent opacity-60 blur-2xl transition-opacity duration-300 group-hover:opacity-100",
          style.glow
        )}
      />

      <div className="relative flex items-center justify-between gap-1">
        <p className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
          {title}
        </p>
        <div className={cn("flex size-6 shrink-0 items-center justify-center rounded-lg ring-1 md:size-8 xl:size-9 [@media(max-height:700px)]:size-5", style.tile)}>
          <Icon className={cn("size-4.5", style.text)} />
        </div>
      </div>

      <p className="relative mt-1 text-2xl font-semibold tabular-nums md:text-3xl xl:text-4xl [@media(max-height:700px)]:text-xl">
        <CountUp value={value} decimals={decimals} />
        {suffix && <span className="text-base text-muted-foreground">{suffix}</span>}
      </p>

      {share !== undefined && (
        <div className="relative mt-2 h-1 overflow-hidden rounded-full bg-foreground/8 max-md:hidden [@media(max-height:550px)]:hidden">
          <div
            className="h-full rounded-full transition-all duration-700"
            style={{ width: `${Math.min(100, Math.max(0, share))}%`, background: style.stroke }}
          />
        </div>
      )}

      {description && (
        <p className="relative mt-2 text-xs text-muted-foreground max-md:hidden [@media(max-height:600px)]:hidden">{description}</p>
      )}

      {trend && trend.length > 1 && (
        <Sparkline values={trend} color={style.stroke} className="relative mt-3 -mb-1 max-md:hidden [@media(max-height:700px)]:hidden" />
      )}
    </div>
  );
}
