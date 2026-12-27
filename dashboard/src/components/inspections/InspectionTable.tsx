"use client";

import { failureReasons } from "@/lib/decisions";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ChevronRight, SearchX } from "lucide-react";
import { cn } from "cn";

import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import {
  EmptyState,
  formatDate,
  formatRelative,
} from "@/components/dashboard/QueryState";
import type { InspectionSummary } from "@/types/inspection";

function DefectCount({ count }: { count: number }) {
  return (
    <span
      className={cn(
        "inline-flex min-w-7 justify-center rounded-md px-1.5 py-0.5 text-xs font-semibold tabular-nums",
        count > 0
          ? "bg-decision-fail/12 text-decision-fail"
          : "bg-foreground/5 text-muted-foreground"
      )}
    >
      {count}
    </span>
  );
}

export function InspectionTable({
  inspections,
}: {
  inspections: InspectionSummary[];
}) {
  const router = useRouter();

  if (inspections.length === 0) {
    return (
      <EmptyState
        icon={SearchX}
        title="No inspections found"
        description="Try other filters, or inspect a PCB to see results."
      />
    );
  }

  return (
    <>
      {/* Mobile: card list */}
      <ul className="space-y-2 md:hidden">
        {inspections.map((item) => (
          <li key={item.inspection_id}>
            <Link
              href={`/results/${item.inspection_id}`}
              className="flex items-center gap-3 rounded-xl border border-foreground/6 bg-foreground/2 p-3 transition-colors active:bg-foreground/5"
            >
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <p className="truncate font-mono text-sm font-medium">
                    {item.inspection_id}
                  </p>
                  <DecisionBadge decision={item.decision} status={item.status} />
                </div>
                <p className="text-xs text-muted-foreground">
                  {item.board_id} · {item.failure_stage === "identification" ? "Checks skipped" :
                    `${item.defect_count} defect${item.defect_count === 1 ? "" : "s"}`} ·{" "}
                  {formatRelative(item.created_at)}
                </p>
                {failureReasons(item).map(reason => <p key={reason} className="text-xs text-decision-fail">{reason}</p>)}
              </div>
              <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
            </Link>
          </li>
        ))}
      </ul>

      {/* Tablet / desktop: table, every row opens the inspection */}
      <div className="hidden md:block">
        <Table>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead>Inspection</TableHead>
              <TableHead>PCB</TableHead>
              <TableHead>When</TableHead>
              <TableHead>Decision</TableHead>
              <TableHead className="text-center">Defects</TableHead>
              <TableHead className="w-8" />
            </TableRow>
          </TableHeader>

          <TableBody>
            {inspections.map((item) => (
              <TableRow
                key={item.inspection_id}
                onClick={() => router.push(`/results/${item.inspection_id}`)}
                className="group cursor-pointer"
              >
                <TableCell>
                  <Link
                    href={`/results/${item.inspection_id}`}
                    onClick={(event) => event.stopPropagation()}
                    className="font-mono font-medium outline-none group-hover:text-primary focus-visible:text-primary focus-visible:underline"
                  >
                    {item.inspection_id}
                  </Link>
                </TableCell>
                <TableCell>
                  <span className="rounded-md bg-foreground/5 px-2 py-0.5 text-xs">
                    {item.board_id}
                  </span>
                </TableCell>
                <TableCell
                  className="text-muted-foreground"
                  title={formatDate(item.created_at)}
                >
                  {formatRelative(item.created_at)}
                </TableCell>
                <TableCell>
                  <DecisionBadge decision={item.decision} status={item.status} />
                  {failureReasons(item).map(reason => (
                    <p key={reason} className="mt-1 max-w-xs text-xs whitespace-normal text-muted-foreground">{reason}</p>
                  ))}
                </TableCell>
                <TableCell className="text-center">
                  {item.failure_stage === "identification" ? "Skipped" : <DefectCount count={item.defect_count} />}
                </TableCell>
                <TableCell>
                  <ChevronRight className="size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-primary" />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </>
  );
}
