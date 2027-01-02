# -*- coding: utf-8 -*-
"""在 GitHub Actions 里跑：解开密文 → 抓航班 → 重新加密 → 写回仓库 meeting/data。

环境变量：
    MEETING_VAULT_KEY   主密码（GitHub Secrets）
"""
import base64
import glob
import json
import os
import shutil
import sys
import tempfile
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

HERE = os.path.dirname(os.path.abspath(__file__))          # meeting/_engine
REPO = os.path.dirname(os.path.dirname(HERE))              # 仓库根
MEETING = os.path.join(REPO, 'meeting')
VAULT = os.path.join(MEETING, 'vault.bin')
DATA_OUT = os.path.join(MEETING, 'data')
STATE = os.path.join(MEETING, '_state')

# 关键：GitHub 的机器是 UTC，而名单里的计划时间全是中国时间。
# 不把进程时区改成北京时间，状态判定会整体错 8 小时（把下午的航班当成凌晨已落地）。
os.environ['TZ'] = 'Asia/Shanghai'
try:
    time.tzset()
except Exception:  # noqa: BLE001   Windows 没有 tzset，但本机本来就是北京时间
    pass


def log(m):
    print(m, flush=True)


MIN_INTERVAL = int(os.environ.get('MEETING_MIN_INTERVAL', '600'))   # 秒，默认 10 分钟
DAILY_CAP = int(os.environ.get('MEETING_DAILY_CAP', '900'))        # 每天最多抓这次数
USAGE = None


def usage_load():
    """读/累计 OpenSky 用量。匿名额度约 400 credits/天，一次全量快照约 4 credits。"""
    global USAGE
    p = os.path.join(STATE, 'usage.json')
    try:
        USAGE = json.load(open(p, encoding='utf-8'))
    except Exception:  # noqa: BLE001
        USAGE = {}
    today = time.strftime('%Y-%m-%d', time.gmtime())
    if USAGE.get('day') != today:
        USAGE = {'day': today, 'count': 0, 'last_ts': 0}
    return USAGE


def usage_save():
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, 'usage.json'), 'w', encoding='utf-8') as f:
        json.dump(USAGE, f, ensure_ascii=False)


def last_publish_age():
    """离上一次真正落盘过了多少秒——直接看数据文件自己的 updated，不信 _state 里的记录。

    2027-01-02 排障：_state/usage.json、last_write.txt 这两个"节流记录"在一些轮次里没进仓库
    （被 reset / 没提交），于是每轮都当"从没落过盘"，4 分钟就落一次 → 一小时 15 次推送 →
    把 Pages 每小时 10 次的构建配额吃穿，CDN 于是长期吐旧页面。落盘时间必须从数据本身读。
    """
    p = os.path.join(DATA_OUT, 'index.json')
    try:
        with open(p, encoding='utf-8') as f:
            t = json.load(f).get('updated') or ''
        from datetime import datetime as _dt
        gap = (datetime.now() - _dt.strptime(t, '%Y-%m-%d %H:%M')).total_seconds()
        return gap if gap >= 0 else 1e9
    except Exception:  # noqa: BLE001
        return 1e9


def should_fetch(u):
    now = time.time()
    gap = now - float(u.get('last_ts') or 0)
    if gap < MIN_INTERVAL:
        log('距上次抓取 %d 秒，未满 %d 秒，本轮跳过（省 OpenSky 额度）'
            % (gap, MIN_INTERVAL))
        return False
    # 二道闸：以线上数据文件的落盘时间为准，防止记录文件丢失后疯狂重推
    age = last_publish_age()
    if age < MIN_INTERVAL:
        log('距上次落盘 %d 秒，未满 %d 秒，本轮不写盘（不出新提交、不触发 Pages 构建）'
            % (age, MIN_INTERVAL))
        return False
    # 天花板：匿名 400 credits/天、注册账号 4000/天，一次全量 4 credits
    if int(u.get('count') or 0) >= DAILY_CAP:
        log('今日已抓 %d 次，达到自设上限，本轮跳过' % u['count'])
        return False
    return True


def decrypt_vault(pw):
    blob = json.load(open(VAULT, 'r', encoding='utf-8'))
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32,
                     salt=base64.b64decode(blob['salt']), iterations=blob['iter'])
    key = kdf.derive(pw.encode())
    raw = AESGCM(key).decrypt(base64.b64decode(blob['nonce']),
                              base64.b64decode(blob['ct']), b'meeting-vault')
    return json.loads(raw.decode('utf-8'))['files']


def main():
    pw = (os.environ.get('MEETING_VAULT_KEY') or '').strip()
    if not pw:
        log('没有 MEETING_VAULT_KEY，退出')
        return 1
    os.makedirs(STATE, exist_ok=True)
    u = usage_load()
    if not should_fetch(u):
        return 0
    files = decrypt_vault(pw)
    log('已解开名单：%s' % ', '.join([k for k in files if not k.startswith('_')]))

    # 密文里可能带 API 凭证（OpenSky OAuth2）。环境里已有就不覆盖。
    if '_env.json' in files:
        try:
            env = json.loads(files['_env.json'])
        except Exception:  # noqa: BLE001
            env = {}
        got = []
        for k, v in env.items():
            if v and not os.environ.get(k):
                os.environ[k] = v
                got.append(k)
        log('已载入 API 凭证：%s' % (', '.join(got) if got else '环境里已有，不覆盖'))

    work = tempfile.mkdtemp(prefix='meeting-')
    for name, content in files.items():
        if name.startswith('_'):
            continue
        dest = os.path.join(work, name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, 'w', encoding='utf-8') as f:
            f.write(content)
    for f in glob.glob(os.path.join(HERE, '*.py')):
        if os.path.basename(f) != 'cloud_sync.py':
            shutil.copy2(f, os.path.join(work, os.path.basename(f)))
    os.makedirs(os.path.join(work, 'site2', 'data'), exist_ok=True)
    os.makedirs(STATE, exist_ok=True)

    os.environ['MEETING_DATA_DIR'] = os.path.join(work, 'site2', 'data')
    os.environ['PROJ_STATE_DIR'] = STATE
    sys.path.insert(0, work)
    os.chdir(work)

    import project as Pj
    snap = Pj.snapshot()                 # 全场只拉这一次，所有会议共用
    if not snap:
        log('航班快照为空（被限流或没网），本轮跳过，保留上次数据')
        return 0
    log('全球在飞 %d 架' % len(snap))
    u['last_ts'] = time.time()
    u['count'] = int(u.get('count') or 0) + 1
    usage_save()

    import publish2 as P
    P.publish_all()

    # 把生成的数据文件搬回仓库
    os.makedirs(DATA_OUT, exist_ok=True)
    n = 0
    for f in glob.glob(os.path.join(work, 'site2', 'data', '*.json')):
        shutil.copy2(f, os.path.join(DATA_OUT, os.path.basename(f)))
        n += 1
    log('已写回 %d 个数据文件到 meeting/data/' % n)
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
