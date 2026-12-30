import { spawnSync } from "node:child_process";
import { access, readFile } from "node:fs/promises";
import { constants } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const desktopRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const projectRoot = resolve(desktopRoot, "..");
const rendererRoot = resolve(projectRoot, "kait_core");
const rendererDist = resolve(rendererRoot, "dist");
const rendererMetadata = resolve(rendererDist, "build-metadata.json");
const engineEntry = resolve(projectRoot, "dist/core/kait_core_engine.exe");
const requireEngine = process.argv.includes("--require-engine");

function fail(message) {
  throw new Error(`[kait-core-desktop] ${message}`);
}

function buildRenderer() {
  const completed = spawnSync(
    process.execPath,
    [resolve(rendererRoot, "scripts/build.mjs")],
    {
      cwd: rendererRoot,
      encoding: "utf8",
      stdio: "pipe",
    },
  );
  if (completed.error) fail(`renderer build could not start: ${completed.error.message}`);
  if (completed.status !== 0) {
    process.stdout.write(completed.stdout ?? "");
    process.stderr.write(completed.stderr ?? "");
    fail(`renderer build exited with code ${completed.status}`);
  }
}

async function assertReadable(path, label) {
  try {
    await access(path, constants.R_OK);
  } catch {
    fail(`${label} is missing or unreadable: ${path}`);
  }
}

buildRenderer();
await assertReadable(rendererMetadata, "renderer metadata");
await assertReadable(resolve(desktopRoot, "src/main.cjs"), "Electron main process");
await assertReadable(resolve(desktopRoot, "src/preload.cjs"), "Electron preload bridge");

const metadata = JSON.parse(await readFile(rendererMetadata, "utf8"));
if (
  metadata.schema_version !== "2.0.0" ||
  metadata.product !== "KAIT Core" ||
  metadata.product_profile !== "kait_core" ||
  metadata.consumer_product_name !== "KAIT Client" ||
  metadata.renderer !== "kait-core-desktop" ||
  metadata.renderer_version !== 3 ||
  metadata.entrypoint !== "dist/index.html"
) {
  fail("renderer metadata does not identify the admitted Core compatibility package and KAIT Client consumer surface");
}

const expectedOutputs = ["dist/app.js", "dist/index.html", "dist/styles.css"];
const actualOutputs = metadata.assets?.map((asset) => asset.output);
if (JSON.stringify(actualOutputs) !== JSON.stringify(expectedOutputs)) {
  fail(`renderer asset manifest mismatch: ${JSON.stringify(actualOutputs)}`);
}
for (const asset of metadata.assets) {
  await assertReadable(resolve(projectRoot, "kait_core", asset.output), `renderer asset ${asset.output}`);
}

if (requireEngine) {
  await assertReadable(engineEntry, "Core engine dist/core/kait_core_engine.exe");
}

console.log(
  `[kait-core-desktop] verified ${metadata.assets.length} renderer assets${
    requireEngine ? " and dist/core/kait_core_engine.exe" : " (engine admission not requested)"
  }`,
);
