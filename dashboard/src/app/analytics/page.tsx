"use client";

import { useMemo } from "react";

import { useDashboardStats, useInspections } from "@/hooks/use-inspection";
import {
  ErrorState,
  Loading,
  PageHeader,
  formatLabel,
} from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  ChartContainer,
  ChartLegend,
  ChartLegendContent,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import {
  Bar as RechartsBar,
  BarChart,
  CartesianGrid,
  XAxis,
  YAxis,
} from "recharts";
import {
  DEFECT_CLASSES,
  type InspectionSummary,
} from "@/types/inspection";

const DECISION_CHART_CONFIG = {
  PASS: { label: "PASS", color: "var(--color-decision-pass)" },
  FAIL: { label: "FAIL", color: "var(--color-decision-fail)" },
  REVIEW: { label: "REVIEW", color: "var(--color-decision-review)" },
} satisfies ChartConfig;

interface HourlyDecisions {
  hour: string;
  PASS: number;
  FAIL: number;
  REVIEW: number;
}

function aggregateDecisionsByHour(
  inspections: InspectionSummary[]
): HourlyDecisions[] {
  const buckets = new Map<number, HourlyDecisions>();

  for (const inspection of inspections) {
    if (inspection.status !== "done" || inspection.decision === null) continue;

    const timestamp = Date.parse(inspection.created_at);
    if (!Number.isFinite(timestamp)) continue;

    const hour = Math.floor(timestamp / 3_600_000) * 3_600_000;
    let bucket = buckets.get(hour);

    if (!bucket) {
      bucket = {
        hour: new Date(hour).toISOString(),
        PASS: 0,
        FAIL: 0,
        REVIEW: 0,
      };
      buckets.set(hour, bucket);
    }

    bucket[inspection.decision] += 1;
  }

  return Array.from(buckets.values()).sort(
    (a, b) => Date.parse(a.hour) - Date.parse(b.hour)
  );
}

function formatHour(value: string): string {
  return new Date(value).toLocaleString(undefined, {
    timeZone: "UTC",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    hour12: false,
  });
}

function Bar({
  label,
  count,
  max,
  color,
}: {
  label: string;
  count: number;
  max: number;
  color: string;
}) {
  return (
    <div>
      <div className="mb-2 flex justify-between gap-3 text-sm">
        <span className="capitalize">{label}</span>
        <span className="tabular-nums">{count}</span>
      </div>
      <div className="h-3 rounded-full bg-muted">
        <div
          className={`h-3 rounded-full ${color}`}
          style={{ width: `${(count / max) * 100}%` }}
        />
      </div>
    </div>
  );
}

export default function AnalyticsPage() {
  const { data, isLoading, isError, error, refetch } = useDashboardStats();
  const {
    data: history,
    isLoading: isHistoryLoading,
    isError: isHistoryError,
    error: historyError,
    refetch: refetchHistory,
  } = useInspections();
  const hourlyDecisions = useMemo(
    () => aggregateDecisionsByHour(history?.inspections ?? []),
    [history]
  );

  return (
    <div className="space-y-6">
      <PageHeader
        title="Analytics"
        description="Inspection performance and defect distribution."
      />

      <Card>
        <CardHeader>
          <CardTitle>Decisions over time</CardTitle>
          <p className="text-sm text-muted-foreground">
            Completed inspections grouped by UTC hour.
          </p>
        </CardHeader>
        <CardContent>
          {isHistoryLoading ? (
            <Loading label="Loading inspection history..." />
          ) : isHistoryError ? (
            <ErrorState error={historyError} onRetry={() => refetchHistory()} />
          ) : hourlyDecisions.length === 0 ? (
            <p className="py-8 text-center text-sm text-muted-foreground">
              No completed inspections with decisions to chart.
            </p>
          ) : (
            <ChartContainer
              config={DECISION_CHART_CONFIG}
              className="h-[280px] w-full aspect-auto"
            >
              <BarChart
                data={hourlyDecisions}
                accessibilityLayer
                margin={{ top: 8, right: 12, left: -16, bottom: 4 }}
              >
                <CartesianGrid vertical={false} />
                <XAxis
                  dataKey="hour"
                  tickLine={false}
                  axisLine={false}
                  minTickGap={24}
                  tickFormatter={formatHour}
                />
                <YAxis
                  allowDecimals={false}
                  tickLine={false}
                  axisLine={false}
                  width={32}
                />
                <ChartTooltip
                  cursor={false}
                  content={
                    <ChartTooltipContent
                      labelFormatter={(value) => `${formatHour(String(value))} UTC`}
                    />
                  }
                />
                <ChartLegend content={<ChartLegendContent />} />
                <RechartsBar dataKey="PASS" stackId="decisions" fill="var(--color-PASS)" />
                <RechartsBar dataKey="FAIL" stackId="decisions" fill="var(--color-FAIL)" />
                <RechartsBar dataKey="REVIEW" stackId="decisions" fill="var(--color-REVIEW)" />
              </BarChart>
            </ChartContainer>
          )}
        </CardContent>
      </Card>

      {isLoading ? (
        <Loading label="Loading analytics..." />
      ) : isError ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : data ? (
        <AnalyticsContent stats={data} />
      ) : null}
    </div>
  );
}

function AnalyticsContent({
  stats,
}: {
  stats: NonNullable<ReturnType<typeof useDashboardStats>["data"]>;
}) {
  const decisions = [
    { name: "PASS", count: stats.pass_count, color: "bg-decision-pass" },
    { name: "FAIL", count: stats.fail_count, color: "bg-decision-fail" },
    { name: "REVIEW", count: stats.review_count, color: "bg-decision-review" },
  ];

  const defectsByClass = DEFECT_CLASSES.map((name) => ({
    name,
    count: stats.defects_by_class[name] ?? 0,
  }));

  const defectsByRegion = Object.entries(stats.defects_by_region).sort(
    ([a], [b]) => Number(a) - Number(b)
  );

  const totalDefects = defectsByClass.reduce((sum, x) => sum + x.count, 0);

  const maxDecision = Math.max(1, ...decisions.map((x) => x.count));
  const maxClass = Math.max(1, ...defectsByClass.map((x) => x.count));
  const maxRegion = Math.max(1, ...defectsByRegion.map(([, count]) => count));

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <Card className="lg:col-span-2">
        <CardHeader>
          <CardTitle>Summary</CardTitle>
        </CardHeader>
        <CardContent className="grid grid-cols-2 gap-4 sm:grid-cols-3">
          <div>
            <p className="text-sm text-muted-foreground">Completed inspections</p>
            <p className="mt-1 text-xl font-semibold">{stats.total_inspections}</p>
          </div>
          <div>
            <p className="text-sm text-muted-foreground">Total defects</p>
            <p className="mt-1 text-xl font-semibold">{totalDefects}</p>
          </div>
          <div>
            <p className="text-sm text-muted-foreground">Avg. inspection time</p>
            <p className="mt-1 text-xl font-semibold">
              {stats.average_inspection_time_ms} ms
            </p>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Inspection Decisions</CardTitle>
        </CardHeader>
        <CardContent className="space-y-5">
          {decisions.map((item) => (
            <Bar
              key={item.name}
              label={item.name}
              count={item.count}
              max={maxDecision}
              color={item.color}
            />
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Defects by Region</CardTitle>
        </CardHeader>
        <CardContent className="space-y-5">
          {defectsByRegion.map(([region, count]) => (
            <Bar
              key={region}
              label={`Region ${region}`}
              count={count}
              max={maxRegion}
              color="bg-slate-500"
            />
          ))}
        </CardContent>
      </Card>

      <Card className="lg:col-span-2">
        <CardHeader>
          <CardTitle>Defects by Class</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-5 sm:grid-cols-2">
          {defectsByClass.map((item) => (
            <Bar
              key={item.name}
              label={formatLabel(item.name)}
              count={item.count}
              max={maxClass}
              color="bg-blue-600"
            />
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
