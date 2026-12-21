"use client";

import { useMemo, useState } from "react";
import {
  CheckCircle2,
  ClipboardCheck,
  Eye,
  LayoutDashboard,
  Timer,
  XCircle,
} from "lucide-react";
import { Area, AreaChart, CartesianGrid, XAxis, YAxis } from "recharts";

import { useDashboardStats, useInspections } from "@/hooks/use-inspection";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { YieldRing } from "@/components/dashboard/YieldRing";
import { ErrorState, PageHeader } from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import { decisionsOverTime, formatBucket, percent } from "@/lib/stats";
import { decisionCount, SHOW_REVIEW, VISIBLE_DECISIONS } from "@/lib/decisions";
import type { DashboardStats } from "@/types/inspection";

const DAY = 24 * 60 * 60_000;
type Period = "today" | "7d" | "30d" | "all" | "from";
const PERIODS: { id: Period; label: string }[] = [
  { id: "today", label: "Today" },
  { id: "7d", label: "Last 7 days" },
  { id: "30d", label: "Last 30 days" },
  { id: "all", label: "All time" },
  { id: "from", label: "From date" },
];

/** YYYY-MM-DD in local time, for the date input. */
function localDate(timestamp: number) {
  const date = new Date(timestamp);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

/** The chart window, from local midnight of the first day until now; undefined: all time. */
function periodRange(period: Period, fromDate: string): { from: number; to: number } | undefined {
  const now = Date.now();
  const midnight = (daysBack: number) => {
    const date = new Date(now - daysBack * DAY);
    date.setHours(0, 0, 0, 0);
    return date.getTime();
  };
  if (period === "today") return { from: midnight(0), to: now };
  if (period === "7d") return { from: midnight(6), to: now };
  if (period === "30d") return { from: midnight(29), to: now };
  if (period === "from") {
    const [year, month, day] = fromDate.split("-").map(Number);
    const from = new Date(year, month - 1, day).getTime();
    return Number.isFinite(from) ? { from: Math.min(from, now), to: now } : undefined;
  }
  return undefined;
}

function periodText(period: Period, fromDate: string) {
  if (period === "from") {
    const [year, month, day] = fromDate.split("-").map(Number);
    return `from ${new Date(year, month - 1, day).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })} until now`;
  }
  return PERIODS.find((option) => option.id === period)?.label.toLowerCase() ?? "";
}

const THROUGHPUT_CONFIG = {
  PASS: { label: "PASS", color: "var(--color-decision-pass)" },
  ...(SHOW_REVIEW && { REVIEW: { label: "REVIEW", color: "var(--color-decision-review)" } }),
  FAIL: { label: "FAIL", color: "var(--color-decision-fail)" },
} satisfies ChartConfig;

export default function OverviewPage() {
  const stats = useDashboardStats();
  const inspections = useInspections();
  const series = useMemo(
    () => decisionsOverTime(inspections.data?.inspections ?? []),
    [inspections.data]
  );
  const hourly = series.buckets;
  const [period, setPeriod] = useState<Period>("7d");
  const [today] = useState(() => localDate(Date.now()));
  const [fromDate, setFromDate] = useState(() => localDate(Date.now() - 6 * DAY));
  const throughput = useMemo(
    () => decisionsOverTime(inspections.data?.inspections ?? [], 30, periodRange(period, fromDate)),
    [inspections.data, period, fromDate]
  );
  const label = (value: unknown) => formatBucket(String(value), throughput.stepMs);
  const trend = (key: "total" | "PASS" | "FAIL" | "REVIEW") =>
    hourly.slice(-16).map((bucket) => bucket[key]);

  return (
    <div className="flex h-full flex-col gap-2 md:gap-[clamp(0.5rem,2dvh,1.5rem)]">
      <div className="max-md:[&_p]:hidden [@media(max-height:650px)]:[&_p]:hidden [@media(max-height:500px)]:hidden">
        <PageHeader
          icon={LayoutDashboard}
          title="Overview"
          description="Inspection totals, yield and throughput."
        />
      </div>

      {((stats.isError && stats.data) || (inspections.isError && inspections.data)) && (
        <p role="status" className="text-sm text-decision-review">Could not refresh all data. Showing the last successful update; retrying automatically.</p>
      )}

      {stats.isLoading ? (
        <p role="status" className="text-sm text-muted-foreground">Loading overview…</p>
      ) : stats.isError && !stats.data ? (
        <ErrorState error={stats.error} onRetry={() => stats.refetch()} />
      ) : stats.data ? (
        <KpiRow stats={stats.data} trend={trend} />
      ) : null}

      <div className="grid min-h-0 flex-1 grid-rows-[min(22dvh,13rem)_minmax(0,1fr)] gap-2.5 min-[34rem]:grid-cols-3 min-[34rem]:grid-rows-1 md:gap-4">
        <Card className="min-h-0 max-md:[--card-spacing:0.625rem] [@media(max-height:500px)]:[--card-spacing:0.5rem]">
          <CardHeader className="shrink-0">
            <CardTitle className="text-base">Yield</CardTitle>
            <p className="hidden text-xs text-muted-foreground md:block [@media(max-height:650px)]:hidden">
              Share of each decision
            </p>
          </CardHeader>
          <CardContent className="flex min-h-0 flex-1 items-center justify-center">
            {stats.data && decisionCount(stats.data.pass_count, stats.data.fail_count, stats.data.review_count) > 0 ? (
              <YieldRing
                counts={{
                  PASS: stats.data.pass_count,
                  FAIL: stats.data.fail_count,
                  REVIEW: stats.data.review_count,
                }}
              />
            ) : stats.isLoading ? (
              <p role="status" className="text-sm text-muted-foreground">Loading yield…</p>
            ) : (
              <p className="text-center text-sm text-muted-foreground">Inspect a PCB to see the yield.</p>
            )}
          </CardContent>
        </Card>

        <Card className="min-h-0 min-w-0 min-[34rem]:col-span-2 max-md:[--card-spacing:0.625rem] [@media(max-height:500px)]:[--card-spacing:0.5rem]">
          <CardHeader className="shrink-0 gap-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="text-base">Throughput</CardTitle>
              <select aria-label="Throughput period" className="rounded-lg border bg-card p-1.5 text-xs xl:hidden"
                value={period} onChange={(event) => setPeriod(event.target.value as Period)}>
                {PERIODS.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
              </select>
              <div className="hidden items-center gap-1.5 xl:flex" role="group" aria-label="Throughput period">
                {PERIODS.map((option) => (
                  <button key={option.id} type="button" aria-pressed={period === option.id} onClick={() => setPeriod(option.id)}
                    className={`rounded-full border px-2.5 py-1 text-xs font-medium transition-colors ${period === option.id ? "border-primary bg-primary text-primary-foreground" : "border-foreground/10 bg-muted/40 text-muted-foreground hover:text-foreground"}`}>
                    {option.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="flex items-center justify-between gap-2 [@media(max-height:600px)]:not-has-[input]:hidden">
              <p className="text-xs text-muted-foreground">
                Inspections {throughput.unit}<span className="hidden md:inline">, {periodText(period, fromDate)} (local time)</span>
              </p>
              {period === "from" && (
                <input type="date" aria-label="Show throughput from this date" value={fromDate} max={today}
                  onChange={(event) => event.target.value && setFromDate(event.target.value)}
                  className="h-7 rounded-md border border-foreground/10 bg-background px-2 text-xs [color-scheme:dark]" />
              )}
            </div>
          </CardHeader>
          <CardContent className="flex min-h-0 flex-1 items-center justify-center">
            {inspections.isLoading ? (
              <p role="status" className="text-sm text-muted-foreground">Loading throughput…</p>
            ) : inspections.isError && !inspections.data ? (
              <ErrorState error={inspections.error} onRetry={() => inspections.refetch()} />
            ) : hourly.length === 0 ? (
              <p className="text-center text-sm text-muted-foreground">Throughput appears after the first completed inspection.</p>
            ) : throughput.buckets.length === 0 ? (
              <p className="text-center text-sm text-muted-foreground">No inspections in this period. Choose a longer period or an earlier date.</p>
            ) : (
              <ChartContainer config={THROUGHPUT_CONFIG} className="aspect-auto h-full w-full">
                <AreaChart data={throughput.buckets} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                  <defs>
                    {VISIBLE_DECISIONS.map((key) => (
                      <linearGradient key={key} id={`fill-${key}`} x1="0" x2="0" y1="0" y2="1">
                        <stop offset="5%" stopColor={`var(--color-${key})`} stopOpacity={0.45} />
                        <stop offset="95%" stopColor={`var(--color-${key})`} stopOpacity={0.02} />
                      </linearGradient>
                    ))}
                  </defs>
                  <CartesianGrid vertical={false} strokeDasharray="3 3" />
                  <XAxis dataKey="time" tickLine={false} axisLine={false} minTickGap={32} tickFormatter={label} />
                  <YAxis allowDecimals={false} tickLine={false} axisLine={false} width={36} />
                  <ChartTooltip
                    cursor={{ stroke: "oklch(1 0 0 / 20%)" }}
                    content={<ChartTooltipContent labelFormatter={label} />}
                  />
                  {VISIBLE_DECISIONS.map((key) => (
                    <Area
                      key={key}
                      dataKey={key}
                      type="monotone"
                      stackId="d"
                      stroke={`var(--color-${key})`}
                      strokeWidth={2}
                      fill={`url(#fill-${key})`}
                      isAnimationActive={false}
                    />
                  ))}
                </AreaChart>
              </ChartContainer>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

function KpiRow({
  stats,
  trend,
}: {
  stats: DashboardStats;
  trend: (key: "total" | "PASS" | "FAIL" | "REVIEW") => number[];
}) {
  const total = decisionCount(stats.pass_count, stats.fail_count, stats.review_count);

  return (
    <div className={`grid shrink-0 grid-cols-2 gap-2.5 md:gap-4 ${SHOW_REVIEW ? "xl:grid-cols-5" : "min-[34rem]:grid-cols-4"}`}>
      <KpiCard
        title="Inspected"
        value={total}
        icon={ClipboardCheck}
        tone="primary"
        description="Completed inspections"
        trend={trend("total")}
      />
      <KpiCard
        title="Passed"
        value={stats.pass_count}
        icon={CheckCircle2}
        tone="pass"
        share={percent(stats.pass_count, total)}
        description={`${percent(stats.pass_count, total)}% of boards`}
        trend={trend("PASS")}
      />
      <KpiCard
        title="Failed"
        value={stats.fail_count}
        icon={XCircle}
        tone="fail"
        share={percent(stats.fail_count, total)}
        description={`${percent(stats.fail_count, total)}% rejected`}
        trend={trend("FAIL")}
      />
      {SHOW_REVIEW && <KpiCard
        title="Review"
        value={stats.review_count}
        icon={Eye}
        tone="review"
        share={percent(stats.review_count, total)}
        description="Need an operator"
        trend={trend("REVIEW")}
      />}
      <KpiCard
        className={SHOW_REVIEW ? "col-span-2 xl:col-span-1" : undefined}
        title="Avg. time"
        value={stats.average_inspection_time_ms}
        suffix=" ms"
        icon={Timer}
        tone="violet"
        description="Per inspection, end to end"
      />
    </div>
  );
}

