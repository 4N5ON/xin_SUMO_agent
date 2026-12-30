// 红绿灯面板：灯位地图标记与增删、相位可视化编辑、批量配时、运行中热更新与默认配时保存
window.TlsPanel = (function () {
  let tlsData = [];
  let netPath = '';
  let activeTlsId = '';
  const checkedIds = new Set();
  const drafts = {}; // tls_id -> [{duration, state}]
  const origPhases = {}; // 原始 phases 备份用于恢复
  let tlsLayer = null;

  function mapRef() { return window.MapPanel && MapPanel.getMap ? MapPanel.getMap() : null; }

  function init() {
    const m = mapRef();
    if (m) {
      tlsLayer = L.layerGroup().addTo(m);
    }

    document.getElementById('btnManualAddTls').addEventListener('click', () => {
      const next = App.mapMode === 'tls_add' ? '' : 'tls_add';
      App.setMapMode(next);
    });
    window.addEventListener('mapmodechange', syncAddTlsBtn);
    document.getElementById('btnRefreshAnalysis') && null;
    document.getElementById('showTlsOnCanvas').addEventListener('change', () => {});

    document.getElementById('tlsSelectAll').addEventListener('change', (e) => {
      checkedIds.clear();
      if (e.target.checked) tlsData.forEach((t) => checkedIds.add(t.id));
      renderList();
      updateCheckedLabel();
    });

    document.getElementById('btnAddTlsPhase').addEventListener('click', () => {
      if (!activeTlsId) return;
      const arr = ensureDraft(activeTlsId);
      const last = arr.length ? { ...arr[arr.length - 1], duration: 30 } : { duration: 30, state: 'G' };
      arr.push(last);
      renderEditor();
    });

    document.getElementById('btnRemoveSelectedTls').addEventListener('click', removeActiveTls);

    document.querySelectorAll('[data-tlspreset]').forEach((btn) => {
      btn.addEventListener('click', () => applyPreset(btn.dataset.tlspreset));
    });

    document.getElementById('btnTlsApplyLive').addEventListener('click', applyLive);
    document.getElementById('btnTlsSaveDefault').addEventListener('click', saveDefault);
    document.getElementById('btnTlsAllRed').addEventListener('click', () => manualState('red'));
    document.getElementById('btnTlsAuto').addEventListener('click', () => manualState('__auto__'));
    document.getElementById('btnSyncRuntimeTls').addEventListener('click', syncFromRuntime);

    // 不再响应底图点击，避免底图打点
    window.addEventListener('appcanvasclick', (e) => {
      if (App.mapMode === 'tls_add') handleAddAtPoint(null, null, e.detail.x, e.detail.y);
    });

    setInterval(refreshLiveBadges, 1200);
  }


  function syncAddTlsBtn() {
    const btn = document.getElementById('btnManualAddTls');
    if (!btn) return;
    const on = App.mapMode === 'tls_add';
    btn.classList.toggle('btn-primary', on);
    btn.textContent = on ? '点击画布路口添加（点此退出）' : '添加红绿灯';
    const hint = document.getElementById('tlsAddHint');
    if (hint) hint.textContent = on
      ? '请在路网上点击要加灯的路口位置（会自动吸附到有车流通行的十字/丁字路口）。按 Esc 或再次点击按钮退出。'
      : '点上方按钮后，在路网上点击要加灯的路口位置即可添加；OSM 原有灯自动保留。如需大模型辅助，直接在右侧智能体对话框输入即可。';
  }

  function refreshFromAnalysis(list, path) {
    const oldPath = netPath;
    tlsData = list || [];
    netPath = path || netPath;
    if (oldPath && oldPath !== netPath) {
      Object.keys(drafts).forEach((k) => delete drafts[k]);
      checkedIds.clear();
    }
    // 清理不存在的勾选与草稿，保留仍存在的修改草稿
    const ids = new Set(tlsData.map((t) => t.id));
    for (const k of Array.from(checkedIds)) if (!ids.has(k)) checkedIds.delete(k);
    if (!ids.has(activeTlsId)) {
      activeTlsId = tlsData.length ? tlsData[0].id : '';
    }
    tlsData.forEach((t) => {
      origPhases[t.id] = (t.phases || []).map((p) => ({ duration: p.duration, state: p.state }));
    });
    renderList();
    renderMapMarkers();
    renderEditor();
  }

  function renderMapMarkers() {
    // 按要求不在 Leaflet 底图上画红绿灯标记；红绿灯图标统一画在生成路网画布上
    if (tlsLayer) tlsLayer.clearLayers();
  }

  function selectTls(id, panTo = true) {
    activeTlsId = id;
    ensureDraft(id);
    renderList();
    renderEditor();
    if (panTo && window.SimPanel && SimPanel.centerOn) {
      const t = tlsData.find((x) => x.id === id);
      if (t && t.x != null && t.y != null) SimPanel.centerOn(t.x, t.y);
    }
  }

  function ensureDraft(id) {
    if (!drafts[id]) {
      const t = tlsData.find((x) => x.id === id);
      drafts[id] = t ? (t.phases || []).map((p) => ({ duration: p.duration, state: p.state })) : [];
    }
    return drafts[id];
  }

  function renderList() {
    const el = document.getElementById('tlsList');
    const sumEl = document.getElementById('tlsSummary');
    if (sumEl) sumEl.innerHTML = '';
    el.innerHTML = '';
    tlsData.forEach((t, i) => {
      const row = document.createElement('div');
      row.className = 'tls-row' + (t.id === activeTlsId ? ' active' : '');
      row.dataset.tlsid = t.id;
      const checked = checkedIds.has(t.id) ? 'checked' : '';
      row.innerHTML = `
        <input type="checkbox" class="tls-chk" ${checked} />
        <span class="t-id">#${i + 1} ${esc(t.id)}</span>
        <span class="tiny muted">${t.phase_count}相位/${Math.round(t.cycle_s)}s</span>
        <span class="tls-live-pill" data-live-for="${esc(t.id)}">灯</span>`;
      row.querySelector('.tls-chk').addEventListener('click', (e) => e.stopPropagation());
      row.querySelector('.tls-chk').addEventListener('change', (e) => {
        if (e.target.checked) checkedIds.add(t.id); else checkedIds.delete(t.id);
        updateCheckedLabel();
      });
      row.addEventListener('click', () => selectTls(t.id));
      el.appendChild(row);
    });
    updateCheckedLabel();
    refreshLiveBadges();
  }

  function updateCheckedLabel() {
    document.getElementById('tlsCheckedCount').textContent = checkedIds.size;
  }

  function stateClass(st) {
    const s = (st || '').toUpperCase();
    if (s.includes('G')) return 'g';
    if (s.includes('Y')) return 'y';
    if (s.includes('R')) return 'r';
    return '';
  }

  function refreshLiveBadges() {
    const map = window.SimPanel && SimPanel.getTlsStates ? SimPanel.getTlsStates() : {};
    document.querySelectorAll('[data-live-for]').forEach((pill) => {
      const tid = pill.dataset.liveFor;
      if (map && map[tid]) {
        pill.textContent = map[tid].slice(0, 4);
        pill.className = 'tls-live-pill ' + stateClass(map[tid]);
      } else {
        pill.textContent = '待机';
        pill.className = 'tls-live-pill';
      }
    });
  }

  function colorStateHtml(st) {
    return Array.from(st || '').map((ch) => `<span class="st st-${esc(ch)}">${esc(ch)}</span>`).join('');
  }

  function renderEditor() {
    const title = document.getElementById('tlsEditorTitle');
    const rows = document.getElementById('tlsPhaseRows');
    if (!activeTlsId) {
      title.textContent = '当前路网无红绿灯可选';
      rows.innerHTML = '';
      return;
    }
    const arr = ensureDraft(activeTlsId);
    title.textContent = `配时编辑：${activeTlsId}`;
    title.title = activeTlsId;
    rows.innerHTML = '';
    arr.forEach((p, idx) => {
      const isYellow = /y/i.test(p.state);
      const div = document.createElement('div');
      div.className = 'phase-row';
      div.innerHTML = `
        <span class="ph-idx">${idx}${isYellow ? '黄' : ''}</span>
        <span class="phase-colors" title="${esc(p.state)}">${colorStateHtml(p.state)}</span>
        <input type="number" class="ph-dur" value="${p.duration}" min="1" step="1" title="相位持续秒数" />
        <button class="btn btn-xs ph-step-btn" data-step="-5">-5</button>
        <button class="btn btn-xs ph-step-btn" data-step="5">+5</button>`;
      div.querySelector('.ph-dur').addEventListener('input', (e) => {
        p.duration = Math.max(1, parseFloat(e.target.value || '1'));
      });
      div.querySelectorAll('.ph-step-btn').forEach((b) => {
        b.addEventListener('click', () => {
          p.duration = Math.max(1, Number(p.duration) + Number(b.dataset.step));
          renderEditor();
        });
      });
      rows.appendChild(div);
    });
  }

  function targetIds() {
    const out = [];
    if (activeTlsId) out.push(activeTlsId);
    if (document.getElementById('tlsApplyBatch').checked) {
      checkedIds.forEach((id) => { if (id !== activeTlsId && idsExists(id)) out.push(id); });
    }
    return out;
  }

  function idsExists(id) { return tlsData.some((t) => t.id === id); }

  function applyPreset(kind) {
    if (!activeTlsId) return toast('请先选择一个红绿灯', 'error');
    const ids = targetIds();
    ids.forEach((id) => {
      const arr = ensureDraft(id).map((p) => ({ ...p }));
      if (kind === 'orig') {
        drafts[id] = (origPhases[id] || []).map((p) => ({ ...p }));
      } else if (kind === 'g15' || kind === 'g07') {
        const f = kind === 'g15' ? 1.5 : 0.7;
        drafts[id] = arr.map((p) => {
          const yellow = /y/i.test(p.state);
          return { state: p.state, duration: Math.max(1, Math.round(yellow ? p.duration : p.duration * f)) };
        });
      } else if (kind === 'equal90') {
        const greenCount = Math.max(1, arr.filter((p) => !/y/i.test(p.state)).length);
        const yellowSum = arr.reduce((s, p) => s + (/y/i.test(p.state) ? p.duration : 0), 0);
        const budget = Math.max(10, 90 - yellowSum);
        drafts[id] = arr.map((p) => ({ state: p.state, duration: /y/i.test(p.state) ? Math.max(2, Math.round(p.duration)) : Math.round(budget / greenCount) }));
      }
    });
    renderEditor();
    toast('已修改编辑器中的配时草案，点击下方「立即热更新」或「保存默认」生效');
  }

  async function applyLive() {
    const ids = targetIds();
    if (!ids.length) return toast('请先选择要调整的红绿灯', 'error');
    const feedback = document.getElementById('tlsFeedback');
    feedback.textContent = '正在通过仿真 MCP 热更新相位…';
    let okCnt = 0, failMsg = '';
    for (const id of ids) {
      const arr = ensureDraft(id);
      try {
        const r = await api('/api/sim/tls/update', { method: 'POST', body: { tls_id: id, phases: arr } });
        if (r.ok) okCnt++;
        else failMsg = r.error || '失败';
      } catch (e) { failMsg = e.message; }
    }
    const msg = okCnt ? `已成功热更新 ${okCnt}/${ids.length} 处红绿灯，画布与真实 SUMO 同步生效！` : ('热更新失败：' + (failMsg || '请先启动仿真（暂停时也可热改）'));
    feedback.textContent = msg + (okCnt ? '（如需下次启动也保持，请点击下方「保存为默认配时」）' : '');
    toast(msg, okCnt ? 'success' : 'error', 5000);
  }

  async function saveDefault() {
    const ids = targetIds();
    if (!ids.length) return toast('请先选择红绿灯', 'error');
    const overrides = {};
    ids.forEach((id) => { overrides[id] = ensureDraft(id); });
    const feedback = document.getElementById('tlsFeedback');
    feedback.textContent = '正在保存配时文件…';
    try {
      const r = await api('/api/map/save-tls-program', { method: 'POST', body: { net_path: netPath || undefined, overrides } });
      if (r.ok) {
        feedback.textContent = `已保存默认配时文件（${ids.length} 处红绿灯）。下次点击「生成车流并启动」会自动加载！`;
        toast('默认红绿灯配时已保存，下次启动自动生效', 'success');
      } else {
        feedback.textContent = '保存失败：' + r.error;
      }
    } catch (e) {
      feedback.textContent = '保存异常：' + e.message;
    }
  }

  async function manualState(kind) {
    if (!activeTlsId) return toast('请先选择一个红绿灯', 'error');
    let st = '__auto__';
    if (kind === 'red') {
      const arr = ensureDraft(activeTlsId);
      const len = arr.length ? arr[0].state.length : 4;
      st = 'R'.repeat(len);
    }
    try {
      const r = await api('/api/sim/tls/manual', { method: 'POST', body: { tls_id: activeTlsId, state: st } });
      if (r.ok) toast(kind === 'red' ? '已将该路口切为手动全红（点「恢复自动信号」还原）' : '已恢复自动信号运行', 'success');
      else toast('操作失败：' + (r.error || ''), 'error', 4000);
    } catch (e) { toast('操作异常：' + e.message, 'error'); }
  }

  async function syncFromRuntime() {
    try {
      const r = await api('/api/sim/tls');
      if (!r.ok) return toast(r.error || '当前无运行中的仿真可读取', 'error');
      (r.lights || []).forEach((l) => {
        if (l.id && l.phases) {
          drafts[l.id] = l.phases.map((p) => ({ duration: p.duration, state: p.state }));
        }
      });
      renderEditor();
      toast(`已读取运行中的 ${r.lights.length} 处红绿灯实时配时`, 'success');
    } catch (e) { toast('读取异常：' + e.message, 'error'); }
  }

  async function handleAddAtPoint(lon, lat, x, y) {
    const curNet = netPath || (App.state && App.state.last_net_path);
    if (!curNet) return toast('请先导入路网', 'error');
    try {
      const body = { net_path: curNet, for_tls: true };
      if (x != null) { body.x = x; body.y = y; } else { body.lon = lon; body.lat = lat; }
      const pick = await api('/api/map/pick-point', { method: 'POST', body });
      if (!pick.ok || !pick.nearest_junction) return toast('未找到附近路口节点', 'error');
      const j = pick.nearest_junction;
      if (j.dist_m > 150) { toast(`这里离最近的路口还有 ${Math.round(j.dist_m)}m，请点击道路交叉口附近添加红绿灯`, 'error', 4500); return; }
      if (tlsData.some((t) => t.id === j.id || t.id === j.id)) {
        // 若路口已是红绿灯则直接提示
        const existing = tlsData.find((t) => t.id === j.id);
        if (existing) {
          toast('该路口已经有红绿灯，已为你选中它进行配时', '', 4000);
          App.setMapMode('');
          selectTls(existing.id);
          return;
        }
      }
      const oldIdsBefore = new Set(tlsData.map((t) => t.id));
      toast(`正在路口 ${j.id} 添加红绿灯…`);
      const r = await api('/api/map/update-tls-location', { method: 'POST', body: { net_path: curNet, add_junctions: [j.id] } });
      if (r.ok) {
        if (window.App && App.onNetworkChanged) {
          await App.onNetworkChanged(r.net_path, { fromTlsUpdate: true, skipMapAlign: true, keepView: true });
        }
        // 找到新增的红绿灯并高亮选中、居中画布展示；自动退出加灯点选避免误操作
        const newLight = tlsData.find((t) => !oldIdsBefore.has(t.id)) || tlsData.find((t) => t.id === j.id);
        App.setMapMode('');
        if (newLight) {
          selectTls(newLight.id, true);
          if (window.SimPanel && SimPanel.flashTls) SimPanel.flashTls(newLight.id);
        }
        toast(`已添加红绿灯并为你高亮标出位置（共 ${tlsData.length} 处）`, 'success', 4000);
      } else {
        // 加灯未生效：保持加灯模式，让用户换个路口再点，不关闭、不刷新旧网
        toast('添加未成功：' + (r.error || '该路口不适合设灯'), 'error', 6000);
      }
    } catch (e) {
      toast('添加异常：' + e.message, 'error');
    }
  }

  async function removeActiveTls() {
    if (!activeTlsId) return toast('请先选择要移除的红绿灯', 'error');
    const curNet = netPath || (App.state && App.state.last_net_path);
    try {
      toast(`正在移除红绿灯 ${activeTlsId}…`);
      const r = await api('/api/map/update-tls-location', { method: 'POST', body: { net_path: curNet, remove_tls_ids: [activeTlsId] } });
      if (r.ok) {
        toast('已移除该红绿灯并生成更新后的路网', 'success');
        delete drafts[activeTlsId];
        checkedIds.delete(activeTlsId);
        activeTlsId = '';
        if (window.App && App.onNetworkChanged) await App.onNetworkChanged(r.net_path, { fromTlsUpdate: true, skipMapAlign: true, keepView: true });
      } else {
        toast('移除失败：' + (r.error || ''), 'error');
      }
    } catch (e) { toast('移除异常：' + e.message, 'error'); }
  }

  function focusTls(id) {
    const t = tlsData.find((x) => x.id === id);
    if (!t) return;
    activeTlsId = id;
    ensureDraft(id);
    renderList();
    renderEditor();
    const row = document.querySelector(`#tlsList .tls-row[data-tlsid="${id}"]`);
    if (row) {
      row.scrollIntoView({ block: 'nearest' });
      row.classList.add('focus-flash');
      setTimeout(() => row.classList.remove('focus-flash'), 1800);
    }
  }
  return { init, refreshFromAnalysis, renderEditor, focusTls, getActiveTlsId: () => activeTlsId };
})();
