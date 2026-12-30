// 五步流水线导航 + 操作板/智能体面板左右停靠与折叠隐藏管理
window.Pipeline = (function () {
  const STEPS = {
    1: { title: '截图获取路网', short: '截图获取路网' },
    2: { title: '修改和编辑路网', short: '修改编辑路网' },
    3: { title: '确认 OD 点', short: '确认 OD 点' },
    4: { title: '确认出行车辆配置', short: '车辆配置' },
    5: { title: '确认信号灯配置', short: '信号灯配置' },
    6: { title: '启动仿真与结果', short: '启动仿真' },
  };

  const FOOT_TIPS = {
    1: '地图选区仅用于框选与截图（不打任何候选点）；导入后自动进入第 2 步在路网上操作',
    2: '点击左侧「开启路段点选」后在路网上选中路段删除/改限速（所有修改可撤销）；关闭点选后可正常缩放拖拽',
    3: '先在左侧开启「选起点」或「选终点」按钮，再在路网上点击道路添加/取消 OD；点击「关闭点选」可正常缩放拖拽',
    4: '左侧配置车型数量、速度与发车参数；路网画布显示当前已确认的 OD 位置',
    5: '左侧配置信号灯与配时；点击路网上的信号灯图标也会自动跳到本页并选中该灯',
    6: '确认无误后点击左侧「生成车流并启动仿真」，结束后点「查看仿真结果与产物」',
  };

  let current = 1;
  const LAYOUT_KEY = 'sumo_pipeline_layout_v2';
  let layout = { opSide: 'left', chatSide: 'right', opCollapsed: false, chatCollapsed: false };

  function init() {
    // 步骤条点击（支持自由回退与跳转）
    document.querySelectorAll('.step-item').forEach((btn) => {
      btn.addEventListener('click', () => goToStep(Number(btn.dataset.step)));
    });
    document.getElementById('btnPrevStep').addEventListener('click', () => goToStep(current - 1));
    document.getElementById('btnNextStep').addEventListener('click', nextStep);
    initStepPillTracker();

    // 步骤前进后退统一由操作板底部导航触发

    // 中央双视图切换
    document.getElementById('viewTabMap').addEventListener('click', () => App.switchCenterView('map'));
    document.getElementById('viewTabNet').addEventListener('click', () => App.switchCenterView('net'));

    const aiResBtn = document.getElementById('btnAiAnalyzeResult');
    if (aiResBtn) aiResBtn.addEventListener('click', () => {
      if (window.ChatPanel) ChatPanel.send('查看最近一次仿真结果');
      ResultsPanel.refreshBadge();
    });
    initDock();
    applyStepUi();
  }

  let pillTarget = null;
  function movePillToItem(item) {
    const bar = document.getElementById('stepperBar');
    const tracker = document.getElementById('stepPillTracker');
    if (!bar || !tracker || !item) return;
    const br = bar.getBoundingClientRect();
    const ir = item.getBoundingClientRect();
    tracker.style.width = `${ir.width}px`;
    tracker.style.transform = `translateX(${ir.left - br.left}px)`;
    tracker.classList.add('visible');
  }

  function movePillToActive() {
    const active = document.querySelector('#stepperBar .step-item.active') || document.querySelector('#stepperBar .step-item');
    movePillToItem(active);
  }

  function initStepPillTracker() {
    const bar = document.getElementById('stepperBar');
    if (!bar) return;
    const items = Array.from(bar.querySelectorAll('.step-item'));
    items.forEach((it) => {
      it.addEventListener('mouseenter', () => { pillTarget = it; movePillToItem(it); });
      it.addEventListener('focus', () => { pillTarget = it; movePillToItem(it); });
    });
    bar.addEventListener('mouseleave', () => { pillTarget = null; movePillToActive(); });
    bar.addEventListener('blur', () => { if (!bar.contains(document.activeElement)) { pillTarget = null; movePillToActive(); } }, true);
    window.addEventListener('resize', () => movePillToItem(pillTarget || document.querySelector('#stepperBar .step-item.active')));
    // 初始与窗口字体渲染完成后对齐到当前步骤
    setTimeout(movePillToActive, 80);
    setTimeout(movePillToActive, 350);
  }

  function hasNet() {
    return !!((window.SimPanel && SimPanel.getNetPath()) || (App.state && App.state.last_net_path));
  }

  function goToStep(n) {
    if (n < 1 || n > 6) return false;
    if (n >= 2 && !hasNet()) {
      toast('请先完成第 1 步「截图获取路网」或加载历史路网', 'error');
      App.switchCenterView('map');
      return false;
    }
    current = n;
    applyStepUi();
    return true;
  }

  function nextStep() {
    if (current === 1) {
      if (!hasNet()) {
        toast('请先点击地图下方的「截图并导入 SUMO」或上传 .osm 获取路网', 'error');
        return;
      }
      goToStep(2);
      return;
    }
    if (current === 2) {
      const np = (window.SimPanel && SimPanel.getNetPath()) || App.state.last_net_path;
      if (window.OriginPanel && np) OriginPanel.refreshAnalysis(np);
      goToStep(3);
      return;
    }
    if (current === 3) {
      goToStep(4);
      return;
    }
    if (current === 4) {
      // 车辆总数校验
      const total = ['vcCar', 'vcBus', 'vcTruck', 'vcEbike'].reduce((s, id) => s + (parseInt(document.getElementById(id).value || '0', 10) || 0), 0);
      const explicitSum = document.querySelectorAll('#selectedOriginsBox .o-count');
      const hasExplicit = Array.from(explicitSum).some((el) => Number(el.value) > 0);
      if (total <= 0 && !hasExplicit) {
        toast('请至少为一种车型设置车辆数（大于 0）', 'error');
        return;
      }
      goToStep(5);
      return;
    }
    if (current === 5) {
      goToStep(6);
      return;
    }
  }

  function applyStepUi() {
    document.querySelectorAll('.step-item').forEach((el) => {
      const s = Number(el.dataset.step);
      el.classList.toggle('active', s === current);
      el.classList.toggle('done', s < current);
      const dot = el.querySelector('.step-dot');
      if (dot) dot.textContent = s < current ? '✓' : String(s);
    });
    document.querySelectorAll('.pipe-pane').forEach((p) => {
      p.classList.toggle('hidden', Number(p.dataset.step) !== current);
    });
    document.getElementById('opStepTag').textContent = `步骤 ${current} / 6`;
    document.getElementById('btnPrevStep').disabled = current === 1;
    const nextBtn = document.getElementById('btnNextStep');
    if (current < 6) {
      nextBtn.disabled = false;
      nextBtn.textContent = '下一步 →';
    } else {
      nextBtn.disabled = true;
      nextBtn.textContent = '已完成';
    }
    const ft = document.getElementById('canvasFooterTip'); if (ft) ft.textContent = ''; 
    App.switchCenterView(current === 1 ? 'map' : 'net');

    // 进入任何步骤默认都是浏览模式，绝不自动开启点选；点选由用户在操作板中通过独立按钮开启
    if (!(current === 5 && App.mapMode === 'tls_add')) App.setMapMode('');

    if (current === 3 && window.OriginPanel) OriginPanel.renderUi();
    if (current === 5 && window.TlsPanel && TlsPanel.renderEditor) TlsPanel.renderEditor();
    if (current === 6) updateQuickDownloads();
    // 激活步骤变化时，若鼠标未停留在某个步骤预览上，药型框滑回当前激活步骤
    if (!pillTarget) requestAnimationFrame(movePillToActive);
  }

  function onNetworkChanged(netPath, info = {}) {
    if (info.fromImport) {
      goToStep(2);
    }
  }

  async function updateQuickDownloads() {
    const wrap = document.getElementById('quickDlLinks');
    if (!wrap) return;
    try {
      const r = await api('/api/sim/runs?limit=1');
      const runs = r.runs || [];
      if (!runs.length) { wrap.innerHTML = '<span class="tiny muted">暂无已落盘的仿真结果文件</span>'; return; }
      const rid = runs[0].run_id;
      const d = await api('/api/sim/runs/' + encodeURIComponent(rid));
      const files = (d.results && d.results.files) || {};
      const items = [];
      if (files.tripinfo) items.push(['tripinfo.xml（行程）', files.tripinfo]);
      if (files.summary) items.push(['summary.xml（步统计）', files.summary]);
      if (files.edgedata) items.push(['edgedata.xml（路段）', files.edgedata]);
      if (files.statistics) items.push(['statistics.xml', files.statistics]);
      wrap.innerHTML = items.length
        ? items.map(([label, p]) => `<a class="quick-dl-btn" href="${dlUrl(p)}" title="下载最新运行 ${esc(rid)} 的产物">${esc(label)}</a>`).join('')
        : '<span class="tiny muted">仿真结束保存后可下载</span>';
    } catch (e) { /* ignore */ }
  }

  // ---------------- 操作板 / 智能体 停靠与折叠 ----------------
  function initDock() {
    try {
      const saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || 'null');
      if (saved) layout = { ...layout, ...saved };
    } catch (e) { /* ignore */ }

    document.getElementById('btnDockOpMove').addEventListener('click', () => {
      layout.opSide = layout.opSide === 'left' ? 'right' : 'left';
      saveAndApplyDock();
    });
    document.getElementById('btnDockChatMove').addEventListener('click', () => {
      layout.chatSide = layout.chatSide === 'left' ? 'right' : 'left';
      saveAndApplyDock();
    });
    document.getElementById('btnCollapseOp').addEventListener('click', () => {
      layout.opCollapsed = true;
      saveAndApplyDock();
    });
    document.getElementById('btnCollapseChat').addEventListener('click', () => {
      layout.chatCollapsed = true;
      saveAndApplyDock();
    });
    document.querySelectorAll('.collapsed-expand').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.dataset.expand === 'operationsPanel') layout.opCollapsed = false;
        else layout.chatCollapsed = false;
        saveAndApplyDock();
      });
    });
    document.getElementById('btnToggleOp').addEventListener('click', () => {
      layout.opCollapsed = !layout.opCollapsed;
      saveAndApplyDock();
    });
    document.getElementById('btnToggleChat').addEventListener('click', () => {
      layout.chatCollapsed = !layout.chatCollapsed;
      saveAndApplyDock();
    });
    saveAndApplyDock();
  }

  function saveAndApplyDock() {
    try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout)); } catch (e) { /* ignore */ }
    applyDock();
  }

  function applyDock() {
    const dL = document.getElementById('dockLeft');
    const dR = document.getElementById('dockRight');
    const op = document.getElementById('operationsPanel');
    const ch = document.getElementById('chatPanel');

    const opDock = layout.opSide === 'left' ? dL : dR;
    const chDock = layout.chatSide === 'left' ? dL : dR;
    if (op.parentElement !== opDock) opDock.appendChild(op);
    if (ch.parentElement !== chDock) chDock.appendChild(ch);
    // 如果同一侧停靠两个面板，固定顺序：操作板在上、智能体在下
    if (op.parentElement === ch.parentElement) {
      op.parentElement.insertBefore(op, ch);
      op.style.flex = '1 1 50%';
      ch.style.flex = '1 1 50%';
    } else {
      op.style.flex = ''; ch.style.flex = '';
    }

    op.classList.toggle('collapsed', layout.opCollapsed);
    ch.classList.toggle('collapsed', layout.chatCollapsed);

    document.getElementById('btnDockOpMove').title = layout.opSide === 'left' ? '操作板移到右侧' : '操作板移到左侧';
    document.getElementById('btnDockChatMove').title = layout.chatSide === 'right' ? '智能体移到左侧' : '智能体移到右侧';
    document.getElementById('btnCollapseOp').textContent = layout.opSide === 'left' ? '收起 «' : '收起 »';
    document.getElementById('btnCollapseChat').textContent = layout.chatSide === 'right' ? '收起 »' : '收起 «';

    document.querySelectorAll('.collapsed-expand[data-expand="operationsPanel"]').forEach((b) => { b.textContent = layout.opSide === 'left' ? '»' : '«'; });
    document.querySelectorAll('.collapsed-expand[data-expand="chatPanel"]').forEach((b) => { b.textContent = layout.chatSide === 'left' ? '»' : '«'; });

    document.getElementById('btnToggleOp').style.opacity = layout.opCollapsed ? '0.6' : '1';
    document.getElementById('btnToggleChat').style.opacity = layout.chatCollapsed ? '0.6' : '1';

    setTimeout(() => {
      window.dispatchEvent(new Event('resize'));
      if (window.MapPanel && MapPanel.invalidateSize) MapPanel.invalidateSize();
      if (window.SimPanel && SimPanel.resizeCanvas) SimPanel.resizeCanvas();
    }, 60);
  }

  return {
    get current() { return current; },
    STEPS,
    init,
    goto: goToStep,
    onNetworkChanged,
  };
})();
