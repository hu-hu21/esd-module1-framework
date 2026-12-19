/**
 * 模块一 · 双专家矿山评审 · 主进程
 *
 * 进程级隔离的落地方式：
 *   启动器窗口(launcher) + 每个智能体一个独立 BrowserWindow，
 *   各自带独立 session partition（persist:agent-xxx）与独立 preload，
 *   窗口之间不共享 localStorage / cookie / 上下文。
 *
 * 后端 FastAPI 由主进程托管（spawn Python），随应用启停。
 */
const { app, BrowserWindow, ipcMain, shell, Menu } = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const os = require('node:os');
const { spawn } = require('node:child_process');

const isDev = process.argv.includes('--dev');
const ROOT = path.join(__dirname, '..');
const API_PORT = Number(process.env.ESD_PORT || 8720);
const API_BASE = `http://127.0.0.1:${API_PORT}`;

// ---------------- 永久日志 ----------------
// 主进程日志写到 <ROOT>/logs/main-YYYYMMDD.log，追加写入，历史文件永不删除。
const LOG_DIR = process.env.ESD_LOG_DIR || path.join(ROOT, 'logs');
try { fs.mkdirSync(LOG_DIR, { recursive: true }); } catch (_) {}

const pad2 = (n) => String(n).padStart(2, '0');
function logFilePath(d) {
  return path.join(LOG_DIR, `main-${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}.log`);
}
function writeLog(level, message) {
  const d = new Date();
  const ts = `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ` +
             `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}.` +
             String(d.getMilliseconds()).padStart(3, '0');
  try {
    fs.appendFileSync(logFilePath(d), `${ts} [${level}] ${message}\n`, 'utf8');
  } catch (_) { /* 日志失败不影响主流程 */ }
}

function fmtLogArg(a) {
  if (typeof a === 'string') return a;
  if (a instanceof Error) return a.stack || a.message;
  try { return JSON.stringify(a); } catch (_) { return String(a); }
}

const nativeConsole = {
  log: console.log.bind(console),
  warn: console.warn.bind(console),
  error: console.error.bind(console)
};
console.log = (...args) => { writeLog('INFO', args.map(fmtLogArg).join(' ')); nativeConsole.log(...args); };
console.warn = (...args) => { writeLog('WARN', args.map(fmtLogArg).join(' ')); nativeConsole.warn(...args); };
console.error = (...args) => { writeLog('ERROR', args.map(fmtLogArg).join(' ')); nativeConsole.error(...args); };

process.on('uncaughtException', (err) => {
  writeLog('FATAL', err && err.stack ? err.stack : String(err));
});
process.on('unhandledRejection', (reason) => {
  writeLog('ERROR', 'unhandledRejection: ' + fmtLogArg(reason));
});

console.log(`[app] 启动 v${app.getVersion()} electron=${process.versions.electron} node=${process.versions.node} platform=${process.platform} dev=${isDev}`);
console.log(`[app] ROOT=${ROOT}`);
console.log(`[app] LOG_DIR=${LOG_DIR}`);

// ---------------- 模型档位 ----------------
// 选择优先级：环境变量 LLM_MODEL > 用户在界面里保存的选择 > 按内存自动选择。
// 30B-A3B 激活参数只有 3.3B，16GB 内存 + 8GB 显存可运行，但建议 32GB。
const MODEL_30B = 'qwen3:30b-a3b-instruct-2507-q4_K_M';
const MODEL_14B = 'qwen2.5:14b';
const ramGB = os.totalmem() / (1024 ** 3);
process.env.ESD_RAM_GB = ramGB.toFixed(1);

function readModelChoice() {
  const p = path.join(ROOT, 'data', 'model-choice.json');
  try {
    const obj = JSON.parse(fs.readFileSync(p, 'utf8'));
    const model = obj && typeof obj.model === 'string' ? obj.model.trim() : '';
    return model;
  } catch (_) {
    return '';
  }
}

if (!process.env.LLM_MODEL) {
  const saved = readModelChoice();
  if (saved) {
    process.env.LLM_MODEL = saved;
    console.log(`[model] 使用界面保存的选择 ${saved}`);
  } else {
    process.env.LLM_MODEL = ramGB >= 15 ? MODEL_30B : MODEL_14B;
    console.log(`[model] 总内存 ${ramGB.toFixed(1)} GB，自动选择 ${process.env.LLM_MODEL}`);
  }
} else {
  console.log(`[model] 环境变量指定 ${process.env.LLM_MODEL}`);
}
if (process.env.LLM_MODEL === MODEL_30B && ramGB < 32) {
  console.warn(`[model] 30B 模型建议 32 GB 内存，当前 ${ramGB.toFixed(1)} GB，`
    + '权重会部分走硬盘换页，问答耗时可能超过 30 秒。');
}

let launcher = null;
const agentWindows = new Map();
let backendProc = null;

// ---------------- 后端托管 ----------------
function startBackend() {
  // 优先使用随包分发的嵌入式 Python；不存在时回退系统 python
  const bundledPy = path.join(ROOT, 'python-embed', 'python.exe');
  const py = process.env.ESD_PYTHON || (fs.existsSync(bundledPy) ? bundledPy : 'python');
  const script = path.join(ROOT, 'app', 'server.py');
  console.log(`[backend] spawn ${py} ${script} port=${API_PORT}`);
  backendProc = spawn(py, [script], {
    cwd: ROOT,
    env: { ...process.env, ESD_PORT: String(API_PORT), PYTHONIOENCODING: 'utf-8' },
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true
  });
  backendProc.on('spawn', () => console.log(`[backend] pid=${backendProc && backendProc.pid}`));
  backendProc.on('error', (err) => console.error('[backend] spawn failed', err));
  backendProc.stdout.on('data', (d) => {
    const text = String(d).replace(/\s+$/, '');
    if (text) console.log('[backend] ' + text);
  });
  backendProc.stderr.on('data', (d) => {
    const text = String(d).replace(/\s+$/, '');
    if (!text) return;
    // uvicorn 的 INFO 也走 stderr，按内容判断真实级别，避免全部误标为 ERROR
    if (/Traceback|\[(ERROR|CRITICAL)\]/.test(text)) {
      console.error('[backend] ' + text);
    } else if (/Warning|\[WARNING\]/.test(text)) {
      console.warn('[backend] ' + text);
    } else {
      console.log('[backend] ' + text);
    }
  });
  backendProc.on('exit', (code, signal) => {
    console.log(`[backend] exited code=${code} signal=${signal}`);
    backendProc = null;
  });
}

function stopBackend() {
  if (backendProc && !backendProc.killed) {
    console.log(`[backend] stopping pid=${backendProc.pid}`);
    try {
      if (process.platform === 'win32') {
        spawn('taskkill', ['/pid', String(backendProc.pid), '/f', '/t']);
      } else {
        backendProc.kill('SIGTERM');
      }
    } catch (e) {
      console.error('stop backend failed', e);
    }
    backendProc = null;
  }
}

// ---------------- 渲染进程日志 ----------------
function attachRendererLogging(win, label) {
  const wc = win.webContents;
  wc.on('console-message', (...args) => {
    let level, message, line, source;
    if (args[1] && typeof args[1] === 'object') {
      // Electron 新版：console-message(event, details)
      level = args[1].level;
      message = args[1].message;
      line = args[1].lineNumber;
      source = args[1].sourceId;
    } else {
      // 旧版：console-message(event, level, message, line, sourceId)
      level = args[1];
      message = args[2];
      line = args[3];
      source = args[4];
    }
    const lv = (level === 3 || level === 'error') ? 'ERROR'
      : (level === 2 || level === 'warning') ? 'WARN' : 'INFO';
    writeLog(lv, `[renderer:${label}] ${message}${source ? ` (${source}:${line})` : ''}`);
  });
  wc.on('did-fail-load', (_e, code, desc, url) => {
    writeLog('ERROR', `[renderer:${label}] did-fail-load ${code} ${desc} ${url}`);
  });
  wc.on('render-process-gone', (_e, details) => {
    writeLog('ERROR', `[renderer:${label}] render-process-gone ${details.reason} exitCode=${details.exitCode}`);
  });
  wc.on('unresponsive', () => writeLog('WARN', `[renderer:${label}] unresponsive`));
}

// ---------------- 窗口 ----------------
function createLauncher() {
  launcher = new BrowserWindow({
    width: 1080,
    height: 760,
    minWidth: 900,
    minHeight: 620,
    show: false,
    backgroundColor: '#0b0d12',
    title: 'ESD 桌面 APP · 矿山矿业智能体群',
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      additionalArguments: [`--esd-api=${API_BASE}`]
    }
  });

  launcher.loadFile(path.join(ROOT, 'renderer', 'launcher.html'));
  attachRendererLogging(launcher, 'launcher');
  launcher.once('ready-to-show', () => {
    launcher.show();
    console.log('[window] launcher shown');
    if (isDev) launcher.webContents.openDevTools({ mode: 'detach' });
  });
  launcher.on('closed', () => {
    console.log('[window] launcher closed');
    launcher = null;
  });
}

function createAgentWindow(agent) {
  const aid = agent.agent_id;
  if (agentWindows.has(aid)) {
    const w = agentWindows.get(aid);
    if (!w.isDestroyed()) {
      w.focus();
      return w;
    }
    agentWindows.delete(aid);
  }

  const win = new BrowserWindow({
    width: 1180,
    height: 860,
    minWidth: 880,
    minHeight: 600,
    show: false,
    backgroundColor: '#0b0d12',
    title: agent.name,
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      // 每个智能体独立分区：上下文、存储、cookie 全部隔离
      partition: `persist:${aid}`,
      additionalArguments: [
        `--esd-api=${API_BASE}`,
        `--esd-agent=${aid}`,
        `--esd-accent=${(agent.accent || '#5ea8f0').replace('#', '')}`
      ]
    }
  });

  win.loadFile(path.join(ROOT, 'renderer', 'agent.html'));
  attachRendererLogging(win, aid);
  console.log(`[window] agent window opened ${aid} (${agent.name})`);
  win.once('ready-to-show', () => {
    win.show();
    if (isDev) win.webContents.openDevTools({ mode: 'detach' });
  });
  win.on('closed', () => {
    console.log(`[window] agent window closed ${aid}`);
    agentWindows.delete(aid);
  });
  agentWindows.set(aid, win);
  return win;
}

function broadcast(channel, payload) {
  BrowserWindow.getAllWindows().forEach((w) => {
    if (!w.isDestroyed()) w.webContents.send(channel, payload);
  });
}

// ---------------- IPC ----------------
ipcMain.handle('app:info', () => ({
  version: app.getVersion(),
  electron: process.versions.electron,
  chrome: process.versions.chrome,
  node: process.versions.node,
  platform: process.platform,
  apiBase: API_BASE,
  mode: process.env.ESD_RUNTIME_MODE || 'dev'
}));

ipcMain.handle('agent:open', (_e, agent) => {
  createAgentWindow(agent);
  return { ok: true };
});

ipcMain.handle('agent:close', (_e, agentId) => {
  const w = agentWindows.get(agentId);
  if (w && !w.isDestroyed()) w.close();
  return { ok: true };
});

ipcMain.handle('window:minimize', (e) => {
  BrowserWindow.fromWebContents(e.sender)?.minimize();
});

ipcMain.handle('window:maximize', (e) => {
  const w = BrowserWindow.fromWebContents(e.sender);
  if (!w) return;
  w.isMaximized() ? w.unmaximize() : w.maximize();
});

ipcMain.handle('window:close', (e) => {
  BrowserWindow.fromWebContents(e.sender)?.close();
});

ipcMain.handle('shell:openExternal', (_e, url) => {
  if (/^https?:\/\//i.test(url)) shell.openExternal(url);
});

ipcMain.handle('menu:app', () => {
  const m = Menu.buildFromTemplate([
    { label: '关于', click: () => broadcast('app:about', { version: app.getVersion() }) }
  ]);
  m.popup();
});

// ---------------- 生命周期 ----------------
app.whenReady().then(() => {
  console.log('[app] ready');
  if (!process.env.ESD_NO_BACKEND) startBackend();
  createLauncher();
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createLauncher();
  });
});

app.on('child-process-gone', (_e, details) => {
  console.error(`[app] child-process-gone type=${details.type} reason=${details.reason} exitCode=${details.exitCode}`);
});

app.on('window-all-closed', () => {
  console.log('[app] window-all-closed');
  stopBackend();
  if (process.platform !== 'darwin') app.quit();
});

app.on('before-quit', () => {
  console.log('[app] before-quit');
  stopBackend();
});

app.on('quit', (_e, code) => {
  writeLog('INFO', `[app] quit code=${code}`);
});

process.on('exit', (code) => {
  stopBackend();
  writeLog('INFO', `[process] exit code=${code}`);
});
