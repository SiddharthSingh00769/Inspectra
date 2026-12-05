import type { Defect } from "@/types/inspection";
import {
  DefectCard,
  formatBoardPosition,
} from "@/components/inspections/DefectCard";
import { formatLabel } from "@/components/dashboard/QueryState";

/** Defects have no id in the API, so build a stable key from their fields. */
function defectKey(defect: Defect, index: number) {
  return `${defect.region_no}-${defect.class}-${defect.bbox.join(",")}-${index}`;
}

export function DefectTable({ defects }: { defects: Defect[] }) {
  if (defects.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-muted-foreground">
        No defects detected.
      </p>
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
      <div className="hidden overflow-x-auto sm:block">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              <th className="p-3">Defect</th>
              <th className="p-3">Region</th>
              <th className="p-3">Confidence</th>
              <th className="p-3">Source</th>
              <th className="p-3">Position on board</th>
              <th className="p-3">Bounding box (px)</th>
            </tr>
          </thead>

          <tbody>
            {defects.map((defect, index) => (
              <tr key={defectKey(defect, index)} className="border-b">
                <td className="p-3 capitalize">{formatLabel(defect.class)}</td>
                <td className="p-3">{defect.region_no}</td>
                <td className="p-3">{(defect.confidence * 100).toFixed(1)}%</td>
                <td className="p-3">{defect.source}</td>
                <td className="p-3 whitespace-nowrap">
                  {formatBoardPosition(defect.bbox_mm) ?? "–"}
                </td>
                <td className="p-3 whitespace-nowrap text-muted-foreground">
                  {defect.bbox.join(", ")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
