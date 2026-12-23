// Local developer checks for the runtime and build shells. No production dependencies.
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { Linter } = require("eslint");
const stylelint = require("stylelint");
const root = path.resolve(__dirname, "..");
const shells = ["webui/static/shell.js", "build_ui/static/build.js"];
const sheets = ["webui/static/watt.css", "build_ui/static/build.css"];

const javascript = {
  env: { browser: true, es2022: true },
  parserOptions: { ecmaVersion: 2022 },
  rules: {
    "no-var": "error",
    "prefer-const": ["error", { destructuring: "all" }],
    "brace-style": ["error", "1tbs"],
    "operator-linebreak": ["error", "before", { overrides: { "=": "none" } }],
    "prefer-template": "error",
    "space-in-parens": ["error", "never"],
    "wrap-iife": ["error", "outside"],
    "no-multi-assign": "error",
    "no-mixed-operators": ["error", { groups: [["&&", "||"]] }],
    "max-len": ["error", {
      code: 120, ignoreStrings: true, ignoreTemplateLiterals: true, ignoreRegExpLiterals: true,
      ignoreUrls: true, ignoreComments: true,
    }],
    "no-const-assign": "error",
    "no-undef": "error",
    "no-redeclare": "error",
    "no-dupe-keys": "error",
    "no-unreachable": "error",
    "no-use-before-define": ["error", { functions: false, classes: true, variables: true }],
    "no-trailing-spaces": "error",
    indent: ["error", 2, { SwitchCase: 1, flatTernaryExpressions: true, ignoreComments: true }],
    "template-curly-spacing": ["error", "never"],
    "no-multi-spaces": "error",
    complexity: ["error", 50],
  },
};

// Surface cascade and WebView compatibility choices separately. --strict fails on them too.
const advisory = [true, { severity: "warning" }];
const css = {
  rules: {
    "rule-empty-line-before": ["always", { except: ["first-nested"], ignore: ["after-comment"] }],
    "declaration-block-single-line-max-declarations": 1,
    "number-leading-zero": "never",
    "selector-max-id": 0,
    "string-quotes": "single",
    "selector-list-comma-newline-after": "always",
    indentation: 2,
    "declaration-no-important": advisory,
    "property-no-vendor-prefix": advisory,
    "value-no-vendor-prefix": advisory,
    "at-rule-empty-line-before": ["always", { except: ["first-nested"], ignore: ["after-comment"] }],
    "declaration-property-value-disallowed-list": { "/^border(?:-(?:left|right|top|bottom))?$/": ["none"] },
    "declaration-colon-space-after": "always",
    "comment-empty-line-before": ["always", { except: ["first-nested"], ignore: ["stylelint-commands"] }],
    "color-hex-length": "short",
  },
};

async function main() {
  let errors = 0;
  let warnings = 0;
  const linter = new Linter();
  for (const file of shells) {
    const source = fs.readFileSync(path.join(root, file), "utf8");
    for (const item of linter.verify(source, javascript)) {
      console.error(`${file}:${item.line}:${item.column} error ${item.message} (${item.ruleId})`);
      errors++;
    }
  }
  for (const file of sheets) {
    const code = fs.readFileSync(path.join(root, file), "utf8");
    const report = await stylelint.lint({ code, config: css });
    for (const result of report.results) {
      for (const item of result.warnings) {
        console.error(`${file}:${item.line}:${item.column} ${item.severity} ${item.text}`);
        if (item.severity === "warning") warnings++;
        else errors++;
      }
    }
  }
  console.log(`UI checks finished with ${errors} errors and ${warnings} warnings`);
  if (errors || (warnings && process.argv.includes("--strict"))) process.exitCode = 1;
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
