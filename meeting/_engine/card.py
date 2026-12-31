# -*- coding: utf-8 -*-
"""
客户出行风险卡生成器  v1.0
用法（双击 生成提示卡.bat 即可交互输入；也可命令行传参）：
    出行提示卡.py "客户名" "城市" "2027-01-15"
    出行提示卡.py --batch 客户名单.csv
数据来源：中国领事服务网安全提醒 / Open-Meteo 天气 / currency-api 汇率，全部免费无需密钥。
"""
import sys, os, io, re, json, ssl, html, datetime, urllib.request, urllib.parse

BASE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(BASE, '卡片')
CACHE = os.path.join(BASE, '.cache')
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122 Safari/537.36'}
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

# 城市 -> (纬度, 经度, 国家中文名, 货币代码, 当地报警/急救电话)
CITIES = {
    '东京': (35.68, 139.69, '日本', 'JPY', '110 / 119'),
    '大阪': (34.69, 135.50, '日本', 'JPY', '110 / 119'),
    '名古屋': (35.18, 136.91, '日本', 'JPY', '110 / 119'),
    '福冈': (33.59, 130.40, '日本', 'JPY', '110 / 119'),
    '札幌': (43.06, 141.35, '日本', 'JPY', '110 / 119'),
    '首尔': (37.57, 126.98, '韩国', 'KRW', '112 / 119'),
    '釜山': (35.18, 129.08, '韩国', 'KRW', '112 / 119'),
    '新加坡': (1.35, 103.82, '新加坡', 'SGD', '999'),
    '曼谷': (13.76, 100.50, '泰国', 'THB', '191'),
    '清迈': (18.79, 98.99, '泰国', 'THB', '191'),
    '普吉': (7.88, 98.39, '泰国', 'THB', '191'),
    '吉隆坡': (3.14, 101.69, '马来西亚', 'MYR', '999'),
    '雅加达': (-6.21, 106.85, '印度尼西亚', 'IDR', '110'),
    '马尼拉': (14.60, 120.98, '菲律宾', 'PHP', '911'),
    '河内': (21.03, 105.85, '越南', 'VND', '113'),
    '胡志明': (10.82, 106.63, '越南', 'VND', '113'),
    '金边': (11.56, 104.92, '柬埔寨', 'KHR', '117'),
    '仰光': (16.87, 96.20, '缅甸', 'MMK', '199'),
    '迪拜': (25.20, 55.27, '阿联酋', 'AED', '999'),
    '阿布扎比': (24.45, 54.38, '阿联酋', 'AED', '999'),
    '多哈': (25.29, 51.53, '卡塔尔', 'QAR', '999'),
    '利雅得': (24.71, 46.68, '沙特阿拉伯', 'SAR', '999'),
    '新德里': (28.61, 77.21, '印度', 'INR', '112'),
    '孟买': (19.08, 72.88, '印度', 'INR', '112'),
    '伊斯坦布尔': (41.01, 28.98, '土耳其', 'TRY', '112'),
    '特拉维夫': (32.09, 34.78, '以色列', 'ILS', '100'),
    '伦敦': (51.51, -0.13, '英国', 'GBP', '999'),
    '巴黎': (48.86, 2.35, '法国', 'EUR', '112'),
    '法兰克福': (50.11, 8.68, '德国', 'EUR', '112'),
    '慕尼黑': (48.14, 11.58, '德国', 'EUR', '112'),
    '柏林': (52.52, 13.40, '德国', 'EUR', '112'),
    '阿姆斯特丹': (52.37, 4.90, '荷兰', 'EUR', '112'),
    '米兰': (45.46, 9.19, '意大利', 'EUR', '112'),
    '罗马': (41.90, 12.50, '意大利', 'EUR', '112'),
    '马德里': (40.42, -3.70, '西班牙', 'EUR', '112'),
    '巴塞罗那': (41.39, 2.17, '西班牙', 'EUR', '112'),
    '苏黎世': (47.37, 8.54, '瑞士', 'CHF', '117'),
    '维也纳': (48.21, 16.37, '奥地利', 'EUR', '112'),
    '斯德哥尔摩': (59.33, 18.07, '瑞典', 'SEK', '112'),
    '莫斯科': (55.76, 37.62, '俄罗斯', 'RUB', '102'),
    '华沙': (52.23, 21.01, '波兰', 'PLN', '112'),
    '里斯本': (38.72, -9.14, '葡萄牙', 'EUR', '112'),
    '纽约': (40.71, -74.01, '美国', 'USD', '911'),
    '洛杉矶': (34.05, -118.24, '美国', 'USD', '911'),
    '旧金山': (37.77, -122.42, '美国', 'USD', '911'),
    '西雅图': (47.61, -122.33, '美国', 'USD', '911'),
    '芝加哥': (41.88, -87.63, '美国', 'USD', '911'),
    '休斯顿': (29.76, -95.37, '美国', 'USD', '911'),
    '多伦多': (43.65, -79.38, '加拿大', 'CAD', '911'),
    '温哥华': (49.28, -123.12, '加拿大', 'CAD', '911'),
    '墨西哥城': (19.43, -99.13, '墨西哥', 'MXN', '911'),
    '圣保罗': (-23.55, -46.63, '巴西', 'BRL', '190'),
    '布宜诺斯艾利斯': (-34.60, -58.38, '阿根廷', 'ARS', '911'),
    '悉尼': (-33.87, 151.21, '澳大利亚', 'AUD', '000'),
    '墨尔本': (-37.81, 144.96, '澳大利亚', 'AUD', '000'),
    '奥克兰': (-36.85, 174.76, '新西兰', 'NZD', '111'),
    '开罗': (30.04, 31.24, '埃及', 'EGP', '122'),
    '约翰内斯堡': (-26.20, 28.05, '南非', 'ZAR', '10111'),
    '内罗毕': (-1.29, 36.82, '肯尼亚', 'KES', '999'),
    '拉各斯': (6.52, 3.38, '尼日利亚', 'NGN', '112'),
    '卡萨布兰卡': (33.57, -7.59, '摩洛哥', 'MAD', '19'),
    '香港': (22.32, 114.17, '中国香港', 'HKD', '999'),
    '澳门': (22.20, 113.55, '中国澳门', 'MOP', '999'),
    '台北': (25.03, 121.57, '中国台湾', 'TWD', '110'),
    '北京': (39.90, 116.41, '中国', 'CNY', '110'),
    '上海': (31.23, 121.47, '中国', 'CNY', '110'),
    '广州': (23.13, 113.26, '中国', 'CNY', '110'),
    '深圳': (22.54, 114.06, '中国', 'CNY', '110'),
    '天津': (39.13, 117.20, '中国', 'CNY', '110'),
    '成都': (30.67, 104.07, '中国', 'CNY', '110'),
    '杭州': (30.27, 120.15, '中国', 'CNY', '110'),
    '南京': (32.06, 118.80, '中国', 'CNY', '110'),
    '武汉': (30.59, 114.31, '中国', 'CNY', '110'),
    '西安': (34.34, 108.94, '中国', 'CNY', '110'),
    '重庆': (29.56, 106.55, '中国', 'CNY', '110'),
    '厦门': (24.48, 118.09, '中国', 'CNY', '110'),
    '青岛': (36.07, 120.38, '中国', 'CNY', '110'),
    '昆明': (25.04, 102.72, '中国', 'CNY', '110'),
    '乌鲁木齐': (43.83, 87.62, '中国', 'CNY', '110'),
    '香港国际机场': (22.31, 113.91, '中国香港', 'HKD', '999'),
}

ALIAS = {'东京都': '东京', '大阪市': '大阪', '汉城': '首尔', '苏黎世': '苏黎世', '深圳宝安': '深圳',
         '北京市': '北京', '上海市': '上海', '新加坡樟宜': '新加坡', '阿姆斯特丹': '阿姆斯特丹'}

WMO = {0: '晴', 1: '晴间多云', 2: '多云', 3: '阴', 45: '雾', 48: '雾凇', 51: '小毛雨', 53: '毛毛雨',
       55: '密毛雨', 56: '冻毛雨', 57: '冻毛雨', 61: '小雨', 63: '中雨', 65: '大雨', 66: '冻雨',
       67: '冻雨', 71: '小雪', 73: '中雪', 75: '大雪', 77: '雪粒', 80: '阵雨', 81: '强阵雨',
       82: '暴阵雨', 85: '阵雪', 86: '强阵雪', 95: '雷阵雨', 96: '雷阵雨伴冰雹', 99: '强雷雨伴冰雹'}

WICO = {0: '☀️', 1: '🌤️', 2: '⛅', 3: '☁️', 45: '🌫️', 48: '🌫️', 51: '🌦️', 53: '🌦️', 55: '🌦️',
        56: '🌧️', 57: '🌧️', 61: '🌦️', 63: '🌧️', 65: '🌧️', 66: '🌧️', 67: '🌧️', 71: '🌨️', 73: '🌨️',
        75: '❄️', 77: '❄️', 80: '🌧️', 81: '🌧️', 82: '⛈️', 85: '🌨️', 86: '❄️', 95: '⛈️', 96: '⛈️', 99: '⛈️'}

SUN = ('<circle cx="22" cy="18" r="8" fill="#fbbf24"/>'
       '<g stroke="#fbbf24" stroke-width="2.4" stroke-linecap="round">'
       '<path d="M22 3v4M22 29v4M7 18h4M33 18h4M11 7l3 3M30 26l3 3M33 7l-3 3M13 26l-3 3"/></g>')
CLOUD = ('<path d="M13 30h17a7 7 0 0 0 .5-14 9.5 9.5 0 0 0-18-2A6.5 6.5 0 0 0 13 30z" '
         'fill="#e6ebf2" stroke="#c9d3e0" stroke-width="2"/>')


def wicon(code):
    """按 WMO 天气代码画一个矢量图标。"""
    c = code or 0
    if c == 0:
        return '<svg viewBox="0 0 44 36" class="ic">%s</svg>' % SUN
    if c in (1, 2):
        return ('<svg viewBox="0 0 44 36" class="ic">'
                '<circle cx="15" cy="12" r="6.5" fill="#fbbf24"/>'
                '<g stroke="#fbbf24" stroke-width="2.2" stroke-linecap="round">'
                '<path d="M15 1v3M15 20v3M4 12h3M26 12h-3M8 5l2 2M22 19l2 2M22 5l-2 2"/></g>'
                '<path d="M16 32h15a6.5 6.5 0 0 0 0-13 9 9 0 0 0-16.5-1A6 6 0 0 0 16 32z" '
                'fill="#e6ebf2" stroke="#c9d3e0" stroke-width="2"/></svg>')
    if c == 3:
        return '<svg viewBox="0 0 44 36" class="ic">%s</svg>' % CLOUD
    if c in (45, 48):
        return ('<svg viewBox="0 0 44 36" class="ic">%s'
                '<g stroke="#c9d3e0" stroke-width="2.4" stroke-linecap="round">'
                '<path d="M8 34h28"/></g></svg>' % CLOUD)
    if c in (71, 73, 75, 77, 85, 86):
        return ('<svg viewBox="0 0 44 36" class="ic">%s'
                '<g stroke="#93c5fd" stroke-width="2.4" stroke-linecap="round">'
                '<path d="M15 34v5M22 34v5M29 34v5"/></g></svg>' % CLOUD)
    if c in (95, 96, 99):
        return ('<svg viewBox="0 0 44 36" class="ic">%s'
                '<path d="M23 32l-4 6h4l-2 5 7-8h-4l3-3z" fill="#f59e0b"/></svg>' % CLOUD)
    # 其余按降雨处理
    return ('<svg viewBox="0 0 44 36" class="ic">%s'
            '<g stroke="#60a5fa" stroke-width="2.6" stroke-linecap="round">'
            '<path d="M16 33l-2 5M23 33l-2 5M30 33l-2 5"/></g></svg>' % CLOUD)


CURRENCY_CN = {'JPY': '日元', 'KRW': '韩元', 'SGD': '新加坡元', 'THB': '泰铢', 'MYR': '林吉特',
               'IDR': '印尼盾', 'PHP': '比索', 'VND': '越南盾', 'KHR': '瑞尔', 'MMK': '缅元',
               'AED': '迪拉姆', 'QAR': '里亚尔', 'SAR': '里亚尔', 'INR': '卢比', 'TRY': '里拉',
               'ILS': '谢克尔', 'GBP': '英镑', 'EUR': '欧元', 'CHF': '瑞郎', 'SEK': '克朗',
               'RUB': '卢布', 'PLN': '兹罗提', 'USD': '美元', 'CAD': '加元', 'MXN': '比索',
               'BRL': '雷亚尔', 'ARS': '比索', 'AUD': '澳元', 'NZD': '新西兰元', 'EGP': '埃及镑',
               'ZAR': '兰特', 'KES': '先令', 'NGN': '奈拉', 'MAD': '迪拉姆', 'HKD': '港币',
               'MOP': '澳门元', 'TWD': '新台币', 'CNY': '人民币'}

CACHE_ADVS = []

EN = {'东京': 'Tokyo', '大阪': 'Osaka', '名古屋': 'Nagoya', '福冈': 'Fukuoka', '札幌': 'Sapporo',
      '首尔': 'Seoul', '釜山': 'Busan', '新加坡': 'Singapore', '曼谷': 'Bangkok', '清迈': 'Chiang Mai',
      '普吉': 'Phuket', '吉隆坡': 'Kuala Lumpur', '雅加达': 'Jakarta', '马尼拉': 'Manila', '河内': 'Hanoi',
      '胡志明': 'Ho Chi Minh City', '金边': 'Phnom Penh', '仰光': 'Yangon', '迪拜': 'Dubai',
      '阿布扎比': 'Abu Dhabi', '多哈': 'Doha', '利雅得': 'Riyadh', '新德里': 'New Delhi', '孟买': 'Mumbai',
      '伊斯坦布尔': 'Istanbul', '特拉维夫': 'Tel Aviv', '伦敦': 'London', '巴黎': 'Paris',
      '法兰克福': 'Frankfurt', '慕尼黑': 'Munich', '柏林': 'Berlin', '阿姆斯特丹': 'Amsterdam',
      '米兰': 'Milan', '罗马': 'Rome', '马德里': 'Madrid', '巴塞罗那': 'Barcelona', '苏黎世': 'Zurich',
      '维也纳': 'Vienna', '斯德哥尔摩': 'Stockholm', '莫斯科': 'Moscow', '华沙': 'Warsaw', '里斯本': 'Lisbon',
      '纽约': 'New York City', '洛杉矶': 'Los Angeles', '旧金山': 'San Francisco', '西雅图': 'Seattle',
      '芝加哥': 'Chicago', '休斯顿': 'Houston', '多伦多': 'Toronto', '温哥华': 'Vancouver',
      '墨西哥城': 'Mexico City', '圣保罗': 'Sao Paulo', '布宜诺斯艾利斯': 'Buenos Aires', '悉尼': 'Sydney',
      '墨尔本': 'Melbourne', '奥克兰': 'Auckland', '开罗': 'Cairo', '约翰内斯堡': 'Johannesburg',
      '内罗毕': 'Nairobi', '拉各斯': 'Lagos', '卡萨布兰卡': 'Casablanca', '香港': 'Hong Kong',
      '香港国际机场': 'Hong Kong', '澳门': 'Macau', '台北': 'Taipei', '北京': 'Beijing', '上海': 'Shanghai',
      '广州': 'Guangzhou', '深圳': 'Shenzhen', '天津': 'Tianjin', '成都': 'Chengdu', '杭州': 'Hangzhou',
      '南京': 'Nanjing', '武汉': 'Wuhan', '西安': 'Xian', '重庆': 'Chongqing', '厦门': 'Xiamen',
      '青岛': 'Qingdao', '昆明': 'Kunming', '乌鲁木齐': 'Urumqi'}

PHOTOS = os.path.join(BASE, 'photos')
BRAND_FILE = os.path.join(BASE, 'brand.json')
DEFAULT_BRAND = {'公司': '亨通商旅', '顾问': '小杨', '电话': '17502259237',
                 '标语': '商务出行 · 机票酒店签证一站式'}


def brand():
    if os.path.exists(BRAND_FILE):
        try:
            d = json.loads(io.open(BRAND_FILE, encoding='utf-8').read())
            b = dict(DEFAULT_BRAND)
            b.update({k: v for k, v in d.items() if v})
            return b
        except Exception:
            pass
    return dict(DEFAULT_BRAND)


def img_size(data):
    """读 JPEG/PNG 头拿到宽高，避免用太小的图。"""
    try:
        if data[:2] == b'\xff\xd8':
            i = 2
            while i < len(data) - 9:
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                    h = (data[i + 5] << 8) + data[i + 6]
                    w = (data[i + 7] << 8) + data[i + 8]
                    return w, h
                seglen = (data[i + 2] << 8) + data[i + 3]
                i += 2 + seglen
            return None
        if data[:8] == b'\x89PNG\r\n\x1a\n':
            w = int.from_bytes(data[16:20], 'big')
            h = int.from_bytes(data[20:24], 'big')
            return w, h
    except Exception:
        return None
    return None


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers=dict(UA))
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        raw = r.read()
    if raw[:2] == b'\x1f\x8b':
        import gzip
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    for enc in ('utf-8', 'gb18030'):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode('utf-8', 'replace')


def photo_for(city):
    """取一张城市实景照片：先用你自己放在 photos 目录里的同名片，没有再联网抓。"""
    os.makedirs(PHOTOS, exist_ok=True)
    slug = re.sub(r'\W+', '_', EN.get(city, city)).strip('_')
    for name in (city + '.jpg', city + '.jpeg', city + '.png', slug + '.jpg'):
        mine = os.path.join(PHOTOS, name)
        if os.path.exists(mine) and os.path.getsize(mine) > 20000:
            return mine
    local = os.path.join(PHOTOS, slug + '.jpg')
    if os.path.exists(local) and os.path.getsize(local) > 40000:
        return local
    name = EN.get(city, city)
    BAD = ('gettyimages', 'shutterstock', 'dreamstime', 'alamy', 'istockphoto', 'vecteezy',
           '123rf', 'depositphotos', 'adobe', 'freepik', 'logo', 'icon')
    GOOD = ('wallpaper', 'unsplash', 'pexels', 'pixabay', 'wikimedia', 'travel', 'photo',
            'upload', 'cdn', 'img', 'jpg', 'jpeg')
    seen, cands = set(), []
    for q in ('%s skyline night' % name, '%s skyline panorama' % name, '%s 城市 夜景' % city,
              '%s skyline' % name, '%s city' % name):
        try:
            h = fetch('https://cn.bing.com/images/search?q=%s&first=1&mkt=zh-CN' % urllib.parse.quote(q))
        except Exception:
            continue
        for u in re.findall(r'murl&quot;:&quot;(.*?)&quot;', h):
            u = u.replace('&amp;', '&').replace('\\u0026', '&').replace('\\/', '/')
            if u in seen:
                continue
            seen.add(u)
            low = u.lower()
            sc = 0
            if name.lower().split()[0] in low or city in u:
                sc += 4
            if any(g in low for g in GOOD):
                sc += 2
            if any(b in low for b in BAD):
                sc -= 8
            cands.append((sc, u))
    cands.sort(key=lambda x: -x[0])
    for sc, u in cands[:8]:
        if sc < 0:
            break
        try:
            req = urllib.request.Request(u, headers={'User-Agent': UA['User-Agent'], 'Referer': 'https://cn.bing.com/'})
            with urllib.request.urlopen(req, timeout=20, context=CTX) as r:
                data = r.read(5_000_000)
        except Exception:
            continue
        if len(data) < 80000:
            continue
        size = img_size(data)
        if not size:
            continue
        w, h = size
        if w < 1400 or h < 600:
            continue
        if not (1.35 <= w / float(h) <= 2.3):
            continue
        io.open(local, 'wb').write(data)
        return local
    return None


# ---------- 安全提醒 ----------
def advisories(pages=5):
    items = []
    urls = ['https://cs.mfa.gov.cn/aqtx/'] + ['https://cs.mfa.gov.cn/aqtx/index_%d.html' % i for i in range(1, pages)]
    for u in urls:
        try:
            h = fetch(u)
        except Exception:
            continue
        for m in re.finditer(r'<a href="(\.?\/?(\d{6})/t(\d{8})_\d+\.html)"[^>]*>([^<]{4,120})</a>', h):
            href, mon, day, title = m.group(1), m.group(2), m.group(3), m.group(4).strip()
            try:
                dt = datetime.date(int(day[:4]), int(day[4:6]), int(day[6:8]))
            except Exception:
                dt = None
            path = href.split('/')[-2] + '/' + href.split('/')[-1]
            items.append({'date': dt, 'title': title,
                          'url': 'https://cs.mfa.gov.cn/aqtx/' + path})
    seen, out = set(), []
    for it in items:
        if it['title'] in seen:
            continue
        seen.add(it['title'])
        out.append(it)
    return out


def match_advisories(advs, country, city):
    keys = [country]
    if country == '中国':
        return []
    hits = []
    for a in advs:
        t = a['title']
        if country in t or (len(city) >= 2 and city in t):
            hits.append(a)
    hits.sort(key=lambda x: (x['date'] or datetime.date(1900, 1, 1)), reverse=True)
    return hits[:3]


# ---------- 天气 ----------
def weather(lat, lon, start=None, days=7):
    q = {'latitude': lat, 'longitude': lon, 'timezone': 'auto',
         'daily': 'weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max'}
    days = min(max(days, 1), 16)
    if start:
        s = datetime.date.fromisoformat(start)
        limit = datetime.date.today() + datetime.timedelta(days=15)
        if s > limit:
            raise ValueError('start date beyond forecast horizon')
        e = min(s + datetime.timedelta(days=days - 1), limit)
        q['start_date'] = s.isoformat()
        q['end_date'] = e.isoformat()
    else:
        q['forecast_days'] = days
    url = 'https://api.open-meteo.com/v1/forecast?' + urllib.parse.urlencode(q)
    d = json.loads(fetch(url))
    tz_off = d.get('utc_offset_seconds', 0)
    daily = d['daily']
    rows = []
    for i, day in enumerate(daily['time']):
        rows.append({'date': day, 'code': daily['weather_code'][i],
                     'tmax': daily['temperature_2m_max'][i], 'tmin': daily['temperature_2m_min'][i],
                     'pop': (daily.get('precipitation_probability_max') or [None] * 99)[i]})
    return rows, tz_off


# ---------- 汇率 ----------
def fx(code):
    if code == 'CNY':
        return None
    try:
        d = json.loads(fetch('https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/cny.json'))
        return d.get('cny', {}).get(code.lower()), d.get('date')
    except Exception:
        try:
            d = json.loads(fetch('https://api.frankfurter.dev/v1/latest?base=CNY'))
            return d.get('rates', {}).get(code), d.get('date')
        except Exception:
            return None, None


# ---------- 渲染 ----------
def esc(s):
    return html.escape(str(s), quote=True)


def build_card(customer, city, dep_date, out_path):
    info = CITIES[city]
    lat, lon, country, cur, police = info
    advs = match_advisories(CACHE_ADVS, country, city)
    start = dep_date if dep_date else datetime.date.today().isoformat()
    wx_note, wx_fb = '', False
    try:
        wx, tz_off = weather(lat, lon, start, 7)
    except Exception:
        try:  # 出行日期超出 16 天预报范围时，退化为近期天气参考
            wx, tz_off = weather(lat, lon, None, 7)
            wx_fb = True
            wx_note = '<div class="wnote">出行日期超出 16 天预报范围，以下为该地近期天气参考，出发前 3 天请再确认一次。</div>'
        except Exception:
            wx, tz_off = [], None
    rate, rate_date = fx(cur)
    tz_h = None if tz_off is None else round(tz_off / 3600.0 - 8, 1)
    tz_txt = '与北京时间相同' if tz_h == 0 else ('比北京快 %g 小时' % tz_h if tz_h and tz_h > 0 else '比北京慢 %g 小时' % abs(tz_h or 0))

    # ---------- 安全提醒 ----------
    _ds = [a['date'] for a in CACHE_ADVS if a['date']]
    cover = ('已核查中国领事服务网 %s 至 %s 共 %d 条官方提醒' % (
        min(_ds).isoformat(), max(_ds).isoformat(), len(CACHE_ADVS))) if _ds else '未能联网核查官方提醒，请手动查看中国领事服务网'
    if country == '中国':
        adv_cls, adv_ico = 'ok', '✓'
        adv_head = '境内出行 · 无外交部安全提醒'
        adv_body = '重点提示：关注航班延误与目的地天气预警。'
    elif advs:
        adv_cls, adv_ico = 'warn', '!'
        adv_head = '外交部领事司 · 已就该国发布安全提醒'
        adv_body = '　'.join('「%s」' % esc(a['title']) for a in advs[:2])
    else:
        adv_cls, adv_ico = 'ok', '✓'
        adv_head = '核查范围内 · 无针对该国的安全提醒'
        adv_body = esc(cover) + '。'

    # ---------- 天气 ----------
    if wx:
        cells = ''
        for w in wx:
            ico = wicon(w['code'])
            tmax = round(w['tmax']) if w['tmax'] is not None else 0
            tmin = round(w['tmin']) if w['tmin'] is not None else 0
            pop = w['pop']
            pop_s = ('降水 %d%%' % pop) if isinstance(pop, (int, float)) else ''
            cells += ('<div class="wxcell"><div class="d">%s</div><div class="i">%s</div>'
                      '<div class="t">%d°<span>%d°</span></div><div class="p">%s</div></div>'
                      % (w['date'][5:], ico, tmax, tmin, pop_s or '&#160;'))
        wx_html = '<div class="wxrow">%s</div>%s' % (cells, wx_note)
    else:
        wx_html = '<div class="wxrow"><div class="wxcell empty">天气数据获取失败，出行前请再查一次</div></div>'

    # ---------- 汇率 / 时差 / 电话 ----------
    cur_cn = CURRENCY_CN.get(cur, cur)
    rate_txt = ('<b>%s</b> %s' % ('%.4g' % rate, cur_cn)) if rate else '<b>—</b>'
    rate_cls = ' long' if len(cur_cn) >= 4 else ''
    tz_html = esc(tz_txt if tz_off is not None else '—')

    dep_txt = dep_date or '待定'
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    bd = brand()
    ph = photo_for(city)
    ph_style = ("background-image:url('file:///%s');" % ph.replace('\\', '/')) if ph else                'background:linear-gradient(135deg,#0f2350,#1b3a7a 60%,#2b5fa8);'
    en_name = EN.get(city, city).upper()

    doc = u"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>%s · %s 出行提示</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;padding:0;width:1080px;background:#ffffff;
  font:400 16px/1.55 "Microsoft YaHei","PingFang SC",-apple-system,"Segoe UI",sans-serif;color:#0f172a}
.page{width:1080px;overflow:hidden}
/* hero */
.hero{position:relative;height:430px;overflow:hidden;background:#0b1220}
.photo{position:absolute;inset:0;background-size:cover;background-position:center;
  transform:scale(1.02);${PH}}
.shade{position:absolute;inset:0;background:linear-gradient(180deg,rgba(6,12,24,.72) 0%,rgba(6,12,24,.18) 38%,rgba(6,12,24,.86) 100%)}
.hero .top{position:absolute;left:56px;top:44px;color:#fff}
.hero .brand{font-size:26px;font-weight:700;letter-spacing:2px}
.hero .brand em{font-style:normal;display:inline-block;width:34px;height:34px;line-height:34px;text-align:center;
  border-radius:9px;background:#e7b34a;color:#0b1220;margin-right:12px;font-size:19px}
.hero .slogan{margin-top:8px;font-size:15px;color:rgba(255,255,255,.72);letter-spacing:1px}
.hero .city{position:absolute;left:56px;bottom:96px;color:#fff}
.hero .cn{font-size:64px;font-weight:800;line-height:1.05;letter-spacing:2px;text-shadow:0 4px 24px rgba(0,0,0,.35)}
.hero .en{margin-top:10px;font-size:19px;letter-spacing:4px;color:rgba(255,255,255,.82)}
.hero .tags{position:absolute;left:56px;bottom:44px;display:flex;gap:12px}
.hero .tag{padding:7px 16px;border-radius:99px;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.3);
  color:#fff;font-size:15px;backdrop-filter:blur(4px)}
/* 安全提醒 */
.strip{display:flex;gap:18px;align-items:flex-start;padding:24px 56px;font-size:17px;line-height:1.5}
.strip .ico{flex:0 0 40px;width:40px;height:40px;border-radius:50%;display:flex;align-items:center;justify-content:center;
  font-weight:800;font-size:22px}
.strip.ok{background:#f2f9f3;border-bottom:1px solid #e3efe6;color:#1d4630}
.strip.ok .ico{background:#d9efdf;color:#177a45}
.strip.warn{background:#fff6ec;border-bottom:1px solid #f8e3c9;color:#7a4212}
.strip.warn .ico{background:#ffd9a8;color:#b5560b}
.strip .st{font-weight:700;font-size:18px}
.strip .sl{margin-top:4px;font-size:15.5px;opacity:.86}
/* 通用分区 */
.sect{padding:30px 56px 0}
.sh{display:flex;align-items:center;gap:12px;font-size:20px;font-weight:700;color:#0f172a;margin-bottom:18px}
.sh:before{content:"";width:5px;height:22px;border-radius:3px;background:#2b7cff}
.sh small{font-weight:400;font-size:14px;color:#8492a6;letter-spacing:.5px}
/* 天气 */
.wxrow{display:flex;gap:10px}
.wxcell{flex:1;border:1px solid #e6ebf2;border-radius:14px;padding:14px 6px;text-align:center;background:#fbfcfe}
.wxcell.empty{flex:1;padding:26px 10px;color:#8492a6;font-size:15px}
.wxcell .d{font-size:13.5px;color:#64748b}
.wxcell .i{height:44px;display:flex;align-items:center;justify-content:center}
.ic{width:44px;height:36px;display:block}
.wxcell .t{font-size:20px;font-weight:700;color:#0f172a}
.wxcell .t span{font-size:14px;font-weight:400;color:#94a3b8;margin-left:3px}
.wxcell .p{font-size:12.5px;color:#7c8ba1;margin-top:3px}
.wnote{margin-top:12px;font-size:13.5px;color:#94a3b8}
/* 三宫格 */
.trio{display:flex;gap:14px;padding:26px 56px 0}
.tbox{flex:1;background:#0b1220;border-radius:16px;padding:20px 22px;color:#fff}
.tbox .k{font-size:13.5px;color:rgba(255,255,255,.6);letter-spacing:1px}
.tbox .v{margin-top:8px;font-size:24px;font-weight:700;line-height:1.25;white-space:nowrap}
.tbox.long .v{font-size:21px}
.tbox .v b{color:#e7b34a;font-size:28px}
.tbox .v em{font-style:normal;font-size:15px;color:rgba(255,255,255,.7)}
.tbox.lite{background:#f4f7fb;color:#0f172a}
.tbox.lite .k{color:#8492a6}
.tbox.lite .v{font-size:22px}
/* 贴士 */
ul.tips{margin:0;padding:0 0 0 4px;list-style:none}
ul.tips li{position:relative;padding-left:26px;font-size:16px;line-height:1.75;color:#334155}
ul.tips li:before{content:"";position:absolute;left:6px;top:11px;width:7px;height:7px;border-radius:50%;background:#2b7cff}
/* 页脚 */
.foot{margin-top:34px;padding:26px 56px 30px;background:#0b1220;color:#fff;display:flex;justify-content:space-between;align-items:center}
.foot .who{font-size:22px;font-weight:700}
.foot .who small{display:block;font-weight:400;font-size:14px;color:rgba(255,255,255,.6);margin-top:6px;letter-spacing:.5px}
.foot .tel{text-align:right;font-size:15px;color:rgba(255,255,255,.75);line-height:1.7}
.foot .tel b{display:block;font-size:26px;color:#e7b34a;letter-spacing:1px}
.legal{padding:14px 56px;font-size:11.5px;color:#9aa7b8;line-height:1.6;background:#fff}
</style></head><body><div class="page">
<div class="hero">
  <div class="photo" style="__PHSTYLE__"></div><div class="shade"></div>
  <div class="top"><div class="brand"><em>亨</em>__COMPANY__</div><div class="slogan">__SLOGAN__</div></div>
  <div class="city"><div class="cn">__CITY__</div><div class="en">__EN__ · __COUNTRY__</div></div>
  <div class="tags"><span class="tag">出发日期 __DEP__</span><span class="tag">__CUST__ 出行提示</span></div>
</div>
<div class="strip __ADVCLS__"><div class="ico">__ADVICO__</div>
  <div><div class="st">__ADVHEAD__</div><div class="sl">__ADVBODY__</div></div></div>
<div class="sect"><div class="sh">__WXHEAD__<small>__WXTITLE__</small></div>__WX__</div>
<div class="trio">
  <div class="tbox__RATECLS__"><div class="k">汇率参考</div><div class="v">1 元 ≈ __RATE__</div></div>
  <div class="tbox lite"><div class="k">与北京时间</div><div class="v">__TZ__</div></div>
  <div class="tbox lite"><div class="k">当地报警 / 急救</div><div class="v">__POLICE__</div></div>
</div>
<div class="sect"><div class="sh">出行贴士</div>
  <ul class="tips">__TIPS__</ul></div>
<div class="foot">
  <div class="who">__CONSULT__ · 您的差旅顾问<small>__SLOGAN__</small></div>
  <div class="tel">微信 / 电话<b>__PHONE__</b>24 小时响应 · 全球领保 +86-10-12308</div>
</div>
<div class="legal">数据来源：中国领事服务网（cs.mfa.gov.cn）安全提醒 · Open-Meteo 天气预报 · currency-api 汇率。天气与汇率为生成时实时抓取，仅供行程参考，最终以官方公告与航司通知为准。　生成时间 __NOW__　｜　__COVER__。</div>
</div></body></html>"""

    tips = [
        '护照有效期至少 6 个月，签证页与入境章拍照留底，出境前再核一遍姓名拼写。',
        '建议购买含医疗、航班延误与行李丢失的商务旅行保险，境外出险不占额度。',
        '国际航班提前 3 小时到机场，提前 48 小时确认航班状态；酒店确认单与邀请函存电子版备查。',
    ]
    if country == '中国':
        tips = ['身份证与登机证件随身，行程单与酒店确认单存电子版。',
                '国内航班提前 90 分钟到机场，注意行李额与锂电池规定。',
                '如需开具行程单或报销凭证，出发前告知我预留。']
    tips_html = ''.join('<li>%s</li>' % esc(t) for t in tips)

    rep = {
        '__PHSTYLE__': ph_style, '__COMPANY__': esc(bd['公司']), '__SLOGAN__': esc(bd['标语']),
        '__CITY__': esc(city), '__EN__': esc(en_name), '__COUNTRY__': esc(country),
        '__DEP__': esc(dep_txt), '__CUST__': esc(customer or '客户'),
        '__ADVCLS__': adv_cls, '__ADVICO__': adv_ico, '__ADVHEAD__': esc(adv_head),
        '__ADVBODY__': adv_body, '__WX__': wx_html,
        '__WXTITLE__': (esc('（出发前 3 天再更新）') if wx_fb else (esc('（%s 起）' % start) if wx else '')),
        '__WXHEAD__': ('近期天气参考' if wx_fb else '未来 %d 天天气' % (len(wx) or 7)),
        '__RATE__': rate_txt, '__RATECLS__': rate_cls, '__TZ__': tz_html, '__POLICE__': esc(police),
        '__TIPS__': tips_html, '__CONSULT__': esc(bd['顾问']), '__PHONE__': esc(bd['电话']),
        '__NOW__': esc(now), '__COVER__': esc(cover),
    }
    for k, v in rep.items():
        doc = doc.replace(k, v)
    doc = doc.replace('${PH}', '')

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    io.open(out_path, 'w', encoding='utf-8').write(doc)
    return out_path


def safe(s):
    return re.sub(r'[\\/:*?"<>|\s]+', '_', s or '客户')


def normalize_date(s):
    """把 2027年2月10号 / 2027.2.10 / 2027/2/10 统一成 2027-02-10。"""
    if not s:
        return ''
    t = re.sub(r'[年月号\s]', '-', s.strip())
    t = t.replace('日', '').replace('.', '-').replace('/', '-')
    t = re.sub(r'-+', '-', t).strip('-')
    m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})$', t)
    if m:
        try:
            return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return s
    return s


EDGE_PATHS = [
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
]


def crop_png(png_path, pad=0):
    """裁掉底部多余的空白，让发出去的图干净。"""
    pscript = r'''
Add-Type -AssemblyName System.Drawing
$src = [System.Drawing.Bitmap]::FromFile($env:CROP_IMG)
$w = $src.Width; $h = $src.Height
$bg = $src.GetPixel(4, $h - 4)
$bottom = $h
for ($y = $h - 1; $y -gt 10; $y--) {
    $hit = $false
    for ($x = 4; $x -lt $w - 4; $x += 6) {
        $c = $src.GetPixel($x, $y)
        if ([Math]::Abs($c.R - $bg.R) + [Math]::Abs($c.G - $bg.G) + [Math]::Abs($c.B - $bg.B) -gt 24) { $hit = $true; break }
    }
    if ($hit) { $bottom = [Math]::Min($h, $y + $env:CROP_PAD); break }
}
if ($bottom -lt $h) {
    $rect = New-Object System.Drawing.Rectangle 0, 0, $w, $bottom
    $crop = $src.Clone($rect, $src.PixelFormat)
    $src.Dispose()
    $crop.Save($env:CROP_IMG, [System.Drawing.Imaging.ImageFormat]::Png)
    $crop.Dispose()
    Write-Output ("CROPPED " + $w + "x" + $bottom)
} else { $src.Dispose(); Write-Output 'NOCROP' }
'''
    import subprocess
    p = os.path.join(BASE, '_crop.ps1')
    io.open(p, 'w', encoding='utf-8-sig').write(pscript)
    env = dict(os.environ)
    env['CROP_IMG'] = png_path
    env['CROP_PAD'] = str(int(pad))
    try:
        r = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-STA', '-File', p],
                           capture_output=True, text=True, encoding='utf-8', errors='replace', env=env, timeout=120)
        return (r.stdout or '').strip()
    except Exception:
        return ''
    finally:
        try:
            os.remove(p)
        except Exception:
            pass


def export_png(html_path, png_path=None):
    """用浏览器无头模式把卡片截成图片（1080 宽竖版），微信可直接发送。"""
    png_path = png_path or (os.path.splitext(html_path)[0] + '.png')
    exe = next((p for p in EDGE_PATHS if os.path.exists(p)), None)
    if not exe:
        return None
    import subprocess
    uri = urllib.parse.urljoin('file:', urllib.request.pathname2url(os.path.abspath(html_path)))
    cmd = [exe, '--headless=new', '--disable-gpu', '--hide-scrollbars', '--hide-scrollbars',
           '--force-device-scale-factor=1.5', '--window-size=1080,1720',
           '--screenshot=' + png_path, uri]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    except Exception:
        return None
    if not os.path.exists(png_path):
        return None
    crop_png(png_path, pad=0)
    return png_path


def run(customer, city, dep_date, open_after=True):
    dep_date = normalize_date(dep_date)
    if city not in CITIES:
        cands = [c for c in CITIES if city and (city in c or c in city)]
        if cands:
            city = cands[0]
        else:
            raise SystemExit('未收录城市：%s。可用城市见 CITIES 列表，或告诉我加进去。' % city)
    out = os.path.join(OUTDIR, '%s_%s_%s.html' % (safe(customer), city, dep_date or datetime.date.today().isoformat()))
    p = build_card(customer, city, dep_date, out)
    png = export_png(p)
    print('已生成：' + p)
    if png:
        print('微信图片：' + png)
    if open_after:
        os.startfile(png or p)
    return p


if __name__ == '__main__':
    os.makedirs(CACHE, exist_ok=True)
    print('正在拉取中国领事服务网安全提醒 ...')
    try:
        CACHE_ADVS = advisories()
        print('  已获取 %d 条提醒' % len(CACHE_ADVS))
    except Exception as e:
        CACHE_ADVS = []
        print('  获取失败：%s（卡片将标注暂无提醒）' % e)

    args = [a for a in sys.argv[1:] if a.strip()]
    if args and args[0] == '--batch':
        import csv
        path = args[1] if len(args) > 1 else os.path.join(BASE, '客户名单.csv')
        with io.open(path, encoding='utf-8-sig') as f:
            for row in csv.DictReader(f):
                try:
                    run(row.get('客户') or '', (row.get('城市') or '').strip(), (row.get('日期') or '').strip(), open_after=False)
                except Exception as e:
                    print('  跳过 %s：%s' % (row, e))
        sys.exit(0)

    if len(args) >= 2:
        run(args[0], args[1], args[2] if len(args) > 2 else '')
    else:
        print('\n=== 客户出行提示卡 ===')
        customer = input('客户称呼（可留空）：').strip()
        city = input('目的地城市（如 东京 / 法兰克福 / 迪拜）：').strip()
        dep = input('出发日期（YYYY-MM-DD，可留空）：').strip()
        run(customer, city, dep)
