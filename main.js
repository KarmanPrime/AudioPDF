const { app, BrowserWindow, dialog, ipcMain, shell } = require('electron');
const path = require('path');
const fs = require('fs');
const crypto = require('crypto');
const { pathToFileURL } = require('url');
const { spawn } = require('child_process');

let win = null;
let conversion = null; // { child, cancelled, jobDir }
let previewChild = null;
let activeDownload = null; // { voiceId, controller }
const previewFiles = new Set();

function firstExisting(candidates) {
  return candidates.find((p) => fs.existsSync(p)) || candidates[0];
}

function backendExe() {
  const candidates = app.isPackaged
    ? [
        path.join(process.resourcesPath, 'backend', 'AudioPDFBackend.exe'),
        path.join(process.resourcesPath, 'backend-dist', 'AudioPDFBackend', 'AudioPDFBackend.exe'),
      ]
    : [
        path.join(__dirname, 'backend-dist', 'AudioPDFBackend', 'AudioPDFBackend.exe'),
        path.join(__dirname, 'backend', 'AudioPDFBackend.exe'),
      ];
  return firstExisting(candidates);
}

function bundledVoicesDir() {
  return app.isPackaged
    ? path.join(process.resourcesPath, 'voices')
    : path.join(__dirname, 'voices');
}

function userVoicesDir() {
  return path.join(app.getPath('userData'), 'voices');
}

function jobsRootDir() {
  return path.join(app.getPath('userData'), 'jobs');
}

let catalogCache = null;
function loadCatalog() {
  if (catalogCache) return catalogCache;
  try {
    catalogCache = JSON.parse(fs.readFileSync(path.join(bundledVoicesDir(), 'catalog.json'), 'utf8'));
  } catch (_) {
    catalogCache = [{
      id: 'en_US-lessac-medium',
      label: 'Lessac · US · medium',
      file: 'en_US-lessac-medium.onnx',
      bundled: true,
      num_speakers: 1,
      speakers: [],
    }];
  }
  return catalogCache;
}

function voiceFilesExistIn(dir, file) {
  const onnx = path.join(dir, file);
  const cfg = onnx + '.json';
  return fs.existsSync(onnx) && fs.existsSync(cfg) ? onnx : null;
}

function voicePathFor(voiceId) {
  const catalog = loadCatalog();
  const entry = catalog.find((v) => v.id === voiceId)
    || catalog.find((v) => v.id === 'en_US-lessac-medium')
    || catalog[0];
  if (!entry) return null;
  return (
    voiceFilesExistIn(bundledVoicesDir(), entry.file)
    || voiceFilesExistIn(userVoicesDir(), entry.file)
    || null
  );
}

function enrichedCatalog() {
  return loadCatalog().map((v) => ({
    ...v,
    installed: Boolean(
      voiceFilesExistIn(bundledVoicesDir(), v.file)
      || voiceFilesExistIn(userVoicesDir(), v.file)
    ),
  }));
}

function ffmpegPath() {
  const candidates = app.isPackaged
    ? [path.join(process.resourcesPath, 'ffmpeg', 'ffmpeg.exe')]
    : [path.join(__dirname, 'resources', 'ffmpeg', 'ffmpeg.exe')];
  return candidates.find((p) => fs.existsSync(p)) || null;
}

function computeJobDir({ input, voiceId, speakerId, speed }) {
  let sig = String(input || '');
  try {
    const st = fs.statSync(input);
    sig += `|${st.size}|${Math.floor(st.mtimeMs)}`;
  } catch (_) {}
  const spd = Number(speed || 1.0).toFixed(2);
  const hash = crypto
    .createHash('sha256')
    .update(`${sig}|${voiceId || ''}|${Number(speakerId) || 0}|${spd}`)
    .digest('hex')
    .slice(0, 16);
  return path.join(jobsRootDir(), hash);
}

function inspectJobDir(jobDir) {
  if (!fs.existsSync(jobDir)) return { hasResume: false, completedChapters: 0, totalChapters: 0 };
  const manifestPath = path.join(jobDir, 'manifest.json');
  if (!fs.existsSync(manifestPath)) return { hasResume: false, completedChapters: 0, totalChapters: 0 };
  try {
    const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
    const chapters = manifest.chapters || {};
    const total = Object.keys(chapters).length;
    let completed = 0;
    for (const ci of Object.keys(chapters)) {
      const wav = path.join(jobDir, `chapter_${String(Number(ci)).padStart(4, '0')}.wav`);
      if (fs.existsSync(wav) && fs.statSync(wav).size > 44) completed++;
    }
    return { hasResume: completed > 0 && total > 0, completedChapters: completed, totalChapters: total };
  } catch (_) {
    return { hasResume: false, completedChapters: 0, totalChapters: 0 };
  }
}

function cleanupPartFiles(dir) {
  if (!dir || !fs.existsSync(dir)) return;
  try {
    for (const name of fs.readdirSync(dir)) {
      if (name.endsWith('.part') || name.endsWith('.tmp')) {
        try { fs.unlinkSync(path.join(dir, name)); } catch (_) {}
      }
    }
  } catch (_) {}
}

function pruneOldJobs(maxAgeDays = 7) {
  const root = jobsRootDir();
  if (!fs.existsSync(root)) return;
  const cutoff = Date.now() - maxAgeDays * 86400 * 1000;
  try {
    for (const entry of fs.readdirSync(root)) {
      const full = path.join(root, entry);
      try {
        const st = fs.statSync(full);
        if (st.isDirectory() && st.mtimeMs < cutoff) {
          fs.rmSync(full, { recursive: true, force: true });
        }
      } catch (_) {}
    }
  } catch (_) {}
}

function cleanupPreviewFiles(keepPath = null) {
  for (const p of Array.from(previewFiles)) {
    if (p === keepPath) continue;
    try { if (fs.existsSync(p)) fs.unlinkSync(p); } catch (_) {}
    previewFiles.delete(p);
  }
}

function createWindow() {
  const iconFile = path.join(__dirname, 'renderer', 'assets', 'icon.ico');
  win = new BrowserWindow({
    width: 940,
    height: 790,
    minWidth: 780,
    minHeight: 640,
    autoHideMenuBar: true,
    title: 'AudioPDF',
    icon: fs.existsSync(iconFile) ? iconFile : undefined,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  win.loadFile(path.join(__dirname, 'renderer', 'index.html'));
}

if (process.platform === 'win32') {
  app.setAppUserModelId('com.audiopdf.app');
}

app.whenReady().then(() => {
  pruneOldJobs(7);
  createWindow();
});

function cleanupAllProcesses() {
  if (conversion) killConversion();
  if (previewChild) {
    try { previewChild.kill(); } catch (_) {}
    previewChild = null;
  }
  if (activeDownload) {
    try { activeDownload.controller.abort(); } catch (_) {}
    activeDownload = null;
  }
  cleanupPreviewFiles(null);
}

app.on('before-quit', cleanupAllProcesses);
app.on('window-all-closed', () => {
  cleanupAllProcesses();
  if (process.platform !== 'darwin') app.quit();
});
app.on('activate', () => {
  if (BrowserWindow.getAllWindows().length === 0) createWindow();
});

// ---------- Helpers ----------
function sendEvent(payload) {
  if (win && !win.isDestroyed()) win.webContents.send('conversion:event', payload);
}

function sendDownloadProgress(payload) {
  if (win && !win.isDestroyed()) win.webContents.send('voice:downloadProgress', payload);
}

function killConversion() {
  if (!conversion || !conversion.child) return;
  conversion.cancelled = true;
  const pid = conversion.child.pid;
  try {
    // /T kills the child tree (parallel workers + ffmpeg grandchildren on Windows)
    spawn('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true });
  } catch (_) {
    try { conversion.child.kill(); } catch (_) {}
  }
}

async function downloadFileTo(url, destPath, { expectedSha256 = null, onProgress = null, signal = null } = {}) {
  fs.mkdirSync(path.dirname(destPath), { recursive: true });
  const partPath = destPath + '.part';
  const res = await fetch(url, { redirect: 'follow', signal });
  if (!res.ok) throw new Error(`HTTP ${res.status} downloading ${path.basename(destPath)}`);
  const total = Number(res.headers.get('content-length')) || 0;
  const hash = expectedSha256 ? crypto.createHash('sha256') : null;
  const out = fs.createWriteStream(partPath);
  let received = 0;

  try {
    const reader = res.body.getReader();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const buf = Buffer.from(value);
      received += buf.length;
      if (hash) hash.update(buf);
      if (!out.write(buf)) {
        await new Promise((resolve) => out.once('drain', resolve));
      }
      if (onProgress) onProgress(received, total);
    }
    await new Promise((resolve, reject) => {
      out.on('finish', resolve);
      out.on('error', reject);
      out.end();
    });

    if (expectedSha256) {
      const actual = hash.digest('hex');
      if (actual.toLowerCase() !== expectedSha256.toLowerCase()) {
        throw new Error(`Checksum mismatch for ${path.basename(destPath)}`);
      }
    }
    fs.renameSync(partPath, destPath);
  } catch (err) {
    try { out.destroy(); } catch (_) {}
    try { if (fs.existsSync(partPath)) fs.unlinkSync(partPath); } catch (_) {}
    throw err;
  }
}

// ---------- IPC ----------
ipcMain.handle('app:version', async () => app.getVersion());

ipcMain.handle('path:defaultOutput', async (_e, inputPath, format) => {
  if (!inputPath) return null;
  const dir = path.dirname(inputPath);
  const stem = path.basename(inputPath).replace(/\.[^.]+$/, '');
  return path.join(dir, `${stem}.${format || 'm4b'}`);
});

ipcMain.handle('dialog:selectInput', async () => {
  const res = await dialog.showOpenDialog(win, {
    title: 'Choose a book',
    properties: ['openFile'],
    filters: [
      { name: 'Books (PDF, EPUB)', extensions: ['pdf', 'epub'] },
      { name: 'PDF', extensions: ['pdf'] },
      { name: 'EPUB', extensions: ['epub'] },
    ],
  });
  return res.canceled ? null : res.filePaths[0];
});

ipcMain.handle('dialog:selectOutput', async (_e, inputPath, format, currentOutput) => {
  let defaultPath = `audiobook.${format}`;
  if (currentOutput) {
    defaultPath = currentOutput.replace(/\.[^.]+$/, '') + '.' + format;
  } else if (inputPath) {
    defaultPath = path.join(
      path.dirname(inputPath),
      path.basename(inputPath).replace(/\.[^.]+$/, '') + '.' + format
    );
  }
  const res = await dialog.showSaveDialog(win, {
    title: 'Save audiobook as',
    defaultPath,
    filters: [{ name: format.toUpperCase(), extensions: [format] }],
  });
  return res.canceled ? null : res.filePath;
});

ipcMain.handle('shell:openFolder', async (_e, filePath) => {
  if (filePath && fs.existsSync(filePath)) shell.showItemInFolder(filePath);
});

ipcMain.handle('voices:list', async () => enrichedCatalog());

ipcMain.handle('voices:download', async (_e, voiceId) => {
  if (activeDownload) {
    return { ok: false, message: 'Another voice download is already in progress.' };
  }
  const entry = loadCatalog().find((v) => v.id === voiceId);
  if (!entry) return { ok: false, message: `Unknown voice: ${voiceId}` };
  if (voicePathFor(voiceId)) {
    return { ok: true, voices: enrichedCatalog() };
  }
  if (!entry.onnx_url || !entry.json_url) {
    return { ok: false, message: 'Download URL missing in voice catalog.' };
  }

  const controller = new AbortController();
  activeDownload = { voiceId, controller };
  const destDir = userVoicesDir();
  const onnxDest = path.join(destDir, entry.file);
  const jsonDest = onnxDest + '.json';

  try {
    sendDownloadProgress({ voiceId, percent: 1, received: 0, total: entry.size_bytes || 0 });
    await downloadFileTo(entry.json_url, jsonDest, { signal: controller.signal });
    await downloadFileTo(entry.onnx_url, onnxDest, {
      expectedSha256: entry.sha256 || null,
      signal: controller.signal,
      onProgress: (received, total) => {
        const denom = total || entry.size_bytes || 0;
        const pct = denom > 0 ? Math.min(99, Math.round((received / denom) * 100)) : 50;
        sendDownloadProgress({ voiceId, percent: pct, received, total: denom });
      },
    });
    sendDownloadProgress({ voiceId, percent: 100, received: entry.size_bytes || 0, total: entry.size_bytes || 0 });
    return { ok: true, voices: enrichedCatalog() };
  } catch (err) {
    try { if (fs.existsSync(jsonDest)) fs.unlinkSync(jsonDest); } catch (_) {}
    try { if (fs.existsSync(onnxDest)) fs.unlinkSync(onnxDest); } catch (_) {}
    return { ok: false, message: `Voice download failed: ${err.message}` };
  } finally {
    activeDownload = null;
  }
});

ipcMain.handle('preview:voice', async (_e, { voiceId, speakerId, speed } = {}) => {
  const exe = backendExe();
  const voice = voicePathFor(voiceId);
  if (!fs.existsSync(exe)) return { ok: false, message: `Conversion engine not found:\n${exe}` };
  if (!voice || !fs.existsSync(voice)) {
    return { ok: false, message: 'This voice is not downloaded yet. Click Download voice first.' };
  }
  if (previewChild) {
    try { previewChild.kill(); } catch (_) {}
    previewChild = null;
  }
  cleanupPreviewFiles(null);

  const out = path.join(app.getPath('temp'), `audiopdf-preview-${Date.now()}.wav`);
  previewFiles.add(out);
  const spd = Math.max(0.5, Math.min(2.0, Number(speed) || 1.0));
  const args = [
    '--preview', '--voice', voice, '--output', out,
    '--speaker-id', String(Number(speakerId) || 0),
    '--speed', spd.toFixed(2),
    '--text', 'Hello! This is a preview of the selected voice. Your audiobook will be read aloud in this voice.',
  ];
  return await new Promise((resolve) => {
    const child = spawn(exe, args, { windowsHide: true });
    previewChild = child;
    let err = '';
    child.stderr.on('data', (d) => { err += d; });
    child.on('error', (e) => {
      previewChild = null;
      cleanupPreviewFiles(null);
      resolve({ ok: false, message: e.message });
    });
    child.on('close', (code) => {
      if (previewChild === child) previewChild = null;
      if (code === 0 && fs.existsSync(out)) {
        resolve({ ok: true, path: out, url: pathToFileURL(out).href });
      } else {
        cleanupPreviewFiles(null);
        resolve({ ok: false, message: `Preview failed (exit ${code}). ${String(err).slice(-300)}` });
      }
    });
  });
});

ipcMain.handle('conversion:checkResume', async (_e, opts = {}) => {
  if (!opts.input) return { hasResume: false, completedChapters: 0, totalChapters: 0 };
  const jobDir = computeJobDir(opts);
  return inspectJobDir(jobDir);
});

ipcMain.handle('conversion:clearResume', async (_e, opts = {}) => {
  if (!opts.input) return { ok: true };
  const jobDir = computeJobDir(opts);
  try {
    if (fs.existsSync(jobDir)) fs.rmSync(jobDir, { recursive: true, force: true });
  } catch (_) {}
  return { ok: true };
});

ipcMain.handle('conversion:start', async (_e, { input, output, format, voiceId, speakerId, speed, resume } = {}) => {
  if (conversion) return { ok: false, message: 'A conversion is already running.' };
  const exe = backendExe();
  const voice = voicePathFor(voiceId);
  if (!fs.existsSync(exe)) {
    return {
      ok: false,
      message: `Conversion engine not found:\n${exe}\nPlease reinstall AudioPDF (dev: run python_engine\\build_backend.cmd).`,
    };
  }
  if (!voice || !fs.existsSync(voice)) {
    return { ok: false, message: 'Selected voice is not downloaded yet. Please download it first.' };
  }

  const spd = Math.max(0.5, Math.min(2.0, Number(speed) || 1.0));
  const jobDir = computeJobDir({ input, voiceId, speakerId, speed: spd });
  if (!resume && fs.existsSync(jobDir)) {
    try { fs.rmSync(jobDir, { recursive: true, force: true }); } catch (_) {}
  }
  fs.mkdirSync(jobDir, { recursive: true });

  const args = [
    '--input', input,
    '--output', output,
    '--voice', voice,
    '--format', format,
    '--speaker-id', String(Number(speakerId) || 0),
    '--speed', spd.toFixed(2),
    '--temp-dir', jobDir,
  ];
  if (resume) args.push('--resume');
  const ff = ffmpegPath();
  if (ff) args.push('--ffmpeg', ff);

  const child = spawn(exe, args, { windowsHide: true });
  conversion = { child, cancelled: false, jobDir };
  sendEvent({ event: 'running', message: 'Converting…' });

  let buffer = '';
  const flushLines = (final = false) => {
    const lines = buffer.split(/\r?\n/);
    buffer = final ? '' : lines.pop();
    for (const line of lines) {
      if (!line.trim()) continue;
      try { sendEvent(JSON.parse(line)); }
      catch (_) { sendEvent({ event: 'log', message: line }); }
    }
  };

  child.stdout.setEncoding('utf8');
  child.stdout.on('data', (chunk) => {
    buffer += chunk;
    flushLines(false);
  });
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', (chunk) => {
    const msg = String(chunk).trim();
    if (msg) sendEvent({ event: 'log', message: msg });
  });

  child.on('error', (err) => {
    conversion = null;
    sendEvent({ event: 'error', message: `Failed to start conversion engine: ${err.message}` });
  });
  child.on('close', (code) => {
    flushLines(true);
    const wasCancelled = conversion && conversion.cancelled;
    const finishedJobDir = conversion ? conversion.jobDir : null;
    conversion = null;

    if (wasCancelled) {
      // Remove any half-written .part files while preserving completed chapters for resume
      cleanupPartFiles(finishedJobDir);
      const info = inspectJobDir(finishedJobDir);
      const msg = info.hasResume
        ? `Conversion cancelled. ${info.completedChapters}/${info.totalChapters} completed chapter(s) saved for resume.`
        : 'Conversion cancelled.';
      if (!info.hasResume && finishedJobDir && fs.existsSync(finishedJobDir)) {
        try { fs.rmSync(finishedJobDir, { recursive: true, force: true }); } catch (_) {}
      }
      sendEvent({ event: 'error', message: msg, cancelled: true });
    } else if (code !== 0) {
      cleanupPartFiles(finishedJobDir);
      sendEvent({ event: 'error', message: `Conversion failed (exit code ${code}). See log above.` });
    } else {
      // code 0: ensure job dir is completely removed
      if (finishedJobDir && fs.existsSync(finishedJobDir)) {
        try { fs.rmSync(finishedJobDir, { recursive: true, force: true }); } catch (_) {}
      }
    }
  });
  return { ok: true };
});

ipcMain.handle('conversion:cancel', async () => {
  killConversion();
  return { ok: true };
});
