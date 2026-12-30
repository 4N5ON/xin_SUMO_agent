// 地图选区面板：仅负责干净底图、地名定位、矩形框选、地图截图与 OSM 导入。
// 约定：本模块绝不在 Leaflet 底图上绘制候选起点/终点/红绿灯打点（所有打点都在生成路网画布 simCanvas 上）。
window.MapPanel = (function () {
  let map = null;
  let tileLayer = null;
  let boxRect = null;
  let drawing = false;
  let selecting = false;
  let startLatLng = null;
  let selectedBBox = null;

  const TILES = {
    osmde: { url: 'https://tile.openstreetmap.de/{z}/{x}/{y}.png', opts: { maxZoom: 19, attribution: '&copy; OpenStreetMap contributors (DE mirror)', crossOrigin: 'anonymous' } },
    osmfr: { url: 'https://a.tile.openstreetmap.fr/hot/{z}/{x}/{y}.png', opts: { maxZoom: 19, attribution: '&copy; OpenStreetMap contributors (FR mirror)', crossOrigin: 'anonymous' } },
    arcgis_img: { url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', opts: { maxZoom: 18, attribution: '&copy; Esri World Imagery', crossOrigin: 'anonymous' } },
    arcgis: { url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}', opts: { maxZoom: 19, attribution: '&copy; Esri & OpenStreetMap contributors', crossOrigin: 'anonymous' } },
    gaode: { url: 'https://webrd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}', opts: { maxZoom: 18, subdomains: '1234', attribution: '&copy; 高德地图（GCJ-02 有偏移，仅参考）', crossOrigin: 'anonymous' } },
  };

  function init() {
    map = L.map('osmMap', { center: [39.9087, 116.3975], zoom: 15, zoomControl: true });
    setBasemap('osmde');
    setBoxByCenterAndSize(0.008);
    window.addEventListener('resize', () => { if (map) map.invalidateSize(); });
    map.on('mousedown', hideGeoResults);
    document.addEventListener('click', (e) => {
      const box = document.getElementById('geocodeResults');
      if (!box || box.classList.contains('hidden')) return;
      if (box.contains(e.target) || e.target.id === 'geocodeInput' || e.target.id === 'btnGeocode') return;
      box.classList.add('hidden');
    });

    document.getElementById('basemapSelect').addEventListener('change', (e) => {
      if (e.target.value === 'gaode') toast('提示：高德瓦片为 GCJ-02 有偏移坐标，仅浏览参考；截图导入 SUMO 建议用 OSM 标准底图。', '', 4500);
      setBasemap(e.target.value);
    });
    document.getElementById('citySelect').addEventListener('change', (e) => {
      if (!e.target.value) return;
      const [lat, lon] = e.target.value.split(',').map(Number);
      map.setView([lat, lon], 15);
      setBoxByCenterAndSize(0.008);
      e.target.value = '';
    });
    document.getElementById('btnGeocode').addEventListener('click', geocode);
    document.getElementById('geocodeInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') geocode(); });

    document.getElementById('btnSelectBox').addEventListener('click', toggleSelectMode);
    document.getElementById('btnCurViewBox').addEventListener('click', () => {
      const b = map.getBounds();
      setBBox([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]);
    });
    document.querySelectorAll('[data-boxsize]').forEach((btn) => btn.addEventListener('click', () => setBoxByCenterAndSize(parseFloat(btn.dataset.boxsize))));

    map.on('mousedown', (e) => {
      if (!selecting) return;
      if (e.originalEvent && e.originalEvent.preventDefault) e.originalEvent.preventDefault();
      if (window.getSelection) { try { window.getSelection().removeAllRanges(); } catch (err) {} }
      drawing = true;
      document.body.classList.add('box-selecting');
      startLatLng = e.latlng;
      map.dragging.disable();
      L.DomEvent.stopPropagation(e);
    });
    map.on('mousemove', (e) => { if (drawing && startLatLng) drawRect(L.latLngBounds(startLatLng, e.latlng)); });
    map.on('mouseup', (e) => {
      if (!drawing) return;
      drawing = false;
      map.dragging.enable();
      document.body.classList.remove('box-selecting');
      if (window.getSelection) { try { window.getSelection().removeAllRanges(); } catch (err) {} }
      const b = L.latLngBounds(startLatLng, e.latlng);
      startLatLng = null;
      if (b.getNorth() - b.getSouth() < 0.0005 || b.getEast() - b.getWest() < 0.0005) setBoxByCenterAndSize(0.006);
      else setBBox([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]);
      if (selecting) toggleSelectMode();
    });

    document.getElementById('btnShotImport').addEventListener('click', importSelected);
    document.getElementById('btnOnlyShot').addEventListener('click', async () => {
      try { const shot = await screenshotToServer(); toast('截图已保存：' + shortPath(shot.screenshot_path), 'success'); }
      catch (err) { toast('截图失败：' + err.message, 'error'); }
    });
    document.getElementById('uploadOsmInput').addEventListener('change', handleUploadOsm);
    document.getElementById('btnFixOsm').addEventListener('click', () => fixCurrentOsm(false));
    document.getElementById('btnAiFixOsm').addEventListener('click', () => fixCurrentOsm(true));

    refreshMapState();
    refreshHistory();
  }

  function setBasemap(key) {
    const t = TILES[key] || TILES.osmde;
    if (tileLayer) map.removeLayer(tileLayer);
    tileLayer = L.tileLayer(t.url, t.opts).addTo(map);
  }
  function toggleSelectMode() {
    selecting = !selecting;
    document.body.classList.toggle('box-selecting', selecting || drawing);
    if (!selecting && window.getSelection) { try { window.getSelection().removeAllRanges(); } catch (e) {} }
    const btn = document.getElementById('btnSelectBox');
    btn.classList.toggle('btn-primary', selecting);
    btn.textContent = selecting ? '在地图上拖拽框选…' : '框选区域';
    document.getElementById('osmMap').style.cursor = selecting ? 'crosshair' : '';
  }
  function stopBoxSelect() {
    if (selecting) toggleSelectMode();
    document.body.classList.remove('box-selecting');
    if (window.getSelection) { try { window.getSelection().removeAllRanges(); } catch (e) {} }
  }

  function setBoxByCenterAndSize(dLon) {
    const c = map.getCenter();
    setBBox([c.lng - dLon / 2, c.lat - (dLon * 0.78) / 2, c.lng + dLon / 2, c.lat + (dLon * 0.78) / 2]);
  }
  function drawRect(bounds) {
    if (!boxRect) boxRect = L.rectangle(bounds, { color: '#4a90d9', weight: 2.5, dashArray: '6 4', fillColor: '#4a90d9', fillOpacity: 0.08 }).addTo(map);
    else boxRect.setBounds(bounds);
  }
  function setBBox(bbox) {
    selectedBBox = bbox.map((v) => Number(v.toFixed(6)));
    drawRect([[bbox[1], bbox[0]], [bbox[3], bbox[2]]]);
    const wKm = ((bbox[2] - bbox[0]) * 111.32 * Math.cos((bbox[1] * Math.PI) / 180)).toFixed(2);
    const hKm = ((bbox[3] - bbox[1]) * 110.94).toFixed(2);
    document.getElementById('bboxInfo').textContent = `经度 ${selectedBBox[0].toFixed(4)} ~ ${selectedBBox[2].toFixed(4)} · 纬度 ${selectedBBox[1].toFixed(4)} ~ ${selectedBBox[3].toFixed(4)} · 约 ${wKm} × ${hKm} km`;
  }

  function alignMapToBBox(bbox) {
    if (!bbox || bbox.length !== 4 || !map) return;
    const [w, s, e, n] = bbox.map(Number);
    if (Math.abs(w) > 180 || Math.abs(e) > 180 || Math.abs(s) > 90 || Math.abs(n) > 90 || e <= w || n <= s) return;
    map.fitBounds([[s - (n - s) * 0.08, w - (e - w) * 0.08], [n + (n - s) * 0.08, e + (e - w) * 0.08]], { animate: false });
    setBBox([w, s, e, n]);
  }

  function previewArea(bbox, label) {
    if (!map || !bbox || bbox.length !== 4) return;
    App.setMapMode('');
    hideGeoResults();
    alignMapToBBox(bbox);
    const gi = document.getElementById('geocodeInput');
    if (gi && label) gi.value = String(label).split('（')[0];
    setProgress(`已定位「${label || '目标区域'}」的参考范围（见蓝色虚线框），确认无误可直接点「截图并导入 SUMO」，也可拖拽重选范围`, 'success');
  }

  function hideGeoResults() { const b = document.getElementById('geocodeResults'); if (b) b.classList.add('hidden'); }

  function flyToLatLon(lat, lon, label) {
    map.setView([lat, lon], 15);
    setBoxByCenterAndSize(0.008);
    hideGeoResults();
    setProgress('已定位到：' + label, 'success');
  }

  async function geocode() {
    const q = document.getElementById('geocodeInput').value.trim();
    if (!q) return;
    const c = map.getCenter();
    setProgress('正在解析地名：' + q + '…', '');
    try {
      const r = await api('/api/map/geocode', { method: 'POST', body: { query: q, lat: c.lat, lon: c.lng } });
      if (r.ok && r.results && r.results.length) {
        flyToLatLon(r.results[0].lat, r.results[0].lon, r.results[0].name);
        const box = document.getElementById('geocodeResults');
        if (r.results.length > 1) {
          box.innerHTML = '<div class="geo-res-head"><span>匹配到多个地点（点击切换）</span><button class="btn btn-xs btn-ghost" id="btnCloseGeoRes" type="button">关闭 ✕</button></div>' +
            r.results.map((it, idx) => `<div class="geo-opt" data-idx="${idx}">• ${esc(it.name)}</div>`).join('');
          box.classList.remove('hidden');
          document.getElementById('btnCloseGeoRes').addEventListener('click', (ev) => { ev.stopPropagation(); hideGeoResults(); });
          box.querySelectorAll('.geo-opt').forEach((el) => el.addEventListener('click', (ev) => { ev.stopPropagation(); const it = r.results[Number(el.dataset.idx)]; flyToLatLon(it.lat, it.lon, it.name); }));
        } else box.classList.add('hidden');
      } else {
        hideGeoResults();
        setProgress(r.error || '未找到该地名', 'error');
      }
    } catch (e) { setProgress('定位失败：' + e.message, 'error'); }
  }

  function composeScreenshot() {
    return new Promise((resolve, reject) => {
      if (!selectedBBox) return reject(new Error('请先框选区域'));
      const sw = map.latLngToContainerPoint([selectedBBox[1], selectedBBox[0]]);
      const ne = map.latLngToContainerPoint([selectedBBox[3], selectedBBox[2]]);
      const x0 = Math.min(sw.x, ne.x), y0 = Math.min(sw.y, ne.y), x1 = Math.max(sw.x, ne.x), y1 = Math.max(sw.y, ne.y);
      const w = Math.max(64, Math.round(x1 - x0)), h = Math.max(64, Math.round(y1 - y0));
      const canvas = document.createElement('canvas');
      canvas.width = w; canvas.height = h;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#e2e8f0'; ctx.fillRect(0, 0, w, h);
      const mapRect = map.getContainer().getBoundingClientRect();
      let drawn = 0;
      document.querySelectorAll('#osmMap .leaflet-tile').forEach((img) => {
        if (!img.complete || !img.naturalWidth) return;
        const r = img.getBoundingClientRect();
        const tx = r.left - mapRect.left, ty = r.top - mapRect.top;
        const ix0 = Math.max(tx, x0), iy0 = Math.max(ty, y0), ix1 = Math.min(tx + r.width, x1), iy1 = Math.min(ty + r.height, y1);
        if (ix1 <= ix0 || iy1 <= iy0) return;
        try {
          ctx.drawImage(img, (ix0 - tx) / r.width * img.naturalWidth, (iy0 - ty) / r.height * img.naturalHeight, (ix1 - ix0) / r.width * img.naturalWidth, (iy1 - iy0) / r.height * img.naturalHeight, ix0 - x0, iy0 - y0, ix1 - ix0, iy1 - iy0);
          drawn++;
        } catch (e) { /* ignore */ }
      });
      ctx.strokeStyle = '#4a90d9'; ctx.lineWidth = 2; ctx.strokeRect(1, 1, w - 2, h - 2);
      ctx.fillStyle = 'rgba(255,255,255,0.85)'; ctx.fillRect(w - 175, h - 20, 174, 19);
      ctx.fillStyle = '#334155'; ctx.font = '10px sans-serif'; ctx.fillText('© OpenStreetMap / Esri', w - 170, h - 7);
      canvas.toBlob((blob) => { if (blob) resolve({ blob, drawnTiles: drawn }); else reject(new Error('截图生成失败')); }, 'image/png');
    });
  }

  async function screenshotToServer() {
    if (!selectedBBox) throw new Error('请先框选区域');
    const shot = await composeScreenshot();
    const fd = new FormData();
    fd.append('file', shot.blob, 'map_screenshot.png');
    fd.append('bbox', JSON.stringify(selectedBBox));
    const saved = await api('/api/map/screenshot', { method: 'POST', body: fd });
    const sc = document.getElementById('shotCard'); if (sc && !sc.closest('.hidden')) sc.classList.remove('hidden');
    document.getElementById('shotThumb').src = saved.screenshot_url + '?t=' + Date.now();
    document.getElementById('shotLink').href = saved.screenshot_url;
    document.getElementById('shotMeta').textContent = `${shortPath(saved.screenshot_path)} · ${(saved.size_bytes / 1024).toFixed(1)} KB · 合成瓦片 ${shot.drawnTiles} 张`;
    return saved;
  }

  function setProgress(text, kind = '') {
    const el = document.getElementById('mapProgress');
    if (!el) return;
    el.classList.remove('hidden', 'error', 'success');
    if (kind) el.classList.add(kind);
    el.textContent = text;
  }
  let progressTimer = null;
  function startTimedProgress(baseText) {
    clearInterval(progressTimer);
    const t0 = Date.now();
    setProgress(`${baseText}（0s）`);
    progressTimer = setInterval(() => setProgress(`${baseText}（已用 ${Math.round((Date.now() - t0) / 1000)}s）`), 1000);
  }
  function stopTimedProgress() { clearInterval(progressTimer); }

  async function importSelected() {
    if (!selectedBBox) return toast('请先框选地图区域', 'error');
    const btn = document.getElementById('btnShotImport');
    btn.disabled = true;
    try {
      startTimedProgress('正在停止上一次仿真、保存地图截图并获取全新 SUMO 路网…');
      // 点击第一瞬间立即停掉后台正在运行的老仿真，不等下载转换完成
      api('/api/sim/control', { method: 'POST', body: { action: 'stop' } }).catch(() => {});
      if (window.SimPanel && SimPanel.resetForNewNetwork) SimPanel.resetForNewNetwork();
      await screenshotToServer().catch((e) => { console.warn(e); return null; });
      const r = await api('/api/map/from-bbox', { method: 'POST', body: { bbox: selectedBBox, name: 'map_bbox', auto_repair: false, include_service: true, include_footways: true } });
      stopTimedProgress();
      if (!r.ok) {
        setProgress(`导入失败（${r.stage || ''}）：${r.error}`, 'error');
        toast('导入失败：' + r.error, 'error', 5000);
        return;
      }
      setProgress('新路网转换完成，正在加载全新画布…');
      await App.onNetworkChanged(r.net_path, { ...r, fromImport: true, deferAnalysis: true });
      Pipeline.goto(2);
      setProgress(`获取路网成功！共 ${r.edge_count} 条路段、${r.lane_count} 条车道。已进入第 2 步（全新状态，上一次仿真已停止清空）。`, 'success');
    } catch (e) { stopTimedProgress(); setProgress('请求异常：' + e.message, 'error'); }
    finally { btn.disabled = false; }
  }

  async function handleUploadOsm(e) {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    e.target.value = '';
    startTimedProgress(`正在通过地图 MCP 转换 ${file.name} 为 SUMO 路网…`);
    try {
      const fd = new FormData();
      fd.append('file', file);
      fd.append('auto_repair', 'false');
      fd.append('include_service', 'true');
      fd.append('include_footways', 'true');
      const r = await api('/api/map/upload-osm', { method: 'POST', body: fd });
      stopTimedProgress();
      if (!r.ok) { setProgress(`转换失败：${r.error}`, 'error'); return; }
      api('/api/sim/control', { method: 'POST', body: { action: 'stop' } }).catch(() => {});
      if (window.SimPanel && SimPanel.resetForNewNetwork) SimPanel.resetForNewNetwork();
      await App.onNetworkChanged(r.net_path, { ...r, fromImport: true, deferAnalysis: true });
      Pipeline.goto(2);
      setProgress(`上传转换成功！共 ${r.edge_count} 条路段、${r.lane_count} 条车道。已进入第 2 步（全新状态，上一次仿真已停止清空）。`, 'success');
    } catch (err) { stopTimedProgress(); setProgress('上传异常：' + err.message, 'error'); }
  }

  async function activateHistoryNet(netPath) {
    try {
      await api('/api/map/activate-net', { method: 'POST', body: { net_path: netPath } });
      await App.onNetworkChanged(netPath, { freshChain: true });
      if (window.Pipeline && Pipeline.current === 1) Pipeline.goto(2);
      toast('已加载历史路网：' + shortPath(netPath), 'success');
    } catch (e) { toast('加载失败：' + e.message, 'error'); }
  }

  function renderOsmReport(info) {
    const box = document.getElementById('osmReportBox');
    if (!box) return;
    box.textContent = '';
  }

  async function fixCurrentOsm(useAi) {
    if (useAi) {
      // 自动展开智能体面板，方便用户查看大模型的修正说明（特殊情况也直接在对话框说）
      const ch = document.getElementById('chatPanel');
      if (ch && ch.classList.contains('collapsed')) {
        const tb = document.getElementById('btnToggleChat');
        if (tb) tb.click();
      }
      if (window.ChatPanel) {
        ChatPanel.send('请作为交通路网专家，先调用 map.inspect_osm_quality 体检当前原始 OSM（osm_path 用当前最近一次 OSM 路径），再调用 map.fix_and_rebuild_osm 重建路网。修正原则：只保留机动车道（include_footways=false、include_service=true，过滤 footway/pedestrian/cycleway/path 等非机动车道，保留 service 等机动车可通行支路），补全缺失车道与限速、清理无效转向关系与孤立路段，保留 OSM 原图路口红绿灯。完成后用 2~3 句中文简要汇报过滤与保留了多少路段、补全了多少车道与限速、连通率多少，并告知不满意可以调整条件再提。', '帮我清洗修正当前路网（只保留机动车道）');
      }
      return;
    }
    const st = await api('/api/map/state');
    const osmPath = (st.state && st.state.last_osm_path) || '';
    if (!osmPath) return toast('当前没有原始 .osm 可清洗，请先在第 1 步导入路网', 'error', 4500);
    // 固定规则：只保留机动车道（排除全部步行/非机动车道路，保留可通行机动车的 service 内部车道）
    const exclude = ["footway", "cycleway", "path", "pedestrian", "steps", "track", "bridleway", "corridor", "construction"];
    toast('正在按「只保留机动车道」规则清洗修正…');
    try {
      const r = await api('/api/map/fix-osm', { method: 'POST', body: { osm_path: osmPath, exclude_highways: exclude, include_service: true, include_footways: false, chain_id: RoadEditPanel.getChainId() } });
      if (!r.ok) { toast('清洗修正失败：' + r.error, 'error'); return; }
      await App.onNetworkChanged(r.net_path, { skipMapAlign: true, history: r.history, chain_id: r.chain_id, keepView: true });
      const rep = r.repair_summary || {};
      toast(`清洗完成：过滤非机动道路 ${rep.removed_ways || 0} 条、保留 ${r.passenger_edge_count || rep.kept_ways || 0} 条机动车道，补全车道 ${rep.filled_lanes || 0} 处、限速 ${rep.filled_maxspeed || 0} 处（可点撤销回退）`, 'success', 5500);
    } catch (e) { toast('清洗异常：' + e.message, 'error'); }
  }

  async function refreshMapState() {
    try {
      const r = await api('/api/map/state');
      App.state = r.state;
      const st = r.state || {};
      const label = st.last_net_path ? shortPath(st.last_net_path) : '未加载路网';
      const snl = document.getElementById('simNetLabel'); if (snl) snl.textContent = label;
      if (st.last_net_path) {
        const links = [];
        if (st.last_osm_path) links.push(`<a href="${dlUrl(st.last_osm_path)}">.osm</a>`);
        links.push(`<a href="${dlUrl(st.last_net_path)}">.net.xml</a>`);
        document.getElementById('curNetInfo').textContent = label;
      } else document.getElementById('curNetInfo').textContent = '尚未导入路网';
    } catch (e) { /* ignore */ }
  }

  async function refreshHistory() { return; }

  function invalidateSize() { if (map) map.invalidateSize(); }

  return { init, refreshMapState, refreshHistory, screenshotToServer, alignMapToBBox, previewArea, invalidateSize, stopBoxSelect, renderOsmReport, getMap: () => map };
})();
