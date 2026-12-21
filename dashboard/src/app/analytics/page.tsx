"use client";

import { useMemo, useState } from "react";
import { BarChart3 } from "lucide-react";
import { Bar, BarChart, Cell, LabelList, XAxis, YAxis } from "recharts";

import { useAnalytics, useBoards } from "@/hooks/use-inspection";
import {
  EmptyState,
  ErrorState,
  PageHeader,
  formatDate,
  formatLabel,
} from "@/components/dashboard/QueryState";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart";
import { resolveImageUrl, type BoardAnalytics } from "@/lib/api";
import { DEFECT_COLORS } from "@/lib/stats";
import { decisionCount, SHOW_REVIEW, VISIBLE_DECISIONS } from "@/lib/decisions";
import { DEFECT_CLASSES, type DefectClass } from "@/types/inspection";
import type { Board } from "@/types/board";
import { cn } from "cn";

const COUNT_CONFIG = {
  count: { label: "Defects", color: "var(--color-primary)" },
} satisfies ChartConfig;

const ALL = "all";

function ChartCard({ title, description, className, children }: {
  title: string;
  description?: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
        {description && <p className="text-xs text-muted-foreground">{description}</p>}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

const percent = (part: number, whole: number) => (whole > 0 ? Math.round((part / whole) * 100) : 0);

function topClass(item: Pick<BoardAnalytics, "defects_by_class">): DefectClass | null {
  let best: DefectClass | null = null;
  for (const name of DEFECT_CLASSES) {
    if ((item.defects_by_class[name] ?? 0) > (best ? item.defects_by_class[best] ?? 0 : 0)) best = name;
  }
  return best;
}

/** All PCB types combined (no defect map: positions only make sense on one design). */
function combine(items: BoardAnalytics[]): BoardAnalytics {
  const byClass = Object.fromEntries(DEFECT_CLASSES.map((name) => [name, 0])) as Record<DefectClass, number>;
  const reasons = new Map<string, number>();
  const timed = { comparison: 0, ai: 0, total: 0, count: 0 };
  for (const item of items) {
    for (const name of DEFECT_CLASSES) byClass[name] += item.defects_by_class[name] ?? 0;
    for (const { reason, count } of item.review_reasons) reasons.set(reason, (reasons.get(reason) ?? 0) + count);
    if (item.timed_inspections > 0 && item.timings_ms.total != null) {
      timed.comparison += (item.timings_ms.comparison ?? 0) * item.timed_inspections;
      timed.ai += (item.timings_ms.ai ?? 0) * item.timed_inspections;
      timed.total += item.timings_ms.total * item.timed_inspections;
      timed.count += item.timed_inspections;
    }
  }
  const sum = (key: "inspected" | "pass" | "fail" | "review" | "defects") => items.reduce((total, item) => total + item[key], 0);
  return {
    board_id: ALL, board_name: "All PCB types", width_mm: null, height_mm: null,
    inspected: sum("inspected"), pass: sum("pass"), fail: sum("fail"), review: sum("review"), defects: sum("defects"),
    defects_by_class: byClass,
    timings_ms: timed.count
      ? { comparison: timed.comparison / timed.count, ai: timed.ai / timed.count, total: timed.total / timed.count }
      : { comparison: null, ai: null, total: null },
    timed_inspections: timed.count,
    review_reasons: [...reasons].map(([reason, count]) => ({ reason, count })).sort((a, b) => b.count - a.count).slice(0, 8),
    defect_points: [],
    last_inspected_at: items.map((item) => item.last_inspected_at).filter(Boolean).sort().at(-1) ?? null,
  };
}

export default function AnalyticsPage() {
  const { data, isLoading, isError, error, refetch } = useAnalytics();
  const boards = useBoards({ cloud: true });
  const [selected, setSelected] = useState<string>(ALL);

  const items = useMemo(() => (data?.boards ?? []).filter(
    item => decisionCount(item.pass, item.fail, item.review) > 0
  ), [data]);
  const current = useMemo(
    () => (selected === ALL ? combine(items) : items.find((item) => item.board_id === selected) ?? combine([])),
    [items, selected],
  );
  const name = (item: BoardAnalytics) =>
    item.board_name ?? boards.data?.boards.find((board) => board.board_id === item.board_id)?.board_name ?? item.board_id;
  const board = boards.data?.boards.find((item) => item.board_id === selected);

  return (
    <div className="space-y-6">
      <PageHeader
        icon={BarChart3}
        title="Analytics"
        description="Compare pass rates, defect locations and inspection times by PCB type."
      />

      {isLoading ? (
        <div className="space-y-4">
          <Skeleton className="h-56 rounded-2xl" />
          <div className="grid gap-4 lg:grid-cols-2"><Skeleton className="h-72 rounded-2xl" /><Skeleton className="h-72 rounded-2xl" /></div>
        </div>
      ) : isError ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : items.length === 0 ? (
        <Card><CardContent className="py-10"><EmptyState title="No completed inspections yet" description="Analytics appear after the first PCB is inspected." /></CardContent></Card>
      ) : (
        <>
          <ResultsByType items={items} selected={selected} onSelect={setSelected} name={name} />

          <div className="flex flex-wrap items-center gap-2" role="tablist" aria-label="PCB type">
            <span className="mr-1 text-sm text-muted-foreground">Showing:</span>
            {[{ id: ALL, label: "All PCB types" }, ...items.map((item) => ({ id: item.board_id, label: name(item) }))].map((option) => (
              <button key={option.id} type="button" role="tab" aria-selected={selected === option.id}
                onClick={() => setSelected(option.id)}
                className={cn("rounded-full border px-3 py-1 text-xs font-medium transition-colors",
                  selected === option.id ? "border-primary bg-primary text-primary-foreground" : "border-foreground/10 bg-muted/40 text-muted-foreground hover:text-foreground")}>
                {option.label}
              </button>
            ))}
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <DefectMap item={current} board={board} allSelected={selected === ALL} />
            <DefectClasses item={current} />
            <TimeBreakdown item={current} />
            {SHOW_REVIEW && <ReviewReasons item={current} />}
          </div>
        </>
      )}
    </div>
  );
}

function ResultsByType({ items, selected, onSelect, name }: {
  items: BoardAnalytics[];
  selected: string;
  onSelect: (id: string) => void;
  name: (item: BoardAnalytics) => string;
}) {
  return (
    <ChartCard title="Results by PCB type" description="Select a row to analyse that design below.">
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-sm">
          <thead>
            <tr className="border-b text-left text-xs text-muted-foreground">
              <th className="py-2 pr-3 font-medium">PCB type</th>
              <th className="py-2 pr-3 text-right font-medium">Inspected</th>
              <th className="w-[30%] py-2 pr-3 font-medium">{VISIBLE_DECISIONS.join(" · ")}</th>
              <th className="py-2 pr-3 text-right font-medium">Yield</th>
              <th className="py-2 pr-3 text-right font-medium">Defects / board</th>
              <th className="py-2 pr-3 font-medium">Most common defect</th>
              <th className="py-2 font-medium">Last inspected</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const common = topClass(item);
              const total = decisionCount(item.pass, item.fail, item.review);
              const counts = { PASS: item.pass, FAIL: item.fail, REVIEW: item.review };
              const colors = { PASS: "bg-decision-pass", FAIL: "bg-decision-fail", REVIEW: "bg-decision-review" };
              return (
                <tr key={item.board_id} onClick={() => onSelect(item.board_id)}
                  className={cn("cursor-pointer border-b border-foreground/5 transition-colors hover:bg-muted/40", selected === item.board_id && "bg-primary/10")}>
                  <td className="py-2.5 pr-3">
                    <p className="font-medium">{name(item)}</p>
                    <p className="font-mono text-xs text-muted-foreground">{item.board_id}</p>
                  </td>
                  <td className="py-2.5 pr-3 text-right tabular-nums">{total}</td>
                  <td className="py-2.5 pr-3">
                    <div className="flex h-2.5 overflow-hidden rounded-full bg-muted"
                      title={VISIBLE_DECISIONS.map(key => `${key} ${counts[key]}`).join(" · ")}>
                      {VISIBLE_DECISIONS.map(key => <div key={key} className={colors[key]} style={{ flex: counts[key] }} />)}
                    </div>
                    <p className="mt-1 text-xs tabular-nums text-muted-foreground">{VISIBLE_DECISIONS.map(key => counts[key]).join(" · ")}</p>
                  </td>
                  <td className="py-2.5 pr-3 text-right font-semibold tabular-nums">{percent(item.pass, total)}%</td>
                  <td className="py-2.5 pr-3 text-right tabular-nums">{item.inspected ? (item.defects / item.inspected).toFixed(2) : "—"}</td>
                  <td className="py-2.5 pr-3">
                    {common ? (
                      <span className="inline-flex items-center gap-1.5 capitalize">
                        <span className="size-2.5 rounded-full" style={{ background: DEFECT_COLORS[common] }} />
                        {formatLabel(common)} ({item.defects_by_class[common]})
                      </span>
                    ) : <span className="text-muted-foreground">None</span>}
                  </td>
                  <td className="py-2.5 text-xs text-muted-foreground">{item.last_inspected_at ? formatDate(item.last_inspected_at) : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </ChartCard>
  );
}

/** Defect box centres plotted on the design's golden image. */
function DefectMap({ item, board, allSelected }: { item: BoardAnalytics; board?: Board; allSelected: boolean }) {
  const width = item.width_mm ?? board?.width_mm;
  const height = item.height_mm ?? board?.height_mm;
  const image = board?.golden?.board_image_url;
  const present = DEFECT_CLASSES.filter((name) => item.defect_points.some((point) => point[2] === name));
  return (
    <ChartCard title="Where defects appear" description="Each dot is one defect, at its position on the golden reference. Clusters point to a process problem in that area.">
      {allSelected ? (
        <EmptyState title="Select a PCB type" description="Defect positions are shown on one design's golden image." />
      ) : !width || !height ? (
        <EmptyState title="Board size unavailable" />
      ) : item.defect_points.length === 0 ? (
        <EmptyState title="No defect positions yet" description="Every inspected board of this type was clean, or no positions were recorded." />
      ) : (
        <div className="space-y-3">
          <div className="relative mx-auto w-full max-w-xl overflow-hidden rounded-lg border border-foreground/10 bg-[#1f7a46]" style={{ aspectRatio: `${width} / ${height}` }}>
            {image && (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={resolveImageUrl(image)} alt={`Golden reference of ${item.board_name ?? item.board_id}`} className="absolute inset-0 size-full object-fill opacity-80" />
            )}
            <svg className="absolute inset-0 size-full" viewBox="0 0 100 100" preserveAspectRatio="none" aria-label={`${item.defect_points.length} defect positions`}>
              {item.defect_points.map(([x, y, name], index) => (
                <circle key={index} cx={x * 100} cy={y * 100} r={1.6} fill={DEFECT_COLORS[name]} fillOpacity={0.8} stroke="#000" strokeOpacity={0.5} strokeWidth={0.25} vectorEffect="non-scaling-stroke" />
              ))}
            </svg>
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
            {present.map((name) => (
              <span key={name} className="inline-flex items-center gap-1.5 capitalize">
                <span className="size-2.5 rounded-full" style={{ background: DEFECT_COLORS[name] }} />{formatLabel(name)}
              </span>
            ))}
            <span className="ml-auto">{item.defect_points.length} defect(s) plotted</span>
          </div>
        </div>
      )}
    </ChartCard>
  );
}

function DefectClasses({ item }: { item: BoardAnalytics }) {
  const rows = DEFECT_CLASSES.map((name) => ({ name, label: formatLabel(name), count: item.defects_by_class[name] ?? 0 }))
    .sort((a, b) => b.count - a.count);
  return (
    <ChartCard title="Defect classes" description={`${item.defects} defect(s) across ${item.inspected} inspected board(s) of ${item.board_name ?? item.board_id}.`}>
      {rows.every((row) => row.count === 0) ? (
        <EmptyState title="No defects found" description="Every inspected board was clean." />
      ) : (
        <ChartContainer config={COUNT_CONFIG} className="aspect-auto h-[260px] w-full">
          <BarChart data={rows} layout="vertical" margin={{ top: 0, right: 32, left: 8, bottom: 0 }}>
            <XAxis type="number" hide allowDecimals={false} />
            <YAxis type="category" dataKey="label" tickLine={false} axisLine={false} width={110} className="capitalize" />
            <ChartTooltip cursor={{ fill: "oklch(1 0 0 / 5%)" }} content={<ChartTooltipContent hideIndicator />} />
            <Bar dataKey="count" radius={[0, 6, 6, 0]} barSize={18}>
              {rows.map((row) => <Cell key={row.name} fill={DEFECT_COLORS[row.name]} />)}
              <LabelList dataKey="count" position="right" className="fill-muted-foreground" fontSize={11} />
            </Bar>
          </BarChart>
        </ChartContainer>
      )}
    </ChartCard>
  );
}

function TimeBreakdown({ item }: { item: BoardAnalytics }) {
  const { comparison, ai, total } = item.timings_ms;
  const other = total != null ? Math.max(0, total - (comparison ?? 0) - (ai ?? 0)) : null;
  const parts = [
    { label: "Golden comparison (OpenCV)", value: comparison, color: "var(--color-chart-2)" },
    { label: "AI defect detection", value: ai, color: "var(--color-primary)" },
    { label: "Alignment, decision and saving", value: other, color: "var(--color-chart-4)" },
  ];
  return (
    <ChartCard className={SHOW_REVIEW ? undefined : "lg:col-span-2"} title="Where the time goes" description={`Average per inspection, over ${item.timed_inspections} timed inspection(s).`}>
      {total == null ? (
        <EmptyState title="No timing data yet" />
      ) : (
        <div className="space-y-4">
          <p className="text-3xl font-semibold tabular-nums">{Math.round(total)} <span className="text-base font-normal text-muted-foreground">ms total</span></p>
          <div className="flex h-3 overflow-hidden rounded-full bg-muted">
            {parts.map((part) => (
              <div key={part.label} style={{ width: `${percent(part.value ?? 0, total)}%`, background: part.color }} />
            ))}
          </div>
          <ul className="space-y-2 text-sm">
            {parts.map((part) => (
              <li key={part.label} className="flex items-center gap-2">
                <span className="size-2.5 shrink-0 rounded-full" style={{ background: part.color }} />
                <span className="flex-1">{part.label}</span>
                <span className="tabular-nums text-muted-foreground">{part.value == null ? "—" : `${Math.round(part.value)} ms · ${percent(part.value, total)}%`}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </ChartCard>
  );
}

function ReviewReasons({ item }: { item: BoardAnalytics }) {
  const max = Math.max(1, ...item.review_reasons.map((reason) => reason.count));
  return (
    <ChartCard title="Why boards went to REVIEW" description={`${item.review} of ${item.inspected} board(s) needed an operator (${percent(item.review, item.inspected)}%).`}>
      {item.review_reasons.length === 0 ? (
        <EmptyState title="No REVIEW decisions" description="Every board got a clear PASS or FAIL." />
      ) : (
        <ul className="space-y-3">
          {item.review_reasons.map(({ reason, count }) => (
            <li key={reason} className="text-sm">
              <div className="flex items-start justify-between gap-3">
                <span className="min-w-0 break-words">{reason}</span>
                <span className="shrink-0 tabular-nums text-muted-foreground">{count}</span>
              </div>
              <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted">
                <div className="h-full rounded-full bg-decision-review" style={{ width: `${(count / max) * 100}%` }} />
              </div>
            </li>
          ))}
        </ul>
      )}
    </ChartCard>
  );
}
