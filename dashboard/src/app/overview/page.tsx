"use client";

import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  CheckCircle,
  AlertTriangle,
  ClipboardCheck,
} from "lucide-react";

import { getDashboardStats, getInspections } from "@/lib/api";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { MachineStatus } from "@/components/dashboard/MachineStatus";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export default function OverviewPage() {
  const { data: stats, isLoading: statsLoading } = useQuery({
    queryKey: ["dashboard-stats"],
    queryFn: getDashboardStats,
  });

  const { data: inspections = [], isLoading } = useQuery({
    queryKey: ["inspections"],
    queryFn: getInspections,
  });

  if (statsLoading || isLoading) {
    return <p>Loading dashboard...</p>;
  }

  if (!stats) {
    return <p>Unable to load dashboard statistics.</p>;
  }

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-bold">Overview Dashboard</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Monitor PCB inspection performance and machine status.
        </p>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          title="Total Inspected"
          value={stats.total_inspected}
          icon={ClipboardCheck}
          description="Total boards inspected"
          iconColor="text-blue-600"
        />

        <KpiCard
          title="PASS"
          value={stats.pass_count}
          icon={CheckCircle}
          description="Boards passed"
          iconColor="text-green-600"
        />

        <KpiCard
          title="FAIL"
          value={stats.fail_count}
          icon={AlertTriangle}
          description="Boards rejected"
          iconColor="text-red-600"
        />

        <KpiCard
          title="REVIEW"
          value={stats.review_count}
          icon={Activity}
          description="Boards requiring review"
          iconColor="text-amber-600"
        />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Machine Status</CardTitle>
        </CardHeader>
        <CardContent>
          <MachineStatus status={stats.machine_status} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Recent Inspections</CardTitle>
        </CardHeader>
        <CardContent>
          <InspectionTable inspections={inspections.slice(0, 5)} />
        </CardContent>
      </Card>
    </div>
  );
}