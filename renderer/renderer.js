const $ = (id) => document.getElementById(id);
const els = {
  dropZone: $('dropZone'), chooseInputBtn: $('chooseInputBtn'), inputPath: $('inputPath'),
  outputPath: $('outputPath'), chooseOutputBtn: $('chooseOutputBtn'),
  startBtn: $('startBtn'), cancelBtn: $('cancelBtn'), openFolderBtn: $('openFolderBtn'),
  progressWrap: $('progressWrap'), barFill: $('barFill'), statusText: $('statusText'),
  timingText: $('timingText'), log: $('log'),
  voiceSelect: $('voiceSelect'), speakerSelect: $('speakerSelect'),
  downloadVoiceBtn: $('downloadVoiceBtn'), voiceHint: $('voiceHint'),
  previewBtn: $('previewBtn'), previewAudio: $('previewAudio'),
  speedRange: $('speedRange'), speedValue: $('speedValue'),
  resumeBanner: $('resumeBanner'), resumeText: $('resumeText'), discardResumeBtn: $('discardResumeBtn'),
  footerText: $('footerText'),
};

const formatRadios = Array.from(document.querySelectorAll('input[name="format"]'));

let state = {
  input: null,
  output: null,
  format: 'm4b',
  doneOutput: null,
  startedAt: null,
  lastEta: null,
  converting: false,
  downloading: false,
  voices: [],
  voiceId: null,
  speakerId: 0,
  speed: 1.0,
  resumeInfo: { hasResume: false, completedChapters: 0, totalChapters: 0 },
};

let tickTimer = null;

// Seconds -> H:MM:SS (e.g. 0:05:03, 5:33:03)
function fmtHMS(totalSeconds) {
  if (totalSeconds == null || !isFinite(totalSeconds)) return '--:--:--';
  const s = Math.max(0, Math.round(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`;
}

function fmtMB(bytes) {
  if (!bytes) return '';
  return `${Math.round(bytes / (1024 * 1024))} MB`;
}

function setTiming(payload) {
  let elapsed = payload && payload.elapsed_seconds;
  let eta = payload && payload.eta_seconds;
  if (eta !== undefined) state.lastEta = eta;
  if (elapsed == null && state.startedAt) {
    elapsed = (Date.now() - state.startedAt) / 1000;
  }
  const shownEta = eta !== undefined ? eta : state.lastEta;
  els.timingText.textContent =
    `Elapsed ${fmtHMS(elapsed)} · ETA ${shownEta == null ? '--:--:--' : fmtHMS(shownEta)}`;
}

function startTickTimer() {
  stopTickTimer();
  tickTimer = setInterval(() => {
    if (!state.converting || !state.startedAt) return;
    setTiming({});
  }, 1000);
}

function stopTickTimer() {
  if (tickTimer) {
    clearInterval(tickTimer);
    tickTimer = null;
  }
}

function logLine(msg) {
  if (!msg) return;
  els.log.textContent += (els.log.textContent ? '\n' : '') + msg;
  els.log.scrollTop = els.log.scrollHeight;
}

function setStatus(msg, percent) {
  els.progressWrap.hidden = false;
  els.statusText.textContent = msg;
  if (typeof percent === 'number') els.barFill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
}

function selectedVoice() {
  return state.voices.find((v) => v.id === state.voiceId) || state.voices[0] || null;
}

function setControlsLocked(locked) {
  state.converting = locked;
  els.chooseInputBtn.disabled = locked;
  els.chooseOutputBtn.disabled = locked;
  els.voiceSelect.disabled = locked || state.downloading;
  els.speakerSelect.disabled = locked || state.downloading;
  els.speedRange.disabled = locked;
  els.previewBtn.disabled = locked || state.downloading || !(selectedVoice() && selectedVoice().installed);
  els.downloadVoiceBtn.disabled = locked || state.downloading;
  els.discardResumeBtn.disabled = locked;
  formatRadios.forEach((r) => { r.disabled = locked; });
  els.dropZone.classList.toggle('locked', locked);
  refreshStart();
}

function refreshVoiceActions() {
  const entry = selectedVoice();
  const installed = Boolean(entry && entry.installed);
  els.downloadVoiceBtn.hidden = installed || !entry;
  if (entry && !installed) {
    const mb = fmtMB(entry.size_bytes);
    els.downloadVoiceBtn.textContent = mb ? `Download voice (${mb})` : 'Download voice';
    els.voiceHint.textContent = 'Not installed yet — click Download voice to fetch it once for offline use.';
    els.voiceHint.hidden = false;
  } else if (!state.downloading) {
    els.voiceHint.hidden = true;
    els.voiceHint.textContent = '';
  }
  els.previewBtn.hidden = !installed;
  els.previewBtn.disabled = state.converting || state.downloading || !installed;
  els.downloadVoiceBtn.disabled = state.converting || state.downloading;
  refreshStart();
}

function refreshStart() {
  const entry = selectedVoice();
  const ready = Boolean(
    !state.converting && !state.downloading && state.input && state.output && entry && entry.installed
  );
  els.startBtn.disabled = !ready;
  els.startBtn.textContent = state.resumeInfo.hasResume
    ? `Resume conversion (${state.resumeInfo.completedChapters}/${state.resumeInfo.totalChapters} done)`
    : 'Convert to audiobook';
}

async function checkResumeState() {
  if (!state.input || !state.voiceId) {
    state.resumeInfo = { hasResume: false, completedChapters: 0, totalChapters: 0 };
    els.resumeBanner.hidden = true;
    refreshStart();
    return;
  }
  const info = await window.audiopdf.checkResume({
    input: state.input,
    voiceId: state.voiceId,
    speakerId: state.speakerId,
    speed: state.speed,
  });
  state.resumeInfo = info || { hasResume: false, completedChapters: 0, totalChapters: 0 };
  if (state.resumeInfo.hasResume) {
    els.resumeText.textContent =
      `Unfinished conversion found: ${state.resumeInfo.completedChapters} of ${state.resumeInfo.totalChapters} chapters already synthesized.`;
    els.resumeBanner.hidden = false;
  } else {
    els.resumeBanner.hidden = true;
  }
  refreshStart();
}

async function setInput(p) {
  if (!p) return; // Guard: cancelling file picker must not wipe existing selection
  state.input = p;
  state.doneOutput = null;
  els.inputPath.textContent = p;
  els.inputPath.classList.remove('pending');
  els.openFolderBtn.hidden = true;

  // Auto-populate output path alongside the book
  const defOut = await window.audiopdf.defaultOutputPath(p, state.format);
  setOutput(defOut);
  logLine(`Input: ${p}`);
  await checkResumeState();
}

function setOutput(p) {
  if (!p) return; // Guard: cancelling save dialog must not wipe existing path
  state.output = p;
  els.outputPath.textContent = p;
  els.outputPath.classList.remove('pending');
  refreshStart();
}

// ---------- File & Format Events ----------
els.chooseInputBtn.addEventListener('click', async () => {
  if (state.converting) return;
  const p = await window.audiopdf.selectInput();
  if (p) await setInput(p);
});

els.chooseOutputBtn.addEventListener('click', async () => {
  if (state.converting) return;
  if (!state.input) {
    setStatus('Choose a book first.', 0);
    return;
  }
  const p = await window.audiopdf.selectOutput(state.input, state.format, state.output);
  if (p) setOutput(p);
});

formatRadios.forEach((r) => {
  r.addEventListener('change', async () => {
    if (state.converting) return;
    state.format = r.value;
    if (state.output) {
      // Automatically swap extension without forcing the user back into Save As
      setOutput(state.output.replace(/\.[^.]+$/, '') + '.' + state.format);
    } else if (state.input) {
      setOutput(await window.audiopdf.defaultOutputPath(state.input, state.format));
    }
  });
});

// Drag & drop
const dz = els.dropZone;
['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => {
  e.preventDefault();
  if (!state.converting) dz.classList.add('dragging');
}));
['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => {
  e.preventDefault();
  dz.classList.remove('dragging');
}));
dz.addEventListener('drop', async (e) => {
  if (state.converting) return;
  const file = e.dataTransfer.files && e.dataTransfer.files[0];
  if (!file) return;
  const p = window.audiopdf.getPathForFile(file);
  if (p && /\.(pdf|epub)$/i.test(p)) await setInput(p);
  else setStatus('Please drop a .pdf or .epub file.', 0);
});

// ---------- Speed Slider ----------
els.speedRange.addEventListener('input', () => {
  state.speed = Number(els.speedRange.value) || 1.0;
  els.speedValue.textContent = `${state.speed.toFixed(2)}×`;
});
els.speedRange.addEventListener('change', () => {
  checkResumeState();
});

// ---------- Voice Picker, Download & Preview ----------
function populateSpeakers() {
  const entry = selectedVoice();
  state.speakerId = 0;
  if (!entry || !(entry.num_speakers > 1) || !entry.speakers || !entry.speakers.length) {
    els.speakerSelect.hidden = true;
    els.speakerSelect.innerHTML = '';
    return;
  }
  els.speakerSelect.hidden = false;
  els.speakerSelect.innerHTML = '';
  for (const sp of entry.speakers) {
    const opt = document.createElement('option');
    opt.value = String(sp.id);
    opt.textContent = sp.name ? `${sp.name} (#${sp.id})` : `Speaker #${sp.id}`;
    els.speakerSelect.appendChild(opt);
  }
  state.speakerId = entry.speakers[0].id;
  els.speakerSelect.value = String(state.speakerId);
}

function renderVoiceSelect(preserveId = null) {
  els.voiceSelect.innerHTML = '';
  for (const v of state.voices) {
    const opt = document.createElement('option');
    opt.value = v.id;
    const sp = v.num_speakers > 1 ? ` · ${v.num_speakers} speakers` : '';
    const dl = !v.installed ? ` · ⬇ ${fmtMB(v.size_bytes) || 'download'}` : '';
    opt.textContent = `${v.label}${sp}${dl}`;
    els.voiceSelect.appendChild(opt);
  }
  const target = (preserveId && state.voices.find((v) => v.id === preserveId))
    || state.voices.find((v) => v.id === 'en_US-lessac-medium')
    || state.voices[0];
  if (target) {
    state.voiceId = target.id;
    els.voiceSelect.value = target.id;
  }
  populateSpeakers();
  refreshVoiceActions();
}

async function initApp() {
  try {
    const ver = await window.audiopdf.getVersion();
    if (ver) els.footerText.textContent = `AudioPDF v${ver} · English PDF/EPUB → MP3/M4B`;
  } catch (_) {}

  try {
    state.voices = await window.audiopdf.listVoices();
  } catch (_) {
    state.voices = [];
  }
  renderVoiceSelect();
}

els.voiceSelect.addEventListener('change', async () => {
  state.voiceId = els.voiceSelect.value;
  els.previewAudio.hidden = true;
  els.previewAudio.pause();
  els.previewAudio.removeAttribute('src');
  populateSpeakers();
  refreshVoiceActions();
  await checkResumeState();
});

els.speakerSelect.addEventListener('change', async () => {
  state.speakerId = Number(els.speakerSelect.value) || 0;
  await checkResumeState();
});

window.audiopdf.onVoiceDownloadProgress(({ voiceId, percent, received, total }) => {
  if (voiceId !== state.voiceId) return;
  const recMB = (received / (1024 * 1024)).toFixed(1);
  const totMB = total ? (total / (1024 * 1024)).toFixed(1) : '?';
  els.voiceHint.textContent = `Downloading voice… ${percent}% (${recMB} / ${totMB} MB)`;
  els.voiceHint.hidden = false;
});

els.downloadVoiceBtn.addEventListener('click', async () => {
  if (!state.voiceId || state.downloading || state.converting) return;
  state.downloading = true;
  els.voiceSelect.disabled = true;
  els.downloadVoiceBtn.disabled = true;
  els.voiceHint.textContent = 'Starting voice download…';
  els.voiceHint.hidden = false;

  const targetId = state.voiceId;
  const res = await window.audiopdf.downloadVoice(targetId);
  state.downloading = false;
  els.voiceSelect.disabled = state.converting;

  if (res.ok && res.voices) {
    state.voices = res.voices;
    renderVoiceSelect(targetId);
    logLine(`Downloaded voice: ${selectedVoice() ? selectedVoice().label : targetId}`);
  } else {
    els.voiceHint.textContent = res.message || 'Voice download failed.';
    els.voiceHint.hidden = false;
    logLine('Voice download error: ' + (res.message || 'unknown'));
    refreshVoiceActions();
  }
});

els.previewBtn.addEventListener('click', async () => {
  if (!state.voiceId || state.converting || state.downloading) return;
  els.previewBtn.disabled = true;
  els.previewAudio.hidden = true;
  els.voiceHint.textContent = 'Generating voice preview…';
  els.voiceHint.hidden = false;

  const res = await window.audiopdf.previewVoice({
    voiceId: state.voiceId,
    speakerId: state.speakerId,
    speed: state.speed,
  });

  els.voiceHint.hidden = true;
  els.previewBtn.disabled = state.converting || state.downloading;
  if (res.ok) {
    els.previewAudio.src = res.url || ('file:///' + res.path.replace(/\\/g, '/'));
    els.previewAudio.hidden = false;
    try { await els.previewAudio.play(); } catch (_) {}
    logLine(`Preview: ${selectedVoice() ? selectedVoice().label : state.voiceId} (${state.speed.toFixed(2)}×)`);
  } else {
    els.voiceHint.textContent = res.message || 'Preview failed.';
    els.voiceHint.hidden = false;
    logLine('Preview error: ' + (res.message || 'unknown'));
  }
});

// ---------- Resume & Conversion ----------
els.discardResumeBtn.addEventListener('click', async () => {
  if (state.converting) return;
  await window.audiopdf.clearResume({
    input: state.input,
    voiceId: state.voiceId,
    speakerId: state.speakerId,
    speed: state.speed,
  });
  await checkResumeState();
  logLine('Cleared previous partial conversion progress.');
});

els.startBtn.addEventListener('click', async () => {
  if (state.converting || state.downloading) return;
  els.log.textContent = '';
  els.openFolderBtn.hidden = true;
  els.cancelBtn.hidden = false;
  els.resumeBanner.hidden = true;
  setControlsLocked(true);

  state.startedAt = Date.now();
  state.lastEta = null;
  els.timingText.textContent = 'Elapsed 0:00:00 · ETA --:--:--';
  setStatus('Starting…', 1);
  startTickTimer();

  const useResume = state.resumeInfo.hasResume;
  logLine(`Voice: ${selectedVoice() ? selectedVoice().label : state.voiceId}`
    + (state.speakerId ? ` (speaker #${state.speakerId})` : '')
    + ` · Speed ${state.speed.toFixed(2)}×`
    + (useResume ? ' · Resuming' : ''));

  const res = await window.audiopdf.startConversion({
    input: state.input,
    output: state.output,
    format: state.format,
    voiceId: state.voiceId,
    speakerId: state.speakerId,
    speed: state.speed,
    resume: useResume,
  });
  if (!res.ok) {
    stopTickTimer();
    els.cancelBtn.hidden = true;
    setControlsLocked(false);
    setStatus(res.message, 0);
    logLine(res.message);
  }
});

els.cancelBtn.addEventListener('click', async () => {
  setStatus('Cancelling…', Number(els.barFill.style.width.replace('%', '')) || 0);
  await window.audiopdf.cancelConversion();
});

els.openFolderBtn.addEventListener('click', () => {
  if (state.doneOutput) window.audiopdf.openFolder(state.doneOutput);
});

window.audiopdf.onConversionEvent(async (payload) => {
  switch (payload.event) {
    case 'started':
    case 'running':
      setStatus(payload.message || 'Working…', 1);
      setTiming(payload);
      break;
    case 'progress':
      setStatus(payload.message || 'Working…', payload.percent);
      setTiming(payload);
      break;
    case 'chapter_done': {
      const synth = payload.resumed
        ? ' · resumed'
        : (payload.synth_seconds != null ? ` · synthesized in ${fmtHMS(payload.synth_seconds)}` : '');
      logLine(`✔ Chapter done: ${payload.title} — audio ${fmtHMS(payload.duration)}${synth}`);
      if (typeof payload.percent === 'number') els.barFill.style.width = payload.percent + '%';
      setTiming(payload);
      break;
    }
    case 'log':
      if (payload.message) logLine(payload.message);
      break;
    case 'done':
      stopTickTimer();
      state.doneOutput = payload.output;
      setStatus(`Done! Saved — audio ${fmtHMS(payload.duration)} · conversion time ${fmtHMS(payload.elapsed_seconds)} · ${payload.chapters} chapter(s).`, 100);
      setTiming({ elapsed_seconds: payload.elapsed_seconds, eta_seconds: 0 });
      logLine(`Saved: ${payload.output} (audio ${fmtHMS(payload.duration)}, conversion time ${fmtHMS(payload.elapsed_seconds)})`);
      els.cancelBtn.hidden = true;
      els.openFolderBtn.hidden = false;
      setControlsLocked(false);
      await checkResumeState();
      break;
    case 'error':
      stopTickTimer();
      setStatus(payload.message || 'Something went wrong.', 0);
      logLine((payload.cancelled ? '' : 'Error: ') + (payload.message || 'unknown error'));
      els.cancelBtn.hidden = true;
      setControlsLocked(false);
      await checkResumeState();
      break;
  }
});

initApp();
