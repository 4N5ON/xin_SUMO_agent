// 第 2 步：手动路网编辑与版本历史（点选路段、删除、改限速、自动版本存档、撤销/重做/回退任意版本）
window.RoadEditPanel = (function () {
  const selectedEdges = new Set();
  let chainId = '';
  let history = null;
  let busy = false;
  let createP1 = null, createP2 = null;

  function currentNet() {
    return (window.SimPanel && SimPanel.getNetPath()) || (App.state && App.state.last_net_path) || '';
  }

  function syncPickBtn() {
    const btn = document.getElementById('btnEditPickToggle');
    if (!btn) return;
    const on = App.mapMode === 'edit_edge';
    btn.classList.toggle('active', on);
    btn.classList.toggle('btn-primary', on);
    btn.classList.remove('btn-primary-outline');
    btn.textContent = on ? '关闭路段点选（点选中）' : '开启路段点选';
  }

  function init() {
    document.getElementById('btnEditPickToggle').addEventListener('click', () => {
      App.setMapMode(App.mapMode === 'edit_edge' ? '' : 'edit_edge');
    });
    document.getElementById('btnToggleCreateRoad').addEventListener('click', () => {
      if (App.mapMode === 'create_road') {
        App.setMapMode('');
      } else {
        createP1 = null; createP2 = null;
        App.setMapMode('create_road');
      }
    });
    document.getElementById('btnCancelCreateRoad').addEventListener('click', () => {
      createP1 = null; createP2 = null;
      App.setMapMode('');
    });
    document.getElementById('btnConfirmCreateRoad').addEventListener('click', confirmCreateRoad);
    window.addEventListener('mapmodechange', () => {
      if (App.mapMode !== 'create_road') { createP1 = null; createP2 = null; }
      syncCreateUi();
      syncPickBtn();
    });
    syncCreateUi();
    syncPickBtn();
    document.getElementById('btnEditClearSel').addEventListener('click', () => {
      selectedEdges.clear();
      updateSelUi();
    });
    document.getElementById('btnDelSelectedEdges').addEventListener('click', () => {
      if (!selectedEdges.size) return toast('请先在路网画布上点击选中要删除的路段（可多选）', 'error');
      doManualEdit({ delete_edges: Array.from(selectedEdges), label: `手动删除${selectedEdges.size}段` }, '已删除选中路段');
    });
    document.getElementById('btnSpeedSelected').addEventListener('click', () => {
      if (!selectedEdges.size) return toast('请先在画布上点选要改限速的路段（全图改限速可在智能体对话中提出）', 'error');
      const sp = parseFloat(document.getElementById('editSpeedVal').value || '30');
      doManualEdit({ speed_kmh: sp, speed_target_edges: Array.from(selectedEdges), label: `选中${selectedEdges.size}段限速${sp}` }, `已将 ${selectedEdges.size} 条选中路段限速设为 ${sp} km/h`);
    });

    document.getElementById('btnUndoEdit').addEventListener('click', () => changeVersion('undo'));
    document.getElementById('btnRedoEdit').addEventListener('click', () => changeVersion('redo'));
    document.getElementById('versionSelect').addEventListener('change', (e) => {
      const v = parseInt(e.target.value || '0', 10);
      if (v && history && v !== history.current_version) changeVersion('jump', v);
    });

    // 画布点击选路段（仅在 edit_edge 模式下）
    window.addEventListener('appcanvasclick', (e) => {
      if (App.mapMode === 'edit_edge') {
        handleEdgeClick(e.detail.x, e.detail.y);
      } else if (App.mapMode === 'create_road') {
        handleCreatePointClick(e.detail.x, e.detail.y);
      }
    });

    renderHistoryUi();
  }

  function setChainId(cid) { chainId = cid || ''; }
  function getChainId() { return chainId; }
  function getSelectedEdges() { return selectedEdges; }

  function setHistory(h) {
    if (!h) return;
    history = h;
    if (h.chain_id) chainId = h.chain_id;
    renderHistoryUi();
  }

  function renderHistoryUi() {
    const uBtn = document.getElementById('btnUndoEdit');
    const rBtn = document.getElementById('btnRedoEdit');
    const sel = document.getElementById('versionSelect');
    if (!history || !history.versions || !history.versions.length) {
      uBtn.disabled = true; rBtn.disabled = true;
      sel.innerHTML = '<option value="">暂无路网版本</option>';
      return;
    }
    uBtn.disabled = !history.can_undo || busy;
    rBtn.disabled = !history.can_redo || busy;
    const items = [...history.versions].reverse();
    sel.innerHTML = items.map((v) =>
      `<option value="${v.version}" ${v.version === history.current_version ? 'selected' : ''}>v${v.version} · ${esc(v.label)}（${esc(v.ts || '')}）</option>`
    ).join('');
  }

  async function refreshHistory(netPath) {
    const np = netPath || currentNet();
    if (!np) return;
    try {
      const r = await api(`/api/map/edit-history?net_path=${encodeURIComponent(np)}&chain_id=${encodeURIComponent(chainId || '')}`);
      if (r.ok && r.history) setHistory(r.history);
    } catch (e) { /* ignore transient */ }
  }

  async function changeVersion(action, version) {
    if (busy) return;
    if (!chainId) return toast('当前无版本历史链，请先完成一次编辑或重新导入', 'error');
    busy = true;
    renderHistoryUi();
    try {
      const body = { chain_id: chainId, action };
      if (version) body.version = version;
      const r = await api('/api/map/version-change', { method: 'POST', body });
      if (!r.ok) {
        toast(r.error || '版本切换失败', 'error');
        return;
      }
      selectedEdges.clear();
      updateSelUi();
      setHistory(r.history);
      await App.onNetworkChanged(r.net_path, { skipMapAlign: true, skipHistoryRefresh: true, keepView: true });
      toast(`已切换到 v${r.history.current_version}（${r.label || action}）`, 'success');
    } catch (e) {
      toast('版本切换异常：' + e.message, 'error');
    } finally {
      busy = false;
      renderHistoryUi();
    }
  }

  async function doManualEdit(extra, msg) {
    const np = currentNet();
    if (!np) return toast('当前没有已导入的路网', 'error');
    if (busy) return;
    busy = true;
    renderHistoryUi();
    try {
      const body = { net_path: np, chain_id: chainId, ...extra };
      const r = await api('/api/map/manual-edit', { method: 'POST', body });
      if (!r.ok) {
        toast(r.error || '编辑失败', 'error', 5000);
        return;
      }
      selectedEdges.clear();
      updateSelUi();
      if (r.history) setHistory(r.history);
      await App.onNetworkChanged(r.net_path, { skipMapAlign: true, skipHistoryRefresh: true, keepView: true });
      toast(`${msg}（已保存为 v${r.history ? r.history.current_version : '?'}，可点撤销回退）`, 'success', 4200);
    } catch (e) {
      toast('编辑请求异常：' + e.message, 'error');
    } finally {
      busy = false;
      renderHistoryUi();
    }
  }

  function pointSegDist(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1, dy = y2 - y1;
    const l2 = dx * dx + dy * dy;
    if (l2 === 0) return Math.hypot(px - x1, py - y1);
    const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / l2));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  function handleEdgeClick(wx, wy) {
    const geo = window.SimPanel && SimPanel.getGeometry ? SimPanel.getGeometry() : null;
    const edges = (geo && geo.edges) || [];
    if (!edges.length) return;
    const scale = (window.SimPanel && SimPanel.getScale()) || 1;
    const tol = Math.max(4, 12 / Math.max(0.05, scale));

    let bestId = null, bestD = 1e18, bestEdge = null;
    for (const e of edges) {
      const pts = e.pts || [];
      for (let i = 0; i < pts.length - 1; i++) {
        const d = pointSegDist(wx, wy, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]);
        if (d < bestD) { bestD = d; bestId = e.id; bestEdge = e; }
      }
    }
    if (bestId && bestD <= tol) {
      if (selectedEdges.has(bestId)) selectedEdges.delete(bestId);
      else selectedEdges.add(bestId);
      updateSelUi(bestEdge);
    } else {
      // 点击空白不强行清空已选，只提示缩放精确点击
      if (!selectedEdges.size) updateSelUi();
    }
  }

  function updateSelUi(lastEdge) {
    document.getElementById('editSelCount').textContent = selectedEdges.size;
    const info = document.getElementById('editSelInfo');
    if (!info) return;
    if (!selectedEdges.size) {
      info.textContent = '';
      info.style.display = 'none';
      return;
    }
    info.style.display = 'block';
    const ids = Array.from(selectedEdges);
    info.innerHTML = `已选：<span class="mono">${esc(ids.slice(0, 5).join(', '))}${ids.length > 5 ? ` 等 ${ids.length} 条` : ''}</span>` +
      (lastEdge ? `<br><span class="tiny">最近点选：${esc(lastEdge.type || '路段')} · 原限速 ${lastEdge.speed_kmh} km/h · ${lastEdge.lanes} 车道</span>` : '');
  }

  function handleCreatePointClick(wx, wy) {
    const pt = { x: Number(wx.toFixed(2)), y: Number(wy.toFixed(2)) };
    if (!createP1) createP1 = pt;
    else if (!createP2) createP2 = pt;
    else createP2 = pt; // 已选两点后再次点击移动终点微调
    syncCreateUi();
  }

  function syncCreateUi() {
    const btn = document.getElementById('btnToggleCreateRoad');
    const panel = document.getElementById('createRoadPanel');
    if (!btn || !panel) return;
    const on = App.mapMode === 'create_road';
    btn.classList.toggle('active', on);
    btn.textContent = on ? '退出画线创建（当前画线中）' : '画线创建新路段';
    panel.classList.toggle('hidden', !on);
    if (!on) return;

    const st = document.getElementById('createRoadStatus');
    const cbtn = document.getElementById('btnConfirmCreateRoad');
    if (!createP1) {
      st.textContent = '① 在路网上点击起点（靠近路口会自动吸附到路口）';
      cbtn.disabled = true;
      cbtn.textContent = '确认创建';
    } else if (!createP2) {
      st.textContent = '② 起点已选，请点击终点位置（继续点击可调整终点）';
      cbtn.disabled = true;
      cbtn.textContent = '确认创建';
    } else {
      const len = Math.hypot(createP2.x - createP1.x, createP2.y - createP1.y);
      st.textContent = `已选起终点（直线约 ${len.toFixed(0)}m），可继续点终点微调，满意后点确认。`;
      cbtn.disabled = len < 15;
      cbtn.textContent = `确认创建（约 ${len.toFixed(0)}m）`;
    }
  }

  async function confirmCreateRoad() {
    if (!createP1 || !createP2 || busy) return;
    const np = currentNet();
    busy = true;
    renderHistoryUi();
    try {
      const r = await api('/api/map/create-road', {
        method: 'POST',
        body: {
          net_path: np,
          x1: createP1.x, y1: createP1.y, x2: createP2.x, y2: createP2.y,
          num_lanes: parseInt(document.getElementById('newRoadLanes').value || '1', 10),
          speed_kmh: parseFloat(document.getElementById('newRoadSpeed').value || '30'),
          chain_id: chainId,
        },
      });
      if (!r.ok) {
        toast(r.error || '创建路段失败', 'error', 4500);
        return;
      }
      selectedEdges.clear();
      selectedEdges.add(r.edge_id);
      updateSelUi();
      createP1 = null; createP2 = null;
      App.setMapMode('');
      setHistory(r.history);
      await App.onNetworkChanged(r.net_path, { keepView: true, skipMapAlign: true, skipHistoryRefresh: true });
      toast(`已创建新路段 ${r.edge_id}（${r.length_m}m，可点「撤销」回退）`, 'success', 4500);
    } catch (e) {
      toast('创建路段异常：' + e.message, 'error');
    } finally {
      busy = false;
      renderHistoryUi();
    }
  }

  function getCreatePreview() {
    return { p1: createP1, p2: createP2, active: App.mapMode === 'create_road' };
  }

  function historyLabel() {
    if (!history || !history.versions || !history.versions.length) return '';
    const v = history.versions[history.cursor];
    return v ? `v${v.version} ${v.label}` : '';
  }
  function resetForNewNetwork() {
    selectedEdges.clear();
    createP1 = null; createP2 = null;
    updateSelUi();
    syncCreateUi();
  }

  return { init, getChainId, setChainId, getSelectedEdges, refreshHistory, setHistory, historyLabel, refreshUi: updateSelUi, getCreatePreview, resetForNewNetwork };
})();
