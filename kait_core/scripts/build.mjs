import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { basename, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const distRoot = resolve(packageRoot, "dist");
const metadataRelative = "dist/build-metadata.json";
const metadataPath = resolve(packageRoot, metadataRelative);
const sourceRelatives = ["src/app.js", "src/index.html", "src/styles.css"].sort();

const sourceAssets = await Promise.all(
  sourceRelatives.map(async (source) => {
    const bytes = await readFile(resolve(packageRoot, source));
    const output = `dist/${basename(source)}`;
    return {
      source,
      output,
      bytes,
      sha256: createHash("sha256").update(bytes).digest("hex"),
    };
  }),
);

const bundleHash = createHash("sha256");
for (const asset of sourceAssets) {
  bundleHash.update(`${asset.source}\0${asset.sha256}\0${asset.bytes.byteLength}\n`, "utf8");
}

const metadata = {
  schema_version: "2.0.0",
  product: "KAIT Core",
  product_profile: "kait_core",
  consumer_product_name: "KAIT Client",
  renderer: "kait-core-desktop",
  renderer_version: 3,
  entrypoint: "dist/index.html",
  assets: sourceAssets.map(({ source, output, bytes, sha256 }) => ({
    source,
    output,
    bytes: bytes.byteLength,
    sha256,
  })),
  bundle_sha256: bundleHash.digest("hex"),
};

// Do not delete the whole dist directory: an open Electron/browser preview may
// hold renderer files on Windows. This build owns only the manifest-listed
// assets and rewrites them deterministically in place.
await mkdir(distRoot, { recursive: true });
for (const asset of sourceAssets) {
  await writeFile(resolve(packageRoot, asset.output), asset.bytes);
}
await writeFile(metadataPath, `${JSON.stringify(metadata, null, 2)}\n`, "utf8");

console.log(
  `[kait-core-renderer] built ${metadata.assets.length} assets (${metadata.bundle_sha256})`,
);
