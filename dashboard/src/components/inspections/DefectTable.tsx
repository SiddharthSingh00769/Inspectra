import { ShieldCheck } from "lucide-react";

import type { Defect } from "@/types/inspection";
import {
  ConfidenceBar,
  DefectCard,
  DefectClassLabel,
  formatBoardPosition,
} from "@/components/inspections/DefectCard";
import { EmptyState } from "@/components/dashboard/QueryState";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

/** Defects have no id in the API, so build a stable key from their fields. */
function defectKey(defect: Defect, index: number) {
  return `${defect.region_no}-${defect.class}-${defect.bbox.join(",")}-${index}`;
}

export function DefectTable({ defects }: { defects: Defect[] }) {
  if (defects.length === 0) {
    return (
      <EmptyState
        icon={ShieldCheck}
        title="No defects detected"
        description="The AI model found nothing wrong on this board."
      />
    );
  }

  return (
    <>
      {/* Mobile: cards */}
      <div className="space-y-3 sm:hidden">
        {defects.map((defect, index) => (
          <DefectCard key={defectKey(defect, index)} defect={defect} />
        ))}
      </div>

      {/* Larger screens: table */}
      <div className="hidden sm:block">
        <Table>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead>Defect</TableHead>
              <TableHead>Region</TableHead>
              <TableHead>Confidence</TableHead>
              <TableHead>Source</TableHead>
              <TableHead>Position on board</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {defects.map((defect, index) => (
              <TableRow key={defectKey(defect, index)} title={`Box (px): ${defect.bbox.join(", ")}`}>
                <TableCell>
                  <DefectClassLabel defect={defect} />
                </TableCell>
                <TableCell>
                  <span className="rounded-md bg-foreground/5 px-2 py-0.5 text-xs">R{defect.region_no}</span>
                </TableCell>
                <TableCell>
                  <ConfidenceBar value={defect.confidence} />
                </TableCell>
                <TableCell>
                  <span className="rounded-md bg-chart-2/12 px-2 py-0.5 text-xs font-medium text-chart-2">
                    {defect.source}
                  </span>
                </TableCell>
                <TableCell className="text-muted-foreground">
                  {formatBoardPosition(defect.bbox_mm) ?? "–"}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </>
  );
}
