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
import re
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

# card.py 的城市表偏国际航线，国内通航点缺口很大（三亚、合肥、成都…全没有），
# 而会议团恰恰全是国内航线。这里补一批主要通航城市，坐标取机场位置。
_CN_EXTRA = {
    '三亚': (18.25, 109.51), '海口': (19.93, 110.46), '合肥': (31.78, 117.30),
    '成都': (30.57, 104.07), '重庆': (29.72, 106.64), '西安': (34.34, 108.94),
    '杭州': (30.23, 120.42), '南京': (31.99, 118.79), '长沙': (28.19, 113.22),
    '郑州': (34.74, 113.66), '济南': (36.55, 117.12), '青岛': (36.27, 120.37),
    '沈阳': (41.64, 123.48), '大连': (38.97, 121.54), '哈尔滨': (45.62, 126.25),
    '长春': (43.99, 125.69), '石家庄': (38.28, 114.70), '太原': (37.75, 112.63),
    '呼和浩特': (40.85, 111.82), '兰州': (36.51, 103.62), '西宁': (36.53, 102.04),
    '银川': (38.32, 106.39), '乌鲁木齐': (43.91, 87.47), '拉萨': (29.30, 90.91),
    '昆明': (25.10, 102.79), '贵阳': (26.54, 106.80), '南宁': (22.61, 108.17),
    '福州': (25.93, 119.66), '厦门': (24.54, 118.13), '南昌': (28.86, 115.90),
    '宁波': (29.83, 121.46), '温州': (27.91, 120.85), '珠海': (22.01, 113.38),
    '汕头': (23.43, 116.76), '湛江': (21.22, 110.36), '桂林': (25.22, 110.30),
    '宜昌': (30.55, 111.48), '襄阳': (32.15, 112.03), '洛阳': (34.74, 112.39),
    '绵阳': (31.43, 104.74), '丽江': (26.68, 100.25), '大理': (25.65, 100.32),
    '西双版纳': (22.00, 100.80), '张家界': (29.10, 110.44), '黄山': (29.73, 118.26),
    '义乌': (29.34, 120.03), '舟山': (29.94, 122.21), '泉州': (24.99, 118.59),
    '赣州': (25.85, 114.78), '北海': (21.54, 109.29), '柳州': (24.21, 109.40),
    '烟台': (37.66, 120.98), '威海': (37.19, 122.23), '徐州': (34.06, 117.28),
    '无锡': (31.49, 120.43), '常州': (31.94, 119.78), '盐城': (33.43, 120.20),
    '临沂': (35.05, 118.41), '济宁': (35.29, 116.35), '包头': (40.56, 109.99),
    '鄂尔多斯': (39.49, 109.86), '海拉尔': (49.21, 119.82), '大庆': (47.35, 125.10),
    '牡丹江': (44.52, 129.02), '齐齐哈尔': (47.24, 123.92), '延吉': (42.88, 129.45),
    '常德': (28.92, 111.64), '衡阳': (26.72, 112.65), '库尔勒': (41.70, 86.12),
    '喀什': (39.54, 76.02), '西昌': (27.81, 102.24), '泸州': (28.85, 105.39),
    '宜宾': (28.86, 104.53), '遵义': (27.81, 107.25), '敦煌': (40.16, 94.81),
    '哈密': (42.86, 93.67), '克拉玛依': (45.47, 84.94),
}
CITIES = dict(CITIES)
CITIES.update({k: (v[0], v[1], '中国', 'CNY', '110') for k, v in _CN_EXTRA.items()})

# 机场名/航站楼 → 城市（表格里常写"新桥机场""宝安T3"，直接匹配不上城市表）
AIRPORT_ALIAS = {
    '新桥': '合肥', '宝安': '深圳', '白云': '广州', '浦东': '上海', '虹桥': '上海',
    '首都': '北京', '大兴': '北京', '双流': '成都', '天府': '成都', '江北': '重庆',
    '咸阳': '西安', '萧山': '杭州', '禄口': '南京', '天河': '武汉', '长水': '昆明',
    '高崎': '厦门', '龙洞堡': '贵阳', '吴圩': '南宁', '美兰': '海口', '凤凰': '三亚',
    '桃仙': '沈阳', '周水子': '大连', '太平': '哈尔滨', '龙嘉': '长春', '遥墙': '济南',
    '胶东': '青岛', '流亭': '青岛', '正定': '石家庄', '武宿': '太原', '中川': '兰州',
    '曹家堡': '西宁', '河东': '银川', '地窝堡': '乌鲁木齐', '贡嘎': '拉萨',
    '长乐': '福州', '昌北': '南昌', '栎社': '宁波', '龙湾': '温州', '金湾': '珠海',
    '两江': '桂林', '三峡': '宜昌', '北郊': '襄阳', '荷花': '张家界', '屯溪': '黄山',
    '义乌': '义乌', '普陀山': '舟山', '晋江': '泉州', '黄金': '赣州', '福成': '北海',
    '白莲': '柳州', '莱山': '烟台', '大水泊': '威海', '观音': '徐州', '硕放': '无锡',
    '奔牛': '常州', '南洋': '盐城', '沭埠岭': '临沂', '曲阜': '济宁', '二里半': '包头',
    '伊金霍洛': '鄂尔多斯', '东山': '海拉尔', '萨尔图': '大庆', '海浪': '牡丹江',
    '三家子': '齐齐哈尔', '朝阳川': '延吉', '桃花源': '常德', '南岳': '衡阳',
}

# IATA 两字码 -> ICAO 三字码（国内主流航司，与 flight.py 一致）
IATA2ICAO = {
    'CA': 'CCA', 'MU': 'CES', 'CZ': 'CSN', 'HU': 'CHH', '3U': 'CSC', 'ZH': 'CSZ',
    'MF': 'CXA', 'SC': 'CDG', 'GS': 'GCR', '9C': 'CQH', 'HO': 'DKH', 'KN': 'CUA',
    'EU': 'UEA', 'GJ': 'CDC', 'TV': 'TBA', 'PN': 'CHB', '8L': 'LKE', 'KY': 'KNA',
    'QW': 'QDA', 'DR': 'DZH', 'GT': 'CGH', 'NS': 'HBH', 'FU': 'FZA', 'JR': 'JOY',
    'BK': 'OKA', 'AQ': 'AKJ', 'Q5': 'HXA', 'UQ': 'CUH', 'Y8': 'YZR', 'RY': 'CSH',
    # 下面这些是国内最常见的几家，补上才不会"查不到位置"
    'DZ': 'EPA',   # 东海航空
    'JD': 'CBJ',   # 首都航空
    'G5': 'HXA',   # 华夏航空
    'A6': 'OTC',   # 湖南航空
    'LT': 'LJJ',   # 龙江航空
    'OQ': 'CQN',   # 重庆航空
    'GY': 'CGZ',   # 多彩贵州
    'HX': 'CRK',   # 香港航空
    'NX': 'AMU',   # 澳门航空
}

TARGET = None
UA = {'User-Agent': 'Mozilla/5.0'}


def get(url, timeout=25, headers=None):
    h = headers or UA
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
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


def city_key(s):
    """把"三亚凤凰机场T3""新桥机场"这类写法归到城市表的 key"""
    s = (s or '').strip().replace(' ', '')
    if not s:
        return ''
    if s in CITIES:
        return s
    for k in CITIES:
        if len(k) >= 2 and k in s:
            return k
    for alias, city in AIRPORT_ALIAS.items():
        if alias in s:
            return city
    return s[:2]


def dist_km(a, b):
    from math import radians, sin, cos, asin, sqrt
    lat1, lon1, lat2, lon2 = map(radians, [a[0], a[1], b[0], b[1]])
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * asin(sqrt(h))


def parse_time(s, default_year=None):
    s = (s or '').strip()
    if not s:
        return None
    for f in ('%Y-%m-%d %H:%M', '%m-%d %H:%M', '%Y/%m/%d %H:%M', '%Y-%m-%d', '%H:%M'):
        try:
            d = datetime.strptime(s, f)
            if f == '%H:%M':          # 只写了时分（名单里常见），按今天算
                t = datetime.now()
                return t.replace(hour=d.hour, minute=d.minute, second=0, microsecond=0)
            if d.year == 1900:
                y = default_year or datetime.now().year
                d = d.replace(year=y)
                # 只写了"月-日"的行程：已经过去 12 小时以上的，顺延到下一年（跨年行程常见）
                if not default_year and d < datetime.now() - timedelta(hours=12):
                    y += 1
                    try:
                        d = d.replace(year=y)
                    except ValueError:          # 2-29
                        d = d.replace(year=y, day=28)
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
if not (OSKY_ID and OSKY_SECRET):
    # 本机兜底：读本地凭据文件（认证账号 4000 credits/天，匿名只有 400，差 10 倍）
    try:
        _c = json.load(open(os.path.join(BASE, 'opensky_credentials.json'), encoding='utf-8'))
        OSKY_ID = (OSKY_ID or (_c.get('clientId') or '')).strip()
        OSKY_SECRET = (OSKY_SECRET or (_c.get('clientSecret') or '')).strip()
    except Exception:  # noqa: BLE001
        pass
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


_WX_CACHE = {}


def wx_full(lat, lon):
    """出发地/目的地当前天气，返回 {'txt','lvl','t','wind'}；失败返回 None。带进程内缓存。"""
    key = (round(lat, 1), round(lon, 1))
    if key in _WX_CACHE:
        return _WX_CACHE[key]
    out = None
    try:
        u = ('https://api.open-meteo.com/v1/forecast?latitude=%.3f&longitude=%.3f'
             '&current=temperature_2m,precipitation,weather_code,wind_speed_10m&timezone=auto'
             % (lat, lon))
        d = json.loads(get(u, 15)).get('current') or {}
        code = d.get('weather_code')
        p = d.get('precipitation') or 0
        t = d.get('temperature_2m')
        ws = d.get('wind_speed_10m')
        snow = {71, 73, 75, 77, 85, 86}
        rain = {51, 53, 55, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
        txt = '晴' if code in (0, 1) else ('多云' if code in (2, 3) else '')
        lvl = 0
        if code in snow or (p > 0 and t is not None and t <= 0):
            txt, lvl = ('降雪 %.1fmm' % p if p >= 0.1 else '降雪'), 3
        elif code in rain or p > 0.2:
            if p >= 2:
                txt, lvl = '降雨 %.1fmm' % p, 3
            elif p >= 0.2:
                txt, lvl = '小雨', 2
            elif p > 0:
                txt, lvl = '微量降水', 1
            else:
                txt, lvl = '有雨', 2
        else:
            txt = txt or '阴'
        out = {'txt': txt, 'lvl': lvl, 't': (round(t) if isinstance(t, (int, float)) else None),
               'wind': (round(ws) if isinstance(ws, (int, float)) else None)}
    except Exception:
        out = None
    _WX_CACHE[key] = out
    return out


def wx(lat, lon):
    """出发地当前/今日降水，返回 (文字, 级别)"""
    d = wx_full(lat, lon)
    if not d:
        return None, 0
    return d['txt'], d['lvl']


# ---------- 火车（高铁/动车/普速）----------
# 车次特征：单字母 + 数字（G/D/C/Z/T/K/Y/S/L），或纯数字（普客/临客）。
# 航班是"两位字母 + 数字"（CA/MU/3U/9C），不会与之混淆。
TRAIN_RE = re.compile(r'^(?:[GDCZTKYSL]\d{1,4}|\d{1,4})$')


def is_train(code):
    return bool(TRAIN_RE.match((code or '').strip().upper().replace(' ', '')))


def fmt_hm(minutes):
    """把分钟数写成 X 小时 Y 分 / Y 分钟"""
    minutes = max(0, int(minutes))
    h, m = divmod(minutes, 60)
    if h and m:
        return '%d 小时 %d 分' % (h, m)
    if h:
        return '%d 小时' % h
    return '%d 分钟' % m


TRAIN_CACHE = os.path.join(os.environ.get('PROJ_STATE_DIR') or os.path.join(BASE, 'data'),
                           'trains.json')
_tcache = None
_tcache_n = 0
_t_fail = 0          # 连续失败次数，到了就不再试（云端网络若不通 12306，避免拖慢整轮）

h12306 = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
    'Accept': '*/*',
    'Accept-Language': 'zh-CN,zh;q=0.9',
    'Referer': 'https://kyfw.12306.cn/otn/leftTicket/init',
}


def _tload():
    global _tcache
    if _tcache is None:
        try:
            _tcache = json.load(open(TRAIN_CACHE, encoding='utf-8'))
        except Exception:
            _tcache = {}
    return _tcache


def _tsave():
    try:
        os.makedirs(os.path.dirname(TRAIN_CACHE), exist_ok=True)
        json.dump(_tcache, open(TRAIN_CACHE, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:
        pass


def train_timetable(code, date_str):
    """查某车次某日（YYYYMMDD）的完整停站时刻表。

    返回 [[站名, 到达时刻, 发车时刻], ...]；查不到返回 None（静默降级，不阻塞看板）。
    12306 只公开"运行图"，没有实时位置/晚点接口，所以这里拿到的都是计划时刻。
    """
    key = '%s@%s' % (code.upper(), date_str)
    c = _tload()
    if key in c:
        return c[key]
    global _t_fail
    if _t_fail >= 2:
        return None
    try:
        u1 = ('https://search.12306.cn/search/v1/train/search?keyword=%s&date=%s'
              % (urllib.parse.quote(code), date_str))
        j1 = json.loads(get(u1, timeout=8, headers=h12306))
        # 12306 搜索是模糊匹配（查 G1 会连 G10/G11 一起返回），必须挑车次号完全相等的那条
        cand = [x for x in (j1.get('data') or [])
                if (x.get('station_train_code') or '').upper() == code.upper()]
        if not cand:
            return None
        no = cand[0]['train_no']
        u2 = ('https://kyfw.12306.cn/otn/czxx/queryByTrainNo?train_no=%s'
              '&from_station_telecode=&to_station_telecode=&depart_date=%s-%s-%s'
              % (no, date_str[:4], date_str[4:6], date_str[6:]))
        j2 = json.loads(get(u2, timeout=8, headers=h12306))
        rows = [[x.get('station_name') or '', x.get('arrive_time') or '', x.get('start_time') or '']
                for x in j2['data']['data']]
        if not rows:
            return None
        c[key] = rows
        _t_fail = 0
        _tsave()
        return rows
    except Exception:
        _t_fail += 1
        return None


def _hhmm(s):
    s = (s or '').strip()
    if len(s) == 5 and s[2] == ':' and s[:2].isdigit():
        return s
    return None


def _station_idx(rows, name):
    """按站名匹配停站序号：支持『上海虹桥』『上海』『上海虹桥站』等写法"""
    n = (name or '').strip().replace('站', '')
    if not n:
        return None
    for i, r in enumerate(rows):
        st = r[0].replace('站', '')
        if st == n:
            return i
    for i, r in enumerate(rows):
        st = r[0].replace('站', '')
        if st[:2] == n[:2]:
            return i
    return None


def enrich_train(row):
    """只填了车次+日期时，从 12306 补齐出发站/到达站与计划时刻（就地修改 row）。

    只在缺字段时才查，且每轮最多查 8 条，避免拖慢刷新。
    """
    global _tcache_n
    code = (row.get('航班号') or '').strip().upper()
    need = (not (row.get('出发地') or '').strip() or not (row.get('目的地') or '').strip()
            or not (row.get('计划起飞') or '').strip() or not (row.get('计划到达') or '').strip())
    if not need or _tcache_n >= 12 or _t_fail >= 2:
        return
    dep_t = parse_time(row.get('计划起飞'))
    base = dep_t or datetime.now()
    date_str = base.strftime('%Y%m%d')
    _tcache_n += 1
    rows = train_timetable(code, date_str)
    if not rows:
        return
    first, last = rows[0], rows[-1]
    if not (row.get('出发地') or '').strip():
        row['出发地'] = first[0]
    if not (row.get('目的地') or '').strip():
        row['目的地'] = last[0]
    i_dep = _station_idx(rows, row.get('出发地'))
    i_arr = _station_idx(rows, row.get('目的地'))
    if i_dep is None:
        i_dep = 0
    if i_arr is None:
        i_arr = len(rows) - 1
    if i_arr < i_dep:
        i_dep, i_arr = i_arr, i_dep

    def stamp(idx, which):
        r = rows[idx]
        hh = _hhmm(r[2] if which == 'dep' else r[1]) or _hhmm(r[1] if which == 'dep' else r[2])
        return hh

    dep_hh = stamp(i_dep, 'dep')
    arr_hh = stamp(i_arr, 'arr')
    if dep_hh and not (row.get('计划起飞') or '').strip():
        row['计划起飞'] = '%s %s' % (base.strftime('%Y-%m-%d'), dep_hh)
    if arr_hh and not (row.get('计划到达') or '').strip():
        # 跨零点到达（如 23:30 发车、次日 07:10 到）日期顺延一天
        day = base + timedelta(days=1) if (dep_hh and arr_hh < dep_hh) else base
        row['计划到达'] = '%s %s' % (day.strftime('%Y-%m-%d'), arr_hh)


def train_status_of(row, now):
    """火车状态：按计划时刻推算。

    说明：中国铁路没有公开的实时位置/晚点接口，所以这里绝不编造"实时位置"，
    只按客户填写的计划发车/到达时刻做进度推算；超出计划到达时间仍未确认的，
    标成"待确认"提醒人工核实，而不是假装已到站。
    """
    dep_t = parse_time(row.get('计划起飞'))
    arr_t = parse_time(row.get('计划到达'), dep_t.year if dep_t else None)
    if not dep_t and not arr_t:
        return 'na', '未填时刻', 1, [
            '请填计划发车与到达时间；只填车次时系统会尝试自动补全，'
            '若补不到请核对车次号与日期']

    detail = []
    if dep_t:
        detail.append('计划 %s 发车' % dep_t.strftime('%m-%d %H:%M'))
    if arr_t:
        same_day = bool(dep_t) and arr_t.date() == dep_t.date()
        when = arr_t.strftime('%H:%M') if same_day else arr_t.strftime('%m-%d %H:%M')
        detail.append('预计 %s 到达%s' % (when, '' if same_day or not dep_t else '（次日）'))
    if dep_t and arr_t and arr_t > dep_t:
        detail.append('全程约 %s' % fmt_hm((arr_t - dep_t).total_seconds() // 60))

    if dep_t and now < dep_t - timedelta(minutes=30):
        return 'wait', '待发车', 0, detail
    if dep_t and now < dep_t:
        return 'wait', '即将发车（%s）' % fmt_hm((dep_t - now).total_seconds() // 60), 1, detail
    if arr_t and now >= arr_t:
        over = (now - arr_t).total_seconds() // 60
        if over <= 25:
            return 'landed', '已到站', 0, detail + ['按计划时刻显示，铁路无公开实时位置']
        return 'late_dep', '待确认到站', 1, detail + [
            '已过计划到达时间 %s，请与本人或领队确认是否已到站' % fmt_hm(over)]
    if dep_t:
        run = (now - dep_t).total_seconds() // 60
        if run > 36 * 60:
            return 'late_dep', '时刻异常', 1, detail + [
                '按填写的时刻算已发出 %s，明显不合理，请核对日期或车次' % fmt_hm(run)]
        txt = '在途 %s' % fmt_hm(run)
        if arr_t:
            txt += '，距预计到达 %s' % fmt_hm((arr_t - now).total_seconds() // 60)
        return 'train', txt, 0, detail + ['铁路不公开实时位置，以上按计划时刻推算']
    return 'wait', '待发车', 0, detail


def nearest_city(lat, lon):
    """坐标附近最近的通航城市，返回 (城市名, 距离km)；一个都算不出来就 None"""
    best = None
    for k, v in CITIES.items():
        try:
            d = dist_km((lat, lon), (v[0], v[1]))
        except Exception:  # noqa: BLE001
            continue
        if best is None or d < best[1]:
            best = (k, d)
    return best


def _fill_pos(out, cur, dep, dest, left_km=None, eta=None, alt=None, spd_kmh=None):
    """把"现在在哪、还剩多远、几点落地"这些位置信息装进 out（给前端用）"""
    if not isinstance(out, dict):
        return
    if not cur or cur.get('lat') is None:
        return
    near = nearest_city(cur['lat'], cur['lon'])
    pct = None
    if dep and dest:
        tot = dist_km((dep[0], dep[1]), (dest[0], dest[1]))
        if tot and tot > 300:
            done = dist_km((dep[0], dep[1]), (cur['lat'], cur['lon']))
            pct = max(0.0, min(1.0, done / tot))
    out.update({
        'lat': round(cur['lat'], 4), 'lon': round(cur['lon'], 4),
        'alt': (round(alt) if isinstance(alt, (int, float)) else None),
        'spd': (round(spd_kmh) if isinstance(spd_kmh, (int, float)) else None),
        'left_km': (round(left_km) if isinstance(left_km, (int, float)) else None),
        'eta': (eta.strftime('%H:%M') if eta else None),
        'near': (near[0] if near and near[1] < 400 else None),
        'near_km': (round(near[1]) if near else None),
        'pct': (round(pct, 3) if pct is not None else None),
    })


def _touch_est(now, left_km, spd_kmh):
    """按最后一段进近位置反推接地点时刻。

    云端 10 分钟一轮，若等到"看见它在地面"才记落地，落地时刻天然晚 0~10 分钟，
    也就是接机时间会跟着晚。这里用剩余距离 ÷ 进近平均地速（直线段的 0.82，
    已含减速、转弯与绕飞余量）反推接地点，误差正常 ±2 分钟。
    返回 (接地点时刻 datetime 或 None, 误差分钟)。
    """
    if left_km is None or not isinstance(spd_kmh, (int, float)) or spd_kmh < 200:
        return None, None
    v = spd_kmh * 0.82 / 60.0              # km/min
    mins = max(0.0, left_km - 2.5) / v + 1.5   # 距机场中心扣掉到跑道头的一小段，再补滑跑减速
    if mins > 45:
        return None, None
    est = now + timedelta(minutes=mins)
    unc = 2 if (left_km <= 35 and spd_kmh >= 350) else 5
    return est, unc


def _put_touch(out, dt, unc, src):
    """把落地时刻写进 pos，交给前端分档显示（est=按位置反推 / seen=抓到地面）"""
    if not isinstance(out, dict) or not dt:
        return
    out['touch'] = dt.strftime('%H:%M')
    out['touch_unc'] = unc
    out['touch_src'] = src


def by_plan(dep_t, arr_t, now, extra=None):
    """纯按名单计划时刻给状态。

    抓到的飞机和这条行程自相矛盾时必须走这条路：宁可只说"按计划应已落地"，
    也不能把别的航段的飞机当成这位客人，让业务经理照着假位置去接人。
    """
    d = list(extra or [])
    if arr_t and now > arr_t + timedelta(minutes=30):
        # 只是"按计划该到了"，不是"已经落地"。没信号就不能断言落地：
        # 原先这里返回 landed/lvl0，前端直接显示"已落地"、告警数归零，
        # 业务经理会当成"人已到、去接"，实际可能还在天上或根本没起飞。
        return 'plan_landed', '按计划已落地', 1, d + [
            '按计划 %s 应已落地，但全程未捕获位置，无法证实；接机前先核实' % arr_t.strftime('%H:%M')]
    if arr_t and now > arr_t:
        return 'unknown', '落地未确认', 1, d + [
            '已过计划落地 %d 分钟，未捕获位置：可能已落地、也可能晚点，接机前电话确认'
            % int((now - arr_t).total_seconds() // 60)]
    if dep_t and now > dep_t + timedelta(minutes=90):
        # 没抓到位置 ≠ 延误。国内 ADS-B 地面站稀疏，整段航路收不到信号是常态。
        return 'unknown', '起飞未确认', 1, d + ['国内低空/航路 ADS-B 覆盖有限，没抓到位置不代表晚点；按计划时刻推算']
    if dep_t and now > dep_t + timedelta(minutes=5):
        return 'dep_unknown', '起飞未确认', 1, d + ['已过计划起飞，未捕获到位置：可能已起飞在盲区，也可能仍在延误等待']
    if dep_t:
        return 'wait', '待起飞（计划）', 0, d + ['计划 %s 起飞' % dep_t.strftime('%m-%d %H:%M')]
    return 'unknown', '状态未知', 1, d


def status_of(row, snap, state, out=None):
    """返回 (代码, 显示文本, 级别 0正常/1关注/2重要, 明细)

    out 传一个 dict 进来，会额外写入位置类信息（lat/lon/alt/spd/left_km/eta/near/pct），
    供前端显示"飞机现在到哪了、推算几点落地"。不传就完全不影响老调用方。
    """
    flight = (row.get('航班号') or '').strip()
    if is_train(flight):
        return train_status_of(row, datetime.now())
    dep_t = parse_time(row.get('计划起飞'))
    arr_t = parse_time(row.get('计划到达'), dep_t.year if dep_t else None)
    now = datetime.now()
    if not flight:
        return 'na', '未填航班', 1, []
    icao = icao_of(flight)
    hit = None
    # 同一个航班号每天都有一班。名单里"明天起飞"的客人，不能被今天正在飞的同号飞机顶上：
    # 否则一排明天的行程会被标成"在飞"，还算出"预计提前 650 分钟"这种离谱结论。
    # 只有计划起飞当天才允许贴实时位置；昨天/明天的行一律按计划时刻推算。
    same_day = (dep_t is None) or (dep_t.strftime('%Y-%m-%d') == now.strftime('%Y-%m-%d'))
    for s in (snap if same_day else []):
        if (s[1] or '').replace(' ', '') == icao:
            hit = s
            break

    cur = None
    via = None
    if hit:
        cur = {'lat': hit[6], 'lon': hit[5], 'alt': hit[7], 'ground': bool(hit[8]),
               'spd': hit[9], 'hdg': hit[10], 'vr': hit[11]}
        via = 'snap'
    # 还没到起飞时间就抓到的"同号飞机"，几乎不可能是这一班：同号每天都在飞，
    # 要么是昨天的航段还没落地，要么是数据串班。硬贴上去会写出"预计提前 104 分钟"
    # 这种连自己都不信的结论（2027-01-02 实测：18:40 起飞的 GS7902 被判提前 104 分钟）。
    if cur and dep_t and now < dep_t - timedelta(minutes=25):
        cur = None
        via = None

    # OpenSky 快照没匹配到（或整轮空）时，对"已临近/已过计划起飞"的航班做单航班兜底
    if cur is None and same_day and icao and dep_t and now > dep_t - timedelta(minutes=10):
        fb = adsblol_callsign(icao)
        if fb:
            cur = fb
            via = 'chase'
    rec = state.get(icao) or {}
    prev = rec.get('last')
    loop_n = rec.get('loop_n', 0)
    seen = rec.get('seen')
    if cur:
        rec['seen'] = now.isoformat()
        rec['last'] = cur
    rec['loop_n'] = loop_n
    state[icao] = rec

    # 把"哪一路证据撑起了这条结论"透给调用方，前端据此给业务经理标可信度：
    # snap = 全境快照命中（OpenSky / 机场圈补网），chase = 按航班号单机追到，None = 只有计划时刻
    if out is not None:
        out['via'] = via

    # 目的地坐标，用来算距离和 ETA
    dest = CITIES.get(city_key(row.get('目的地')))
    dep = CITIES.get(city_key(row.get('出发地')))

    if cur and cur['ground']:
        g_dest_km = None
        if dest and cur['lat']:
            g_dest_km = dist_km((cur['lat'], cur['lon']), (dest[0], dest[1]))
        if g_dest_km is None or g_dest_km < 30:
            # 看见地面滑行 = 落地确认；但"哪一分钟落的"要回推到上一轮空中位置，
            # 否则记的是本轮轮询时刻，最晚会把落地时刻推后 10 分钟，接机跟着晚。
            touch, unc, src = now, 2, 'seen'
            # 先认上一轮已经反推出的接地点：那一轮手上是"空中进近位置"，比现在这轮
            # 手上已经停在地面的报文更接近真实接地时刻，也避免每轮把时间往后挪。
            _pt = None
            if rec.get('touch'):
                try:
                    _pt = datetime.fromisoformat(rec['touch'])
                except Exception:  # noqa: BLE001
                    _pt = None
            if _pt and _pt <= now and (now - _pt).total_seconds() < 5400:
                touch, unc, src = _pt, 2, 'est'
                pt = None
            else:
                pt = None
                if seen:
                    try:
                        pt = datetime.fromisoformat(seen)
                    except Exception:  # noqa: BLE001
                        pt = None
                if pt and prev and prev.get('lat') and dest and isinstance(prev.get('spd'), (int, float)):
                    plk = dist_km((prev['lat'], prev['lon']), (dest[0], dest[1]))
                    e, u = _touch_est(pt, plk, prev['spd'] * 3.6)
                    if e and e <= now:
                        touch, unc, src = e, u, 'est'
            rec['touch'] = touch.isoformat()
            _fill_pos(out, cur, dep, dest, left_km=0, eta=touch)
            _put_touch(out, touch, unc, src)
            return 'landed', '已落地', 0, [
                '已抵达目的地机场（地面滑行中）；落地时刻 %s%s'
                % (touch.strftime('%H:%M'),
                   '（按上一轮进近位置反推，±%d 分钟）' % (unc or 2) if src == 'est' else '（本轮捕获）')]
        _fill_pos(out, cur, dep, dest, left_km=g_dest_km)
        return 'off_ground', '在地面（非目的地）', 2, [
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
        # 进近段反推接地点：不等"看见它停住"才记落地，也不让 ±10 分钟的轮询间隔
        # 直接变成接机时间的误差。
        t_est, t_unc = _touch_est(now, left_km, (spd_kmh if has_spd else None))
        if t_est and left_km is not None and left_km <= 60:
            _put_touch(out, t_est, t_unc, 'est')
            rec['touch'] = t_est.isoformat()
        detail = []
        # 高度/地速/距目的地/推算落地都由前端从 pos 字段单独展示，这里不再重复拼
        lvl, txt = 0, '在飞'
        # 同一个航班号一天飞好几段，客户表格里的计划时刻也未必与真实班期一致。
        # 用"剩余距离反推实际起飞时刻"去校计划：差得离谱（>100 分钟）就说明抓到的
        # 不是这段航程。分两种处理：
        #   · 计划说早就落地了 / 现在还没到起飞时间，而它正在天上 → 自相矛盾，
        #     位置一律不用，退回按名单计划显示（否则会出一排"在飞 + 计划 05:45 落地"的怪卡）；
        #   · 其余情况 → 保留位置、只报"计划待核"，不拿别的航段算延误。
        skip_delay = False
        if dep and dest and cur['lat'] and left_km is not None and spd_kmh > 250 and dep_t:
            leg = dist_km((dep[0], dep[1]), (dest[0], dest[1]))
            flown = max(0.0, leg - left_km)
            est_dep = now - timedelta(hours=flown / max(650.0, spd_kmh))
            off = abs((est_dep - dep_t).total_seconds()) / 60
            contradict = off > 100 and (
                (arr_t is not None and now > arr_t + timedelta(minutes=60)) or
                (dep_t is not None and now < dep_t - timedelta(minutes=60)))
            if contradict:
                if out is not None:
                    out['via'] = None
                return by_plan(dep_t, arr_t, now, [
                    '本轮抓到的 %s 在空中，但与名单里的 %s 起飞差 %d 分钟，'
                    '判断不是同一航段，位置未采用' % (flight, dep_t.strftime('%m-%d %H:%M'), off)])
            if off > 100:
                skip_delay = True
                if out is not None:
                    out['plan_warn'] = True
                detail.append('实时位置与名单里的计划时刻对不上（差 %d 分钟），'
                              '已改按实时推算显示；请核对航班号与日期' % off)
        # 低空/低速：起飞爬升或进近阶段，ETA 不准，不判延误（拿不到高度就不下这个判断）
        if (has_alt and alt < 2500) or (has_spd and spd_kmh < 320):
            txt = '进近落地中' if (left_km is not None and left_km < 80) else '起飞爬升中'
            if left_km is not None and left_km < 80:
                lvl = 0
        elif left_km is not None and left_km < 60:
            txt = '即将落地'
        elif arr_t and eta and not skip_delay:
            delay = (eta - arr_t).total_seconds() / 60
            if delay > 45:
                lvl, txt = 2, '预计晚 %d 分钟' % delay
            elif delay > 20:
                lvl, txt = 1, '预计晚 %d 分钟' % delay
            elif delay < -30:
                # 早到 2 小时以上基本不可能是同一班：多半是航班号撞上了别的航段，
                # 数字给出去比不给更糟，这里只报"在飞"，把判断交回给人。
                txt = '预计提前 %d 分钟' % abs(delay) if delay > -120 else '在飞'
        if left_km is not None and left_km < 90:
            detail.append('已进入进近区域，落地时间以机场实际为准')
        if t_est and left_km is not None and left_km <= 60:
            detail.append('按最后位置反推接地点约 %s（±%d 分钟，下一轮以实际落地信号校准）'
                          % (t_est.strftime('%H:%M'), t_unc or 2))
        if prev and prev.get('lat') and cur['lat']:
            spd_km = max(3.0, spd_kmh / 60 * 4)  # 按 4 分钟一轮估
            if (not has_alt or alt > 2000) and dist_km((prev['lat'], prev['lon']), (cur['lat'], cur['lon'])) < spd_km * 0.25:
                rec['loop_n'] = loop_n + 1
            else:
                rec['loop_n'] = 0
        if rec['loop_n'] >= 1 and (not has_alt or alt < 8000) and (left_km is None or left_km < 250):
            lvl, txt = 2, '疑似盘旋等待'
            detail.insert(0, '连续两轮位置未按航速前进，可能在等待降落指令')
        _fill_pos(out, cur, dep, dest, left_km=left_km, eta=eta,
                  alt=(alt if has_alt else None), spd_kmh=(spd_kmh if has_spd else None))
        return ('loop' if txt == '空中盘旋' else 'flying'), txt, lvl, detail

    # 没捕获
    # 还没到起飞时间的行，seen/prev 只可能来自"同号飞机"的旧记忆（昨天的航段、
    # 或者干脆串班），一律不许当证据：否则 18:40 才起飞的航班会一直显示"上一轮还在飞"。
    if seen and dep_t and now < dep_t - timedelta(minutes=10):
        seen = None
    # 上一轮已经在目的地低空消失、且反推出了接地点：之后哪怕彻底抓不到，
    # 也直接给"已落地 + 落地时刻"，不再退回"按计划已落地"这种没结论的说法。
    if prev and dest and prev.get('lat') and (prev.get('alt') or 0) < 1500 and rec.get('touch'):
        try:
            _t = datetime.fromisoformat(rec['touch'])
        except Exception:  # noqa: BLE001
            _t = None
        if _t and abs((now - _t).total_seconds()) < 3 * 3600:
            _d = dist_km((prev['lat'], prev['lon']), (dest[0], dest[1]))
            if _d < 30:
                _fill_pos(out, prev, dep, dest, left_km=0, eta=_t)
                _put_touch(out, _t, 2, 'est')
                return 'landed', '已落地', 0, [
                    '最后位置距目的地 %.0f km、高度 %.0f m 后失信号（落地遮蔽，属正常）；'
                    '落地时刻 %s 按进近位置反推（±2 分钟）'
                    % (_d, prev.get('alt') or 0, _t.strftime('%H:%M'))]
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
                    _fill_pos(out, prev, dep, dest, left_km=0)
                    return 'landed', '已落地', 0, [
                        '最后位置距目的地 %.0f km、高度 %.0f m 后失信号（落地遮蔽，属正常）'
                        % (d, prev.get('alt') or 0)]
            _fill_pos(out, prev, dep, dest,
                      alt=(prev.get('alt') if prev else None),
                      spd_kmh=(prev.get('spd') * 3.6 if prev and isinstance(prev.get('spd'), (int, float)) else None))
            if arr_t and now < arr_t:
                # 计划到达时间还没到：大概率是下降阶段低空失去 ADS-B 覆盖，仍算"在路上"
                _pa = (prev or {}).get('alt')
                _low = isinstance(_pa, (int, float)) and _pa < 3000
                return ('flying', '低空·信号暂失' if _low else '航路盲区·信号暂失', 0,
                        ['上一轮还在飞（最后高度 %s m），按计划 %s 落地；%s'
                         % (('%d' % _pa) if isinstance(_pa, (int, float)) else '未知',
                            arr_t.strftime('%H:%M'),
                            '下降段离地近，常收不到信号' if _low
                            else '国内航路地面站稀疏，飞着飞着没信号是常态')])
            return 'unknown', ('刚失去信号' if gap < 3 else '暂时无信号'), 1, [('上一轮还在飞，可能正在降落' if gap < 3 else '上次捕获 %.0f 分钟前，可能已落地或在覆盖盲区' % gap)]
    if arr_t and now > arr_t + timedelta(minutes=30):
        return 'plan_landed', '按计划已落地', 1, [
            '按计划 %s 应已落地，但本轮没抓到位置，无法证实；接机前先核实'
            % arr_t.strftime('%H:%M')]
    if arr_t and now > arr_t:
        # 计划落地时间已过、又没抓到位置：说"起飞未确认"是错的（人家早该落地了），
        # 客户看到会以为还没起飞。这里单列一档，逼人去核实而不是自己脑补。
        return 'unknown', '落地未确认', 1, [
            '已过计划落地 %d 分钟，本轮未捕获位置：可能已落地、也可能晚点，'
            '接机前电话确认一次' % int((now - arr_t).total_seconds() // 60)]
    if dep_t and now > dep_t + timedelta(minutes=90):
        # 同上：把"没抓到"当成延误是假信息源。这里只提示未捕获，按计划时刻推算。
        return 'unknown', '起飞未确认', 1, ['已过计划起飞 90 分钟仍无位置：国内 ADS-B 覆盖有限，这不代表晚点，可致电航司核实']
    if dep_t and now > dep_t + timedelta(minutes=5):
        return 'dep_unknown', '起飞未确认', 1, ['已过计划起飞，未捕获到该航班位置；请先核对航班号是否与登机牌一致（低空或覆盖盲区也会这样）']
    if dep_t:
        return 'wait', '待起飞（计划）', 0, ['计划 %s 起飞' % dep_t.strftime('%m-%d %H:%M')]
    return 'unknown', '状态未知', 1, ['无时刻，无信号']


def build(csv_path):
    name = os.path.splitext(os.path.basename(csv_path))[0]
    with open(csv_path, 'r', encoding='utf-8-sig') as f:
        rows = [r for r in csv.DictReader(f) if any((v or '').strip() for v in r.values())]
    if not rows:
        print('  ! %s 是空的' % name)
        return
    print('  读取 %d 人，拉取航班快照…' % len(rows))
    for r in rows:
        if is_train(r.get('航班号')):
            enrich_train(r)
    # 全是火车就不必拉航班快照，省 OpenSky 额度
    need_snap = any(not is_train((r.get('航班号') or '').strip()) for r in rows)
    if need_snap:
        snap = snapshot()
        print('  全球在飞 %d 架，匹配中…' % len(snap))
    else:
        snap = []
        print('  本项目无航班，跳过航班快照')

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
        ckey = dep_city if dep_city in CITIES else dep_city[:2]
        if ckey in CITIES:
            w, wlvl = wx(CITIES[ckey][0], CITIES[ckey][1])
        HOT = ('flying', 'wait', 'late_dep', 'loop', 'train')
        if wlvl >= 2 and code in HOT:
            note = '关注发车延误' if is_train(r.get('航班号') or '') else '关注起飞延误'
            detail.append('%s%s，%s' % (ckey, w, note))
        wlvl_eff = wlvl if code in HOT else 0
        items.append({'name': (r.get('姓名') or '').strip(), 'flight': (r.get('航班号') or '').strip(),
                      'dep': dep_city or '—', 'arr': (r.get('目的地') or '').strip() or '—',
                      'dep_t': (r.get('计划起飞') or '').strip(),
                      'arr_t': (r.get('计划到达') or '').strip(),
                      'note': (r.get('备注') or '').strip(),
                      # 天气只作"留意"提示，不把整张卡提到异常组（否则同城出发全部飘红）
                      'txt': txt, 'lvl': max(lvl, min(wlvl_eff, 1)),
                      'detail': ' · '.join([d for d in detail if d]),
                      'wx': w, 'wxlvl': wlvl, 'code': code})
    json.dump(st, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False)
    items.sort(key=lambda x: (-x['lvl'], x['dep_t'] or '9'))
    write_html(name, items)


def write_html(name, items):
    n = len(items)
    flying = sum(1 for i in items if i['code'] in ('flying', 'loop', 'train'))
    landed = sum(1 for i in items if i['code'] == 'landed')
    alert = sum(1 for i in items if i['lvl'] >= 2)
    badge = {'flying': ('在飞', '#0369a1', '#e0f2fe'), 'loop': ('盘旋', '#b91c1c', '#fee2e2'),
             'train': ('在途', '#6d28d9', '#ede9fe'),
             'landed': ('已落地', '#15803d', '#dcfce7'), 'late_dep': ('延误', '#b91c1c', '#fee2e2'),
             'wait': ('待出发', '#475569', '#f1f5f9'), 'unknown': ('未知', '#92400e', '#fef3c7'),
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
<div class="sub">航班 + 列车行程追踪 · 每 5 分钟自动刷新 · 航班数据 OpenSky / adsb.lol</div></div>
<div class="kpi"><div><b>%(n)d</b><span>总人数</span></div>
<div><b>%(flying)d</b><span>在路上</span></div><div><b>%(landed)d</b><span>已抵达</span></div>
<div class="r"><b>%(alert)d</b><span>需关注</span></div></div>
<div class="list">%(cards)s</div>
<div class="ft">生成于 %(ts)s · 有疑问请直接联系您的差旅顾问</div>
</body></html>""" % {'name': name, 'n': n, 'flying': flying, 'landed': landed, 'alert': alert,
                     'cards': cards, 'ts': datetime.now().strftime('%Y-%m-%d %H:%M')}
    out = os.path.join(PROJ, name + '.html')
    with open(out, 'w', encoding='utf-8') as f:
        f.write(html)
    print('  已生成：%s（%d 人，在路上 %d，需关注 %d）' % (out, n, flying, alert))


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

