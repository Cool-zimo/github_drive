#!/usr/bin/env python3
"""LAN Chat Server · 多进程 + 终端管理界面（Python 3.8+，零第三方依赖）

架构（控制面 / 数据面分离）：
    ┌──────────────── Master（控制面）────────────────┐
    │ 监听 socket · 状态权威 · 路由决策 · 终端管理界面  │
    │ 在线设备 / 群 / 连接记录 / 统计 / 日志 / 持久化   │
    └───────▲───────────────────────▼────────────────┘
        in_q (事件)              out_q[i] (指令)
    ┌───────┴───────────────────────┬────────────────┐
    │  Worker #1   Worker #2   ...  Worker #N         │
    │  WebSocket 帧解析 / 连接持有 / 分片转发          │
    └────────────────────────────────────────────────┘

    · POSIX：fork 后 worker 继承同一个 listening fd，各自 accept（内核保证唯一归属）
    · Windows：spawn + socket.share()/fromshare() 把连接句柄交给 worker
    · 路由由 master 按 cid → worker pid 定向投递，跨进程广播不会漏人
    · 打包 exe：见 build_exe.bat（PyInstaller --onefile --console）

用法：
    python LanChatServer.py                       # 默认 0.0.0.0:8787，同一端口自动识别 HTTP/HTTPS
    python LanChatServer.py --port 9000 --workers 4
    python LanChatServer.py --token abc --name 客厅主机
    python LanChatServer.py --no-https            # 关掉自签 HTTPS，只留明文
    python LanChatServer.py --no-tui              # 无终端界面，纯日志（服务化）

    页面目录与证书都自动定位：优先代码/ exe 所在目录，找不到就把内嵌资源
    释放到运行目录 web/ 与 certs/；有 openssl 时证书 SAN 会带上本机局域网 IP。

终端界面快捷键： q 退出 · k <cid> 踢连接 · b <文字> 广播公告 · s 立即落盘 · ? 帮助
"""
import argparse
import base64
import ctypes
import hashlib
import json
import multiprocessing as mp
import os
import select
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import threading
import time
import uuid
import zlib

VERSION = '1.2.0'
GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'   # RFC 6455
# ── 内嵌兜底资源：只拷走 .py 也能提供页面与证书 ──────────────
EMBED_FILES = {
    'index.html': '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',
    'style.css': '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',
    'app.js': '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',
}
EMBED_CERT = '-----BEGIN CERTIFICATE-----\nMIIDjTCCAnWgAwIBAgIUHdOOX37lPTO0OwKwbAMleYYn+fAwDQYJKoZIhvcNAQEL\nBQAwOTELMAkGA1UEBhMCQ04xETAPBgNVBAoMCExBTiBDaGF0MRcwFQYDVQQDDA5M\nQU4gQ2hhdCBMb2NhbDAeFw0yNjEyMTIxNTIwMDZaFw0zNjEyMDkxNTIwMDZaMDkx\nCzAJBgNVBAYTAkNOMREwDwYDVQQKDAhMQU4gQ2hhdDEXMBUGA1UEAwwOTEFOIENo\nYXQgTG9jYWwwggEiMA0GCSqGSIb3DQEBAQUAA4IBDwAwggEKAoIBAQCZIWDKgisG\nU7TRQ7weQLRQAumyGLBtLwKCJpdayiBnUnJNbLyai6+qqUCl79mMfgcGWOWo+3LF\n4lF40StW1dVlX98HYX3zRiR4xg+P7f/xZ6pKNsbsF7yBn0VcYy7EaAr8y3t73VZv\n+zzUBsygiQymkDPsVdHanbZnkfgDEWJMIWjdn8oefk2TPVecE6ibJjHxofTCQkap\ndt5C1TKFwPaOs62qIFBoNFzM5mZqwK7K7ZPeKxRVvWdBBRukyXfeqDl5qliDxvRj\n9u9iQwleek+6if8wg7ms178058uZgYF9k5RJpBCDNciyeRc3fvNX1hCncIscI0WP\nZVLqhnGaw7hHAgMBAAGjgYwwgYkwHQYDVR0OBBYEFEWGYMhDXav4jGLYAD584CPv\nsyFeMB8GA1UdIwQYMBaAFEWGYMhDXav4jGLYAD584CPvsyFeMBoGA1UdEQQTMBGC\nCWxvY2FsaG9zdIcEfwAAATAJBgNVHRMEAjAAMAsGA1UdDwQEAwIFoDATBgNVHSUE\nDDAKBggrBgEFBQcDATANBgkqhkiG9w0BAQsFAAOCAQEAUVH/0d/9twVuGnuyVEni\nChL3LnZGGMGy3jWVuahvpoB+kwczcksgqdwQnexJC1NiQmGpyjhE2FMBy1zmVTxr\nQoKb4ry9S+vHj5QmYwNZb10pzEIYqP4b1XVs3iRwoeAqAAj0KVQnY7XIA365MMKY\n+OxOUrjWMlt5HEDOnU9iFi8BH8LgBkSdaSKyWm/dHvF5AgJgmwP/n3i6+gQPE5UF\nsEqxue94Mkvki1malu2VykNFANWOb8+xoac+zbumFGceGLasveam/OJq4BKBDi1C\nFcOWgws2csBzDvoTdaYd0v3xm87cQtaftFFn7C/vOCz73odUwS6YHvw3XxmC7DYT\nVw==\n-----END CERTIFICATE-----\n'
EMBED_KEY = '-----BEGIN PRIVATE KEY-----\nMIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQCZIWDKgisGU7TR\nQ7weQLRQAumyGLBtLwKCJpdayiBnUnJNbLyai6+qqUCl79mMfgcGWOWo+3LF4lF4\n0StW1dVlX98HYX3zRiR4xg+P7f/xZ6pKNsbsF7yBn0VcYy7EaAr8y3t73VZv+zzU\nBsygiQymkDPsVdHanbZnkfgDEWJMIWjdn8oefk2TPVecE6ibJjHxofTCQkapdt5C\n1TKFwPaOs62qIFBoNFzM5mZqwK7K7ZPeKxRVvWdBBRukyXfeqDl5qliDxvRj9u9i\nQwleek+6if8wg7ms178058uZgYF9k5RJpBCDNciyeRc3fvNX1hCncIscI0WPZVLq\nhnGaw7hHAgMBAAECggEAPSNcd74c23vUN7DpjNKcq01ebOL6nb0lLT2nNHJ7GYWL\naWo+qx2WV3cX/qiSnUs8FsarexpZqrQ/fxNUUGkzuDPc4h+En/qjWS0KzZZil8mh\n7duM9HpNoxsqIEbhRz2bFW9QsBWhCziuAqFsVbQiPuZYNMXW8YgCabuX3/Gy413c\n06BXkZXi8arqKDJLepT01Pqs7DWghu6NrQ4uXD3rd4NVhrGVCvGbr+XGvoT0UkxI\nsmYoM1uTyn0m6qKWOZTsqaPKRvAy12H45POuBTRwNd3fn5qXE8f35NnwRu3PuEtF\nvR9fZD9UYD+0LFQ6FTibP3Zo3bLZ/hWq73K1KZZMgQKBgQC2X1ws7JHgPtlRSYXh\n3s8hQaR0UkqUqI/QKFIehGOahQ8syp8rNd6PioDsfe71aiqlNwLvyDcw2rXgEfxg\n4UgHu6PyyfKJoS1JYWFX271C5xUvBP69tMotwfG66xCz0Xw0t7PSYxiM3mHKRYif\nqqrCoKBl+z10Z1DaI1xawIaHIQKBgQDW88Y78iOkGmT3NKGA3yBrUv3G0AS4UX1x\nqoyD7TUhwILvaK42KAlOhrsdzIk4AXtiWSIhNih5OLpUrjNIJC+qMYveBN2xslzZ\n4xgt1Unr3x4dd1xMCPfzCwpddI85bcJuVu6TDTR+Q4vH8gRaRqsiRfXZILRuliZY\nrTO136oaZwKBgCwFKo+hbritEvGfCJTznhWN7a8yKdRmN4hsIx5AoHYsxfPu2Kqq\nbxVAvkvXPfW48aA9fhT4w/Gj6SCz1rJfzm4nabRx8HwuDmtW+RMm9DEQ7DkUQJTz\n7ZVL6hhPIxH0b8Gd0ebnioZ+KyaS0B6SKHOgJ/dVxIizY32z6VfyfsZhAoGBAJXi\n6LE2WHn+2bazYYbej9mmxkVTGmd4k3OmTFNWHf2KIwNUSF6FLnAubN4LmQePqPzc\nUHs+K5zT3MJdsm60pPQVloVbeUeGq05YF60mFGTAcVx0tcxjWJqGcVTXiWOvUKvm\nPHgX9imxahAjh7t3ma/NfvBH6OlQFC8zn2JMM24zAoGBAI0IZyq5BhFloHrvpP25\nCdRQkHuZb5xRmp5QJ0oF9u8CkejYohTvOvATZXq88GSMGQp9ADtauEVnHGUcz/lo\nhM1nDNizb/1inBjOcuThS1x3D76Q/XnKRvxM65qKjiA2Xk6aytCg0jDWi5CuCrLG\nXtBxzRtrofiflfGnb44hzdYD\n-----END PRIVATE KEY-----\n'
IS_NT = os.name == 'nt'
MAX_FRAME = 16 * 1024 * 1024       # 单帧上限 16MB（分片默认 48KB，留足余量）
DISCOVER_PORT = 8788

LISTENER = None                     # POSIX fork 后由 worker 继承
CFG = {}
IN_Q = None
OUT_QS = {}
STATE_PATH = ''
SNAP = None                         # 跨进程共享状态快照（mp.Array('c')）
TLS_ON = True                       # 单端口自动识别 TLS / 明文

# Master 权威状态
CONNS = {}        # cid -> {pid, device, name, ip, since, rx, tx}
KNOWN = {}        # deviceId -> {name, firstSeen, lastSeen, ip}
ROOMS = {}        # rid -> {id,name,owner,ownerName,members,createdAt}
STATS = {'msgs': 0, 'bytes': 0, 'connects': 0, 'start': 0}
LOGS = []
SLOCK = threading.RLock()


def now(): return int(time.time() * 1000)
def short(n=8): return uuid.uuid4().hex[:n]
def log(s):
    with SLOCK:
        LOGS.append('[%s] %s' % (time.strftime('%H:%M:%S'), s))
        del LOGS[:-60]
    if CFG.get('no_tui'):
        print('[%s] %s' % (time.strftime('%H:%M:%S'), s), flush=True)


# ═══════════════════════════════════════════════════════ 持久化
def load_state():
    global KNOWN, ROOMS
    if not os.path.isfile(STATE_PATH):
        return
    try:
        with open(STATE_PATH, encoding='utf-8') as f:
            d = json.load(f)
        KNOWN, ROOMS = d.get('known') or {}, d.get('rooms') or {}
        log('恢复 %d 个群 / %d 条设备连接记录' % (len(ROOMS), len(KNOWN)))
    except Exception as e:
        log('状态读取失败（忽略）: %s' % e)


def save_state():
    with SLOCK:
        data = {'known': KNOWN, 'rooms': ROOMS, 'version': VERSION}
    try:
        tmp = STATE_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_PATH)
    except Exception as e:
        log('状态落盘失败: %s' % e)


def app_dir():
    """打包成 exe 后状态文件落在 exe 旁边，避免写进临时解压目录。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


PAGE_FILES = ('index.html', 'app.js', 'style.css')


def has_pages(d):
    return all(os.path.isfile(os.path.join(d, n)) for n in PAGE_FILES)


def find_static(explicit=''):
    """自动定位页面目录：显式参数 > 打包资源 > 运行目录 > 周边目录。

    找不到就把内嵌资源释放到运行目录的 web/ 下，保证「只拷走一个 .py」也能用。
    """
    roots = []
    if explicit: roots.append(explicit)
    me = getattr(sys, '_MEIPASS', None) or app_dir()
    roots.append(me)
    roots.append(os.getcwd())
    p = me
    for _ in range(3):
        p = os.path.dirname(p)
        if p and p != os.path.dirname(p): roots.append(p)
    seen, cands = set(), []
    for r in roots:
        r = os.path.abspath(r)
        if r in seen: continue
        seen.add(r)
        cands.append(r)
        for sub in ('lan-chat', 'web', 'static', 'www', 'dist', 'pages'):
            cands.append(os.path.join(r, sub))
    for d in cands:
        if has_pages(d): return d
    # 兜底：释放内嵌资源
    out = os.path.join(app_dir(), 'web')
    os.makedirs(out, exist_ok=True)
    for n in PAGE_FILES:
        with open(os.path.join(out, n), 'wb') as f:
            f.write(zlib.decompress(base64.b64decode(EMBED_FILES[n])))
    return out


def ensure_cert(cert='', key=''):
    """准备自签证书：优先现场用 openssl 生成（含本机局域网 IP 的 SAN），
    否则释放内嵌证书。证书落在运行目录 certs/，重启复用，不每次换指纹。"""
    if cert and key and os.path.isfile(cert) and os.path.isfile(key):
        return cert, key
    d = os.path.join(app_dir(), 'certs')
    os.makedirs(d, exist_ok=True)
    cp, kp = os.path.join(d, 'lan-chat.crt'), os.path.join(d, 'lan-chat.key')
    if os.path.isfile(cp) and os.path.isfile(kp):
        return cp, kp
    ips = []
    try:
        for ip in lan_ips(): ips.append('IP:' + ip)
    except Exception: pass
    san = 'DNS:localhost,IP:127.0.0.1' + (',' + ','.join(ips) if ips else '')
    try:
        with open(os.devnull, 'wb') as dn:
            rc = subprocess.call(
                ['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                 '-keyout', kp, '-out', cp, '-days', '825',
                 '-subj', '/C=CN/O=LAN Chat/CN=LAN Chat Local',
                 '-addext', 'subjectAltName=' + san,
                 '-addext', 'basicConstraints=CA:FALSE',
                 '-addext', 'extendedKeyUsage=serverAuth'],
                stdout=dn, stderr=dn, timeout=30)
        if rc == 0 and os.path.isfile(cp) and os.path.isfile(kp):
            return cp, kp
    except (OSError, subprocess.SubprocessError):
        pass
    # 无 openssl：内嵌证书（SAN 仅 localhost / 127.0.0.1，局域网 IP 会告警但仍加密）
    with open(cp, 'w', encoding='ascii') as f: f.write(EMBED_CERT)
    with open(kp, 'w', encoding='ascii') as f: f.write(EMBED_KEY)
    return cp, kp


_TLS_CTX = None


def tls_ctx(cert, key):
    global _TLS_CTX
    if _TLS_CTX is None:
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.minimum_version = ssl.TLSVersion.TLSv1_2
        c.load_cert_chain(cert, key)
        _TLS_CTX = c
    return _TLS_CTX


def maybe_tls(sock, cert, key, force=False):
    """单端口自动识别：TLS ClientHello 首字节 0x16，HTTP 是 ASCII 大写字母。
    MSG_PEEK 不消费数据，wrap_socket 完成后读到的是解密后的明文。"""
    if not cert: return sock
    try:
        if not force:
            b = sock.recv(1, socket.MSG_PEEK)
            if not b or b[0] != 0x16: return sock
        sock.settimeout(10)
        return tls_ctx(cert, key).wrap_socket(sock, server_side=True)
    except (OSError, ssl.SSLError):
        try: sock.close()
        except OSError: pass
        return None


# ═══════════════════════════════════════════ 聊天记录（SQLite，master 独占）
DB = None
DB_ROWS = 0
DB_BYTES = 0
DB_CAP = 64 * 1024 * 1024       # 默认 64MB，超出按时间删最旧
MSG_COLS = ('id', 'ts', 'scope', 'target', 'from_id', 'from_name', 'kind',
            'text', 'fid', 'i', 'total', 'data', 'name', 'size', 'mime', 'duration')


def db_open(path):
    """只在 hub_loop（master 线程）里调用，避免 sqlite 跨线程。"""
    global DB, DB_BYTES, DB_ROWS
    # 初始化在 main 线程，读写全在 hub_loop 线程；master 内单写者，无需线程亲和检查
    DB = sqlite3.connect(path, timeout=10, check_same_thread=False)
    DB.execute('PRAGMA journal_mode=WAL')
    DB.execute('PRAGMA synchronous=NORMAL')
    DB.execute('''CREATE TABLE IF NOT EXISTS messages(
        id TEXT, ts INTEGER, scope TEXT, target TEXT,
        from_id TEXT, from_name TEXT, kind TEXT,
        text TEXT, fid TEXT, i INTEGER, total INTEGER, data TEXT,
        name TEXT, size INTEGER, mime TEXT, duration INTEGER)''')
    DB.execute('CREATE INDEX IF NOT EXISTS idx_msg_scope ON messages(scope, target, ts)')
    DB.execute('CREATE INDEX IF NOT EXISTS idx_msg_ts ON messages(ts)')
    DB.commit()
    r = DB.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(data,''))+"
                   "LENGTH(COALESCE(text,''))),0) FROM messages").fetchone()
    DB_BYTES, DB_ROWS = r[1], r[0]
    log('聊天库 %s：%d 条 / %.2f MB' % (path, r[0], DB_BYTES / 1048576))


def db_trim():
    global DB_BYTES, DB_ROWS
    while DB is not None and DB_BYTES > DB_CAP:
        rows = DB.execute("SELECT rowid, LENGTH(COALESCE(data,''))+LENGTH(COALESCE(text,'')) "
                          "FROM messages ORDER BY ts, rowid LIMIT 200").fetchall()
        if not rows: break
        DB.executemany('DELETE FROM messages WHERE rowid=?', [(x[0],) for x in rows])
        DB_BYTES -= sum(x[1] for x in rows)
        DB_ROWS -= len(rows)
        DB.commit()


def db_save(out):
    """把 master 已规范化的一条消息（含分片）落库。"""
    global DB_BYTES, DB_ROWS
    if DB is None: return
    scope = 'room' if out.get('room') else ('device' if out.get('to') else 'all')
    target = out.get('room') or out.get('to') or ''
    row = (out['id'], out['ts'], scope, target, out.get('from', ''), out.get('fromName', ''),
           out.get('kind', 'text'), out.get('text'), out.get('fid'), out.get('i'),
           out.get('total'), out.get('data'), out.get('name'), out.get('size'),
           out.get('mime'), out.get('duration'))
    try:
        DB.execute('INSERT INTO messages VALUES(' + ','.join('?' * len(MSG_COLS)) + ')', row)
        DB_BYTES += len(out.get('data') or '') + len(out.get('text') or '')
        DB_ROWS += 1
        DB.commit()          # 每条即提交：进程被强杀也不丢最近消息
        if DB_BYTES > DB_CAP: db_trim()
    except Exception as e:
        log('聊天库写入失败: %s' % e)


def db_history(dev, scope, target, limit=120):
    """会话历史 = 该会话专属消息 ∪ 大厅消息，按时间合并。

    隐私边界：私聊只取 (我↔对端)，群必须是成员；大厅消息对所有人可见，
    因此任何会话里都能看到——这就是「大厅里发的，私聊里也看得见」。
    分片在服务端按 fid 重组后以完整消息下发，页面不依赖实时 collect()。
    """
    if DB is None: return []
    cols = ('rowid',) + MSG_COLS

    def query(where, args):
        return [dict(zip(cols, r)) for r in DB.execute(
            'SELECT ' + ','.join(cols) + ' FROM messages WHERE ' +
            where + ' ORDER BY ts DESC, rowid DESC LIMIT ?',
            tuple(args) + (limit * 8 + 200,)).fetchall()]

    # 大厅与会话各取一段再合并：大厅消息再多也不会把私聊消息挤出去
    rows = query("scope='all'", ())
    if scope == 'device':
        rows += query("scope='device' AND ((from_id=? AND target=?) OR "
                      "(from_id=? AND target=?))", (dev, target, target, dev))
    elif scope == 'room':
        rows += query("scope='room' AND target=?", (target,))
    elif scope != 'all':
        return []
    rows.sort(key=lambda d: (d['ts'], d['rowid']), reverse=True)
    out, pending = [], {}
    for d in rows:
        if not d.get('fid'):
            out.append(db_msg(d))
        else:
            key = d['fid']
            p = pending.setdefault(key, {'chunks': {}, 'meta': d})
            p['chunks'][d['i']] = d['data'] or ''
            if len(p['chunks']) == (p['meta']['total'] or 0):
                meta = dict(p['meta'])
                meta['data'] = ''.join(p['chunks'][k] for k in sorted(p['chunks']))
                meta['id'] = key
                out.append(db_msg(meta))
                del pending[key]
        if len(out) >= limit: break
    out.reverse()
    return out


def db_msg(d):
    """DB 行 → 页面可渲染的消息对象（与实时 deliver 同形）。"""
    o = {'type': 'msg', 'id': d['id'], 'from': d['from_id'], 'fromName': d['from_name'],
         'ts': d['ts'], 'kind': d['kind'], 'hist': True}
    sc = d['scope']
    if sc == 'room': o['room'] = d['target']
    elif sc == 'device': o['to'] = d['target']
    else: o['all'] = True
    for k in ('text', 'fid', 'i', 'total', 'data', 'name', 'size', 'mime', 'duration'):
        if d.get(k) is not None: o[k] = d[k]
    return o


# ═══════════════════════════════════════════════════════ WebSocket 基础
def ws_frame(payload, opcode=1):
    b = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126: b.append(n)
    elif n < 65536: b.append(126); b += struct.pack('>H', n)
    else: b.append(127); b += struct.pack('>Q', n)
    b += payload
    return bytes(b)


def recv_exact(sock, pending, n):
    buf = pending[:n]
    del pending[:len(buf)]
    while len(buf) < n:
        c = sock.recv(min(65536, n - len(buf)))
        if not c: raise EOFError('closed')
        buf += c
    return bytes(buf)


def read_frame(sock, pending):
    h = recv_exact(sock, pending, 2)
    fin, op = bool(h[0] & 0x80), h[0] & 0x0f
    masked, n = bool(h[1] & 0x80), h[1] & 0x7f
    if n == 126: n = struct.unpack('>H', recv_exact(sock, pending, 2))[0]
    elif n == 127: n = struct.unpack('>Q', recv_exact(sock, pending, 8))[0]
    if n > MAX_FRAME: raise ValueError('帧过大: %d' % n)
    mask = recv_exact(sock, pending, 4) if masked else None
    payload = recv_exact(sock, pending, n)
    if mask: payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
    return fin, op, payload


def parse_head(buf):
    head, _, rest = buf.partition(b'\r\n\r\n')
    lines = head.decode('latin1').split('\r\n')
    parts = lines[0].split() if lines else []
    hdr = {}
    for line in lines[1:]:
        if ':' in line:
            k, v = line.split(':', 1); hdr[k.strip().lower()] = v.strip()
    return parts, hdr, rest


def do_upgrade(sock, hdr):
    key = hdr.get('sec-websocket-key')
    if not key: return False
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    sock.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n'
                  'Connection: Upgrade\r\nSec-WebSocket-Accept: ' + accept + '\r\n\r\n').encode())
    return True


def handshake(sock, head_buf=None):
    """head_buf 非空时表示头部已被 accept 侧读走（POSIX worker 路径）。"""
    if head_buf is None:
        data = b''
        try:
            sock.settimeout(5)
            while b'\r\n\r\n' not in data:
                c = sock.recv(4096)
                if not c: return None, b''
                data += c
                if len(data) > 65536: return None, b''
            sock.settimeout(None)
        except OSError:
            return None, b''
        parts, hdr, rest = parse_head(data)
    else:
        parts, hdr, rest = parse_head(head_buf)
    if len(parts) < 2 or parts[1].split('?')[0] != '/ws': return None, b''
    if hdr.get('upgrade', '').lower() != 'websocket': return None, b''
    if not do_upgrade(sock, hdr): return None, b''
    return hdr, bytearray(rest)


# ═══════════════════════════════════════════════════════ Worker 进程
class Conn:
    __slots__ = ('sock', 'cid', 'ip', 'wlock')

    def __init__(self, sock, cid, ip):
        self.sock, self.cid, self.ip, self.wlock = sock, cid, ip, threading.Lock()

    def send(self, obj):
        try:
            frame = ws_frame(json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        except Exception:
            return
        with self.wlock:
            try: self.sock.sendall(frame)
            except OSError: pass

    def close(self):
        try: self.sock.close()
        except OSError: pass


def worker_main(idx, out_q, in_q, listener, static_root, snap, tls=(None, None)):
    """数据面：持连接、解帧、上报事件、执行 master 指令。tls=(cert,key) 时可接 HTTPS/WSS。"""
    global SNAP
    SNAP = snap
    conns = {}
    lock = threading.RLock()
    pid = os.getpid()
    alive = {'v': True}

    def put(kind, cid, obj=None):
        try: in_q.put((kind, cid, obj or {}))
        except Exception: pass

    def deliver(cids, obj):
        with lock:
            for cid in cids:
                c = conns.get(cid)
                if c: c.send(obj)

    def kick(cid, reason):
        with lock:
            c = conns.pop(cid, None)
        if c:
            c.send({'type': 'error', 'message': reason or '已被管理员断开'})
            c.close()
            put('close', cid)

    def handle(c, head_buf=None):
        try:
            hdr, pending = handshake(c.sock, head_buf)
            if hdr is None: return
            frag_op, frag = None, b''
            while alive['v']:
                fin, op, payload = read_frame(c.sock, pending)
                if op == 8: break
                if op == 9:
                    try: c.sock.sendall(ws_frame(payload, 10))
                    except OSError: break
                    continue
                if op == 10: continue
                if op in (1, 2): frag_op, frag = op, payload
                elif op == 0: frag += payload
                else: continue
                if not fin: continue
                if frag_op == 1:
                    try:
                        m = json.loads(frag.decode('utf-8', 'replace'))
                        if isinstance(m, dict): put('evt', c.cid, m)
                    except Exception:
                        pass
                frag_op, frag = None, b''
        except (EOFError, OSError, ConnectionError, ValueError):
            pass
        finally:
            with lock:
                if conns.get(c.cid) is c: conns.pop(c.cid, None)
            c.close()
            put('close', c.cid)

    def acceptor():
        """POSIX：与兄弟 worker 共享 listening fd，谁 accept 到谁负责到底。"""
        while alive['v']:
            try:
                sock, addr = listener.accept()
            except OSError:
                time.sleep(.02); continue
            try:
                sock = maybe_tls(sock, *tls)
                if sock is None: continue
                sock.settimeout(5)
                buf = b''
                while b'\r\n\r\n' not in buf:
                    c = sock.recv(4096)
                    if not c: break
                    buf += c
                    if len(buf) > 65536: break
                sock.settimeout(None)
                if b'\r\n\r\n' not in buf:
                    sock.close(); continue
                parts, hdr, rest = parse_head(buf)
                head_buf = buf[:len(buf) - len(rest)]
                if hdr.get('upgrade', '').lower() == 'websocket':
                    cid = short(10)
                    c = Conn(sock, cid, addr[0])
                    with lock: conns[cid] = c
                    put('new', cid, {'ip': addr[0], 'pid': pid})
                    threading.Thread(target=handle, args=(c, head_buf), daemon=True).start()
                else:
                    threading.Thread(target=serve_http,
                                     args=(sock, addr, static_root, head_buf), daemon=True).start()
            except (OSError, ValueError):
                try: sock.close()
                except OSError: pass

    def commander():
        while alive['v']:
            try: cmd = out_q.get(timeout=.2)
            except Exception: continue
            if not cmd: continue
            kind = cmd[0]
            if kind == 'deliver': deliver(cmd[1], cmd[2])
            elif kind == 'kick': kick(cmd[1], cmd[2])
            elif kind == 'conn':
                # Windows：master 把共享 socket 还原成真连接。
                # TLS 握手必须在本进程做（SSL 状态无法跨进程 share），
                # 因此 TLS 连接统一在这里读明文头后再按 WS / HTTP 分流。
                try:
                    sock = socket.fromshare(cmd[1])
                    cid, ip = cmd[2], cmd[3]
                    is_tls = len(cmd) > 4 and cmd[4]
                    if is_tls:
                        sock = maybe_tls(sock, *tls, force=True)
                        if sock is None: continue
                        sock.settimeout(5)
                        buf = b''
                        while b'\r\n\r\n' not in buf:
                            c = sock.recv(4096)
                            if not c: break
                            buf += c
                            if len(buf) > 65536: break
                        if b'\r\n\r\n' not in buf:
                            sock.close(); continue
                        parts, hdr, rest = parse_head(buf)
                        head_buf = buf[:len(buf) - len(rest)]
                        sock.settimeout(None)
                        if hdr.get('upgrade', '').lower() != 'websocket':
                            threading.Thread(target=serve_http,
                                             args=(sock, (ip, 0), static_root, head_buf),
                                             daemon=True).start()
                            continue
                    else:
                        head_buf = None
                        sock.settimeout(0)
                    c = Conn(sock, cid, ip)
                    with lock: conns[cid] = c
                    put('new', cid, {'ip': ip, 'pid': pid})
                    threading.Thread(target=handle, args=(c, head_buf), daemon=True).start()
                except Exception:
                    try: sock.close()
                    except Exception: pass
            elif kind == 'stop':
                alive['v'] = False
                with lock:
                    for c in list(conns.values()): c.close()
                    conns.clear()
                break

    if not IS_NT and listener is not None:
        threading.Thread(target=acceptor, daemon=True).start()
    threading.Thread(target=commander, daemon=True).start()
    while alive['v']:
        time.sleep(.2)


# ═══════════════════════════════════════════════════════ Master 控制面
def send_cmd(pid, *cmd):
    q = OUT_QS.get(pid)
    if q:
        try: q.put(cmd)
        except Exception: pass


def deliver(cids, obj):
    """按 worker 分组，一次 IPC 一组，避免 N² 次队列操作。"""
    groups = {}
    with SLOCK:
        for cid in cids:
            c = CONNS.get(cid)
            if c: groups.setdefault(c['pid'], []).append(cid)
    for pid, ids in groups.items():
        send_cmd(pid, 'deliver', ids, obj)


def kick(cid, reason='管理员断开'):
    with SLOCK:
        c = CONNS.get(cid)
    if c: send_cmd(c['pid'], 'kick', cid, reason)


def all_cids(except_cid=None):
    with SLOCK:
        return [cid for cid in CONNS if cid != except_cid]


def peers():
    """按 deviceId 去重：一个设备多个标签页仍只算一台。"""
    out = {}
    with SLOCK:
        for cid, c in CONNS.items():
            if not c.get('device'): continue
            d = c['device']
            if d in out:
                out[d]['tabs'] += 1; continue
            k = KNOWN.get(d) or {}
            out[d] = {'id': d, 'name': c['name'], 'ip': c['ip'], 'since': c['since'],
                      'firstSeen': k.get('firstSeen'), 'lastSeen': k.get('lastSeen'),
                      'tabs': 1, 'pid': c['pid'], 'cid': cid}
    return sorted(out.values(), key=lambda x: (x['name'] or '').lower())


def rooms_for(device=None):
    with SLOCK:
        rs = []
        for r in ROOMS.values():
            if device and device != r['owner'] and device not in r['members']: continue
            rs.append(dict(r, members=list(r['members'])))
    return sorted(rs, key=lambda x: x['createdAt'])


def push_presence():
    deliver(all_cids(), {'type': 'presence', 'peers': peers(), 'known': KNOWN, 'ts': now()})


def push_rooms():
    with SLOCK:
        targets = list(CONNS.items())
    for cid, c in targets:
        if c.get('device'):
            deliver([cid], {'type': 'rooms', 'rooms': rooms_for(c['device'])})


def touch_known(device, name, ip):
    with SLOCK:
        k = KNOWN.setdefault(device, {'name': name, 'ip': ip, 'firstSeen': now(), 'lastSeen': now()})
        k.update(name=name, ip=ip, lastSeen=now())


def cids_of_device(device, except_cid=None):
    with SLOCK:
        return [cid for cid, c in CONNS.items() if c.get('device') == device and cid != except_cid]


def cids_of_room(rid, except_cid=None):
    with SLOCK:
        r = ROOMS.get(rid)
        if not r: return []
        mem = set(r['members']) | {r['owner']}
        return [cid for cid, c in CONNS.items()
                if c.get('device') in mem and cid != except_cid]


def handle_evt(cid, m):
    t = m.get('type')
    with SLOCK:
        c = CONNS.get(cid)
    if not c: return

    if t == 'register':
        if CFG.get('token') and m.get('token') != CFG['token']:
            deliver([cid], {'type': 'error', 'message': '连接口令不正确'})
            return
        dev = str(m.get('id') or '').strip()[:64]
        name = str(m.get('name') or '匿名设备').strip()[:32]
        if not dev: return
        with SLOCK:
            CONNS[cid].update(device=dev, name=name)
        touch_known(dev, name, c['ip'])
        save_state()
        deliver([cid], {'type': 'hello',
                        'you': {'id': dev, 'name': name, 'cid': cid, 'ip': c['ip']},
                        'peers': peers(), 'rooms': rooms_for(dev), 'known': KNOWN,
                        'server': VERSION, 'workers': CFG.get('workers'), 'ts': now()})
        log('设备上线  %s (%s) @ %s  → worker %s' % (name, dev[:8], c['ip'], c['pid']))
        push_presence(); push_rooms()
        return

    if not c.get('device'): return

    if t == 'rename':
        name = str(m.get('name') or c['name']).strip()[:32]
        with SLOCK:
            CONNS[cid]['name'] = name
        touch_known(c['device'], name, c['ip']); save_state()
        push_presence(); push_rooms(); return

    if t == 'room-create':
        rid = str(m.get('id') or ('r' + short(10)))
        name = str(m.get('name') or ('群 ' + short(4))).strip()[:40]
        members = [str(x)[:64] for x in (m.get('members') or []) if x]
        with SLOCK:
            r = ROOMS.get(rid)
            if r:
                for d in members:
                    if d != r['owner'] and d not in r['members']: r['members'].append(d)
            else:
                r = {'id': rid, 'name': name, 'owner': c['device'], 'ownerName': c['name'],
                     'members': [d for d in members if d != c['device']], 'createdAt': now()}
                ROOMS[rid] = r
            rr = dict(r, members=list(r['members']))
        save_state(); push_rooms()
        for d in set(rr['members']):
            deliver(cids_of_device(d), {'type': 'invite', 'room': rr})
        log('建群  %s（%d 人）by %s' % (name, len(rr['members']) + 1, c['name']))
        return

    if t == 'room-invite':
        rid, members = m.get('room'), [str(x)[:64] for x in (m.get('members') or []) if x]
        with SLOCK:
            r = ROOMS.get(rid)
            if not r or (c['device'] != r['owner'] and c['device'] not in r['members']): return
            for d in members:
                if d != r['owner'] and d not in r['members']: r['members'].append(d)
            rr = dict(r, members=list(r['members']))
        save_state(); push_rooms()
        for d in set(members): deliver(cids_of_device(d), {'type': 'invite', 'room': rr})
        log('拉人进群 %s：%s' % (rr['name'], ', '.join(members)[:40]))
        return

    if t == 'room-leave':
        with SLOCK:
            r = ROOMS.get(m.get('room'))
            if r and c['device'] in r['members']: r['members'].remove(c['device'])
        save_state(); push_rooms(); return

    if t == 'room-remove':
        with SLOCK:
            r = ROOMS.get(m.get('room'))
            if r and r['owner'] == c['device']: del ROOMS[r['id']]
        save_state(); push_rooms(); return

    if t == 'ping':
        deliver([cid], {'type': 'pong', 'ts': now()}); return

    if t == 'history':
        scope = 'room' if m.get('room') else ('device' if m.get('to') else 'all')
        target = m.get('room') or m.get('to') or ''
        if scope == 'room':
            with SLOCK:
                r = ROOMS.get(target)
                if not r or (c['device'] != r['owner'] and c['device'] not in r['members']):
                    deliver([cid], {'type': 'history', 'scope': scope, 'target': target,
                                    'items': [], 'count': 0, 'denied': True, 'ts': now()})
                    return
        items = db_history(c['device'], scope, target, min(300, max(1, int(m.get('limit') or 120))))
        deliver([cid], {'type': 'history', 'scope': scope, 'target': target,
                        'items': items, 'count': len(items), 'ts': now()})
        return

    if t == 'msg':
        sid = m.get('id') or (str(m['fid']) + '-' + str(m.get('i')) if m.get('fid') else short(12))
        out = {'type': 'msg', 'id': sid, 'from': c['device'],
               'fromName': c['name'], 'ts': now(), 'kind': m.get('kind') or 'text',
               'to': m.get('to'), 'room': m.get('room'), 'all': bool(m.get('all'))}
        for k in ('text', 'fid', 'i', 'total', 'data', 'name', 'size', 'mime', 'duration'):
            if k in m: out[k] = m[k]
        if out['room']:
            with SLOCK:
                r = ROOMS.get(out['room'])
                if not r or (c['device'] != r['owner'] and c['device'] not in r['members']): return
            targets = cids_of_room(out['room'], cid)
        elif out['all']:
            targets = all_cids(cid)
        elif out['to']:
            targets = cids_of_device(out['to'], cid)
        else:
            return
        sz = len(out.get('data') or '') + len(out.get('text') or '')
        with SLOCK:
            STATS['msgs'] += 1; STATS['bytes'] += sz
            CONNS[cid]['tx'] += sz
        db_save(out)
        deliver(targets, out)
        if out['kind'] == 'text' or out.get('i') in (0, None):
            log('%-6s %s → %s' % (out['kind'], c['name'],
                                  ('群' if out['room'] else ('全体' if out['all'] else str(out['to'])[:8]))))
        return


def handle_close(cid):
    with SLOCK:
        c = CONNS.pop(cid, None)
        if c and c.get('device'):
            k = KNOWN.get(c['device'])
            if k: k['lastSeen'] = now()
    if c and c.get('device'):
        log('设备离线 %s (%s)' % (c['name'], c['device'][:8]))
        push_presence(); push_rooms()
    save_state()


_last_pub = [0.0]

def publish(force=False):
    """把权威状态写进跨进程共享内存，worker 的 /api/status 直接读它。

    fork/spawn 后各 worker 的内存是快照，不会随 master 更新；共享 Array 是
    唯一能让「任意 worker 处理的 HTTP 请求」都看到实时在线列表的办法。
    """
    if SNAP is None: return
    if not force and time.time() - _last_pub[0] < .25: return
    try:
        with SLOCK:
            data = {'version': VERSION, 'uptime': now() - STATS['start'],
                    'peers': peers(), 'rooms': rooms_for(), 'known': KNOWN,
                    'stats': dict(STATS), 'workers': CFG.get('workers'),
                    'db': {'rows': DB_ROWS, 'bytes': DB_BYTES}}
        raw = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
        with SNAP.get_lock():
            SNAP.value = raw[:len(SNAP)]          # 字符数组自动补 \0
        _last_pub[0] = time.time()
    except Exception as e:
        log('快照发布失败: %s' % e)


def snap_read():
    if SNAP is None: return None
    try:
        with SNAP.get_lock():
            raw = bytes(SNAP.value)
        return json.loads(raw.split(b'\0', 1)[0].decode('utf-8'))
    except Exception:
        return None


def hub_loop():
    while True:
        try: item = IN_Q.get(timeout=.3)
        except Exception: continue
        if not item: continue
        kind, cid, obj = item
        try:
            if kind == 'new':
                with SLOCK:
                    CONNS[cid] = {'pid': obj['pid'], 'device': None, 'name': None,
                                  'ip': obj['ip'], 'since': now(), 'rx': 0, 'tx': 0}
                    STATS['connects'] += 1
            elif kind == 'evt': handle_evt(cid, obj)
            elif kind == 'close': handle_close(cid)
            elif kind == 'admin': handle_admin(obj)
            publish(kind != 'evt' or obj.get('type') != 'msg')
        except Exception as e:
            log('hub 异常: %s' % e)


def handle_admin(obj):
    a = obj.get('action')
    if a == 'broadcast':
        out = {'type': 'msg', 'id': short(12), 'from': '__server__',
               'fromName': '服务器公告', 'ts': now(), 'kind': 'text',
               'all': True, 'text': obj.get('text') or ''}
        db_save(out); deliver(all_cids(), out)
        log('广播公告：%s' % (obj.get('text') or '')[:40])
    elif a == 'kick':
        kick(obj.get('cid'), '管理员已断开此连接')
        log('踢出连接 %s' % obj.get('cid'))
    elif a == 'save':
        save_state(); log('状态已落盘')


# ═══════════════════════════════════════════════════════ 网络发现 / HTTP
def http_response(conn, code, body=b'', ctype='text/html; charset=utf-8', extra=None):
    reason = {200: 'OK', 404: 'Not Found', 403: 'Forbidden', 405: 'Method Not Allowed'}.get(code, 'OK')
    head = ['HTTP/1.1 %d %s' % (code, reason), 'Content-Type: ' + ctype,
            'Content-Length: %d' % len(body), 'Cache-Control: no-store',
            'Access-Control-Allow-Origin: *', 'Access-Control-Allow-Headers: *',
            'Access-Control-Allow-Methods: GET, OPTIONS', 'Connection: close']
    head += extra or []
    try:
        conn.sendall(('\r\n'.join(head) + '\r\n\r\n').encode() + body)
    except OSError:
        pass


def serve_http(conn, addr, static_root, head_buf=None):
    """静态文件 + /api/ping。head_buf 给已消费头部的路径用。"""
    try:
        if head_buf is None:
            data = b''
            conn.settimeout(5)
            while b'\r\n\r\n' not in data:
                c = conn.recv(4096)
                if not c: return
                data += c
                if len(data) > 65536: return
            conn.settimeout(None)
            head_buf = data
        parts, _, _ = parse_head(head_buf)
        if len(parts) < 2: return
        method, path = parts[0], parts[1].split('?')[0]
        if method == 'OPTIONS':
            http_response(conn, 200, b'', 'text/plain'); return
        if path == '/api/ping':
            body = json.dumps({'ok': True, 'service': 'lan-chat', 'version': VERSION,
                               'name': CFG.get('name') or socket.gethostname(),
                               'workers': CFG.get('workers'), 'ts': now()},
                              ensure_ascii=False).encode()
            http_response(conn, 200, body, 'application/json; charset=utf-8'); return
        if path == '/api/status':
            d = snap_read()
            if d is None:
                with SLOCK:
                    d = {'version': VERSION, 'uptime': now() - STATS['start'],
                         'peers': peers(), 'rooms': rooms_for(), 'stats': dict(STATS)}
            body = json.dumps(d, ensure_ascii=False).encode()
            http_response(conn, 200, body, 'application/json; charset=utf-8'); return
        if path == '/favicon.ico':
            svg = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
                   b'<rect width="64" height="64" rx="14" fill="#2563eb"/>'
                   b'<path d="M14 20h36M14 32h26M14 44h32" stroke="#fff" stroke-width="6" '
                   b'stroke-linecap="round"/></svg>')
            http_response(conn, 200, svg, 'image/svg+xml'); return
        if path in ('/state.json', '/LanChatServer.py', '/build_exe.bat'):
            http_response(conn, 403, b'forbidden', 'text/plain'); return
        rel = 'index.html' if path in ('/', '') else path.lstrip('/')
        if '..' in rel or rel.startswith('/'): 
            http_response(conn, 404, b'not found', 'text/plain'); return
        fp = os.path.join(static_root, rel.replace('/', os.sep))
        if not os.path.isfile(fp):
            http_response(conn, 404, b'not found', 'text/plain'); return
        with open(fp, 'rb') as f: body = f.read()
        ct = {'.html': 'text/html; charset=utf-8', '.js': 'application/javascript; charset=utf-8',
              '.css': 'text/css; charset=utf-8', '.json': 'application/json; charset=utf-8',
              '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon',
              '.webmanifest': 'application/manifest+json'}.get(os.path.splitext(fp)[1], 'application/octet-stream')
        http_response(conn, 200, body, ct)
    except (OSError, ValueError):
        pass
    finally:
        try: conn.close()
        except OSError: pass


def master_acceptor(listener, static_root, procs):
    """Windows (spawn)：master 独占 accept，socket.share 把 WS 句柄轮询交给 worker。

    ★ 必须用 MSG_PEEK 看头部：peek 不消费缓冲，worker fromshare 后仍能读到完整
      Upgrade 请求；如果把头读走了，worker 的 handshake 会永远等不到数据。
    """
    rr = 0
    while True:
        try: conn, addr = listener.accept()
        except OSError:
            time.sleep(.02); continue
        try:
            conn.settimeout(3)
            # TLS 只 peek 首字节：握手必须留给 worker（SSL 状态不能跨进程 share）
            if TLS_ON and conn.recv(1, socket.MSG_PEEK) == b'\x16':
                pid, q = procs[rr % len(procs)]; rr += 1
                cid = short(10)
                try:
                    q.put(('conn', conn.share(pid), cid, addr[0], 1))
                except Exception:
                    pass
                conn.close()
                continue
            buf = b''
            for _ in range(30):
                buf = conn.recv(65536, socket.MSG_PEEK)
                if b'\r\n\r\n' in buf: break
                time.sleep(.01)
            conn.settimeout(None)
            parts, hdr, _ = parse_head(buf)
            if not parts:
                conn.close(); continue
            if hdr.get('upgrade', '').lower() == 'websocket':
                pid, q = procs[rr % len(procs)]; rr += 1
                cid = short(10)
                try:
                    q.put(('conn', conn.share(pid), cid, addr[0]))
                except Exception:
                    pass
                conn.close()      # worker 侧 fromshare 持有独立引用
            else:
                threading.Thread(target=serve_http,
                                 args=(conn, addr, static_root), daemon=True).start()
        except (OSError, ValueError):
            try: conn.close()
            except OSError: pass


def discovery_beacon(stop):
    """UDP 广播：让同网段其它实例/客户端知道这里有一个服务。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind(('', 0))
    except Exception:
        return
    payload = json.dumps({'service': 'lan-chat', 'v': VERSION, 'port': CFG['port'],
                          'name': CFG.get('name') or socket.gethostname(),
                          'host': socket.gethostname()}).encode()
    while not stop.is_set():
        try: s.sendto(b'LANCHAT/1 ' + payload, ('255.255.255.255', DISCOVER_PORT))
        except OSError: pass
        stop.wait(3)


def lan_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('223.5.5.5', 80)); ips.append(s.getsockname()[0]); s.close()
    except Exception: pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith('127.'): ips.append(ip)
    except Exception: pass
    return ips or ['127.0.0.1']


# ═══════════════════════════════════════════════════════ 终端管理界面
def enable_vt():
    if IS_NT:
        try:
            k = ctypes.windll.kernel32
            k.SetConsoleMode(k.GetStdHandle(-11), 7)
        except Exception: pass


def clear():
    os.system('cls' if IS_NT else 'clear') if CFG.get('ansi') else None
    sys.stdout.write('\x1b[2J\x1b[H'); sys.stdout.flush()


def fmt_dur(ms):
    s = max(0, int(ms / 1000))
    if s < 60: return '%ds' % s
    if s < 3600: return '%dm%02ds' % (s // 60, s % 60)
    return '%dh%02dm' % (s // 3600, (s % 3600) // 60)


def fmt_size(n):
    for u in ('B', 'KB', 'MB', 'GB'):
        if n < 1024: return '%.1f%s' % (n, u)
        n /= 1024.0
    return '%.1fTB' % n


def render_panel():
    with SLOCK:
        ps, rs = peers(), rooms_for()
        st = dict(STATS); logs = list(LOGS[-8:]); nconn = len(CONNS)
        known_n = len(KNOWN)
    L = []
    L.append('\x1b[1;36m╔══════════════════════════════════════════════════════════════════════════════╗\x1b[0m')
    L.append('\x1b[1;36m║\x1b[0m  \x1b[1;37mLAN CHAT SERVER\x1b[0m  v%s   \x1b[2m多进程 · 零依赖 · 局域网\x1b[0m                 \x1b[1;36m║\x1b[0m' % VERSION)
    L.append('\x1b[1;36m╚══════════════════════════════════════════════════════════════════════════════╝\x1b[0m')
    for ip in lan_ips():
        L.append('   \x1b[32m▸\x1b[0m  http://\x1b[1m%s:%d\x1b[0m/     信令 ws://%s:%d/ws' %
                 (ip, CFG['port'], ip, CFG['port']))
    L.append('   \x1b[2m运行 %s  │  worker %d 进程  │  连接 %d  │  消息 %d  │  转发 %s  │  累计接入 %d\x1b[0m' %
             (fmt_dur(now() - st['start']), CFG['workers'], nconn, st['msgs'],
              fmt_size(st['bytes']), st['connects']))
    L.append('   \x1b[2m聊天记录 %d 条 / %s（SQLite，重启不丢）\x1b[0m' % (DB_ROWS, fmt_size(DB_BYTES)))
    L.append('')
    L.append('  \x1b[1;37m在线设备（%d）\x1b[0m  \x1b[2m设备连接记录 %d 条 · 群 %d 个\x1b[0m' % (len(ps), known_n, len(rs)))
    L.append('  ' + '─' * 76)
    if not ps:
        L.append('  \x1b[2m（暂无设备，等浏览器打开页面后自动出现）\x1b[0m')
    else:
        L.append('  \x1b[2m%-18s %-10s %-16s %-8s %-5s %-8s %s\x1b[0m' %
                 ('名称', '设备ID', 'IP', '连接', '标签', '在线', 'worker'))
        for p in ps[:16]:
            L.append('  \x1b[32m●\x1b[0m %-17s %-10s %-16s %-8s %-5s %-8s %s' %
                     (p['name'][:16], p['id'][:8], p['ip'], (p.get('cid') or '')[:6],
                      p['tabs'], fmt_dur(now() - p['since']), p['pid']))
        if len(ps) > 16: L.append('  \x1b[2m… 还有 %d 台\x1b[0m' % (len(ps) - 16))
    L.append('')
    L.append('  \x1b[1;37m群\x1b[0m')
    if not rs: L.append('  \x1b[2m（暂无）\x1b[0m')
    for r in rs[:6]:
        L.append('  \x1b[35m◆\x1b[0m %-22s %d 人   \x1b[2m%s\x1b[0m' %
                 (r['name'][:20], len(r['members']) + 1, r['id']))
    L.append('')
    L.append('  \x1b[1;37m最近事件\x1b[0m')
    for x in logs: L.append('  \x1b[2m%s\x1b[0m' % x)
    L.append('  ' + '─' * 76)
    L.append('  \x1b[36mq\x1b[0m 退出   \x1b[36mk <连接码/设备名>\x1b[0m 踢连接   \x1b[36mb <文字>\x1b[0m 广播公告   \x1b[36ms\x1b[0m 落盘   \x1b[36m?\x1b[0m 帮助')
    sys.stdout.write('\x1b[H' + '\n'.join(L) + '\n'); sys.stdout.flush()


def read_key():
    if IS_NT:
        try:
            import msvcrt
            if msvcrt.kbhit(): return msvcrt.getwch()
        except Exception: pass
        return None
    try:
        if select.select([sys.stdin], [], [], 0)[0]:
            return sys.stdin.readline().strip()
    except Exception: pass
    return None


def tui_loop(stop):
    enable_vt(); clear()
    last = 0
    while not stop.is_set():
        if time.time() - last > 1:
            render_panel(); last = time.time()
        k = read_key()
        if k:
            k = k.strip()
            if k in ('q', 'Q'): stop.set(); break
            elif k == 's': IN_Q.put(('admin', None, {'action': 'save'}))
            elif k == '?': log('命令：q 退出 / k <cid前缀> 踢连接 / b <文字> 广播 / s 落盘')
            elif k.startswith('k '):
                pref = k[2:].strip()
                with SLOCK:
                    hit = [cid for cid, c in CONNS.items()
                           if cid.startswith(pref) or (c.get('device') or '').startswith(pref)
                           or (pref and pref in (c.get('name') or ''))]
                for c in hit: IN_Q.put(('admin', None, {'action': 'kick', 'cid': c}))
                if not hit: log('没找到连接/设备 %s' % pref)
            elif k.startswith('b '):
                IN_Q.put(('admin', None, {'action': 'broadcast', 'text': k[2:].strip()}))
        stop.wait(.1)


# ═══════════════════════════════════════════════════════ 主入口
def main():
    global LISTENER, IN_Q, OUT_QS, CFG, STATE_PATH, SNAP, TLS_ON, DB_CAP
    mp.freeze_support()          # PyInstaller --onefile 必需
    ap = argparse.ArgumentParser(description='LAN Chat Server · 多进程 + 终端管理界面')
    ap.add_argument('--host', default='0.0.0.0')
    ap.add_argument('--port', type=int, default=8787)
    ap.add_argument('--workers', type=int, default=0, help='worker 进程数，默认 CPU 核数（上限 8）')
    ap.add_argument('--token', default='', help='可选连接口令')
    ap.add_argument('--name', default='', help='本机名称（发现包 / api/ping 里显示）')
    ap.add_argument('--state', default='', help='状态文件路径，默认 exe/脚本同目录 state.json')
    ap.add_argument('--static', default='', help='页面目录，默认自动搜索（含内嵌兜底）')
    ap.add_argument('--no-https', action='store_true', help='关掉自签 HTTPS，只留 HTTP')
    ap.add_argument('--cert', default='', help='自己的证书 PEM（自签或正式）')
    ap.add_argument('--key', default='', help='自己的私钥 PEM')
    ap.add_argument('--db', default='', help='聊天记录 SQLite 路径，默认 exe/脚本同目录 chat.db')
    ap.add_argument('--db-cap', type=int, default=64, help='聊天记录上限 MB（默认 64，超出删最旧）')
    ap.add_argument('--no-db', action='store_true', help='关闭聊天记录持久化')
    ap.add_argument('--no-tui', action='store_true', help='关闭终端界面，只打日志')
    a = ap.parse_args()

    CFG = {'port': a.port, 'token': a.token, 'name': a.name, 'no_tui': a.no_tui,
           'workers': a.workers or min(8, max(2, os.cpu_count() or 2)), 'ansi': True}
    d = app_dir()                     # exe/脚本同目录：状态文件写这里
    STATE_PATH = a.state or os.path.join(d, 'state.json')
    static_root = find_static(a.static)
    TLS_ON = not a.no_https
    TLS = ensure_cert(a.cert, a.key) if TLS_ON else (None, None)
    if not a.no_db:
        DB_CAP = max(1, a.db_cap) * 1024 * 1024
        db_open(a.db or os.path.join(d, 'chat.db'))
    STATS['start'] = now()
    load_state()

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # 故意不开 SO_REUSEPORT：POSIX 靠 fork 继承同一个 fd，Windows 靠 socket.share，
    # 都不需要它。开了反而会让误启动的第二个实例悄悄抢走一半连接（设备互相看不见）。
    try:
        listener.bind((a.host, a.port))
    except OSError as e:
        print('端口 %d 绑定失败：%s' % (a.port, e))
        print('可能已经有一个 LanChatServer 在跑了，或端口被别的程序占用。')
        sys.exit(1)
    listener.listen(256); listener.settimeout(0)
    LISTENER = listener

    ctx = mp.get_context('spawn' if IS_NT else 'fork')
    IN_Q = ctx.Queue()
    SNAP = ctx.Array('c', 262144)      # 256KB 共享快照，足够装下几百台设备
    publish(force=True)
    procs = []
    for i in range(CFG['workers']):
        q = ctx.Queue()
        p = ctx.Process(target=worker_main,
                        args=(i, q, IN_Q, None if IS_NT else listener, static_root, SNAP, TLS),
                        name='lanchat-worker-%d' % i, daemon=True)
        p.start(); OUT_QS[p.pid] = q; procs.append((p.pid, q))
        log('worker #%d 启动  pid=%s' % (i, p.pid))

    threading.Thread(target=hub_loop, daemon=True).start()
    stop = threading.Event()
    if IS_NT:
        threading.Thread(target=master_acceptor, args=(listener, static_root, procs), daemon=True).start()
    # POSIX：worker 继承 listener，acceptor 同时分流 HTTP 与 WS，master 不参与 accept
    threading.Thread(target=discovery_beacon, args=(stop,), daemon=True).start()

    print('\n  LAN Chat Server v%s  ·  %d 个 worker 进程' % (VERSION, CFG['workers']))
    print('  页面目录 %s' % static_root)
    for ip in lan_ips(): print('     http://%s:%d/' % (ip, a.port))
    if TLS_ON:
        for ip in lan_ips(): print('     https://%s:%d/  (自签，首次访问点「高级 → 继续」)' % (ip, a.port))
        print('  证书 %s' % TLS[0])
    if DB is not None: print('  聊天记录 %s（上限 %d MB，重启不丢）' % (a.db or os.path.join(d, 'chat.db'), a.db_cap))
    if a.token: print('  口令已开启（页面「连接设置」填同一个）')
    print('  状态文件 %s\n' % STATE_PATH)
    log('页面目录 %s · HTTPS %s' % (static_root, '开' if TLS_ON else '关'))

    if not a.no_tui:
        try: tui_loop(stop)
        except KeyboardInterrupt: stop.set()
    else:
        try:
            while not stop.is_set(): stop.wait(1)
        except KeyboardInterrupt: stop.set()

    print('\n正在关停…')
    for pid, q in procs:
        try: q.put(('stop',))
        except Exception: pass
    for p in ctx.active_children():
        p.terminate(); p.join(timeout=1)
    save_state(); listener.close()
    if DB is not None:
        try: DB.commit(); DB.close()
        except Exception: pass
    print('已退出，状态与聊天记录已保存。')


if __name__ == '__main__':
    main()
