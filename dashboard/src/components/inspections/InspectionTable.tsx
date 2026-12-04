"use client";

import Link from "next/link";
import { ChevronRight } from "lucide-react";

import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { formatDate } from "@/components/dashboard/QueryState";
import type { InspectionSummary } from "@/types/inspection";

export function InspectionTable({
  inspections,
}: {
  inspections: InspectionSummary[];
}) {
  if (inspections.length === 0) {
    return (
      <p className="py-6 text-center text-sm text-muted-foreground">
        No inspections found.
      </p>
    );
  }

  return (
    <>
      {/* Mobile: card list */}
      <ul className="divide-y md:hidden">
        {inspections.map((item) => (
          <li key={item.inspection_id}>
            <Link
              href={`/results/${item.inspection_id}`}
              className="flex items-center gap-3 py-3 active:bg-muted"
            >
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <p className="truncate text-sm font-medium">
                    {item.inspection_id}
                  </p>
                  <DecisionBadge decision={item.decision} status={item.status} />
                </div>
                <p className="text-xs text-muted-foreground">
                  {item.board_id} · {item.defect_count} defect
                  {item.defect_count === 1 ? "" : "s"}
                </p>
                <p className="text-xs text-muted-foreground">
                  {formatDate(item.created_at)}
                </p>
              </div>
              <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
            </Link>
          </li>
        ))}
      </ul>

      {/* Tablet / desktop: table */}
      <div className="hidden md:block">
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
                <TableCell>{formatDate(item.created_at)}</TableCell>
                <TableCell>
                  <DecisionBadge decision={item.decision} status={item.status} />
                </TableCell>
                <TableCell>{item.defect_count}</TableCell>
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
          </TableBody>
        </Table>
      </div>
    </>
  );
}
