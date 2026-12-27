import type { InspectionSummary } from "@/types/inspection";

export type Period = "today" | "7d" | "30d" | "all" | "from";
const HOUR = 3_600_000;

const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "short" });
const shortDate = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short" });
const month = new Intl.DateTimeFormat("en-GB", { month: "short", year: "numeric" });
const date = new Intl.DateTimeFormat("en-GB", { dateStyle: "medium" });

export function throughputSeries(items: InspectionSummary[], period: Period, fromDate: string, now: number) {
  const today = new Date(now);
  today.setHours(0, 0, 0, 0);
  const start = new Date(today);
  if (period === "7d") start.setDate(start.getDate() - 6);
  if (period === "30d") start.setDate(start.getDate() - 29);
  if (period === "from") start.setTime(Date.parse(fromDate + "T00:00:00"));

  const counts = new Map<number, { PASS: number; FAIL: number; total: number }>();
  const unit = period === "today" || (period === "from" && +start === +today)
    ? "hour" : period === "all" || (period === "from" && now - +start > 31 * 24 * HOUR)
      ? "month" : "day";
  const lowerBound = period === "all" ? -Infinity : start.getTime();
  let first = period === "all" ? Infinity : start.getTime();
  for (const item of items) {
    if (item.status !== "done" || !item.decision) continue;
    const time = Date.parse(item.created_at);
    if (!Number.isFinite(time) || time > now || time < lowerBound) continue;
    const local = new Date(time);
    // Keep the two occurrences of a repeated local hour separate.
    const key = unit === "hour" ? +today + Math.floor((time - +today) / HOUR) * HOUR
      : new Date(local.getFullYear(), local.getMonth(), unit === "month" ? 1 : local.getDate()).getTime();
    first = Math.min(first, key);
    const count = counts.get(key) ?? { PASS: 0, FAIL: 0, total: 0 };
    count[item.decision]++;
    count.total++;
    counts.set(key, count);
  }

  const buckets = [];
  for (let t = first; counts.size && t <= now;) {
    const current = new Date(t);
    const next = new Date(t);
    if (unit === "month") next.setMonth(next.getMonth() + 1, 1);
    else if (unit === "day") next.setDate(next.getDate() + 1);
    else next.setTime(t + HOUR);
    const label = unit === "hour" ? clock.format(t)
      : unit === "month" ? month.format(t)
      : period === "7d" ? `${weekday.format(t)} ${current.getDate()}` : shortDate.format(t);
    const end = Math.min(now, +next - 1);
    const range = unit === "hour" ? `${date.format(t)}, ${clock.format(t)} – ${clock.format(end)}`
      : unit === "month" ? `${date.format(Math.max(t, lowerBound))} – ${date.format(end)}`
      : date.format(t);
    buckets.push({ label, range, ...(counts.get(t) ?? { PASS: 0, FAIL: 0, total: 0 }) });
    t = +next;
  }
  return { unit, buckets };
}
