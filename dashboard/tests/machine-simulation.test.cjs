/* eslint-disable @typescript-eslint/no-require-imports -- Node's built-in CommonJS test runner. */
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const source = readFileSync(path.join(__dirname, "../src/lib/machine-simulation.ts"), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;

function runtime(worker) {
  let clock = 0;
  const exports = {};
  const context = { exports, performance: { now: () => clock },
    setTimeout: (callback, ms) => setTimeout(() => { clock += ms; callback(); }, 0),
    require: (name) => {
      if (name === "react") return { useSyncExternalStore: (_subscribe, get) => get() };
      if (name === "@/lib/photo-queue") return { inspectAll: worker };
      throw new Error(name);
    } };
  vm.runInNewContext(js, context);
  return exports;
}
const photo = { key: "photo-a", file: { name: "board.png" }, url: "blob:board", state: "queued", boardId: "", response: { inspection_id: "INS-a" } };
const result = (id, decision, upload = "uploaded") => ({ inspection_id: id, status: "done", decision, stitched_image: { status: upload } });
const live = (token, phase, extra = {}) => ({ token, phase, identification_method: "automatic", board_id: "PCB-0001", inspection_id: null, decision: null, error: null, ...extra });
const wait = (ms = 30) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(condition) {
  const deadline = Date.now() + 5000;
  while (!condition() && Date.now() < deadline) await wait(10);
  assert.ok(condition(), "condition did not become true");
}
const noQueue = async () => { throw new Error("follow mode must never submit photos"); };

// ------------------------------------------------------------------ queue mode

test("only an uploaded terminal result for this exact inspection can control sorting", () => {
  const sim = runtime(async () => {});
  assert.equal(sim.decisionForCycle(photo, result("INS-a", "PASS")), "PASS");
  assert.equal(sim.decisionForCycle(photo, result("INS-a", "FAIL")), "FAIL");
  assert.equal(sim.decisionForCycle(photo, result("INS-other", "PASS")), null);
  assert.equal(sim.decisionForCycle(photo, result("INS-a", "REVIEW")), null);
  assert.equal(sim.decisionForCycle(photo, result("INS-a", "FAIL", "failed")), null);
  assert.equal(sim.decisionForCycle(photo, null), null);
});

test("queue: the photo is submitted once, only after the PCB stops at the camera, and waits for the real result", async () => {
  let submissions = 0;
  const phasesAtSubmit = [];
  let release;
  const backend = new Promise((resolve) => { release = resolve; });
  const sim = runtime(async (_batch, coordinator) => {
    if (!await coordinator.beforePhoto(photo)) return;
    submissions++;
    phasesAtSubmit.push(sim.useMachineSimulation().phase);
    await coordinator.afterPhoto(photo, await backend);
  });
  sim.startSimulation([photo], false, false);
  sim.startSimulation([photo], false, false); // repeated Start
  await until(() => submissions === 1);
  assert.deepEqual(phasesAtSubmit, ["inspecting"]);
  await wait(60); // a slow backend: the PCB stays at the camera
  assert.equal(sim.useMachineSimulation().phase, "inspecting");
  assert.equal(sim.useMachineSimulation().decision, null);
  release(result("INS-a", "FAIL"));
  await until(() => !sim.useMachineSimulation().running);
  const state = sim.useMachineSimulation();
  assert.equal(submissions, 1);
  assert.equal(state.completed, 1);
  assert.equal(state.fail, 1);
  assert.equal(state.pass, 0);
  assert.equal(state.phase, "idle");
});

test("queue: REVIEW, a mismatched result and an error stop for attention without a fabricated FAIL", async () => {
  for (const outcome of [result("INS-a", "REVIEW"), result("INS-other", "FAIL"), null]) {
    const sim = runtime(async (_batch, coordinator) => {
      if (await coordinator.beforePhoto(photo)) await coordinator.afterPhoto(photo, outcome);
    });
    sim.startSimulation([photo], false, false);
    await until(() => !sim.useMachineSimulation().running);
    const state = sim.useMachineSimulation();
    assert.equal(state.phase, "attention");
    assert.equal(state.completed, 0);
    assert.equal(state.fail, 0);
    assert.equal(state.unsorted, 1);
    sim.startSimulation([photo], false, false);
    assert.equal(sim.useMachineSimulation().phase, "attention");
    sim.stopSimulation();
    assert.equal(sim.useMachineSimulation().phase, "idle");
  }
});

test("queue: an active queue or another inspection prevents a simulation worker from starting", () => {
  let workers = 0;
  const sim = runtime(async () => { workers++; });
  sim.startSimulation([photo], true, false);
  sim.startSimulation([photo], false, true);
  assert.equal(workers, 0);
  assert.equal(sim.useMachineSimulation().running, false);
});

test("queue: stop before capture never submits a photo", async () => {
  let submissions = 0;
  const sim = runtime(async (_batch, coordinator) => {
    if (await coordinator.beforePhoto(photo)) submissions++;
  });
  sim.startSimulation([photo], false, false);
  sim.stopSimulation();
  await until(() => !sim.useMachineSimulation().running);
  assert.equal(submissions, 0);
  assert.equal(sim.useMachineSimulation().phase, "idle");
});

test("queue: pause lets the current PCB sort but holds the next photo until resumed", async () => {
  let submissions = 0;
  let release;
  const backend = new Promise((resolve) => { release = resolve; });
  const second = { ...photo, key: "photo-b", response: { inspection_id: "INS-b" } };
  const sim = runtime(async (_batch, coordinator) => {
    for (const item of [photo, second]) {
      if (!await coordinator.beforePhoto(item)) break;
      submissions++;
      const outcome = submissions === 1 ? await backend : result("INS-b", "FAIL");
      if (!await coordinator.afterPhoto(item, outcome)) break;
    }
  });
  sim.startSimulation([photo, second], false, false);
  await until(() => submissions === 1);
  sim.pauseSimulation();
  release(result("INS-a", "PASS"));
  await until(() => sim.useMachineSimulation().completed === 1);
  await wait(60);
  assert.equal(submissions, 1);
  assert.equal(sim.useMachineSimulation().paused, true);
  sim.startSimulation([photo, second], true, false); // Resume
  await until(() => !sim.useMachineSimulation().running);
  assert.equal(submissions, 2);
  assert.equal(sim.useMachineSimulation().pass, 1);
  assert.equal(sim.useMachineSimulation().fail, 1);
});

// ------------------------------------------------------------------ follow mode (CSV simulator)

test("follow: with no queued photos Start follows the CSV simulator and never submits", async () => {
  const sim = runtime(noQueue);
  sim.startSimulation([], false, true, null);
  const state = sim.useMachineSimulation();
  assert.equal(state.mode, "follow");
  assert.equal(state.running, true);
  assert.equal(state.phase, "idle");
});

test("follow: a PCB waits at the camera for its own result and sorts on PASS and FAIL", async () => {
  const sim = runtime(noQueue);
  sim.startSimulation([], false, false, null);
  sim.observeLive(live("t1", "identifying"));
  await until(() => sim.useMachineSimulation().phase === "inspecting");
  sim.observeLive(live("t1", "comparing", { inspection_id: "INS-1" }));
  sim.observeLive(live("t1", "uploading", { inspection_id: "INS-1", decision: "PASS" }));
  await wait(60);
  assert.equal(sim.useMachineSimulation().phase, "inspecting", "not before the backend says done");
  sim.observeLive(live("t1", "done", { inspection_id: "INS-1", decision: "PASS" }));
  await until(() => sim.useMachineSimulation().completed === 1);
  assert.equal(sim.useMachineSimulation().pass, 1);

  sim.observeLive(live("t2", "identifying"));
  await until(() => sim.useMachineSimulation().phase === "inspecting");
  sim.observeLive(live("t2", "done", { inspection_id: "INS-2", decision: "FAIL" }));
  await until(() => sim.useMachineSimulation().completed === 2);
  assert.equal(sim.useMachineSimulation().fail, 1);
});

test("follow: a result finished before Start, and this browser's own photos, are ignored", async () => {
  const sim = runtime(noQueue);
  sim.startSimulation([], false, false, live("old", "done", { inspection_id: "INS-old", decision: "FAIL" }));
  sim.observeLive(live("old", "done", { inspection_id: "INS-old", decision: "FAIL" }));
  sim.observeLive(live("mine", "identifying"), new Set(["mine"]));
  await wait(60);
  const state = sim.useMachineSimulation();
  assert.equal(state.phase, "idle");
  assert.equal(state.fail, 0);
});

test("follow: the next PCB waits for the current one to finish sorting", async () => {
  const sim = runtime(noQueue);
  sim.startSimulation([], false, false, null);
  sim.observeLive(live("a", "identifying"));
  await until(() => sim.useMachineSimulation().phase === "inspecting");
  sim.observeLive(live("a", "done", { inspection_id: "INS-a", decision: "FAIL" }));
  await until(() => ["result", "transporting", "sorting"].includes(sim.useMachineSimulation().phase));
  sim.observeLive(live("b", "identifying"));
  assert.equal(sim.useMachineSimulation().token, "a", "PCB b must not replace PCB a mid-sort");
  await until(() => sim.useMachineSimulation().token === "b");
  assert.equal(sim.useMachineSimulation().fail, 1);
  assert.equal(sim.useMachineSimulation().completed, 1);
});

test("follow: errors, unidentified PCBs and REVIEW are not sorted", async () => {
  for (const [phase, decision] of [["error", null], ["not_identified", null], ["upload_failed", "FAIL"], ["done", "REVIEW"]]) {
    const sim = runtime(noQueue);
    sim.startSimulation([], false, false, null);
    sim.observeLive(live("x", "identifying"));
    await until(() => sim.useMachineSimulation().phase === "inspecting");
    sim.observeLive(live("x", phase, { inspection_id: "INS-x", decision }));
    await until(() => sim.useMachineSimulation().phase === "attention");
    const state = sim.useMachineSimulation();
    assert.equal(state.pass + state.fail, 0, `${phase}/${decision} must not be sorted`);
    assert.equal(state.unsorted, 1);
  }
});

test("follow: a backend outage keeps the PCB waiting and invents no decision", async () => {
  const sim = runtime(noQueue);
  sim.startSimulation([], false, false, null);
  sim.observeLive(live("x", "comparing", { inspection_id: "INS-x" }));
  await until(() => sim.useMachineSimulation().phase === "inspecting");
  sim.observeLive(null); // progress unavailable
  await wait(60);
  assert.equal(sim.useMachineSimulation().phase, "inspecting");
  assert.equal(sim.useMachineSimulation().decision, null);
});

test("follow: Stop lets the current inspection settle, then no further PCBs are taken", async () => {
  const sim = runtime(noQueue);
  sim.startSimulation([], false, false, null);
  sim.observeLive(live("a", "comparing"));
  await until(() => sim.useMachineSimulation().phase === "inspecting");
  sim.stopSimulation();
  assert.equal(sim.useMachineSimulation().running, true, "the current PCB is not abandoned");
  sim.observeLive(live("a", "done", { inspection_id: "INS-a", decision: "PASS" }));
  await until(() => !sim.useMachineSimulation().running);
  assert.equal(sim.useMachineSimulation().pass, 1);
  sim.observeLive(live("b", "identifying"));
  await wait(30);
  assert.equal(sim.useMachineSimulation().phase, "idle");
});

test("auto: the machine starts by itself, never replays a result finished before it saw the PCB, and counts each batch afresh", async () => {
  const sim = runtime(noQueue);
  sim.autoFollow(null);           // page load, progress not fetched yet
  sim.autoFollow(null);           // remount: no second start
  assert.equal(sim.useMachineSimulation().mode, "follow");
  sim.observeLive(live("old", "done", { inspection_id: "INS-old", decision: "PASS" }));
  await wait(60);
  assert.equal(sim.useMachineSimulation().phase, "idle", "an old result is not replayed");
  assert.equal(sim.useMachineSimulation().pass, 0);

  sim.observeBatch("batch-1");
  sim.observeLive(live("p1", "identifying"));
  await until(() => sim.useMachineSimulation().phase === "inspecting");
  sim.observeLive(live("p1", "done", { inspection_id: "INS-1", decision: "FAIL" }));
  await until(() => sim.useMachineSimulation().fail === 1);
  sim.observeBatch("batch-1");
  assert.equal(sim.useMachineSimulation().fail, 1, "same batch keeps its count");
  sim.observeBatch("batch-2");
  assert.equal(sim.useMachineSimulation().fail, 0, "a new batch starts with empty trays");
});

test("recovery: a PCB whose live progress was missed is settled from its own inspection record only", async () => {
  const sim = runtime(noQueue);
  sim.autoFollow(null);
  sim.observeLive(live("t", "comparing", { inspection_id: "INS-t" }));
  await until(() => sim.useMachineSimulation().phase === "inspecting");
  // The next PCB was first seen already finished: the live slot moved on.
  sim.observeLive(live("later", "done", { inspection_id: "INS-later", decision: "FAIL" }));
  await wait(30);
  assert.equal(sim.useMachineSimulation().phase, "inspecting");
  const cycle = sim.useMachineSimulation().cycle;
  sim.settleFromInspection(cycle, { inspection_id: "INS-other", status: "done", decision: "FAIL", stitched_image: { status: "uploaded" } });
  sim.settleFromInspection(cycle, { inspection_id: "INS-t", status: "inspecting", decision: null, stitched_image: null });
  await wait(30);
  assert.equal(sim.useMachineSimulation().phase, "inspecting", "unrelated or unfinished records do nothing");
  sim.settleFromInspection(cycle, { inspection_id: "INS-t", status: "done", decision: "PASS", stitched_image: { status: "uploaded" } });
  await until(() => sim.useMachineSimulation().pass === 1);
  assert.equal(sim.useMachineSimulation().fail, 0);
  await until(() => sim.useMachineSimulation().phase === "idle");
});

test("recovery: a PCB with no inspection ID and no progress is taken off unsorted", async () => {
  const sim = runtime(noQueue);
  sim.autoFollow(null);
  sim.observeLive(live("t", "identifying"));
  await until(() => sim.useMachineSimulation().phase === "inspecting");
  sim.abandonCycle(sim.useMachineSimulation().cycle);
  const state = sim.useMachineSimulation();
  assert.equal(state.phase, "idle");
  assert.equal(state.unsorted, 1);
  assert.equal(state.pass + state.fail, 0);
});

// ------------------------------------------------------------------ scene geometry

function sceneRuntime() {
  const scene = readFileSync(path.join(__dirname, "../src/components/simulation/MachineScene.tsx"), "utf8");
  const code = ts.transpileModule(scene, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText;
  const exports = {};
  const stub = new Proxy({}, { get: () => function Stub() {} });
  vm.runInNewContext(code, { exports, performance: { now: () => 0 }, require: (name) => {
    if (name === "three") return { MathUtils: { lerp: (a, b, t) => a + (b - a) * t }, DoubleSide: 2, SRGBColorSpace: "srgb", Color: function Color() {}, TextureLoader: function TextureLoader() {} };
    return stub;
  } });
  return exports;
}

test("scene: the positioning IR at the end of the camera view stops the PCB immediately, fully in view", () => {
  const scene = sceneRuntime();
  const L = scene.LAYOUT;
  assert.ok(L.positionIrX > L.cameraX && L.positionIrX <= L.cameraX + L.fovHalf, "IR near the downstream end of the field of view");
  for (const [w, h] of [[60, 40], [72, 40], [54, 45], [80, 36], [48, 48]]) {
    const { length, across } = scene.boardSize(w, h);
    assert.ok(across <= 0.46, "fits across the 50 mm belt");
    const at = (phase, elapsed, decision = null) => scene.boardPose({ phase, phaseDuration: 1000, decision }, elapsed, length);
    const trip = at("feeding", 1000).x + length / 2;
    assert.ok(Math.abs(trip - L.positionIrX) < 1e-9, "feeding ends as the leading edge reaches the IR beam");
    const stop = at("capturing", 0);
    assert.ok(stop.x + length / 2 - L.positionIrX <= 0.03, "stops immediately after the IR trips");
    assert.ok(stop.x - length / 2 >= L.cameraX - L.fovHalf && stop.x + length / 2 <= L.cameraX + L.fovHalf, `${w}x${h} inside the field of view`);
    for (const phase of ["positioning", "capturing", "inspecting", "result", "attention"]) {
      assert.equal(scene.beltMoving({ phase, decision: "FAIL" }), false, `${phase}: conveyor stopped`);
    }
    for (const phase of ["capturing", "inspecting", "result", "attention"]) {
      assert.deepEqual(at(phase, 0), at(phase, 99999), `${phase}: PCB stationary`);
    }
  }
});

test("scene: FAIL stops the conveyor at the exit IR, then the arm pushes the PCB into the rear FAIL tray", () => {
  const scene = sceneRuntime();
  const L = scene.LAYOUT;
  const { length } = scene.boardSize(60, 40);
  const fail = (elapsed) => scene.boardPose({ phase: "sorting", phaseDuration: 1000, decision: "FAIL" }, elapsed, length);
  const arm = (phase, decision, elapsed) => scene.armAngle({ phase, phaseDuration: 1000, decision }, elapsed);
  assert.equal(scene.beltMoving({ phase: "sorting", decision: "FAIL" }), false);
  const arrived = scene.boardPose({ phase: "transporting", phaseDuration: 1000, decision: "FAIL" }, 1000, length);
  assert.ok(Math.abs(arrived.x + length / 2 - L.exitIrX) < 1e-9, "transport ends when the exit IR trips");
  assert.ok(Math.abs(L.servoX - L.exitIrX) < 0.2 && Math.sign(L.servoZ) !== 0, "exit IR opposite the reject arm");
  assert.equal(arm("sorting", "FAIL", 100), 0, "the conveyor stops before the arm moves");
  assert.equal(fail(100).z, 0);
  assert.ok(arm("sorting", "FAIL", 600) < -1.5, "arm swung across the belt");
  assert.ok(Math.abs(arm("sorting", "FAIL", 1000)) < 1e-9, "arm back to neutral");
  const end = fail(1000);
  assert.ok(end.z < -0.6 && Math.sign(end.z) !== Math.sign(L.servoZ), "pushed away from the arm into the rear tray");
  for (const phase of ["idle", "feeding", "inspecting", "result", "transporting"]) assert.equal(arm(phase, "FAIL", 500), 0);
});

test("scene: PASS keeps the conveyor running into the PASS tray with the arm neutral", () => {
  const scene = sceneRuntime();
  const { length } = scene.boardSize(60, 40);
  assert.equal(scene.beltMoving({ phase: "sorting", decision: "PASS" }), true);
  for (const elapsed of [0, 300, 600, 1000]) assert.equal(scene.armAngle({ phase: "sorting", phaseDuration: 1000, decision: "PASS" }, elapsed), 0);
  const end = scene.boardPose({ phase: "sorting", phaseDuration: 1000, decision: "PASS" }, 1000, length);
  assert.ok(end.x > 2 && Math.abs(end.z) < 0.01, "PASS leaves over the belt end");
});
