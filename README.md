<p align="center">
  <img src="renderer/assets/logo.png" alt="AudioPDF Logo" width="128" height="128" />
</p>

<h1 align="center">AudioPDF</h1>

<p align="center">
  <strong>Turn any English PDF or EPUB into a chaptered audiobook — offline, private, and fast.</strong>
</p>

<p align="center">
  <a href="https://github.com/KarmanPrime/AudioPDF/releases/latest">
    <img src="https://img.shields.io/badge/Download-v0.3.0%20for%20Windows-3b5bdb?style=for-the-badge&logo=windows" alt="Download v0.3.0 for Windows" />
  </a>
  <img src="https://img.shields.io/badge/Offline-100%25%20Local%20TTS-2dd4bf?style=for-the-badge" alt="100% Local TTS" />
  <img src="https://img.shields.io/badge/Formats-PDF%20%2F%20EPUB%20%E2%86%92%20M4B%20%2F%20MP3-6366f1?style=for-the-badge" alt="PDF/EPUB to M4B/MP3" />
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-141821?style=for-the-badge" alt="MIT License" />
  </a>
</p>

---

**AudioPDF** is a simple, standalone Windows desktop app that converts English `.pdf` and `.epub` books into clean **M4B** (with chapters, author metadata, and cover art) or **MP3** audiobooks using neural [Piper TTS](https://github.com/rhasspy/piper) voices right on your CPU.

No subscriptions. No API keys. No uploading your books to the cloud. Just drop a book in and press **Convert**.

---

## Why AudioPDF?

* **One-click Windows app** — ships as an installer or portable `.exe` with everything bundled (no Python, CUDA, or FFmpeg setup required).
* **Natural neural voices (22 US voices)** — 3 curated voices (**Lessac**, **Amy**, **Ryan**) work offline out of the box, and 19 additional US voices (including multi-speaker ARCTIC, L2-ARCTIC, and LibriTTS) can be downloaded on demand in-app with SHA-256 verification.
* **Built for real audiobooks** — M4B output embeds chapter markers, book title, author metadata, and cover art (works great in Apple Books, BookPlayer, Smart AudioBook Player, and VLC).
* **Clean narration** — automatically strips repeating PDF running headers/footers and page numbers, preserves natural pauses between sentences, paragraphs, and chapter headings, and lets you dial in speaking speed (`0.75×`–`1.50×`) with live voice previews.
* **Fast & resumable** — parallel multi-core chapter synthesis speeds up long books on desktop CPUs, and if you cancel mid-book, completed chapters are saved so you can resume right where you left off.

---

## Download & Quick Start (Windows)

Grab the latest build from **[Releases](https://github.com/KarmanPrime/AudioPDF/releases/latest)**:

| Build | Description |
|---|---|
| **`AudioPDF Setup 0.3.0.exe`** | Standard Windows installer (custom install folder + desktop shortcut) |
| **`AudioPDF 0.3.0.exe`** | Portable single-file app — run anywhere without installing |

### How to use
1. **Drop a `.pdf` or `.epub`** onto the window (or click **Choose book…**). The output path is filled in automatically beside your book.
2. **Pick a voice** and **speaking speed** (`0.75×`–`1.50×`), then hit **Preview voice** to hear a sample before converting.
3. Choose **M4B (chapters)** *(recommended)* or **MP3**.
4. Click **Convert to audiobook** and watch live chapter progress and Elapsed / ETA (`H:MM:SS`).

> **Note on Windows SmartScreen:** Release executables are currently unsigned, so Windows SmartScreen may show a warning on first launch — click **More info → Run anyway**.
>
> **Note on scanned PDFs:** Image-only / scanned PDFs without embedded text are not supported yet (OCR is planned for a future release).

---

## Architecture

```
AudioPDF/
├── main.js                   # Electron main process (IPC, voice downloader, resume jobs)
├── preload.js                # Sandboxed contextBridge API
├── renderer/                 # UI (HTML, CSS, JS, brand logo & icon assets)
├── python_engine/
│   ├── convert.py            # PDF/EPUB parser, text cleanup, parallel Piper TTS, FFmpeg encoder
│   └── build_backend.cmd     # PyInstaller slim onedir build script
├── tools/
│   ├── build_voices_catalog.py  # Generates voices/catalog.json with URLs & SHA-256 hashes
│   └── build_icon.py            # Generates multi-size Windows .ico & taskbar preview
├── tests/
│   ├── make_samples.py       # Generates sample PDF/EPUB fixtures
│   └── test_engine.py        # Unit + end-to-end conversion test suite
└── voices/catalog.json       # Metadata catalog for all 22 US Piper voices
```

---

## Building from Source (Developers)

### Prerequisites
* Windows 10/11 (x64)
* Node.js 20+ and Python 3.12
* [FFmpeg essentials static build](https://www.gyan.dev/ffmpeg/builds/) placed at `resources/ffmpeg/ffmpeg.exe`
* Starter Piper voices (`en_US-lessac-medium`, `en_US-amy-medium`, `en_US-ryan-medium` `.onnx` + `.onnx.json` from [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices)) placed in `voices/`

### Setup, Test & Package

```powershell
# 1. Install Electron dev dependencies
npm install

# 2. Create Python venv & install backend dependencies
python -m venv .venv
.venv\Scripts\pip install -r python_engine\requirements-frozen.txt

# 3. Run unit + end-to-end tests
npm test

# 4. Build the slim PyInstaller backend -> backend-dist\
python_engine\build_backend.cmd

# 5. Build Windows NSIS installer + portable .exe -> dist\
npm run dist
```

---

## Third-Party Credits & Licences

* **AudioPDF** is released under the [MIT License](LICENSE).
* **Piper TTS & Voices** — powered by [Piper](https://github.com/rhasspy/piper) and voice models from [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices) (review individual voice licences before commercial redistribution).
* **FFmpeg** — static essentials build bundled in releases; see [resources/ffmpeg/FFMPEG-LICENSE.txt](resources/ffmpeg/FFMPEG-LICENSE.txt).
* **PyMuPDF**, **BeautifulSoup4**, **EbookLib**, **Electron**.
