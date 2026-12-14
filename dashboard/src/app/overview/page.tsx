"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  CheckCircle2,
  ClipboardCheck,
  Eye,
  LayoutDashboard,
  Timer,
  XCircle,
} from "lucide-react";
import { Area, AreaChart, CartesianGrid, XAxis, YAxis } from "recharts";

import {
  useDashboardStats,
  useInspections,
  useLiveStatus,
} from "@/hooks/use-inspection";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { YieldRing } from "@/components/dashboard/YieldRing";
import { PipelineSteps } from "@/components/dashboard/PipelineSteps";
import { StatusPill } from "@/components/dashboard/StatusPill";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import {
  EmptyState,
  ErrorState,
  PageHeader,
  formatLabel,
} from "@/components/dashboard/QueryState";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import { DEFECT_COLORS, decisionsOverTime, formatBucket, percent } from "@/lib/stats";
import { DEFECT_CLASSES, type DashboardStats } from "@/types/inspection";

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
  REVIEW: { label: "REVIEW", color: "var(--color-decision-review)" },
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
    <div className="space-y-6">
      <PageHeader
        icon={LayoutDashboard}
        title="Overview"
        description="Inspection performance, machine activity and the latest boards at a glance."
      />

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

      <div className="grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Yield</CardTitle>
            <p className="text-xs text-muted-foreground">
              Share of each decision. Hover to explore.
            </p>
          </CardHeader>
          <CardContent>
            {stats.data && stats.data.total_inspections > 0 ? (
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
              <EmptyState title="No inspections yet" description="Inspect a PCB to see the yield." />
            )}
          </CardContent>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div>
              <CardTitle className="text-base">Throughput</CardTitle>
              <p className="text-xs text-muted-foreground">
                Completed inspections {throughput.unit}, by decision (local time), {periodText(period, fromDate)}.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Throughput period">
              {PERIODS.map((option) => (
                <button key={option.id} type="button" aria-pressed={period === option.id} onClick={() => setPeriod(option.id)}
                  className={`rounded-full border px-2.5 py-1 text-xs font-medium transition-colors ${period === option.id ? "border-primary bg-primary text-primary-foreground" : "border-foreground/10 bg-muted/40 text-muted-foreground hover:text-foreground"}`}>
                  {option.label}
                </button>
              ))}
              {period === "from" && (
                <input type="date" aria-label="Show throughput from this date" value={fromDate} max={today}
                  onChange={(event) => event.target.value && setFromDate(event.target.value)}
                  className="h-7 rounded-md border border-foreground/10 bg-background px-2 text-xs [color-scheme:dark]" />
              )}
            </div>
          </CardHeader>
          <CardContent>
            {inspections.isLoading ? (
              <p role="status" className="text-sm text-muted-foreground">Loading throughput…</p>
            ) : inspections.isError && !inspections.data ? (
              <ErrorState error={inspections.error} onRetry={() => inspections.refetch()} />
            ) : hourly.length === 0 ? (
              <EmptyState title="Nothing to chart yet" description="Throughput appears after the first completed inspection." />
            ) : throughput.buckets.length === 0 ? (
              <EmptyState title="No inspections in this period" description="Choose a longer period or an earlier date." />
            ) : (
              <ChartContainer config={THROUGHPUT_CONFIG} className="aspect-auto h-[240px] w-full">
                <AreaChart data={throughput.buckets} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                  <defs>
                    {(["PASS", "REVIEW", "FAIL"] as const).map((key) => (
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
                  {(["PASS", "REVIEW", "FAIL"] as const).map((key) => (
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

      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader className="flex flex-row items-center justify-between">
            <div>
              <CardTitle className="text-base">Recent inspections</CardTitle>
              <p className="text-xs text-muted-foreground">The last six boards through the machine.</p>
            </div>
            <Link href="/history" className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline">
              View all <ArrowRight className="size-3.5" />
            </Link>
          </CardHeader>
          <CardContent>
            {inspections.isLoading ? (
              <p role="status" className="text-sm text-muted-foreground">Loading inspections…</p>
            ) : inspections.isError && !inspections.data ? (
              <ErrorState error={inspections.error} onRetry={() => inspections.refetch()} />
            ) : (
              <InspectionTable inspections={inspections.data?.inspections.slice(0, 6) ?? []} />
            )}
          </CardContent>
        </Card>

        <div className="space-y-4">
          <MachineCard />
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Top defect classes</CardTitle>
            </CardHeader>
            <CardContent>
              {stats.data ? <TopDefects stats={stats.data} /> : <p className="text-sm text-muted-foreground">{stats.isError ? "Defect data unavailable." : "Loading defects…"}</p>}
            </CardContent>
          </Card>
        </div>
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
  const total = stats.total_inspections;

  return (
    <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-5">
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
        title="Review"
        value={stats.review_count}
        icon={Eye}
        tone="review"
        share={percent(stats.review_count, total)}
        description="Need an operator"
        trend={trend("REVIEW")}
      />
      <KpiCard
        className="col-span-2 xl:col-span-1"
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

function MachineCard() {
  const { data, isLoading } = useLiveStatus();
  const busy = data?.status === "receiving" || data?.status === "inspecting";

  return (
    <Card className="relative">
      <div aria-hidden="true" className="bg-dots pointer-events-none absolute inset-0 opacity-60" />
      <CardHeader className="relative flex flex-row items-center justify-between">
        <CardTitle className="text-base">Inspection activity</CardTitle>
        {data && (
          <StatusPill tone={data.machine_status === "OFFLINE" ? "offline" : busy ? "busy" : "online"}>
            {data.machine_status === "OFFLINE" ? "Backend offline" : busy ? "In progress" : "Backend online"}
          </StatusPill>
        )}
      </CardHeader>
      <CardContent className="relative space-y-4">
        {isLoading || !data ? (
          <p role="status" className="text-sm text-muted-foreground">Loading machine status…</p>
        ) : (
          <>
            <PipelineSteps status={data.status} sorted={Boolean(data.sorted_tray)} compact />
            <div className="flex items-center justify-between gap-2 rounded-xl border border-foreground/7 bg-muted/50 px-3 py-2.5 text-xs">
              <div className="min-w-0">
                <p className="text-muted-foreground">Latest board</p>
                <p className="truncate font-medium">
                  {data.board_id ?? "—"}
                  {data.total_regions > 0 && (
                    <span className="ml-1.5 text-muted-foreground">
                      · {data.regions_received}/{data.total_regions} regions
                    </span>
                  )}
                </p>
              </div>
              {data.last_decision && <DecisionBadge decision={data.last_decision} />}
            </div>
            <Link href="/live" className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline">
              Live monitoring <ArrowRight className="size-3.5" />
            </Link>
          </>
        )}
      </CardContent>
    </Card>
  );
}

function TopDefects({ stats }: { stats: DashboardStats }) {
  const rows = DEFECT_CLASSES.map((name) => ({
    name,
    count: stats.defects_by_class[name] ?? 0,
  }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 4);
  const max = Math.max(1, ...rows.map((row) => row.count));

  if (rows.every((row) => row.count === 0)) {
    return <p className="py-4 text-center text-xs text-muted-foreground">No defects found so far.</p>;
  }

  return (
    <ul className="space-y-3">
      {rows.map((row) => (
        <li key={row.name} className="group">
          <div className="mb-1.5 flex items-center justify-between text-xs">
            <span className="flex items-center gap-2 capitalize">
              <span className="size-2 rounded-full" style={{ background: DEFECT_COLORS[row.name] }} />
              {formatLabel(row.name)}
            </span>
            <span className="tabular-nums text-muted-foreground">{row.count}</span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-foreground/6">
            <div
              className="h-full rounded-full transition-all duration-700 group-hover:brightness-125"
              style={{ width: `${(row.count / max) * 100}%`, background: DEFECT_COLORS[row.name] }}
            />
          </div>
        </li>
      ))}
    </ul>
  );
}

