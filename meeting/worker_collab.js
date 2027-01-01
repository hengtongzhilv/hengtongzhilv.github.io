/**
 * 会议看板的协作同步后端（Cloudflare Worker + KV）
 *
 * 为什么必须有这一层：
 *   业务经理不能注册账号，而免注册的公共存储（ntfy / kvdb / jsonblob / paste.rs）
 *   要么带 Origin 就 403，要么回 Access-Control-Allow-Origin 为空，浏览器根本写不进去。
 *   所以需要一个能自己定 CORS 的极薄后端，免费额度足够一场会用。
 *
 * 安全模型：
 *   - 频道名 = 会议 id + 密钥 的哈希，猜不到，等于密码
 *   - 存的内容是前端用会议密钥 AES-GCM 加密后的密文，后端看的是乱码
 *   - 后端不存姓名、不存航班、不存任何明文，只当搬运工
 *
 * 部署（一次，约 3 分钟）：
 *   1. dash.cloudflare.com 注册 → Workers & Pages → Create → Worker
 *   2. 把本文件内容整体粘进去，Deploy
 *   3. 设置 → 绑定 → KV Namespace，变量名必须叫 KV，新建一个命名空间
 *   4. 拿到 https://<你的子域>.workers.dev，粘到看板首页的"协作地址"里
 */
export default {
  async fetch(req, env) {
    const cors = {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Methods': 'GET,POST,OPTIONS',
      'Access-Control-Allow-Headers': 'Content-Type',
      'Access-Control-Max-Age': '86400',
    };
    if (req.method === 'OPTIONS') return new Response(null, { headers: cors });

    const url = new URL(req.url);
    const topic = url.pathname.replace(/^\/+/, '');
    // 频道名只允许小写十六进制，长度卡死，避免被当成通用存储乱用
    if (!/^[a-f0-9]{12,40}$/.test(topic)) {
      return new Response('bad topic', { status: 400, headers: cors });
    }

    const key = 'collab:' + topic;

    if (req.method === 'GET') {
      const raw = await env.KV.get(key);
      return new Response(raw || '{"v":0}', {
        headers: { ...cors, 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
      });
    }

    if (req.method === 'POST') {
      const body = await req.text();
      if (body.length > 60000) {
        return new Response('too big', { status: 413, headers: cors });
      }
      let inc;
      try {
        inc = JSON.parse(body);
      } catch (e) {
        return new Response('bad json', { status: 400, headers: cors });
      }

      const curRaw = await env.KV.get(key);
      const cur = curRaw ? JSON.parse(curRaw) : { v: 0 };

      // 乐观锁：前端带上自己看到的版本号，对不上说明别人先写了，
      // 让它拉一次再合并重发，避免两个人同时标互相覆盖
      if (inc.base != null && inc.base !== cur.v) {
        return new Response(JSON.stringify({ conflict: true, v: cur.v }), {
          status: 409,
          headers: { ...cors, 'Content-Type': 'application/json' },
        });
      }

      const next = { v: (cur.v || 0) + 1, d: inc.d };
      const put = JSON.stringify(next);
      if (put.length > 90000) {
        return new Response('too big after merge', { status: 413, headers: cors });
      }
      await env.KV.put(key, put, { expirationTtl: 60 * 60 * 24 * 30 });
      return new Response(JSON.stringify({ v: next.v }), {
        headers: { ...cors, 'Content-Type': 'application/json' },
      });
    }

    return new Response('method not allowed', { status: 405, headers: cors });
  },
};
