#!/usr/bin/env node
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const { pathToFileURL } = require("url");

interface RenderOptions {
  html: string;
  out: string;
  selector: string;
  width: number;
  height: number;
  prefix: string;
  pdfName: string;
  timeoutMs: number;
  contactColumns: number;
}

function positiveInteger(value: unknown, fallback: number): number {
  const normalized = Number(value);
  return Number.isFinite(normalized) && normalized > 0 ? Math.floor(normalized) : fallback;
}

function sanitizeBaseName(value: unknown, fallback: string): string {
  const normalized = String(value || "")
    .replace(/[<>:"/\\|?*\x00-\x1F]/g, "_")
    .replace(/\s+/g, " ")
    .trim();
  return normalized || fallback;
}

function parseArgs(argv: string[]): RenderOptions {
  const values = new Map<string, string>();
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (!token || !token.startsWith("--")) continue;
    const next = argv[index + 1];
    if (!next || next.startsWith("--")) {
      values.set(token.slice(2), "true");
      continue;
    }
    values.set(token.slice(2), next);
    index += 1;
  }

  const htmlValue = values.get("html");
  const outValue = values.get("out");
  if (!htmlValue || !outValue) {
    throw new Error(
      "Usage: electron dist-app/scripts/render-page-book.js --html <book.html> --out <output-dir> " +
        "[--selector .page] [--width 1200] [--height 1697] [--prefix BOOK] [--pdf-name BOOK.pdf]"
    );
  }

  const html = path.resolve(htmlValue);
  const out = path.resolve(outValue);
  const prefix = sanitizeBaseName(values.get("prefix") || path.basename(html, path.extname(html)), "page-book");
  return {
    html,
    out,
    selector: values.get("selector") || ".page",
    width: positiveInteger(values.get("width"), 1200),
    height: positiveInteger(values.get("height"), 1697),
    prefix,
    pdfName: sanitizeBaseName(values.get("pdf-name") || `${prefix}.pdf`, `${prefix}.pdf`),
    timeoutMs: positiveInteger(values.get("timeout-ms"), 60000),
    contactColumns: positiveInteger(values.get("contact-columns"), 4),
  };
}

function pixelsToInches(pixels: number): number {
  return pixels / 96;
}

function countPdfPages(buffer: Buffer): number {
  const matches = buffer.toString("latin1").match(/\/Type\s*\/Page\b/g);
  return matches ? matches.length : 0;
}

function inspectPdfPageSizes(buffer: Buffer): Array<{ widthPoints: number; heightPoints: number }> {
  const source = buffer.toString("latin1");
  const boxes = Array.from(source.matchAll(/\/MediaBox\s*\[\s*([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s*\]/g));
  return boxes.map((match) => ({
    widthPoints: Math.abs(Number(match[3]) - Number(match[1])),
    heightPoints: Math.abs(Number(match[4]) - Number(match[2])),
  }));
}

function validatePdfPageSizes(buffer: Buffer, expectedPageCount: number, widthPixels: number, heightPixels: number): Record<string, unknown> {
  const sizes = inspectPdfPageSizes(buffer);
  const expectedWidthPoints = pixelsToInches(widthPixels) * 72;
  const expectedHeightPoints = pixelsToInches(heightPixels) * 72;
  const tolerancePoints = 1;
  if (sizes.length !== expectedPageCount) {
    throw new Error(`PDF MediaBox count ${sizes.length} does not match expected page count ${expectedPageCount}`);
  }
  const mismatches = sizes.map((size, index) => ({ page: index + 1, ...size })).filter((size) =>
    Math.abs(size.widthPoints - expectedWidthPoints) > tolerancePoints ||
    Math.abs(size.heightPoints - expectedHeightPoints) > tolerancePoints
  );
  if (mismatches.length) {
    throw new Error(`PDF page size mismatch: expected ${expectedWidthPoints}x${expectedHeightPoints}pt; got ${JSON.stringify(mismatches)}`);
  }
  return {
    expectedWidthPoints,
    expectedHeightPoints,
    tolerancePoints,
    mediaBoxCount: sizes.length,
    pages: sizes,
  };
}

function sha256Buffer(buffer: Buffer): string {
  return crypto.createHash("sha256").update(buffer).digest("hex");
}

function sha256File(filePath: string): string {
  return sha256Buffer(fs.readFileSync(filePath));
}

function ensureEmptyDirectory(directoryPath: string): void {
  fs.rmSync(directoryPath, { recursive: true, force: true });
  fs.mkdirSync(directoryPath, { recursive: true });
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function escapeScriptValue(value: unknown): string {
  return JSON.stringify(value);
}

function buildReadinessScript(selector: string): string {
  return `
    (async () => {
      const timeoutAt = Date.now() + 45000;
      const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
      while (document.readyState === "loading" && Date.now() < timeoutAt) await sleep(40);
      await Promise.all(Array.from(document.images || []).map((image) => {
        if (image.complete && image.naturalWidth > 0) return Promise.resolve();
        return new Promise((resolve) => {
          image.addEventListener("load", resolve, { once: true });
          image.addEventListener("error", resolve, { once: true });
        });
      }));
      if (document.fonts && document.fonts.ready) await document.fonts.ready;
      while (document.documentElement.dataset.printReady && document.documentElement.dataset.printReady !== "true" && Date.now() < timeoutAt) await sleep(40);
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const pages = Array.from(document.querySelectorAll(${escapeScriptValue(selector)}));
      const images = Array.from(document.images || []);
      return {
        readyState: document.readyState,
        pageCount: pages.length,
        fonts: document.fonts ? document.fonts.status : "unsupported",
        imageCount: images.length,
        brokenImages: images.filter((image) => !image.complete || image.naturalWidth === 0).map((image) => image.currentSrc || image.src),
        printReady: document.documentElement.dataset.printReady || null,
      };
    })()
  `;
}

function buildPageIsolationScript(selector: string, index: number, width: number, height: number): string {
  const isolationCss = [
    `html, body { margin: 0 !important; width: ${width}px !important; height: ${height}px !important; min-width: ${width}px !important; min-height: ${height}px !important; overflow: hidden !important; background: transparent !important; }`,
    `.book { margin: 0 !important; width: ${width}px !important; height: ${height}px !important; overflow: hidden !important; }`,
    `${selector} { display: none !important; margin: 0 !important; }`,
    `${selector}.kait-page-book-render-target { display: block !important; position: relative !important; left: 0 !important; top: 0 !important; width: ${width}px !important; height: ${height}px !important; margin: 0 !important; }`,
    `.print-ready { display: none !important; }`,
  ].join("\n");

  return `
    (() => {
      const selector = ${escapeScriptValue(selector)};
      const pages = Array.from(document.querySelectorAll(selector));
      const target = pages[${index}];
      if (!target) throw new Error("Missing page index ${index}");
      let style = document.getElementById("kait-page-book-render-style");
      if (!style) {
        style = document.createElement("style");
        style.id = "kait-page-book-render-style";
        document.head.appendChild(style);
      }
      style.textContent = ${escapeScriptValue(isolationCss)};
      pages.forEach((page) => page.classList.remove("kait-page-book-render-target"));
      target.classList.add("kait-page-book-render-target");
      window.scrollTo(0, 0);
      const pageRect = target.getBoundingClientRect();
      const leafText = Array.from(target.querySelectorAll("*")).filter((element) => element.children.length === 0 && element.textContent && element.textContent.trim());
      const outsideText = leafText.map((element) => {
        const rect = element.getBoundingClientRect();
        return { text: element.textContent.trim().replace(/\\s+/g, " ").slice(0, 120), left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom, fontSize: parseFloat(getComputedStyle(element).fontSize) };
      }).filter((item) => item.left < pageRect.left - 0.5 || item.top < pageRect.top - 0.5 || item.right > pageRect.right + 0.5 || item.bottom > pageRect.bottom + 0.5);
      const fonts = leafText.map((element) => parseFloat(getComputedStyle(element).fontSize)).filter(Number.isFinite);
      return {
        page: ${index + 1},
        pageRect: { width: pageRect.width, height: pageRect.height, left: pageRect.left, top: pageRect.top },
        outsideText,
        minFontPx: fonts.length ? Math.min(...fonts) : null,
      };
    })()
  `;
}

async function createContactSheets(sharp: any, pagePaths: string[], outDir: string, prefix: string, width: number, height: number, columns: number): Promise<Record<string, string>> {
  const tileWidth = 288;
  const tileHeight = Math.max(1, Math.round((height / width) * tileWidth));
  const gapX = 27;
  const gapY = 35;
  const labelHeight = 24;
  const rows = Math.ceil(pagePaths.length / columns);
  const boardWidth = 20 + columns * (tileWidth + gapX) - gapX + 20;
  const boardHeight = 20 + rows * (tileHeight + gapY + labelHeight) - gapY + 20;
  const outputs: Record<string, string> = {};

  for (const mode of ["color", "grayscale", "silhouette"]) {
    const composites: any[] = [];
    for (let index = 0; index < pagePaths.length; index += 1) {
      let pipeline = sharp(pagePaths[index]).resize(tileWidth, tileHeight, { fit: "fill" });
      if (mode === "grayscale") pipeline = pipeline.grayscale();
      if (mode === "silhouette") pipeline = pipeline.grayscale().threshold(150);
      const imageBuffer = await pipeline.png().toBuffer();
      const left = 20 + (index % columns) * (tileWidth + gapX);
      const top = 20 + Math.floor(index / columns) * (tileHeight + gapY + labelHeight) + labelHeight;
      const label = String(index + 1).padStart(2, "0");
      const labelSvg = Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="80" height="22"><text x="0" y="16" font-family="Arial" font-size="14" fill="#07101b">${label}</text></svg>`);
      composites.push({ input: labelSvg, left, top: top - labelHeight });
      composites.push({ input: imageBuffer, left, top });
    }
    const outputPath = path.join(outDir, `${prefix}_contact-${mode}.png`);
    await sharp({ create: { width: boardWidth, height: boardHeight, channels: 3, background: { r: 228, g: 231, b: 232 } } })
      .composite(composites)
      .png()
      .toFile(outputPath);
    outputs[mode] = outputPath;
  }
  return outputs;
}

async function renderBook(options: RenderOptions): Promise<Record<string, unknown>> {
  if (!fs.existsSync(options.html)) throw new Error(`HTML not found: ${options.html}`);
  fs.mkdirSync(options.out, { recursive: true });
  const pagesDir = path.join(options.out, "pages");
  const thumbsDir = path.join(options.out, "pages-25pct");
  ensureEmptyDirectory(pagesDir);
  ensureEmptyDirectory(thumbsDir);

  const electron = require("electron");
  const sharp = require("sharp");
  const { app, BrowserWindow } = electron;
  app.disableHardwareAcceleration();
  app.commandLine.appendSwitch("force-device-scale-factor", "1");
  app.commandLine.appendSwitch("disable-features", "CalculateNativeWinOcclusion");
  await app.whenReady();

  const win = new BrowserWindow({
    show: false,
    useContentSize: true,
    width: options.width,
    height: options.height,
    backgroundColor: "#f4f5f2",
    webPreferences: { backgroundThrottling: false, contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  win.setContentSize(options.width, options.height);
  win.webContents.setZoomFactor(1);

  const watchdog = setTimeout(() => {
    try { win.destroy(); } catch {}
    app.exit(1);
  }, options.timeoutMs);

  try {
    const url = pathToFileURL(options.html).href + `?kaitRender=${Date.now()}`;
    await win.loadURL(url);
    const readiness = await win.webContents.executeJavaScript(buildReadinessScript(options.selector), true);
    if (!readiness || readiness.pageCount <= 0) throw new Error(`No pages matched selector: ${options.selector}`);
    if (Array.isArray(readiness.brokenImages) && readiness.brokenImages.length) {
      throw new Error(`Broken images: ${JSON.stringify(readiness.brokenImages)}`);
    }

    const pagePaths: string[] = [];
    const pageMetrics: any[] = [];
    for (let index = 0; index < readiness.pageCount; index += 1) {
      const metrics = await win.webContents.executeJavaScript(buildPageIsolationScript(options.selector, index, options.width, options.height), true);
      await wait(80);
      const image = await win.webContents.capturePage({ x: 0, y: 0, width: options.width, height: options.height });
      const png = image.toPNG();
      const metadata = await sharp(png).metadata();
      if (metadata.width !== options.width || metadata.height !== options.height) {
        throw new Error(`Page ${index + 1} captured at ${metadata.width}x${metadata.height}; expected ${options.width}x${options.height}`);
      }
      const pagePath = path.join(pagesDir, `page-${String(index + 1).padStart(2, "0")}.png`);
      fs.writeFileSync(pagePath, png);
      const thumbPath = path.join(thumbsDir, path.basename(pagePath));
      await sharp(png).resize(Math.round(options.width / 4), Math.round(options.height / 4), { fit: "fill" }).png().toFile(thumbPath);
      pagePaths.push(pagePath);
      pageMetrics.push({ ...metrics, path: pagePath, bytes: png.length, sha256: sha256Buffer(png) });
    }

    await win.loadURL(url);
    const printReadiness = await win.webContents.executeJavaScript(buildReadinessScript(options.selector), true);
    await win.webContents.executeJavaScript(`
      (() => {
        let style = document.getElementById("kait-page-book-print-style");
        if (!style) {
          style = document.createElement("style");
          style.id = "kait-page-book-print-style";
          document.head.appendChild(style);
        }
        style.textContent = ${escapeScriptValue(`@page { size: ${options.width}px ${options.height}px; margin: 0; }`)};
      })()
    `, true);
    const pdf = await win.webContents.printToPDF({
      printBackground: true,
      landscape: options.width > options.height,
      margins: { top: 0, bottom: 0, left: 0, right: 0 },
      pageSize: { width: pixelsToInches(options.width), height: pixelsToInches(options.height) },
      preferCSSPageSize: true,
      scale: 1,
    });
    const pdfPath = path.join(options.out, options.pdfName.toLowerCase().endsWith(".pdf") ? options.pdfName : `${options.pdfName}.pdf`);
    fs.writeFileSync(pdfPath, pdf);
    const pdfPageCount = countPdfPages(pdf);
    if (pdfPageCount !== readiness.pageCount) {
      throw new Error(`PDF page count ${pdfPageCount} does not match HTML page count ${readiness.pageCount}`);
    }
    const pdfPageSizes = validatePdfPageSizes(pdf, readiness.pageCount, options.width, options.height);

    const contacts = await createContactSheets(sharp, pagePaths, options.out, options.prefix, options.width, options.height, options.contactColumns);
    const coverPreview = path.join(options.out, `${options.prefix}_cover-preview.png`);
    await sharp(pagePaths[0]).resize(Math.round(options.width / 2), Math.round(options.height / 2), { fit: "fill" }).png().toFile(coverPreview);

    const receipt = {
      schemaVersion: 1,
      status: "pass",
      createdAt: new Date().toISOString(),
      renderer: { electron: process.versions["electron"], node: process.versions.node, script: __filename },
      input: { html: options.html, selector: options.selector, width: options.width, height: options.height },
      readiness,
      printReadiness,
      outputs: {
        outputDirectory: options.out,
        pdf: { path: pdfPath, bytes: pdf.length, sha256: sha256Buffer(pdf), pageCount: pdfPageCount, pageSizes: pdfPageSizes },
        pagesDirectory: pagesDir,
        thumbnailsDirectory: thumbsDir,
        contacts,
        coverPreview,
      },
      pages: pageMetrics,
    };
    const receiptPath = path.join(options.out, `${options.prefix}_render-receipt.json`);
    fs.writeFileSync(receiptPath, JSON.stringify(receipt, null, 2));
    return { ...receipt, receiptPath, receiptSha256: sha256File(receiptPath) };
  } finally {
    clearTimeout(watchdog);
    if (!win.isDestroyed()) win.destroy();
    app.quit();
  }
}

async function main(): Promise<void> {
  try {
    const options = parseArgs(process.argv.slice(2));
    const result = await renderBook(options);
    console.log(JSON.stringify(result, null, 2));
  } catch (error) {
    const message = error instanceof Error && error.stack ? error.stack : String(error);
    console.error(message);
    process.exitCode = 1;
    try {
      const electron = require("electron");
      electron.app?.exit?.(1);
    } catch {}
  }
}

module.exports = { buildPageIsolationScript, countPdfPages, inspectPdfPageSizes, main, parseArgs, pixelsToInches, renderBook, sanitizeBaseName, validatePdfPageSizes };
if (require.main === module) void main();
