# -*- coding: utf-8 -*-
"""会议行程看板：一个会议一个项目，把全团航班拉成一张客户能自己看的页面。

用法：
    python project.py                 # 处理 项目 文件夹下所有 csv
    python project.py 示例_年会        # 只处理某一个

输入：项目\\<项目名>.csv，表头（顺序随意，缺列就留空）：
    姓名,航班号,出发地,目的地,计划起飞,计划到达,备注
    - 计划起飞/到达：2027-01-05 08:30 或 01-05 08:30 都行
输出：项目\\<项目名>.html   可直接发客户，自带数据、单文件、手机能看

数据来源：
    - 位置/高度/地速：OpenSky（免费无 key，全球 ADS-B 志愿者网络）
    - 出发地天气：open-meteo（免费无 key）
    - 延误：不买数据源，用「按当前地速推算的落地时间」对比「计划到达」得出，误差约 10-20 分钟
"""
import csv
import glob
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.join(BASE, '项目')
STATE = os.path.join(BASE, 'data', 'project_state.json')
sys.path.insert(0, BASE)
from card import CITIES  # noqa: E402

# IATA 两字码 -> ICAO 三字码（国内主流航司，与 flight.py 一致）
IATA2ICAO = {
    'CA': 'CCA', 'MU': 'CES', 'CZ': 'CSN', 'HU': 'CHH', '3U': 'CSC', 'ZH': 'CSZ',
    'MF': 'CXA', 'SC': 'CDG', 'GS': 'GCR', '9C': 'CQH', 'HO': 'DKH', 'KN': 'CUA',
    'EU': 'UEA', 'GJ': 'CDC', 'TV': 'TBA', 'PN': 'CHB', '8L': 'LKE', 'KY': 'KNA',
    'QW': 'QDA', 'DR': 'DZH', 'GT': 'CGH', 'NS': 'HBH', 'FU': 'FZA', 'JR': 'JOY',
    'BK': 'OKA', 'AQ': 'AKJ', 'Q5': 'HXA', 'UQ': 'CUH', 'Y8': 'YZR', 'RY': 'CSH',
}

TARGET = None
UA = {'User-Agent': 'Mozilla/5.0'}


def get(url, timeout=25):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read().decode('utf-8', 'ignore')


def icao_of(code):
    c = (code or '').upper().replace('-', '').replace(' ', '')
    if not c:
        return ''
    if len(c) >= 4 and c[:3].isalpha() and c[3].isdigit():
        return c
    if len(c) >= 3 and c[:2].isalpha():
        return IATA2ICAO.get(c[:2], c[:2]) + c[2:]
    return c


def dist_km(a, b):
    from math import radians, sin, cos, asin, sqrt
    lat1, lon1, lat2, lon2 = map(radians, [a[0], a[1], b[0], b[1]])
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(h))


def parse_time(s, default_year=None):
    s = (s or '').strip()
    if not s:
        return None
    for f in ('%Y-%m-%d %H:%M', '%m-%d %H:%M', '%Y/%m/%d %H:%M', '%Y-%m-%d'):
        try:
            d = datetime.strptime(s, f)
            if d.year == 1900:
                d = d.replace(year=default_year or datetime.now().year)
            return d
        except ValueError:
            continue
    return None


_SNAP = None
_FALLBACK = {'n': 0, 'cap': 40}  # 单轮 adsb.lol 兜底查询次数上限

# OpenSky 从 2026-03 起只支持 OAuth2 client credentials（不再支持账号密码）。
# 不配 client_id/secret 就走匿名（额度小、按 IP 分桶）；配了就自动带上 Bearer。
OSKY_ID = (os.environ.get('OPENSKY_CLIENT_ID') or '').strip()
OSKY_SECRET = (os.environ.get('OPENSKY_CLIENT_SECRET') or '').strip()
OSKY_TOKEN_URL = ('https://auth.opensky-network.org/auth/realms/opensky-network'
                  '/protocol/openid-connect/token')
_OSKY = {'token': None, 'exp': 0.0}


def osky_token():
    """取/复用 OAuth2 access_token；没配凭证就返回 None。"""
    if not (OSKY_ID and OSKY_SECRET):
        return None
    now = time.time()
    if _OSKY['token'] and now < _OSKY['exp'] - 30:
        return _OSKY['token']
    body = urllib.parse.urlencode({
        'grant_type': 'client_credentials',
        'client_id': OSKY_ID,
        'client_secret': OSKY_SECRET,
    }).encode()
    hdr = {'Content-Type': 'application/x-www-form-urlencoded'}
    hdr.update(UA)
    req = urllib.request.Request(OSKY_TOKEN_URL, data=body, headers=hdr)
    with urllib.request.urlopen(req, timeout=20) as r:
        j = json.loads(r.read().decode('utf-8'))
    _OSKY['token'] = j['access_token']
    _OSKY['exp'] = now + float(j.get('expires_in') or 1800)
    return _OSKY['token']


def snapshot():
    """全量航班快照。同一进程内只拉一次——多会议共用，别把 OpenSky 额度打死。"""
    global _SNAP
    if _SNAP is not None:
        return _SNAP
    hdr = dict(UA)
    try:
        tok = osky_token()
        if tok:
            hdr['Authorization'] = 'Bearer ' + tok
    except Exception as e:  # noqa: BLE001
        print('  ! OpenSky 取 token 失败，本次走匿名：%s' % e)
    try:
        req = urllib.request.Request('https://opensky-network.org/api/states/all', headers=hdr)
        with urllib.request.urlopen(req, timeout=30) as r:
            rem = r.headers.get('X-Rate-Limit-Remaining')
            _SNAP = json.loads(r.read().decode('utf-8')).get('states') or []
            if rem is not None:
                print('  OpenSky 剩余额度：%s' % rem)
    except Exception as e:  # noqa: BLE001
        print('  ! OpenSky 拉取失败：%s' % e)
        _SNAP = []
    return _SNAP


def adsblol_callsign(icao):
    """单航班兜底：adsb.lol 社区免费接口（无需 token）。

    OpenSky 全量拉取失败、或全量里没匹配到某航班时用。- 每轮有次数上限，
    只对"已到计划起飞时间"的航班查，避免把免费接口打爆。
    """
    global _FALLBACK
    if _FALLBACK['n'] >= _FALLBACK['cap']:
        return None
    _FALLBACK['n'] += 1
    try:
        j = json.loads(get('https://api.adsb.lol/v2/callsign/%s' % icao, 12))
    except Exception:
        return None
    acs = j.get('ac') or []
    if not acs:
        return None
    a = acs[0]
    lp = a.get('lastPosition') or {}
    lat = a.get('lat') if a.get('lat') is not None else lp.get('lat')
    lon = a.get('lon') if a.get('lon') is not None else lp.get('lon')
    if lat is None or lon is None:
        return None
    alt = a.get('alt_baro')
    ground = str(alt).lower() == 'ground' or bool(a.get('gnd'))
    if isinstance(alt, (int, float)):
        alt = alt * 0.3048          # 英尺 -> 米（与 OpenSky 口径一致）
    elif isinstance(a.get('nav_altitude_mcp'), (int, float)):
        alt = a['nav_altitude_mcp'] * 0.3048   # 退一步用 MCP 设定高度（近似）
    else:
        alt = None
    gs = a.get('gs')
    gs = (gs * 0.514444) if isinstance(gs, (int, float)) else None   # 节 -> m/s
    vr = a.get('baro_rate')
    vr = (vr * 0.00508) if isinstance(vr, (int, float)) else None    # ft/min -> m/s
    hdg = a.get('track')
    if hdg is None:
        hdg = a.get('nav_heading')
    return {'lat': lat, 'lon': lon, 'alt': alt, 'ground': ground,
            'spd': gs, 'hdg': hdg, 'vr': vr}


def wx(lat, lon):
    """出发地当前/今日降水，返回 (文字, 级别)"""
    try:
        u = ('https://api.open-meteo.com/v1/forecast?latitude=%.3f&longitude=%.3f'
             '&current=temperature_2m,precipitation,weather_code&timezone=auto' % (lat, lon))
        d = json.loads(get(u, 15)).get('current') or {}
        code = d.get('weather_code')
        p = d.get('precipitation') or 0
        t = d.get('temperature_2m')
        snow = {71, 73, 75, 77, 85, 86}
        rain = {51, 53, 55, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
        txt = '晴' if code in (0, 1) else ('多云' if code in (2, 3) else '')
        if code in snow or (p > 0 and t is not None and t <= 0):
            return '降雪 %.1fmm' % p if p else '降雪', 3
        if code in rain or p > 0.2:
            if p >= 2:
                return '降雨 %.1fmm' % p, 3
            if p > 0:
                return '降雨 %.1fmm' % p, 2
            return '有雨', 2
        return txt or '阴', 0
    except Exception:
        return None, 0


def status_of(row, snap, state):
    """返回 (代码, 显示文本, 级别 0正常/1关注/2重要, 明细)"""
    flight = (row.get('航班号') or '').strip()
    dep_t = parse_time(row.get('计划起飞'))
    arr_t = parse_time(row.get('计划到达'), dep_t.year if dep_t else None)
    now = datetime.now()
    if not flight:
        return 'na', '未填航班', 1, []
    icao = icao_of(flight)
    hit = None
    for s in snap:
        if (s[1] or '').replace(' ', '') == icao:
            hit = s
            break

    cur = None
    if hit:
        cur = {'lat': hit[6], 'lon': hit[5], 'alt': hit[7], 'ground': bool(hit[8]),
               'spd': hit[9], 'hdg': hit[10], 'vr': hit[11]}
    # OpenSky 快照没匹配到（或整轮空）时，对"已临近/已过计划起飞"的航班做单航班兜底
    if cur is None and icao and dep_t and now > dep_t - timedelta(minutes=10):
        fb = adsblol_callsign(icao)
        if fb:
            cur = fb
    rec = state.get(icao) or {}
    prev = rec.get('last')
    loop_n = rec.get('loop_n', 0)
    seen = rec.get('seen')
    if cur:
        rec['seen'] = now.isoformat()
        rec['last'] = cur
    rec['loop_n'] = loop_n
    state[icao] = rec

    # 目的地坐标，用来算距离和 ETA
    dest = CITIES.get((row.get('目的地') or '').strip())
    dep = CITIES.get((row.get('出发地') or '').strip())

    if cur and cur['ground']:
        g_dest_km = None
        if dest and cur['lat']:
            g_dest_km = dist_km((cur['lat'], cur['lon']), (dest[0], dest[1]))
        if g_dest_km is None or g_dest_km < 30:
            return 'landed', '已落地', 0, ['已抵达目的地机场（地面滑行中）']
        return 'landed', '在地面（非目的地）', 1, [
            '已落地但距目的地 %.0f km，可能备降、经停或数据延迟，建议核实' % g_dest_km]
    if cur:
        left_km = None
        if dest and cur['lat']:
            left_km = dist_km((cur['lat'], cur['lon']), (dest[0], dest[1]))
        alt_raw = cur.get('alt')
        has_alt = isinstance(alt_raw, (int, float))
        alt = alt_raw if has_alt else 0
        spd_raw = cur.get('spd')
        has_spd = isinstance(spd_raw, (int, float))
        spd_kmh = (spd_raw or 0) * 3.6
        eta = None
        if left_km is not None and spd_kmh > 320:
            # 直飞推算：剩余距离 / 当前地速，再补 5 分钟覆盖进近减速与滑行
            eta = now + timedelta(hours=left_km / spd_kmh) + timedelta(minutes=5)
        detail = []
        if has_alt:
            detail.append('高度 %.0f m' % alt)
        if has_spd:
            detail.append('地速 %.0f km/h' % spd_kmh)
        if left_km is not None:
            detail.append('距目的地 %.0f km' % left_km)
        lvl, txt = 0, '在飞'
        # 低空/低速：起飞爬升或进近阶段，ETA 不准，不判延误（拿不到高度就不下这个判断）
        if (has_alt and alt < 2500) or (has_spd and spd_kmh < 320):
            txt = '进近落地中' if (left_km is not None and left_km < 80) else '起飞爬升中'
            if left_km is not None and left_km < 80:
                lvl = 0
        elif left_km is not None and left_km < 60:
            txt = '即将落地'
        elif arr_t and eta:
            delay = (eta - arr_t).total_seconds() / 60
            if delay > 45:
                lvl, txt = 2, '预计晚 %d 分钟' % delay
            elif delay > 20:
                lvl, txt = 1, '预计晚 %d 分钟' % delay
            elif delay < -30:
                txt = '预计提前 %d 分钟' % abs(delay)
        if eta and not (left_km is not None and (left_km < 90 or (has_alt and alt < 3000))):
            detail.append('参考落地 %s' % eta.strftime('%H:%M'))
        elif left_km is not None and left_km < 90:
            detail.append('已进入进近区域，落地时间以机场实际为准')
        if prev and prev.get('lat') and cur['lat']:
            spd_km = max(3.0, spd_kmh / 60 * 4)  # 按 4 分钟一轮估
            if (not has_alt or alt > 2000) and dist_km((prev['lat'], prev['lon']), (cur['lat'], cur['lon'])) < spd_km * 0.25:
                rec['loop_n'] = loop_n + 1
            else:
                rec['loop_n'] = 0
        if rec['loop_n'] >= 1 and (not has_alt or alt < 8000) and (left_km is None or left_km < 250):
            lvl, txt = 2, '疑似盘旋等待'
            detail.insert(0, '连续两轮位置未按航速前进，可能在等待降落指令')
        return ('loop' if txt == '空中盘旋' else 'flying'), txt, lvl, detail

    # 没捕获
    if seen:
        try:
            gap = (now - datetime.fromisoformat(seen)).total_seconds() / 60
        except Exception:
            gap = 999
        if gap < 45:
            # ADS-B 落地后会因地面遮蔽丢信号：最后位置低空且贴着目的地，直接判已落地
            if prev and prev.get('lat') and dest and (prev.get('alt') or 0) < 1500:
                d = dist_km((prev['lat'], prev['lon']), (dest[0], dest[1]))
                if d < 30:
                    return 'landed', '已落地', 0, [
                        '最后位置距目的地 %.0f km、高度 %.0f m 后失信号（落地遮蔽，属正常）'
                        % (d, prev.get('alt') or 0)]
            return 'unknown', ('刚失去信号' if gap < 3 else '暂时无信号'), 1, [('上一轮还在飞，可能正在降落' if gap < 3 else '上次捕获 %.0f 分钟前，可能已落地或在覆盖盲区' % gap)]
    if arr_t and now > arr_t + timedelta(minutes=30):
        return 'landed', '已落地（按时刻）', 0, ['已过计划到达 30 分钟以上']
    if dep_t and now > dep_t + timedelta(minutes=90):
        return 'late_dep', '长时间无信号', 2, ['已过计划起飞 90 分钟仍无位置，建议人工核实']
    if dep_t and now > dep_t + timedelta(minutes=20):
        return 'unknown', '已起飞 / 暂无信号', 1, ['已过计划起飞，暂未捕获位置（低空或覆盖盲区属正常）']
    if dep_t:
        return 'wait', '待起飞', 0, ['计划 %s 起飞' % dep_t.strftime('%m-%d %H:%M')]
    return 'unknown', '状态未知', 1, ['无时刻，无信号']


def build(csv_path):
    name = os.path.splitext(os.path.basename(csv_path))[0]
    with open(csv_path, 'r', encoding='utf-8-sig') as f:
        rows = [r for r in csv.DictReader(f) if any((v or '').strip() for v in r.values())]
    if not rows:
        print('  ! %s 是空的' % name)
        return
    print('  读取 %d 人，拉取航班快照…' % len(rows))
    snap = snapshot()
    print('  全球在飞 %d 架，匹配中…' % len(snap))

    st = {}
    if os.path.exists(STATE):
        try:
            st = json.load(open(STATE, 'r', encoding='utf-8'))
        except Exception:
            st = {}
    proj_state = st.setdefault(name, {})

    items = []
    for r in rows:
        code, txt, lvl, detail = status_of(r, snap, proj_state)
        dep_city = (r.get('出发地') or '').strip()
        w, wlvl = (None, 0)
        if dep_city in CITIES:
            w, wlvl = wx(CITIES[dep_city][0], CITIES[dep_city][1])
        if wlvl >= 2 and code in ('flying', 'wait', 'late_dep', 'loop'):
            detail.append('%s%s，关注起飞延误' % (dep_city, w))
        wlvl_eff = wlvl if code in ('flying', 'wait', 'late_dep', 'loop') else 0
        items.append({'name': (r.get('姓名') or '').strip(), 'flight': (r.get('航班号') or '').strip(),
                      'dep': dep_city, 'arr': (r.get('目的地') or '').strip(),
                      'dep_t': (r.get('计划起飞') or '').strip(),
                      'arr_t': (r.get('计划到达') or '').strip(),
                      'note': (r.get('备注') or '').strip(),
                      'txt': txt, 'lvl': max(lvl, wlvl_eff),
                      'detail': ' · '.join([d for d in detail if d]),
                      'wx': w, 'wxlvl': wlvl, 'code': code})
    json.dump(st, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False)
    items.sort(key=lambda x: (-x['lvl'], x['dep_t'] or '9'))
    write_html(name, items)


def write_html(name, items):
    n = len(items)
    flying = sum(1 for i in items if i['code'] == 'flying')
    landed = sum(1 for i in items if i['code'] == 'landed')
    alert = sum(1 for i in items if i['lvl'] >= 2)
    badge = {'flying': ('在飞', '#0369a1', '#e0f2fe'), 'loop': ('盘旋', '#b91c1c', '#fee2e2'),
             'landed': ('已落地', '#15803d', '#dcfce7'), 'late_dep': ('延误', '#b91c1c', '#fee2e2'),
             'wait': ('待起飞', '#475569', '#f1f5f9'), 'unknown': ('未知', '#92400e', '#fef3c7'),
             'na': ('未填', '#92400e', '#fef3c7')}
    cards = ''
    for i in items:
        t, fg, bg = badge.get(i['code'], ('—', '#333', '#eee'))
        warn = ' warn' if i['lvl'] >= 2 else ''
        cards += """
    <div class="row%(warn)s">
      <div class="l1"><span class="who"><b>%(name)s</b><span class="fl">%(flight)s</span></span>
      <span class="tag" style="color:%(fg)s;background:%(bg)s">%(txt)s</span></div>
      <div class="l2">%(dep)s → %(arr)s</div>
      <div class="l3">%(detail)s</div>
    </div>""" % {'warn': warn, 'name': i['name'] or '（未填姓名）', 'flight': i['flight'],
                 'dep': i['dep'], 'arr': i['arr'], 'fg': fg, 'bg': bg, 'txt': i['txt'],
                 'detail': i['detail']}
    html = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="300">
<title>%(name)s · 行程看板</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f6f7f9;color:#111;
font:15px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.hd{background:linear-gradient(135deg,#0f172a,#1e3a5f);color:#fff;padding:22px 20px 18px}
.hd h1{margin:0;font-size:19px;font-weight:600;letter-spacing:.5px}
.hd .sub{opacity:.65;font-size:12px;margin-top:4px}
.kpi{display:flex;background:#fff;border-bottom:1px solid #e8eaee}
.kpi div{flex:1;min-width:0;text-align:center;padding:12px 2px;border-right:1px solid #f0f1f4}
.kpi div:last-child{border:0}.kpi b{display:block;font-size:19px;font-weight:600}
.kpi span{font-size:11px;color:#8b93a1}.kpi .r b{color:#b91c1c}
.list{padding:10px 12px 30px;max-width:760px;margin:0 auto}
.row{background:#fff;border-radius:12px;padding:12px 14px;margin-bottom:9px;
box-shadow:0 1px 2px rgba(16,24,40,.05);overflow:hidden}
.row.warn{box-shadow:0 0 0 1.5px #fca5a5,0 2px 6px rgba(185,28,28,.12)}
.l1{display:flex;justify-content:space-between;align-items:center;gap:10px}
.who{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.who b{font-size:15px}.who .fl{font-size:11px;color:#94a3b8;margin-left:8px;letter-spacing:.5px}
.l2{color:#334155;font-size:13px;margin-top:3px}
.tag{flex:none;font-size:12px;padding:3px 9px;border-radius:999px;white-space:nowrap;font-weight:500}
.l3{color:#8b93a1;font-size:12px;border-top:1px dashed #f0f1f4;padding-top:7px;margin-top:8px;line-height:1.55;word-break:break-word}
.ft{text-align:center;color:#a8b0be;font-size:11px;padding:6px 0 24px}
</style></head><body>
<div class="hd"><h1>%(name)s · 行程看板</h1>
<div class="sub">实时航班追踪 · 每 5 分钟自动刷新 · 数据 OpenSky</div></div>
<div class="kpi"><div><b>%(n)d</b><span>总人数</span></div>
<div><b>%(flying)d</b><span>在飞</span></div><div><b>%(landed)d</b><span>已落地</span></div>
<div class="r"><b>%(alert)d</b><span>需关注</span></div></div>
<div class="list">%(cards)s</div>
<div class="ft">生成于 %(ts)s · 有疑问请直接联系您的差旅顾问</div>
</body></html>""" % {'name': name, 'n': n, 'flying': flying, 'landed': landed, 'alert': alert,
                     'cards': cards, 'ts': datetime.now().strftime('%Y-%m-%d %H:%M')}
    out = os.path.join(PROJ, name + '.html')
    with open(out, 'w', encoding='utf-8') as f:
        f.write(html)
    print('  已生成：%s（%d 人，在飞 %d，需关注 %d）' % (out, n, flying, alert))


def main():
    os.makedirs(PROJ, exist_ok=True)
    files = sorted(glob.glob(os.path.join(PROJ, '*.csv')))
    if len(sys.argv) > 1:
        key = sys.argv[1]
        files = [f for f in files if key in os.path.basename(f)]
    if not files:
        print('项目文件夹里没有 csv：%s' % PROJ)
        return
    for f in files:
        print('■ %s' % os.path.basename(f))
        build(f)


if __name__ == '__main__':
    main()

