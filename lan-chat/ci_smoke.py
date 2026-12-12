#!/usr/bin/env python3
"""CI 冒烟测试：在真实 Windows runner 上验证 onefile exe。

覆盖 Windows 专有的 spawn + socket.share()/fromshare() 路径：
  启动 exe → /api/ping → 页面托管 → WS 握手 → register → presence → 私聊 → 广播
"""
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(ROOT, 'dist', 'LanChatServer.exe')
GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def ws_connect(port):
    s = socket.create_connection(('127.0.0.1', port), 5)
    s.settimeout(6)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall(('GET /ws HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n'
               'Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n'
               'Sec-WebSocket-Version: 13\r\n\r\n' % key).encode())
    buf = b''
    while b'\r\n\r\n' not in buf:
        buf += s.recv(4096)
    assert b'101 Switching Protocols' in buf, buf[:300]
    expect = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    assert ('Sec-WebSocket-Accept: ' + expect).encode() in buf, 'Accept 校验失败'
    return s, [buf.split(b'\r\n\r\n', 1)[1]]


def ws_send(s, obj):
    p = json.dumps(obj, ensure_ascii=False).encode()
    mask, n = os.urandom(4), len(p)
    head = bytes([0x81, 0x80 | 126]) + struct.pack('>H', n) if n >= 126 else bytes([0x81, 0x80 | n])
    s.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(p)))


def ws_read(s, box, timeout=6):
    s.settimeout(timeout)
    out = []

    def take(n):
        while len(box[0]) < n:
            box[0] += s.recv(65536)
        r, box[0] = box[0][:n], box[0][n:]
        return r

    try:
        while True:
            h = take(2)
            n = h[1] & 0x7f
            if n == 126:
                n = struct.unpack('>H', take(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', take(8))[0]
            out.append(json.loads(take(n).decode('utf-8', 'replace')))
    except (socket.timeout, BlockingIOError):
        pass
    return out


def main():
    assert os.path.isfile(EXE), '找不到 ' + EXE
    print('exe 大小: %d bytes' % os.path.getsize(EXE), flush=True)
    port = free_port()
    state = os.path.join(tempfile.gettempdir(), 'ci_smoke_state.json')
    log = os.path.join(tempfile.gettempdir(), 'ci_smoke_server.log')
    lf = open(log, 'wb')
    proc = subprocess.Popen([EXE, '--port', str(port), '--workers', '2', '--no-tui', '--state', state],
                            cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT)
    try:
        # 等 HTTP 起来
        ok = False
        for _ in range(60):
            try:
                with urllib.request.urlopen('http://127.0.0.1:%d/api/ping' % port, timeout=2) as f:
                    d = json.loads(f.read())
                assert d.get('service') == 'lan-chat' and d.get('workers') == 2, d
                ok = True
                break
            except Exception:
                if proc.poll() is not None:
                    break
                time.sleep(.4)
        assert ok, '服务未起来，日志:\n' + open(log, 'r', errors='replace').read()[-3000:]
        print('✅ exe 启动成功，/api/ping 返回 workers=2', flush=True)

        with urllib.request.urlopen('http://127.0.0.1:%d/' % port, timeout=5) as f:
            html = f.read()
        assert b'LAN Chat' in html or b'\xe5\xb1\x80\xe5\x9f\x9f\xe7\xbd\x91\xe8\x81\x8a\xe5\xa4\xa9' in html
        print('✅ 内嵌页面托管正常（%d bytes）' % len(html), flush=True)

        a, ba = ws_connect(port)
        b, bb = ws_connect(port)
        ws_send(a, {'type': 'register', 'id': 'ci-A', 'name': 'CI甲'})
        ws_send(b, {'type': 'register', 'id': 'ci-B', 'name': 'CI乙'})
        time.sleep(1.2)
        ma, mb = ws_read(a, ba), ws_read(b, bb)
        assert any(m['type'] == 'hello' and any(p['id'] == 'ci-A' for p in m['peers']) for m in ma), ma
        assert any(m['type'] == 'hello' for m in mb), mb
        print('✅ Windows spawn + socket.share 握手/注册/设备发现', flush=True)

        ws_send(a, {'type': 'msg', 'kind': 'text', 'to': 'ci-B', 'text': 'CI-PRIVATE'})
        time.sleep(.7)
        got = ws_read(b, bb)
        assert any(m.get('text') == 'CI-PRIVATE' for m in got), got
        print('✅ 跨 worker 私聊', flush=True)

        ws_send(a, {'type': 'msg', 'kind': 'text', 'all': True, 'text': 'CI-ALL'})
        time.sleep(.7)
        got = ws_read(b, bb)
        assert any(m.get('text') == 'CI-ALL' for m in got), got
        print('✅ 跨 worker 广播', flush=True)

        with urllib.request.urlopen('http://127.0.0.1:%d/api/status' % port, timeout=5) as f:
            st = json.loads(f.read())
        assert len(st['peers']) == 2, st['peers']
        print('✅ 共享内存快照 /api/status 在线 %s' % [p['name'] for p in st['peers']], flush=True)
        a.close(); b.close()
        print('\n冒烟测试全部通过', flush=True)
    finally:
        try:
            proc.terminate(); proc.wait(timeout=6)
        except Exception:
            proc.kill()
        lf.close()


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print('❌ 冒烟失败: %s' % e, flush=True)
        sys.exit(1)
