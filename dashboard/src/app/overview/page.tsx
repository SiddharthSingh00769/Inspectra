"use client";

import {
  Activity,
  AlertTriangle,
  CheckCircle,
  ClipboardCheck,
  Timer,
} from "lucide-react";

import { useDashboardStats, useHealth, useInspections } from "@/hooks/use-inspection";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { MachineStatus } from "@/components/dashboard/MachineStatus";
import { ErrorState, Loading, PageHeader } from "@/components/dashboard/QueryState";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export default function OverviewPage() {
  const stats = useDashboardStats();
  const inspections = useInspections();
  const health = useHealth();

  return (
    <div className="space-y-6 sm:space-y-8">
      <PageHeader
        title="Overview Dashboard"
        description="Monitor PCB inspection performance and machine status."
      />

      {stats.isLoading ? (
        <Loading label="Loading statistics..." />
      ) : stats.isError ? (
        <ErrorState error={stats.error} onRetry={() => stats.refetch()} />
      ) : stats.data ? (
        <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-5">
          <KpiCard
            title="Total Inspected"
            value={stats.data.total_inspections}
            icon={ClipboardCheck}
            description="Completed inspections"
            iconColor="text-blue-600"
          />
          <KpiCard
            title="PASS"
            value={stats.data.pass_count}
            icon={CheckCircle}
            description="Boards passed"
            iconColor="text-decision-pass"
          />
          <KpiCard
            title="FAIL"
            value={stats.data.fail_count}
            icon={AlertTriangle}
            description="Boards rejected"
            iconColor="text-decision-fail"
          />
          <KpiCard
            title="REVIEW"
            value={stats.data.review_count}
            icon={Activity}
            description="Boards requiring review"
            iconColor="text-decision-review"
          />
          <div className="col-span-2 xl:col-span-1">
            <KpiCard
              title="Avg. Time (ms)"
              value={stats.data.average_inspection_time_ms}
              icon={Timer}
              description="Per inspection"
              iconColor="text-slate-600"
            />
          </div>
        </div>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle>Machine Status</CardTitle>
        </CardHeader>
        <CardContent>
          {health.isLoading ? (
            <Loading label="Checking backend..." />
          ) : (
            <MachineStatus status={health.data ? "ONLINE" : "OFFLINE"} />
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Recent Inspections</CardTitle>
        </CardHeader>
        <CardContent>
          {inspections.isLoading ? (
            <Loading label="Loading inspections..." />
          ) : inspections.isError ? (
            <ErrorState
              error={inspections.error}
              onRetry={() => inspections.refetch()}
            />
          ) : (
            <InspectionTable
              inspections={inspections.data?.inspections.slice(0, 5) ?? []}
            />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
