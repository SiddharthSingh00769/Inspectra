"use client";

import Link from "next/link";

import { useLiveStatus } from "@/hooks/use-inspection";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { MachineStatus } from "@/components/dashboard/MachineStatus";
import { ErrorState, Loading, PageHeader } from "@/components/dashboard/QueryState";

const stageLabels = {
  receiving: "Scanning",
  inspecting: "Inspecting",
  done: "Completed",
  error: "Error",
} as const;

export default function LivePage() {
  const { data, isLoading, isError, error, refetch } = useLiveStatus();

  return (
    <div className="space-y-6">
      <PageHeader
        title="Live Monitoring"
        description="Monitor the current inspection process. Updates every 2 seconds."
      />

      {isLoading ? (
        <Loading label="Loading live status..." />
      ) : isError ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : data ? (
        <>
          <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
            <Card>
              <CardContent className="p-4 sm:p-5">
                <p className="text-sm text-muted-foreground">Current PCB</p>
                <p className="mt-2 truncate text-lg font-bold sm:text-2xl">
                  {data.board_id ?? "—"}
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardContent className="p-4 sm:p-5">
                <p className="text-sm text-muted-foreground">Current Stage</p>
                <p className="mt-2 text-lg font-bold sm:text-2xl">
                  {data.status ? stageLabels[data.status] : "Idle"}
                </p>
              </CardContent>
            </Card>

            <Card>
              <CardContent className="p-4 sm:p-5">
                <p className="text-sm text-muted-foreground">Last Decision</p>
                <div className="mt-3">
                  {data.last_decision ? (
                    <DecisionBadge decision={data.last_decision} />
                  ) : (
                    <span className="text-lg font-bold">—</span>
                  )}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardContent className="p-4 sm:p-5">
                <p className="text-sm text-muted-foreground">Machine</p>
                <div className="mt-3">
                  <MachineStatus status={data.machine_status} compact />
                </div>
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Inspection Progress</CardTitle>
            </CardHeader>

            <CardContent>
              {data.inspection_id === null ? (
                <p className="text-sm text-muted-foreground">
                  {data.machine_status === "ONLINE"
                    ? "No inspections yet."
                    : "Backend is offline."}
                </p>
              ) : (
                <>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    {Array.from(
                      { length: data.total_regions },
                      (_, i) => i + 1
                    ).map((region) => {
                      const received = region <= data.regions_received;
                      const scanning =
                        data.status === "receiving" &&
                        region === data.regions_received + 1;

                      return (
                        <div
                          key={region}
                          className={`rounded-lg border p-4 text-center sm:p-5 ${
                            received
                              ? "border-green-300 bg-green-50"
                              : scanning
                                ? "border-blue-300 bg-blue-50"
                                : "bg-gray-50"
                          }`}
                        >
                          <p className="font-semibold">Region {region}</p>
                          <p className="mt-2 text-sm">
                            {received
                              ? "Received"
                              : scanning
                                ? "Scanning"
                                : "Pending"}
                          </p>
                        </div>
                      );
                    })}
                  </div>

                  <div className="mt-5 flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
                    <span>
                      Progress: {data.regions_received}/{data.total_regions}
                    </span>
                    <Link
                      href={`/results/${data.inspection_id}`}
                      className="text-blue-600 hover:underline"
                    >
                      View {data.inspection_id}
                    </Link>
                  </div>
                </>
              )}
            </CardContent>
          </Card>
        </>
      ) : null}
    </div>
  );
}
