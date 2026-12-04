"use client";

import { useQuery } from "@tanstack/react-query";
import { getInspections } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export default function AnalyticsPage() {
  const { data = [], isLoading } = useQuery({
    queryKey: ["inspections"],
    queryFn: getInspections,
  });

  if (isLoading) return <p>Loading analytics...</p>;

  const decisions = [
    { name: "PASS", count: data.filter(x => x.decision === "PASS").length },
    { name: "FAIL", count: data.filter(x => x.decision === "FAIL").length },
    { name: "REVIEW", count: data.filter(x => x.decision === "REVIEW").length },
  ];

  const defectCounts = data.flatMap(x => x.defects).reduce<Record<string, number>>(
    (acc, defect) => {
      acc[defect.class] = (acc[defect.class] || 0) + 1;
      return acc;
    },
    {}
  );

  const maxDecision = Math.max(1, ...decisions.map(x => x.count));
  const maxDefect = Math.max(1, ...Object.values(defectCounts));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Analytics</h1>
        <p className="text-sm text-muted-foreground">
          Inspection performance and defect distribution.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Inspection Decisions</CardTitle>
        </CardHeader>
        <CardContent className="space-y-5">
          {decisions.map((item) => (
            <div key={item.name}>
              <div className="mb-2 flex justify-between text-sm">
                <span>{item.name}</span>
                <span>{item.count}</span>
              </div>
              <div className="h-3 rounded-full bg-muted">
                <div
                  className={`h-3 rounded-full ${
                    item.name === "PASS"
                      ? "bg-green-500"
                      : item.name === "FAIL"
                      ? "bg-red-500"
                      : "bg-amber-500"
                  }`}
                  style={{
                    width: `${(item.count / maxDecision) * 100}%`,
                  }}
                />
              </div>
            </div>
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Defects by Class</CardTitle>
        </CardHeader>
        <CardContent className="space-y-5">
          {Object.entries(defectCounts).map(([name, count]) => (
            <div key={name}>
              <div className="mb-2 flex justify-between text-sm">
                <span className="capitalize">{name.replaceAll("_", " ")}</span>
                <span>{count}</span>
              </div>
              <div className="h-3 rounded-full bg-muted">
                <div
                  className="h-3 rounded-full bg-blue-600"
                  style={{ width: `${(count / maxDefect) * 100}%` }}
                />
              </div>
            </div>
          ))}

          {Object.keys(defectCounts).length === 0 && (
            <p className="text-sm text-muted-foreground">
              No defect data available.
            </p>
          )}
        </CardContent>
      </Card>
    </div>
  );
}