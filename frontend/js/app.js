// 应用入口与跨模块总装
App.onNetworkChanged = async function (netPath, info = {}) {
  if (!netPath) return;
  App.state.last_net_path = netPath;
  if (info.history) RoadEditPanel.setHistory(info.history);
  if (info.fromImport || info.freshChain) {
    // 全新截图导入/新上传：清空上一张路网的 OD、路段选择、红绿灯草稿与实时仿真画面/KPI
    if (window.OriginPanel && OriginPanel.resetForNewNetwork) OriginPanel.resetForNewNetwork();
    if (window.RoadEditPanel && RoadEditPanel.resetForNewNetwork) RoadEditPanel.resetForNewNetwork();
    if (window.SimPanel && SimPanel.resetForNewNetwork) SimPanel.resetForNewNetwork();
    const pgNote = document.getElementById('planGenNote'); if (pgNote) pgNote.textContent = '';
    const tf = document.getElementById('tlsFeedback'); if (tf) tf.textContent = '';
  }
  if (info.chain_id !== undefined) RoadEditPanel.setChainId(info.chain_id);
  else if (info.freshChain) RoadEditPanel.setChainId('');

  let simBusyOther = false;
  try {
    const st = await api('/api/sim/status');
    simBusyOther = st && (st.state === 'running' || st.state === 'paused') && st.net_path && st.net_path !== netPath;
  } catch (e) { /* ignore */ }

  if ((!simBusyOther || info.fromImport) && window.SimPanel) {
    // keepView=true（手动删路/撤销/重做/加灯等编辑）时保持当前缩放与中心视野不动；全新导入时才重新适应视野
    await SimPanel.loadNetwork(netPath, !info.keepView ? false : true);
  } else if (simBusyOther) {
    document.getElementById('simNetLabel').textContent = shortPath(netPath) + '（待启动）';
  }

  if (info.deferAnalysis && window.OriginPanel) {
    OriginPanel.refreshAnalysis(netPath).then((a) => {
      if (a && a.geo && a.geo.orig_boundary && !info.skipMapAlign) MapPanel.alignMapToBBox(a.geo.orig_boundary);
    }).catch(() => {});
  }
  const ana = (info.deferAnalysis || !window.OriginPanel) ? null : await OriginPanel.refreshAnalysis(netPath);
  if (!info.deferAnalysis && !info.skipMapAlign && ana && ana.geo && ana.geo.orig_boundary) MapPanel.alignMapToBBox(ana.geo.orig_boundary);
  if (window.MapPanel) {
    await MapPanel.refreshMapState();
    MapPanel.refreshHistory();
    if (info.repair_summary) MapPanel.renderOsmReport(info);
  }
  if (!info.skipHistoryRefresh) { if (info.fromImport) RoadEditPanel.refreshHistory(netPath); else await RoadEditPanel.refreshHistory(netPath); }
  if (window.Pipeline) Pipeline.onNetworkChanged(netPath, info);
};

document.addEventListener('DOMContentLoaded', async () => {
  document.querySelectorAll('[data-close]').forEach((btn) => btn.addEventListener('click', () => closeModal(btn.dataset.close)));
  document.querySelectorAll('.modal-backdrop').forEach((bg) => bg.addEventListener('click', (e) => { if (e.target === bg) bg.classList.add('hidden'); }));
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      App.setMapMode('');
      const gr = document.getElementById('geocodeResults');
      if (gr) gr.classList.add('hidden');
      document.querySelectorAll('.modal-backdrop:not(.hidden)').forEach((el) => el.classList.add('hidden'));
    }
  });

  document.getElementById('btnResults').addEventListener('click', () => ResultsPanel.open());
  document.getElementById('btnSettings').addEventListener('click', () => SettingsPanel.open());
  document.getElementById('mcpBadge').addEventListener('click', () => SettingsPanel.open('mcp'));

  SettingsPanel.init();
  ResultsPanel.init();
  MapPanel.init();
  OriginPanel.init();
  TlsPanel.init();
  RoadEditPanel.init();
  SimPanel.init();
  ChatPanel.init();
  Pipeline.init();

  try { await SettingsPanel.loadConfig(); } catch (e) { toast('读取初始配置失败：' + e.message, 'error'); }

  // 每次打开页面固定从第 1 步「截图获取路网」开始（上次的路网保留在历史路网列表中，需要时点上方步骤 2 即可继续使用）
  try {
    const st = await api('/api/map/state');
    App.state = st.state || App.state;
    // 后台静默预加载上次路网与候选分析（不改变页面所在步骤与视图）
    if (st.state && st.state.last_net_path) {
      await SimPanel.loadNetwork(st.state.last_net_path, false);
      await OriginPanel.refreshAnalysis(st.state.last_net_path);
      await RoadEditPanel.refreshHistory(st.state.last_net_path);
    }
  } catch (e) { /* ignore */ }
  Pipeline.goto(1);
  App.switchCenterView('map');

  async function refreshTopMcp() {
    try {
      const st = await api('/api/mcp/status');
      const servers = st.servers || {};
      const keys = Object.keys(servers);
      const on = keys.filter((k) => servers[k].connected).length;
      document.getElementById('mcpDot').className = 'dot ' + (on === keys.length && keys.length > 0 ? 'dot-green' : (on > 0 ? 'dot-yellow' : 'dot-red'));
      document.getElementById('mcpBadgeText').textContent = `MCP ${on}/${keys.length} 在线`;
    } catch (e) { /* ignore */ }
  }
  refreshTopMcp();
  setInterval(refreshTopMcp, 8000);
});
