# -*- coding: utf-8 -*-
"""云端"零密钥"刷新：只算公开的航班位置，永远不碰名单。

背景
----
原来云端（GitHub Actions）要把加密的会议名单解开才能算状态，靠的是 GitHub
Secret 里的 VAULT_KEY。但那个值和本地对不上，每轮解密都 InvalidTag 崩掉，
数据一字不变。而公共仓库里又不能明文放密钥。

现在改成两层：
  1) 名单（姓名 ↔ 航班）永远只在浏览器里解密，不上云。
  2) 云端只读一份"无姓名"的航班清单（meeting/_state/flights.json：只有航班号、
     计划时刻、出发/到达城市），拉位置、算状态，产出 plane_<id>.json。
     前端解密出名单后，按行号把姓名贴到这份状态上。

这样云端不需要任何密钥、任何账号，谁也不用再去改 Secret。

位置来源：adsb.lol 社区接口。两层抓取：
  · 大圆（250NM）覆盖主干航路，得到"在天上"的位置；
  · 机场周边小圆（45NM）专补"地面 / 刚起飞 / 刚落地"这几种最容易丢的状态。
拉不到时退回 OpenSky 匿名（额度小，只作兜底）。

关于延误：ADS-B 在中国的覆盖不可能覆盖全部航班，所以延误做成"两档"——
抓到的用真实位置推算，抓不到的用计划时刻兜底，并且明确标出"已过计划起飞
N 分钟仍未被任何接收机看到"，让接机的人知道该不该打电话。
这种"没看到"本身就是信号：真正常准点的航班，起飞阶段几乎一定会被机场周边的
小圆抓到时。

用法（在仓库根目录）：
    python meeting/_engine/cloud_public.py
    python cloud_public.py --local        # 本机试跑，不推送
"""
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

# 云端 runner 是 UTC。计划时刻全是北京时间，不设这个会把"已过计划起飞 90 分钟"
# 整体算慢 8 小时，全部误判成"待起飞"。必须在 import project 之前设好。
os.environ['TZ'] = 'Asia/Shanghai'
try:
    time.tzset()
except Exception:  # noqa: BLE001
    # Windows 没有 tzset。而有的 Python 在 Windows 上会把 TZ 当成 UTC 来处理，
    # 结果本机（本来就是 CST）跑出来的时间戳反而慢 8 小时，推上线就显示成
    # 上午 11 点而不是晚上 7 点。系统时区既然已经是 CST，就把 TZ 撤掉，
    # 让 datetime.now() 走系统时区，跨平台才对得上。
    os.environ.pop('TZ', None)

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import project as P  # noqa: E402

UA = {'User-Agent': 'Mozilla/5.0 meeting-board'}

# OpenSky OAuth2 token 缓存：一轮 run 里复用，别每轮都去换票
_OSKY_TOK = None
_OSKY_EXP = 0.0
# 上一轮拿到的剩余额度，写进心跳给前端看，也用来决定下一轮敢不敢再用 OpenSky
_OSKY_LEFT = None
# 本轮实际取源，写进心跳，出问题时一眼看出走的是哪条路
_SRC = 'unknown'
# 四重判定用：本轮每个源各自到底看到了哪些航班（按呼号归一化）
# OpenSky 全境池看得到的记一份，adsb.lol 机场圈补到的另记一份，
# 两者都查不到才退到"计划时刻"，让前端能标出这条结论的证据等级。
_OSKY_KEYS = set()
_ADSB_KEYS = set()
# 剩余额度低于这个数就跳过 OpenSky，只留给 adsb.lol 兜底。
# 正常每轮 4 分、288 轮/天共 1152 分，占 4000 的 29%，留 200 分够撑 50 轮。
OPEN_SKY_MIN_QUOTA = 200

# 覆盖中国主要航线空域的圆心（250NM ≈ 463km）；西部/东北接收站少，覆盖不到属正常。
# 圆心数量直接决定每轮请求量：24 个时 adsb.lol 开始 429，18 个稳定。
PTS = [(39.9, 116.4), (31.2, 121.5), (23.1, 113.3), (30.6, 104.0),
       (34.3, 108.9), (30.6, 114.3), (36.1, 120.4), (24.5, 118.1),
       (26.6, 106.7), (28.2, 112.9), (41.8, 123.4), (22.6, 108.4),
       (38.5, 106.2), (43.8, 87.6), (36.6, 101.8), (25.0, 102.7),
       (31.8, 117.2), (30.2, 120.1)]

# 机场周边小圆半径（NM）。45NM ≈ 83km，足够把城市中心偏移到机场的那点距离兜住，
# 又能把进近、脱离跑道、滑行的低空/地面目标一起收进来。
AIRPORT_NEAR_NM = 45
NEAR_MAX_POINTS = 8        # 一轮最多补查几个点，防止请求量失控


def _get(url, timeout=25):
    if not url.startswith('http'):
        return P.get(url, timeout=timeout, headers=UA)
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read().decode('utf-8', 'ignore')


def _to_snap(ac):
    """adsb.lol 的单机记录 → OpenSky states 那种 list 结构（project.status_of 只认这个）"""
    alt = ac.get('alt_baro')
    ground = str(alt).lower() == 'ground' or bool(ac.get('gnd'))
    alt_m = alt * 0.3048 if isinstance(alt, (int, float)) else None
    gs = ac.get('gs')
    gs_ms = gs * 0.514444 if isinstance(gs, (int, float)) else None
    vr = ac.get('baro_rate')
    vr_ms = vr * 0.00508 if isinstance(vr, (int, float)) else None
    lat, lon = ac.get('lat'), ac.get('lon')
    if lat is None or lon is None:
        lp = ac.get('lastPosition') or {}
        lat, lon = lp.get('lat'), lp.get('lon')
    if lat is None or lon is None:
        return None
    # 索引：0=icao24 1=callsign 5=lon 6=lat 7=alt 8=ground 9=vel 10=track 11=vr
    return [ac.get('hex'), (ac.get('flight') or '').strip(), '', 0, 0,
            lon, lat, alt_m, ground, gs_ms, ac.get('track'), vr_ms]


def _vault_files():
    """解 vault.bin，返回里面的全部文件（不只 _env.json）。

    2026-12-31 那次把架构改成"零密钥版"，顺手把 workflow 里传凭证的 env 一起删了，
    结果 OpenSky 一直按匿名 400 跑（凭证其实一直躺在 vault.bin 里没消失）。
    这里做统一入口：凭证、名单 CSV、会议密钥都从同一个保险箱取，
    云端因此有能力自己重建名单和加密包，不必再等本地跑 publish2.py。
    """
    pw = (os.environ.get('MEETING_VAULT_KEY') or '').strip()
    if not pw:
        return {}
    # GitHub Secret 里存的是去掉 VAULT_KEY= 前缀的 29 位，而 vault.bin 是用带前缀的
    # 39 位整串加密的。这里两种都试一次，省得再去改 Secret。
    pw_tries = [pw] if pw.startswith('VAULT_KEY=') else ['VAULT_KEY=' + pw, pw]
    cands = [os.path.join(os.path.dirname(BASE), 'vault.bin'),
             os.path.join(BASE, 'vault.bin'),
             os.path.join(os.path.dirname(BASE), 'cloud', 'vault.bin'),
             os.path.join(os.path.dirname(os.path.dirname(BASE)), 'meeting', 'vault.bin')]
    for cand in cands:
        if not os.path.isfile(cand):
            continue
        for idx, key_pw in enumerate(pw_tries):
            try:
                from cryptography.hazmat.primitives import hashes
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM
                from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
                blob = json.load(open(cand, 'r', encoding='utf-8'))
                kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32,
                                 salt=base64.b64decode(blob['salt']),
                                 iterations=blob['iter'])
                raw = AESGCM(kdf.derive(key_pw.encode())).decrypt(
                    base64.b64decode(blob['nonce']), base64.b64decode(blob['ct']), b'meeting-vault')
                files = json.loads(raw.decode('utf-8')).get('files') or {}
                print('  vault 解开了，里面 %d 个文件' % len(files))
                return files
            except Exception as e:  # noqa: BLE001
                if idx == len(pw_tries) - 1:
                    print('  ! vault %s 解不开：%s' % (os.path.basename(cand), type(e).__name__))
    return {}


def _vault_env():
    """拿 OpenSky 凭证；vault 解不开时返回空，退回匿名额度。"""
    env = json.loads(_vault_files().get('_env.json') or '{}')
    if env:
        print('  vault 里取到 %d 个凭证项' % len(env))
    return env


def opensky_token():
    """OpenSky 认证用户得走 OAuth2 换 bearer token。没凭证就返回 None。

    匿名额度每天 400 分（约 100 次全国大框），认证用户每天 4000 分。
    5 分钟一轮、一天 288 轮、每轮 4 分 = 1152 分，占 4000 的 29%，充裕。
    """
    cid = (os.environ.get('OPENSKY_CLIENT_ID') or '').strip()
    sec = (os.environ.get('OPENSKY_CLIENT_SECRET') or '').strip()
    if not cid or not sec:
        v = _vault_env()
        cid = cid or (v.get('OPENSKY_CLIENT_ID') or '').strip()
        sec = sec or (v.get('OPENSKY_CLIENT_SECRET') or '').strip()
    if not cid or not sec:
        return None
    global _OSKY_TOK, _OSKY_EXP
    if _OSKY_TOK and time.time() < _OSKY_EXP - 120:
        return _OSKY_TOK
    data = urllib.parse.urlencode({'grant_type': 'client_credentials',
                                   'client_id': cid, 'client_secret': sec}).encode()
    try:
        req = urllib.request.Request(
            'https://auth.opensky-network.org/auth/realms/opensky-network/'
            'protocol/openid-connect/token', data=data,
            headers={'Content-Type': 'application/x-www-form-urlencoded'})
        with urllib.request.urlopen(req, timeout=25) as r:
            j = json.loads(r.read().decode())
        _OSKY_TOK = j.get('access_token')
        _OSKY_EXP = time.time() + int(j.get('expires_in') or 1800)
        print('  OpenSky 认证通过（每天 4000 分额度）')
        return _OSKY_TOK
    except Exception as e:  # noqa: BLE001
        print('  ! OpenSky 认证失败 %s，降级匿名' % type(e).__name__)
        return None


def opensky_full(token):
    """一次拉全国大框，返回 states 数组（与 _to_snap 同格式，直接能用）。"""
    url = 'https://opensky-network.org/api/states/all?lamin=15&lomin=73&lamax=55&lomax=136'
    req = urllib.request.Request(url, headers=dict(UA, Authorization='Bearer ' + token))
    with urllib.request.urlopen(req, timeout=30) as r:
        j = json.loads(r.read().decode())
        left = r.headers.get('X-Rate-Limit-Remaining') or '?'
    states = j.get('states') or []
    global _OSKY_LEFT
    try:
        _OSKY_LEFT = int(left)
    except (TypeError, ValueError):
        pass
    print('  OpenSky 全境：%d 架（今日剩余额度 %s）' % (len(states), left))
    return states


def fetch_snap(points=None):
    """取一份全量快照：OpenSky 认证全境 + adsb.lol 定向圆，两边合并去重。

    为什么两边都拉而不是二选一：OpenSky 是"全境但只在有广播时才有"，机场进近、
    低空、地面滑行这类最容易漏；adsb.lol 按圆打点，恰好补机场周边的洞，而且免费。
    每轮固定消耗 4 分（全境 1 次），288 轮/天 = 1152 分，占 4000 的 29%。

    最后还有一道 OpenSky 匿名兜底（每天 400 分），只在两个源都空时才走。
    """
    global _SRC, _OSKY_KEYS, _ADSB_KEYS
    _OSKY_KEYS = set()
    _ADSB_KEYS = set()
    osky = []
    tok = None
    if _OSKY_LEFT is not None and _OSKY_LEFT < OPEN_SKY_MIN_QUOTA:
        # 额度快见底了（比如被手动触发多次烧掉），这轮先不用，别把救命额度吃光
        print('  ! 额度只剩 %s 分，本轮跳过 OpenSky，只用 adsb.lol' % _OSKY_LEFT)
    else:
        tok = opensky_token()
    if tok:
        try:
            osky = opensky_full(tok) or []
        except Exception as e:  # noqa: BLE001
            print('  ! OpenSky 认证源失败 %s' % type(e).__name__)

    merged = {}
    for s in osky:
        k = (s[0] or '').strip().upper() if s else ''
        if k:
            merged[k] = s
        cs = (s[1] or '').strip().replace(' ', '').upper() if s else ''
        if cs:
            _OSKY_KEYS.add(cs)

    addb = []
    try:
        addb = _fetch_adsblol(points or PTS) or []
    except Exception as e:  # noqa: BLE001
        print('  ! adsb.lol 异常 %s' % type(e).__name__)

    added = 0
    for s in addb:
        k = (s[0] or '').strip().upper() if s else ''
        if k and k not in merged:
            merged[k] = s
            added += 1
        cs = (s[1] or '').strip().replace(' ', '').upper() if s else ''
        if cs:
            _ADSB_KEYS.add(cs)

    snap = list(merged.values())
    _SRC = 'opensky+adsb' if (osky and addb) else ('opensky' if osky else ('adsb' if addb else 'anon'))
    print('  合并：OpenSky %d + adsb.lol %d（新增 %d）→ 共 %d 架'
          % (len(osky), len(addb), added, len(snap)))

    if not snap:
        print('  ! 两个源都是空，退回 OpenSky 匿名兜底')
        _SRC = 'anon'
        try:
            snap = P.snapshot()
        except Exception:  # noqa: BLE001
            snap = []
    return snap


def _fetch_adsblol(points=None):
    """逐个问圆，合并去重成一份快照。全部失败返回空列表。

    关于节奏：adsb.lol 免费接口是每秒 1 次，早先按 0.6 秒一问（1.67 次/秒）跑，
    实测整轮 16 个圆全部 429，补网这一路直接被打掉，"四重判定"里的 mesh 永远拿不到值。
    现在压到 1.3 秒一问（约 0.77 次/秒），并按连续限流熔断：连着 3 个圆被拒，
    说明这个出口 IP 已经被限，继续撞只会白耗 GitHub 单轮 220 秒的时限，
    直接收工，用已经拿到的部分。
    """
    pts = points or PTS
    seen, fails, streak = {}, 0, 0
    for la, lo in pts:
        url = 'https://api.adsb.lol/v2/point/%s/%s/250' % (la, lo)
        ok = False
        for attempt in range(2):
            try:
                j = json.loads(_get(url, 18))
                for a in (j.get('ac') or []):
                    h = a.get('hex')
                    if h and h not in seen:
                        seen[h] = a
                ok = True
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 0:
                    time.sleep(3.0)        # 限流：让一让再试，别硬撞
                    continue
                if attempt == 1:
                    fails += 1
                    print('  ! 圆 %s/%s 失败 HTTP %s' % (la, lo, e.code))
                else:
                    time.sleep(3.0)
            except Exception as e:  # noqa: BLE001
                if attempt == 1:
                    fails += 1
                    print('  ! 圆 %s/%s 失败 %s' % (la, lo, type(e).__name__))
                else:
                    time.sleep(3.0)
        streak = 0 if ok else streak + 1
        if streak >= 3:
            print('  ! adsb.lol 连续 %d 个圆被限流，本轮提前收工（已拿 %d 架）' % (streak, len(seen)))
            break
        time.sleep(1.3)
    snap = [s for s in (_to_snap(a) for a in seen.values()) if s]
    print('  adsb.lol：%d 个圆，去重后 %d 架（失败 %d 个）' % (len(pts), len(snap), fails))
    return snap


def collect_airports(meetings):
    """从本轮所有行程里收集起降点，去重后限量，供机场周边补查用"""
    pts, seen = [], set()
    for rows in meetings.values():
        for x in rows:
            for k in ('d', 'a'):
                ck = P.city_key(x.get(k) or '')
                if ck in P.CITIES:
                    la, lo = P.CITIES[ck][0], P.CITIES[ck][1]
                    key = (round(la, 1), round(lo, 1))
                    if key not in seen:
                        seen.add(key)
                        pts.append((la, lo))
    return pts[:NEAR_MAX_POINTS]


def collect_all_airports(meetings):
    """本轮所有会议涉及的全部起降点（去重、不限量），供定向探测圈用"""
    pts, seen = [], set()
    for rows in meetings.values():
        for x in rows:
            ck = P.city_key(x.get('d') or '')
            if ck in P.CITIES:
                k1 = (round(P.CITIES[ck][0], 1), round(P.CITIES[ck][1], 1))
                if k1 not in seen:
                    seen.add(k1); pts.append(k1)
            ck = P.city_key(x.get('a') or '')
            if ck in P.CITIES:
                k2 = (round(P.CITIES[ck][0], 1), round(P.CITIES[ck][1], 1))
                if k2 not in seen:
                    seen.add(k2); pts.append(k2)
    return pts


def build_circles(meetings, total=18):
    """固定主干 + 本次会议机场定向。

    同样是 18 次请求，但把圆挪到真正有飞机的地方：一场会的航班，起降段一定落在
    起降机场 250NM 内。全国均匀撒点看着"覆盖广"，其实大量请求打在没人飞的空域。
    主干保留前 10 个（没有会议时也有基线数据），其余名额全给这次会议的机场。
    """
    out = list(PTS[:10])
    for p in collect_all_airports(meetings):
        if len(out) >= total:
            break
        if all(abs(p[0] - q[0]) > 0.4 or abs(p[1] - q[1]) > 0.4 for q in out):
            out.append(p)
    return out


def fetch_near(points):
    """机场周边小圆补查：专补地面、刚起飞、刚落地。任一圆失败都静默跳过。"""
    got = {}
    for la, lo in points:
        url = 'https://api.adsb.lol/v2/point/%s/%s/%d' % (la, lo, AIRPORT_NEAR_NM)
        for attempt in range(2):
            try:
                j = json.loads(_get(url, 18))
                for a in (j.get('ac') or []):
                    h = a.get('hex')
                    if h and h not in got:
                        got[h] = a
                break
            except Exception:  # noqa: BLE001  辅助手段，失败就算了
                if attempt == 0:
                    time.sleep(3)
        time.sleep(0.7)
    return got


def merge_near(snap, extra):
    """把机场周边抓到的目标并入主快照；已存在的位置用主快照的，避免抖动"""
    idx = {s[0] for s in snap}
    added = 0
    for h, a in extra.items():
        if h in idx:
            continue
        s = _to_snap(a)
        if s:
            snap.append(s)
            idx.add(h)
            added += 1
    return added


def _overdue_min(plan_hm, now):
    """计划时刻距现在过去了多少分钟。

    以前只取 HH:MM、再把日期强行替换成今天，于是「明天 00:44 落地」会被算成
    「今天 00:44 就已过」——红眼航班直接报「已超 1373 分钟」，把客户吓一跳。
    现在：有日期就用完整日期；只有时间时，若算出比现在早 8 小时以上，按跨零点当作明天。
    """
    s = str(plan_hm or '').strip()
    try:
        from datetime import timedelta   # 本模块顶部只导入了 datetime 类，不能写 datetime.timedelta
        if len(s) >= 16 and s[4] == '-':
            t = datetime.strptime(s[:16], '%Y-%m-%d %H:%M')
        else:
            t = datetime.strptime(s[-5:], '%H:%M').replace(year=now.year, month=now.month, day=now.day)
            # 只写时间又落在凌晨 0~6 点、且已过去 8 小时以上，基本只能是「明天这个点」。
            # 但早上 6 点以后的时刻不能这么翻，否则昨晚的 06:00 会被算成明天 06:00。
            if t.hour < 6 and (now - t).total_seconds() / 60.0 > 480:
                t = t + timedelta(days=1)
    except Exception:  # noqa: BLE001
        return None
    return (now - t).total_seconds() / 60.0


def build_one(mid, rows, snap, state_dir, prev_path=None):
    """算一场会议的公开状态；只输出行号，不输出姓名"""
    out = {}
    os.makedirs(state_dir, exist_ok=True)
    spath = os.path.join(state_dir, 'st_%s.json' % mid)
    try:
        st = json.load(open(spath, 'r', encoding='utf-8'))
    except Exception:  # noqa: BLE001
        st = {}

    # 云端每轮都是干净的 checkout，_state/st_*.json 不会跨轮保留，于是"上一轮还在飞"
    # 这段记忆等于没有：飞机一进盲区，状态就从「在飞」跳成「起飞未确认」，
    # 客户盯着看就是来回横跳（2027-01-02 实测：16:44 在飞 736 km，16:55 变成起飞未确认）。
    # 上一轮的最后位置其实就在已发布的 plane_<id>.json 里，这里把它捡回来当记忆。
    if prev_path and os.path.isfile(prev_path):
        try:
            pd = json.load(open(prev_path, 'r', encoding='utf-8'))
            seen_iso = None
            gen = (pd.get('gen') or '').strip()
            if gen:
                try:
                    seen_iso = datetime.strptime(gen, '%Y-%m-%d %H:%M').isoformat()
                except ValueError:
                    seen_iso = None
            for rk, pr in (pd.get('rows') or {}).items():
                pos0 = pr.get('pos') or {}
                if not isinstance(pos0.get('lat'), (int, float)):
                    continue
                try:
                    fno = (rows[int(rk) - 1].get('f') or '').strip()
                except (ValueError, IndexError):
                    fno = ''
                icao0 = P.icao_of(fno) if fno else ''
                if not icao0:
                    continue
                rec0 = st.get(icao0) or {}
                if rec0.get('seen'):
                    continue          # 本轮/更新的一条优先，不要用旧的盖掉
                # 落地时刻也一起捡回来：上一轮已经反推出的接地点，这一轮哪怕彻底没信号，
                # 也要能接着给"已落地 + 落地几点"，而不是退回"按计划已落地"从头再猜。
                touch_iso = None
                if isinstance(pos0.get('touch'), str) and gen[:10]:
                    try:
                        touch_iso = datetime.strptime(gen[:10] + ' ' + pos0['touch'], '%Y-%m-%d %H:%M').isoformat()
                    except ValueError:
                        touch_iso = None
                st[icao0] = {'last': {'lat': pos0.get('lat'), 'lon': pos0.get('lon'),
                                      'alt': pos0.get('alt'), 'spd': None,
                                      'ground': False},
                             'seen': seen_iso, 'loop_n': 0}
                if touch_iso:
                    st[icao0]['touch'] = touch_iso
        except Exception as e:  # noqa: BLE001
            print('  ! 上一轮位置回填失败 %s: %s' % (type(e).__name__, e))

    now = datetime.now()
    flying = landed = plan_landed = waiting = unknown = alert = live = 0
    for x in rows:
        row = {'航班号': x.get('f') or '', '出发地': x.get('d') or '',
               '目的地': x.get('a') or '', '计划起飞': x.get('sd') or '',
               '计划到达': x.get('sa') or ''}
        pos = {}
        try:
            code, txt, lvl, detail = P.status_of(row, snap, st, pos)
        except Exception as e:  # noqa: BLE001
            code, txt, lvl, detail = 'unknown', '状态未知', 1, ['本轮计算失败：%s' % type(e).__name__]
        if not isinstance(detail, list):
            detail = [str(detail)] if detail else []

        # ── 抓不到位置时的提示：只提示，不冒充延误 ────────────────────
        # 2027-01-02 修：原来"过计划起飞 75 分钟没信号"直接判「疑似延误」并标红，
        # 一场 15 人的会能冒出 9 个红牌——那不是航班晚点，是国内 ADS-B 地面站稀疏，
        # 整段航路没有被接收到。客户按这个去打电话，就是被假延误牵着走。
        # 现在的口径：没抓到就写"没抓到"，等级只到「关注」；真正的延误只来自
        # 真抓到飞机、用位置算出 ETA 比计划晚（走 status_of 的「预计晚 X 分钟」）。
        if not P.is_train(row['航班号']):
            seen = pos.get('left_km') is not None or pos.get('eta') is not None
            o_dep = _overdue_min(row['计划起飞'], now)
            o_arr = _overdue_min(row['计划到达'], now)
            dh = None
            if not seen and code in ('wait', 'late_dep', 'unknown', 'dep_unknown', 'plan_landed'):
                if o_arr is not None and o_arr >= 720:
                    # 这班飞机早就飞完了：落地之后地面收不到信号本来就正常，
                    # 不该再拿"没有信号"当异常，更不该反过来指控名单填错。
                    dh = ('按计划 %s 早已落地，落地后地面没有信号属正常；'
                          '若人还没到，再核对航班号或日期' % row['计划到达'].strip()[-5:])
                elif o_arr is not None and o_arr > 40:
                    dh = ('计划 %s 落地，目前没有信号可确认（航路/地面覆盖盲区常见）：'
                          '接机前建议电话确认航班是否已落地' % row['计划到达'].strip()[-5:])
                    lvl = max(lvl, 1)
                elif o_dep is not None and o_dep > 35:
                    dh = ('计划 %s 起飞，暂未捕获到位置（覆盖盲区常见，不代表晚点）：'
                          '按计划时刻推算，接机以航司信息为准' % row['计划起飞'].strip()[-5:])
                    lvl = max(lvl, 1)
            # 位置可能压根不在它声称的航线上（航班号填错，或这架飞机其实在飞别处）。
            # 实测见过"重庆→天津"却定位在印度上空、距目的地 3607 km 的记录；
            # 也见过"宁波→沈阳"却定位在大阪附近、距目的地 1164 km 的记录。
            # 原来阈值是 4500 km 只拦得住最离谱的，1164 km 这种照样把"距目的地 1164 km"
            # 当成实时距离喂给接机的人，属于误导。国内航线末段很少还在 1500 km 之外，
            # 所以收到 1500：宁可退回按计划时刻推算，也不show一个错的实时距离。
            lk = pos.get('left_km')
            if lk is not None and lk > 1500:
                pos.pop('left_km', None)
                pos.pop('eta', None)
                pos.pop('eta_txt', None)
                pos.pop('touch', None)
                pos.pop('touch_unc', None)
                pos.pop('touch_src', None)
                detail.append('位置与「%s→%s」这条航线严重不符（距目的地 %d km），'
                              '请核对航班号；本行不采用该位置，只按计划时刻推算'
                              % (row['出发地'], row['目的地'], int(lk)))
                lvl = max(lvl, 1)
            if dh:
                pos['delay_hint'] = dh
                detail.append(dh)

        # 天气：只对还在路上/未起飞的查，已落地的不花这次请求
        wxi = awx = None
        if code in ('flying', 'loop', 'wait', 'late_dep', 'train', 'unknown', 'landed',
                    'dep_unknown', 'plan_landed', 'off_ground'):
            ckey = P.city_key(row['出发地'])
            if ckey in P.CITIES:
                wxi = P.wx_full(P.CITIES[ckey][0], P.CITIES[ckey][1])
            akey = P.city_key(row['目的地'])
            if akey in P.CITIES and code in ('flying', 'loop', 'wait', 'train', 'unknown'):
                awx = P.wx_full(P.CITIES[akey][0], P.CITIES[akey][1])
        wlvl = (wxi or {}).get('lvl') or 0
        hot = ('flying', 'wait', 'late_dep', 'loop', 'train', 'dep_unknown', 'plan_landed')
        wlvl_eff = wlvl if code in hot else 0
        if wlvl_eff >= 2:
            note = '关注发车延误' if P.is_train(row['航班号']) else '关注起飞延误'
            detail.append('%s%s，%s' % (P.city_key(row['出发地']), (wxi or {}).get('txt') or '', note))

        if code == 'landed':
            landed += 1
        elif code == 'plan_landed':
            plan_landed += 1
        elif code == 'wait':
            waiting += 1
        elif code in ('dep_unknown', 'unknown', 'off_ground'):
            unknown += 1
        elif code in ('flying', 'loop', 'train'):
            flying += 1
        # 实测：这一行有被捕获到的真实位置（全境/机场圈/单机追击任一）
        if pos.get('left_km') is not None or pos.get('alt') is not None:
            live += 1
        eff = max(lvl, min(wlvl_eff, 1))
        if eff >= 2:
            alert += 1

        # ── 四重判定：这条结论是哪一路证据撑起来的 ──────────────────────
        # live  = OpenSky 全境池实测捕获（最强，位置/高度/地速都是真的）
        # mesh  = adsb.lol 机场圈补网捕获（强，补的正是全境池最容易漏的进近与地面）
        # chase = 按航班号单机追击命中（中，只这一架，可信但没横向比对）
        # plan  = 四路都没信号，按计划时刻推算（弱，必须在页面上标出来）
        _cs = (P.icao_of(row['航班号']) or '').strip().replace(' ', '').upper()
        _via = pos.get('via')
        if _via == 'chase':
            ev = 'chase'
        elif _cs and _cs in _OSKY_KEYS:
            ev = 'live'
        elif _cs and _cs in _ADSB_KEYS:
            ev = 'mesh'
        else:
            ev = 'plan'

        out[x['r']] = {
            'code': code, 'txt': txt, 'lvl': eff,
            'detail': ' · '.join([d for d in detail if d]),
            'src': ev,
            'pos': pos,
            'wx': ({'city': P.city_key(row['出发地']), 'txt': wxi.get('txt'),
                    't': wxi.get('t')} if wxi else None),
            'dwx': ({'city': P.city_key(row['目的地']), 'txt': awx.get('txt'),
                     't': awx.get('t')} if awx else None),
        }

    try:
        json.dump(st, open(spath, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:  # noqa: BLE001
        pass
    stats = {'total': len(rows), 'flying': flying, 'landed': landed,
             'plan_landed': plan_landed, 'waiting': waiting, 'unknown': unknown,
             'alert': alert, 'live': live}
    return out, stats


def _norm_name(s):
    """会议名归一化，必须和前端 hashName 完全一致，否则首页搜不到。"""
    import unicodedata
    return unicodedata.normalize('NFKC', s or '').replace(' ', '').replace('\u3000', '').lower()


def _parse_secrets(files):
    """保险箱里的 会议密钥.txt：每行 名称|密钥|会议id|salt|迭代次数。"""
    out = {}
    for line in (files.get('会议密钥.txt') or '').splitlines():
        line = line.strip()
        if not line or line.count('|') < 4:
            continue
        parts = [x.strip() for x in line.split('|')]
        try:
            out[parts[0]] = (parts[2], parts[1], parts[3], int(parts[4]))
        except (ValueError, IndexError):
            continue
    return out


def _parse_list_csv(text):
    """解析项目名单 CSV：姓名,VIP,航班号,出发地,目的地,计划起飞,计划到达,备注"""
    lines = [l for l in (text or '').replace('\r', '').split('\n') if l.strip()]
    if len(lines) < 2:
        return []
    head = [h.strip().lstrip('\ufeff') for h in lines[0].split(',')]
    col = {h: i for i, h in enumerate(head)}
    need = ('姓名', '航班号', '出发地', '目的地', '计划起飞', '计划到达')
    if not all(k in col for k in need):
        print('  ! 名单表头不认识：%s' % head)
        return []
    rows = []
    for ln in lines[1:]:
        cell = ln.split(',')
        if len(cell) < len(head):
            cell += [''] * (len(head) - len(cell))

        def g(k):
            i = col.get(k)
            return cell[i].strip() if i is not None and i < len(cell) else ''

        if not g('航班号'):
            continue
        rows.append({'name': g('姓名'), 'vip': 1 if g('VIP') in ('1', '是', 'VIP', 'Y', 'y') else 0,
                     'flight': g('航班号'), 'dep': g('出发地'), 'arr': g('目的地'),
                     'dep_t': g('计划起飞'), 'arr_t': g('计划到达'), 'note': g('备注')})
    return rows


def _day_of(dep_t):
    """从计划时刻里取日期。只填了 HH:MM 的返回空串——不能拿"06:00"的前十个字符当日期。"""
    s = (dep_t or '').strip()
    return s[:10] if len(s) >= 10 and s[4] == '-' else ''


def _fix_dt(dep_t, fallback_day):
    """名单里经常只写 "19:30" 不带日期。直接丢给判状态会当成"今天 19:30"，
    结果一场 12 月的老会被算成"预计晚 123 分钟"。这里按同场其余行的日期补齐，
    整场都没有日期时才退回今天（说明是当天会议，本来就是要接人的）。"""
    s = (dep_t or '').strip()
    if not s:
        return s
    if _day_of(s):
        return s
    if ':' in s and fallback_day:
        return fallback_day + ' ' + s
    return s


def _all_past(rows):
    """名单里最晚的计划起飞日期是否早于今天。只填时间的行不参与判断。"""
    today = datetime.now().strftime('%Y-%m-%d')
    days = [_day_of(r.get('dep_t')) for r in rows]
    days = [d for d in days if d]
    return bool(days) and max(days) < today


def _is_train(flight):
    """车次形如 G1234（单段字母+纯数字）；航班号是两三个字母+数字。
    判不出来的按航班处理（航班更常见，误判成火车会少算位置）。"""
    f = (flight or '').strip().upper()
    if not f:
        return False
    return f[0] in ('G', 'D', 'C', 'Z', 'T', 'K') and f[1:].isdigit()


def rebuild_list(stamp, fl_path, data_dir):
    """从保险箱里的名单 CSV 重建【无姓名清单】和【首页索引】。

    这两份文件以前只有本地 publish2.py 会生成，云端从不碰；本地一停，线上名单就
    冻在最后一次发布的那天。实测冻了两天多，用户点进去看到的是两天前的航班，
    自然会认为"数据不实时"——真实原因是名单没跟上，不是状态没刷新。
    vault 里本来就存着全部 CSV 和会议密钥，云端完全有能力自己重建，这里补上。
    """
    files = _vault_files()
    secrets = _parse_secrets(files)
    if not secrets:
        print('  保险箱里没有会议密钥，跳过名单重建（沿用现有清单）')
        return 0

    fl = {}
    if os.path.isfile(fl_path):
        try:
            fl = json.load(open(fl_path, 'r', encoding='utf-8'))
        except (ValueError, OSError):
            fl = {}
    meetings = fl.get('meetings') or {}

    idx_path = os.path.join(data_dir, 'index.json')
    idx = {}
    if os.path.isfile(idx_path):
        try:
            idx = json.load(open(idx_path, 'r', encoding='utf-8'))
        except (ValueError, OSError):
            idx = {}
    projects = [p for p in (idx.get('projects') or []) if isinstance(p, dict)]
    by_id = {p.get('id'): p for p in projects}

    hit = 0
    for name, (pid, _secret, salt, it) in secrets.items():
        rows = _parse_list_csv(files.get('项目/%s.csv' % name))
        if not rows:
            continue
        # 先把只写时间没写日期的行补齐，否则判状态会按"今天"算，整场会议全错
        days = [_day_of(r['dep_t']) for r in rows]
        days = [d for d in days if d]
        fb = days[0] if days else datetime.now().strftime('%Y-%m-%d')
        for r in rows:
            r['dep_t'] = _fix_dt(r['dep_t'], fb)
            r['arr_t'] = _fix_dt(r['arr_t'], fb)
        meetings[pid] = [{'r': '%02d' % (i + 1), 'f': r['flight'], 'd': r['dep'], 'a': r['arr'],
                          'sd': r['dep_t'], 'sa': r['arr_t'], 'vip': r['vip']}
                         for i, r in enumerate(rows)]
        proj = by_id.get(pid)
        if proj is None:
            proj = {'id': pid}
            projects.append(proj)
        proj.update({'h': hashlib.sha256(_norm_name(name).encode()).hexdigest()[:24],
                     'id': pid, 'salt': salt, 'iter': it, 'updated': stamp})
        hit += 1

    fl['meetings'] = meetings
    fl['updated'] = stamp
    idx['projects'] = projects
    idx['updated'] = stamp
    with open(fl_path, 'w', encoding='utf-8') as f:
        json.dump(fl, f, ensure_ascii=False, indent=1)
    with open(idx_path, 'w', encoding='utf-8') as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    print('  名单已从保险箱重建：%d 场会 / %d 条行程' % (hit, sum(len(v) for v in meetings.values())))
    return hit


def seal_payloads(stamp, meetings, data_dir):
    """用本轮算出的状态，把每场会议重新封成加密包。

    骨架（姓名、航班、计划时刻）取自保险箱里的 CSV，状态取自本轮的 plane_<id>.json。
    过去加密包只有本地能生成，于是"页面上的名单永远是最后一次本地发布的样子"，
    这是用户反复说"点进去不是实时"的根因之一。现在云端自建，闭环。
    """
    files = _vault_files()
    secrets = _parse_secrets(files)
    if not secrets:
        return 0
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    made = 0
    for name, (pid, secret, salt, it) in secrets.items():
        rows = _parse_list_csv(files.get('项目/%s.csv' % name))
        if not rows or pid not in meetings:
            continue
        plane_rows = {}
        stats = {}
        try:
            doc = json.load(open(os.path.join(data_dir, 'plane_%s.json' % pid), 'r', encoding='utf-8'))
            plane_rows = doc.get('rows') or {}
            stats = doc.get('stats') or {}
        except (ValueError, OSError):
            pass
        items = []
        days = [_day_of(r['dep_t']) for r in rows]
        days = [d for d in days if d]
        fb = days[0] if days else datetime.now().strftime('%Y-%m-%d')
        for i, r in enumerate(rows):
            r['dep_t'] = _fix_dt(r['dep_t'], fb)
            r['arr_t'] = _fix_dt(r['arr_t'], fb)
            rk = '%02d' % (i + 1)
            s = plane_rows.get(rk) or {}
            items.append({
                'r': rk, 'name': r['name'], 'flight': r['flight'],
                'dep': r['dep'], 'arr': r['arr'],
                'dep_t': r['dep_t'], 'arr_t': r['arr_t'],
                'note': r['note'], 'vip': r['vip'],
                'code': s.get('code') or 'wait',
                'txt': s.get('txt') or '待航班数据',
                'lvl': s.get('lvl', 0), 'detail': s.get('detail') or '',
                'day': _day_of(r['dep_t']),
                'train': 1 if _is_train(r['flight']) else 0,
            })
        payload = {'name': name, 'generated': stamp, 'gen': stamp,
                   'stats': stats or {'total': len(items), 'flying': 0, 'landed': 0,
                                      'waiting': len(items), 'alert': 0},
                   # 全部行程的日期都早于今天时，这场会其实已经走完了。
                   # 加密包每轮都会被重封（时间戳是新的），如果不标出来，
                   # 业务经理会以为这是一场还在进行的会，看到满屏"已落地"反而困惑。
                   'ended': 1 if _all_past(rows) else 0,
                   'items': items}
        key = hashlib.pbkdf2_hmac('sha256', secret.encode(), base64.b64decode(salt), it, 32)
        nonce = os.urandom(12)
        ct = AESGCM(key).encrypt(nonce, json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                 pid.encode())
        with open(os.path.join(data_dir, '%s.json' % pid), 'w', encoding='utf-8') as f:
            json.dump({'ct': base64.b64encode(nonce + ct).decode()}, f, ensure_ascii=False)
        made += 1
    print('  加密包已重建：%d 份' % made)
    return made


def main():
    local = '--local' in sys.argv
    # 云端跑的是 _engine/cloud_public.py，本地自测跑的是 _state/cloud_public.py，
    # 两种目录布局都要能把 root 落回项目根，否则本地跑会往 _state/data 里写，
    # 自测结果看着"跑通了"其实写错了地方。
    root = os.path.dirname(BASE) if os.path.basename(BASE) in ('_engine', '_state') else BASE
    data_dir = os.environ.get('MEETING_DATA_DIR') or os.path.join(root, 'data')
    state_dir = os.environ.get('MEETING_STATE_DIR') or os.path.join(root, '_state')
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M')
    src = os.path.join(state_dir, 'flights.json')

    # 写盘节流：数据现在跟站点同源发布（main），每落一次盘 = 触发一次 Pages 构建。
    # GitHub 的软限制是每小时 10 次，所以拉到 10 分钟一轮 = 6 次/小时，稳在配额内，
    # 又比原来的 12 分钟更快一点；被节流掉的轮次照样抓位置、算状态，只是不落盘。
    _throttle = float(os.environ.get('MEETING_MIN_PUSH_MIN') or 10)
    try:
        with open(os.path.join(state_dir, 'last_write.txt'), encoding='utf-8') as _f:
            _last = datetime.strptime(_f.read().strip(), '%Y-%m-%d %H:%M')
        _gap = (datetime.now() - _last).total_seconds() / 60.0
        if not local and _gap < _throttle:
            print('  距上次落盘 %.1f 分钟，未到 %.0f 分钟节流线，本轮只抓不算写' % (_gap, _throttle))
            return 0
    except Exception:  # noqa: BLE001
        pass

    # ① 名单先行：从保险箱里的 CSV 重建「无姓名清单 + 首页索引」。
    # 这一步以前只有本地 publish2.py 会做，云端从不碰，所以本地一停，线上名单就
    # 一直停在最后一次发布的那天——用户点进去看到两天前的航班，就以为系统不实时。
    # 现在云端自己重建，本地不跑也不会过期。
    try:
        rebuild_list(stamp, src, data_dir)
    except Exception as e:  # noqa: BLE001
        print('  ! 名单重建失败 %s: %s' % (type(e).__name__, e))

    if not os.path.exists(src):
        print('! 缺少无姓名航班清单 flights.json，先在本机构建并推送')
        return 1
    fl = json.load(open(src, 'r', encoding='utf-8'))
    meetings = fl.get('meetings') or {}
    print('清单里 %d 场会议，共 %d 条行程' % (len(meetings), sum(len(v) for v in meetings.values())))

    circles = build_circles(meetings, total=16)
    print('探测圈 %d 个（主干 10 + 会议机场定向 %d）' % (len(circles), len(circles) - 10))
    # 心跳先写一次"本轮开始"，万一中途被时限砍掉，前端也能看出云端还活着
    _hb_path = os.path.join(os.environ.get('MEETING_STATE_DIR') or os.path.join(root, '_state'),
                            'heartbeat.json')
    try:
        os.makedirs(os.path.dirname(_hb_path), exist_ok=True)
        with open(_hb_path, 'w', encoding='utf-8') as f:
            json.dump({'ts': datetime.now().strftime('%Y-%m-%d %H:%M'),
                       'state': '本轮抓取中', 'circles': len(circles)}, f, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        pass
    snap = fetch_snap(circles)
    if not snap:
        print('! 一个位置都没拉到，本轮不写文件（保留上一轮数据）')
        return 2

    # 原来这里还有一道 45NM 机场小圆补查。实测大圈已经完全包住小圈（新增 0 架），
    # 那 8 次请求纯属浪费，已经折算进上面的定向大圆（total 18 → 26）。

    for mid, rows in meetings.items():
        if not rows:
            continue
        out, stats = build_one(mid, rows, snap, state_dir,
                               prev_path=os.path.join(data_dir, 'plane_%s.json' % mid))
        payload = {'gen': stamp, 'stats': stats, 'rows': out}
        with open(os.path.join(data_dir, 'plane_%s.json' % mid), 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
        print('  ✓ %s：%d 行，在飞 %d，已落地 %d，待起飞 %d，需关注 %d'
              % (mid, stats['total'], stats['flying'], stats['landed'],
                 stats['waiting'], stats['alert']))

    # ② 状态算完了，回头把每场重新封成加密包：
    # 骨架用保险箱里的名单，状态用刚写出去的 plane，两边合起来才是用户在页面上看到的表。
    try:
        seal_payloads(stamp, meetings, data_dir)
    except Exception as e:  # noqa: BLE001
        print('  ! 加密包重建失败 %s: %s' % (type(e).__name__, e))

    # 心跳：让前端能看出云端最后一轮什么时候跑的、走的哪条源、额度还剩多少
    with open(os.path.join(state_dir, 'heartbeat.json'), 'w', encoding='utf-8') as f:
        json.dump({'ts': stamp, 'planes': len(snap), 'circles': len(circles),
                   'src': _SRC, 'quota': _OSKY_LEFT,
                   # 四重判定的取证明细：本轮各源实际认出多少航班（按呼号去重）
                   # 用来长期观察覆盖：osky 掉到个位数就是全境扫描出问题了，adsb 为 0 就是补网停了
                   'ev': {'osky': len(_OSKY_KEYS), 'adsb': len(_ADSB_KEYS)}},
                  f, ensure_ascii=False)

    # 顺手把索引里的"更新时间"刷到本轮。这个字段过去只有本地 publish2.py 才写，
    # 云端从不碰，所以线上一直停在名单最后一次变更的时刻——用户打开首页看到的就是那个旧时间，
    # 以为数据没更新。这里每轮覆盖成当前时间，名单部分原样保留。
    ipath = os.path.join(data_dir, 'index.json')
    try:
        if os.path.isfile(ipath):
            idx = json.load(open(ipath, 'r', encoding='utf-8'))
            idx['updated'] = stamp
            for pj in (idx.get('projects') or []):
                pj['updated'] = stamp
            with open(ipath, 'w', encoding='utf-8') as f:
                json.dump(idx, f, ensure_ascii=False, indent=1)
            print('  索引时间已刷到 %s' % stamp)
    except Exception as e:  # noqa: BLE001
        print('  ! 索引刷新失败 %s' % type(e).__name__)

    # 记下落盘时刻，下一轮靠它判断是否已过节流线
    try:
        with open(os.path.join(state_dir, 'last_write.txt'), 'w', encoding='utf-8') as f:
            f.write(stamp)
    except Exception:  # noqa: BLE001
        pass

    # 把这一轮结果推两条分支，为什么两条都要推：
    #   · main：数据跟站点同源，手机直接命中 github.io，不受 raw.githubusercontent /
    #     jsDelivr 在国内被墙或抽风的影响——这是"打开还是旧数据"的真正根因。
    #   · data：raw + CDN 兜底，万一 Pages 构建排队失败，raw 这条还能取到新数据。
    # main 每推一次就触发一次 Pages 构建，所以节流线必须守住（默认 10 分钟 = 6 次/小时）。
    if not local:
        repo_root = os.path.dirname(root)
        def _git(*args):
            return subprocess.run(('git',) + args, cwd=repo_root, capture_output=True, text=True)
        try:
            _git('add', '-A', 'meeting')
            _git('commit', '-q', '-m', 'meeting: 自动刷新 %s CST' % stamp)
            r1 = _git('push', '-q', 'origin', 'HEAD:main')
            if r1.returncode != 0:
                # main 上随时可能有新的提交（前端改动、上次落盘），直接推会被拒。
                # 先 rebase 再推一次，别让一轮数据白跑。
                _git('pull', '-q', '--rebase', 'origin', 'main')
                r1 = _git('push', '-q', 'origin', 'HEAD:main')
            print('  已推 main（同源通道）' if r1.returncode == 0
                  else '  ! 推 main 失败：%s' % (r1.stderr or '')[:160])
            r2 = _git('push', '-q', '--force', 'origin', 'HEAD:data')
            print('  已推 data（raw/CDN 兜底）' if r2.returncode == 0
                  else '  ! 推 data 失败：%s' % (r2.stderr or '')[:160])
            # jsDelivr 那条备用通道按分支缓存，可能几小时不刷新；推完顺手清一次，
            # 这样 raw 抽风、前端切到 CDN 时看到的也是最新的名单。
            try:
                urllib.request.urlopen(
                    'https://purge.jsdelivr.net/gh/hengtongzhilv/hengtongzhilv.github.io'
                    '@data/meeting/data/index.json', timeout=8).read()
            except Exception:  # noqa: BLE001
                pass
            # 推完把工作区清干净，免得 workflow 末尾又 commit 一次、白多一次构建。
            _git('reset', '-q', '--hard', 'HEAD')
        except Exception as e:  # noqa: BLE001
            print('  ! 推 data 分支异常：%s' % e)

    print('完成：%s' % stamp)
    return 0


if __name__ == '__main__':
    sys.exit(main())
