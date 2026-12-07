"use client";

import { useMemo } from "react";
import { BarChart3, Bug, ClipboardCheck, Layers, Timer } from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  XAxis,
  YAxis,
} from "recharts";

import { useDashboardStats, useInspections } from "@/hooks/use-inspection";
import {
  EmptyState,
  ErrorState,
  Loading,
  PageHeader,
  formatLabel,
} from "@/components/dashboard/QueryState";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { YieldRing } from "@/components/dashboard/YieldRing";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import { DEFECT_COLORS, decisionsOverTime, formatBucket } from "@/lib/stats";
import { DEFECT_CLASSES, type DashboardStats } from "@/types/inspection";

const DECISION_CHART_CONFIG = {
  PASS: { label: "PASS", color: "var(--color-decision-pass)" },
  REVIEW: { label: "REVIEW", color: "var(--color-decision-review)" },
  FAIL: { label: "FAIL", color: "var(--color-decision-fail)" },
} satisfies ChartConfig;

const COUNT_CONFIG = {
  count: { label: "Defects", color: "var(--color-primary)" },
} satisfies ChartConfig;

function ChartCard({
  title,
  description,
  className,
  children,
}: {
  title: string;
  description?: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
        {description && <p className="text-xs text-muted-foreground">{description}</p>}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

export default function AnalyticsPage() {
  const { data, isLoading, isError, error, refetch } = useDashboardStats();
  const history = useInspections();
  const series = useMemo(
    () => decisionsOverTime(history.data?.inspections ?? []),
    [history.data]
  );
  const hourly = series.buckets;
  const label = (value: unknown) => formatBucket(String(value), series.stepMs);

  return (
    <div className="space-y-6">
      <PageHeader
        icon={BarChart3}
        title="Analytics"
        description="How the line is performing and where defects show up."
      />

      {isLoading ? (
        <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
          {Array.from({ length: 4 }, (_, i) => (
            <Skeleton key={i} className="h-32 rounded-2xl" />
          ))}
        </div>
      ) : isError ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : data ? (
        <Summary stats={data} />
      ) : null}

      <div className="grid gap-4 lg:grid-cols-3">
        <ChartCard
          title="Decisions over time"
          description={`Completed inspections ${series.unit} (local time).`}
          className="lg:col-span-2"
        >
          {history.isLoading ? (
            <Skeleton className="h-[280px]" />
          ) : history.isError ? (
            <ErrorState error={history.error} onRetry={() => history.refetch()} />
          ) : hourly.length === 0 ? (
            <EmptyState title="No completed inspections to chart" />
          ) : (
            <ChartContainer config={DECISION_CHART_CONFIG} className="aspect-auto h-[280px] w-full">
              <BarChart data={hourly} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                <CartesianGrid vertical={false} strokeDasharray="3 3" />
                <XAxis dataKey="time" tickLine={false} axisLine={false} minTickGap={24} tickFormatter={label} />
                <YAxis allowDecimals={false} tickLine={false} axisLine={false} width={36} />
                <ChartTooltip
                  cursor={{ fill: "oklch(1 0 0 / 5%)" }}
                  content={<ChartTooltipContent labelFormatter={label} />}
                />
                <ChartLegend content={<ChartLegendContent />} />
                <Bar dataKey="PASS" stackId="d" fill="var(--color-PASS)" />
                <Bar dataKey="REVIEW" stackId="d" fill="var(--color-REVIEW)" />
                <Bar dataKey="FAIL" stackId="d" fill="var(--color-FAIL)" radius={[6, 6, 0, 0]} />
              </BarChart>
            </ChartContainer>
          )}
        </ChartCard>

        <ChartCard title="Decision split" description="Hover a segment for its share.">
          {data && data.total_inspections > 0 ? (
            <YieldRing
              className="sm:flex-col sm:gap-5"
              counts={{
                PASS: data.pass_count,
                FAIL: data.fail_count,
                REVIEW: data.review_count,
              }}
            />
          ) : isLoading ? (
            <Skeleton className="mx-auto size-44 rounded-full" />
          ) : (
            <EmptyState title="No decisions yet" />
          )}
        </ChartCard>
      </div>

      {isLoading ? (
        <Loading label="Loading analytics..." />
      ) : data ? (
        <DefectCharts stats={data} />
      ) : null}
    </div>
  );
}

function Summary({ stats }: { stats: DashboardStats }) {
  const totalDefects = DEFECT_CLASSES.reduce(
    (sum, name) => sum + (stats.defects_by_class[name] ?? 0),
    0
  );
  const perBoard = stats.total_inspections > 0 ? totalDefects / stats.total_inspections : 0;

  return (
    <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
      <KpiCard title="Completed" value={stats.total_inspections} icon={ClipboardCheck} tone="primary" description="Inspections with a decision" />
      <KpiCard title="Defects found" value={totalDefects} icon={Bug} tone="fail" description="Across all boards" />
      <KpiCard title="Defects / board" value={perBoard} decimals={2} icon={Layers} tone="review" description="Average per inspection" />
      <KpiCard title="Avg. time" value={stats.average_inspection_time_ms} suffix=" ms" icon={Timer} tone="violet" description="Per inspection" />
    </div>
  );
}

function DefectCharts({ stats }: { stats: DashboardStats }) {
  const byClass = DEFECT_CLASSES.map((name) => ({
    name,
    label: formatLabel(name),
    count: stats.defects_by_class[name] ?? 0,
  })).sort((a, b) => b.count - a.count);

  const byRegion = Object.entries(stats.defects_by_region)
    .sort(([a], [b]) => Number(a) - Number(b))
    .map(([region, count]) => ({ region: `R${region}`, count }));

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <ChartCard title="Defects by class" description="Each class keeps its colour across the dashboard.">
        {byClass.every((row) => row.count === 0) ? (
          <EmptyState title="No defects found" description="Nice! Every inspected board was clean." />
        ) : (
          <ChartContainer config={COUNT_CONFIG} className="aspect-auto h-[260px] w-full">
            <BarChart data={byClass} layout="vertical" margin={{ top: 0, right: 32, left: 8, bottom: 0 }}>
              <XAxis type="number" hide allowDecimals={false} />
              <YAxis
                type="category"
                dataKey="label"
                tickLine={false}
                axisLine={false}
                width={110}
                className="capitalize"
              />
              <ChartTooltip cursor={{ fill: "oklch(1 0 0 / 5%)" }} content={<ChartTooltipContent hideIndicator />} />
              <Bar dataKey="count" radius={[0, 6, 6, 0]} barSize={18}>
                {byClass.map((row) => (
                  <Cell key={row.name} fill={DEFECT_COLORS[row.name]} />
                ))}
                <LabelList dataKey="count" position="right" className="fill-muted-foreground" fontSize={11} />
              </Bar>
            </BarChart>
          </ChartContainer>
        )}
      </ChartCard>

      <ChartCard title="Defects by camera region" description="Where on the board defects appear, left (R1) to right.">
        {byRegion.length === 0 ? (
          <EmptyState title="No region data yet" />
        ) : (
          <ChartContainer config={COUNT_CONFIG} className="aspect-auto h-[260px] w-full">
            <BarChart data={byRegion} margin={{ top: 16, right: 8, left: -18, bottom: 0 }}>
              <defs>
                <linearGradient id="region-fill" x1="0" x2="0" y1="0" y2="1">
                  <stop offset="0%" stopColor="var(--color-primary)" stopOpacity={0.95} />
                  <stop offset="100%" stopColor="var(--color-chart-2)" stopOpacity={0.55} />
                </linearGradient>
              </defs>
              <CartesianGrid vertical={false} strokeDasharray="3 3" />
              <XAxis dataKey="region" tickLine={false} axisLine={false} />
              <YAxis allowDecimals={false} tickLine={false} axisLine={false} width={36} />
              <ChartTooltip cursor={{ fill: "oklch(1 0 0 / 5%)" }} content={<ChartTooltipContent />} />
              <Bar dataKey="count" fill="url(#region-fill)" radius={[6, 6, 0, 0]} maxBarSize={48}>
                <LabelList dataKey="count" position="top" className="fill-muted-foreground" fontSize={11} />
              </Bar>
            </BarChart>
          </ChartContainer>
        )}
      </ChartCard>
    </div>
  );
}
