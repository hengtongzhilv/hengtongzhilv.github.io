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

位置来源：adsb.lol 社区接口，按若干个 250NM 圆覆盖中国主要空域，无需 token。
拉不到时退回 OpenSky 匿名（额度小，只作兜底）。

用法（在仓库根目录）：
    python meeting/_engine/cloud_public.py
    python cloud_public.py --local        # 本机试跑，不推送
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

# 云端 runner 是 UTC。计划时刻全是北京时间，不设这个会把"已过计划起飞 90 分钟"
# 整体算慢 8 小时，全部误判成"待起飞"。必须在 import project 之前设好。
os.environ['TZ'] = 'Asia/Shanghai'
try:
    time.tzset()
except Exception:  # noqa: BLE001  Windows 没有 tzset，本机本来就是 CST
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import project as P  # noqa: E402

UA = {'User-Agent': 'Mozilla/5.0 meeting-board'}

# 覆盖中国主要航线空域的圆心（250NM ≈ 463km）；西部/东北接收站少，覆盖不到属正常
PTS = [(39.9, 116.4), (31.2, 121.5), (23.1, 113.3), (30.6, 104.0),
       (34.3, 108.9), (30.6, 114.3), (36.1, 120.4), (24.5, 118.1),
       (26.6, 106.7), (28.2, 112.9), (41.8, 123.4), (22.6, 108.4)]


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


def fetch_snap():
    """依次问若干个圆，合并去重成一份快照。全部失败返回空列表。"""
    seen, fails = {}, 0
    for la, lo in PTS:
        url = 'https://api.adsb.lol/v2/point/%s/%s/250' % (la, lo)
        for attempt in range(2):
            try:
                j = json.loads(_get(url, 22))
                for a in (j.get('ac') or []):
                    h = a.get('hex')
                    if h and h not in seen:
                        seen[h] = a
                break
            except urllib.error.HTTPError as e:
                if attempt == 1:
                    fails += 1
                    print('  ! 圆 %s/%s 失败 HTTP %s' % (la, lo, e.code))
                else:
                    time.sleep(5)
            except Exception as e:  # noqa: BLE001
                if attempt == 1:
                    fails += 1
                    print('  ! 圆 %s/%s 失败 %s' % (la, lo, type(e).__name__))
                else:
                    time.sleep(5)
        time.sleep(0.9)
    snap = [s for s in (_to_snap(a) for a in seen.values()) if s]
    print('  adsb.lol：%d 个圆，去重后 %d 架（失败 %d 个）' % (len(PTS), len(snap), fails))
    if snap:
        return snap
    # 全挂才退回 OpenSky 匿名（每天 400 额度，只够 100 次，当救命用）
    print('  ! adsb.lol 全失败，退回 OpenSky 匿名')
    try:
        return P.snapshot()
    except Exception:  # noqa: BLE001
        return []


def build_one(mid, rows, snap, state_dir):
    """算一场会议的公开状态；只输出行号，不输出姓名"""
    out = {}
    os.makedirs(state_dir, exist_ok=True)
    spath = os.path.join(state_dir, 'st_%s.json' % mid)
    try:
        st = json.load(open(spath, 'r', encoding='utf-8'))
    except Exception:  # noqa: BLE001
        st = {}

    flying = landed = waiting = alert = 0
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

        # 天气：只对还在路上/未起飞的查，已落地的不花这次请求
        wxi = awx = None
        if code in ('flying', 'loop', 'wait', 'late_dep', 'train', 'unknown', 'landed'):
            ckey = P.city_key(row['出发地'])
            if ckey in P.CITIES:
                wxi = P.wx_full(P.CITIES[ckey][0], P.CITIES[ckey][1])
            akey = P.city_key(row['目的地'])
            if akey in P.CITIES and code in ('flying', 'loop', 'wait', 'train', 'unknown'):
                awx = P.wx_full(P.CITIES[akey][0], P.CITIES[akey][1])
        wlvl = (wxi or {}).get('lvl') or 0
        hot = ('flying', 'wait', 'late_dep', 'loop', 'train')
        wlvl_eff = wlvl if code in hot else 0
        if wlvl_eff >= 2:
            note = '关注发车延误' if P.is_train(row['航班号']) else '关注起飞延误'
            detail.append('%s%s，%s' % (P.city_key(row['出发地']), (wxi or {}).get('txt') or '', note))

        if code == 'landed':
            landed += 1
        elif code == 'wait':
            waiting += 1
        elif code in ('flying', 'loop', 'train'):
            flying += 1
        eff = max(lvl, min(wlvl_eff, 1))
        if eff >= 2:
            alert += 1

        out[x['r']] = {
            'code': code, 'txt': txt, 'lvl': eff,
            'detail': ' · '.join([d for d in detail if d]),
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
             'waiting': waiting, 'alert': alert}
    return out, stats


def main():
    local = '--local' in sys.argv
    root = os.path.dirname(BASE) if os.path.basename(BASE) == '_engine' else BASE
    src = os.path.join(root, '_state', 'flights.json')
    if not os.path.exists(src):
        src = os.path.join(os.environ.get('MEETING_STATE_DIR') or os.path.join(root, '_state'),
                           'flights.json')
    if not os.path.exists(src):
        print('! 缺少无姓名航班清单 flights.json，先在本机构建并推送')
        return 1
    fl = json.load(open(src, 'r', encoding='utf-8'))
    meetings = fl.get('meetings') or {}
    print('清单里 %d 场会议，共 %d 条行程' % (len(meetings), sum(len(v) for v in meetings.values())))

    snap = fetch_snap()
    if not snap:
        print('! 一个位置都没拉到，本轮不写文件（保留上一轮数据）')
        return 2

    data_dir = os.environ.get('MEETING_DATA_DIR') or os.path.join(root, 'data')
    state_dir = os.environ.get('MEETING_STATE_DIR') or os.path.join(root, '_state')
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M')
    for mid, rows in meetings.items():
        if not rows:
            continue
        out, stats = build_one(mid, rows, snap, state_dir)
        payload = {'gen': stamp, 'stats': stats, 'rows': out}
        with open(os.path.join(data_dir, 'plane_%s.json' % mid), 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
        print('  ✓ %s：%d 行，在飞 %d，已落地 %d，待起飞 %d，需关注 %d'
              % (mid, stats['total'], stats['flying'], stats['landed'],
                 stats['waiting'], stats['alert']))
    # 心跳：让前端能看出云端最后一轮什么时候跑的
    with open(os.path.join(state_dir, 'heartbeat.json'), 'w', encoding='utf-8') as f:
        json.dump({'ts': stamp, 'planes': len(snap)}, f, ensure_ascii=False)
    print('完成：%s' % stamp)
    return 0


if __name__ == '__main__':
    sys.exit(main())
