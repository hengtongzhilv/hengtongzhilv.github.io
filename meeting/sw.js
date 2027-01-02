/* 会议行程看板 · 离线壳
   策略：网络优先，拿到就顺手存；断网回落上一次存下的内容。
   这样改版能立刻生效，不会出现"更新了却看不到"的经典问题。 */
const CACHE = 'ht-meeting-v10';
const SHELL = [
  '/meeting/',
  '/meeting/index.html',
  '/meeting/manifest.json',
  '/meeting/icons/icon-192.png',
  '/meeting/icons/icon-512.png',
  '/meeting/icons/apple-touch-icon-180.png'
];

self.addEventListener('install', e => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL).catch(() => {})));
});

self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)));
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  let url;
  try { url = new URL(req.url); } catch (err) { return; }
  if (url.origin !== location.origin) return;
  if (!url.pathname.startsWith('/meeting/')) return;
  // 行程数据必须每次走网络：一旦缓存就会把上一次的旧快照当成实时数据喂给用户
  if (url.pathname.startsWith('/meeting/data/')) return;

  e.respondWith((async () => {
    try {
      const r = await fetch(req, { cache: 'no-store' });
      if (r && r.ok) {
        const c = await caches.open(CACHE);
        c.put(req, r.clone()).catch(() => {});
      }
      return r;
    } catch (err) {
      const c = await caches.open(CACHE);
      const hit = await c.match(req, { ignoreSearch: true });
      if (hit) return hit;
      if (req.mode === 'navigate') {
        const home = (await c.match('/meeting/index.html')) || (await c.match('/meeting/'));
        if (home) return home;
      }
      throw err;
    }
  })());
});
