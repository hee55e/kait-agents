'use strict';
// Direct Node/Vite host. No npm shell, tree kill, external process discovery or restart.
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
async function main() {
  const [portText, backendText, directory, token] = process.argv.slice(2);
  if (!/^\d+$/.test(portText) || !/^\d+$/.test(backendText) || !/^[a-f0-9]{32}$/.test(token)) throw new Error('Invalid typed Studio launch');
  const root = path.resolve(__dirname, '../../../..');
  const studio = path.join(root, 'kait_studio');
  // Vite root does not set process cwd. Tailwind's config/content discovery and
  // loadEnv in vite.config.js must match the canonical `npm run dev` entrypoint.
  process.chdir(studio);
  const started = performance.now();
  const stage = (name, event) => console.log(JSON.stringify({ native_stage: name, event, elapsed_ms: Math.round(performance.now() - started) }));
  stage('studio_host', 'begin');
  const { createServer } = await import(pathToFileURL(path.join(studio, 'node_modules/vite/dist/node/index.js')).href);
  process.env.VITE_BACKEND_URL = `http://127.0.0.1:${backendText}`;
  const server = await createServer({ root: studio, configFile: path.join(studio, 'vite.config.js'), server: { host: '127.0.0.1', port: Number(portText), strictPort: true, open: false } });
  await server.listen();
  stage('studio_listen', 'verified');
  const request = path.join(directory, `studio-stop-${token}`);
  let stopping = false;
  const timer = setInterval(async () => {
    if (stopping) return;
    try {
      if (fs.lstatSync(request).isSymbolicLink() || fs.readFileSync(request, 'utf8') !== token) return;
      stopping = true;
      clearInterval(timer);
      await server.close();
      fs.unlinkSync(request);
      // Vite config/plugin watchers can retain handles after close. All host-owned
      // servers have awaited close; terminate this exact cooperative host only.
      process.exit(0);
    } catch (error) { if (error.code !== 'ENOENT') console.error(error.message); }
  }, 300);
  // Compatibility marker means HTTP listener, not full compiled-asset readiness.
  console.log(`Studio ready ${server.resolvedUrls.local[0]}`);
}
main().catch(error => { console.error(error.stack); process.exitCode = 1; });
