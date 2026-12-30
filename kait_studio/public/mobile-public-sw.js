const DECOMMISSIONED_CACHE_PREFIX = 'kait-mini-shell-';

function buildCanonicalMiniUrl(rawUrl) {
  const current = new URL(rawUrl);
  const target = new URL('/', current.origin);
  current.searchParams.forEach((value, key) => {
    if (key !== 'mode') {
      target.searchParams.append(key, value);
    }
  });
  target.searchParams.set('mode', 'mini');
  target.hash = current.hash;
  return target.toString();
}

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const cacheKeys = await caches.keys();
    await Promise.all(
      cacheKeys
        .filter((key) => key.startsWith(DECOMMISSIONED_CACHE_PREFIX))
        .map((key) => caches.delete(key))
    );
    await self.clients.claim();
    await self.registration.unregister().catch(() => undefined);
  })());
});

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (request.mode !== 'navigate') return;
  if (!url.pathname.endsWith('/mobile-public.html')) return;

  event.respondWith(Response.redirect(buildCanonicalMiniUrl(url.toString()), 302));
});
