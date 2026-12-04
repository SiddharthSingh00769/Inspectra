import type { Defect } from "@/types/inspection";

export function DefectTable({ defects }: { defects: Defect[] }) {
  if (defects.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-muted-foreground">
        No defects detected.
      </p>
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b text-left text-muted-foreground">
            <th className="p-3">Defect</th>
            <th className="p-3">Region</th>
            <th className="p-3">Confidence</th>
            <th className="p-3">Source</th>
          </tr>
        </thead>

        <tbody>
          {defects.map((defect) => (
            <tr key={defect.defect_id} className="border-b">
              <td className="p-3 capitalize">
                {defect.class.replaceAll("_", " ")}
              </td>
              <td className="p-3">{defect.region_no}</td>
              <td className="p-3">
                {(defect.confidence * 100).toFixed(1)}%
              </td>
              <td className="p-3">{defect.source}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}