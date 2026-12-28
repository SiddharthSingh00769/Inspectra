/* eslint-disable @typescript-eslint/no-require-imports -- Node's built-in CommonJS test runner. */
const { readFileSync } = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

// Compile once per suite, but give every simulated browser its own module state.
module.exports = function compileSource(relativePath) {
  const fileName = path.join(__dirname, "../src", relativePath);
  const { outputText } = ts.transpileModule(readFileSync(fileName, "utf8"), {
    fileName,
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  });
  const script = new vm.Script(outputText, { filename: relativePath });
  return function load(globals = {}) {
    const context = { exports: {}, ...globals };
    script.runInNewContext(context);
    return context.exports;
  };
};
