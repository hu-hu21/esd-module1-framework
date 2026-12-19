const API = window.esd?.apiBase || 'http://127.0.0.1:8720';

document.getElementById('wc-min').onclick = () => window.esd.minimize();
document.getElementById('wc-max').onclick = () => window.esd.maximize();
document.getElementById('wc-close').onclick = () => window.esd.close();

const KB_NAMES = {
  K0: '法律法规与规章', K1: '共用基础标准', K2: '地质专业标准',
  K3: '采矿专业标准', K4: '模板与案例', K5: '甲方私有'
};

async function getJSON(path) {
  const res = await fetch(API + path);
  if (!res.ok) throw new Error(`${path} → ${res.status}`);
  return res.json();
}

function setStatus(text, kind) {
  document.getElementById('llm-label').textContent = text;
  document.getElementById('llm-dot').className = 'dot ' + kind;
}

function setLLM(llm, label) {
  const dot = document.getElementById('llm-dot');
  const txt = document.getElementById('llm-label');
  dot.className = 'dot ' + (llm.ok ? 'ok' : (llm.provider === 'mock' ? 'warn' : 'err'));
  txt.textContent = llm.ok ? label : (llm.detail || '模型未就绪');
  return llm;
}

function renderAgents(agents) {
  const grid = document.getElementById('agent-grid');
  grid.innerHTML = '';
  agents.forEach((a) => {
    const card = document.createElement('div');
    card.className = 'agent-card';
    card.style.setProperty('--card-accent', a.accent);
    card.innerHTML = `
      <div class="ac-head">
        <div class="ac-badge">${(a.short || a.name || '智').slice(0, 2)}</div>
        <h3>${a.name}</h3>
      </div>
      <div class="ac-desc">${a.desc}</div>
      <div class="ac-kbs">
        ${(a.allowed_kbs || []).map((k) => `<span class="kb-chip">${k} ${KB_NAMES[k] || ''}</span>`).join('')}
      </div>
      <button class="ac-open">打开独立窗口</button>
    `;
    card.querySelector('.ac-open').onclick = () => window.esd.openAgent(a);
    grid.appendChild(card);
  });
}

function renderKB(kb) {
  const box = document.getElementById('kb-list');
  const byDomain = kb.stats.by_domain || {};
  box.innerHTML = Object.keys(KB_NAMES).map((k) => `
    <div class="kb-row">
      <span class="kb-code">${k}</span>
      <span class="kb-name">${KB_NAMES[k]}</span>
      <span class="kb-count">${byDomain[k] || 0} 切片</span>
    </div>
  `).join('');
}

function renderRunState(health) {
  const dl = document.getElementById('run-state');
  dl.innerHTML = `
    <dt>运行模式</dt><dd>${health.mode === 'delivery' ? '交付模式（仅本地推理）' : '开发模式'}</dd>
    <dt>推理引擎</dt><dd>${health.llm_label}</dd>
    <dt>知识库</dt><dd>${health.kb.documents} 份文档 / ${health.kb.slices} 条切片</dd>
    <dt>智能体</dt><dd>${health.agents} 个（独立窗口）</dd>
  `;
}

// ---------------- 模型选择 ----------------
const modelSelect = document.getElementById('model-select');
const modelApply = document.getElementById('btn-model-apply');
const modelRefresh = document.getElementById('btn-model-refresh');
const modelHint = document.getElementById('model-hint');
let modelState = { current: '', models: [] };

function setModelHint(text, kind) {
  modelHint.textContent = text;
  modelHint.className = 'model-hint' + (kind ? ' ' + kind : '');
}

function renderModels(data) {
  const currentEl = document.getElementById('model-current');
  if (!data.ok) {
    modelSelect.innerHTML = '<option>Ollama 未连接</option>';
    modelSelect.disabled = true;
    modelApply.disabled = true;
    currentEl.textContent = data.current || '未知';
    setModelHint(data.error || '模型列表读取失败', 'err');
    return;
  }
  const all = data.models || [];
  const allowed = all.filter((m) => m.allowed);
  const blocked = all.filter((m) => !m.allowed);
  modelState = data;
  currentEl.textContent = data.current || '未配置';

  if (!allowed.length) {
    modelSelect.innerHTML = '<option>未安装千问模型</option>';
    modelSelect.disabled = true;
    modelApply.disabled = true;
  } else {
    modelSelect.innerHTML = allowed.map((m) => {
      const bits = [m.name];
      if (m.parameter_size) bits.push(m.parameter_size);
      if (m.quantization) bits.push(m.quantization);
      if (m.size_gb) bits.push(m.size_gb.toFixed(1) + ' GB');
      return `<option value="${m.name}" ${m.name === data.current ? 'selected' : ''}>${bits.join(' · ')}</option>`;
    }).join('');
    modelSelect.disabled = false;
    modelApply.disabled = false;
  }

  const notes = [];
  if (data.warning) notes.push(data.warning);
  if (blocked.length) {
    notes.push('本机另有 ' + blocked.length + ' 个非千问模型不可选：'
      + blocked.map((m) => m.name).join('、'));
  }
  if (!data.warning) notes.push('切换后会在后台重新加载模型，约 10–30 秒。');
  setModelHint(notes.join('　'), data.warning ? 'warn' : '');
}

async function loadModels() {
  modelRefresh.disabled = true;
  try {
    renderModels(await getJSON('/api/models'));
  } catch (e) {
    modelSelect.innerHTML = '<option>模型列表读取失败</option>';
    modelSelect.disabled = true;
    modelApply.disabled = true;
    setModelHint('模型列表读取失败：' + e.message, 'err');
  } finally {
    modelRefresh.disabled = false;
  }
}

async function refreshAfterSwitch() {
  try {
    const health = await getJSON('/api/health');
    setLLM(health.llm, health.llm_label);
    renderRunState(health);
  } catch (e) {
    console.error('health', e);
  }
  await loadModels();
}

modelRefresh.onclick = () => loadModels();

modelApply.onclick = async () => {
  const name = modelSelect.value;
  if (!name) return;
  if (name === modelState.current) {
    setModelHint('当前已经是 ' + name, '');
    return;
  }
  if (!confirm(`切换到 ${name}？\n\n切换会卸载当前模型并在后台重新加载，可能需要 10–30 秒；正在生成的回答会中断。`)) {
    return;
  }
  modelApply.disabled = true;
  modelSelect.disabled = true;
  modelApply.textContent = '切换中…';
  setModelHint('正在切换到 ' + name + ' …', '');
  try {
    const res = await fetch(API + '/api/model', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: name })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    setModelHint('已切换到 ' + data.model + '，后台加载中；加载完成后即可问答。', 'ok');
    setTimeout(refreshAfterSwitch, 1200);
  } catch (e) {
    setModelHint('切换失败：' + e.message, 'err');
    modelSelect.disabled = false;
    modelApply.disabled = false;
  } finally {
    modelApply.textContent = '切换模型';
  }
};

async function waitForBackend(maxTries = 60, interval = 700) {
  for (let i = 0; i < maxTries; i++) {
    try {
      return await getJSON('/api/health');
    } catch (e) {
      setStatus('后端启动中，请稍候…', 'warn');
      await new Promise((r) => setTimeout(r, interval));
    }
  }
  return null;
}

async function loadAll() {
  const health = await waitForBackend();
  if (!health) {
    setStatus('后端未连接，请稍候…', 'err');
    return;
  }
  setLLM(health.llm, health.llm_label);
  renderRunState(health);
  await loadModels();
  try {
    renderKB(await getJSON('/api/kb'));
  } catch (e) {
    console.error('kb', e);
  }
  try {
    renderAgents((await getJSON('/api/agents')).agents);
  } catch (e) {
    console.error('agents', e);
  }
}

document.getElementById('btn-selftest').onclick = async () => {
  const box = document.getElementById('selftest-result');
  box.textContent = '检测中…';
  try {
    const r = await getJSON('/api/selftest/permission');
    box.innerHTML = `<div class="${r.pass ? 'pass' : 'fail'}">${r.pass ? '通过：无越权' : '失败：存在越权'}</div>` +
      r.detail.map((d) =>
        `<div>· ${d.agent_id}：允许 ${d.allowed_kbs.join('/')}，实得 ${d.returned_domains.join('/') || '无'}</div>`
      ).join('') +
      (r.problems.length ? `<div class="fail">${r.problems.join('；')}</div>` : '');
  } catch (e) {
    box.innerHTML = `<div class="fail">自检失败：${e.message}</div>`;
  }
};

loadAll();
