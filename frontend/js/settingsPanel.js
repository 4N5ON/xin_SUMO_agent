// 配置中心：大模型、智能体、SUMO、MCP 服务配置与工具调试台
window.SettingsPanel = (function () {
  let currentTab = 'llm';
  let mcpStatusCache = {};
  let schemaCache = {};
  let currentDebugServer = 'map';

  function init() {
    document.querySelectorAll('#settingsModal .tab-btn').forEach((btn) => {
      btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });

    // LLM 快捷填入
    document.querySelectorAll('[data-baseurl]').forEach((btn) => {
      btn.addEventListener('click', () => {
        document.getElementById('cfgBaseUrl').value = btn.dataset.baseurl;
        document.getElementById('cfgModel').value = btn.dataset.model;
      });
    });

    document.getElementById('btnSaveLlm').addEventListener('click', saveLlm);
    document.getElementById('btnTestLlm').addEventListener('click', testLlm);
    document.getElementById('btnSaveAgent').addEventListener('click', saveAgent);
    document.getElementById('btnSaveSumo').addEventListener('click', saveSumo);
    document.getElementById('btnCheckSumo').addEventListener('click', checkSumo);

    document.getElementById('btnSyncMcp').addEventListener('click', async () => {
      toast('正在按配置启动/同步 MCP…');
      await api('/api/mcp/sync', { method: 'POST' });
      refreshMcpAll();
    });
    document.getElementById('btnRefreshMcpStatus').addEventListener('click', refreshMcpAll);
    document.getElementById('debugServerSelect').addEventListener('change', (e) => {
      currentDebugServer = e.target.value;
      fillDebugTools();
    });
    document.getElementById('debugToolSelect').addEventListener('change', fillDebugArgsTemplate);
    document.getElementById('btnDebugCall').addEventListener('click', runDebugCall);
    document.getElementById('btnLoadLogs').addEventListener('click', loadLogs);
    document.getElementById('btnRefreshCalls').addEventListener('click', loadCalls);
  }

  function switchTab(tab) {
    currentTab = tab;
    document.querySelectorAll('#settingsModal .tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    ['llm', 'agent', 'sumo', 'mcp'].forEach((t) => {
      document.getElementById('tab-' + t).classList.toggle('hidden', t !== tab);
    });
    if (tab === 'mcp') refreshMcpAll();
  }

  async function open(tab = '') {
    await loadConfig();
    if (tab) switchTab(tab);
    openModal('settingsModal');
  }

  async function loadConfig() {
    const r = await api('/api/config');
    App.config = r.config;
    fillForms();
  }

  function fillForms() {
    if (!App.config) return;
    const c = App.config;
    document.getElementById('cfgBaseUrl').value = c.llm.base_url || '';
    document.getElementById('cfgApiKey').value = c.llm.api_key || '';
    document.getElementById('cfgModel').value = c.llm.model || '';
    document.getElementById('cfgTemp').value = c.llm.temperature;
    document.getElementById('cfgTimeout').value = c.llm.timeout;

    document.getElementById('cfgAgentName').value = c.agent.name || '';
    document.getElementById('cfgMaxRounds').value = c.agent.max_tool_rounds || 12;
    document.getElementById('cfgDefVehicles').value = c.agent.default_vehicle_count || 200;
    document.getElementById('cfgDefDuration').value = c.agent.default_sim_duration || 300;
    document.getElementById('cfgDefSpeed').value = c.agent.default_speed_factor || 1;
    document.getElementById('cfgSysPrompt').value = c.agent.system_prompt || '';
    document.getElementById('cfgFallback').checked = !!c.agent.fallback_rules_enabled;
    document.getElementById('cfgAutoMcp').checked = !!c.agent.auto_start_mcp;

    document.getElementById('cfgSumoHome').value = c.sumo.sumo_home || '';
    document.getElementById('cfgSumoBinDir').value = c.sumo.binary_dir || '';

    // 同步默认仿真参数到主界面输入框
    document.getElementById('simVehicleCount').value = c.agent.default_vehicle_count || 200;
    document.getElementById('simDuration').value = c.agent.default_sim_duration || 300;
    const sfEl = document.getElementById('simSpeedFactor');
    const sf = String(c.agent.default_speed_factor != null ? c.agent.default_speed_factor : 5);
    if (sfEl) {
      const opt = Array.from(sfEl.options).find((o) => o.value === sf);
      sfEl.value = opt ? sf : '5';
      if (window.SimPanel && SimPanel.refreshSpeedUi) SimPanel.refreshSpeedUi();
    }
  }

  async function saveLlm() {
    const payload = {
      llm: {
        base_url: document.getElementById('cfgBaseUrl').value.trim(),
        api_key: document.getElementById('cfgApiKey').value.trim(),
        model: document.getElementById('cfgModel').value.trim(),
        temperature: parseFloat(document.getElementById('cfgTemp').value || '0.2'),
        timeout: parseInt(document.getElementById('cfgTimeout').value || '120', 10),
      },
    };
    const r = await api('/api/config', { method: 'PUT', body: payload });
    App.config = r.config;
    toast('大模型配置已保存，立即生效', 'success');
  }

  async function testLlm() {
    const btn = document.getElementById('btnTestLlm');
    const out = document.getElementById('llmTestResult');
    btn.disabled = true;
    out.textContent = '正在连接大模型测试…';
    try {
      await saveLlm();
      const r = await api('/api/config/test-llm', { method: 'POST' });
      if (r.ok) {
        out.style.color = '#15803d';
        out.textContent = `连接成功！模型：${r.model}，耗时：${r.ms} ms，回复：${r.reply}`;
      } else {
        out.style.color = '#b91c1c';
        out.textContent = '连接失败：' + r.error;
      }
    } catch (e) {
      out.style.color = '#b91c1c';
      out.textContent = '测试异常：' + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  async function saveAgent() {
    const payload = {
      agent: {
        name: document.getElementById('cfgAgentName').value.trim(),
        max_tool_rounds: parseInt(document.getElementById('cfgMaxRounds').value || '12', 10),
        default_vehicle_count: parseInt(document.getElementById('cfgDefVehicles').value || '200', 10),
        default_sim_duration: parseInt(document.getElementById('cfgDefDuration').value || '300', 10),
        default_speed_factor: parseFloat(document.getElementById('cfgDefSpeed').value || '1'),
        system_prompt: document.getElementById('cfgSysPrompt').value,
        fallback_rules_enabled: document.getElementById('cfgFallback').checked,
        auto_start_mcp: document.getElementById('cfgAutoMcp').checked,
      },
    };
    const r = await api('/api/config', { method: 'PUT', body: payload });
    App.config = r.config;
    fillForms();
    toast('智能体配置已保存', 'success');
  }

  async function saveSumo() {
    const payload = {
      sumo: {
        sumo_home: document.getElementById('cfgSumoHome').value.trim(),
        binary_dir: document.getElementById('cfgSumoBinDir').value.trim(),
      },
    };
    const r = await api('/api/config', { method: 'PUT', body: payload });
    App.config = r.config;
    toast('SUMO 路径配置已保存（地图与仿真 MCP 下次调用自动使用新路径；如已运行仿真请重启仿真 MCP）', 'success', 5000);
  }

  async function checkSumo() {
    const out = document.getElementById('sumoCheckResult');
    out.textContent = '正在检测 SUMO 可执行文件…';
    try {
      const r = await api('/api/config/sumo-check');
      const lines = Object.entries(r.tools).map(([k, v]) => `${v.ok ? '✓' : '✗'} ${k}: ${v.version}\n   路径：${v.path}`);
      out.style.color = r.ok ? '#15803d' : '#b91c1c';
      out.textContent = `整体状态：${r.ok ? '可用' : '部分组件不可用'}\nSUMO_HOME: ${r.sumo_home}\n\n` + lines.join('\n');
    } catch (e) {
      out.style.color = '#b91c1c';
      out.textContent = '检测失败：' + e.message;
    }
  }

  // ---------------- MCP 管理 ----------------
  async function refreshMcpAll() {
    try {
      const st = await api('/api/mcp/status');
      mcpStatusCache = st.servers || {};
      const ts = await api('/api/mcp/tools-schema');
      schemaCache = {};
      (ts.tools || []).forEach((t) => {
        const full = t.function.name;
        const idx = full.indexOf('__');
        if (idx > 0) {
          const srv = full.slice(0, idx);
          const name = full.slice(idx + 2);
          schemaCache[srv] = schemaCache[srv] || {};
          schemaCache[srv][name] = t.function;
        }
      });
      renderMcpCards();
      fillDebugSelects();
      loadCalls();
      updateTopMcpBadge();
    } catch (e) {
      toast('获取 MCP 状态失败：' + e.message, 'error');
    }
  }

  function renderMcpCards() {
    const mcps = (App.config && App.config.mcps) || {};
    const wrap = document.getElementById('mcpCards');
    wrap.innerHTML = '';
    Object.keys(mcps).forEach((key) => {
      const cfg = mcps[key];
      const st = mcpStatusCache[key] || { connected: false, tools: [], error: '' };
      const card = document.createElement('div');
      card.className = 'mcp-card';
      const dotCls = st.connected ? 'dot-green' : 'dot-red';
      const statusText = st.connected ? `已连接（${st.tool_count} 个工具）` : `未连接${st.error ? '：' + st.error.slice(0, 60) : ''}`;
      card.innerHTML = `
        <div class="mcp-card-head">
          <div class="mcp-card-title"><span class="dot ${dotCls}"></span>${esc(cfg.display_name || key)} <span class="tiny muted mono">(${esc(key)})</span></div>
          <div class="btn-group">
            <label class="checkbox-line" style="margin:0;font-size:12px"><input type="checkbox" class="mcp-enabled" ${cfg.enabled ? 'checked' : ''} /> 启用</label>
            <button class="btn btn-xs btn-outline act-save-restart">保存并重启</button>
            <button class="btn btn-xs act-stop">停止</button>
          </div>
        </div>
        <div class="tiny ${st.connected ? 'muted' : ''}" style="${!st.connected ? 'color:#dc2626' : ''}">${esc(statusText)}</div>
        <div class="mcp-meta-grid">
          <span class="muted">启动命令 command</span><input class="mcp-cmd mono" value="${esc(cfg.command || '')}" />
          <span class="muted">参数 args（JSON数组或空格分隔）</span><input class="mcp-args mono" value='${esc(JSON.stringify(cfg.args || []))}' />
          <span class="muted">Sidecar 地址（可空）</span><input class="mcp-sidecar mono" value="${esc(cfg.sidecar_url || '')}" />
        </div>
        <div class="tool-tags">${(st.tools || []).map((t) => `<span class="tool-tag">${esc(t)}</span>`).join('') || '<span class="tiny muted">暂无工具列表</span>'}</div>
      `;
      card.querySelector('.act-save-restart').addEventListener('click', async () => {
        let args;
        const rawArgs = card.querySelector('.mcp-args').value.trim();
        try {
          args = rawArgs.startsWith('[') ? JSON.parse(rawArgs) : rawArgs.split(/\s+/).filter(Boolean);
        } catch (e) {
          return toast('args 格式不是合法 JSON 数组：' + e.message, 'error');
        }
        const patch = {
          mcps: {
            [key]: {
              enabled: card.querySelector('.mcp-enabled').checked,
              command: card.querySelector('.mcp-cmd').value.trim(),
              args,
              sidecar_url: card.querySelector('.mcp-sidecar').value.trim(),
            },
          },
        };
        await api('/api/config', { method: 'PUT', body: patch });
        await api(`/api/mcp/${key}/restart`, { method: 'POST' });
        toast(`${cfg.display_name || key} 已保存并重启`, 'success');
        refreshMcpAll();
      });
      card.querySelector('.act-stop').addEventListener('click', async () => {
        await api(`/api/mcp/${key}/stop`, { method: 'POST' });
        refreshMcpAll();
      });
      card.querySelector('.mcp-enabled').addEventListener('change', async (e) => {
        await api('/api/config', { method: 'PUT', body: { mcps: { [key]: { enabled: e.target.checked } } } });
        await api('/api/mcp/sync', { method: 'POST' });
        toast(`已${e.target.checked ? '启用' : '停用'} ${cfg.display_name || key}`, 'success');
        refreshMcpAll();
      });
      wrap.appendChild(card);
    });
  }

  function updateTopMcpBadge() {
    const vals = Object.values(mcpStatusCache);
    const on = vals.filter((s) => s.connected).length;
    const total = Object.keys((App.config && App.config.mcps) || mcpStatusCache).length || 3;
    document.getElementById('mcpDot').className = 'dot ' + (on === total && total > 0 ? 'dot-green' : (on > 0 ? 'dot-yellow' : 'dot-red'));
    document.getElementById('mcpBadgeText').textContent = `MCP ${on}/${total} 在线`;
  }

  function fillDebugSelects() {
    const servers = Object.keys((App.config && App.config.mcps) || {});
    const sel = document.getElementById('debugServerSelect');
    sel.innerHTML = servers.map((k) => `<option value="${esc(k)}">${esc(k)}（${mcpStatusCache[k] && mcpStatusCache[k].connected ? '在线' : '离线'}）</option>`).join('');
    if (servers.includes(currentDebugServer)) sel.value = currentDebugServer;
    currentDebugServer = sel.value;
    fillDebugTools();
  }

  function fillDebugTools() {
    const tools = Object.keys(schemaCache[currentDebugServer] || {});
    const sel = document.getElementById('debugToolSelect');
    sel.innerHTML = tools.map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join('');
    fillDebugArgsTemplate();
  }

  function fillDebugArgsTemplate() {
    const toolName = document.getElementById('debugToolSelect').value;
    const fn = (schemaCache[currentDebugServer] || {})[toolName];
    const obj = {};
    if (fn && fn.parameters && fn.parameters.properties) {
      const props = fn.parameters.properties;
      const required = fn.parameters.required || [];
      Object.entries(props).forEach(([k, spec]) => {
        if (required.includes(k)) {
          obj[k] = defaultForType(spec.type);
        } else if (spec.default !== undefined && spec.default !== null) {
          obj[k] = spec.default;
        }
      });
    }
    document.getElementById('debugArgsTextarea').value = JSON.stringify(obj, null, 2);
  }

  function defaultForType(type) {
    switch (type) {
      case 'integer': return 10;
      case 'number': return 0.01;
      case 'string': return '';
      case 'boolean': return false;
      case 'array': return [];
      case 'object': return {};
      default: return '';
    }
  }

  async function runDebugCall() {
    const server = document.getElementById('debugServerSelect').value;
    const tool = document.getElementById('debugToolSelect').value;
    let args;
    try {
      args = JSON.parse(document.getElementById('debugArgsTextarea').value || '{}');
    } catch (e) {
      return toast('参数不是合法 JSON：' + e.message, 'error');
    }
    if (!tool) return toast('请选择工具（若为空说明该 MCP 未连接，可先重启）', 'error');
    const out = document.getElementById('debugResult');
    out.textContent = '正在调用中…';
    try {
      const r = await api('/api/mcp/call', { method: 'POST', body: { server, tool, arguments: args } });
      out.textContent = JSON.stringify(r, null, 2);
      loadCalls();
      MapPanel.refreshMapState();
      SimPanel.pollStatus();
    } catch (e) {
      out.textContent = '调用异常：' + e.message;
    }
  }

  async function loadLogs() {
    const key = document.getElementById('logServerSelect').value;
    const r = await api(`/api/mcp/logs/${key}`);
    const pre = document.getElementById('mcpLogView');
    pre.textContent = `===== 服务日志 (${key}) =====\n${r.logs.service_log}\n\n===== 标准错误流 =====\n${r.logs.stderr_log}`;
    pre.scrollTop = pre.scrollHeight;
  }

  async function loadCalls() {
    try {
      const r = await api('/api/mcp/calls');
      document.getElementById('mcpCallsBody').innerHTML = (r.calls || []).slice(0, 40).map((c) =>
        `<tr><td>${esc(c.ts)}</td><td class="mono">${esc(c.server)}.${esc(c.tool)}</td><td>${c.ms} ms</td><td class="${c.ok ? 'tool-ok' : 'tool-fail'}">${c.ok ? '成功' : '失败'}</td><td class="tiny">${esc((c.preview || '').slice(0, 90))}</td></tr>`
      ).join('') || '<tr><td colspan="5" class="muted">暂无调用记录</td></tr>';
    } catch (e) { /* ignore */ }
  }

  return { init, open, loadConfig, updateTopMcpBadge, refreshMcpStatusLight: updateTopMcpBadge };
})();
