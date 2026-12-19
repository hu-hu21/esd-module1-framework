const API = window.esd?.apiBase || 'http://127.0.0.1:8720';
const AGENT_ID = window.esd?.agentId || new URLSearchParams(location.search).get('agent') || '';
const ACCENT = '#' + (window.esd?.accent || '5ea8f0');

document.documentElement.style.setProperty('--accent', ACCENT);

const el = (id) => document.getElementById(id);
const scroll = el('chat-scroll');
const input = el('input');
const btnSend = el('btn-send');
const btnStop = el('btn-stop');
const sourceScroll = el('source-scroll');

let spec = null;
let controller = null;
let sessionId = 'w-' + Date.now().toString(36);

el('wc-min').onclick = () => window.esd.minimize();
el('wc-max').onclick = () => window.esd.maximize();
el('wc-close').onclick = () => window.esd.close();

// ---------------- 轻量 markdown 渲染（不引外部依赖） ----------------
function escapeHtml(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function renderMarkdown(raw) {
  const lines = escapeHtml(raw).split('\n');
  let html = '';
  let inList = false;
  let tableBuf = [];

  const flushList = () => { if (inList) { html += '</ul>'; inList = false; } };
  const flushTable = () => {
    if (!tableBuf.length) return;
    const rows = tableBuf.filter((r) => !/^\|[\s\-:|]+\|$/.test(r));
    const cells = rows.map((r) => r.replace(/^\||\|$/g, '').split('|').map((c) => c.trim()));
    if (cells.length) {
      html += '<table style="width:100%;border-collapse:collapse;font-size:11.5px;margin:6px 0">';
      cells.forEach((row, i) => {
        html += '<tr>';
        row.forEach((c) => {
          const tag = i === 0 ? 'th' : 'td';
          const style = 'border:1px solid #242b38;padding:4px 7px;text-align:left;' +
            (i === 0 ? 'color:#9aa5b8;font-weight:600;' : '');
          html += `<${tag} style="${style}">${c}</${tag}>`;
        });
        html += '</tr>';
      });
      html += '</table>';
    }
    tableBuf = [];
  };

  for (const line of lines) {
    if (/^\s*\|.*\|\s*$/.test(line)) { flushList(); tableBuf.push(line.trim()); continue; }
    flushTable();

    if (/^#{1,6}\s+/.test(line)) {
      flushList();
      html += `<h3>${line.replace(/^#{1,6}\s+/, '')}</h3>`;
    } else if (/^\s*[-*·]\s+/.test(line)) {
      if (!inList) { html += '<ul>'; inList = true; }
      html += `<li>${inline(line.replace(/^\s*[-*·]\s+/, ''))}</li>`;
    } else if (/^\s*\d+[.、]\s+/.test(line)) {
      if (!inList) { html += '<ul>'; inList = true; }
      html += `<li>${inline(line.replace(/^\s*\d+[.、]\s+/, ''))}</li>`;
    } else if (line.trim() === '') {
      flushList();
    } else {
      flushList();
      html += `<p>${inline(line)}</p>`;
    }
  }
  flushList();
  flushTable();
  return html;
}

function inline(s) {
  return s
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`(.+?)`/g, '<code>$1</code>')
    .replace(/【([^】]+)】/g, '<span class="cite-token">【$1】</span>')
    .replace(/《([^》]+)》/g, '《<span class="cite-token">$1</span>》');
}

// ---------------- 消息渲染 ----------------
function addUserMsg(text) {
  el('empty-state')?.classList.add('hidden');
  const div = document.createElement('div');
  div.className = 'msg user';
  div.innerHTML = `<div class="avatar">我</div><div class="bubble"></div>`;
  div.querySelector('.bubble').textContent = text;
  scroll.appendChild(div);
  scrollToBottom();
}

function addAssistantMsg() {
  const div = document.createElement('div');
  div.className = 'msg assistant';
  div.innerHTML = `<div class="avatar">${(spec?.short || 'AI').slice(0, 1)}</div>
    <div class="bubble"><span class="cursor-blink"></span></div>`;
  scroll.appendChild(div);
  scrollToBottom();
  return {
    root: div,
    bubble: div.querySelector('.bubble'),
    setText(t) {
      this.bubble.innerHTML = renderMarkdown(t) + '<span class="cursor-blink"></span>';
      scrollToBottom();
    },
    finalize(nodes = '') {
      this.bubble.innerHTML = renderMarkdown(this.raw || '') + nodes;
      scrollToBottom();
    },
    raw: ''
  };
}

function scrollToBottom() {
  scroll.scrollTop = scroll.scrollHeight;
}

// ---------------- 依据面板 ----------------
function renderSources(sources) {
  el('source-count').textContent = `${sources.length} 条`;
  if (!sources.length) {
    sourceScroll.innerHTML = '<div class="source-empty">本次未召回任何切片</div>';
    return;
  }
  sourceScroll.innerHTML = '';
  sources.forEach((s) => {
    const item = document.createElement('div');
    item.className = 'source-item';
    item.innerHTML = `
      <div class="si-top">
        <span class="si-kb">${s.domain} ${s.kb_label}</span>
      </div>
      <div class="si-std">${s.std_no}</div>
      <div class="si-clause">${s.std_name} · ${s.clause}</div>
      <div class="si-body">${escapeHtml(s.excerpt)}</div>
      <button class="si-more">展开原文</button>
    `;
    const more = item.querySelector('.si-more');
    more.onclick = () => {
      item.classList.toggle('expanded');
      more.textContent = item.classList.contains('expanded') ? '收起' : '展开原文';
    };
    sourceScroll.appendChild(item);
  });
}

// ---------------- 发送 ----------------
async function send() {
  const q = input.value.trim();
  if (!q || controller) return;

  addUserMsg(q);
  input.value = '';
  autoGrow();
  btnSend.disabled = true;
  btnStop.classList.remove('hidden');

  const msg = addAssistantMsg();
  controller = new AbortController();
  let full = '';
  let stagedFor = '';

  try {
    const res = await fetch(API + '/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ agent_id: AGENT_ID, session_id: sessionId, question: q }),
      signal: controller.signal
    });
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buf = '';

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split('\n\n');
      buf = parts.pop() || '';

      for (const part of parts) {
        const line = part.split('\n').find((l) => l.startsWith('data: '));
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line.slice(6)); } catch { continue; }

        if (ev.type === 'meta') {
          renderSources(ev.sources || []);
        } else if (ev.type === 'stage') {
          full += `\n\n--- ${ev.name} ---\n\n`;
          msg.setText(full);
        } else if (ev.type === 'delta') {
          full += ev.text;
          msg.setText(full);
        } else if (ev.type === 'done') {
          msg.raw = full;
          msg.finalize(noteHtml(ev));
        } else if (ev.type === 'error') {
          msg.raw = full + `\n\n> 生成中断：${ev.message}`;
          msg.finalize();
        }
      }
    }
    if (!msg.raw) { msg.raw = full || '（未收到内容）'; msg.finalize(); }
  } catch (e) {
    if (e.name === 'AbortError') {
      msg.raw = full + '\n\n> 已停止生成';
      msg.finalize();
    } else {
      msg.raw = `请求失败：${e.message}\n\n请确认后端服务已启动（python app/server.py）。`;
      msg.finalize();
    }
  } finally {
    controller = null;
    btnSend.disabled = false;
    btnStop.classList.add('hidden');
  }
}

function noteHtml(done) {
  const bits = [];
  if (done.blocked === 'no_evidence') {
    bits.push('<span class="warn">检索未命中，已按规则拒答，未交由模型自由发挥</span>');
  }
  const cites = done.citations || [];
  if (cites.length) {
    bits.push(`已核验引用 ${cites.length} 条：` +
      cites.map((c) => `${c.std_no} ${c.clause}`).join('；'));
  }
  const dropped = done.dropped_citations || [];
  if (dropped.length) {
    bits.push(`<span class="warn">剔除不实引用 ${dropped.length} 条：` +
      dropped.map((d) => `${d.std} ${d.clause}`).join('；') + '</span>');
  }
  if (done.elapsed) bits.push(`耗时 ${done.elapsed}s`);
  if (!bits.length) return '';
  return `<div class="msg-note">${bits.join(' · ')}</div>`;
}

// ---------------- 初始化 ----------------
function autoGrow() {
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 150) + 'px';
}

input.addEventListener('input', autoGrow);
input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
});
btnSend.onclick = send;
btnStop.onclick = () => { if (controller) controller.abort(); };

async function init() {
  try {
    const res = await fetch(API + `/api/agents/${AGENT_ID}`);
    spec = await res.json();
    el('ah-name').textContent = spec.name;
    el('ah-desc').textContent = spec.desc;
    el('ah-badge').textContent = (spec.short || spec.name || '智').slice(0, 1);
    el('pkb-badge').textContent =
      `权限域 ${spec.allowed_kbs.join(' / ')}`;
    el('es-title').textContent = `${spec.name} · 独立会话`;
    el('es-desc').textContent =
      `本窗口只检索 ${spec.allowed_kb_labels.join('、')}，` +
      `其他知识库在本窗口内不可见。会话与其它智能体完全隔离。`;
    el('examples').innerHTML = (spec.examples || []).map(
      (q) => `<button class="example-chip">${q}</button>`).join('');
    el('examples').querySelectorAll('.example-chip').forEach((b) => {
      b.onclick = () => { input.value = b.textContent; autoGrow(); input.focus(); };
    });
    document.title = spec.name;

    const health = await (await fetch(API + '/api/health')).json();
    el('ah-dot').className = 'dot ' + (health.llm.ok ? 'ok' : 'warn');
    el('composer-hint').textContent = health.llm.ok
      ? `本地推理 · ${health.llm.model} · 仅依据权限内知识库`
      : `模型未就绪：${health.llm.detail || '请启动 Ollama'}`;
  } catch (e) {
    el('ah-desc').textContent = '后端未连接，请先启动服务（python app/server.py）';
  }
}

init();
