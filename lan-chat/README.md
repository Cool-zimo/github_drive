# LAN Chat · 局域网聊天器

一台电脑跑服务端，同一个 WiFi 下的手机 / 电脑打开页面就自动连上，
互相发**文字、照片（直接渲染）、语音、任意文件**，能看见**所有开了页面的设备**，
点谁跟谁私聊，也能**拉几个设备建群**。**设备连接记录与群会保留**，重启服务不丢。

```
┌─ 你的电脑 ──────────────────────────────────────────┐
│  LanChatServer.exe                                   │
│  ├─ 终端管理界面（在线设备 / 群 / 统计 / 日志）        │
│  ├─ Master：状态权威 + 路由决策 + 持久化 state.json   │
│  └─ Worker × N：WebSocket 连接 / 分片转发            │
│  同时托管页面：http://192.168.x.x:8787/              │
└──────────────┬───────────────┬──────────────┬───────┘
         手机 A          平板 B          电脑 C
      开页即自动寻找 → 注册 → 出现在所有人的设备列表里
```

## 快速开始（Windows）

1. 双击 **`build_exe.bat`**（第一次会装一次 PyInstaller，需要联网）
2. 生成 **`dist\LanChatServer.exe`**，双击运行，弹出终端管理界面：

```
╔══════════════════════════════════════════════════════════════════════╗
║  LAN CHAT SERVER  v1.0.0   多进程 · 零依赖 · 局域网                    ║
╚══════════════════════════════════════════════════════════════════════╝
   ▸  http://192.168.1.7:8787/     信令 ws://192.168.1.7:8787/ws
   运行 3m12s │ worker 4 进程 │ 连接 3 │ 消息 128 │ 转发 4.2MB │ 累计接入 9

  在线设备（3）
  名称            设备ID   IP            连接   标签  在线   worker
  ● 客厅电脑      dev-a1b2 192.168.1.7   a3f2c1 1    2m30s 2148
  ● 小明的手机    dev-c3d4 192.168.1.12  91b8e0 1    1m05s 2149
```

3. 同一 WiFi 下的设备浏览器打开 **终端里显示的那个 http 地址**。开页即自动寻找、自动连接、自动出现在别人的设备列表里。

> 第一次运行如果 Windows Defender 弹「允许访问网络」，勾**专用网络**并允许；
> 防火墙会拦住其它设备访问 8787，允许即可。

不想打包也可以直接跑：

```bash
python3 LanChatServer.py                       # Linux / macOS / 有 Python 的 Windows
python3 LanChatServer.py --port 9000 --workers 4 --token abc --name 客厅主机
```

## 终端管理界面

每秒刷新，显示：服务地址与信令地址、运行时长、worker 进程数、当前连接数、
累计消息数 / 转发流量 / 累计接入次数、**在线设备表**（名称 / 设备ID / IP / 标签数 /
在线时长 / 归属 worker）、群列表、设备连接记录数、最近 8 条事件日志。

| 键 | 作用 |
|---|---|
| `q` | 优雅退出（关 worker、落盘状态） |
| `k <连接码/设备ID/名称>` | 踢掉匹配的连接（连接码就是「连接」列那 6 位短码） |
| `b <文字>` | 向所有设备发服务器公告 |
| `s` | 立即把群与连接记录写入 state.json |
| `?` | 帮助 |

`--no-tui` 关闭界面、只打日志，适合放到后台或做服务。

## 支持多进程

控制面 / 数据面分离，不是多线程伪装：

- **Master**：唯一状态权威。维护 `CONNS / KNOWN / ROOMS / STATS`，做路由决策与持久化；跑终端界面。
- **Worker × N**（默认 CPU 核数，上限 8）：真正持有 TCP/WebSocket 连接、解帧、发帧。
- **IPC**：worker → master 一个事件队列；master → 每个 worker 一个指令队列。
  广播 / 群发 / 私聊由 master 按 `cid → worker pid` 分组，一次 IPC 一组。
- **跨平台**：POSIX 用 `fork` 继承同一个 listening fd，各 worker 自行 `accept`；
  Windows 用 `spawn + socket.share()/fromshare()` 由 master 轮询分发连接句柄。
- **共享快照**：`multiprocessing.Array` 256KB 存实时状态 JSON，
  任意 worker 收到 `/api/status` 都能读到权威在线列表（否则 fork 后各进程内存是旧快照）。
- 故意**不开 SO_REUSEPORT**：误开第二个实例会直接报端口占用，而不是悄悄抢走一半连接。

## 功能对照

| 你要的 | 实现 |
|---|---|
| 传文字 | 大厅广播 / 私聊 / 群聊；Enter 发送、Shift+Enter 换行 |
| 传照片（直接渲染） | 选图或拖进窗口 → 分片转发 → `<img>` 直接显示，点击放大 |
| 传语音 | 按住「语音」录 MediaRecorder；不支持时降级为选音频文件 → `<audio controls>` |
| 传文件 | 选文件 / 拖拽 → 48KB 分片 → 接收端重组为 dataURL → 下载按钮 |
| 暴露所有开了 page 的设备 | `presence` 推送按 deviceId 去重的在线列表，改名 / 上线下线实时同步 |
| 跟某个人聊 | 点侧栏设备 → 私聊；多标签页同设备仍只算一台 |
| 拉群 | ＋ 勾选任意几台设备建群；群内还能「拉人进群」/「退出群」 |
| 保留连接记录 | 服务端 `state.json`（firstSeen / lastSeen / ip / name / 群定义）+ 浏览器 localStorage（设备ID、历史地址、历史设备） |
| 开 page 自动寻找 | 同源 `/api/ping` 即连；否则并发探测历史地址 / 常见网关 / 3 个端口，失败每 3~15s 自动重试；可手动填 IP；断线自动重连 |

## 自动寻找是怎么做的

1. 页面由 exe 自己托管时，`fetch('/api/ping')` 同源命中 → 立刻 `ws://同地址/ws` 注册，**零多余请求**。
2. 从别处打开页面时，按「历史成功地址 → 当前主机名 → 常见网关 → localhost」×
   `[8787, 9000, 8080]` 并发探测 `/api/ping`（服务端带 CORS 头），谁先回 `service=lan-chat` 连谁。
3. 服务端每 3 秒向 `255.255.255.255:8788` 发 UDP 发现包 `LANCHAT/1`，
   供同网段其它工具识别；TUI 与 `/api/ping` 会显示本机名。
4. 页面自己也有 localStorage 历史地址，第二次开更快；`连接设置` 里可改地址 / 口令 / 设备名。

## 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--host` | `0.0.0.0` | 监听地址 |
| `--port` | `8787` | HTTP + WS 同一端口 |
| `--workers` | CPU 核数（2~8） | worker 进程数 |
| `--token` | 空 | 可选口令，页面「连接设置」填同一个 |
| `--name` | 主机名 | 发现包 / `/api/ping` 里显示的主机名称 |
| `--state` | exe 同目录 `state.json` | 群与连接记录文件 |
| `--static` | `_MEIPASS` / 脚本目录 | 页面文件目录 |
| `--no-tui` | 关 | 关闭终端界面，只打日志 |

## 接口（想接别的客户端也能用）

- `GET /api/ping` → `{"ok":true,"service":"lan-chat","version":"1.0.0","workers":4,...}`
- `GET /api/status` → 实时在线设备、群、已知设备、统计（共享内存快照）
- `GET /ws` → WebSocket。客户端发 `{"type":"register","id":"...","name":"...","token":""}`
  后开始收发；消息统一 `{"type":"msg","kind":"text|image|voice|file","to":"设备ID"|"room":"群ID"|"all":true, ...}`
  二进制内容用 `fid / i / total / data(base64) / name / size / mime` 分片。
- 群：`room-create` / `room-invite` / `room-leave` / `room-remove`；`rename`；`ping`。

## 已知边界（说清楚，免得踩坑）

- **麦克风**：浏览器只允许 `localhost` 或 HTTPS 用 `getUserMedia`。
  局域网 `http://192.168.x.x` 下点「语音」会自动降级为**选一个音频文件发送**，
  语音照样能传、照样 `<audio>` 播放。要真按住录音，得给服务配 HTTPS 证书。
- **从 HTTPS 页面（如 GitHub Pages）打开**：浏览器会拦掉对局域网 `http://` 的
  混合内容请求，自动寻找失败。请用 exe 托管的 `http://` 地址，或手动填地址后走 HTTP。
- **无离线消息队列**：对方不在线时发的消息不会补投。连接记录会留着，
  等它开页后直接点名字就能聊。
- **同网段**：需要同一局域网 / 路由器没开 AP 隔离；跨网段、公网、NAT 后不通。
- **文件大小**：分片走 WebSocket JSON + base64（约 1.33× 膨胀），服务端单帧上限 16MB，
  每片 48KB；传几百 MB 的文件会吃内存，日常文档 / 照片 / 短语音没问题。
- 状态落盘在 exe 同目录 `state.json`，把它拷走就能搬连接记录；删掉等于清空。

## 文件

| 文件 | 作用 |
|---|---|
| `LanChatServer.py` | 多进程服务 + 终端管理界面（零第三方依赖，Python 3.8+） |
| `index.html` / `style.css` / `app.js` | 聊天页面（零第三方依赖） |
| `build_exe.bat` | Windows 一键打包 `dist\LanChatServer.exe` |
| `build_exe.sh` | Linux / macOS 打包单文件可执行程序 |
| `state.json` | 运行后生成：群定义 + 设备连接记录 |
