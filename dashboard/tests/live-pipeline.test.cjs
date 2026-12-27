/* eslint-disable @typescript-eslint/no-require-imports -- Node's built-in CommonJS test runner. */
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function loadLibrary(file, dependencies = {}) {
  const source = readFileSync(path.join(__dirname, "../src/lib", file), "utf8");
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  const context = { exports: {}, require: (name) => dependencies[name] };
  vm.runInNewContext(js, context);
  return context.exports;
}
const decisions = loadLibrary("decisions.ts");
const { sharedPipelineSteps, pipelineDisplay } = loadLibrary("live-pipeline.ts", { "@/lib/decisions": decisions });

const photo = {
  token: "token", phase: "identifying", identification_method: "automatic",
  board_id: null, inspection_id: null, decision: null, error: null,
};

test("each real backend phase shows exactly the current active stage", () => {
  for (const [phase, active] of Object.entries({
    identifying: 0, preparing_image: 1, starting_inspection: 2, comparing: 2,
    deciding: 3, annotating: 3, saving_result: 3, uploading: 4,
  })) {
    const steps = sharedPipelineSteps({ ...photo, phase });
    assert.equal(steps.filter((step) => step.state === "active").length, 1, phase);
    assert.equal(steps[active].state, "active", phase);
    assert.equal(steps.filter((step) => step.state === "done").length, active, phase);
  }
});

test("all stages complete only after confirmed cloud upload", () => {
  const uploading = sharedPipelineSteps({ ...photo, phase: "uploading", decision: "PASS" });
  assert.equal(uploading[4].state, "active");
  assert.equal(uploading[5].state, "pending");
  for (const decision of ["PASS", "FAIL"]) {
    const done = sharedPipelineSteps({ ...photo, phase: "done", decision });
    assert.equal(done.filter((step) => step.state === "done").length, 6);
    assert.match(done[5].detail, new RegExp(decision));
  }
});

test("only PASS and FAIL are valid decisions", () => {
  assert.deepEqual([...decisions.VISIBLE_DECISIONS], ["PASS", "FAIL"]);
  assert.equal(decisions.decisionCount(7, 3), 10);
  assert.equal(decisions.visibleDecision("REVIEW"), null);
  for (const phase of ["annotating", "uploading", "done"]) {
    const steps = sharedPipelineSteps({ ...photo, phase, decision: "REVIEW" });
    for (const step of steps) assert.doesNotMatch(step.detail, /\b(REVIEW|PASS|FAIL)\b/i);
    if (phase === "done") assert.equal(steps.every(step => step.state === "done"), true);
  }
});

test("errors stay on the stage that actually failed", () => {
  const compare = sharedPipelineSteps({ ...photo, phase: "error", error_phase: "comparing", error: "model unavailable" });
  assert.equal(compare[2].state, "error");
  assert.match(compare[2].detail, /model unavailable/);
  assert.equal(compare[5].state, "pending");
  const upload = sharedPipelineSteps({ ...photo, phase: "upload_failed", error: "S3 unavailable" });
  assert.equal(upload[4].state, "error");
  assert.equal(upload[5].state, "pending");
  const unknown = sharedPipelineSteps({ ...photo, phase: "not_identified", identification_result: "UNKNOWN" });
  assert.equal(unknown[0].state, "error");
  assert.equal(unknown[1].state, "pending");
});

test("selected boards are still verified", () => {
  const steps = sharedPipelineSteps({ ...photo, identification_method: "selected" });
  assert.match(steps[0].detail, /Verify the selected PCB type/);
});

test("identification failures finish as FAIL and never show comparison as running", () => {
  for (const method of ["automatic", "selected"]) {
    const reason = method === "selected" ? "Incoming board matches another type." : "No registered golden reference matched this PCB.";
    const failed = { ...photo, identification_method: method, failure_stage: "identification", failure_reason: reason };
    for (const phase of ["starting_inspection", "deciding", "annotating", "saving_result", "uploading", "done"]) {
      const steps = sharedPipelineSteps({ ...failed, phase, decision: "FAIL" });
      assert.equal(steps[1].skipped, true);
      assert.equal(steps[2].skipped, true);
      assert.equal(steps[2].state, "done");
      assert.equal(steps[3].detail, reason);
      assert.equal(steps[3].state, ["uploading", "done"].includes(phase) ? "done" : "active");
      if (phase === "done") assert.match(steps[5].detail, /FAIL/);
    }
  }
});

test("a defect failure preserves the comparison stage and its own reason", () => {
  const steps = sharedPipelineSteps({ ...photo, phase: "done", decision: "FAIL",
    failure_stage: "comparison", failure_reason: "AI detected open." });
  assert.equal(steps[2].skipped, false);
  assert.equal(steps[3].detail, "AI detected open.");
});

test("all failure reasons appear once, including technical diagnostics", () => {
  const result = { ...photo, phase: "done", decision: "FAIL",
    failure_reason: "Colour difference exceeded the limit.",
    failure_reasons: ["Colour difference exceeded the limit.", "Alignment failed."] };
  assert.equal(sharedPipelineSteps(result)[3].detail, "Colour difference exceeded the limit. Alignment failed.");
  assert.equal(decisions.failureReasons({ ...result, decision: "PASS" }).length, 0);
});

test("fast stages catch up in order while showing the actual upload stage", () => {
  const steps = sharedPipelineSteps({ ...photo, phase: "uploading", decision: "PASS" });
  const display = pipelineDisplay(steps, 3);
  assert.equal(display[3].transition, true);
  assert.equal(display[4].active, true);
  assert.equal(display[4].complete, false);
  assert.equal(display[5].complete, false);
});

test("upload confirmation allows ordered transitions through stages five and six", () => {
  const steps = sharedPipelineSteps({ ...photo, phase: "done", decision: "PASS" });
  for (const cursor of [3, 4, 5]) {
    const display = pipelineDisplay(steps, cursor);
    assert.equal(display[cursor].transition, true);
    assert.equal(display.filter((step) => step.transition).length, 1);
    assert.equal(display.filter((step) => step.complete).length, cursor);
  }
  assert.equal(pipelineDisplay(steps, 6).filter((step) => step.complete).length, 6);
});

test("an upload failure is visible immediately even during a previous display transition", () => {
  const steps = sharedPipelineSteps({ ...photo, phase: "upload_failed", error: "S3 offline" });
  const display = pipelineDisplay(steps, 3);
  assert.equal(display[4].failed, true);
  assert.equal(display[3].complete, true);
  assert.equal(display[5].complete, false);
  assert.equal(display.filter((step) => step.transition).length, 0);
});
