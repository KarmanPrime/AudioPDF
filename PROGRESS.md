# AudioPDF — Build Notes & Progress

> Created: 2026-12-08 · v1 build completed: 2026-12-09
> End goal: simple Windows Electron app → complete `.exe`, no dependency hassle for end users.
> Scope (v1, locked): **English only · Input: PDF + EPUB · Output: MP3 or M4B · Nothing else.**

## Key decisions

- **TTS engine: Piper (English voice `en_US-lessac-medium`)** — runs fast on CPU
  (your Ryzen 5 3600X; RX 580 has no CUDA), keeps the packaged `.exe` to a few
  hundred MB instead of several GB. XTTS-v2 voice cloning is **deferred** to the
  next assessment (it would add ~4 GB with torch and is very slow without CUDA).
- **Python backend** (`python_engine\convert.py`) packaged with PyInstaller
  (onedir → `backend-dist\AudioPDFBackend\AudioPDFBackend.exe`, 259 MB),
  bundled by Electron as extra resources. Slim deps only: `pymupdf`,
  `ebooklib`, `beautifulsoup4`, `piper-tts`, `soundfile`.
  No torch / gradio / stanza / argos / demucs.
- **EPUB parsing**: manual zip/OPF-spine parse (robust EPUB2/3, incl. books
  without NCX), EbookLib kept only as fallback.
- **FFmpeg**: gyan.dev *essentials* static `ffmpeg.exe` (105 MB, v9.1) bundled
  in `resources\ffmpeg\` for AAC/M4B + chapter metadata. Licence note included
  there (`FFMPEG-LICENSE.txt`). The 216 MB system full build is NOT shipped.
- **Packaging**: electron-builder → NSIS installer `.exe` **and** portable
  single-file `.exe` (Electron 37.10.3, electron-builder 26.18.0).
  Unsigned builds — SmartScreen will warn on first run.

## Phases (22) — all complete ✅

- [x] 1. Project scaffold & scope lock (English only, PDF/EPUB in, MP3/M4B out)
- [x] 2. Progress/notes system (this file)
- [x] 3. Python backend skeleton (CLI args, JSON-lines progress protocol)
- [x] 4. PDF text extraction (PyMuPDF; bookmarks → chapters, else ~15k-char parts)
- [x] 5. EPUB text extraction (manual OPF/spine parse + EbookLib fallback)
- [x] 6. English text cleanup & sentence splitting (abbrev/initial/decimal-safe)
- [x] 7. Piper English voice acquisition & verification (`voices\en_US-lessac-medium.onnx`, 60.3 MB from rhasspy/piper-voices)
- [x] 8. Chapter detection (PDF bookmarks/pages, EPUB spine documents)
- [x] 9. TTS synthesis loop (per-chapter WAV via Piper, sentence silence 0.25 s)
- [x] 10. MP3 encoding/output (ffmpeg libmp3lame 128k)
- [x] 11. M4B encoding + chapter metadata (ffmpeg AAC + ffmetadata chapters)
- [x] 12. Backend error handling, cancellation, logging (JSON events; Electron taskkill tree-kill)
- [x] 13. Backend local tests (generated sample PDF/EPUB → MP3 + M4B, ffprobe-verified)
- [x] 14. Slim Python venv & dependency freeze (`python_engine\requirements-frozen.txt`)
- [x] 15. PyInstaller backend packaging (onedir exe, standalone-tested)
- [x] 16. Electron app scaffold (main / preload / renderer, package.json)
- [x] 17. Electron UI (file pick + drag-drop, format choice, progress bar, cancel, open folder)
- [x] 18. Electron ↔ backend IPC & process spawn (dev and packaged paths)
- [x] 19. electron-builder config (NSIS + portable, bundled backend/voice/ffmpeg)
- [x] 20. Minimal static FFmpeg bundling & licence notes (essentials build)
- [x] 21. Full packaging build & artifact verification (sizes, launch smoke tests)
- [x] 22. Final QA (packaged-backend conversion test, README, this handover)

## Verified results

- **Sample PDF → MP3**: 2 chapters, 33.3 s audio, synthesized in ~4.5 s total. ffprobe: mp3, 22050 Hz mono, 128 kb/s.
- **Sample EPUB → M4B**: 2 chapters, 27.7 s audio. ffprobe: AAC, chapters
  `Chapter One` 0–12.8 s, `Chapter Two` 12.8–27.7 s. ✅
- **Packaged backend** (`backend-dist\...\AudioPDFBackend.exe` + bundled FFmpeg): EPUB→M4B re-run ✅ (27.4 s, AAC).
- **Bugs found & fixed during testing**: EbookLib NCX rejection (→ manual OPF parser),
  `re.sub` `\x00` replacement-template escape error (→ lambda replacements),
  console encoding (→ ASCII-safe JSON events).
- **Launch smoke tests**: `dist\win-unpacked\AudioPDF.exe` → window “AudioPDF”, responding ✅ ·
  portable `dist\AudioPDF 0.1.0.exe` → window “AudioPDF”, responding ✅ (both then closed).

## Artifacts (in `C:\Users\Scott\Desktop\AudioPDF\dist\`)

| File | Size | Notes |
|---|---|---|
| `AudioPDF 0.3.0.exe` | 326.3 MB | **Portable single-file** — 3 starter voices bundled, 19 downloadable on demand (down from 1,533.9 MB) |
| `AudioPDF Setup 0.3.0.exe` | 341.1 MB | NSIS installer (choose install dir, desktop shortcut; down from 1,552.6 MB) |

> **v0.3.0 (2026-12-12): bug fixes, quality, speed, parallel synthesis, resume & slim bundle.**
> - **Bug fixes**: cleaned up leaked preview WAVs & cancelled-job temp files; URL-encoded preview file URLs (`pathToFileURL`); guarded file/save dialog cancellation; locked UI controls during conversion; fixed abbreviation lowercasing (`U.S.`) and closing-quote sentence splitting; fixed EPUB percent-encoded `href`s, inline tag word boundaries, and EbookLib fallback spine order; preserved PDF front matter and same-page TOC entries; made FFmpeg `concat.txt` apostrophe-safe via relative paths; fixed `sample_rate` in `voices/catalog.json`.
> - **Audio & UX**: real sentence (0.25 s), paragraph (0.45 s), and spoken chapter heading (0.60 s) silences; speaking speed slider (`0.75×`–`1.50×`) for preview & conversion; auto-populated output path & seamless MP3↔M4B extension swap; PDF running header/footer/page-number stripping; embedded author metadata & cover art (M4B & MP3); 64k AAC / 96k MP3 speech bitrates; live 1 s ticking Elapsed clock; dynamic app version footer.
> - **Performance & packaging**: multi-process parallel chapter synthesis (`multiprocessing.freeze_support()` + tuned ONNX threads); atomic chapter checkpointing & resume banner; slimmed PyInstaller backend from 259 MB → 163.7 MB; bundled 3 starter voices (`lessac`, `amy`, `ryan`) with SHA-256-verified on-demand download for the other 19 voices; added 12-test automated `unittest` suite (`tests/test_engine.py`, `npm test`).

> **v0.2.0 (2026-12-09): voice picker with preview.** All **22 named US Piper
> voices** bundled (one best model each: amy, arctic, bryce, danny, hfc_female,
> hfc_male, hifi_tts_92, joe, john, kathleen, kristin, kusal, l2arctic, lessac,
> libritts-high, libritts_r-medium, ljspeech, mike, norman, reza_ibrahim, ryan,
> sam — 1,508 MB of `.onnx`, verified byte-exact against the piper-voices
> catalog; en_GB voices intentionally excluded per scope). UI: voice dropdown,
> **Preview voice** button (plays a generated sample in-app; backend
> `--preview` mode), and a speaker dropdown for multi-speaker models
> (ARCTIC 18, L2-ARCTIC 24, LibriTTS 904 ×2 models) passed via `--speaker-id`.
> Catalog generated by `tools\build_voices_catalog.py` → `voices\catalog.json`.
> Verified headlessly (no GUI launches): previews for lessac/amy/arctic-2/
> libritts_r-100/danny, packaged-resources preview (amy) and conversion
> (LibriTTS speaker 5 → M4B with chapters). Installer grew to ~1.55 GB.
> Older artifacts removed from `dist\`.

> **v0.1.2 (2026-12-09):** M4B is now the default format. Live **Elapsed / ETA**
> line plus chapter log times, all formatted **H:MM:SS** (chapter audio length
> and per-chapter synthesis wall-time both shown; backend emits
> `elapsed_seconds`/`eta_seconds`/`synth_seconds`, FFmpeg encode progress is
> tracked via `-progress`). Chapter robustness: bare numeric TOC titles become
> “Chapter N” (e.g. the user's Bronze Bow M4B already contained 26 chapters
> titled just 1–24 — some players don't surface ffmpeg's chapter track or
> numeric titles well); new heading-based splitting for bookmark-less PDFs
> (“Chapter N” lines) and single-spine-file EPUBs (h1/h2/h3 segments), plus a
> guaranteed Part-split for long single-chapter books. Also fixed EPUB
> narration leaking the `<?xml …?>` prolog as spoken text. All paths
> re-verified with ffprobe (incl. packaged-resources backend). 0.1.1 (and
> earlier) artifacts removed from `dist\`.

> **Hotfix v0.1.1 (2026-12-09):** v0.1.0 packaged app failed with
> “Conversion engine not found: …\resources\backend-dist\…” — `main.js`
> applied the *dev* backend path (`backend-dist\AudioPDFBackend\`) inside
> packaged mode, where electron-builder actually ships
> `resources\backend\AudioPDFBackend.exe`. Fixed with explicit
> packaged/dev candidate paths for backend, voice, and FFmpeg; rebuilt and
> re-verified (packaged-resources backend converts EPUB→M4B ✅, app launches ✅).
> Users on v0.1.0: run `AudioPDF Setup 0.1.1.exe` over the old install (or use
> the portable 0.1.1). 0.1.0 artifacts were removed from `dist\`.

Rebuild: `npm install` → `python_engine\build_backend.cmd` → `npm run dist` (see README).

## Known limitations (v1)

- English only; single fixed US voice (lessac-medium). No voice/clone options yet.
- Scanned-image PDFs (no embedded text) produce an error — no OCR in v1.
- Unsigned executables (SmartScreen prompt); default Electron icon (no custom icon yet).
- very long books: conversion is single-threaded sentence-by-sentence (still
  many times faster than the XTTS setup on this hardware).

## Next assessment backlog (intentionally NOT in v1)

- XTTS-v2 voice cloning mode (quality vs size/speed trade-off)
- Other TTS engines/voices, other languages, translation
- DOCX/TXT/other input formats, OCR for scanned PDFs
- Parallel synthesis, custom icon, code signing, auto-update
