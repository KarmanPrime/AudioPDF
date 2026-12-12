const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('audiopdf', {
  getVersion: () => ipcRenderer.invoke('app:version'),
  defaultOutputPath: (inputPath, format) => ipcRenderer.invoke('path:defaultOutput', inputPath, format),
  selectInput: () => ipcRenderer.invoke('dialog:selectInput'),
  selectOutput: (inputPath, format, currentOutput) =>
    ipcRenderer.invoke('dialog:selectOutput', inputPath, format, currentOutput),
  startConversion: (opts) => ipcRenderer.invoke('conversion:start', opts),
  cancelConversion: () => ipcRenderer.invoke('conversion:cancel'),
  checkResume: (opts) => ipcRenderer.invoke('conversion:checkResume', opts),
  clearResume: (opts) => ipcRenderer.invoke('conversion:clearResume', opts),
  openFolder: (filePath) => ipcRenderer.invoke('shell:openFolder', filePath),
  listVoices: () => ipcRenderer.invoke('voices:list'),
  downloadVoice: (voiceId) => ipcRenderer.invoke('voices:download', voiceId),
  onVoiceDownloadProgress: (cb) => {
    const listener = (_e, payload) => cb(payload);
    ipcRenderer.on('voice:downloadProgress', listener);
    return () => ipcRenderer.removeListener('voice:downloadProgress', listener);
  },
  previewVoice: (opts) => ipcRenderer.invoke('preview:voice', opts),
  onConversionEvent: (cb) => {
    const listener = (_e, payload) => cb(payload);
    ipcRenderer.on('conversion:event', listener);
    return () => ipcRenderer.removeListener('conversion:event', listener);
  },
  // Electron >=32 removed File.path; webUtils is the supported replacement (drag & drop)
  getPathForFile: (file) => webUtils.getPathForFile(file),
});
