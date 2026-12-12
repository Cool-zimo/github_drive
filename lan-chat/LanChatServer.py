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
    python LanChatServer.py                       # 默认 0.0.0.0:8787，worker=CPU 核数
    python LanChatServer.py --port 9000 --workers 4
    python LanChatServer.py --token abc --name 客厅主机
    python LanChatServer.py --no-tui              # 无终端界面，纯日志（服务化）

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
import struct
import sys
import threading
import time
import uuid

VERSION = '1.0.0'
GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'   # RFC 6455
IS_NT = os.name == 'nt'
MAX_FRAME = 16 * 1024 * 1024       # 单帧上限 16MB（分片默认 48KB，留足余量）
DISCOVER_PORT = 8788

LISTENER = None                     # POSIX fork 后由 worker 继承
CFG = {}
IN_Q = None
OUT_QS = {}
STATE_PATH = ''
SNAP = None                         # 跨进程共享状态快照（mp.Array('c')）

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


def worker_main(idx, out_q, in_q, listener, static_root, snap):
    """数据面：持连接、解帧、上报事件、执行 master 指令。"""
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
                # Windows：master 把共享 socket 还原成真连接
                try:
                    sock = socket.fromshare(cmd[1])
                    sock.settimeout(0)
                    cid, ip = cmd[2], cmd[3]
                    c = Conn(sock, cid, ip)
                    with lock: conns[cid] = c
                    put('new', cid, {'ip': ip, 'pid': pid})
                    threading.Thread(target=handle, args=(c,), daemon=True).start()
                except Exception:
                    pass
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

    if t == 'msg':
        out = {'type': 'msg', 'id': m.get('id') or short(12), 'from': c['device'],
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
                    'stats': dict(STATS), 'workers': CFG.get('workers')}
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
        deliver(all_cids(), {'type': 'msg', 'id': short(12), 'from': '__server__',
                             'fromName': '服务器公告', 'ts': now(), 'kind': 'text',
                             'all': True, 'text': obj.get('text') or ''})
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
    global LISTENER, IN_Q, OUT_QS, CFG, STATE_PATH, SNAP
    mp.freeze_support()          # PyInstaller --onefile 必需
    ap = argparse.ArgumentParser(description='LAN Chat Server · 多进程 + 终端管理界面')
    ap.add_argument('--host', default='0.0.0.0')
    ap.add_argument('--port', type=int, default=8787)
    ap.add_argument('--workers', type=int, default=0, help='worker 进程数，默认 CPU 核数（上限 8）')
    ap.add_argument('--token', default='', help='可选连接口令')
    ap.add_argument('--name', default='', help='本机名称（发现包 / api/ping 里显示）')
    ap.add_argument('--state', default='', help='状态文件路径，默认 exe/脚本同目录 state.json')
    ap.add_argument('--static', default='', help='页面目录，默认脚本同目录')
    ap.add_argument('--no-tui', action='store_true', help='关闭终端界面，只打日志')
    a = ap.parse_args()

    CFG = {'port': a.port, 'token': a.token, 'name': a.name, 'no_tui': a.no_tui,
           'workers': a.workers or min(8, max(2, os.cpu_count() or 2)), 'ansi': True}
    d = app_dir()                     # exe/脚本同目录：状态文件写这里
    STATE_PATH = a.state or os.path.join(d, 'state.json')
    # PyInstaller --onefile 把页面解压到 _MEIPASS，状态仍落 exe 旁边
    static_root = a.static or getattr(sys, '_MEIPASS', None) or d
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
                        args=(i, q, IN_Q, None if IS_NT else listener, static_root, SNAP),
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
    for ip in lan_ips(): print('     http://%s:%d/' % (ip, a.port))
    if a.token: print('  口令已开启（页面「连接设置」填同一个）')
    print('  状态文件 %s\n' % STATE_PATH)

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
    print('已退出，状态已保存。')


if __name__ == '__main__':
    main()
