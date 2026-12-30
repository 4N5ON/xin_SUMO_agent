// OD 点确认（第 3 步）与车辆配置（第 4 步）状态管理。
// 约定：路网上只显示用户主动点选确认的 OD 点（橙点起点、紫方块终点），不显示候选点，不自动预填候选。
window.OriginPanel = (function () {
  let analysis = null;
  let analyzedNet = '';
  let netPath = '';
  const selectedOrigins = new Map(); // edge_id -> {edge_id, label, count, x, y}
  const destPoints = new Map();      // edge_id -> {x, y}
  let busy = false;
  let focusHighlight = { kind: '', id: '' };
  let focusTimer = null;

  function init() {
    // 三个独立点选控制按钮 + 按需大模型生成 OD 建议按钮
    document.getElementById('btnModePickOrigin').addEventListener('click', () => {
      App.setMapMode(App.mapMode === 'origin' ? '' : 'origin');
    });
    document.getElementById('btnModePickDest').addEventListener('click', () => {
      App.setMapMode(App.mapMode === 'dest' ? '' : 'dest');
    });
    document.getElementById('btnModePickOff').addEventListener('click', () => App.setMapMode(''));
    const bbBtn = document.getElementById('btnAutoBalancedOd');
    if (bbBtn) bbBtn.addEventListener('click', fillBalancedOd);
    window.addEventListener('mapmodechange', syncModeButtons);

    document.getElementById('btnRefreshAnalysis').addEventListener('click', () => {
      const np = netPath || App.state.last_net_path;
      if (np) refreshAnalysis(np).then(() => toast('路网统计已刷新', 'success'));
    });
    document.getElementById('btnClearOrigins').addEventListener('click', () => { selectedOrigins.clear(); if (focusHighlight.kind === 'origin') clearFocus(); renderUi(); });
    document.getElementById('btnClearDests').addEventListener('click', () => { destPoints.clear(); if (focusHighlight.kind === 'dest') clearFocus(); renderUi(); });

    ['vcCar', 'vcBus', 'vcTruck', 'vcEbike'].forEach((id) => document.getElementById(id).addEventListener('input', updateTypeTotal));
    document.querySelectorAll('[data-vpreset]').forEach((btn) => btn.addEventListener('click', () => applyVehiclePreset(btn.dataset.vpreset)));

    document.getElementById('btnPlanStart').addEventListener('click', () => startWithPlan(false));
    document.getElementById('btnPlanOnlyGen').addEventListener('click', () => startWithPlan(true));

    window.addEventListener('appcanvasclick', (e) => handleCanvasPick(e.detail.x, e.detail.y));
    document.getElementById('planDuration').addEventListener('input', (e) => { document.getElementById('simDuration').value = e.target.value; });

    syncModeButtons();
    updateTypeTotal();
  }

  function syncModeButtons() {
    const bo = document.getElementById('btnModePickOrigin');
    const bd = document.getElementById('btnModePickDest');
    const off = document.getElementById('btnModePickOff');
    if (!bo || !bd) return;
    const oOn = App.mapMode === 'origin', dOn = App.mapMode === 'dest';
    bo.classList.toggle('active', oOn); bo.classList.toggle('btn-primary', oOn);
    bd.classList.toggle('active', dOn); bd.classList.toggle('btn-primary', dOn);
    bo.textContent = oOn ? '关闭选起点' : '开启选起点';
    bd.textContent = dOn ? '关闭选终点' : '开启选终点';
    bo.title = oOn ? '当前正在选起点：在路网上点击道路添加/取消起点；点此按钮关闭点选' : '点击开启选起点，再到路网上点击道路添加起点';
    bd.title = oOn ? '当前正在选终点：在路网上点击道路添加/取消终点；点此按钮关闭点选' : '点击开启选终点，再到路网上点击道路添加终点';
    off.classList.toggle('btn-primary', !oOn && !dOn);
  }

  async function fillBalancedOd() {
    const np = netPath || (window.SimPanel && SimPanel.getNetPath()) || (App.state && App.state.last_net_path) || '';
    if (!np) return toast('请先导入路网', 'error');
    const btn = document.getElementById('btnAutoBalancedOd');
    const oldTxt = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '大模型分配中…'; }
    const hint = document.getElementById('odBalanceHint');
    if (hint) hint.innerHTML = '<span style="color:#4a90d9;font-weight:600">大模型正在读取候选路段并规划均衡 OD，通常需要 10~30 秒，请稍候…</span>';
    try {
      const r = await api('/api/agent/plan-od', { method: 'POST', body: { net_path: np } });
      if (r && r.od_plan && (r.od_plan.origins || []).length) {
        applyOdPlan(r.od_plan);
        const oN = (r.od_plan.origin_ids || r.od_plan.origins || []).length;
        const dN = (r.od_plan.destination_ids || r.od_plan.destinations || []).length;
        toast(`大模型已完成均衡分配：${oN} 个起点、${dN} 个终点（已填入列表并标在路网上）`, 'success', 5000);
        if (window.ChatPanel && ChatPanel.notifyOdResult) ChatPanel.notifyOdResult(r);
        else renderUi();
      } else {
        const why = (r && (r.reply || r.error)) || '大模型未返回有效方案，请重试';
        toast('分配失败：' + why.replace(/\*\*/g, '').slice(0, 90), 'error', 7000);
        if (window.ChatPanel && ChatPanel.notifyOdResult) ChatPanel.notifyOdResult(r);
        renderUi();
      }
    } catch (e) {
      toast('请求大模型均衡分配 OD 失败：' + e.message, 'error', 6500);
      renderUi();
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = oldTxt || '大模型均衡分配 OD'; }
    }
  }

  function applyOdPlan(plan) {
    if (!plan || !Array.isArray(plan.origins)) return;
    selectedOrigins.clear();
    destPoints.clear();
    focusHighlight = { kind: '', id: '' };
    plan.origins.forEach((it) => {
      if (!it || !it.edge_id) return;
      selectedOrigins.set(it.edge_id, { edge_id: it.edge_id, label: '大模型分配', count: 0, x: it.x, y: it.y });
    });
    (plan.destinations || []).forEach((it) => {
      if (!it || !it.edge_id) return;
      destPoints.set(it.edge_id, { x: it.x, y: it.y });
    });
    renderUi();
  }

  function updateTypeTotal() {
    const sum = ['vcCar', 'vcBus', 'vcTruck', 'vcEbike'].reduce((acc, id) => acc + (parseInt(document.getElementById(id).value || '0', 10) || 0), 0);
    document.getElementById('typeTotalLabel').textContent = sum;
  }

  function applyVehiclePreset(key) {
    const curTotal = Math.max(10, parseInt(document.getElementById('typeTotalLabel').textContent || '200', 10) || 200);
    let car = curTotal, bus = 0, truck = 0, ebike = 0;
    if (key === 'mix') { car = Math.round(curTotal * 0.8); bus = Math.round(curTotal * 0.1); truck = curTotal - car - bus; }
    else if (key === 'bus') { bus = Math.round(curTotal * 0.3); truck = Math.round(curTotal * 0.1); car = curTotal - bus - truck; }
    else if (key === 'ebike') { car = Math.round(curTotal * 0.65); bus = Math.round(curTotal * 0.08); truck = Math.round(curTotal * 0.07); ebike = curTotal - car - bus - truck; }
    document.getElementById('vcCar').value = car;
    document.getElementById('vcBus').value = bus;
    document.getElementById('vcTruck').value = truck;
    document.getElementById('vcEbike').value = ebike;
    updateTypeTotal();
  }

  async function refreshAnalysis(path) {
    if (!path) return null;
    try {
      const r = await api('/api/map/analyze-net', { method: 'POST', body: { net_path: path, max_candidates: 60 } });
      if (!r.ok) return null;
      analysis = r; analyzedNet = path; netPath = path;
      // 不在分析刷新时按 destination_pool 删除已选 OD 点（大模型分配的起点允许不在终点池内，已由 MCP 做可达性校验）
      renderUi();
      if (window.TlsPanel) TlsPanel.refreshFromAnalysis(r.tls || [], path);
      return r;
    } catch (e) { return null; }
  }

  // 点选模式开启时，点击路网 -> 吸附到该道路 -> 直接切换该道路的起点/终点状态
  async function handleCanvasPick(wx, wy) {
    if (App.mapMode !== 'origin' && App.mapMode !== 'dest') return;
    if (window.Pipeline && Pipeline.current !== 3) return;
    const np = netPath || App.state.last_net_path;
    if (!np) return;
    try {
      const r = await api('/api/map/pick-point', { method: 'POST', body: { net_path: np, x: wx, y: wy } });
      if (!r.ok || !r.nearest_edge) return;
      const ne = r.nearest_edge;
      if (ne.dist_m > 300) { toast(`点击位置距最近路段 ${Math.round(ne.dist_m)}m 较远，请点在路网上`, 'error', 3000); return; }
      let isNew = false;
      if (App.mapMode === 'origin') {
        if (selectedOrigins.has(ne.edge_id)) selectedOrigins.delete(ne.edge_id);
        else {
          selectedOrigins.set(ne.edge_id, { edge_id: ne.edge_id, label: '手动点选', count: 0, x: ne.x, y: ne.y });
          isNew = true;
        }
      } else {
        if (destPoints.has(ne.edge_id)) destPoints.delete(ne.edge_id);
        else {
          destPoints.set(ne.edge_id, { x: ne.x, y: ne.y });
          isNew = true;
        }
      }
      renderUi();
      if (isNew && ne.allow_passenger === false) {
        toast('已选中该路段（注意：此路在 OSM 中为步行道等非机动路，默认不能跑小汽车；若发车少请在第1步选含主干道的区域或调清洗设置）', '', 4200);
      }
    } catch (e) { /* ignore */ }
  }

  function hitTestSelectedAtScreen(mx, my, toX, toY, radPx = 11) {
    for (const o of selectedOrigins.values()) {
      if (o.x != null && Math.hypot(toX(o.x) - mx, toY(o.y) - my) <= radPx) return { kind: 'origin', id: o.edge_id };
    }
    for (const [eid, dp] of destPoints.entries()) {
      if (dp.x != null && Math.hypot(toX(dp.x) - mx, toY(dp.y) - my) <= radPx) return { kind: 'dest', id: eid };
    }
    return null;
  }

  function _edgeCenter(eid) {
    const geo = window.SimPanel && SimPanel.getGeometry ? SimPanel.getGeometry() : null;
    const eObj = geo && (geo.edges || []).find((x) => x.id === eid);
    if (eObj && eObj.pts && eObj.pts.length) {
      const m = eObj.pts[Math.floor(eObj.pts.length / 2)];
      return { x: m[0], y: m[1] };
    }
    return null;
  }

  function clearFocus() {
    focusHighlight = { kind: '', id: '' };
  }

  function focusPoint(kind, id) {
    focusHighlight = { kind, id };
    let tx = null, ty = null;
    if (kind === 'origin') {
      const o = selectedOrigins.get(id);
      if (o) {
        if (o.x == null || o.y == null) { const c = _edgeCenter(id); if (c) { o.x = c.x; o.y = c.y; } }
        tx = o.x; ty = o.y;
      }
    } else {
      const dp = destPoints.get(id);
      if (dp) {
        if (dp.x == null || dp.y == null) { const c = _edgeCenter(id); if (c) { dp.x = c.x; dp.y = c.y; } }
        tx = dp.x; ty = dp.y;
      }
    }
    renderUi();
    const containerSel = kind === 'origin' ? '#selectedOriginsBox .origin-item.selected-row' : '#selectedDestsBox .origin-item.selected-row';
    const row = document.querySelector(containerSel);
    if (row) row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    // 自动把画布切到路网视图并居中到该点（不改变当前缩放等级，方便对照周围路网）
    if (window.App && App.switchCenterView) App.switchCenterView('net');
    if (tx != null && ty != null && window.SimPanel && SimPanel.centerOn) SimPanel.centerOn(tx, ty);
  }

  function resetForNewNetwork() {
    selectedOrigins.clear();
    destPoints.clear();
    analysis = null;
    analyzedNet = '';
    netPath = (App.state && App.state.last_net_path) || '';
    focusHighlight = { kind: '', id: '' };
    const note = document.getElementById('planGenNote'); if (note) note.textContent = '';
    renderUi();
    const box = document.getElementById('selectedOriginsBox');
    if (box) box.innerHTML = '';
    const osm = document.getElementById('originSummary'); if (osm) osm.textContent = '新路网加载中…';
  }

  function renderUi() {
    document.getElementById('selOriginCount').textContent = selectedOrigins.size;
    const box = document.getElementById('selectedOriginsBox');
    if (!selectedOrigins.size) {
      box.innerHTML = '';
    } else {
      box.innerHTML = '';
      Array.from(selectedOrigins.values()).forEach((o, idx) => {
        const row = document.createElement('div');
        row.className = 'origin-item' + (focusHighlight.kind === 'origin' && focusHighlight.id === o.edge_id ? ' selected-row' : '');
        row.style.cursor = 'pointer';
        row.title = '点击此行在路网上高亮定位该起点';
        row.innerHTML = `<div class="o-info"><span class="o-edge">${idx + 1}. ${esc(o.edge_id)}</span><span class="o-tag">${esc(o.label || '起点')}</span></div>
          <div style="display:flex;align-items:center;gap:6px">
            <label class="tiny muted" style="display:inline-flex;align-items:center;gap:3px">数量<input type="number" class="o-count" value="${o.count || 0}" min="0" title="每点发车数，0=均摊" style="width:52px" /></label>
            <button class="btn btn-del-item o-del" type="button">删除</button>
          </div>`;
        row.querySelector('.o-count').addEventListener('input', (ev) => { o.count = Math.max(0, parseInt(ev.target.value || '0', 10) || 0); });
        row.querySelector('.o-del').addEventListener('click', () => {
          selectedOrigins.delete(o.edge_id);
          if (focusHighlight.kind === 'origin' && focusHighlight.id === o.edge_id) clearFocus();
          renderUi();
          toast(`已删除起点 ${o.edge_id}`);
        });
        row.addEventListener('click', (ev) => {
          if (ev.target.closest('button') || ev.target.tagName === 'INPUT' || ev.target.tagName === 'LABEL') return;
          focusPoint('origin', o.edge_id);
        });
        box.appendChild(row);
      });
    }

    // 终点与起点一样逐条列出全部已选终点，每条带独立「删除」按钮
    const dCountEl = document.getElementById('selDestCount');
    if (dCountEl) dCountEl.textContent = destPoints.size;
    const dBox = document.getElementById('selectedDestsBox');
    if (dBox) {
      if (!destPoints.size) {
        dBox.innerHTML = '';
      } else {
        dBox.innerHTML = '';
        Array.from(destPoints.entries()).forEach(([eid, dp], idx) => {
          const row = document.createElement('div');
          row.className = 'origin-item' + (focusHighlight.kind === 'dest' && focusHighlight.id === eid ? ' selected-row' : '');
          row.style.cursor = 'pointer';
          row.title = '点击此行在路网上高亮定位该终点';
          row.innerHTML = `<div class="o-info"><span class="o-edge">${idx + 1}. ${esc(eid)}</span><span class="o-tag" style="background:rgba(74,144,217,0.16);color:#1e3a5f">终点</span></div>
            <button class="btn btn-del-item d-del" type="button">删除</button>`;
          row.querySelector('.d-del').addEventListener('click', () => {
            destPoints.delete(eid);
            if (focusHighlight.kind === 'dest' && focusHighlight.id === eid) clearFocus();
            renderUi();
            toast(`已删除终点 ${eid}`);
          });
          row.addEventListener('click', (ev) => {
            if (ev.target.closest('button')) return;
            focusPoint('dest', eid);
          });
          dBox.appendChild(row);
        });
      }
    }

    if (analysis) {
      document.getElementById('originSummary').innerHTML = `可通行路段 <b>${analysis.passenger_edge_count}</b> 条 · 连通率 <b>${analysis.connectivity_pct}%</b> · 红绿灯 <b>${analysis.tls_count}</b> 处`;
    }
    const ds = document.getElementById('destSummary');
    if (ds) ds.textContent = destPoints.size ? `已选 ${destPoints.size} 个终点` : '';
    const hint = document.getElementById('odBalanceHint');
    if (hint) {
      if (selectedOrigins.size <= 2 || (destPoints.size > 0 && destPoints.size <= 1)) {
        hint.innerHTML = '<span style="color:#ff6b35;font-weight:600">提示：当前起/终点较少，车辆会集中走少数路径。可多点几个起点，或点上方「大模型均衡分配 OD」交给大模型规划。</span>';
      } else {
        hint.textContent = `当前已选 ${selectedOrigins.size} 个起点` + (destPoints.size ? `、${destPoints.size} 个终点` : '（终点自动分散到全网可达道路）') + '，车流将分散到多条路径。';
      }
    }
  }

  function getCanvasOverlays() {
    const step = window.Pipeline ? Pipeline.current : 3;
    return {
      step,
      showCands: false, // 永远不在路网上画候选点！
      showSel: step === 3 || step === 4,
      selected: Array.from(selectedOrigins.values()),
      dests: destPoints,
      focusHighlight,
      netPath,
    };
  }

  function buildRouteArgs() {
    const np = (window.SimPanel && SimPanel.getNetPath()) || netPath || App.state.last_net_path;
    const tc = {
      car: Math.max(0, parseInt(document.getElementById('vcCar').value || '0', 10) || 0),
      bus: Math.max(0, parseInt(document.getElementById('vcBus').value || '0', 10) || 0),
      truck: Math.max(0, parseInt(document.getElementById('vcTruck').value || '0', 10) || 0),
      ebike: Math.max(0, parseInt(document.getElementById('vcEbike').value || '0', 10) || 0),
    };
    const cleanCounts = {};
    Object.entries(tc).forEach(([k, v]) => { if (v > 0) cleanCounts[k] = v; });
    const spd = (id, def) => Number((parseFloat(document.getElementById(id).value || String(def)) / 3.6).toFixed(2));
    const len = (id, def) => parseFloat(document.getElementById(id).value || String(def));
    const acc = (id, def) => parseFloat(document.getElementById(id).value || String(def));
    const extra_vtype_params = {
      car: { maxSpeed: spd('spdCar', 60), length: len('lenCar', 5), accel: acc('accCar', 2.6) },
      bus: { maxSpeed: spd('spdBus', 45), length: len('lenBus', 12), accel: acc('accBus', 1.2) },
      truck: { maxSpeed: spd('spdTruck', 45), length: len('lenTruck', 9), accel: acc('accTruck', 1.3) },
      ebike: { maxSpeed: spd('spdEbike', 22), length: len('lenEbike', 1.8), accel: acc('accEbike', 1.5) },
    };
    const origins = Array.from(selectedOrigins.values()).map((o) => ({ edge_id: o.edge_id, count: o.count || 0 }));
    const hasExplicit = origins.some((o) => o.count > 0);
    const totalType = Object.values(cleanCounts).reduce((a, b) => a + b, 0) || 200;
    const seedEl = document.getElementById('planSeed');
    const args = {
      net_path: np,
      vehicle_count: hasExplicit ? origins.reduce((a, b) => a + b.count, 0) : totalType,
      end: parseFloat(document.getElementById('planDuration').value || '300'),
      seed: seedEl ? parseInt(seedEl.value || '42', 10) : 42,
      depart_mode: document.getElementById('departMode').value || 'uniform',
      extra_vtype_params,
    };
    if (Object.keys(cleanCounts).length) args.type_counts = cleanCounts;
    if (origins.length) args.origins = origins;
    if (destPoints.size) args.destinations = Array.from(destPoints.keys());
    return args;
  }

  async function startWithPlan(onlyGenerate = false) {
    if (busy) return;
    const args = buildRouteArgs();
    if (!args.net_path) { toast('请先导入路网', 'error'); return; }
    busy = true;
    const b1 = document.getElementById('btnPlanStart'), b2 = document.getElementById('btnPlanOnlyGen');
    if (b1) b1.disabled = true;
    if (b2) b2.disabled = true;
    document.getElementById('planGenNote').textContent = onlyGenerate ? '正在生成并校验车流路线…' : '正在按当前配置生成车流并启动 SUMO…';
    try {
      if (onlyGenerate) {
        const r = await api('/api/map/generate-routes', { method: 'POST', body: args });
        document.getElementById('planGenNote').textContent = r.ok ? `已生成 ${r.generated_vehicle_count} 辆车，车型分布 ${JSON.stringify(r.type_counts_actual || {})}。` : '生成失败：' + (r.error || '');
        toast(r.ok ? `预览生成成功：${r.generated_vehicle_count} 辆车` : ('生成失败：' + r.error), r.ok ? 'success' : 'error');
      } else {
        // 发请求前先标记当前会话为活跃，避免准备/启动窗口期收到 heartbeat/轮询误判成旧仿真
        if (window.SimPanel && SimPanel.markSimStarted) SimPanel.markSimStarted();
        const r = await api('/api/sim/prepare-start', {
          method: 'POST',
          body: {
            net_path: args.net_path, duration: args.end, vehicle_count: args.vehicle_count, seed: args.seed,
            speed_factor: parseFloat(document.getElementById('simSpeedFactor').value || '1'),
            step_length: parseFloat(document.getElementById('simStepLength').value || '0.5'),
            origins: args.origins, destinations: args.destinations, type_counts: args.type_counts,
            extra_vtype_params: args.extra_vtype_params, depart_mode: args.depart_mode,
          },
        });
        if (!r.ok) {
          if (window.SimPanel && SimPanel.markSimFailed) SimPanel.markSimFailed();
          document.getElementById('planGenNote').textContent = '启动失败：' + (r.error || '');
          toast('启动失败：' + (r.error || ''), 'error', 5000);
        } else {
          const gen = r.routes ? r.routes.generated_vehicle_count : args.vehicle_count;
          document.getElementById('planGenNote').textContent = `运行 ${r.run_id}：已生成 ${gen} 辆车。`;
          document.getElementById('runIdLabel').textContent = 'run_id: ' + r.run_id;
          App.switchCenterView('net');
          toast(`已生成 ${gen} 辆车并启动仿真！`, 'success', 4000);
          if (SimPanel.markSimStarted) SimPanel.markSimStarted();
          SimPanel.pollStatus();
        }
      }
    } catch (e) {
      if (window.SimPanel && SimPanel.markSimFailed) SimPanel.markSimFailed();
      document.getElementById('planGenNote').textContent = '异常：' + e.message;
    } finally {
      busy = false;
      if (b1) b1.disabled = false;
      if (b2) b2.disabled = false;
    }
  }

  return {
    init, refreshAnalysis, getCanvasOverlays, startWithPlan, renderUi, applyOdPlan, resetForNewNetwork,
    getSelectedCount: () => selectedOrigins.size, getAnalyzedNet: () => analyzedNet, hitTestSelectedAtScreen, focusPoint,
  };
})();
