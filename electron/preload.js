const { contextBridge, ipcRenderer } = require('electron');

function argValue(prefix) {
  const hit = process.argv.find((a) => a.startsWith(prefix));
  return hit ? hit.slice(prefix.length) : '';
}

contextBridge.exposeInMainWorld('esd', {
  apiBase: argValue('--esd-api='),
  agentId: argValue('--esd-agent='),
  accent: argValue('--esd-accent='),
  info: () => ipcRenderer.invoke('app:info'),
  openAgent: (agent) => ipcRenderer.invoke('agent:open', agent),
  closeAgent: (id) => ipcRenderer.invoke('agent:close', id),
  minimize: () => ipcRenderer.invoke('window:minimize'),
  maximize: () => ipcRenderer.invoke('window:maximize'),
  close: () => ipcRenderer.invoke('window:close'),
  openExternal: (url) => ipcRenderer.invoke('shell:openExternal', url)
});
