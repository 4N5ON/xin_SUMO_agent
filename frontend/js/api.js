// 公共请求与工具函数
window.App = window.App || { config: null, state: {}, mapMode: '' };

const MAP_MODE_TEXT = {
  origin: '选起点：在路网上点击候选圆点或任意道路添加/取消起点（再次点击已选橙点可移除）',
  any: '自由加起点：在生成的路网画布上任意位置点击，自动吸附最近可通行道路',
  dest: '选终点：在生成的路网画布上点击候选圆点或道路设置终点（可跳过）',
  edit_edge: '路段编辑模式：在生成的路网画布上点击路段选中/取消（橙色高亮），再到左侧删除或改限速',
  tls_add: '加红绿灯模式：在路网画布上点击路口位置（自动吸附最近路口），按 Esc 或点「退出点选」结束',
};

App.setMapMode = function (mode) {
  App.mapMode = mode || '';
  if (App.mapMode && window.MapPanel && MapPanel.stopBoxSelect) MapPanel.stopBoxSelect();
  // 不再在路网上浮动显示任何模式提示条；状态完全由操作板按钮高亮与开关文字体现
  window.dispatchEvent(new CustomEvent('mapmodechange', { detail: App.mapMode }));
};

App.switchCenterView = function (view) {
  const isMap = view === 'map';
  document.getElementById('mapViewPane').classList.toggle('hidden', !isMap);
  document.getElementById('netViewPane').classList.toggle('hidden', isMap);
  document.getElementById('viewTabMap').classList.toggle('active', isMap);
  document.getElementById('viewTabNet').classList.toggle('active', !isMap);
  setTimeout(() => {
    if (isMap && window.MapPanel && MapPanel.invalidateSize) MapPanel.invalidateSize();
    if (!isMap && window.SimPanel && SimPanel.resizeCanvas) SimPanel.resizeCanvas();
  }, 60);
};

App.switchWfTab = function (tab) {
  const m = { map: 1, origin: 3, tls: 5 };
  if (window.Pipeline) Pipeline.goto(m[tab] || 1);
};

async function api(url, opts = {}) {
  const options = { ...opts, headers: { ...(opts.headers || {}) } };
  if (options.body && !(options.body instanceof FormData) && typeof options.body !== 'string') {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(options.body);
  }
  const resp = await fetch(url, options);
  const text = await resp.text();
  let data;
  try { data = JSON.parse(text); } catch (e) { throw new Error(`HTTP ${resp.status}: ${text.slice(0, 200)}`); }
  if (!resp.ok) {
    const detail = data && data.detail ? data.detail : text.slice(0, 200);
    throw new Error(`HTTP ${resp.status}: ${detail}`);
  }
  return data;
}

function toast(msg, type = '', duration = 3600) {
  const wrap = document.getElementById('toastWrap');
  const el = document.createElement('div');
  el.className = 'toast' + (type ? ' ' + type : '');
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity 0.25s';
    setTimeout(() => el.remove(), 300);
  }, duration);
}

function esc(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function dlUrl(path) { return '/api/files/download?path=' + encodeURIComponent(path || ''); }
function shortPath(p) { if (!p) return ''; return String(p).split(/[\\/]/).slice(-2).join('/'); }
function openModal(id) { document.getElementById(id).classList.remove('hidden'); }
function closeModal(id) { document.getElementById(id).classList.add('hidden'); }
