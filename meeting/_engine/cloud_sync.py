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

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

HERE = os.path.dirname(os.path.abspath(__file__))          # meeting/_engine
REPO = os.path.dirname(os.path.dirname(HERE))              # 仓库根
MEETING = os.path.join(REPO, 'meeting')
VAULT = os.path.join(MEETING, 'vault.bin')
DATA_OUT = os.path.join(MEETING, 'data')
STATE = os.path.join(MEETING, '_state')


def log(m):
    print(m, flush=True)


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
    files = decrypt_vault(pw)
    log('已解开名单：%s' % ', '.join(files))

    work = tempfile.mkdtemp(prefix='meeting-')
    for name, content in files.items():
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
