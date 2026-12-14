/* eslint-disable @typescript-eslint/no-require-imports -- Node's built-in CommonJS test runner. */
const assert = require("node:assert/strict");
const { existsSync, readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const js = ts.transpileModule(readFileSync(path.join(__dirname, "../src/lib/roles.ts"), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;

function load(stored) {
  const data = new Map(stored === undefined ? [] : [["inspectra.role", stored]]);
  const window = {
    localStorage: { getItem: (key) => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) },
    addEventListener() {}, removeEventListener() {},
  };
  const roles = {};
  vm.runInNewContext(js, { exports: roles, window, require: () => ({ useSyncExternalStore: (_s, get) => get() }) });
  return { roles, data };
}

test("roles: Production Manager by default and for an unknown saved value", () => {
  assert.equal(load().roles.getRole(), "manager");
  assert.equal(load("admin").roles.getRole(), "manager");
});

test("roles: the chosen role is saved and used", () => {
  const { roles, data } = load();
  roles.setRole("operator");
  assert.equal(data.get("inspectra.role"), "operator");
  assert.equal(roles.useRole(), "operator");
  assert.equal(load("owner").roles.getRole(), "owner");
});

test("roles: each home page is one of its own tabs, and every tab is a real page", () => {
  const { roles } = load();
  for (const role of roles.ROLES) {
    assert.ok(role.pages.includes(role.home), `${role.id} home is a tab`);
    for (const page of role.pages) {
      assert.ok(existsSync(path.join(__dirname, "../src/app", page, "page.tsx")), `${page} exists`);
    }
  }
  const byId = Object.fromEntries(roles.ROLES.map((role) => [role.id, role]));
  assert.equal(byId.operator.home, "/live");
  assert.ok(!byId.operator.pages.includes("/analytics"), "operators do not get analytics");
  assert.ok(byId.manager.pages.includes("/registration"), "managers set up PCB types");
  assert.deepEqual([...byId.owner.pages], ["/overview", "/analytics"]);
});
