"use client";

import { useDashboardStats } from "@/hooks/use-inspection";
import {
  ErrorState,
  Loading,
  PageHeader,
  formatLabel,
} from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DEFECT_CLASSES } from "@/types/inspection";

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

  return (
    <div className="space-y-6">
      <PageHeader
        title="Analytics"
        description="Inspection performance and defect distribution."
      />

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
    { name: "PASS", count: stats.pass_count, color: "bg-green-500" },
    { name: "FAIL", count: stats.fail_count, color: "bg-red-500" },
    { name: "REVIEW", count: stats.review_count, color: "bg-amber-500" },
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
