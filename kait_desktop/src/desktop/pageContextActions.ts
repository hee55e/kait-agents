// Browser page context helpers used by Electron webContents menus.
// Keep QR/share generation outside webContentsService so menu ownership remains small.

const PAGE_QR_LOW_SPECS = [
  null,
  { version: 1, totalCodewords: 26, dataCodewords: 19, eccPerBlock: 7, numBlocks: 1, alignment: [] },
  { version: 2, totalCodewords: 44, dataCodewords: 34, eccPerBlock: 10, numBlocks: 1, alignment: [6, 18] },
  { version: 3, totalCodewords: 70, dataCodewords: 55, eccPerBlock: 15, numBlocks: 1, alignment: [6, 22] },
  { version: 4, totalCodewords: 100, dataCodewords: 80, eccPerBlock: 20, numBlocks: 1, alignment: [6, 26] },
  { version: 5, totalCodewords: 134, dataCodewords: 108, eccPerBlock: 26, numBlocks: 1, alignment: [6, 30] },
  { version: 6, totalCodewords: 172, dataCodewords: 136, eccPerBlock: 18, numBlocks: 2, alignment: [6, 34] },
  { version: 7, totalCodewords: 196, dataCodewords: 156, eccPerBlock: 20, numBlocks: 2, alignment: [6, 22, 38] },
  { version: 8, totalCodewords: 242, dataCodewords: 194, eccPerBlock: 24, numBlocks: 2, alignment: [6, 24, 42] },
  { version: 9, totalCodewords: 292, dataCodewords: 232, eccPerBlock: 30, numBlocks: 2, alignment: [6, 26, 46] },
] as const;

function escapeHtml(value: any) {
  return String(value || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function isReadablePageUrl(rawUrl: any) {
  const url = String(rawUrl || "").trim();
  if (!url) return false;
  if (/^(about:blank|data:|blob:|devtools:|javascript:)/i.test(url)) return false;
  return /^(https?:|file:)/i.test(url);
}

function buildPageSourceUrl(rawUrl: any) {
  const url = String(rawUrl || "").trim();
  if (!isReadablePageUrl(url)) return null;
  if (url.startsWith("view-source:")) return url;
  return `view-source:${url}`;
}

function writeCodewordBits(bits: number[], codeword: number) {
  for (let i = 7; i >= 0; i -= 1) {
    bits.push((codeword >>> i) & 1);
  }
}

function pushBits(bits: number[], value: number, length: number) {
  for (let i = length - 1; i >= 0; i -= 1) {
    bits.push((value >>> i) & 1);
  }
}

function getQrSpecForByteLength(byteLength: number) {
  for (const spec of PAGE_QR_LOW_SPECS) {
    if (!spec) continue;
    const usableBits = spec.dataCodewords * 8;
    const requiredBits = 4 + 8 + byteLength * 8;
    if (requiredBits <= usableBits) return spec;
  }
  return null;
}

function gfMultiply(left: number, right: number) {
  let x = left;
  let y = right;
  let result = 0;
  while (y !== 0) {
    if ((y & 1) !== 0) result ^= x;
    x <<= 1;
    if ((x & 0x100) !== 0) x ^= 0x11d;
    y >>>= 1;
  }
  return result & 0xff;
}

function gfPow(base: number, exponent: number) {
  let result = 1;
  for (let i = 0; i < exponent; i += 1) {
    result = gfMultiply(result, base);
  }
  return result;
}

function reedSolomonGenerator(degree: number) {
  let coefficients = [1];
  for (let i = 0; i < degree; i += 1) {
    const root = gfPow(2, i);
    const next = Array(coefficients.length + 1).fill(0);
    for (let j = 0; j < coefficients.length; j += 1) {
      const coefficient = coefficients[j] || 0;
      next[j] ^= coefficient;
      next[j + 1] ^= gfMultiply(coefficient, root);
    }
    coefficients = next;
  }
  return coefficients.slice(1);
}

function reedSolomonRemainder(data: number[], degree: number) {
  const generator = reedSolomonGenerator(degree);
  const result = data.concat(Array(degree).fill(0));
  for (let i = 0; i < data.length; i += 1) {
    const factor = result[i] || 0;
    if (factor === 0) continue;
    for (let j = 0; j < generator.length; j += 1) {
      result[i + j + 1] = (result[i + j + 1] || 0) ^ gfMultiply(generator[j] || 0, factor);
    }
  }
  return result.slice(data.length);
}

function encodeQrDataCodewords(text: string, dataCodewords: number) {
  const dataBytes = Array.from(Buffer.from(text, "utf8"));
  const bits: number[] = [];
  pushBits(bits, 0b0100, 4);
  pushBits(bits, dataBytes.length, 8);
  dataBytes.forEach((byte) => writeCodewordBits(bits, byte));

  const maxBits = dataCodewords * 8;
  const terminatorLength = Math.min(4, Math.max(0, maxBits - bits.length));
  for (let i = 0; i < terminatorLength; i += 1) bits.push(0);
  while (bits.length % 8 !== 0) bits.push(0);

  const codewords: number[] = [];
  for (let i = 0; i < bits.length; i += 8) {
    let byte = 0;
    for (let j = 0; j < 8; j += 1) byte = (byte << 1) | (bits[i + j] || 0);
    codewords.push(byte);
  }

  const pads = [0xec, 0x11];
  let padIndex = 0;
  while (codewords.length < dataCodewords) {
    codewords.push(pads[padIndex % pads.length] || 0xec);
    padIndex += 1;
  }
  return codewords;
}

function interleaveQrCodewords(dataCodewords: number[], spec: NonNullable<(typeof PAGE_QR_LOW_SPECS)[number]>) {
  const blockLength = Math.floor(spec.dataCodewords / spec.numBlocks);
  const dataBlocks: number[][] = [];
  const eccBlocks: number[][] = [];
  for (let i = 0; i < spec.numBlocks; i += 1) {
    const block = dataCodewords.slice(i * blockLength, (i + 1) * blockLength);
    dataBlocks.push(block);
    eccBlocks.push(reedSolomonRemainder(block, spec.eccPerBlock));
  }

  const result: number[] = [];
  for (let i = 0; i < blockLength; i += 1) {
    for (const block of dataBlocks) result.push(block[i] || 0);
  }
  for (let i = 0; i < spec.eccPerBlock; i += 1) {
    for (const block of eccBlocks) result.push(block[i] || 0);
  }
  return result;
}

function getQrFormatBits(mask: number) {
  const errorCorrectionLow = 0b01;
  const data = (errorCorrectionLow << 3) | mask;
  let bits = data << 10;
  for (let i = 14; i >= 10; i -= 1) {
    if (((bits >>> i) & 1) !== 0) bits ^= 0x537 << (i - 10);
  }
  return ((data << 10) | bits) ^ 0x5412;
}

function buildQrSvg(text: string) {
  const byteLength = Buffer.byteLength(text, "utf8");
  const spec = getQrSpecForByteLength(byteLength);
  if (!spec) {
    throw new Error("URL is too long for the built-in QR generator");
  }

  const size = 21 + (spec.version - 1) * 4;
  const modules = Array.from({ length: size }, () => Array(size).fill(false));
  const isFunction = Array.from({ length: size }, () => Array(size).fill(false));

  const setFunctionModule = (x: number, y: number, dark: boolean) => {
    if (x < 0 || y < 0 || x >= size || y >= size) return;
    modules[y]![x] = dark;
    isFunction[y]![x] = true;
  };

  const drawFinderPattern = (x: number, y: number) => {
    for (let dy = -1; dy <= 7; dy += 1) {
      for (let dx = -1; dx <= 7; dx += 1) {
        const xx = x + dx;
        const yy = y + dy;
        if (xx < 0 || yy < 0 || xx >= size || yy >= size) continue;
        const dark =
          dx >= 0 && dx <= 6 && dy >= 0 && dy <= 6 &&
          (dx === 0 || dx === 6 || dy === 0 || dy === 6 || (dx >= 2 && dx <= 4 && dy >= 2 && dy <= 4));
        setFunctionModule(xx, yy, dark);
      }
    }
  };

  const drawAlignmentPattern = (centerX: number, centerY: number) => {
    for (let dy = -2; dy <= 2; dy += 1) {
      for (let dx = -2; dx <= 2; dx += 1) {
        const distance = Math.max(Math.abs(dx), Math.abs(dy));
        setFunctionModule(centerX + dx, centerY + dy, distance === 2 || distance === 0);
      }
    }
  };

  drawFinderPattern(0, 0);
  drawFinderPattern(size - 7, 0);
  drawFinderPattern(0, size - 7);

  for (let i = 8; i < size - 8; i += 1) {
    const dark = i % 2 === 0;
    setFunctionModule(i, 6, dark);
    setFunctionModule(6, i, dark);
  }

  for (const y of spec.alignment) {
    for (const x of spec.alignment) {
      const overlapsFinder =
        (x <= 8 && y <= 8) ||
        (x >= size - 9 && y <= 8) ||
        (x <= 8 && y >= size - 9);
      if (!overlapsFinder) drawAlignmentPattern(x, y);
    }
  }

  for (let i = 0; i < 8; i += 1) {
    if (i !== 6) {
      setFunctionModule(8, i, false);
      setFunctionModule(i, 8, false);
    }
  }
  for (let i = size - 8; i < size; i += 1) setFunctionModule(8, i, false);
  for (let i = size - 7; i < size; i += 1) setFunctionModule(i, 8, false);
  setFunctionModule(8, size - 8, true);

  const dataCodewords = encodeQrDataCodewords(text, spec.dataCodewords);
  const allCodewords = interleaveQrCodewords(dataCodewords, spec);
  const dataBits: number[] = [];
  allCodewords.forEach((codeword) => writeCodewordBits(dataBits, codeword));

  const mask = 0;
  let bitIndex = 0;
  let upward = true;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right -= 1;
    for (let vertical = 0; vertical < size; vertical += 1) {
      const y = upward ? size - 1 - vertical : vertical;
      for (let j = 0; j < 2; j += 1) {
        const x = right - j;
        if (isFunction[y]![x]) continue;
        let dark = bitIndex < dataBits.length ? (dataBits[bitIndex] || 0) !== 0 : false;
        if ((x + y) % 2 === 0) dark = !dark;
        modules[y]![x] = dark;
        bitIndex += 1;
      }
    }
    upward = !upward;
  }

  const formatBits = getQrFormatBits(mask);
  const formatBit = (i: number) => ((formatBits >>> i) & 1) !== 0;
  for (let i = 0; i <= 5; i += 1) setFunctionModule(8, i, formatBit(i));
  setFunctionModule(8, 7, formatBit(6));
  setFunctionModule(8, 8, formatBit(7));
  setFunctionModule(7, 8, formatBit(8));
  for (let i = 9; i < 15; i += 1) setFunctionModule(14 - i, 8, formatBit(i));
  for (let i = 0; i < 8; i += 1) setFunctionModule(size - 1 - i, 8, formatBit(i));
  for (let i = 8; i < 15; i += 1) setFunctionModule(8, size - 15 + i, formatBit(i));

  const border = 4;
  const viewBoxSize = size + border * 2;
  const rects: string[] = [];
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      if (modules[y]![x]) rects.push(`<rect x="${x + border}" y="${y + border}" width="1" height="1"/>`);
    }
  }

  return [
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${viewBoxSize} ${viewBoxSize}" shape-rendering="crispEdges" role="img">`,
    `<rect width="100%" height="100%" fill="#fbfaf7"/>`,
    `<g fill="#151411">${rects.join("")}</g>`,
    `</svg>`,
  ].join("");
}

function buildPageQrCodeDataUrl(pageUrl: any, pageTitle: any = "") {
  const url = String(pageUrl || "").trim();
  if (!isReadablePageUrl(url)) {
    throw new Error("Only http, https, and file pages can be shared as QR codes");
  }

  const title = String(pageTitle || "Page QR Code").trim() || "Page QR Code";
  const svg = buildQrSvg(url);
  const html = `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>${escapeHtml(title)} · QR Code</title>
  <style>
    :root { color-scheme: light dark; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif; }
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #ebe7df; color: #151411; }
    main { width: min(420px, calc(100vw - 48px)); display: grid; gap: 18px; text-align: center; }
    .qr { padding: 18px; background: #fbfaf7; border-radius: 24px; box-shadow: 0 18px 70px rgba(21,20,17,.18); }
    svg { width: 100%; height: auto; display: block; }
    h1 { margin: 0; font-size: 18px; line-height: 1.25; font-weight: 650; }
    p { margin: 0; color: #5e594f; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
    button { justify-self: center; border: 0; border-radius: 999px; padding: 10px 14px; background: #151411; color: #fbfaf7; font: inherit; cursor: pointer; }
    button:active { transform: translateY(1px); }
  </style>
</head>
<body>
  <main>
    <section class="qr">${svg}</section>
    <h1>${escapeHtml(title)}</h1>
    <p id="page-url">${escapeHtml(url)}</p>
    <button type="button" onclick="navigator.clipboard && navigator.clipboard.writeText(${JSON.stringify(url)})">Copy page link</button>
  </main>
</body>
</html>`;
  return `data:text/html;charset=utf-8,${encodeURIComponent(html)}`;
}


module.exports = {
  buildPageQrCodeDataUrl,
  buildPageSourceUrl,
  isReadablePageUrl,
};
