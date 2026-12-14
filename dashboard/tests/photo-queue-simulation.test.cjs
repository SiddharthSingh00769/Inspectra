/* eslint-disable @typescript-eslint/no-require-imports -- Node's built-in CommonJS test runner. */
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const source = readFileSync(path.join(__dirname, "../src/lib/photo-queue.ts"), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;

function runtime(events, options = {}) {
  const exports = {};
  let count = 0;
  const api = {
    createPhotoBatch: async (total) => ({ batch_id: "batch", total, completed: 0 }),
    inspectFromPhoto: async (file, _board, token) => {
      events.push(`submit:${file.name}`);
      assert.ok(token);
      if (options.ambiguous) throw new Error("connection lost");
      return { inspection_id: `INS-${++count}` };
    },
    getPhotoProgress: async () => {
      events.push("check-token");
      if (!options.recovered) throw new Error("token unavailable");
      return { inspection_id: "INS-recovered" };
    },
    getInspectionById: async (id) => ({ inspection_id: id, status: "done", decision: "PASS", stitched_image: { status: "uploaded" } }),
  };
  vm.runInNewContext(js, { exports, crypto: { randomUUID: () => `token-${count}` },
    URL: { revokeObjectURL() {} }, setTimeout,
    require: (name) => {
      if (name === "react") return { useSyncExternalStore: (_sub, get) => get() };
      if (name === "@/lib/api") return api;
      throw new Error(name);
    } });
  return exports;
}

test("simulation gates the existing worker before submission and between photos", async () => {
  const events = [];
  const queue = runtime(events);
  queue.addPhotos(["one", "two"].map((name) => ({ key: name, file: { name }, url: `blob:${name}`, state: "queued", boardId: "" })));
  await queue.inspectAll(undefined, {
    beforePhoto: async (photo) => { events.push(`capture:${photo.file.name}`); return true; },
    afterPhoto: async (photo, result) => { events.push(`sort:${photo.file.name}:${result.inspection_id}`); return true; },
  });
  assert.deepEqual(events, ["capture:one", "submit:one", "sort:one:INS-1", "capture:two", "submit:two", "sort:two:INS-2"]);
});

test("ambiguous simulation submission checks its token and tracks a recovered inspection without resubmitting", async () => {
  const events = [];
  const queue = runtime(events, { ambiguous: true, recovered: true });
  queue.addPhotos([{ key: "one", file: { name: "one" }, url: "blob:one", state: "queued", boardId: "" }]);
  let tracked;
  await queue.inspectAll(undefined, {
    beforePhoto: async () => true,
    afterPhoto: async (photo, result) => { tracked = [photo.trackingInspectionId, result.inspection_id]; return true; },
  });
  assert.deepEqual(events, ["submit:one", "check-token"]);
  assert.deepEqual(tracked, ["INS-recovered", "INS-recovered"]);
});

test("an unknown submission is not retried or turned into a result", async () => {
  const events = [];
  const queue = runtime(events, { ambiguous: true });
  queue.addPhotos([{ key: "one", file: { name: "one" }, url: "blob:one", state: "queued", boardId: "" }]);
  let outcome = "unreported";
  await queue.inspectAll(undefined, {
    beforePhoto: async () => true,
    afterPhoto: async (_photo, result) => { outcome = result; return false; },
  });
  assert.deepEqual(events, ["submit:one", "check-token"]);
  assert.equal(outcome, null);
  assert.match(queue.usePhotoQueue().photos[0].error, /outcome is unknown/i);
});

test("normal inspection works without simulation coordination", async () => {
  const events = [];
  const queue = runtime(events);
  queue.addPhotos([{ key: "one", file: { name: "one" }, url: "blob:one", state: "queued", boardId: "" }]);
  await queue.inspectAll();
  assert.deepEqual(events, ["submit:one"]);
  assert.equal(queue.usePhotoQueue().photos[0].finished, true);
});
