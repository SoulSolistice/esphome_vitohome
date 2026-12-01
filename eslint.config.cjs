// ESLint for the catalog finder and editor in web/. The pages load plain
// scripts that share their top-level names, so each script gets as globals the
// names of the scripts loaded before it, read from the pages' script tags.
// CommonJS: pre-commit's Node environment finds packages through NODE_PATH,
// which import does not read.
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const js = require("@eslint/js");
const globals = require("globals");

const WEB = path.join(__dirname, "web");
const read = (file) => fs.readFileSync(path.join(WEB, file), "utf8");
const topLevel = (file) => [...read(file).matchAll(/^(?:function|const|let|class)\s+([\w$]+)/gm)].map((m) => m[1]);

// A script loaded by several pages may only use what every one of them loads
// before it.
const before = {};
for (const page of fs.readdirSync(WEB).filter((file) => file.endsWith(".html"))) {
  const scripts = [...read(page).matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)].map((m) => m[1]);
  scripts.forEach((script, i) => {
    const earlier = new Set(scripts.slice(0, i));
    before[script] = before[script] ? before[script].filter((s) => earlier.has(s)) : [...earlier];
  });
}
const libraries = new Set(Object.values(before).flat());

module.exports = [
  {
    files: ["web/**/*.js"],
    ...js.configs.recommended,
    languageOptions: {
      ecmaVersion: "latest",
      sourceType: "script",
      // module: the test harness loads the scripts in Node.
      globals: { ...globals.browser, module: "readonly" },
    },
    linterOptions: { reportUnusedDisableDirectives: "error" },
  },
  {
    files: ["web/**/*.js"],
    rules: {
      eqeqeq: ["error", "smart"],
      "no-var": "error",
      "prefer-const": "error",
      "no-shadow": "error",
    },
  },
  ...Object.entries(before).map(([script, scripts]) => ({
    files: [`web/${script}`],
    languageOptions: {
      globals: Object.fromEntries(scripts.flatMap(topLevel).map((name) => [name, "readonly"])),
    },
  })),
  // Top-level names of a script that others load after it are used there.
  {
    files: [...libraries].map((script) => `web/${script}`),
    rules: { "no-unused-vars": ["error", { vars: "local" }] },
  },
];
