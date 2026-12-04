"use client";

import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { getInspections } from "@/lib/api";
import { InspectionTable } from "@/components/inspections/InspectionTable";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";

export default function ResultsPage() {
  const { data = [], isLoading } = useQuery({
    queryKey: ["inspections"],
    queryFn: getInspections,
  });

  const [search, setSearch] = useState("");
  const [decision, setDecision] = useState("ALL");

  const filtered = useMemo(() => {
    return data.filter((item) => {
      const matchesSearch =
        item.board_id.toLowerCase().includes(search.toLowerCase()) ||
        item.inspection_id.toLowerCase().includes(search.toLowerCase());

      const matchesDecision =
        decision === "ALL" || item.decision === decision;

      return matchesSearch && matchesDecision;
    });
  }, [data, search, decision]);

  if (isLoading) return <p>Loading results...</p>;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">Inspection Results</h1>
        <p className="text-sm text-muted-foreground">
          View and filter PCB inspection results.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>All Inspections</CardTitle>
        </CardHeader>

        <CardContent className="space-y-5">
          <div className="flex flex-wrap gap-3">
            <Input
              placeholder="Search PCB or inspection ID..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="max-w-sm"
            />

            {["ALL", "PASS", "FAIL", "REVIEW"].map((value) => (
              <Button
                key={value}
                variant={decision === value ? "default" : "outline"}
                onClick={() => setDecision(value)}
              >
                {value}
              </Button>
            ))}
          </div>

          <InspectionTable inspections={filtered} />
        </CardContent>
      </Card>
    </div>
  );
}