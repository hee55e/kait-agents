/**
 * Generate properly sized icons for Electron app
 *
 * Usage: npm run generate-icons
 */

const sharp = require('sharp');
const path = require('path');
const fs = require('fs');

const ASSETS_DIR = path.join(__dirname, '..', '..', 'assets');
const REPO_ROOT = path.join(__dirname, '..', '..', '..');
const BRAND_MARK_DIR = path.join(REPO_ROOT, 'KAIT DOCS', 'brand', 'kait-mark');
const BRAND_ICON_SVG = path.join(BRAND_MARK_DIR, 'favicon', 'favicon.svg');
const SOURCE_ICON_CANDIDATES = [
  // Canonical KAIT brand app tile. Keep ignored desktop assets reproducible from the brand SSOT.
  BRAND_ICON_SVG,
  path.join(BRAND_MARK_DIR, 'app', 'kait-mark-1024.png'),
  path.join(BRAND_MARK_DIR, 'app', 'kait-mark-512.png'),
  // Local fallbacks only if brand assets are unavailable.
  path.join(ASSETS_DIR, 'icon.svg'),
  path.join(ASSETS_DIR, 'icon.png'),
];

// Icon sizes to generate
const SIZES = {
  // Base icon snapshot
  'icon.png': 512,

  // Tray icons (small)
  'tray-16.png': 16,
  'tray-16@2x.png': 32,
  'tray-22.png': 22,
  'tray-22@2x.png': 44,
  'tray-24.png': 24,
  'tray-24@2x.png': 48,
  'tray.png': 32,  // Default tray size

  // App icons
  'icon-16.png': 16,
  'icon-32.png': 32,
  'icon-48.png': 48,
  'icon-64.png': 64,
  'icon-128.png': 128,
  'icon-256.png': 256,
  'icon-512.png': 512,
};

function resolveSourceIcon() {
  const candidate = SOURCE_ICON_CANDIDATES.find((targetPath) => fs.existsSync(targetPath));
  if (!candidate) {
    throw new Error(`No source icon found. Expected one of: ${SOURCE_ICON_CANDIDATES.join(', ')}`);
  }
  return candidate;
}

async function generateIcons() {
  const sourceIcon = resolveSourceIcon();
  console.log('Generating icons from:', sourceIcon);

  // Ensure assets directory exists
  if (!fs.existsSync(ASSETS_DIR)) {
    fs.mkdirSync(ASSETS_DIR, { recursive: true });
  }

  // Keep the runtime/packaged SVG icon in sync with the canonical brand mark.
  if (fs.existsSync(BRAND_ICON_SVG)) {
    fs.copyFileSync(BRAND_ICON_SVG, path.join(ASSETS_DIR, 'icon.svg'));
    console.log('Synced icon.svg from:', BRAND_ICON_SVG);
  }

  // Read source image
  const sourceBuffer = fs.readFileSync(sourceIcon);
  const metadata = await sharp(sourceBuffer).metadata();
  console.log(`Source image: ${metadata.width}x${metadata.height}`);

  // Generate each size
  for (const [filename, size] of Object.entries(SIZES)) {
    const outputPath = path.join(ASSETS_DIR, filename);

    await sharp(sourceBuffer)
      .resize(size, size, {
        fit: 'contain',
        background: { r: 0, g: 0, b: 0, alpha: 0 }
      })
      .png()
      .toFile(outputPath);

    console.log(`  Created: ${filename} (${size}x${size})`);
  }

  // Windows Shell needs an ICO resource for Open With (PNG paths are not icon resources).
  const icoSizes = [16, 32, 48, 256];
  const frames = icoSizes.map(size => fs.readFileSync(path.join(ASSETS_DIR, `icon-${size}.png`)));
  const header = Buffer.alloc(6 + 16 * frames.length);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(frames.length, 4);
  let dataOffset = header.length;
  frames.forEach((frame: Buffer, index: number) => {
    const entry = 6 + index * 16;
    const size = icoSizes[index]!;
    header.writeUInt8(size === 256 ? 0 : size, entry);
    header.writeUInt8(size === 256 ? 0 : size, entry + 1);
    header.writeUInt16LE(1, entry + 4);
    header.writeUInt16LE(32, entry + 6);
    header.writeUInt32LE(frame.length, entry + 8);
    header.writeUInt32LE(dataOffset, entry + 12);
    dataOffset += frame.length;
  });
  fs.writeFileSync(path.join(ASSETS_DIR, 'icon.ico'), Buffer.concat([header, ...frames]));
  console.log('\nDone! Icons generated in:', ASSETS_DIR);
}

generateIcons().catch(err => {
  console.error('Error generating icons:', err);
  process.exit(1);
});
