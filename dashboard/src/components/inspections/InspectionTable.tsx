"use client";

import Link from "next/link";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import type { Inspection } from "@/types/inspection";

export function InspectionTable({
  inspections,
}: {
  inspections: Inspection[];
}) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Inspection ID</TableHead>
          <TableHead>PCB ID</TableHead>
          <TableHead>Date</TableHead>
          <TableHead>Decision</TableHead>
          <TableHead>Defects</TableHead>
          <TableHead>Action</TableHead>
        </TableRow>
      </TableHeader>

      <TableBody>
        {inspections.map((item) => (
          <TableRow key={item.inspection_id}>
            <TableCell className="font-medium">
              {item.inspection_id}
            </TableCell>
            <TableCell>{item.board_id}</TableCell>
            <TableCell>
              {new Date(item.created_at).toLocaleString()}
            </TableCell>
            <TableCell>
              <DecisionBadge decision={item.decision} />
            </TableCell>
            <TableCell>{item.defects.length}</TableCell>
            <TableCell>
              <Link
                href={`/results/${item.inspection_id}`}
                className="text-blue-600 hover:underline"
              >
                View details
              </Link>
            </TableCell>
          </TableRow>
        ))}

        {inspections.length === 0 && (
          <TableRow>
            <TableCell colSpan={6} className="text-center">
              No inspections found.
            </TableCell>
          </TableRow>
        )}
      </TableBody>
    </Table>
  );
}