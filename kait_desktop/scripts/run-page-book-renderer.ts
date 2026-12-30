#!/usr/bin/env node
const fs = require("fs");
const os = require("os");
const path = require("path");
const childProcess = require("child_process");

function run(): void {
  const electronExecutable = require("electron");
  if (typeof electronExecutable !== "string" || !fs.existsSync(electronExecutable)) {
    throw new Error(`Electron executable not found: ${String(electronExecutable)}`);
  }

  const rendererModule = path.join(__dirname, "render-page-book.js");
  if (!fs.existsSync(rendererModule)) {
    throw new Error(`Compiled renderer module not found: ${rendererModule}`);
  }

  const bootstrapDirectory = fs.mkdtempSync(path.join(os.tmpdir(), "kait-page-book-renderer-"));
  try {
    fs.writeFileSync(
      path.join(bootstrapDirectory, "package.json"),
      JSON.stringify({ name: "kait-page-book-renderer", version: "1.0.0", private: true, main: "main.js" }, null, 2)
    );
    fs.writeFileSync(
      path.join(bootstrapDirectory, "main.js"),
      `const renderer = require(${JSON.stringify(rendererModule)});\nvoid renderer.main();\n`
    );

    const result = childProcess.spawnSync(electronExecutable, [bootstrapDirectory, ...process.argv.slice(2)], {
      cwd: process.cwd(),
      env: { ...process.env, KAIT_PAGE_BOOK_RENDERER: "1" },
      stdio: "inherit",
      windowsHide: true,
    });

    if (result.error) throw result.error;
    if (result.signal) throw new Error(`Electron renderer exited with signal ${result.signal}`);
    process.exitCode = result.status ?? 1;
  } finally {
    fs.rmSync(bootstrapDirectory, { recursive: true, force: true });
  }
}

try {
  run();
} catch (error) {
  console.error(error instanceof Error && error.stack ? error.stack : String(error));
  process.exitCode = 1;
}
