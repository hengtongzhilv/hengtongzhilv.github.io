/* 会议行程看板 · 空壳 Service Worker（2027-01-02 改）
   为什么改成"什么都不缓存"：老版本用缓存壳，导致客户端一直是旧页面（新版发了也看不到），
   这块看板的价值全在实时数据上，离线缓存没有意义，反而是"看到旧料"的根源。
   现在这个 SW 只保留 PWA 装到桌面所需的安装资格：安装即接管、清掉历史缓存、此后一律走网络。 */

self.addEventListener('install', () => { self.skipWaiting(); });

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    try {
      const keys = await caches.keys();
      await Promise.all(keys.map(k => caches.delete(k)));
    } catch (err) {}
    try { await self.clients.claim(); } catch (err) {}
  })());
});

self.addEventListener('fetch', (e) => {
  if (e.request.method !== 'GET') return;
  e.respondWith(
    fetch(e.request, { cache: 'no-store' }).catch(() => new Response(
      '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
      + '<body style="margin:0;font:15px/1.7 -apple-system,sans-serif;padding:44px 24px;color:#1e3a5f">'
      + '<b>当前没有网络</b><p style="color:#8b93a1;margin-top:10px">会议行程看板要联网才能看到实时航班，'
      + '请连上网络后重新打开。</p></body>',
      { status: 200, headers: { 'Content-Type': 'text/html; charset=utf-8' } }
    ))
  );
});
