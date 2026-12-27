"use client";

import { useMemo, useState } from "react";
import {
  CheckCircle2,
  ClipboardCheck,
  LayoutDashboard,
  Timer,
  XCircle,
} from "lucide-react";
import { Bar, BarChart, CartesianGrid, XAxis, YAxis } from "recharts";

import { useDashboardStats, useInspections } from "@/hooks/use-inspection";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { YieldRing } from "@/components/dashboard/YieldRing";
import { ErrorState, PageHeader } from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ChartContainer,
  ChartTooltip,
  type ChartConfig,
} from "@/components/ui/chart";
import { decisionsOverTime, percent } from "@/lib/stats";
import { decisionCount, VISIBLE_DECISIONS } from "@/lib/decisions";
import type { DashboardStats } from "@/types/inspection";

import { throughputSeries, type Period } from "./throughput";

const DAY = 24 * 60 * 60_000;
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

const THROUGHPUT_CONFIG = {
  PASS: { label: "Passed", color: "var(--color-decision-pass)" },
  FAIL: { label: "Failed", color: "var(--color-decision-fail)" },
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
    () => throughputSeries(inspections.data?.inspections ?? [], period, fromDate, inspections.dataUpdatedAt),
    [inspections.data, inspections.dataUpdatedAt, period, fromDate]
  );
  const trend = (key: "total" | "PASS" | "FAIL") =>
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
            {stats.data && decisionCount(stats.data.pass_count, stats.data.fail_count) > 0 ? (
              <YieldRing
                counts={{
                  PASS: stats.data.pass_count,
                  FAIL: stats.data.fail_count,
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
              <CardTitle className="text-base">Inspection Throughput</CardTitle>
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
            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs">
              <p className="text-muted-foreground">
                PCBs inspected per {throughput.unit} <span className="hidden md:inline">(local time)</span>
              </p>
              <div className="flex items-center gap-3">
                {VISIBLE_DECISIONS.map((key) => (
                  <span key={key} className="flex items-center gap-1.5">
                    <span className="size-2.5 rounded-sm" style={{ backgroundColor: THROUGHPUT_CONFIG[key].color }} />
                    {THROUGHPUT_CONFIG[key].label}
                  </span>
                ))}
              </div>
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
              <ChartContainer config={THROUGHPUT_CONFIG} className="aspect-auto h-full w-full [container-type:size]">
                <BarChart data={throughput.buckets} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                  <CartesianGrid vertical={false} strokeDasharray="3 3" />
                  <XAxis dataKey="label" tickLine={false} axisLine={false} minTickGap={12} interval="preserveStartEnd" />
                  <YAxis
                    allowDecimals={false} tickLine={false} axisLine={false} width={54}
                    label={{
                      value: "Number of PCBs inspected", angle: -90, position: "insideLeft",
                      style: { textAnchor: "middle" }, className: "fill-muted-foreground [@container(height<210px)]:hidden",
                    }}
                  />
                  <ChartTooltip
                    cursor={{ fillOpacity: 0.4 }}
                    content={({ active, payload }) => {
                      const bucket: (typeof throughput.buckets)[number] | undefined = payload?.[0]?.payload;
                      if (!active || !bucket) return null;
                      return (
                        <div className="rounded-lg border bg-popover p-3 text-xs text-popover-foreground shadow-md">
                          <div className="mb-2 text-muted-foreground">{bucket.range}</div>
                          <div className="flex justify-between gap-5 font-semibold">Total inspected <span>{bucket.total}</span></div>
                          {VISIBLE_DECISIONS.map((key) => (
                            <div key={key} className="mt-1 flex items-center gap-2">
                              <span className="size-2 rounded-sm" style={{ backgroundColor: THROUGHPUT_CONFIG[key].color }} />
                              {THROUGHPUT_CONFIG[key].label}
                              <span className="ml-auto tabular-nums">{bucket[key]}</span>
                            </div>
                          ))}
                        </div>
                      );
                    }}
                  />
                  {VISIBLE_DECISIONS.map((key) => (
                    <Bar key={key} dataKey={key} stackId="inspections" maxBarSize={56}
                      fill={`var(--color-${key})`} isAnimationActive={false} />
                  ))}
                </BarChart>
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
  trend: (key: "total" | "PASS" | "FAIL") => number[];
}) {
  const total = decisionCount(stats.pass_count, stats.fail_count);

  return (
    <div className="grid shrink-0 grid-cols-2 gap-2.5 min-[34rem]:grid-cols-4 md:gap-4">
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
      <KpiCard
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

