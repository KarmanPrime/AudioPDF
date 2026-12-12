#!/usr/bin/env python3
"""Build voices/catalog.json for the 22 named US Piper voices.

Works offline from local voices/*.onnx + *.onnx.json files (with optional
HuggingFace rhasspy/piper-voices voices.json enrichment). Adds exact sizes,
SHA-256 checksums, download URLs, and sample_rate for on-demand voice downloads.
"""
import hashlib
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VOICES_DIR = os.path.join(ROOT, "voices")
SRC_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/voices.json"
HF_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

CHOSEN = [
    "en_US-amy-medium", "en_US-arctic-medium", "en_US-bryce-medium", "en_US-danny-low",
    "en_US-hfc_female-medium", "en_US-hfc_male-medium", "en_US-hifi_tts_92-medium",
    "en_US-joe-medium", "en_US-john-medium", "en_US-kathleen-medium", "en_US-kristin-medium",
    "en_US-kusal-medium", "en_US-l2arctic-medium", "en_US-lessac-medium",
    "en_US-libritts-high", "en_US-libritts_r-medium", "en_US-ljspeech-medium",
    "en_US-mike-medium", "en_US-norman-medium", "en_US-reza_ibrahim-medium",
    "en_US-ryan-medium", "en_US-sam-medium",
]

# Starter voices bundled inside the installer (keeps installer ~350-400 MB instead of 1.55 GB;
# the other 19 voices are downloaded on demand inside the app into userData/voices).
BUNDLED_VOICES = {
    "en_US-lessac-medium",
    "en_US-amy-medium",
    "en_US-ryan-medium",
}

DISPLAY = {
    "hfc_female": "HFC Female", "hfc_male": "HFC Male", "hifi_tts_92": "HiFi-TTS 92",
    "l2arctic": "L2 Arctic", "libritts": "LibriTTS", "libritts_r": "LibriTTS-R",
    "ljspeech": "LJ Speech", "reza_ibrahim": "Reza Ibrahim",
}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_source() -> dict:
    cache = os.path.join(VOICES_DIR, ".voices-source.json")
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        with open(sys.argv[1], encoding="utf-8") as f:
            return json.load(f)
    if os.path.isfile(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    try:
        with urllib.request.urlopen(SRC_URL, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return data
    except Exception:
        return {}


def main():
    src = load_source()
    catalog = []
    missing = []
    for key in CHOSEN:
        # key format: en_US-<base>-<quality>
        prefix_and_base, quality = key.rsplit("-", 1)
        base = prefix_and_base.replace("en_US-", "")
        v = src.get(key) or {}

        onnx = f"{key}.onnx"
        if v.get("files"):
            onnx_rel = next((f for f in v["files"] if f.endswith(".onnx")), None)
            if onnx_rel:
                onnx = os.path.basename(onnx_rel)
                onnx_url = f"{HF_BASE}/{onnx_rel}"
                json_url = f"{HF_BASE}/{onnx_rel}.json"
            else:
                onnx_url = f"{HF_BASE}/en/en_US/{base}/{quality}/{onnx}"
                json_url = f"{onnx_url}.json"
        else:
            onnx_url = f"{HF_BASE}/en/en_US/{base}/{quality}/{onnx}"
            json_url = f"{onnx_url}.json"

        onnx_path = os.path.join(VOICES_DIR, onnx)
        cfg_path = os.path.join(VOICES_DIR, onnx + ".json")

        size_bytes = None
        onnx_sha256 = None
        if os.path.isfile(onnx_path):
            size_bytes = os.path.getsize(onnx_path)
            onnx_sha256 = sha256_file(onnx_path)
        else:
            missing.append(onnx)

        cfg = {}
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, encoding="utf-8") as f:
                    cfg = json.load(f)
            except Exception:
                cfg = {}

        display = DISPLAY.get(base, base.replace("_", " ").title())
        id_map = cfg.get("speaker_id_map") or v.get("speaker_id_map") or {}
        speakers = [
            {"id": int(sid), "name": str(name)}
            for name, sid in sorted(id_map.items(), key=lambda kv: kv[1])
        ]
        num_speakers = int(cfg.get("num_speakers") or v.get("num_speakers") or len(speakers) or 1)
        sample_rate = (cfg.get("audio") or {}).get("sample_rate") or cfg.get("sample_rate")

        catalog.append({
            "id": key,
            "label": f"{display} \u00b7 US \u00b7 {quality}",
            "file": onnx,
            "quality": quality,
            "bundled": key in BUNDLED_VOICES,
            "size_bytes": size_bytes,
            "sha256": onnx_sha256,
            "onnx_url": onnx_url,
            "json_url": json_url,
            "num_speakers": num_speakers,
            "speakers": speakers,
            "sample_rate": sample_rate,
        })

    out = os.path.join(VOICES_DIR, "catalog.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(catalog, f, indent=1, ensure_ascii=False)
    print(f"wrote {out} ({len(catalog)} voices)")
    if missing:
        print("MISSING onnx files (catalog still written):", ", ".join(missing))


if __name__ == "__main__":
    main()
