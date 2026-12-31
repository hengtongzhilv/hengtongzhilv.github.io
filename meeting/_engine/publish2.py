# -*- coding: utf-8 -*-
"""发布会议看板到网站：把 项目\\*.csv 加密成前端可以解密的数据。

用法：
    python publish2.py                      # 更新所有已有项目的航班数据
    python publish2.py --new 会议名称        # 新建一个会议（生成 8 位密钥 + csv 模板）
    python publish2.py --list               # 看现有会议和密钥

产出：
    site2\\data\\index.json          公开：会议名、人数、更新时间
    site2\\data\\<id>.json          密文：AES-GCM 加密，密钥由 8 位密码派生
    会议密钥.txt                     本地保存，别外传、别提交到 GitHub

加密说明：
    密钥用 PBKDF2-SHA256（26 万次迭代）派生 256 位 AES 密钥，数据本体用 AES-GCM 加密。
    没有 8 位密钥，任何人拿到 site2 目录里的文件也解不开。
"""
import base64
import csv
import glob
import json
import os
import re
import secrets
import sys
from datetime import datetime

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

BASE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.join(BASE, '项目')
SITE = os.path.join(BASE, 'site2')
# 云端（GitHub Actions）可用环境变量把输出与状态指到仓库目录
DATA = os.environ.get('MEETING_DATA_DIR') or os.path.join(SITE, 'data')
KEYS = os.path.join(BASE, '会议密钥.txt')
STATE_DIR = os.environ.get('PROJ_STATE_DIR') or os.path.join(BASE, 'data', 'proj_state')
ITER = 260000
KEY_CHARS = '23456789ABCDEFGHJKMNPQRSTUVWXYZ'

sys.path.insert(0, BASE)
import project as P  # noqa: E402

TPL = '姓名,航班号,出发地,目的地,计划起飞,计划到达,备注\n'


def load_keys():
    reg = {}
    if os.path.exists(KEYS):
        for line in open(KEYS, 'r', encoding='utf-8'):
            parts = line.strip().split('|')
            if len(parts) >= 3:
                reg[parts[0]] = {'key': parts[1], 'id': parts[2],
                                 'salt': parts[3] if len(parts) > 3 else None,
                                 'iter': int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else ITER}
    return reg


def save_keys(reg):
    if os.path.exists(KEYS):
        os.system('attrib -h -r -s "%s" >nul' % KEYS)
    with open(KEYS, 'w', encoding='utf-8') as f:
        for name, v in reg.items():
            f.write('%s|%s|%s|%s|%s\n' % (name, v['key'], v['id'],
                                          v.get('salt') or '', v.get('iter') or ITER))


def new_id(reg):
    used = {v['id'] for v in reg.values()}
    while True:
        i = secrets.token_hex(4)
        if i not in used:
            return i


def new_key(reg):
    """8 位大写字母+数字，去掉 0/O/1/I/L 这类容易看错的字符"""
    used = {v['key'] for v in reg.values()}
    while True:
        k = ''.join(secrets.choice(KEY_CHARS) for _ in range(8))
        if k not in used:
            return k


def norm(s):
    """会议名规范化：全角转半角、转小写、去掉所有空白。前后端必须一致"""
    import unicodedata
    return ''.join(unicodedata.normalize('NFKC', s or '').split()).lower()


def name_hash(s):
    import hashlib
    return hashlib.sha256(norm(s).encode('utf-8')).hexdigest()[:24]


def derive(secret, salt, iters=ITER):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iters)
    return kdf.derive(secret.encode('utf-8'))


def mask_name(n):
    """历史遗留的姓名打码，现按用户要求取消脱敏，姓名原样展示。"""
    n = (n or '').strip()
    return n or '（未填）'


def build_one(name, meta, reg, snap=None):
    path = os.path.join(PROJ, name + '.csv')
    if not os.path.exists(path):
        print('  ! 找不到 %s' % path)
        return None
    with open(path, 'r', encoding='utf-8-sig') as f:
        rows = [r for r in csv.DictReader(f) if any((v or '').strip() for v in r.values())]
    print('  %d 人，拉取航班快照…' % len(rows))
    if snap is None:                       # 同一次发布多个会议时共用一份快照，省 OpenSky 额度
        snap = P.snapshot()
    print('  全球在飞 %d 架，匹配中…' % len(snap))

    os.makedirs(STATE_DIR, exist_ok=True)
    spath = os.path.join(STATE_DIR, meta['id'] + '.json')
    st = json.load(open(spath, 'r', encoding='utf-8')) if os.path.exists(spath) else {}

    items = []
    plain = []          # 无姓名清单（航班号+城市+计划时刻），给云端算位置用
    for ridx, r in enumerate(rows, 1):
        rid = '%02d' % ridx
        if P.is_train(r.get('航班号')):
            P.enrich_train(r)     # 火车只填车次时，自动补站名与图定时刻
        pos = {}
        code, txt, lvl, detail = P.status_of(r, snap, st, pos)
        dep_city = (r.get('出发地') or '').strip()
        arr_city = (r.get('目的地') or '').strip()
        ckey = P.city_key(dep_city)
        wxi = P.wx_full(P.CITIES[ckey][0], P.CITIES[ckey][1]) if ckey in P.CITIES else None
        akey = P.city_key(arr_city)
        awx = P.wx_full(P.CITIES[akey][0], P.CITIES[akey][1]) if akey in P.CITIES else None
        wlvl = wxi['lvl'] if wxi else 0
        HOT = ('flying', 'wait', 'late_dep', 'loop', 'train')
        wlvl_eff = wlvl if code in HOT else 0
        if wlvl_eff >= 2:
            note = '关注发车延误' if P.is_train(r.get('航班号') or '') else '关注起飞延误'
            detail.append('%s%s，%s' % (ckey, wxi['txt'] if wxi else '', note))
        vip = (r.get('VIP') or '').strip().upper()
        dep_t = (r.get('计划起飞') or '').strip()
        day = ''
        m = re.search(r'(\d{4}[-/])?(\d{1,2})[-/](\d{1,2})', dep_t)
        if m:
            day = ('%s%s-%s' % (m.group(1) or '', m.group(2).zfill(2), m.group(3).zfill(2))).replace('/', '-')
        plain.append({'r': rid, 'f': (r.get('航班号') or '').strip(),
                      'd': dep_city, 'a': arr_city, 'sd': dep_t,
                      'sa': (r.get('计划到达') or '').strip(),
                      'vip': 1 if vip not in ('', '0', '否', 'N', 'NO') else 0})
        items.append({'r': rid, 'name': mask_name(r.get('姓名')), 'flight': (r.get('航班号') or '').strip(),
                      'dep': dep_city or '—', 'arr': arr_city or '—',
                      'dep_t': dep_t,
                      'arr_t': (r.get('计划到达') or '').strip(),
                      'note': (r.get('备注') or '').strip(),
                      # 天气只作"留意"标记（封顶 1），否则同城出发的航班会集体飘红
                      'code': code, 'txt': txt, 'lvl': max(lvl, min(wlvl_eff, 1)),
                      'detail': ' · '.join([d for d in detail if d]),
                      'vip': 1 if vip not in ('', '0', '否', 'N', 'NO') else 0,
                      'day': day,
                      'train': 1 if P.is_train(r.get('航班号') or '') else 0,
                      'pos': pos,
                      'wx': ({'city': ckey, 'txt': wxi['txt'], 't': wxi['t']} if wxi else None),
                      'dwx': ({'city': akey, 'txt': awx['txt'], 't': awx['t']} if awx else None)})
    json.dump(st, open(spath, 'w', encoding='utf-8'), ensure_ascii=False)

    # 重点嘉宾置顶 → 异常次之 → 其余按起飞时间
    items.sort(key=lambda x: (-x['vip'], -x['lvl'], x['dep_t'] or '9'))
    payload = {'name': name, 'generated': datetime.now().strftime('%m-%d %H:%M'), 'items': items}
    stats = {
        'total': len(items),
        'confirmed': sum(1 for i in items if i['flight'] and i['dep'] != '—' and i['arr'] != '—'
                         and (i['dep_t'] or i['arr_t'])),
        'flying': sum(1 for i in items if i['code'] in ('flying', 'loop')),
        'landed': sum(1 for i in items if i['code'] == 'landed'),
        'waiting': sum(1 for i in items if i['code'] == 'wait'),
        'late': sum(1 for i in items if i['lvl'] >= 2 and i['code'] in ('late_dep', 'loop', 'flying', 'train')),
        'train': sum(1 for i in items if i['train']),
        'vip': sum(1 for i in items if i['vip']),
    }
    payload = {'name': name, 'generated': datetime.now().strftime('%m-%d %H:%M'),
               'stats': stats, 'items': items}
    raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')

    salt = base64.b64decode(meta['salt'])
    key = derive(meta['key'], salt, meta['iter'])
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, raw, meta['id'].encode())
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, meta['id'] + '.json'), 'w', encoding='utf-8') as f:
        json.dump({'ct': base64.b64encode(nonce + ct).decode()}, f)

    flying = stats['flying']
    alert = stats['late']
    print('  ✓ %s：%d 人（重点 %d），在飞 %d，已落地 %d，待起飞 %d，异常 %d'
          % (name, len(items), stats['vip'], flying, stats['landed'], stats['waiting'], alert))
    return {'n': len(items), 'flying': flying, 'alert': alert, 'plain': plain}


def publish_all():
    reg = load_keys()
    files = sorted(glob.glob(os.path.join(PROJ, '*.csv')))
    print('拉取一次全球快照，供所有会议共用…')
    snap = P.snapshot()
    out = []
    plain_all = {}       # 每场会议的无姓名清单，单独存一份给云端
    for f in files:
        name = os.path.splitext(os.path.basename(f))[0]
        if name not in reg:
            print('  跳过未登记的会议：%s（用 --new 建立）' % name)
            continue
        meta = reg[name]
        if not meta.get('salt'):
            meta['salt'] = base64.b64encode(secrets.token_bytes(16)).decode()
        meta.setdefault('iter', ITER)
        print('■ %s' % name)
        st = build_one(name, meta, reg, snap)
        if not st:
            continue
        out.append({'h': name_hash(name), 'id': meta['id'], 'salt': meta['salt'],
                    'iter': meta['iter'], 'updated': datetime.now().strftime('%m-%d %H:%M')})
        plain_all[meta['id']] = st.get('plain') or []
    # 保留已有 meta（salt/iter/key），写回
    save_keys(reg)
    os.makedirs(DATA, exist_ok=True)
    # 无姓名清单：云端靠它知道"要盯哪几个航班"，里面没有一个人名
    with open(os.path.join(DATA, 'flights.json'), 'w', encoding='utf-8') as f:
        json.dump({'updated': datetime.now().strftime('%Y-%m-%d %H:%M'),
                   'meetings': plain_all}, f, ensure_ascii=False, indent=1)
    idx = {'updated': datetime.now().strftime('%Y-%m-%d %H:%M'), 'projects': out}
    with open(os.path.join(DATA, 'index.json'), 'w', encoding='utf-8') as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    print('\n索引已更新：%d 个会议' % len(out))


def new_project(name):
    reg = load_keys()
    if name in reg:
        print('已存在：%s，密钥 %s' % (name, reg[name]['key']))
        return
    os.makedirs(PROJ, exist_ok=True)
    path = os.path.join(PROJ, name + '.csv')
    if not os.path.exists(path):
        with open(path, 'w', encoding='utf-8-sig') as f:
            f.write(TPL)
        print('已生成模板：%s' % path)
    reg[name] = {'key': new_key(reg), 'id': new_id(reg),
                 'salt': base64.b64encode(secrets.token_bytes(16)).decode(), 'iter': ITER}
    save_keys(reg)
    print('\n会议：%s' % name)
    print('密钥：%s   ← 发给客户的就这个' % reg[name]['key'])
    print('入口：https://hengtongzhilv.github.io/meeting/#/p/%s' % reg[name]['id'])


def main():
    a = sys.argv[1:]
    if a and a[0] == '--new':
        if len(a) < 2:
            print('用法：python publish2.py --new 会议名称')
            return
        new_project(a[1])
        return
    if a and a[0] == '--list':
        reg = load_keys()
        if not reg:
            print('还没有会议。用 --new 建一个。')
        for name, v in reg.items():
            print('%-24s 密钥 %s  入口 #/p/%s' % (name, v['key'], v['id']))
        return
    publish_all()


if __name__ == '__main__':
    main()
