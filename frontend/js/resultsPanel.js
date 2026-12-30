// 仿真结果弹窗：历史运行、核心指标、时间序列折线图、拥堵路段、车辆样本与结果文件下载
window.ResultsPanel = (function () {
  let selectedRun = '';
  let currentRuns = [];
  let liveTimer = null;

  function init() {
    document.getElementById('btnRefreshRuns').addEventListener('click', async () => {
      await refreshList();
      if (selectedRun) loadDetail(selectedRun);
    });
    refreshBadge();
    setInterval(refreshBadge, 15000);
  }

  async function refreshBadge() {
    try {
      const r = await api('/api/sim/runs?limit=100');
      document.getElementById('resultBadge').textContent = (r.runs || []).length;
      return r.runs || [];
    } catch (e) { return []; }
  }

  async function open(runId = '') {
    openModal('resultsModal');
    const runs = await refreshList();
    const target = runId || (runs.length ? runs[0].run_id : '');
    if (target) {
      selectedRun = target;
      highlightActive();
      loadDetail(target);
    } else {
      document.getElementById('runDetail').innerHTML = '<div class="muted center-pad">暂无仿真运行记录。先在主界面启动一次仿真后再来查看结果。</div>';
    }
  }

  async function refreshList() {
    try {
      const r = await api('/api/sim/runs?limit=60');
      currentRuns = r.runs || [];
      document.getElementById('resultBadge').textContent = currentRuns.length;
      const wrap = document.getElementById('runList');
      if (!currentRuns.length) {
        wrap.innerHTML = '<div class="tiny muted">暂无运行记录</div>';
        return [];
      }
      wrap.innerHTML = currentRuns.map((it) => {
        const stateName = { running: '运行中', paused: '暂停', finished: '已完成', stopped: '已停止', error: '出错', unknown: '未知', starting: '启动中' }[it.state] || it.state;
        const stCls = it.state === 'running' ? 'state-running' : (it.state === 'finished' ? 'state-finished' : 'state-idle');
        const info = it.completed_trips != null
          ? `完成 ${it.completed_trips} · 均速 ${it.mean_travel_speed_kmh} km/h`
          : `仿真时长 ${it.duration}s`;
        return `<div class="run-item ${it.run_id === selectedRun ? 'active' : ''}" data-runid="${esc(it.run_id)}">
          <div class="run-item-title"><span>${esc(it.run_id.slice(0, 15))}…</span><span class="state-badge ${stCls}">${stateName}</span></div>
          <div class="run-item-meta">${esc(it.started_at || '')}</div>
          <div class="run-item-meta">${esc(info)}</div>
        </div>`;
      }).join('');
      wrap.querySelectorAll('.run-item').forEach((el) => {
        el.addEventListener('click', () => {
          selectedRun = el.dataset.runid;
          highlightActive();
          loadDetail(selectedRun);
        });
      });
      return currentRuns;
    } catch (e) {
      toast('获取运行列表失败：' + e.message, 'error');
      return [];
    }
  }

  function highlightActive() {
    document.querySelectorAll('#runList .run-item').forEach((el) => {
      el.classList.toggle('active', el.dataset.runid === selectedRun);
    });
  }

  async function loadDetail(runId, silent = false) {
    const box = document.getElementById('runDetail');
    if (!silent) box.innerHTML = '<div class="muted">正在加载结果数据…</div>';
    box.innerHTML = '<div class="muted">正在加载结果数据…</div>';
    try {
      const r = await api('/api/sim/runs/' + encodeURIComponent(runId));
      if (!r.ok) {
        box.innerHTML = `<div class="muted center-pad">${esc(r.error || '加载失败')}</div>`;
        return;
      }
      const m = r.meta || {};
      const res = r.results || {};
      const series = r.series || [];
      const trips = r.trip_samples || [];
      const cong = res.top_congested_edges || [];

      const dlLinks = [];
      const f = res.files || {};
      if (f.tripinfo) dlLinks.push(['tripinfo.xml（完整行程）', f.tripinfo]);
      if (f.summary) dlLinks.push(['summary.xml（步统计）', f.summary]);
      if (f.edgedata) dlLinks.push(['edgedata.xml（路段统计）', f.edgedata]);
      if (f.statistics) dlLinks.push(['statistics.xml（汇总）', f.statistics]);
      if (m.run_cfg) dlLinks.push(['scenario.sumocfg（仿真配置）', m.run_cfg]);
      if (m.net_path) dlLinks.push(['network.net.xml（路网）', m.net_path]);
      if (m.route_path) dlLinks.push(['routes.rou.xml（车流）', m.route_path]);

      const liveHtml = r.is_live && r.live ? `<div class="map-progress mb8">正在实时运行（每 3 秒自动刷新）：当前仿真时间 <b>${esc(r.live.sim_time)}</b> s · 在线车辆 <b>${esc(r.live.stats && r.live.stats.active || 0)}</b> 辆 · 平均车速 <b>${esc(r.live.stats && r.live.stats.mean_speed_kmh || 0)}</b> km/h。完整汇总指标在仿真结束后自动写入。</div>` : '';

      box.innerHTML = `
        ${liveHtml}
        <div class="row-between mb8">
          <div>
            <div style="font-size:15px;font-weight:700">运行 ${esc(runId)}</div>
            <div class="tiny muted">状态：${esc(m.state || '')} · 开始：${esc(m.started_at || '-')} · 仿真推进至 ${esc(res.sim_time_reached != null ? res.sim_time_reached : '-')} s · 现实耗时 ${esc(m.wall_duration_s != null ? m.wall_duration_s : '-')} s</div>
          </div>
          <button class="btn btn-sm btn-outline" id="btnAskAnalysis">让智能体解读此次结果</button>
        </div>
        ${m.error ? `<div class="map-progress error mb8">运行报错：${esc(m.error)}</div>` : ''}
        <div class="res-kpi-grid">
          <div class="res-kpi"><div class="tiny muted">发车 / 完成行程</div><div class="v">${esc(res.inserted_vehicles || 0)} / ${esc(res.completed_trips || 0)}</div></div>
          <div class="res-kpi"><div class="tiny muted">行程完成率</div><div class="v">${esc(res.completion_rate_pct || 0)}%</div></div>
          <div class="res-kpi"><div class="tiny muted">平均行程时间</div><div class="v">${esc(res.mean_duration_s || 0)} <small class="tiny">s</small></div></div>
          <div class="res-kpi"><div class="tiny muted">平均行驶速度</div><div class="v">${esc(res.mean_travel_speed_kmh || 0)} <small class="tiny">km/h</small></div></div>
          <div class="res-kpi"><div class="tiny muted">平均等待时间</div><div class="v">${esc(res.mean_waiting_time_s || 0)} <small class="tiny">s</small></div></div>
          <div class="res-kpi"><div class="tiny muted">平均时间损失</div><div class="v">${esc(res.mean_time_loss_s || 0)} <small class="tiny">s</small></div></div>
          <div class="res-kpi"><div class="tiny muted">平均出行距离</div><div class="v">${esc(res.mean_trip_length_m || 0)} <small class="tiny">m</small></div></div>
          <div class="res-kpi"><div class="tiny muted">Teleport / 碰撞</div><div class="v">${esc(res.teleports || 0)} / ${esc(res.collisions || 0)}</div></div>
        </div>
        <div class="mb8">
          <div class="small mb8"><b>运行过程曲线</b> <span class="tiny muted">（蓝线：在线车辆数，绿线：平均车速 m/s）</span></div>
          <canvas id="resChartCanvas" class="res-chart"></canvas>
        </div>
        ${cong.length ? `<div class="mb8"><b class="small">拥堵 / 时间损失最高路段 Top ${cong.length}</b>
          <div class="table-wrap mt8"><table class="tbl small"><thead><tr><th>路段 ID</th><th>时间损失(s)</th><th>等待(s)</th><th>旅行时间(s)</th><th>进入车辆</th></tr></thead>
          <tbody>${cong.map((c) => `<tr><td class="mono">${esc(c.edge_id)}</td><td>${c.time_loss}</td><td>${c.waiting_time}</td><td>${c.traveltime}</td><td>${c.entered}</td></tr>`).join('')}</tbody></table></div></div>` : ''}
        <div class="mb8">
          <b class="small">车辆行程明细（已完成样本 ${trips.length} 条）</b>
          <div class="table-wrap mt8"><table class="tbl small"><thead><tr><th>车辆 ID</th><th>出发(s)</th><th>到达(s)</th><th>行程(s)</th><th>等待(s)</th><th>损失(s)</th><th>里程(m)</th></tr></thead>
          <tbody>${trips.length ? trips.slice(0, 60).map((t) => `<tr><td class="mono">${esc(t.id)}</td><td>${t.depart}</td><td>${t.arrival}</td><td>${t.duration}</td><td>${t.waiting}</td><td>${t.time_loss}</td><td>${t.length_m}</td></tr>`).join('') : '<tr><td colspan="7" class="muted">暂无已完成行程样本</td></tr>'}</tbody></table></div>
        </div>
        <div class="mt12">
          <div class="small mb8"><b>结果与输入文件下载</b>（可直接用于本地 SUMO / 二次分析）</div>
          <div class="btn-group wrap">${dlLinks.map(([label, p]) => `<a class="btn btn-xs btn-outline" href="${dlUrl(p)}" style="text-decoration:none">${esc(label)}</a>`).join('')}</div>
        </div>
      `;
      document.getElementById('btnAskAnalysis').addEventListener('click', () => {
        closeModal('resultsModal');
        ChatPanel.send(`查看运行 ${runId} 的仿真结果`);
      });
      drawChart(series);
      clearInterval(liveTimer);
      if (r.is_live) {
        liveTimer = setInterval(() => {
          if (!document.getElementById('resultsModal').classList.contains('hidden') && selectedRun === runId) {
            loadDetail(runId, true);
          } else {
            clearInterval(liveTimer);
          }
        }, 3000);
      }
    } catch (e) {
      if (!silent) box.innerHTML = `<div class="muted center-pad">加载异常：${esc(e.message)}</div>`;
    }
  }

  function drawChart(series) {
    const cv = document.getElementById('resChartCanvas');
    if (!cv || !cv.getContext) return;
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth || 700;
    const h = 210;
    cv.width = w * dpr;
    cv.height = h * dpr;
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, w, h);

    if (!series || series.length < 2) {
      ctx.fillStyle = '#94a3b8';
      ctx.font = '12px sans-serif';
      ctx.fillText('暂无时序采样数据（仿真时间较短或尚未记录点）', 20, h / 2);
      return;
    }
    const padL = 42, padR = 44, padT = 20, padB = 28;
    const tMax = Math.max(1, series[series.length - 1].t || series[series.length - 1].time || 1);
    const maxRun = Math.max(10, ...series.map((s) => Number(s.running || 0)));
    const maxSpd = Math.max(10, ...series.map((s) => Number(s.mean_speed || 0)));

    ctx.strokeStyle = '#e2e8f0';
    ctx.fillStyle = '#64748b';
    ctx.font = '10px sans-serif';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = padT + (h - padT - padB) * i / 4;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.fillText(String(Math.round(maxRun * (1 - i / 4))), 6, y + 3);
      ctx.fillText(String(Math.round(maxSpd * (1 - i / 4))), w - padR + 6, y + 3);
    }
    ctx.fillText('0', padL, h - 8);
    ctx.fillText(Math.round(tMax) + 's', w - padR - 14, h - 8);

    function plot(key, maxVal, color) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      series.forEach((s, i) => {
        const t = Number(s.t != null ? s.t : s.time || 0);
        const x = padL + (w - padL - padR) * (t / tMax);
        const y = h - padB - (h - padT - padB) * (Number(s[key] || 0) / maxVal);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }
    plot('running', maxRun, '#2563eb');
    plot('mean_speed', maxSpd, '#16a34a');
  }

  return { init, open, refreshBadge };
})();
