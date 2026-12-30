// 智能体对话面板
window.ChatPanel = (function () {
  let history = [];
  let sending = false;

  function init() {
    document.getElementById('btnSendChat').addEventListener('click', () => {
      const inp = document.getElementById('chatInput');
      const text = inp.value.trim();
      if (!text) return;
      inp.value = '';
      send(text);
    });
    document.getElementById('chatInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        document.getElementById('btnSendChat').click();
      }
    });
    document.getElementById('btnClearChat').addEventListener('click', () => {
      history = [];
      document.getElementById('chatMessages').innerHTML = '';
      welcome();
    });
    loadPresets();
    welcome();
  }

  async function loadPresets() {
    try {
      const r = await api('/api/agent/presets');
      const wrap = document.getElementById('presetChips');
      const labels = ['示例路网导入', '帮我修正OSM路网', '优化道路限速建议', '查看仿真结果'];
      const cmds = [
        '下载路网 116.390,39.900,116.395,39.905 并转成SUMO',
        '帮我修正当前导入的OSM路网',
        '分析一下当前路网的限速与拥堵隐患',
        '查看最近一次仿真结果',
      ];
      wrap.innerHTML = '';
      cmds.forEach((cmd, idx) => {
        const chip = document.createElement('button');
        chip.className = 'chip';
        chip.textContent = labels[idx] || cmd.slice(0, 10);
        chip.title = cmd;
        chip.addEventListener('click', () => send(cmd));
        wrap.appendChild(chip);
      });
    } catch (e) { /* ignore */ }
  }

  function welcome() {
    appendAssistant({
      reply: '你好！我是你的交通仿真助手，所有操作都可以在网页里直接完成。\n\n**你可以这样用：**\n- 在左侧地图框选区域，点 **截图并导入 SUMO** 获取真实路网\n- 在第 2 步手动或让我帮你 **修正路网、增删红绿灯**\n- 在第 3 步点 **大模型均衡分配 OD**，或开启点选手动选起终点\n- 仿真结束后让我 **分析结果、给出优化建议**\n\n有什么想法直接用大白话告诉我就行。',
      steps: [],
    });
  }

  // 清理模型回复里偶尔夹带的内部提示词片段、思考标签与冗长绝对路径
  function cleanReplyText(text) {
    let s = String(text || '');
    s = s.replace(/<think>[\s\S]*?<\/think>/gi, '');
    s = s.replace(/\[当前环境状态\][\s\S]*?(?:\n\s*\n|$)/g, '');
    // 去掉内部规则条款标签引用，如【OD 均衡分配规则】
    s = s.replace(/【[^】\n]{2,24}规则】/g, '');
    // 本地绝对路径只保留文件名，避免一长串路径撑破气泡
    s = s.replace(/`?([A-Za-z]:\\[^\s`<>()，。；\n]+)`?/g, (m, full) => {
      const name = full.split(/[\\/]/).filter(Boolean).pop() || full;
      return '`' + name + '`';
    });
    return s.replace(/\n{3,}/g, '\n\n').trim();
  }

  function inlineMd(raw) {
    const s = esc(raw);
    return s
      .replace(/`([^`\n]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  }

  function mdLite(text) {
    const raw = cleanReplyText(text).replace(/\r\n/g, '\n');
    const lines = raw.split('\n');
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const t = lines[i].trim();
      if (!t) { i++; continue; }
      if (t.startsWith('```')) {
        const buf = [];
        i++;
        while (i < lines.length && !lines[i].trim().startsWith('```')) { buf.push(esc(lines[i])); i++; }
        i++;
        out.push('<pre class="md-pre"><code>' + buf.join('\n') + '</code></pre>');
        continue;
      }
      const hm = t.match(/^(#{1,4})\s+(.+)$/);
      if (hm) { out.push('<div class="md-h">' + inlineMd(hm[2]) + '</div>'); i++; continue; }
      if (/^(-{3,}|\*{3,})$/.test(t)) { out.push('<hr class="md-hr">'); i++; continue; }
      if (t.startsWith('>')) {
        const q = [];
        while (i < lines.length && lines[i].trim().startsWith('>')) { q.push(lines[i].trim().replace(/^>\s?/, '')); i++; }
        out.push('<div class="md-quote">' + inlineMd(q.join(' ')) + '</div>');
        continue;
      }
      if (t.startsWith('|') && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
        const splitRow = (ln) => ln.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((s) => s.trim());
        const heads = splitRow(t);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim().startsWith('|')) { rows.push(splitRow(lines[i])); i++; }
        let html = '<div class="md-table-wrap"><table class="md-table"><thead><tr>' + heads.map((h) => '<th>' + inlineMd(h) + '</th>').join('') + '</tr></thead><tbody>';
        html += rows.map((r) => '<tr>' + r.map((c) => '<td>' + inlineMd(c) + '</td>').join('') + '</tr>').join('');
        out.push(html + '</tbody></table></div>');
        continue;
      }
      if (/^[-*•]\s+/.test(t)) {
        const items = [];
        while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
          items.push('<li>' + inlineMd(lines[i].trim().replace(/^[-*•]\s+/, '')) + '</li>');
          i++;
        }
        out.push('<ul class="md-ul">' + items.join('') + '</ul>');
        continue;
      }
      if (/^\d+[.、)]\s+/.test(t)) {
        const items = [];
        while (i < lines.length && /^\s*\d+[.、)]\s+/.test(lines[i])) {
          items.push('<li>' + inlineMd(lines[i].trim().replace(/^\d+[.、)]\s+/, '')) + '</li>');
          i++;
        }
        out.push('<ol class="md-ol">' + items.join('') + '</ol>');
        continue;
      }
      const buf = [t];
      i++;
      while (i < lines.length) {
        const nt = lines[i].trim();
        if (!nt || /^(?:[-*•]\s|\d+[.、)]\s|#{1,4}\s|>|\||```|-{3,}$)/.test(nt)) break;
        buf.push(nt);
        i++;
      }
      out.push('<p class="md-p">' + inlineMd(buf.join(' ')) + '</p>');
    }
    return out.join('');
  }

  // 用户气泡只展示自然意图，不把内部拼装的提示词/net_path 参数露出来
  function cleanUserDisplay(text, explicit) {
    if (explicit && String(explicit).trim()) return String(explicit).trim();
    let s = String(text || '').trim();
    const tag = s.match(/^【([^】]+)】/);
    if (tag) return tag[1].trim();
    if (s.includes('net_path=') || s.length > 90) {
      s = s.split(/[。\n]/)[0].trim();
      if (s.length > 36) s = s.slice(0, 36) + '…';
    }
    return s;
  }

  function appendUser(text) {
    const box = document.getElementById('chatMessages');
    const div = document.createElement('div');
    div.className = 'msg user';
    div.textContent = text;
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }

  function appendAssistant(data) {
    const box = document.getElementById('chatMessages');
    const div = document.createElement('div');
    div.className = 'msg assistant';
    let html = mdLite(data.reply || data.error || '');
    if (data.steps && data.steps.length) {
      html += `<details class="tool-trace"><summary>MCP 工具调用记录（${data.steps.length} 个）</summary>`;
      data.steps.forEach((s) => {
        const cls = s.ok ? 'tool-ok' : 'tool-fail';
        const mark = s.ok ? '✓' : '✗';
        html += `<div class="tool-item"><span class="${cls}">${mark}</span> ${esc(s.tool)} → ${esc(String(s.summary || '').slice(0, 120))}</div>`;
      });
      html += '</details>';
    }
    div.innerHTML = html;
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }

  async function send(text, displayText) {
    if (sending || !text) return null;
    sending = true;
    const btn = document.getElementById('btnSendChat');
    btn.disabled = true;
    btn.textContent = '处理中…';
    const shownText = cleanUserDisplay(text, displayText);
    appendUser(shownText);
    const box = document.getElementById('chatMessages');
    const loading = document.createElement('div');
    loading.className = 'msg assistant';
    loading.innerHTML = '<span class="md-thinking">正在思考与处理中…</span>';
    box.appendChild(loading);
    box.scrollTop = box.scrollHeight;

    try {
      const r = await api('/api/agent/chat', { method: 'POST', body: { message: text, history } });
      loading.remove();
      appendAssistant(r);
      history.push({ role: 'user', content: shownText });
      history.push({ role: 'assistant', content: cleanReplyText(r.reply || '') });
      if (history.length > 24) history = history.slice(-24);

      document.getElementById('chatModeBadge').textContent = r.mode === 'llm' ? 'LLM 模式' : '本地规则模式';
      const stepNet = r.steps && [...r.steps].reverse().find((st) => st && st.net_path && st.ok)?.net_path;
      const changedNet = r.net_changed ? (r.net_path || stepNet) : stepNet;
      if (changedNet && window.App && App.onNetworkChanged) {
        App.onNetworkChanged(changedNet, { fromChat: true, keepView: true, skipMapAlign: true });
      } else {
        MapPanel.refreshMapState();
      }
      SimPanel.pollStatus();
      ResultsPanel.refreshBadge();

      const hasOdResult = !!(r.od_plan && (r.od_plan.origins || []).length);
      if (hasOdResult) {
        if (window.Pipeline) Pipeline.goto(3);
        if (window.App && App.switchCenterView) App.switchCenterView('net');
      } else if (r.map_focus && r.map_focus.bbox && window.MapPanel && MapPanel.previewArea) {
        if (window.Pipeline) Pipeline.goto(1);
        if (window.App && App.switchCenterView) App.switchCenterView('map');
        setTimeout(() => {
          if (window.MapPanel && MapPanel.previewArea) MapPanel.previewArea(r.map_focus.bbox, r.map_focus.place_name);
        }, 120);
      }

      if (r.open_results_run_id && window.ResultsPanel) {
        ResultsPanel.open(r.open_results_run_id);
      }
      if (r.od_plan && window.OriginPanel && OriginPanel.applyOdPlan) {
        OriginPanel.applyOdPlan(r.od_plan);
      }
      return r;
    } catch (e) {
      loading.remove();
      appendAssistant({ reply: '请求出错：' + e.message, steps: [] });
      return null;
    } finally {
      sending = false;
      btn.disabled = false;
      btn.textContent = '发送';
    }
  }

  function notifyOdResult(r) {
    if (!r) return;
    appendAssistant(r);
    if (r.od_plan && window.OriginPanel && OriginPanel.applyOdPlan) {
      OriginPanel.applyOdPlan(r.od_plan);
    }
  }

  return { init, send, notifyOdResult };
})();
