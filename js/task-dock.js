/**
 * 任务坞 —— 上传 / 下载 / 分享 的后台任务窗口
 *
 * 需求来源：传 98 个文件时，那个居中大弹窗把整个界面挡死了，
 * 想看看文件列表都不行。所以任务要能"挪开"——拖到边上变成小窗口贴着，
 * 主界面照常用。
 *
 * 规则：
 *   1. 大窗口标题栏可拖，拖到左右边缘松手 → 收成小窗口贴在那条边上
 *   2. 小窗口也能拖，拖到边上停靠，拖到中间就自由浮动
 *   3. 点小窗口 → 展开成大窗口（原地展开，不跳回屏幕中央）
 *   4. 多个任务可以各自占一个小窗口
 *   5. 小窗口超过 3 个 → 合并成一张「N 个任务处理中」，
 *      点开是全部任务的列表，再点某个任务看它的明细
 *
 * ★ 一个容易踩的点：容器是 pointer-events:none 的全屏覆盖层，
 *   每个窗口自己 pointer-events:auto。不这么做的话，
 *   坞会吃掉整个页面的点击，网盘就点不动了。
 */
const TaskDock = (() => {
    const MINI_LIMIT = 3;          // 超过这个数就合并
    const EDGE_SNAP = 90;          // 松手时距边缘多少 px 以内算"停靠"
    const POS_KEY = 'gd_taskdock_pos';

    const tasks = new Map();
    let seq = 0;
    let root = null;
    let openPanelId = null;        // 当前展开的任务 id
    let listPanelOpen = false;     // 合并列表面板是否打开
    let focusId = null;            // 列表面板里点开的某个任务
    let miniSuppressed = false;    // 打开"后台进程"面板时，小窗收进列表里

    function L(zh, en) {
        try {
            return (typeof I18n !== 'undefined' && String(I18n.current || '').indexOf('en') === 0) ? en : zh;
        } catch (e) { return zh; }
    }

    // ── 位置记忆 ──
    function loadPos() {
        try { return JSON.parse(localStorage.getItem(POS_KEY) || '{}'); } catch (e) { return {}; }
    }
    function savePos(p) {
        try { localStorage.setItem(POS_KEY, JSON.stringify(p)); } catch (e) {}
    }
    let pos = loadPos();

    // ── 容器 ──
    function ensureRoot() {
        if (root && document.body.contains(root)) return root;
        const old = document.getElementById('task-dock');
        if (old) old.remove();
        root = document.createElement('div');
        root.id = 'task-dock';
        document.body.appendChild(root);
        return root;
    }

    // ── 任务读写 ──
    function create(opts) {
        const id = 't' + (++seq);
        const t = {
            id,
            type: opts.type || 'upload',
            title: opts.title || '',
            items: (opts.items || []).map(n => ({ name: n, percent: 0, status: 'pending' })),
            percent: 0,
            note: opts.note || '',
            status: 'running',
            error: null,
            startedAt: Date.now(),
            finishedAt: 0,
            view: 'mini',
            dock: { edge: opts.edge || pos.edge || 'right', x: 0, y: 0, free: false },
            // 分享任务是单条进度，没有子项列表
            single: !!opts.single
        };
        tasks.set(id, t);
        // 默认展开：第一次总是让人看见细节，之后才收成小窗
        if (opts.expand !== false) { openPanelId = id; t.view = 'expanded'; }
        render();
        return id;
    }

    function get(id) { return tasks.get(id); }

    function updateItem(id, index, percent) {
        const t = tasks.get(id); if (!t) return;
        const it = t.items[index];
        if (!it) return;
        it.percent = Math.max(0, Math.min(100, Math.round(percent || 0)));
        it.status = it.percent >= 100 ? 'done' : 'active';
        recompute(t);
        render();
    }

    function setItemDone(id, index) {
        const t = tasks.get(id); if (!t) return;
        const it = t.items[index]; if (!it) return;
        it.percent = 100; it.status = 'done';
        recompute(t);
        render();
    }

    function setNote(id, msg) {
        const t = tasks.get(id); if (!t) return;
        t.note = msg || '';
        render();
    }

    function setPercent(id, percent, note) {
        const t = tasks.get(id); if (!t) return;
        let pct = Math.max(0, Math.min(100, Math.round(percent || 0)));
        // ★ 只增不减：分享是多阶段流程，各阶段独立算百分比，
        //   阶段切换时若新阶段从较小值起步，进度条会往回缩看着像卡住。
        if (t.status === 'running' && pct < (t.percent || 0)) pct = t.percent;
        t.percent = pct;
        if (note !== undefined) t.note = note;
        render();
    }

    function recompute(t) {
        if (!t.items.length) return;
        const sum = t.items.reduce((s, i) => s + i.percent, 0);
        t.percent = Math.round(sum / t.items.length);
    }

    function finish(id, error) {
        const t = tasks.get(id); if (!t) return;
        t.status = error ? 'error' : 'done';
        t.error = error || null;
        t.percent = error ? t.percent : 100;
        t.finishedAt = Date.now();
        t.items.forEach(i => { if (!error) i.status = 'done'; });
        render();
        // 完成后自动收起：成功 2.5 秒、失败 8 秒（失败得多留一会儿让人看见）
        setTimeout(() => remove(id), error ? 8000 : 2500);
    }

    function remove(id) {
        tasks.delete(id);
        if (openPanelId === id) openPanelId = null;
        if (focusId === id) { focusId = null; listPanelOpen = true; }
        render();
    }

    // ── 拖拽 ──
    function startDrag(e, win, task) {
        if (e.button !== undefined && e.button !== 0) return;
        const rect = win.getBoundingClientRect();
        const dx = e.clientX - rect.left, dy = e.clientY - rect.top;
        win.classList.add('td-dragging');
        document.body.classList.add('td-dragging-body');

        let hint = null;
        function move(ev) {
            const x = ev.clientX - dx, y = ev.clientY - dy;
            win.style.left = x + 'px';
            win.style.top = y + 'px';
            win.style.right = 'auto';
            win.style.bottom = 'auto';
            // 停靠提示
            const nearLeft = ev.clientX < EDGE_SNAP;
            const nearRight = ev.clientX > window.innerWidth - EDGE_SNAP;
            const want = nearLeft ? 'left' : (nearRight ? 'right' : null);
            if (!hint) {
                hint = document.createElement('div');
                hint.className = 'td-dock-hint';
                document.body.appendChild(hint);
            }
            if (want) {
                hint.textContent = L('松手停靠到' + (want === 'left' ? '左侧' : '右侧'),
                                     'Release to dock ' + (want === 'left' ? 'left' : 'right'));
                hint.classList.add('show');
                hint.style.left = (want === 'left' ? 12 : window.innerWidth - 12) + 'px';
                hint.style.transform = want === 'left' ? 'none' : 'translateX(-100%)';
            } else {
                hint.classList.remove('show');
            }
        }
        function up(ev) {
            document.removeEventListener('pointermove', move);
            document.removeEventListener('pointerup', up);
            win.classList.remove('td-dragging');
            document.body.classList.remove('td-dragging-body');
            if (hint) hint.remove();
            const nearLeft = ev.clientX < EDGE_SNAP;
            const nearRight = ev.clientX > window.innerWidth - EDGE_SNAP;
            if (nearLeft || nearRight) {
                const edge = nearLeft ? 'left' : 'right';
                task.dock.edge = edge;
                task.dock.free = false;
                pos.edge = edge;
                savePos(pos);
                // ★ 拖到边缘 = 收成小窗：这是"把大窗口拖到一侧"的核心行为
                if (task.view === 'expanded') { task.view = 'mini'; openPanelId = null; }
            } else {
                const r = win.getBoundingClientRect();
                task.dock.free = true;
                task.dock.x = Math.round(r.left);
                task.dock.y = Math.round(r.top);
            }
            render();
        }
        document.addEventListener('pointermove', move);
        document.addEventListener('pointerup', up);
        e.preventDefault();
    }

    /**
     * 小窗口拖拽。
     *
     * ★ 必须先超过 5px 才开始动：小窗的主要交互是"点一下展开"，
     *   如果一按下去就跟着鼠标走，单击会被误判成拖动，永远展开不了。
     */
    function startMiniDrag(e, el, task) {
        if (e.button !== undefined && e.button !== 0) return;
        const rect = el.getBoundingClientRect();
        const dx = e.clientX - rect.left, dy = e.clientY - rect.top;
        const sx = e.clientX, sy = e.clientY;
        let active = false, hint = null;

        function move(ev) {
            if (!active) {
                if (Math.abs(ev.clientX - sx) < 5 && Math.abs(ev.clientY - sy) < 5) return;
                active = true;
                el.classList.add('td-dragging', 'td-no-click');
                document.body.classList.add('td-dragging-body');
            }
            el.style.left = (ev.clientX - dx) + 'px';
            el.style.top = (ev.clientY - dy) + 'px';
            el.style.right = 'auto';
            el.style.bottom = 'auto';
            const nearLeft = ev.clientX < EDGE_SNAP;
            const nearRight = ev.clientX > window.innerWidth - EDGE_SNAP;
            if (!hint) { hint = document.createElement('div'); hint.className = 'td-dock-hint'; document.body.appendChild(hint); }
            if (nearLeft || nearRight) {
                const w = nearLeft ? 'left' : 'right';
                hint.textContent = L('松手停靠到' + (w === 'left' ? '左侧' : '右侧'),
                                     'Release to dock ' + (w === 'left' ? 'left' : 'right'));
                hint.classList.add('show');
                hint.style.left = (w === 'left' ? 12 : window.innerWidth - 12) + 'px';
                hint.style.transform = w === 'left' ? 'none' : 'translateX(-100%)';
            } else hint.classList.remove('show');
        }

        function up(ev) {
            document.removeEventListener('pointermove', move);
            document.removeEventListener('pointerup', up);
            el.classList.remove('td-dragging');
            document.body.classList.remove('td-dragging-body');
            if (hint) hint.remove();
            if (!active) return;                       // 没动 → 交给 click 展开
            const nearLeft = ev.clientX < EDGE_SNAP;
            const nearRight = ev.clientX > window.innerWidth - EDGE_SNAP;
            if (nearLeft || nearRight) {
                task.dock.edge = nearLeft ? 'left' : 'right';
                task.dock.free = false;
                pos.edge = task.dock.edge;
                savePos(pos);
            } else {
                const r = el.getBoundingClientRect();
                task.dock.free = true;
                task.dock.x = Math.round(r.left);
                task.dock.y = Math.round(r.top);
            }
            render();
            setTimeout(() => el.classList.remove('td-no-click'), 0);
        }

        document.addEventListener('pointermove', move);
        document.addEventListener('pointerup', up);
        e.preventDefault();
    }

    // ── 图标 ──
    //
    // ★ 这里必须直接给出内联 SVG，不能返回 emoji。
    //
    //   以前返回 '📤' 这类 emoji，靠 Icons.scan() 事后替换成 SVG。但 scan
    //   挂在 MutationObserver 上、带 80ms 防抖，而上传过程中 setPercent()
    //   会高频调用 render()、全量重建 innerHTML —— 于是形成循环：
    //
    //     render 写回 emoji → 80ms 后 scan 换成 SVG → 下次 render 又写回 emoji
    //
    //   实测 2.5 秒内 emoji/SVG 交替 41 次，用户看到的就是"一闪一闪"。
    //   源头直接给 SVG，中间态不存在，闪烁自然消失。
    //
    // ★ 为什么要保留 emoji 兜底：icons.js 是 CORE 第一个脚本，理论上一定
    //   先加载；但 task-dock 也可能被插件环境单独引入。拿不到 Icons 时
    //   退回 emoji，靠 scan 兜底 —— 此时界面不重绘，也不会闪。
    function iconOf(type) {
        var name = ({ upload: 'outbox', download: 'download', share: 'link' })[type] || 'clipboard';
        var svg = iconSvg(name, 16);
        if (svg) return svg;
        return ({ upload: '📤', download: '⬇️', share: '🔗' })[type] || '📋';
    }

    /** 内联 SVG 图标；Icons 不可用时返回空串（调用方自行兜底） */
    function iconSvg(name, size) {
        try {
            if (typeof Icons !== 'undefined' && Icons.get) {
                return Icons.get(name, { size: size || 14 }) || '';
            }
        } catch (e) { /* 拿不到就降级，不能让渲染挂掉 */ }
        return '';
    }

    /** 移动端？移动端不显示小窗（屏幕小、挡内容、且难拖动），
     *  任务只在「后台进程」面板里查看。 */
    function isMobile() {
        try { return window.matchMedia && window.matchMedia('(max-width: 768px)').matches; }
        catch (e) { return false; }
    }

    /** 通知界面更新角标（后台进程入口上的数字） */
    function notifyChange() {
        try { window.dispatchEvent(new CustomEvent('gd:tasks-changed', {
            detail: { count: tasks.size,
                      running: Array.from(tasks.values()).filter(t => t.status === 'running').length }
        })); } catch (e) {}
    }

    // ── 渲染 ──

    /**
     * 写入 HTML，并立刻把里面的 emoji 换成 SVG，再绑事件
     *
     * ★ 为什么不等 MutationObserver：icons.js 的 observe() 带 80ms 防抖。
     *   上传时 render() 高频重建这片 DOM，防抖窗口里用户看到的就是
     *   "emoji 已写回、SVG 还没换上"的中间态，和上一帧的 SVG 交替出现
     *   —— 表现就是图标一闪一闪。这里同步扫一遍刚写入的子树，把窗口压到 0。
     *
     * ★ 它只是兜底不是主力：正常路径上 iconOf() 已经直接给 SVG 了，
     *   scan 扫不到 emoji 会立刻返回 0，几乎无开销。
     */
    function paint(el, html) {
        el.innerHTML = html;
        try {
            if (typeof Icons !== 'undefined' && Icons.scan) Icons.scan(el);
        } catch (e) { /* 扫描失败不能影响渲染 */ }
        bindAll();
        notifyChange();
    }

    function render() {
        const list = Array.from(tasks.values());
        const el = ensureRoot();

        // ★ 移动端：小窗一律不渲染。但"展开的面板"仍然要渲染
        //   （用户主动点开的详情不能消失），只是不自动收成小窗。
        if (isMobile()) {
            if (!list.length) { el.innerHTML = ''; el.style.display = 'none'; notifyChange(); return; }
            el.style.display = '';
            let mhtml = '';
            for (const t of list) {
                if (t.id === openPanelId && t.view === 'expanded') mhtml += panelHTML(t);
            }
            if (listPanelOpen) mhtml += listPanelHTML(list);
            if (focusId && !openPanelId) {
                const ft = tasks.get(focusId);
                if (ft) mhtml += panelHTML(ft, true);
            }
            paint(el, mhtml);
            return;
        }

        if (!list.length) { el.innerHTML = ''; el.style.display = 'none'; notifyChange(); return; }
        el.style.display = '';

        // ★ 打开"后台进程"面板时小窗不再单独显示 ——
        //   它们已经在列表里了，屏幕边缘再留一排就是重复信息。
        if (miniSuppressed) {
            let sh = '';
            for (const t of list) {
                if (t.id === openPanelId && t.view === 'expanded') sh += panelHTML(t);
            }
            if (listPanelOpen) sh += listPanelHTML(list);
            if (focusId && !openPanelId) {
                const ft = tasks.get(focusId);
                if (ft) sh += panelHTML(ft, true);
            }
            paint(el, sh);
            return;
        }

        const live = list.filter(t => t.status === 'running');
        const merged = live.length > MINI_LIMIT;

        let html = '';

        if (merged) {
            // 合并成一张卡
            const done = list.filter(t => t.status === 'done').length;
            const err = list.filter(t => t.status === 'error').length;
            const avg = Math.round(live.reduce((s, t) => s + t.percent, 0) / (live.length || 1));
            const dockEdge = pos.edge || 'right';
            html += miniCardHTML({
                cls: 'td-merged',
                icon: iconSvg('settings', 16) || '⚙️',
                title: L(`${live.length} 个任务处理中`, `${live.length} tasks running`),
                sub: (done || err) ? L(`已完成 ${done}${err ? ` · 失败 ${err}` : ''}`,
                                       `${done} done${err ? ` · ${err} failed` : ''}`) : '',
                percent: avg,
                edge: dockEdge,
                free: false,
                id: '',
                onclick: 'TaskDock.openList()'
            });
        } else {
            // 每个任务一张小窗；展开的那个不放小窗（它自己就是大窗口）
            let stack = 0;
            for (const t of list) {
                if (t.id === openPanelId) continue;
                if (t.view === 'expanded') continue;
                const sub = t.status === 'error' ? (t.error || L('失败', 'Failed'))
                    : t.status === 'done' ? L('已完成', 'Done')
                    : t.single ? (t.note || '')
                    : L(`${t.items.filter(i => i.status === 'done').length}/${t.items.length} 个文件`,
                         `${t.items.filter(i => i.status === 'done').length}/${t.items.length} files`);
                html += miniCardHTML({
                    cls: 'td-task' + (t.status === 'error' ? ' is-error' : (t.status === 'done' ? ' is-done' : '')),
                    icon: iconOf(t.type),
                    title: t.title,
                    sub,
                    percent: t.percent,
                    id: t.id,
                    edge: t.dock.edge,
                    free: t.dock.free,
                    x: t.dock.x, y: t.dock.y,
                    idx: stack++,
                    onclick: `TaskDock.open('${t.id}')`
                });
            }
        }

        // 展开的任务面板
        for (const t of list) {
            if (t.id === openPanelId && t.view === 'expanded') html += panelHTML(t);
        }
        // 合并列表面板
        if (listPanelOpen) html += listPanelHTML(list);
        // 列表里点开的某个任务的明细
        if (focusId && !openPanelId) {
            const ft = tasks.get(focusId);
            if (ft) html += panelHTML(ft, true);
        }

        paint(el, html);
    }

    function miniCardHTML(o) {
        // ★ 自由浮动的窗口必须用自己的 x/y，否则下一次 render 会把它
        //   弹回边缘 —— 拖了跟没拖一样。
        const edgeStyle = o.free
            ? `left:${o.x || 0}px;top:${o.y || 0}px;right:auto;bottom:auto;`
            : (o.edge === 'left'
                ? `left:12px;right:auto;` : `right:12px;left:auto;`)
              + `bottom:${12 + (o.idx || 0) * 74}px;`;
        return `
        <div class="td-mini ${o.cls}" data-id="${o.id || ''}" data-edge="${o.free ? 'free' : o.edge}" style="${edgeStyle}"
             onclick="${o.onclick}">
            <div class="td-mini-ico">${o.icon}</div>
            <div class="td-mini-main">
                <div class="td-mini-title">${esc(o.title)}</div>
                <div class="td-mini-bar"><div class="td-mini-fill" style="width:${o.percent}%"></div></div>
                <div class="td-mini-sub">${esc(o.sub || '')}</div>
            </div>
            <div class="td-mini-pct">${o.percent}%</div>
        </div>`;
    }

    function panelHTML(t, fromList) {
        const rows = t.items.map((it, i) => `
            <div class="td-row ${it.status}">
                <div class="td-row-head">
                    <span class="td-row-name">${esc(it.name)}</span>
                    <span class="td-row-pct">${it.status === 'done' ? L('完成', 'Done') : it.percent + '%'}</span>
                </div>
                <div class="td-row-bar"><div style="width:${it.percent}%"></div></div>
            </div>`).join('');
        const body = t.single ? `
            <div class="td-note">${esc(t.note || '')}</div>
            <div class="td-bar"><div class="td-bar-fill" style="width:${t.percent}%"></div></div>`
            : (rows || `<div class="td-note">${esc(t.note || '')}</div>`);
        const statusCls = t.status === 'error' ? 'is-error' : (t.status === 'done' ? 'is-done' : '');
        const posStyle = t.dock.free
            ? `left:${t.dock.x}px;top:${t.dock.y}px;`
            : (t.dock.edge === 'left' ? `left:12px;` : `right:12px;`)
              + `bottom:12px;`;
        return `
        <div class="td-panel ${statusCls}" data-id="${t.id}" style="${posStyle}">
            <div class="td-head" data-id="${t.id}">
                <span class="td-head-ico">${iconOf(t.type)}</span>
                <span class="td-head-title">${esc(t.title)}</span>
                <span class="td-head-pct">${t.percent}%</span>
                <button class="td-btn" title="${L('收起到侧边', 'Dock to side')}"
                        onclick="TaskDock.collapse('${t.id}')">─</button>
                <button class="td-btn" title="${L('关闭', 'Close')}"
                        onclick="TaskDock.dismiss('${t.id}')">${iconSvg('x', 12) || '✕'}</button>
            </div>
            <div class="td-body">${body}</div>
            ${t.status === 'error' && t.error ? `<div class="td-err">${esc(t.error)}</div>` : ''}
            <div class="td-foot">${L('拖动标题栏可停靠到侧边', 'Drag the title bar to dock')}</div>
        </div>`;
    }

    function listPanelHTML(list) {
        const rows = list.map(t => {
            const st = t.status === 'error' ? L('失败', 'Failed')
                : t.status === 'done' ? L('完成', 'Done')
                : t.percent + '%';
            return `
            <div class="td-list-row ${t.status}" onclick="TaskDock.focus('${t.id}')">
                <span class="td-list-ico">${iconOf(t.type)}</span>
                <span class="td-list-title">${esc(t.title)}</span>
                <span class="td-list-st">${st}</span>
            </div>`;
        }).join('');
        const edge = pos.edge || 'right';
        return `
        <div class="td-panel td-list-panel" style="${edge === 'left' ? 'left:12px;' : 'right:12px;'}bottom:12px;">
            <div class="td-head">
                <span class="td-head-ico">${iconSvg('settings', 16) || '⚙️'}</span>
                <span class="td-head-title">${L('全部任务', 'All tasks')}（${list.length}）</span>
                <button class="td-btn" onclick="TaskDock.closeList()">${iconSvg('x', 12) || '✕'}</button>
            </div>
            <div class="td-body">${rows}</div>
        </div>`;
    }

    function bindAll() {
        const el = root; if (!el) return;
        // 大窗口标题栏拖动
        el.querySelectorAll('.td-panel > .td-head').forEach(h => {
            const id = h.getAttribute('data-id');
            if (!id) return;
            const t = tasks.get(id); if (!t) return;
            h.addEventListener('pointerdown', e => {
                if (e.target.classList.contains('td-btn')) return;
                startDrag(e, h.parentElement, t);
            });
        });
        // 小窗口拖动：超过 5px 才算拖，否则当点击处理
        el.querySelectorAll('.td-mini').forEach(m => {
            const id = m.getAttribute('data-id');
            const t = id ? tasks.get(id) : null;
            if (!t) return;                      // 合并卡靠点击，不拖
            m.addEventListener('pointerdown', e => startMiniDrag(e, m, t));
        });
    }

    // 点击小窗：如果被判定为拖动过，就不算点击
    document.addEventListener('click', e => {
        const m = e.target.closest && e.target.closest('.td-mini');
        if (m && m.classList.contains('td-no-click')) { e.stopPropagation(); e.preventDefault(); }
    }, true);

    function esc(s) {
        return String(s == null ? '' : s)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function open(id) {
        const t = tasks.get(id); if (!t) return;
        t.view = 'expanded';
        openPanelId = id;
        listPanelOpen = false;
        focusId = null;
        render();
    }
    function collapse(id) {
        const t = tasks.get(id); if (!t) return;
        t.view = 'mini';
        if (openPanelId === id) openPanelId = null;
        render();
    }
    function dismiss(id) {
        // 用户主动关：跑完的直接清掉，还在跑的也清掉（任务本身继续，只是不看）
        remove(id);
    }
    function openList() { listPanelOpen = true; focusId = null; render(); }
    function closeList() { listPanelOpen = false; focusId = null; render(); }
    function focus(id) { focusId = id; render(); }
    function backToList() { focusId = null; render(); }


    /**
     * 小窗"飞进"后台进程列表。
    /**
     * 小窗"飞进"后台进程列表。
     *
     * ★ 用 FLIP：先量小窗的起点位置，等列表渲染出落点后再量终点，
     *   用 transform 把元素从终点平移回起点，然后过渡到 0。
     *   全程只动 transform/opacity（合成层），不触发逐帧重排，所以很丝滑。
     *
     * @param {string} taskId - 要飞的任务；不给就飞当前所有小窗
     */
    function flyToList(taskId) {
        if (isMobile()) { miniSuppressed = true; render(); return; }
        const el = ensureRoot();
        const cards = Array.from(el.querySelectorAll('.td-mini'));
        // 没有小窗可飞（比如只剩展开的大面板）也要把状态置上，
        // 否则关掉面板前小窗会重新冒出来，和列表重复。
        if (!cards.length) { miniSuppressed = true; render(); return; }

        // ① 记起点
        const firstRects = new Map();
        cards.forEach(c => firstRects.set(c, c.getBoundingClientRect()));

        // ② 让调用方把面板打开（渲染出落点），下一帧再量终点
        requestAnimationFrame(() => {
            const rows = document.querySelectorAll('.task-mgr-row');
            if (!rows.length) return;

            cards.forEach((card, i) => {
                const id = card.getAttribute('data-id');
                if (taskId && id && id !== taskId) return;

                // 找到对应落点：优先 data-id 匹配，其次按序号兜底
                let target = id ? document.querySelector(`.task-mgr-row[data-id="${id}"]`) : null;
                if (!target) target = rows[Math.min(i, rows.length - 1)];
                if (!target) return;

                const f = firstRects.get(card);
                const last = target.getBoundingClientRect();
                const dx = f.left - last.left;
                const dy = f.top - last.top;

                // ③ 倒置：把卡片放到落点上，再用 transform 拉回起点
                card.classList.add('is-flying');
                card.style.transform = `translate(${dx}px, ${dy}px)`;
                card.style.opacity = '0.85';

                requestAnimationFrame(() => {
                    card.style.transform = 'translate(0, 0)';
                    card.style.opacity = '0';
                    target.classList.add('is-landing');
                    setTimeout(() => {
                        target.classList.remove('is-landing');
                        card.classList.remove('is-flying');
                        card.style.transform = '';
                        card.style.opacity = '';
                        // 飞完了才真正收掉：动画期间小窗必须还在 DOM 里
                        miniSuppressed = true;
                        render();
                    }, 440);
                });
            });
        });
    }

    /** 关掉"后台进程"面板后，小窗回边缘 */
    function resumeMini() {
        if (!miniSuppressed) return;
        miniSuppressed = false;
        render();
    }

    /** 拿全部任务（后台进程面板用） */
    function all() {
        return Array.from(tasks.values()).map(t => ({
            id: t.id, type: t.type, title: t.title, note: t.note,
            percent: t.percent, status: t.status, error: t.error,
            startedAt: t.startedAt, finishedAt: t.finishedAt,
            single: t.single,
            items: t.items.map(i => ({ name: i.name, percent: i.percent, status: i.status }))
        }));
    }

    return {
        create, updateItem, setItemDone, setPercent, setNote, finish, remove,
        open, collapse, dismiss, openList, closeList, focus, backToList, get,
        flyToList, resumeMini, all, isMobile,
        get count() { return tasks.size; }
    };
})();

// 顶层 const 只存在于全局词法环境，不会成为 window 的属性。
// 显式挂一份，方便外部脚本按 window.TaskDock 取用。
window.TaskDock = TaskDock;
