/* eslint-disable @typescript-eslint/no-require-imports -- Node's built-in CommonJS test runner. */
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const source = readFileSync(path.join(__dirname, "../src/lib/photo-playback.ts"), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;

function runtime() {
  const timers = new Set();
  const context = { exports: {}, clearTimeout: (fn) => timers.delete(fn),
    setTimeout: (fn) => { timers.add(fn); return fn; } };
  vm.runInNewContext(js, context);
  const feed = context.exports.photoPlayback;
  const frames = [];
  let previous;
  feed.subscribe(() => {
    const photo = feed.snapshot()?.photo;
    if (photo && previous !== photo) frames.push([photo.token, photo.phase, photo.decision]);
    previous = photo;
  });
  feed.receive({ cursor: "server:0", reset: true, photos: [] });
  const send = (n, ...photos) => feed.receive({ cursor: "server:" + n, reset: false, photos });
  const flush = () => {
    while (timers.size) {
      const fn = timers.values().next().value;
      timers.delete(fn);
      fn();
    }
  };
  return { feed, frames, send, flush };
}

const event = (token, phase, decision = null) => ({ token, phase, decision });

test("SSE bursts show the decision before S3 and finish one board before switching", () => {
  const { feed, frames, send, flush } = runtime();
  const events = [
    event("cam", "identifying"), event("cam", "preparing_image"),
    event("local", "identifying"), event("cam", "starting_inspection"),
    event("cam", "comparing"), event("cam", "deciding"),
    event("cam", "annotating", "PASS"), event("cam", "saving_result", "PASS"),
    event("local", "error"), event("cam", "uploading", "PASS"), event("cam", "done", "PASS"),
    event("python", "identifying"), event("python", "not_identified"),
  ];
  events.forEach((photo, i) => send(i + 1, photo));
  assert.equal(feed.snapshot().photo.phase, "identifying");
  flush();
  assert.deepEqual(frames, [
    ["cam", "identifying", null], ["cam", "preparing_image", null], ["cam", "comparing", null],
    ["cam", "saving_result", "PASS"], ["cam", "uploading", "PASS"], ["cam", "done", "PASS"],
    ["local", "identifying", null], ["local", "error", null],
    ["python", "identifying", null], ["python", "not_identified", null],
  ]);
  assert.equal(feed.snapshot().settled, true);
});

test("duplicates, stale polls and gaps do not skip or reverse stages", () => {
  const { feed, frames, send, flush } = runtime();
  send(1, event("a", "identifying"));
  send(1, event("a", "identifying"));
  send(3, event("a", "comparing"));
  feed.receive({ cursor: "server:3", reset: true, photos: [event("a", "comparing")] }, "server:0");
  assert.equal(feed.cursor, "server:1");
  send(3, event("a", "preparing_image"), event("a", "comparing"));
  flush();
  send(2, event("a", "preparing_image"));
  assert.deepEqual(frames.map((frame) => frame[1]), ["identifying", "preparing_image", "comparing"]);
  feed.receive({ cursor: "new:0", reset: true, photos: [] });
  assert.equal(feed.snapshot(), null);
});

test("a decision arriving after a long comparison stays visible before a failed upload and retry", () => {
  const { feed, frames, send, flush } = runtime();
  send(1, event("a", "identifying"));
  send(2, event("a", "deciding"));
  flush();
  send(5, event("a", "annotating", "FAIL"), event("a", "uploading", "FAIL"), event("a", "upload_failed", "FAIL"));
  assert.equal(feed.snapshot().photo.decision, "FAIL");
  assert.equal(feed.snapshot().photo.phase, "annotating");
  flush();
  assert.equal(feed.snapshot().photo.phase, "upload_failed");
  send(7, event("a", "uploading", "FAIL"), event("a", "done", "FAIL"));
  flush();
  assert.deepEqual(frames.slice(-4).map((frame) => frame[1]), ["uploading", "upload_failed", "uploading", "done"]);
});
