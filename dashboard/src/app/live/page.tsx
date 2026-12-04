"use client";

import { useQuery } from "@tanstack/react-query";
import { getLiveStatus } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { MachineStatus } from "@/components/dashboard/MachineStatus";

export default function LivePage() {
  const { data, isLoading } = useQuery({
    queryKey: ["live-status"],
    queryFn: getLiveStatus,
  });

  if (isLoading) return <p>Loading live status...</p>;
  if (!data) return <p>Unable to load machine status.</p>;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Live Monitoring</h1>
        <p className="text-sm text-muted-foreground">
          Monitor the current inspection process.
        </p>
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardContent className="p-5">
            <p className="text-sm text-muted-foreground">Current PCB</p>
            <p className="mt-2 text-2xl font-bold">{data.board_id}</p>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-5">
            <p className="text-sm text-muted-foreground">Current Stage</p>
            <p className="mt-2 text-2xl font-bold">{data.current_stage}</p>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-5">
            <p className="text-sm text-muted-foreground">Conveyor</p>
            <p className="mt-2 text-2xl font-bold">
              {data.conveyor_status}
            </p>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Inspection Progress</CardTitle>
        </CardHeader>

        <CardContent>
          <div className="grid grid-cols-4 gap-3">
            {[1, 2, 3, 4].map((region) => {
              const completed = region < data.current_region;
              const current = region === data.current_region;

              return (
                <div
                  key={region}
                  className={`rounded-lg border p-5 text-center ${
                    completed
                      ? "border-green-300 bg-green-50"
                      : current
                      ? "border-blue-300 bg-blue-50"
                      : "bg-gray-50"
                  }`}
                >
                  <p className="font-semibold">Region {region}</p>
                  <p className="mt-2 text-sm">
                    {completed
                      ? "Completed"
                      : current
                      ? "Scanning"
                      : "Pending"}
                  </p>
                </div>
              );
            })}
          </div>

          <p className="mt-5 text-sm text-muted-foreground">
            Progress: {data.current_region}/{data.total_regions}
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Machine Health</CardTitle>
        </CardHeader>
        <CardContent>
          <MachineStatus status={data.machine_status} />
        </CardContent>
      </Card>
    </div>
  );
}