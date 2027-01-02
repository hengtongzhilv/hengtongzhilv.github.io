// 定时器（每 10 分钟踢一脚 GitHub 工作流）。
//
// 2027-01-02 排障记录（重要，别删）：
//   现象：手机上"打开还是 65 分钟前的旧数据"，页脚红字"数据可能滞后"，可 GitHub 上数据明明在更新。
//   原因：这个函数以前是"改 ping.json → 提交到 main → 触发 workflow"。而 main 每提交一次
//         就触发一次 GitHub Pages 构建，5 分钟一踢 = 12 次/小时，加上数据落盘，远超每小时
//         10 次的软上限 → 构建被丢弃 / 队列积压 → CDN 一直吐旧页面。
//   改法：改用 workflow_dispatch 直接叫工作流，不产生任何提交，也就不会触发 Pages 构建。
//         拿不到 Actions 权限时才退回老的提交 ping.json 方式（10 分钟一次，尽量少占配额）。
export default async () => {
  const token = process.env.GH_TOKEN;
  if (!token) {
    console.log('缺少 GH_TOKEN');
    return new Response('no token', { status: 500 });
  }
  const repo = 'hengtongzhilv/hengtongzhilv.github.io';
  const headers = {
    Authorization: `Bearer ${token}`,
    Accept: 'application/vnd.github+json',
    'Content-Type': 'application/json',
    'User-Agent': 'hengtong-netlify-cron',
  };

  // ① 首选：直接 dispatch，零提交、零 Pages 构建
  try {
    const r = await fetch(
      `https://api.github.com/repos/${repo}/actions/workflows/meeting-auto-refresh.yml/dispatches`,
      { method: 'POST', headers, body: JSON.stringify({ ref: 'main' }) });
    console.log('dispatch =>', r.status);
    if (r.status === 204) {
      return new Response(JSON.stringify({ mode: 'dispatch' }),
        { status: 200, headers: { 'content-type': 'application/json' } });
    }
  } catch (e) {
    console.log('dispatch 失败：', e.message);
  }

  // ② 兜底：老办法，提交 ping.json 让 on.push 点火
  const api = `https://api.github.com/repos/${repo}/contents/meeting/_state/ping.json`;
  let sha;
  try {
    const g = await fetch(`${api}?ref=main`, { headers });
    if (g.ok) sha = (await g.json()).sha;
  } catch (e) {
    console.log('读取 ping.json 失败：', e.message);
  }
  const content = Buffer.from(JSON.stringify({ t: Date.now() })).toString('base64');
  const body = { message: 'ping: 定时唤醒刷新', content, branch: 'main' };
  if (sha) body.sha = sha;
  const r = await fetch(api, { method: 'PUT', headers, body: JSON.stringify(body) });
  console.log('ping =>', r.status, (await r.text()).slice(0, 160));
  return new Response(JSON.stringify({ mode: 'commit', status: r.status }),
    { status: 200, headers: { 'content-type': 'application/json' } });
};

// 20 分钟一次：每一次都要么 dispatch 要么提交，提交就会触发 Pages 构建。
// 构建配额 10 次/小时是硬账：数据落盘 6 次/小时（10 分钟一轮），这里最多 3 次，
// 加起来 9 次，留一次余量给代码改动。
export const config = { schedule: '*/20 * * * *' };
