// 生成路网与实时仿真画布：连续路网、醒目红绿灯（选中/新增高亮）、60fps 时间插值平滑车辆、新建路段预览
window.SimPanel = (function () {
  let canvas, ctx;
  let netPath = '';
  let geometry = null;
  let view = { cx: 0, cy: 0, scale: 1 };
  let latestFrame = null;
  let currentState = 'idle';
  let runId = '';
  let simSessionActive = false; // 只有当前路网上新启动的仿真才允许更新 KPI/进度/状态徽章
  let ws = null, wsTimer = null;
  let lastCtrlAt = 0;
  let latestTlsStates = {};
  let colorMode = 'speed';
  let macroHeat = true;
  const edgeSpeedSum = new Map(), edgeSpeedCnt = new Map();
  const laneLimitMap = new Map(), edgeLimitMap = new Map();
  let flashTlsId = '';
  let flashUntil = 0;
  let showBuildings = false;
  let buildings = [];
  let buildingsForNet = '';
  let buildingsLoading = false;

  // 平滑播放缓冲：保留最近 2 秒内的 (simTime -> Map(id -> {x,y,s,a,t})) 快照
  const trail = [];
  const renderPos = new Map(); // id -> {x,y,s,a,t}

  function init() {
    canvas = document.getElementById('simCanvas');
    ctx = canvas.getContext('2d');
    resizeCanvas();
    if (window.ResizeObserver) new ResizeObserver(() => resizeCanvas()).observe(document.getElementById('canvasWrap'));
    window.addEventListener('resize', resizeCanvas);

    canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      const r = canvas.getBoundingClientRect();
      const mx = e.clientX - r.left, my = e.clientY - r.top, w = r.width, h = r.height;
      const wx = (mx - w / 2) / view.scale + view.cx;
      const wy = view.cy - (my - h / 2) / view.scale;
      const factor = e.deltaY < 0 ? 1.2 : 1 / 1.2;
      view.scale = Math.min(80, Math.max(0.003, view.scale * factor));
      view.cx = wx - (mx - w / 2) / view.scale;
      view.cy = wy + (my - h / 2) / view.scale;
    }, { passive: false });

    let dragging = false, lx = 0, ly = 0, downX = 0, downY = 0;
    canvas.addEventListener('mousedown', (e) => { dragging = true; lx = e.clientX; ly = e.clientY; downX = e.clientX; downY = e.clientY; });
    window.addEventListener('mousemove', (e) => {
      if (!dragging) return;
      view.cx -= (e.clientX - lx) / view.scale;
      view.cy += (e.clientY - ly) / view.scale;
      lx = e.clientX; ly = e.clientY;
    });
    window.addEventListener('mouseup', () => { dragging = false; });
    canvas.addEventListener('mouseup', (e) => {
      if (Math.hypot(e.clientX - downX, e.clientY - downY) >= 5) return;
      const r = canvas.getBoundingClientRect();
      const mx = e.clientX - r.left, my = e.clientY - r.top;
      const scale = view.scale, cx = view.cx, cy = view.cy;
      const toX = (x) => r.width / 2 + (x - cx) * scale;
      const toY = (y) => r.height / 2 - (y - cy) * scale;

      // 1. 优先检测是否点中了路上的红绿灯图标（屏幕半径 12px 内）-> 跳到第 5 步信号灯配置并选中它
      if (geometry && geometry.tls) {
        for (const tl of geometry.tls) {
          if (Math.hypot(toX(tl.x) - mx, toY(tl.y) - my) <= 12) {
            if (window.Pipeline) Pipeline.goto(5);
            if (window.TlsPanel && TlsPanel.focusTls) TlsPanel.focusTls(tl.id);
            return;
          }
        }
      }

      // 2. 检测是否点中了已选 OD 打点（仅在其显示的第 3/4 步）-> 跳到第 3 步确认 OD 点并高亮该行
      if (window.Pipeline && (Pipeline.current === 3 || Pipeline.current === 4) && window.OriginPanel) {
        const hit = OriginPanel.hitTestSelectedAtScreen(mx, my, toX, toY, 11);
        if (hit) {
          Pipeline.goto(3);
          OriginPanel.focusPoint(hit.kind, hit.id);
          return;
        }
      }

      // 3. 未点中任何打点，正常派发给当前画布点选逻辑
      const wx = (mx - r.width / 2) / view.scale + view.cx;
      const wy = view.cy - (my - r.height / 2) / view.scale;
      window.dispatchEvent(new CustomEvent('appcanvasclick', { detail: { x: wx, y: wy } }));
    });

    document.getElementById('btnFitNet').addEventListener('click', fitView);
    const bbBtn = document.getElementById('btnToggleBuildings');
    if (bbBtn) bbBtn.addEventListener('click', toggleBuildings);
    document.getElementById('btnPauseResume').addEventListener('click', togglePause);
    // 倍速实时热调节：运行/暂停/待机中修改倍速下拉框或点快捷倍速按钮，立即热更新到 sidecar（无需重启仿真）
    const sfSel = document.getElementById('simSpeedFactor');
    function setSimSpeed(v) {
      const val = Number(v);
      if (sfSel) sfSel.value = String(val);
      syncSpeedChips();
      api('/api/sim/control', { method: 'POST', body: { action: 'set_speed', value: val, speed_factor: val } })
        .then((r) => {
          if (r && (r.ok || r.speed_factor !== undefined)) toast('倍速已实时切换为 ' + (val <= 0 ? '全速' : val + 'x'), 'success', 1800);
          else toast('倍速切换未生效：' + (r && r.error ? r.error : '仿真未在运行，启动时将按当前倍速执行'), '', 2600);
        }).catch(() => toast('倍速请求异常，将在下次启动时生效', 'error'));
    }
    function syncSpeedChips() {
      const cur = String(sfSel ? sfSel.value : '5');
      document.querySelectorAll('.speed-chip').forEach((b) => b.classList.toggle('active', b.dataset.sp === cur));
    }
    document.addEventListener('syncspeedchips', syncSpeedChips);
    if (sfSel) sfSel.addEventListener('change', () => setSimSpeed(sfSel.value));
    document.querySelectorAll('.speed-chip').forEach((b) => b.addEventListener('click', () => setSimSpeed(b.dataset.sp)));
    syncSpeedChips();

    function toggleMacroHeat() {
      macroHeat = !macroHeat;
      const b2 = document.getElementById('btnColorMode');
      if (b2) { b2.textContent = '宏观路况染色：' + (macroHeat ? '开' : '关'); b2.classList.toggle('active', macroHeat); }
    }
    const bcm = document.getElementById('btnColorMode');
    if (bcm) bcm.addEventListener('click', toggleMacroHeat);
    document.getElementById('btnStopSim').addEventListener('click', stopSim);
    document.getElementById('btnEmptyDemo').addEventListener('click', () => { App.switchCenterView('map'); if (window.Pipeline) Pipeline.goto(1); });

    const bcm0 = document.getElementById('btnColorMode'); if (bcm0) bcm0.classList.add('active');

    // 监听 selected TLS 变化用于闪烁
    setInterval(() => {
      // 当在选中或刚添加时高亮由 activeTlsId 自动驱动
    }, 200);

    connectWS();
    setInterval(pollStatus, 5000);
    requestAnimationFrame(loop);
  }

  function resizeCanvas() {
    if (!canvas) return;
    const wrap = document.getElementById('canvasWrap');
    const dpr = window.devicePixelRatio || 1;
    const w = wrap.clientWidth, h = wrap.clientHeight;
    if (w && h) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); }
  }

  async function loadBuildings() {
    const np = netPath || (window.App && App.state && App.state.last_net_path) || '';
    if (!np || buildingsLoading) return;
    if (buildingsForNet === np && buildings.length) return;
    buildingsLoading = true;
    try {
      const r = await api('/api/map/buildings?net_path=' + encodeURIComponent(np));
      if (r && r.ok) {
        buildings = r.buildings || [];
        buildingsForNet = np;
        if (showBuildings && !buildings.length) {
          toast(r.summary || '该区域未查询到建筑物轮廓数据', '', 3500);
        }
      }
    } catch (e) { /* ignore */ } finally {
      buildingsLoading = false;
      syncBuildingBtn();
    }
  }

  function syncBuildingBtn() {
    const b = document.getElementById('btnToggleBuildings');
    if (!b) return;
    b.textContent = showBuildings ? (buildingsLoading ? '建筑物加载中…' : '建筑物：开') : '建筑物：关';
    b.classList.toggle('active', showBuildings);
    b.classList.toggle('btn-primary', showBuildings);
  }

  async function toggleBuildings() {
    showBuildings = !showBuildings;
    syncBuildingBtn();
    if (showBuildings) await loadBuildings();
  }

  async function loadNetwork(path, keepView = false) {
    if (!path) return;
    try {
      const r = await api('/api/map/geometry?net_path=' + encodeURIComponent(path));
      if (!r.ok) return;
      const netChanged = netPath !== path;
      geometry = r;
      laneLimitMap.clear();
      edgeLimitMap.clear();
      (r.lanes || []).forEach((ln) => {
        const sp = Number(ln.s || 13.89);
        if (ln.id) laneLimitMap.set(ln.id, sp);
        if (ln.eid) edgeLimitMap.set(ln.eid, sp);
      });
      netPath = path;
      if (netChanged && showBuildings) loadBuildings();
      trail.length = 0;
      renderPos.clear();
      latestFrame = null;
      latestTlsStates = {};
      if (!keepView) fitView();
      document.getElementById('simEmptyHint').classList.add('hidden');
      const snl = document.getElementById('simNetLabel'); if (snl) snl.textContent = shortPath(path);
      if (currentState !== 'running' && currentState !== 'paused') {
        const sb = document.getElementById('simStateBadge');
        if (sb) { sb.textContent = '空闲'; sb.className = 'state-badge state-idle'; }
      }
    } catch (e) { console.warn(e); }
  }

  function fitView() {
    if (!geometry || !canvas) return;
    const w = canvas.clientWidth || 700, h = canvas.clientHeight || 500;
    const b = geometry.bounds || [0, 0, 1000, 1000];
    const dx = Math.max(50, b[2] - b[0]), dy = Math.max(50, b[3] - b[1]);
    view.cx = (b[0] + b[2]) / 2; view.cy = (b[1] + b[3]) / 2;
    view.scale = Math.min(w / (dx + 80), h / (dy + 80));
  }

  function flashTls(tlsId) {
    flashTlsId = tlsId;
    flashUntil = performance.now() + 4000;
  }

  function centerOn(x, y) {
    // 仅平移居中，不强制改变用户当前缩放（若当前太小则适度拉近到能看到细节的程度）
    view.cx = x; view.cy = y;
    const minScale = 0.35;
    if (view.scale < minScale) view.scale = Math.min(minScale, view.scale * 1.8);
  }

  function connectWS() {
    clearTimeout(wsTimer);
    const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    try { ws = new WebSocket(`${proto}${location.host}/ws/sim`); } catch (e) { wsTimer = setTimeout(connectWS, 3000); return; }
    ws.onopen = () => { const el = document.getElementById('wsStatus'); if (el) { el.classList.add('on'); el.textContent = '已连接'; } };
    ws.onmessage = (ev) => {
      let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === 'frame') handleFrame(msg);
      else if (msg.type === 'heartbeat' && msg.status) applyStatus(msg.status);
    };
    ws.onclose = () => {
      const el = document.getElementById('wsStatus'); if (el) { el.classList.remove('on'); el.textContent = '重连中'; }
      clearTimeout(wsTimer); wsTimer = setTimeout(connectWS, 3000);
    };
    ws.onerror = () => { try { ws.close(); } catch (e) {} };
  }

  function handleFrame(frame) {
    if (!simSessionActive) {
      if (frame.state !== 'running' && frame.state !== 'paused') return;
      // 未标记启动但收到旧仿真帧 -> 忽略不绘制旧车
      return;
    }
    const tSim = Number(frame.sim_time || 0);
    if (trail.length && tSim < trail[trail.length - 1].t - 0.01) {
      trail.length = 0; renderPos.clear(); // 新仿真开始
    }
    if (!trail.length || tSim > trail[trail.length - 1].t + 0.0005 || frame.state !== 'running') {
      trail.push({ t: tSim, wall: performance.now(), vehicles: frame.vehicles || [] });
      while (trail.length > 60 || (trail.length > 5 && tSim - trail[0].t > 3.0)) trail.shift();
    }
    latestFrame = frame;
    if (frame.tls) latestTlsStates = frame.tls;
    runId = frame.run_id || runId;
    edgeSpeedSum.clear(); edgeSpeedCnt.clear();
    (frame.vehicles || []).forEach((v) => {
      const l = String(v.l || '');
      const posU = l.lastIndexOf('_');
      const eid = posU > 0 ? l.slice(0, posU) : '';
      if (eid) {
        const lim = laneLimitMap.get(l) || edgeLimitMap.get(eid) || 13.89;
        const ratio = Math.min(1.5, Math.max(0, Number(v.s || 0) / Math.max(0.5, lim)));
        edgeSpeedSum.set(eid, (edgeSpeedSum.get(eid) || 0) + ratio);
        edgeSpeedCnt.set(eid, (edgeSpeedCnt.get(eid) || 0) + 1);
      }
    });
    applyFrameStats(frame);
    if (Date.now() - lastCtrlAt > 800) { setStateBadge(frame.state); updateButtons(frame.state); }
  }

  function applyFrameStats(f) {
    const st = f.stats || {};
    document.getElementById('kpiActive').textContent = st.active != null ? st.active : 0;
    const kmh = st.mean_speed_kmh != null ? st.mean_speed_kmh : (st.mean_speed_ms != null ? (st.mean_speed_ms * 3.6).toFixed(1) : '0');
    document.getElementById('kpiSpeed').innerHTML = `${kmh} <small>km/h</small>`;
    document.getElementById('kpiTime').textContent = `${(f.sim_time || 0).toFixed(1)} / ${Math.round(f.duration || 300)} s`;
    const pct = f.progress_pct != null ? f.progress_pct : 0;
    document.getElementById('simProgressBar').style.width = `${pct}%`;
    document.getElementById('kpiProgressPct').textContent = `${pct.toFixed(1)}%`;
  }

  function setStateBadge(st) {
    currentState = st || 'idle';
    const names = { idle: '空闲', running: '运行中', paused: '已暂停', finished: '已完成', stopped: '已停止', error: '出错', offline: 'MCP 离线' };
    const el = document.getElementById('simStateBadge');
    el.textContent = names[currentState] || currentState;
    el.className = 'state-badge state-' + (names[currentState] ? currentState : 'idle');
  }

  function updateButtons(st) {
    const running = st === 'running', paused = st === 'paused';
    document.getElementById('btnPauseResume').disabled = !(running || paused);
    document.getElementById('btnPauseResume').textContent = paused ? '继续' : '暂停';
    document.getElementById('btnStopSim').disabled = !(running || paused);
  }

  function markSimStarted() { simSessionActive = true; }
  function markSimFailed() { simSessionActive = false; }
  function _sameNet(a, b) {
    const norm = (p) => String(p || '').replace(/\\/g, '/').toLowerCase();
    return !!norm(a) && norm(a) === norm(b);
  }

  function resetForNewNetwork() {
    trail.length = 0;
    renderPos.clear();
    latestFrame = null;
    latestTlsStates = {};
    edgeSpeedSum.clear();
    edgeSpeedCnt.clear();
    runId = '';
    simSessionActive = false;
    currentState = 'idle';
    setStateBadge('idle');
    updateButtons('idle');
    document.getElementById('kpiActive').textContent = '0';
    document.getElementById('kpiSpeed').innerHTML = '0 <small>km/h</small>';
    document.getElementById('kpiTime').textContent = '0.0 / 0 s';
    document.getElementById('simProgressBar').style.width = '0%';
    document.getElementById('kpiProgressPct').textContent = '0%';
    const rl = document.getElementById('runIdLabel'); if (rl) rl.textContent = '';
    setTimeout(() => pollStatus(), 300);
  }

  function applyStatus(st) {
    if (!st || !st.state) return;
    // 注意：状态同步函数绝不能主动发 stop 指令！旧仿真清理由“重新截图导入”流程专门负责。
    // 若后台正在运行/暂停的仿真属于当前画布路网（或智能体刚启动的当前路网仿真），接管并正常显示；
    // 若属于其它路网（旧残留），只忽略显示，不杀掉后台进程。
    const isRunningLike = st.state === 'running' || st.state === 'paused' || st.state === 'starting';
    if (!simSessionActive) {
      if (isRunningLike && (!netPath || !st.net_path || _sameNet(st.net_path, netPath))) {
        simSessionActive = true;
      } else {
        if (st.state !== 'running' && st.state !== 'paused') { setStateBadge('idle'); updateButtons('idle'); }
        return;
      }
    }
    if (netPath && st.net_path && !_sameNet(st.net_path, netPath)) {
      setStateBadge('idle'); updateButtons('idle');
      return;
    }
    if (st.run_id) runId = st.run_id;
    if (st.net_path && st.net_path !== netPath && st.state === 'running') loadNetwork(st.net_path, true);
    setStateBadge(st.state);
    updateButtons(st.state);
    if (st.sim_time != null && st.state !== 'idle') {
      document.getElementById('kpiTime').textContent = `${(st.sim_time || 0).toFixed(1)} / ${Math.round(st.duration || 300)} s`;
      const pct = st.progress_pct || 0;
      document.getElementById('simProgressBar').style.width = `${pct}%`;
      document.getElementById('kpiProgressPct').textContent = `${pct.toFixed(1)}%`;
    }
  }

  async function pollStatus() { try { applyStatus(await api('/api/sim/status')); } catch (e) {} }

  async function togglePause() {
    const action = currentState === 'paused' ? 'resume' : 'pause';
    lastCtrlAt = Date.now();
    try {
      const r = await api('/api/sim/control', { method: 'POST', body: { action } });
      if (r.state) { setStateBadge(r.state); updateButtons(r.state); }
      setTimeout(pollStatus, 250);
    } catch (e) { toast('控制失败：' + e.message, 'error'); }
  }

  async function stopSim() {
    lastCtrlAt = Date.now();
    try {
      await api('/api/sim/control', { method: 'POST', body: { action: 'stop' } });
      toast('已发送停止指令，SUMO 正在保存统计结果…');
      setTimeout(pollStatus, 800);
      if (window.ResultsPanel) ResultsPanel.refreshBadge();
    } catch (e) { toast('停止失败：' + e.message, 'error'); }
  }

  // 根据当前真实时间计算车辆平滑位置（在最新两帧之间线性插值；比最新帧略落后一点以确保平滑）
  function computeSmoothVehicles(now) {
    if (!trail.length) return [];
    const last = trail[trail.length - 1];
    if (currentState !== 'running' || trail.length < 2) {
      const out = [];
      const map = last.vehicles;
      for (const v of map) out.push({ x: v.x, y: v.y, s: v.s || 0, a: v.a || 0, t: v.t || 'car', l: v.l || '' });
      renderPos.clear();
      return out;
    }
    const prev = trail[trail.length - 2];
    // 渲染目标仿真时间：播放最近两个已知帧之间的区间（自然内插，不超前于已知位置）
    const span = Math.max(0.05, last.t - prev.t);
    const elapsed = Math.min(1, Math.max(0, (now - last.wall) / (span * 1000)));
    const blend = 0.35 + 0.65 * elapsed; // 0.35~1 平滑推进到 last

    const prevMap = new Map(prev.vehicles.map((v) => [v.id, v]));
    const out = [];
    const seen = new Set();
    for (const v of last.vehicles) {
      seen.add(v.id);
      const pv = prevMap.get(v.id);
      let x = v.x, y = v.y;
      if (pv) {
        const dx = v.x - pv.x, dy = v.y - pv.y;
        // 若瞬移（teleport）距离过大则直接吸附
        if (Math.hypot(dx, dy) < 25) { x = pv.x + dx * blend; y = pv.y + dy * blend; }
      }
      renderPos.set(v.id, { x, y, s: v.s || 0, a: v.a || 0, t: v.t || 'car', l: v.l || '' });
      out.push({ x, y, s: v.s || 0, a: v.a || 0, t: v.t || 'car', l: v.l || '' });
    }
    return out;
  }

  function ratioColor(ratio) {
    // 按「实际车速 / 该路段限速」判定路况：>=58%限速视为畅通(绿)，25%~58%缓行(黄)，<25%拥堵(红)
    if (ratio < 0.25) return '#ff2d2d';
    if (ratio < 0.58) return '#ffd60a';
    return '#00e65c';
  }

  function speedColor(s, laneId) {
    const lim = laneLimitMap.get(String(laneId || '')) || 13.89;
    return ratioColor(s / Math.max(0.5, lim));
  }

  function strokePoly(pts, toX, toY) {
    if (!pts || pts.length < 2) return;
    ctx.moveTo(toX(pts[0][0]), toY(pts[0][1]));
    for (let i = 1; i < pts.length; i++) ctx.lineTo(toX(pts[i][0]), toY(pts[i][1]));
  }

  function drawSignalDot(px, py, st, selected, pulse) {
    // 小巧立式红绿灯形状：固定 9x20 像素（不随缩放变大），缩小路网也不挡路
    const wBox = 9, hBox = 20;
    ctx.save();
    if (pulse || selected) {
      const rr = pulse ? (11 + Math.sin(performance.now() / 130) * 2.5) : 10;
      ctx.strokeStyle = pulse ? '#ff6b35' : '#ff6b35';
      ctx.lineWidth = 1.3;
      ctx.beginPath(); ctx.arc(px, py, rr, 0, Math.PI * 2); ctx.stroke();
    }
    ctx.fillStyle = '#0b1220';
    ctx.strokeStyle = selected ? '#ff6b35' : '#ffffff';
    ctx.lineWidth = 1.1;
    ctx.beginPath();
    ctx.roundRect(px - wBox / 2, py - hBox / 2, wBox, hBox, 2);
    ctx.fill(); ctx.stroke();

    const hasR = /[rR]/.test(st), hasY = /[yY]/.test(st), hasG = /[Gg]/.test(st);
    const idle = !st;
    const bulbs = [
      { on: idle || hasR, c: idle ? '#ef4444' : '#ff4d4d', o: '#3d1a1a', dy: -5.2 },
      { on: idle || hasY, c: idle ? '#eab308' : '#fde047', o: '#3f3412', dy: 0 },
      { on: idle || hasG, c: idle ? '#22c55e' : '#4ade80', o: '#133a1f', dy: 5.2 },
    ];
    for (const b of bulbs) {
      ctx.fillStyle = b.on ? b.c : b.o;
      ctx.beginPath(); ctx.arc(px, py + b.dy, 1.7, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();
  }

  function loop(now) { draw(now); requestAnimationFrame(loop); }

  function draw(now) {
    if (!ctx || !canvas) return;
    const w = canvas.clientWidth || 700, h = canvas.clientHeight || 500;
    ctx.fillStyle = '#1e3a5f';
    ctx.fillRect(0, 0, w, h);
    const scale = view.scale, cx = view.cx, cy = view.cy;
    const toX = (x) => w / 2 + (x - cx) * scale;
    const toY = (y) => h / 2 - (y - cy) * scale;

    // 建筑物叠加层：画在道路下层，浅蓝半透明轮廓，不遮挡路面与车辆
    if (showBuildings && buildings.length) {
      ctx.save();
      ctx.fillStyle = 'rgba(160, 196, 232, 0.22)';
      ctx.strokeStyle = 'rgba(160, 196, 232, 0.50)';
      ctx.lineWidth = scale >= 0.32 ? 1.0 : 0.7;
      ctx.beginPath();
      for (let i = 0; i < buildings.length; i++) {
        const pts = buildings[i];
        if (!pts || pts.length < 3) continue;
        ctx.moveTo(toX(pts[0][0]), toY(pts[0][1]));
        for (let j = 1; j < pts.length; j++) ctx.lineTo(toX(pts[j][0]), toY(pts[j][1]));
        ctx.closePath();
      }
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }

    if (geometry) {
      const roadCol = '#a0c4e8';
      ctx.lineJoin = 'round'; ctx.lineCap = 'round';
      const lw = Math.max(0.8, Math.min(20, 3.2 * scale));

      if (scale >= 0.32) {
        // 中近距离：画真实铺装路面（路口多边形+内部连接+各车道），道路连贯通顺
        ctx.fillStyle = roadCol;
        (geometry.junction_polys || []).forEach((jp) => {
          const pts = jp.pts || [];
          if (pts.length < 3) return;
          ctx.beginPath();
          ctx.moveTo(toX(pts[0][0]), toY(pts[0][1]));
          for (let i = 1; i < pts.length; i++) ctx.lineTo(toX(pts[i][0]), toY(pts[i][1]));
          ctx.closePath(); ctx.fill();
        });
        ctx.strokeStyle = roadCol;
        ctx.lineWidth = lw * 1.05;
        ctx.beginPath();
        (geometry.internal_lanes || []).forEach((il) => strokePoly(il.pts, toX, toY));
        ctx.stroke();

        ctx.lineWidth = lw;
        ctx.beginPath();
        (geometry.lanes || []).forEach((ln) => strokePoly(ln.pts, toX, toY));
        ctx.stroke();
      } else {
        // 缩小概览模式：按每条道路中心线画细线（0.75~1.4px 自适应），不画大路口块与车道叠加，避免近邻道路糊成一片
        ctx.strokeStyle = roadCol;
        ctx.lineWidth = Math.max(0.75, Math.min(1.4, 1.8 * scale));
        ctx.beginPath();
        (geometry.edges || []).forEach((e) => strokePoly(e.pts, toX, toY));
        ctx.stroke();
      }

      // 宏观路况染色：按「道路车辆平均车速 / 该路段限速」把路段染成 绿(畅通)/黄(缓行)/红(拥堵)
      if (macroHeat && edgeSpeedSum.size > 0 && geometry.edges) {
        const heatW = scale >= 0.32 ? Math.max(3.0, lw * 1.15) : Math.max(1.8, lw * 1.2);
        ctx.lineWidth = heatW;
        ctx.lineCap = 'round';
        for (const e of geometry.edges) {
          if (!edgeSpeedCnt.has(e.id)) continue;
          const avgRatio = edgeSpeedSum.get(e.id) / edgeSpeedCnt.get(e.id);
          ctx.strokeStyle = ratioColor(avgRatio);
          ctx.beginPath(); strokePoly(e.pts, toX, toY); ctx.stroke();
        }
      }

      // 第 2 步路段编辑高亮
      if (window.Pipeline && Pipeline.current === 2 && window.RoadEditPanel) {
        const selSet = RoadEditPanel.getSelectedEdges();
        if (selSet && selSet.size) {
          (geometry.edges || []).forEach((e) => {
            if (!selSet.has(e.id)) return;
            ctx.strokeStyle = 'rgba(255, 107, 53, 0.30)'; ctx.lineWidth = lw + 6; ctx.beginPath(); strokePoly(e.pts, toX, toY); ctx.stroke();
            ctx.strokeStyle = '#ff6b35'; ctx.lineWidth = Math.max(3.5, lw * 0.85); ctx.beginPath(); strokePoly(e.pts, toX, toY); ctx.stroke();
          });
        }
        // 新建路段画线预览
        const cp = RoadEditPanel.getCreatePreview();
        if (cp && cp.active) {
          if (cp.p1) {
            ctx.fillStyle = '#4a90d9'; ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(toX(cp.p1.x), toY(cp.p1.y), 7, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
          }
          if (cp.p1 && cp.p2) {
            ctx.strokeStyle = '#4a90d9'; ctx.lineWidth = 5; ctx.setLineDash([8, 5]);
            ctx.beginPath(); ctx.moveTo(toX(cp.p1.x), toY(cp.p1.y)); ctx.lineTo(toX(cp.p2.x), toY(cp.p2.y)); ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = '#ff6b35'; ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(toX(cp.p2.x), toY(cp.p2.y), 7, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
          }
        }
      }

      // OD 显示（仅第 3/4 步已选点）
      if (window.OriginPanel) {
        const ov = OriginPanel.getCanvasOverlays();
        if (ov && ov.showSel && ov.netPath === netPath) {
          let idx = 0;
          (ov.selected || []).forEach((o) => {
            idx++;
            const px = toX(o.x), py = toY(o.y);
            ctx.fillStyle = '#ff6b35'; ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.6;
            ctx.beginPath(); ctx.arc(px, py, 6, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
            ctx.fillStyle = '#ff6b35'; ctx.font = 'bold 11px sans-serif'; ctx.fillText(String(idx), px + 8, py - 6);
          });
          if (ov.dests) for (const dp of ov.dests.values()) {
            if (dp.x == null) continue;
            const px = toX(dp.x), py = toY(dp.y);
            ctx.fillStyle = '#4a90d9'; ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.5;
            ctx.fillRect(px - 5, py - 5, 10, 10); ctx.strokeRect(px - 5, py - 5, 10, 10);
          }

          // 当前在列表中选中的 OD 点：画醒目脉冲光圈 + 标签气泡告诉用户它在路网的位置
          if (ov.focusHighlight && ov.focusHighlight.id) {
            let fx = null, fy = null, tagTxt = '';
            if (ov.focusHighlight.kind === 'origin') {
              const idx = (ov.selected || []).findIndex((x) => x.edge_id === ov.focusHighlight.id);
              const fo = idx >= 0 ? ov.selected[idx] : null;
              if (fo && fo.x != null) { fx = fo.x; fy = fo.y; tagTxt = '起点 ' + (idx + 1); }
            } else if (ov.dests) {
              let i = 0;
              for (const [eid, dp] of ov.dests.entries()) {
                i++;
                if (eid === ov.focusHighlight.id && dp && dp.x != null) { fx = dp.x; fy = dp.y; tagTxt = '终点 ' + i; break; }
              }
            }
            if (fx != null) {
              const px = toX(fx), py = toY(fy);
              const pulse = 14 + 3 * Math.sin(now / 220);
              ctx.save();
              ctx.fillStyle = 'rgba(255, 107, 53, 0.18)';
              ctx.beginPath(); ctx.arc(px, py, pulse + 5, 0, Math.PI * 2); ctx.fill();
              ctx.strokeStyle = '#ff6b35'; ctx.lineWidth = 3;
              ctx.beginPath(); ctx.arc(px, py, pulse, 0, Math.PI * 2); ctx.stroke();
              ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2;
              ctx.beginPath(); ctx.arc(px, py, 8, 0, Math.PI * 2); ctx.stroke();

              ctx.font = 'bold 13px "Microsoft YaHei", "微软雅黑", sans-serif';
              const tw = ctx.measureText(tagTxt).width + 18;
              const bx = px + 16, by = py - 34;
              ctx.fillStyle = '#ff6b35';
              ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.5;
              ctx.beginPath(); ctx.roundRect(bx, by, tw, 26, 7); ctx.fill(); ctx.stroke();
              ctx.fillStyle = '#ffffff';
              ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
              ctx.fillText(tagTxt, bx + 9, by + 13);
              ctx.restore();
            }
          }
        }
      }

      // 红绿灯大图标：第 5 步选中态金圈高亮 + 加灯后短暂闪烁，任何步骤都能清楚看到位置
      const showTlsEl = document.getElementById('showTlsOnCanvas');
      if (geometry.tls && geometry.tls.length && (!showTlsEl || showTlsEl.checked)) {
        const activeTls = (window.TlsPanel && TlsPanel.getActiveTlsId) ? TlsPanel.getActiveTlsId() : '';
        const isStep5 = window.Pipeline && Pipeline.current === 5;
        // 先画非选中灯，最后画选中灯让它在最上层不被遮挡
        const sorted = [...geometry.tls].sort((a, b) => (a.id === activeTls ? 1 : 0) - (b.id === activeTls ? 1 : 0));
        sorted.forEach((tl) => {
          const st = latestTlsStates[tl.id] || '';
          const selected = isStep5 && tl.id === activeTls;
          const pulse = tl.id === flashTlsId && now < flashUntil;
          const px = toX(tl.x), py = toY(tl.y);
          if (scale < 0.15 && !selected && !pulse) {
            // 极缩视图只画微小圆点，避免多个小灯牌挤成一团
            ctx.fillStyle = st ? (/[Gg]/.test(st) ? '#4ade80' : (/[yY]/.test(st) ? '#fde047' : '#ef4444')) : '#a0c4e8';
            ctx.beginPath(); ctx.arc(px, py, 2, 0, Math.PI * 2); ctx.fill();
          } else {
            drawSignalDot(px, py, st, selected, pulse);
          }
        });
      } else if (geometry.junctions) {
        // 若未勾选显示灯色但当前处于第 5 步，画小型空心标记提示位置
      }
    }

    // 平滑车辆绘制
    const cars = computeSmoothVehicles(now);
    // 醒目但不过度夸张：半径 2.6~4px（在路面上清晰可见，颜色鲜亮带细描边）
    const dotR = Math.max(2.5, Math.min(3.8, 2.8 * Math.sqrt(Math.max(0.25, scale))));
    for (const v of cars) {
      const px = toX(v.x), py = toY(v.y);
      if (px < -20 || px > w + 20 || py < -20 || py > h + 20) continue;
      ctx.fillStyle = speedColor(v.s, v.l);
      ctx.strokeStyle = 'rgba(15, 23, 42, 0.65)';
      ctx.lineWidth = 0.8;
      ctx.beginPath(); ctx.arc(px, py, dotR, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    }

    if (geometry) drawScaleBar(w, h);
  }

  function drawScaleBar(w, h) {
    const scale = view.scale;
    if (!scale || scale <= 0) return;
    // 目标像素长度约 110px，按 1 / 2 / 5 × 10^n 取整出整齐米数
    const targetPx = 110;
    const rawM = targetPx / scale;
    if (rawM <= 0) return;
    const pow = Math.pow(10, Math.floor(Math.log10(rawM)));
    const norm = rawM / pow;
    let mult = 1;
    if (norm >= 5) mult = 5;
    else if (norm >= 2) mult = 2;
    const meters = mult * pow;
    const pxLen = meters * scale;
    if (pxLen < 12 || pxLen > w * 0.6) return;

    const label = meters >= 1000 ? `${Number((meters / 1000).toFixed(2))} km` : `${meters} m`;
    const x2 = w - 18, x1 = x2 - pxLen;
    const yBar = h - 20;
    const boxLeft = x1 - 12, boxW = pxLen + 24, boxTop = yBar - 34, boxH = 44;

    ctx.save();
    // 白底小圆角卡片，符合全站配色
    ctx.fillStyle = 'rgba(255, 255, 255, 0.95)';
    ctx.strokeStyle = 'rgba(160, 196, 232, 0.9)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.roundRect(boxLeft, boxTop, boxW, boxH, 7);
    ctx.fill(); ctx.stroke();

    // 刻度横线 + 两端刻度 + 中线半刻度
    ctx.strokeStyle = '#1e3a5f';
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    ctx.moveTo(x1, yBar - 5); ctx.lineTo(x1, yBar + 2);
    ctx.moveTo(x1, yBar); ctx.lineTo(x2, yBar);
    ctx.moveTo(x2, yBar - 5); ctx.lineTo(x2, yBar + 2);
    ctx.stroke();
    // 橙色中点刻度点缀品牌色
    ctx.strokeStyle = '#ff6b35';
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ctx.moveTo(x1 + pxLen / 2, yBar - 3); ctx.lineTo(x1 + pxLen / 2, yBar + 2);
    ctx.stroke();

    ctx.fillStyle = '#1e3a5f';
    ctx.font = '700 12.5px "Microsoft YaHei", "微软雅黑", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, (x1 + x2) / 2, boxTop + 12);
    ctx.restore();
  }

  function worldToScreen(x, y) {
    const r = canvas.getBoundingClientRect();
    return { x: r.width / 2 + (x - view.cx) * view.scale, y: r.height / 2 - (y - view.cy) * view.scale };
  }

  return {
    init, loadNetwork, pollStatus, fitView, resizeCanvas, centerOn, flashTls, worldToScreen, resetForNewNetwork, markSimStarted, markSimFailed, refreshSpeedUi: () => document.dispatchEvent(new Event('syncspeedchips')),
    getNetPath: () => netPath, getScale: () => view.scale, getGeometry: () => geometry, getTlsStates: () => latestTlsStates,
  };
})();
