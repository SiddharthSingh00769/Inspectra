/* eslint-disable @typescript-eslint/no-require-imports -- Node's built-in CommonJS test runner. */
const assert = require("node:assert/strict");
const { existsSync, readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const js = ts.transpileModule(readFileSync(path.join(__dirname, "../src/lib/roles.ts"), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;

function load(data = new Map()) {
  const window = {
    sessionStorage: { getItem: (key) => data.get(key) ?? null, setItem: (key, value) => data.set(key, value), removeItem: (key) => data.delete(key) },
    addEventListener() {}, removeEventListener() {},
  };
  const roles = {};
  vm.runInNewContext(js, { exports: roles, window, require: () => ({ useSyncExternalStore: (_s, get) => get() }) });
  return roles;
}

test("each role requires its own password and survives a reload", () => {
  for (const role of ["operator", "manager", "owner"]) {
    const session = new Map();
    const roles = load(session);
    assert.equal(roles.getRole(), null);
    assert.equal(roles.login(role, "incorrect"), false);
    assert.equal(roles.getRole(), null);
    assert.equal(roles.login(role, roles.DEMO_PASSWORDS[role]), true);
    assert.equal(load(session).getRole(), role);
    const other = role === "owner" ? "operator" : "owner";
    assert.equal(roles.login(other, roles.DEMO_PASSWORDS[other]), false);
    roles.logout();
    assert.equal(load(session).getRole(), null);
  }
});

test("unknown and old stored roles do not create a session", () => {
  assert.equal(load(new Map([["inspectra.role", "manager"]])).getRole(), null);
  assert.equal(load(new Map([["inspectra.demo-session", "admin"]])).getRole(), null);
});

test("direct pages use the role lists and history detail mapping", () => {
  const roles = load();
  for (const role of roles.ROLES) {
    assert.ok(role.pages.includes(role.home));
    for (const page of role.pages) {
      assert.ok(existsSync(path.join(__dirname, "../src/app", page, "page.tsx")));
      assert.equal(roles.canVisit(role.id, page), true);
    }
  }
  assert.equal(roles.canVisit("operator", "/results/INS-123"), true);
  assert.equal(roles.canVisit("owner", "/results/INS-123"), false);
  assert.equal(roles.canVisit("operator", "/analytics"), false);
  assert.equal(roles.canVisit("owner", "/registration"), false);
  assert.equal(roles.canVisit("manager", "/inspect"), true);
  assert.equal(roles.canVisit("operator", "/inspect"), false);
  assert.equal(roles.canVisit("manager", "/analytics-other"), false);
});
