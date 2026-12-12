/**
 * LAN Chat · 前端（零依赖）
 *
 * 开页自动寻找服务 → WebSocket 注册 → 在线设备 / 群 / 连接记录 →
 * 文字 · 照片（直接渲染）· 语音（<audio>）· 任意文件（分片转发）
 */
(function () {
'use strict';

var $ = function (id) { return document.getElementById(id); };
var LS = {
  id: 'lanchat_id', name: 'lanchat_name', hosts: 'lanchat_hosts',
  token: 'lanchat_token', peers: 'lanchat_peers', rooms: 'lanchat_rooms'
};
function jget(k, d) { try { var v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch (e) { return d; } }
function jset(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
  return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
function fmtSize(n) { for (var u of ['B','KB','MB','GB']) { if (n < 1024) return (u==='B'?n:n.toFixed(1)) + u; n/=1024; } return n.toFixed(1)+'TB'; }
function fmtTime(ts) { var d = new Date(ts); return ('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2); }
function fmtDate(ts) { if (!ts) return '未记录'; var d=new Date(ts); return (d.getMonth()+1)+'/'+d.getDate()+' '+('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2); }
function shortId() { return (Date.now().toString(36) + Math.random().toString(36).slice(2,10)); }

var S = {
  id: jget(LS.id, ''), name: jget(LS.name, ''), token: jget(LS.token, ''),
  host: '', ws: null, peers: [], known: {}, rooms: [],
  target: { type: 'all', id: null, name: '大厅（所有人）' },
  incoming: {}, seen: {}, hist: jget(LS.hosts, []), histPeers: jget(LS.peers, {}),
  retry: 0, discovering: false, roomMode: 'create',
  recorder: null, recChunks: [], recStart: 0
};
if (!S.id) { S.id = 'dev-' + shortId(); jset(LS.id, S.id); }
if (!S.name) {
  var ua = navigator.userAgent;
  var plat = /iPhone|iPad|Android|Mobile/i.test(ua) ? '手机' : (/Mac/i.test(ua) ? 'Mac' : (/Win/i.test(ua) ? '电脑' : '设备'));
  S.name = plat + '-' + S.id.slice(-4); jset(LS.name, S.name);
}

function toast(msg) {
  var t = $('toast'); t.textContent = msg; t.hidden = false;
  clearTimeout(t._t); t._t = setTimeout(function () { t.hidden = true; }, 2600);
}
function connState(txt, ok) {
  $('conn-txt').textContent = txt;
  $('conn-dot').className = 'dot' + (ok ? '' : ' off');
}

/* ══════════════════ 自动寻找服务 ══════════════════ */
function candidates() {
  var out = [], seen = {};
  function add(h) { if (h && !seen[h]) { seen[h] = 1; out.push(h); } }
  if (/^https?:$/.test(location.protocol)) add(location.host);
  (S.hist || []).forEach(add);
  var ports = [8787, 9000, 8080];
  var base = location.hostname;
  var guesses = ['localhost', '127.0.0.1', '192.168.1.1', '192.168.0.1', '10.0.0.1'];
  if (base && !/^(localhost|127\.0\.0\.1)$/.test(base)) {
    var seg = base.split('.');
    if (seg.length === 4) guesses.unshift(seg[0]+'.'+seg[1]+'.'+seg[2]+'.1', base);
  }
  guesses.forEach(function (h) { ports.forEach(function (p) { add(h + ':' + p); }); });
  return out.slice(0, 26);
}

/* 从 HTTPS 打开时用 https/wss（自签证书在浏览器里点过「继续」即被本源信任）；
   从 http:// 或 file:// 打开时仍走明文，单端口两侧都能接。 */
function scheme() { return location.protocol === 'https:' ? 'https://' : 'http://'; }
function wsscheme() { return location.protocol === 'https:' ? 'wss://' : 'ws://'; }

function probe(host) {
  return new Promise(function (resolve) {
    var ctl = new AbortController(), done = false;
    var t = setTimeout(function () { if (!done) { done = true; ctl.abort(); resolve(null); } }, 1100);
    fetch(scheme() + host + '/api/ping', { signal: ctl.signal, mode: 'cors' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) { if (!done) { done = true; clearTimeout(t); resolve(j && j.service === 'lan-chat' ? host : null); } })
      .catch(function () { if (!done) { done = true; clearTimeout(t); resolve(null); } });
  });
}

async function discover(manual) {
  if (S.discovering) return;
  S.discovering = true;
  var found = null;
  // 由服务自己托管的页面：同源直接命中，不做任何多余探测（开页即连，零噪音）
  if (!manual && /^https?:$/.test(location.protocol)) found = await probe(location.host);
  if (!found) {
    var cands = manual ? [manual] : candidates().slice(1);
    $('scan').hidden = false;
    $('scan-msg').textContent = '正在探测 ' + cands.length + ' 个候选地址（历史记录 / 常见网关）';
    var results = await Promise.all(cands.map(probe));
    for (var i = 0; i < results.length; i++) { if (results[i]) { found = results[i]; break; } }
  }
  S.discovering = false;
  if (!found) {
    connState('未找到服务', false);
    $('scan-msg').textContent = location.protocol === 'https:'
      ? 'HTTPS 下不会去探测 http 地址。请直接打开服务端终端里的 https://IP:8787/，首次访问点「高级 → 继续」信任自签证书后即自动连上。'
      : '没找到服务。确认电脑上运行了 LanChatServer.exe，且在同一 WiFi；也可以手动填 IP。';
    S.retry++;
    setTimeout(function () { discover(); }, Math.min(15000, 3000 + S.retry * 1000));
    return;
  }
  S.host = found;
  S.hist = [found].concat((S.hist || []).filter(function (h) { return h !== found; })).slice(0, 8);
  jset(LS.hosts, S.hist);
  $('host-txt').textContent = found;
  $('scan').hidden = true;
  $('app').hidden = false;
  connect();
}

/* ══════════════════ WebSocket ══════════════════ */
function send(o) { if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(o)); }

function connect() {
  if (S.ws) { try { S.ws.close(); } catch (e) {} }
  connState('连接中', false);
  var ws;
  try { ws = new WebSocket(wsscheme() + S.host + '/ws'); } catch (e) { connState('地址无效', false); return; }
  S.ws = ws;
  ws.onopen = function () {
    connState('已连接', true); S.retry = 0;
    send({ type: 'register', id: S.id, name: S.name, token: S.token });
  };
  ws.onmessage = function (e) {
    var m; try { m = JSON.parse(e.data); } catch (err) { return; }
    dispatch(m);
  };
  ws.onclose = function () {
    connState('已断开，重试中', false);
    setTimeout(function () { if (S.ws === ws) connect(); }, 1200);
  };
  ws.onerror = function () {};
}

function dispatch(m) {
  var t = m.type;
  if (t === 'hello') {
    $('me-id').textContent = m.you.id;
    $('worker-txt').textContent = (m.workers ? m.workers + ' workers' : '');
    S.peers = m.peers || []; S.known = m.known || {}; S.rooms = m.rooms || [];
    mergeKnown(m.peers, m.known);
    sys('已连上 ' + S.host + '，本机是 ' + m.you.name);
    renderAll();
    loadHistory();
    setInterval(function () { send({ type: 'ping' }); }, 25000);
    return;
  }
  if (t === 'history') {
    // 只认当前会话的响应，防止快速切换时旧结果盖回来
    var t2 = S.target;
    var sc = t2.type === 'room' ? 'room' : (t2.type === 'device' ? 'device' : 'all');
    if (m.scope === sc && (m.target || '') === (t2.id || '')) {
      (m.items || []).forEach(renderHist);
      if (m.count) sys('已恢复 ' + m.count + ' 条聊天记录');
    }
    return;
  }
  if (t === 'presence') {
    S.peers = m.peers || []; S.known = m.known || {};
    mergeKnown(S.peers, S.known); renderAll(); return;
  }
  if (t === 'rooms') { S.rooms = m.rooms || []; jset(LS.rooms, S.rooms); renderRooms(); return; }
  if (t === 'invite') { toast('你被拉进群「' + (m.room && m.room.name) + '」'); return; }
  if (t === 'error') { toast(m.message || '出错了'); return; }
  if (t === 'msg') {
    if (m.id && S.seen[m.id]) return;      // 同设备多标签页不重复回显
    if (m.id) S.seen[m.id] = 1;
    if (m.kind === 'text') { if (isRelevant(m)) bubble(m, m.text); }
    else collect(m);
    return;
  }
}

/* 服务端已把分片重组好，历史媒体直接渲染，不依赖实时 collect() */
function renderHist(m) {
  if (m.id && S.seen[m.id]) return;
  if (m.id) S.seen[m.id] = 1;
  if (!isRelevant(m)) return;
  if (m.kind === 'text') { bubble(m, m.text); return; }
  var url = 'data:' + (m.mime || 'application/octet-stream') + ';base64,' + (m.data || '');
  showMedia(m, url);
}

function loadHistory() {
  var o = { type: 'history', limit: 120 }, r = route();
  for (var k in r) o[k] = r[k];
  send(o);
}

function mergeKnown(peers, known) {
  var h = S.histPeers;
  (peers || []).forEach(function (p) {
    h[p.id] = { name: p.name, ip: p.ip, lastSeen: Date.now() };
  });
  Object.keys(known || {}).forEach(function (id) {
    var k = known[id];
    if (!h[id]) h[id] = { name: k.name, ip: k.ip, lastSeen: k.lastSeen };
    else { h[id].name = k.name || h[id].name; h[id].lastSeen = Math.max(h[id].lastSeen || 0, k.lastSeen || 0); }
  });
  jset(LS.peers, h);
}

/* ══════════════════ 侧栏渲染 ══════════════════ */
function renderAll() { renderPeers(); renderRooms(); renderKnown(); refreshTitle(); }

function renderPeers() {
  $('cnt-peers').textContent = S.peers.length;
  $('badge-all').textContent = S.peers.length || '';
  var online = {}; S.peers.forEach(function (p) { online[p.id] = 1; });
  var html = S.peers.filter(function (p) { return p.id !== S.id; }).map(function (p) {
    return '<div class="peer' + (S.target.type === 'device' && S.target.id === p.id ? ' active' : '') +
      '" data-id="' + esc(p.id) + '"><span class="ico">●</span><span class="txt">' + esc(p.name) +
      '<div class="sub">' + esc(p.ip || '') + '</div></span></div>';
  }).join('');
  $('peer-list').innerHTML = html || '<div class="empty">暂时只有你一台设备</div>';
  Array.prototype.forEach.call($('peer-list').querySelectorAll('.peer'), function (el) {
    el.onclick = function () {
      var p = S.peers.filter(function (x) { return x.id === el.dataset.id; })[0];
      if (p) setTarget('device', p.id, p.name);
    };
  });
  var pick = $('room-pick');
  if (!$('modal-room').hidden) {
    pick.innerHTML = S.peers.filter(function (p) { return p.id !== S.id; }).map(function (p) {
      return '<label><input type="checkbox" value="' + esc(p.id) + '"><span>' + esc(p.name) +
        '</span><span class="sub">' + esc(p.ip || '') + '</span></label>';
    }).join('') || '<div class="empty">没有其他在线设备</div>';
  }
  $('nav-all').className = 'item' + (S.target.type === 'all' ? ' active' : '');
}

function renderRooms() {
  $('cnt-rooms').textContent = S.rooms.length;
  $('room-list').innerHTML = S.rooms.map(function (r) {
    return '<div class="room' + (S.target.type === 'room' && S.target.id === r.id ? ' active' : '') +
      '" data-id="' + esc(r.id) + '"><span class="ico">◆</span><span class="txt">' + esc(r.name) +
      '<div class="sub">' + (r.members.length + 1) + ' 人</div></span></div>';
  }).join('') || '<div class="empty">点 ＋ 拉几个设备建群</div>';
  Array.prototype.forEach.call($('room-list').querySelectorAll('.room'), function (el) {
    el.onclick = function () {
      var r = S.rooms.filter(function (x) { return x.id === el.dataset.id; })[0];
      if (r) setTarget('room', r.id, r.name);
    };
  });
}

function renderKnown() {
  var h = S.histPeers, ids = Object.keys(h).filter(function (id) { return id !== S.id; });
  ids.sort(function (a, b) { return (h[b].lastSeen || 0) - (h[a].lastSeen || 0); });
  $('cnt-known').textContent = ids.length;
  var online = {}; S.peers.forEach(function (p) { online[p.id] = 1; });
  $('known-list').innerHTML = ids.map(function (id) {
    var k = h[id];
    return '<div class="known' + (online[id] ? '' : ' off') + '" data-id="' + esc(id) + '">' +
      '<span class="ico">' + (online[id] ? '●' : '○') + '</span><span class="txt">' + esc(k.name || id.slice(0, 8)) +
      '<div class="sub">' + fmtDate(k.lastSeen) + ' · ' + esc(k.ip || '') + '</div></span></div>';
  }).join('') || '<div class="empty">还没有连接记录</div>';
  Array.prototype.forEach.call($('known-list').querySelectorAll('.known'), function (el) {
    el.onclick = function () {
      var id = el.dataset.id, k = h[id] || {};
      if (!online[id]) { toast('这台设备当前不在线，等它开页后可直接聊'); }
      setTarget('device', id, k.name || id.slice(0, 8));
    };
  });
}

function refreshTitle() {
  var t = S.target;
  $('chat-title').textContent = t.name;
  var sub = '在同一局域网下开页的设备都在这里';
  if (t.type === 'device') sub = '私聊 · ' + (S.peers.some(function (p) { return p.id === t.id; }) ? '对方在线' : '对方当前离线');
  if (t.type === 'room') {
    var r = S.rooms.filter(function (x) { return x.id === t.id; })[0];
    sub = r ? (r.members.length + 1) + ' 人 · 群消息只发给成员' : '群';
  }
  $('chat-sub').textContent = sub;
  $('btn-invite').hidden = t.type !== 'room';
  $('btn-leave').hidden = t.type !== 'room';
}

function setTarget(type, id, name) {
  S.target = { type: type, id: id, name: name };
  refreshTitle(); renderPeers(); renderRooms();
  $('side').classList.remove('open');
  // 会话视图互不串台：清空后按目标重新拉历史（大厅消息会并入，所以仍看得见）
  $('msgs').innerHTML = ''; S.incoming = {}; S.seen = {};
  loadHistory();
}

function route() {
  var t = S.target, o = {};
  if (t.type === 'room') o.room = t.id;
  else if (t.type === 'device') o.to = t.id;
  else o.all = true;
  return o;
}

/* ══════════════════ 消息渲染 ══════════════════ */
function sys(text) {
  var d = document.createElement('div');
  d.className = 'msg sys'; d.innerHTML = '<div class="bubble">' + esc(text) + '</div>';
  $('msgs').appendChild(d); scroll();
}
function scroll() { var el = $('msgs'); el.scrollTop = el.scrollHeight + 400; }

function bubble(m, html, cls) {
  var mine = m.from === S.id || m.from === '__self__';
  var d = document.createElement('div');
  d.className = 'msg' + (mine ? ' mine' : '') + (cls ? ' ' + cls : '');
  d.innerHTML = '<div class="msg-head"><b>' + esc(m.fromName || '?') + '</b><span>' +
    fmtTime(m.ts || Date.now()) + '</span></div><div class="bubble">' + html + '</div>';
  $('msgs').appendChild(d); scroll();
  return d;
}

function isRelevant(m) {
  var t = S.target;
  if (m.all) return true;            // 大厅消息在私聊 / 群里也看得见
  if (m.room) return t.type === 'room' && t.id === m.room;
  if (m.to && m.to !== S.id) return t.type === 'device' && t.id === m.to;   // 我发出的
  if (m.to === S.id) return t.type === 'device' && t.id === m.from;         // 发给我的
  return false;
}

/* ══════════════════ 分片收发（图片 / 语音 / 文件） ══════════════════ */
var CHUNK = 49152;   // 3 的倍数：各片 base64 可直接拼接成完整 base64

function toB64(buf) {
  var bytes = new Uint8Array(buf), s = '';
  for (var i = 0; i < bytes.length; i += 8192) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
  return btoa(s);
}

function sendBlob(file, kind, duration) {
  var reader = new FileReader();
  reader.onload = function () {
    var b64 = toB64(reader.result);
    var total = Math.max(1, Math.ceil(b64.length / CHUNK));
    var fid = shortId();
    var tip = $('up-tip');
    tip.hidden = false; tip.textContent = '发送中 ' + file.name + ' 0%';
    for (var i = 0; i < total; i++) {
      var o = { type: 'msg', kind: kind, fid: fid, i: i, total: total,
                data: b64.slice(i * CHUNK, (i + 1) * CHUNK),
                name: file.name, size: file.size, mime: file.type || 'application/octet-stream' };
      if (duration) o.duration = duration;
      var r = route(); for (var k in r) o[k] = r[k];
      send(o);
      tip.textContent = '发送中 ' + file.name + ' ' + Math.round((i + 1) / total * 100) + '%';
    }
    setTimeout(function () { tip.hidden = true; }, 900);
    var m = { from: '__self__', fromName: S.name, ts: Date.now(), kind: kind,
              name: file.name, size: file.size, mime: file.type, duration: duration };
    // 本地回显：等分片组装逻辑同一套渲染
    showMedia(m, 'data:' + (file.type || 'application/octet-stream') + ';base64,' + b64);
    if (!isRelevant(m)) {} // 目标视图外也不额外处理，统一滚到当前会话
  };
  reader.readAsArrayBuffer(file);
}

function collect(m) {
  if (!isRelevant(m)) return;      // 只渲染当前会话，避免串台
  var key = m.fid, r = S.incoming[key];
  if (!r) {
    r = S.incoming[key] = { chunks: [], total: m.total, got: 0, meta: m };
    var d = bubble(m, '<div class="file-card"><span class="fi">▤</span><span class="fn">' +
      esc(m.name || '接收中') + '</span></div><div class="prog"><i style="width:0%"></i></div>', 'pending');
    r.el = d;
  }
  if (r.chunks[m.i] === undefined) { r.chunks[m.i] = m.data; r.got++; }
  var bar = r.el.querySelector('.prog i');
  if (bar) bar.style.width = Math.round(r.got / r.total * 100) + '%';
  if (r.got < r.total) return;
  var b64 = r.chunks.join('');
  delete S.incoming[key];
  var mime = m.mime || 'application/octet-stream';
  showMedia(m, 'data:' + mime + ';base64,' + b64, r.el);
}

function showMedia(m, url, el) {
  var kind = m.kind, html = '', mime = m.mime || '';
  if (kind === 'image' || /^image\//.test(mime)) {
    html = '<img src="' + url + '" alt="' + esc(m.name || '照片') + '">';
  } else if (kind === 'voice' || /^audio\//.test(mime)) {
    html = '<audio controls src="' + url + '"></audio>' +
      '<div class="sub">语音 ' + (m.duration ? (m.duration / 1000).toFixed(1) + 's · ' : '') + esc(m.name || '') + '</div>';
  } else {
    html = '<div class="file-card"><span class="fi">▤</span><span class="fn">' + esc(m.name || '文件') +
      '<div class="sub">' + fmtSize(m.size || 0) + '</div></span>' +
      '<a href="' + url + '" download="' + esc(m.name || 'file') + '">下载</a></div>';
  }
  var node = el;
  if (el) {
    el.className = el.className.replace('pending', '');
    el.querySelector('.bubble').innerHTML = html;
    scroll();
  } else {
    node = bubble(m, html);
  }
  if (kind === 'image' || /^image\//.test(mime)) {
    var img = node && node.querySelector('.bubble img');
    if (img) img.onclick = function () { $('img-big').src = url; $('modal-img').hidden = false; };
  }
}

function sendText() {
  var v = $('input').value.trim();
  if (!v) return;
  var o = { type: 'msg', kind: 'text', text: v }, r = route();
  for (var k in r) o[k] = r[k];
  send(o);
  bubble({ from: '__self__', fromName: S.name, ts: Date.now(), kind: 'text' }, esc(v));
  $('input').value = ''; $('input').style.height = '';
}

/* ══════════════════ 群 ══════════════════ */
function openRoom(mode) {
  S.roomMode = mode;
  $('room-modal-title').textContent = mode === 'create' ? '拉群' : '拉人进群';
  $('room-name-row').hidden = mode !== 'create';
  $('room-name').value = '';
  $('modal-room').hidden = false;   // 先显示：renderPeers 只在弹窗可见时填充勾选列表
  renderPeers();
}
function picked() {
  return Array.prototype.map.call($('room-pick').querySelectorAll('input:checked'), function (x) { return x.value; });
}
function doRoom() {
  var ids = picked();
  if (!ids.length) { toast('至少勾一台设备'); return; }
  if (S.roomMode === 'create') {
    send({ type: 'room-create', name: $('room-name').value.trim() || ('群 ' + ids.length + ' 人'),
           id: 'r' + shortId(), members: ids });
  } else {
    send({ type: 'room-invite', room: S.target.id, members: ids });
  }
  $('modal-room').hidden = false; $('modal-room').hidden = true;
  toast('已提交');
}

/* ══════════════════ 录音（不支持时降级为选音频文件） ══════════════════ */
var canRecord = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
var voiceInput = document.createElement('input');
voiceInput.type = 'file'; voiceInput.accept = 'audio/*'; voiceInput.hidden = true;
document.body.appendChild(voiceInput);
voiceInput.onchange = function () {
  if (voiceInput.files[0]) sendBlob(voiceInput.files[0], 'voice');
  voiceInput.value = '';
};

async function startRec() {
  if (!canRecord) return;
  try {
    var stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    S.recChunks = []; S.recStart = Date.now();
    var mr = new MediaRecorder(stream);
    S.recorder = mr;
    mr.ondataavailable = function (e) { if (e.data.size) S.recChunks.push(e.data); };
    mr.onstop = function () {
      var blob = new Blob(S.recChunks, { type: mr.mimeType || 'audio/webm' });
      var f = new File([blob], '语音_' + new Date().toISOString().slice(11,19).replace(/:/g,'-') + '.webm',
                       { type: blob.type });
      if (blob.size > 0) sendBlob(f, 'voice', Date.now() - S.recStart);
      stream.getTracks().forEach(function (t) { t.stop(); });
      S.recorder = null;
    };
    mr.start();
    $('btn-voice').classList.add('rec'); $('rec-tip').hidden = false;
  } catch (e) {
    canRecord = false; toast('浏览器不允许录音（局域网 HTTP），改为选音频文件'); voiceInput.click();
  }
}
function stopRec() {
  $('btn-voice').classList.remove('rec'); $('rec-tip').hidden = true;
  if (S.recorder && S.recorder.state === 'recording') S.recorder.stop();
}

/* ══════════════════ 事件绑定 ══════════════════ */
function bind() {
  $('btn-send').onclick = sendText;
  $('input').onkeydown = function (e) {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendText(); }
  };
  $('input').oninput = function () { this.style.height = 'auto'; this.style.height = Math.min(120, this.scrollHeight) + 'px'; };
  $('me-name').value = S.name;
  $('me-name').onchange = function () {
    S.name = this.value.trim().slice(0, 32) || S.name; jset(LS.name, S.name);
    send({ type: 'rename', name: S.name }); toast('设备名已改');
  };
  $('nav-all').onclick = function () { setTarget('all', null, '大厅（所有人）'); };
  $('btn-refresh').onclick = function () { send({ type: 'ping' }); toast('已刷新'); };
  $('btn-create-room').onclick = function () { openRoom('create'); };
  $('btn-invite').onclick = function () { openRoom('invite'); };
  $('btn-leave').onclick = function () {
    if (!confirm('退出这个群？')) return;
    send({ type: 'room-leave', room: S.target.id }); setTarget('all', null, '大厅（所有人）');
  };
  $('btn-room-ok').onclick = doRoom;
  $('btn-toggle-known').onclick = function () { $('known-list').hidden = !$('known-list').hidden; };
  $('btn-menu').onclick = function () { $('side').classList.toggle('open'); };
  $('btn-image').onclick = function () { $('file-image').click(); };
  $('btn-file').onclick = function () { $('file-any').click(); };
  $('file-image').onchange = function () {
    Array.prototype.forEach.call(this.files, function (f) { sendBlob(f, 'image'); }); this.value = '';
  };
  $('file-any').onchange = function () {
    Array.prototype.forEach.call(this.files, function (f) { sendBlob(f, 'file'); }); this.value = '';
  };
  $('btn-voice').addEventListener('pointerdown', function (e) { if (canRecord) { e.preventDefault(); startRec(); } });
  $('btn-voice').addEventListener('pointerup', stopRec);
  $('btn-voice').addEventListener('pointerleave', stopRec);
  $('btn-voice').addEventListener('click', function () { if (!canRecord) voiceInput.click(); });

  $('btn-settings').onclick = function () {
    $('set-host').value = S.host; $('set-token').value = S.token; $('set-name').value = S.name;
    $('modal-settings').hidden = false;
  };
  $('btn-set-ok').onclick = function () {
    var h = $('set-host').value.trim().replace(/^https?:\/\//, '').replace(/\/$/, '');
    if (h) { S.host = h; $('host-txt').textContent = h;
      S.hist = [h].concat((S.hist||[]).filter(function(x){return x!==h;})).slice(0,8); jset(LS.hosts, S.hist); }
    S.token = $('set-token').value.trim(); jset(LS.token, S.token);
    S.name = $('set-name').value.trim().slice(0,32) || S.name; jset(LS.name, S.name); $('me-name').value = S.name;
    $('modal-settings').hidden = true; connect();
  };
  $('scan-go').onclick = function () {
    var h = $('scan-host').value.trim().replace(/^https?:\/\//, '').replace(/\/$/, '');
    if (h) { S.discovering = false; discover(h); }
  };
  $('scan-host').onkeydown = function (e) { if (e.key === 'Enter') $('scan-go').click(); };
  Array.prototype.forEach.call(document.querySelectorAll('[data-close]'), function (b) {
    b.onclick = function () {
      Array.prototype.forEach.call(document.querySelectorAll('.modal'), function (m) { m.hidden = true; });
    };
  });
  // 拖文件进窗口
  var dragN = 0;
  window.addEventListener('dragenter', function (e) { e.preventDefault(); if (++dragN) $('drop').hidden = false; });
  window.addEventListener('dragover', function (e) { e.preventDefault(); });
  window.addEventListener('dragleave', function () { if (--dragN <= 0) { dragN = 0; $('drop').hidden = true; } });
  window.addEventListener('drop', function (e) {
    e.preventDefault(); dragN = 0; $('drop').hidden = true;
    Array.prototype.forEach.call(e.dataTransfer.files, function (f) {
      sendBlob(f, /^image\//.test(f.type) ? 'image' : (/^audio\//.test(f.type) ? 'voice' : 'file'));
    });
  });
}

bind();
$('host-txt').textContent = '自动寻找中';
discover();
})();
