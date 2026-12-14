/* eslint-disable @typescript-eslint/no-require-imports -- Node's built-in CommonJS test runner. */
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const js = ts.transpileModule(readFileSync(path.join(__dirname, "../src/lib/stats.ts"), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const stats = {};
vm.runInNewContext(js, { exports: stats, require: () => ({}) });

const DAY = 86_400_000;
const now = Date.now();
const rows = [0, 1, 3, 10, 40].map((daysAgo, index) => ({
  status: "done", decision: ["PASS", "FAIL", "REVIEW", "PASS", "FAIL"][index],
  created_at: new Date(now - daysAgo * DAY - 3_600_000).toISOString(),
}));
const total = (series) => series.buckets.reduce((sum, bucket) => sum + bucket.total, 0);

test("throughput: without a range every completed inspection is charted", () => {
  assert.equal(total(stats.decisionsOverTime(rows)), 5);
});

test("throughput: a period shows only inspections from its start until now", () => {
  assert.equal(total(stats.decisionsOverTime(rows, 30, { from: now - 7 * DAY, to: now })), 3);
  assert.equal(total(stats.decisionsOverTime(rows, 30, { from: now - 30 * DAY, to: now })), 4);
  const week = stats.decisionsOverTime(rows, 30, { from: now - 7 * DAY, to: now });
  assert.ok(week.buckets.length <= 31, "a readable number of buckets");
  assert.ok(Date.parse(week.buckets[0].time) <= now - 7 * DAY + DAY, "axis starts at the period start");
});

test("throughput: a period with no inspections is empty, not a misleading chart", () => {
  assert.equal(stats.decisionsOverTime(rows, 30, { from: now - 100 * DAY, to: now - 50 * DAY }).buckets.length, 0);
});
