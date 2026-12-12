@echo off
REM Build the slim PyInstaller onedir backend -> backend-dist\AudioPDFBackend\AudioPDFBackend.exe
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo [.venv] missing - create it first, see PROGRESS.md
  exit /b 1
)
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onedir ^
  --name AudioPDFBackend ^
  --distpath backend-dist --workpath build\pyinstaller --specpath build ^
  --collect-all piper_tts ^
  --exclude-module pymupdf4llm ^
  --exclude-module pymupdf_layout ^
  --exclude-module networkx ^
  --exclude-module tabulate ^
  --exclude-module piper_tts.train ^
  --exclude-module piper_tts.http_server ^
  --exclude-module piper_tts.audio_playback ^
  --exclude-module piper_tts.phonemize_chinese ^
  --exclude-module piper_tts.phonemize_hebrew ^
  --exclude-module piper_tts.phonemize_japanese ^
  --exclude-module piper_tts.phonemize_lithuanian ^
  --exclude-module piper_tts.phonemize_thai ^
  --exclude-module piper_tts.g2pw_onnx ^
  python_engine\convert.py
if errorlevel 1 exit /b %ERRORLEVEL%

REM Prune unused non-English / dev data folders copied by --collect-all / PyMuPDF
set "INT=backend-dist\AudioPDFBackend\_internal"
for %%D in (
  "pymupdf\mupdf-devel"
  "pymupdf\layout"
  "piper_tts\train"
  "piper_tts\hebrew"
  "piper_tts\lithuanian"
  "piper_tts\tashkeel"
  "piper_tts\templates"
  "piper_tts\img"
) do (
  if exist "%INT%\%%~D" rmdir /s /q "%INT%\%%~D"
)
exit /b 0
