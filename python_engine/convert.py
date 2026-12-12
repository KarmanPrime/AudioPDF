#!/usr/bin/env python3
"""AudioPDF backend: English PDF/EPUB -> MP3 or M4B audiobook (Piper TTS).

Protocol: progress/log events are emitted as JSON lines on stdout so the
Electron front-end can render a progress bar. Errors go out as
{"event": "error", ...} and exit code 1.
"""
import argparse
import hashlib
import json
import multiprocessing
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections import Counter
from dataclasses import dataclass

# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

SENTENCE_SILENCE_S = 0.25
PARAGRAPH_SILENCE_S = 0.45
HEADING_SILENCE_S = 0.60


def emit(event: str, **kw) -> None:
    print(json.dumps({"event": event, **kw}), flush=True)


def find_ffmpeg(explicit: str | None) -> str | None:
    candidates = [explicit, os.environ.get("FFMPEG_PATH"), shutil.which("ffmpeg"),
                  r"C:\ffmpeg\bin\ffmpeg.exe"]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


@dataclass
class BookMetadata:
    title: str
    author: str = ""
    cover_bytes: bytes | None = None
    cover_ext: str = ".jpg"


@dataclass
class Chapter:
    title: str
    text: str
    speak_title: bool = False


ABBREVS = [
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc",
    "e.g", "i.e", "u.s", "u.k", "no", "fig",
    "capt", "gen", "col", "lt", "sgt", "rev", "hon", "gov", "pres", "sen", "rep",
    "vol", "ch", "pp", "jan", "feb", "mar", "apr", "aug", "sept", "oct", "nov", "dec",
    "inc", "ltd", "corp", "co", "a.m", "p.m",
]


def clean_text(raw: str, preserve_paragraphs: bool = True) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00ad", "")                     # soft hyphen
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)          # de-hyphenate line breaks
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2018", "'").replace("\u2019", "'")
    text = text.replace("\u2014", ", ").replace("\u2013", "-")
    text = re.sub(r"[ \t]+", " ", text)
    if preserve_paragraphs:
        # Split on blank lines, collapse internal line wraps within each paragraph
        raw_paras = re.split(r"\n\s*\n+", text)
        paras = []
        for p in raw_paras:
            p = re.sub(r"\s+", " ", p).strip()
            if p:
                paras.append(p)
        return "\n\n".join(paras)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _split_long_sentence(s: str, limit: int = 900) -> list[str]:
    if len(s) <= limit + 100:
        return [s]
    chunks = re.split(r"(?<=[;:,])\s+", s)
    out: list[str] = []
    buf = ""
    for ch in chunks:
        if len(ch) > limit:
            if buf:
                out.append(buf.strip())
                buf = ""
            # Hard word-boundary wrap for very long punctuation-free runs
            words = ch.split(" ")
            wbuf = ""
            for w in words:
                if len(wbuf) + len(w) + 1 > limit and wbuf:
                    out.append(wbuf.strip())
                    wbuf = w
                else:
                    wbuf = (wbuf + " " + w).strip()
            if wbuf:
                buf = wbuf
        elif len(buf) + len(ch) + 1 > limit and buf:
            out.append(buf.strip())
            buf = ch
        else:
            buf = (buf + " " + ch).strip()
    if buf:
        out.append(buf.strip())
    return out


def split_sentences(text: str) -> list[str]:
    if not text:
        return []
    protected = text
    for ab in ABBREVS:  # "Mr. Smith" / "U.S. history" must not break or lose case
        protected = re.sub(
            rf"\b({re.escape(ab)})\.(\s)",
            lambda m: m.group(1) + "\x00" + m.group(2),
            protected,
            flags=re.IGNORECASE,
        )
    protected = re.sub(r"(\b[A-Z])\.(\s)", lambda m: m.group(1) + "\x00" + m.group(2), protected)  # initials
    protected = re.sub(r"(\d)\.(\d)", lambda m: m.group(1) + "\x00" + m.group(2), protected)        # decimals
    # Split on sentence-ending punctuation with optional closing quote/bracket
    marked = re.sub(
        r'([.!?]["\'\)\]]*)\s+(?=["\'\(\[]*[A-Z0-9])',
        lambda m: m.group(1) + "\x01",
        protected,
    )
    parts = marked.split("\x01")
    sentences: list[str] = []
    for p in parts:
        s = p.replace("\x00", ".").strip()
        if len(s) < 2:
            continue
        sentences.extend(_split_long_sentence(s))
    return sentences


def build_chapter_units(chapter: Chapter) -> list[tuple[str, float]]:
    """Return [(sentence_text, trailing_silence_seconds), ...] for a chapter."""
    units: list[tuple[str, float]] = []
    if chapter.speak_title and chapter.title:
        title_clean = chapter.title.strip()
        if title_clean and title_clean.lower() not in ("front matter", "untitled"):
            # Avoid reading title twice if body already starts with it
            body_head = chapter.text.lstrip()[:len(title_clean) + 10].lower()
            if not body_head.startswith(title_clean.lower()):
                units.append((title_clean, HEADING_SILENCE_S))

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", chapter.text) if p.strip()]
    for pi, para in enumerate(paragraphs):
        sents = split_sentences(para)
        for si, s in enumerate(sents):
            is_last_in_para = (si == len(sents) - 1)
            is_last_para = (pi == len(paragraphs) - 1)
            if is_last_in_para and not is_last_para:
                pause = PARAGRAPH_SILENCE_S
            else:
                pause = SENTENCE_SILENCE_S
            units.append((s, pause))
    return units


def ffmeta_escape(s: str) -> str:
    return (s.replace("\\", "\\\\").replace("=", "\\=").replace(";", "\\;")
             .replace("#", "\\#").replace("\n", "\\n"))


def normalize_chapter_title(title: str, index: int) -> str:
    t = " ".join((title or "").split()).strip(" .:-")
    if not t:
        return f"Chapter {index + 1}"
    if re.fullmatch(r"\d{1,3}", t):                       # bare "1" -> "Chapter 1"
        return f"Chapter {t}"
    if re.fullmatch(r"[ivxlcdmIVXLCDM]{1,6}", t):         # bare roman numeral
        return f"Chapter {t}"
    if re.match(r"chapter\b", t, re.IGNORECASE):
        return "Chapter" + t[len("chapter"):]
    return t


def ensure_multiple_chapters(chapters: list[Chapter]) -> list[Chapter]:
    """Normalise titles; guarantee >1 chapter for a long single-chapter book."""
    out = []
    for i, ch in enumerate(chapters):
        if ch.text.strip():
            out.append(Chapter(normalize_chapter_title(ch.title, i), ch.text, ch.speak_title))
    if len(out) == 1 and len(out[0].text) > 15000:
        sentences = split_sentences(out[0].text)
        parts, buf = [], ""
        for s in sentences:
            if len(buf) + len(s) > 18000 and buf:
                parts.append(buf.strip())
                buf = s
            else:
                buf = (buf + " " + s).strip()
        if buf.strip():
            parts.append(buf.strip())
        if len(parts) > 1:
            return [Chapter(f"Part {i + 1}", p, speak_title=False) for i, p in enumerate(parts)]
    return out


HEADING_RE = re.compile(
    r"^[ \t]{0,3}((?:chapter|part|book|section)\s+"
    r"(?:\d{1,3}|[ivxlcdm]{1,6}|[A-Z][A-Za-z]{0,25}(?:\s+[A-Za-z]{0,20})?))"
    r"\s*[:.\-\u2013\u2014]?\s*$",
    re.IGNORECASE | re.MULTILINE,
)

PAGE_NUM_RE = re.compile(
    r"^\s*(?:(?:page|p\.?)\s*)?(?:[-\u2013\u2014]\s*)?\d{1,4}(?:\s*[-\u2013\u2014])?\s*$",
    re.IGNORECASE,
)


def _norm_margin_line(line: str) -> str:
    s = re.sub(r"\d+", "#", line.strip().lower())
    return re.sub(r"\s+", " ", s)


def _looks_like_margin(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 75:
        return False
    # Running headers/footers rarely have many words or sentence-ending prose punctuation
    if len(s.split()) > 10:
        return False
    return True


def strip_pdf_headers_footers(page_raw_texts: list[str]) -> list[str]:
    """Strip repeating top/bottom headers, footers, and standalone page numbers."""
    n = len(page_raw_texts)
    if n < 4:
        return page_raw_texts

    top_counts: Counter[str] = Counter()
    bot_counts: Counter[str] = Counter()
    split_pages: list[list[str]] = []

    for raw in page_raw_texts:
        lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        split_pages.append(lines)
        non_empty = [ln.strip() for ln in lines if ln.strip()]
        if not non_empty:
            continue
        depth = 2 if len(non_empty) >= 5 else 1
        for ln in non_empty[:depth]:
            if _looks_like_margin(ln):
                top_counts[_norm_margin_line(ln)] += 1
        for ln in non_empty[-depth:]:
            if _looks_like_margin(ln):
                bot_counts[_norm_margin_line(ln)] += 1

    threshold = max(3, int(n * 0.35))
    bad_top = {k for k, v in top_counts.items() if v >= threshold and k}
    bad_bot = {k for k, v in bot_counts.items() if v >= threshold and k}

    cleaned: list[str] = []
    for lines in split_pages:
        non_empty_count = sum(1 for ln in lines if ln.strip())
        depth = 2 if non_empty_count >= 5 else 1

        top_checked = 0
        start_idx = 0
        while start_idx < len(lines) and top_checked < depth:
            stripped = lines[start_idx].strip()
            if not stripped:
                start_idx += 1
                continue
            top_checked += 1
            if (_looks_like_margin(stripped) and _norm_margin_line(stripped) in bad_top) or PAGE_NUM_RE.match(stripped):
                start_idx += 1
            else:
                break

        bot_checked = 0
        end_idx = len(lines)
        while end_idx > start_idx and bot_checked < depth:
            stripped = lines[end_idx - 1].strip()
            if not stripped:
                end_idx -= 1
                continue
            bot_checked += 1
            if (_looks_like_margin(stripped) and _norm_margin_line(stripped) in bad_bot) or PAGE_NUM_RE.match(stripped):
                end_idx -= 1
            else:
                break

        cleaned.append("\n".join(lines[start_idx:end_idx]))
    return cleaned


def pdf_heading_chapters(page_raw_texts: list[str]) -> list[Chapter]:
    """Split on standalone 'Chapter N' style heading lines (no-bookmark PDFs)."""
    segments: list[tuple[str, list[str]]] = [("", [])]  # (heading, raw chunks)
    for raw in page_raw_texts:
        matches = [m for m in HEADING_RE.finditer(raw) if len(m.group(0).strip()) <= 80]
        if not matches:
            segments[-1][1].append(raw)
            continue
        pos = 0
        for m in matches:
            before = raw[pos:m.start()]
            if before.strip():
                segments[-1][1].append(before)
            segments.append((m.group(1).strip(), []))
            pos = m.end()
        if raw[pos:].strip():
            segments[-1][1].append(raw[pos:])

    chapters: list[Chapter] = []
    for head, chunks in segments:
        body = clean_text("\n\n".join(chunks))
        if not body:
            continue
        if len(body) < 200 and chapters:  # fold snippets into previous chapter
            chapters[-1].text = clean_text(chapters[-1].text + "\n\n" + body)
            continue
        chapters.append(Chapter(head or "Front Matter", body, speak_title=bool(head)))
    big = [c for c in chapters if len(c.text) >= 150]
    return chapters if len(big) >= 2 else []


HEADING_TAGS = {"h1", "h2", "h3"}
BLOCK_TAGS = {
    "p", "div", "li", "blockquote", "dt", "dd", "pre", "figcaption",
    "section", "article", "header", "footer", "aside", "main",
    "h4", "h5", "h6", "tr", "td", "th",
}
SKIP_TAGS = {"script", "style", "nav", "title", "head", "noscript", "svg"}


def epub_segments_from_soup(soup) -> list[tuple[str, str]]:
    """Split one EPUB document into segments at h1/h2/h3 headings,
    preserving inline word boundaries and paragraph breaks."""
    from bs4.element import NavigableString, Tag

    for br in soup.find_all("br"):
        br.replace_with("\n")

    root = soup.body or soup
    segments: list[tuple[str, str]] = []
    title = ""
    paras: list[str] = []
    inline_buf: list[str] = []

    def flush_inline():
        if inline_buf:
            txt = "".join(inline_buf).strip()
            if txt:
                paras.append(txt)
            inline_buf.clear()

    def flush_segment():
        flush_inline()
        if paras:
            body = clean_text("\n\n".join(paras))
            if body:
                segments.append((title, body))
            paras.clear()

    def walk(node):
        nonlocal title
        for child in node.children:
            if isinstance(child, NavigableString):
                if type(child).__name__ in ("Declaration", "ProcessingInstruction", "Comment", "Doctype"):
                    continue
                inline_buf.append(str(child))
            elif isinstance(child, Tag):
                name = (child.name or "").lower()
                if name in SKIP_TAGS:
                    continue
                if name in HEADING_TAGS:
                    flush_segment()
                    t = " ".join(child.get_text(" ", strip=True).split())
                    if t:
                        title = t
                elif name in BLOCK_TAGS:
                    flush_inline()
                    walk(child)
                    flush_inline()
                else:
                    # Inline tag (em, i, b, span, a, sup, etc.): preserve exact text spacing
                    walk(child)

    walk(root)
    flush_segment()
    return segments


def elapsed_eta(job_start: float, fraction: float):
    """(elapsed_s, eta_s|None) extrapolated from overall job fraction."""
    elapsed = time.monotonic() - job_start
    if fraction >= 0.01:
        return round(elapsed, 2), round(elapsed * (1.0 - fraction) / fraction, 2)
    return round(elapsed, 2), None


# --------------------------------------------------------------------------
# extraction
# --------------------------------------------------------------------------

def extract_pdf(path: str) -> tuple[BookMetadata, list[Chapter]]:
    import pymupdf

    doc = pymupdf.open(path)
    if doc.is_encrypted and not doc.authenticate(""):
        doc.close()
        raise ValueError("This PDF is password-protected and cannot be read.")

    raw_meta = doc.metadata or {}
    title = (raw_meta.get("title") or "").strip() or os.path.splitext(os.path.basename(path))[0]
    author = (raw_meta.get("author") or "").strip()

    cover_bytes = None
    if len(doc) > 0:
        try:
            pix = doc[0].get_pixmap(dpi=120)
            cover_bytes = pix.tobytes("jpeg")
        except Exception:
            cover_bytes = None

    page_raw = [page.get_text("text") for page in doc]
    toc = doc.get_toc(simple=True)
    doc.close()

    page_raw_clean = strip_pdf_headers_footers(page_raw)
    page_texts = [clean_text(t) for t in page_raw_clean]

    chapters: list[Chapter] = []
    if len(toc) >= 2:
        # Filter overly deep subheadings when top levels already provide chapters
        levels = [t[0] for t in toc]
        min_level = min(levels)
        filtered = [t for t in toc if t[0] <= min_level + 1]
        if len(filtered) < 2:
            filtered = toc

        # toc entries: [level, title, page(1-based)]
        raw_bounds = [(t[1].strip(), max(t[2] - 1, 0)) for t in filtered if t[2] >= 1]
        raw_bounds.sort(key=lambda x: x[1])

        # Deduplicate entries sharing the same start page so none get start==end
        bounds: list[tuple[str, int]] = []
        for ctitle, start in raw_bounds:
            if bounds and bounds[-1][1] == start:
                prev_title = bounds[-1][0]
                if ctitle and ctitle.lower() != prev_title.lower():
                    combined = f"{prev_title} — {ctitle}" if prev_title else ctitle
                    bounds[-1] = (combined, start)
            else:
                bounds.append((ctitle, start))

        # Preserve front matter before the first bookmark
        if bounds and bounds[0][1] > 0:
            front = clean_text("\n\n".join(page_texts[:bounds[0][1]]))
            if len(front) >= 40:
                chapters.append(Chapter("Front Matter", front, speak_title=False))

        for i, (ctitle, start) in enumerate(bounds):
            end = bounds[i + 1][1] if i + 1 < len(bounds) else len(page_texts)
            body = clean_text("\n\n".join(page_texts[start:end]))
            if len(body) >= 40:
                chapters.append(Chapter(ctitle or f"Chapter {i + 1}", body, speak_title=False))

    if not chapters:
        chapters = pdf_heading_chapters(page_raw_clean)  # "Chapter N" lines in the text

    if not chapters:
        # Group pages into ~15k-char blocks so chapter files stay manageable
        buf, start_page = "", 1
        for i, pt in enumerate(page_texts, start=1):
            if not buf:
                start_page = i
            buf = (buf + "\n\n" + pt).strip() if buf and pt else (buf or pt)
            if len(buf) >= 15000:
                chapters.append(Chapter(f"Part {len(chapters) + 1} (pages {start_page}-{i})", buf))
                buf = ""
        if buf.strip():
            t = f"Part {len(chapters) + 1} (pages {start_page}-{len(page_texts)})"
            chapters.append(Chapter(t if len(chapters) else title, buf))

    meta = BookMetadata(title=title, author=author, cover_bytes=cover_bytes, cover_ext=".jpg")
    return meta, ensure_multiple_chapters(chapters)


def _resolve_zip_href(base_dir: str, href: str) -> str:
    clean_href = urllib.parse.unquote(href.split("#", 1)[0])
    joined = posixpath.join(base_dir, clean_href) if base_dir else clean_href
    return posixpath.normpath(joined).lstrip("/")


def _guess_image_ext(href: str, mtype: str) -> str:
    low = (href or "").lower()
    for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        if low.endswith(ext):
            return ".jpg" if ext == ".jpeg" else ext
    if "png" in (mtype or "").lower():
        return ".png"
    if "webp" in (mtype or "").lower():
        return ".webp"
    return ".jpg"


def _epub_via_zip(path: str) -> tuple[BookMetadata, list[tuple[str, str]]]:
    """Manual EPUB3/2 parsing (robust where EbookLib rejects missing NCX)."""
    import zipfile
    import xml.etree.ElementTree as ET
    from bs4 import BeautifulSoup

    NS = {
        "c": "urn:oasis:names:tc:opendocument:xmlns:container",
        "opf": "http://www.idpf.org/2007/opf",
        "dc": "http://purl.org/dc/elements/1.1/",
    }
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        names_lower = {n.lower(): n for n in names}

        def read(name: str):
            if name in names:
                return z.read(name)
            actual = names_lower.get(name.lower())
            return z.read(actual) if actual else None

        container = read("META-INF/container.xml")
        opf_path = None
        if container:
            root = ET.fromstring(container)
            rf = root.find(".//c:rootfile", NS)
            if rf is not None:
                opf_path = rf.get("full-path")
        if not opf_path:
            opf_path = next((n for n in names if n.lower().endswith(".opf")), None)
        if not opf_path:
            raise ValueError("Not a valid EPUB (no OPF package file found)")

        opf_bytes = read(opf_path)
        if opf_bytes is None:
            raise ValueError(f"OPF file missing inside EPUB: {opf_path}")
        opf = ET.fromstring(opf_bytes)
        base_dir = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""

        title_el = opf.find(".//dc:title", NS)
        title = title_el.text.strip() if title_el is not None and title_el.text else ""
        if not title:
            title = os.path.splitext(os.path.basename(path))[0]

        author_el = opf.find(".//dc:creator", NS)
        author = author_el.text.strip() if author_el is not None and author_el.text else ""

        manifest: dict[str, tuple[str, str, str]] = {}
        for item in opf.findall(".//opf:manifest/opf:item", NS):
            iid = item.get("id")
            if iid:
                manifest[iid] = (
                    item.get("href") or "",
                    item.get("media-type") or "",
                    item.get("properties") or "",
                )

        # Cover extraction (EPUB3 cover-image property -> EPUB2 meta name=cover -> heuristic)
        cover_bytes, cover_ext = None, ".jpg"
        cover_item = None
        for iid, (href, mtype, props) in manifest.items():
            if "cover-image" in props.split():
                cover_item = (href, mtype)
                break
        if cover_item is None:
            for meta_el in opf.findall(".//opf:metadata/opf:meta", NS):
                if (meta_el.get("name") or "").lower() == "cover":
                    cid = meta_el.get("content")
                    if cid and cid in manifest:
                        cover_item = (manifest[cid][0], manifest[cid][1])
                        break
        if cover_item is None:
            for iid, (href, mtype, _props) in manifest.items():
                if mtype.startswith("image/") and ("cover" in iid.lower() or "cover" in href.lower()):
                    cover_item = (href, mtype)
                    break
        if cover_item:
            c_raw = read(_resolve_zip_href(base_dir, cover_item[0]))
            if c_raw:
                cover_bytes = c_raw
                cover_ext = _guess_image_ext(cover_item[0], cover_item[1])

        spine = [ir.get("idref") for ir in opf.findall(".//opf:spine/opf:itemref", NS)]
        docs: list[tuple[str, str]] = []
        for ref in spine:
            href, mtype, _props = manifest.get(ref, ("", "", ""))
            if not href:
                continue
            if "html" not in mtype.lower() and not href.lower().endswith((".xhtml", ".html", ".htm")):
                continue
            raw = read(_resolve_zip_href(base_dir, href))
            if raw is None:
                continue
            soup = BeautifulSoup(raw, "html.parser")
            for tag in soup(["script", "style", "nav"]):
                tag.decompose()
            docs.extend(epub_segments_from_soup(soup))

        meta = BookMetadata(title=title, author=author, cover_bytes=cover_bytes, cover_ext=cover_ext)
        return meta, docs


def extract_epub(path: str) -> tuple[BookMetadata, list[Chapter]]:
    # Primary: manual zip/OPF parse. Fallback: EbookLib.
    try:
        meta, docs = _epub_via_zip(path)
        if not docs:
            raise ValueError("no spine documents")
    except Exception:
        import ebooklib
        from bs4 import BeautifulSoup
        from ebooklib import epub

        book = epub.read_epub(path, options={"ignore_ncx": True})
        title = os.path.splitext(os.path.basename(path))[0]
        author = ""
        try:
            t = book.get_metadata("DC", "title")
            if t and t[0][0]:
                title = t[0][0].strip()
            a = book.get_metadata("DC", "creator")
            if a and a[0][0]:
                author = a[0][0].strip()
        except Exception:
            pass

        # Follow spine order first; fall back to all document items
        ordered_items = []
        for idref, _linear in getattr(book, "spine", []) or []:
            item = book.get_item_with_id(idref)
            if item is not None:
                ordered_items.append(item)
        if not ordered_items:
            ordered_items = list(book.get_items())

        docs = []
        for item in ordered_items:
            is_doc = item.get_type() == ebooklib.ITEM_DOCUMENT
            fname = (getattr(item, "file_name", "") or "").lower()
            if not is_doc and not fname.endswith((".xhtml", ".html", ".htm")):
                continue
            soup = BeautifulSoup(item.get_content(), "html.parser")
            for tag in soup(["script", "style", "nav"]):
                tag.decompose()
            docs.extend(epub_segments_from_soup(soup))
        meta = BookMetadata(title=title, author=author)

    chapters: list[Chapter] = []
    for head, body in docs:
        if len(body) < 200:  # front/back matter snippets: fold into neighbours
            if chapters:
                chapters[-1].text = clean_text(chapters[-1].text + "\n\n" + body)
            elif body:
                chapters.append(Chapter(head or meta.title, body, speak_title=bool(head)))
            continue
        chapters.append(Chapter(head or f"Chapter {len(chapters) + 1}", body, speak_title=bool(head)))
    return meta, ensure_multiple_chapters([c for c in chapters if c.text])


# --------------------------------------------------------------------------
# Piper voice loader + synthesis + encoding
# --------------------------------------------------------------------------

def _load_piper_voice(voice_path: str, intra_threads: int | None = None):
    import onnxruntime
    try:
        from piper_tts import PiperVoice
        from piper_tts.config import PiperConfig
        from piper_tts.voice import ESPEAK_DATA_DIR
    except ImportError:
        from piper import PiperVoice
        return PiperVoice.load(voice_path, use_cuda=False)

    if intra_threads is None:
        return PiperVoice.load(voice_path, use_cuda=False)

    config_path = f"{voice_path}.json"
    with open(config_path, "r", encoding="utf-8") as cf:
        config_dict = json.load(cf)

    sess_opts = onnxruntime.SessionOptions()
    sess_opts.intra_op_num_threads = max(1, int(intra_threads))
    sess_opts.inter_op_num_threads = 1
    session = onnxruntime.InferenceSession(
        str(voice_path), sess_options=sess_opts, providers=["CPUExecutionProvider"]
    )
    return PiperVoice(
        config=PiperConfig.from_dict(config_dict),
        session=session,
        espeak_data_dir=ESPEAK_DATA_DIR,
    )


def _make_syn_config(voice, speaker_id: int, speed: float):
    try:
        from piper_tts import SynthesisConfig
    except ImportError:
        from piper import SynthesisConfig

    num_speakers = getattr(voice.config, "num_speakers", 1) or 1
    sid = speaker_id if (0 <= speaker_id < num_speakers) else 0
    clamped_speed = max(0.5, min(2.0, float(speed or 1.0)))
    base_ls = getattr(voice.config, "length_scale", None) or 1.0
    length_scale = base_ls / clamped_speed
    return SynthesisConfig(speaker_id=sid, length_scale=length_scale)


def synthesize_preview(voice_path: str, output: str, text: str | None,
                       speaker_id: int = 0, speed: float = 1.0) -> float:
    """Render one short preview WAV for the voice picker. Returns duration s."""
    import numpy as np
    import soundfile as sf

    voice = _load_piper_voice(voice_path)
    sample_rate = voice.config.sample_rate
    syn_config = _make_syn_config(voice, speaker_id, speed)
    text = text or ("Hello! This is a preview of the selected voice. "
                    "Your audiobook will be read aloud in this voice.")
    sentences = split_sentences(clean_text(text)) or [text]
    silence = np.zeros(int(sample_rate * SENTENCE_SILENCE_S), dtype=np.float32)

    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    frames = 0
    with sf.SoundFile(output, mode="w", samplerate=sample_rate, channels=1, subtype="PCM_16") as out:
        for i, sent in enumerate(sentences):
            for chunk in voice.synthesize(sent, syn_config):
                audio = chunk.audio_float_array
                out.write(audio)
                frames += len(audio)
            if i < len(sentences) - 1 and len(silence):
                out.write(silence)
                frames += len(silence)
    return frames / sample_rate


def _synthesize_one_chapter(voice, syn_config, sample_rate: int,
                            units: list[tuple[str, float]], wav_path: str,
                            on_sentence=None) -> float:
    import numpy as np
    import soundfile as sf

    part_path = wav_path + ".part"
    silence_cache: dict[float, object] = {}
    frames = 0
    with sf.SoundFile(part_path, mode="w", samplerate=sample_rate,
                      channels=1, subtype="PCM_16", format="WAV") as out:
        for ui, (sent, pause_s) in enumerate(units):
            for chunk in voice.synthesize(sent, syn_config):
                audio = chunk.audio_float_array
                out.write(audio)
                frames += len(audio)
            if ui < len(units) - 1 and pause_s > 0:
                sil = silence_cache.get(pause_s)
                if sil is None:
                    sil = np.zeros(int(sample_rate * pause_s), dtype=np.float32)
                    silence_cache[pause_s] = sil
                out.write(sil)
                frames += len(sil)
            if on_sentence:
                on_sentence()
    os.replace(part_path, wav_path)
    return frames / sample_rate


def _worker_main(voice_path: str, speaker_id: int, speed: float,
                 intra_threads: int, task_q, progress_q) -> None:
    """Multiprocessing worker that loads PiperVoice once and synthesizes queued chapters."""
    try:
        voice = _load_piper_voice(voice_path, intra_threads=intra_threads)
        sample_rate = voice.config.sample_rate
        syn_config = _make_syn_config(voice, speaker_id, speed)
    except Exception as e:
        progress_q.put(("worker_error", -1, f"Worker failed to load voice: {e}"))
        return

    while True:
        item = task_q.get()
        if item is None:
            break
        ci, title, units, wav_path = item
        ch_start = time.monotonic()
        try:
            dur = _synthesize_one_chapter(
                voice, syn_config, sample_rate, units, wav_path,
                on_sentence=lambda ci=ci, title=title: progress_q.put(("sent", ci, title)),
            )
            progress_q.put(("chapter_done", ci, title, wav_path, dur, time.monotonic() - ch_start))
        except Exception as e:
            progress_q.put(("worker_error", ci, str(e)))
            return


def _chapter_fingerprint(voice_path: str, speaker_id: int, speed: float, chapter: Chapter) -> str:
    h = hashlib.sha256()
    h.update(os.path.basename(voice_path).encode("utf-8"))
    h.update(f"|{speaker_id}|{speed:.3f}|{int(chapter.speak_title)}|".encode("utf-8"))
    h.update(chapter.title.encode("utf-8"))
    h.update(b"|")
    h.update(chapter.text.encode("utf-8"))
    return h.hexdigest()[:24]


def _load_manifest(tmpdir: str) -> dict:
    p = os.path.join(tmpdir, "manifest.json")
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_manifest(tmpdir: str, data: dict) -> None:
    p = os.path.join(tmpdir, "manifest.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, p)


def synthesize_chapters(chapters: list[Chapter], chapter_units: list[list[tuple[str, float]]],
                        voice_path: str, tmpdir: str, job_start: float | None = None,
                        speaker_id: int = 0, speed: float = 1.0,
                        workers: int = 0, resume: bool = False):
    if job_start is None:
        job_start = time.monotonic()
    import soundfile as sf

    total_units = sum(len(u) for u in chapter_units)
    if total_units == 0:
        raise ValueError("No readable text found in this book (scanned-image PDFs are not supported).")

    manifest = _load_manifest(tmpdir) if resume else {}
    saved_hashes = manifest.get("chapters", {})
    new_hashes: dict[str, str] = {}

    wav_paths: list[str] = [""] * len(chapters)
    durations: list[float] = [0.0] * len(chapters)
    pending: list[tuple[int, str, list[tuple[str, float]], str]] = []
    done_units = 0
    resumed_count = 0

    for ci, (chapter, units) in enumerate(zip(chapters, chapter_units)):
        wav_path = os.path.join(tmpdir, f"chapter_{ci:04d}.wav")
        fp = _chapter_fingerprint(voice_path, speaker_id, speed, chapter)
        new_hashes[str(ci)] = fp

        if resume and saved_hashes.get(str(ci)) == fp and os.path.isfile(wav_path):
            try:
                info = sf.info(wav_path)
                if info.frames > 0 and info.samplerate > 0:
                    wav_paths[ci] = wav_path
                    durations[ci] = info.frames / info.samplerate
                    done_units += len(units)
                    resumed_count += 1
                    fraction = 0.9 * done_units / total_units
                    elapsed, eta = elapsed_eta(job_start, fraction)
                    emit("chapter_done", index=ci, title=chapter.title,
                         duration=round(durations[ci], 2), synth_seconds=0.0,
                         resumed=True, elapsed_seconds=elapsed, eta_seconds=eta,
                         percent=int(fraction * 100))
                    continue
            except Exception:
                pass
        pending.append((ci, chapter.title, units, wav_path))

    _save_manifest(tmpdir, {"chapters": new_hashes})
    resumed_units = done_units
    work_total = max(1, total_units - resumed_units)
    if resumed_count:
        emit("log", message=f"Resumed {resumed_count}/{len(chapters)} completed chapter(s).")

    if not pending:
        return wav_paths, durations

    def eta_for_progress():
        work_done = done_units - resumed_units
        work_frac = 0.9 * work_done / work_total
        return elapsed_eta(job_start, work_frac)

    cpu = os.cpu_count() or 2
    if workers <= 0:
        num_workers = min(max(1, cpu // 2), 4, len(pending))
    else:
        num_workers = min(max(1, workers), len(pending))

    # Single-process path (no spawn overhead for 1 chapter or --workers 1)
    if num_workers == 1:
        voice = _load_piper_voice(voice_path)
        sample_rate = voice.config.sample_rate
        syn_config = _make_syn_config(voice, speaker_id, speed)
        for ci, title, units, wav_path in pending:
            ch_start = time.monotonic()

            def on_sent(ci=ci, title=title):
                nonlocal done_units
                done_units += 1
                fraction = 0.9 * done_units / total_units
                elapsed, eta = eta_for_progress()
                emit("progress", percent=int(fraction * 100),
                     elapsed_seconds=elapsed, eta_seconds=eta,
                     message=f"Chapter {ci + 1}/{len(chapters)} — {title[:60]}")

            dur = _synthesize_one_chapter(voice, syn_config, sample_rate, units, wav_path, on_sent)
            wav_paths[ci] = wav_path
            durations[ci] = dur
            fraction = 0.9 * done_units / total_units
            elapsed, eta = eta_for_progress()
            emit("chapter_done", index=ci, title=title,
                 duration=round(dur, 2),
                 synth_seconds=round(time.monotonic() - ch_start, 2),
                 elapsed_seconds=elapsed, eta_seconds=eta,
                 percent=int(fraction * 100))
        return wav_paths, durations

    # Multi-process parallel synthesis across chapters
    emit("log", message=f"Synthesizing across {num_workers} parallel workers…")
    ctx = multiprocessing.get_context("spawn")
    task_q = ctx.Queue()
    progress_q = ctx.Queue()
    for item in pending:
        task_q.put(item)
    for _ in range(num_workers):
        task_q.put(None)

    intra_threads = max(1, cpu // num_workers)
    procs = [
        ctx.Process(
            target=_worker_main,
            args=(voice_path, speaker_id, speed, intra_threads, task_q, progress_q),
            daemon=True,
        )
        for _ in range(num_workers)
    ]
    for p in procs:
        p.start()

    remaining_chapters = len(pending)
    last_emit = 0.0
    try:
        while remaining_chapters > 0:
            try:
                msg = progress_q.get(timeout=0.5)
            except Exception:
                # Check if all workers died unexpectedly
                if not any(p.is_alive() for p in procs):
                    raise RuntimeError("Synthesis worker exited unexpectedly.")
                continue

            kind = msg[0]
            if kind == "sent":
                _, ci, title = msg
                done_units += 1
                now = time.monotonic()
                if now - last_emit >= 0.12 or done_units == total_units:
                    last_emit = now
                    fraction = 0.9 * done_units / total_units
                    elapsed, eta = eta_for_progress()
                    emit("progress", percent=int(fraction * 100),
                         elapsed_seconds=elapsed, eta_seconds=eta,
                         message=f"Synthesizing ({num_workers} workers) — Chapter {ci + 1}/{len(chapters)}: {title[:50]}")
            elif kind == "chapter_done":
                _, ci, title, wav_path, dur, synth_s = msg
                wav_paths[ci] = wav_path
                durations[ci] = dur
                remaining_chapters -= 1
                fraction = 0.9 * done_units / total_units
                elapsed, eta = eta_for_progress()
                emit("chapter_done", index=ci, title=title,
                     duration=round(dur, 2), synth_seconds=round(synth_s, 2),
                     elapsed_seconds=elapsed, eta_seconds=eta,
                     percent=int(fraction * 100))
            elif kind == "worker_error":
                _, ci, err_msg = msg
                raise RuntimeError(f"Synthesis failed (chapter {ci + 1}): {err_msg}")
    finally:
        for p in procs:
            if p.is_alive():
                p.terminate()
        for p in procs:
            p.join(timeout=2)

    return wav_paths, durations


def run_ffmpeg(cmd: list[str], total_duration: float = 0.0, job_start: float | None = None) -> None:
    if job_start is None:
        job_start = time.monotonic()
    elapsed, eta = elapsed_eta(job_start, 0.9)
    emit("progress", percent=90, message="Encoding audio file…",
         elapsed_seconds=elapsed, eta_seconds=eta)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, errors="replace")
    tail_lines: list[str] = []
    assert proc.stderr is not None
    for line in proc.stderr:
        tail_lines.append(line.rstrip())
        if len(tail_lines) > 40:
            tail_lines.pop(0)
        # ffmpeg -progress emits key=value blocks; out_time_ms is in microseconds
        if line.startswith("out_time_ms=") and total_duration > 0:
            try:
                enc_frac = min(int(line.split("=", 1)[1].strip()) / 1_000_000 / total_duration, 1.0)
            except ValueError:
                continue
            fraction = 0.9 + 0.1 * enc_frac
            elapsed, eta = elapsed_eta(job_start, fraction)
            emit("progress", percent=min(99, int(fraction * 100)),
                 message="Encoding audio file…",
                 elapsed_seconds=elapsed, eta_seconds=eta)
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError("FFmpeg failed:\n" + "\n".join(tail_lines)[-1500:])


def encode(wav_paths: list[str], durations: list[float], chapters: list[Chapter],
           meta: BookMetadata, fmt: str, output: str, ffmpeg: str | None,
           tmpdir: str, job_start: float | None = None, bitrate: str | None = None) -> None:
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found. Bundle it or set FFMPEG_PATH / --ffmpeg.")
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)

    # Use relative basenames inside concat.txt so special characters (e.g. apostrophes) in tmpdir never break FFmpeg
    list_path = os.path.join(tmpdir, "concat.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for w in wav_paths:
            rel = os.path.basename(w) if os.path.dirname(os.path.abspath(w)) == os.path.abspath(tmpdir) else w.replace(os.sep, "/")
            safe = rel.replace("'", "'\\''")
            f.write(f"file '{safe}'\n")

    cover_path = None
    if meta.cover_bytes:
        cover_path = os.path.join(tmpdir, "cover.jpg")
        try:
            # Normalize any cover image (PNG/WebP/JPEG) to a clean <=1000px JPEG so FFmpeg can -c:v copy safely
            import pymupdf
            pix = pymupdf.Pixmap(meta.cover_bytes)
            if pix.n > 3:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            if max(pix.w, pix.h) > 1000:
                scale = 1000.0 / max(pix.w, pix.h)
                doc_img = pymupdf.open()
                pg = doc_img.new_page(width=max(2, int(pix.w * scale) & ~1), height=max(2, int(pix.h * scale) & ~1))
                pg.insert_image(pg.rect, stream=meta.cover_bytes)
                pix = pg.get_pixmap(dpi=72, colorspace=pymupdf.csRGB)
                doc_img.close()
            with open(cover_path, "wb") as cf:
                cf.write(pix.tobytes("jpeg"))
        except Exception:
            cover_path = None

    total_duration = sum(durations)
    chosen_bitrate = bitrate or ("64k" if fmt == "m4b" else "96k")

    def build_cmd(use_cover: bool) -> list[str]:
        if fmt == "mp3":
            cmd = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", list_path]
            if use_cover and cover_path:
                cmd += ["-i", cover_path, "-map", "0:a", "-map", "1:v",
                        "-codec:v", "copy", "-disposition:v:0", "attached_pic",
                        "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
            else:
                cmd += ["-map", "0:a"]
            cmd += ["-codec:a", "libmp3lame", "-b:a", chosen_bitrate, "-id3v2_version", "3",
                    "-metadata", f"title={meta.title}", "-metadata", f"album={meta.title}"]
            if meta.author:
                cmd += ["-metadata", f"artist={meta.author}"]
            cmd += ["-nostats", "-progress", "pipe:2", output]
            return cmd
        else:  # m4b with chapters
            meta_path = os.path.join(tmpdir, "chapters.txt")
            lines = [
                ";FFMETADATA1",
                f"title={ffmeta_escape(meta.title)}",
                f"album={ffmeta_escape(meta.title)}",
            ]
            if meta.author:
                lines.append(f"artist={ffmeta_escape(meta.author)}")
            t = 0.0
            for ch, dur in zip(chapters, durations):
                start_ms = int(t * 1000)
                end_ms = max(start_ms + 1, int((t + dur) * 1000))
                lines += [
                    "[CHAPTER]", "TIMEBASE=1/1000",
                    f"START={start_ms}", f"END={end_ms}",
                    f"title={ffmeta_escape(ch.title)}", "",
                ]
                t += dur
            with open(meta_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))

            cmd = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", list_path, "-i", meta_path]
            if use_cover and cover_path:
                cmd += ["-i", cover_path, "-map", "0:a", "-map", "2:v",
                        "-map_metadata", "1", "-map_chapters", "1",
                        "-codec:a", "aac", "-b:a", chosen_bitrate,
                        "-codec:v", "copy", "-disposition:v:0", "attached_pic"]
            else:
                cmd += ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
                        "-codec:a", "aac", "-b:a", chosen_bitrate]
            cmd += ["-movflags", "+faststart", "-nostats", "-progress", "pipe:2", output]
            return cmd

    if cover_path:
        try:
            run_ffmpeg(build_cmd(use_cover=True), total_duration, job_start)
            return
        except RuntimeError:
            emit("log", message="Note: could not attach cover image; retrying audio-only encode…")
    run_ffmpeg(build_cmd(use_cover=False), total_duration, job_start)


# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="AudioPDF backend (English PDF/EPUB -> MP3/M4B)")
    ap.add_argument("--input", required=False, default=None, help="book file (not needed in --preview mode)")
    ap.add_argument("--output", required=True)
    ap.add_argument("--voice", required=True, help="path to Piper .onnx voice model")
    ap.add_argument("--format", choices=["mp3", "m4b"], default=None)
    ap.add_argument("--ffmpeg", default=None)
    ap.add_argument("--speaker-id", type=int, default=0)
    ap.add_argument("--speed", type=float, default=1.0, help="speaking speed multiplier (0.5..2.0)")
    ap.add_argument("--bitrate", default=None, help="audio bitrate e.g. 64k, 96k, 128k")
    ap.add_argument("--workers", type=int, default=0, help="parallel worker count (0 = auto)")
    ap.add_argument("--temp-dir", default=None, help="directory for intermediate WAVs (enables resume)")
    ap.add_argument("--resume", action="store_true", help="reuse matching completed chapter WAVs in --temp-dir")
    ap.add_argument("--preview", action="store_true", help="synthesize --text to a WAV at --output and exit")
    ap.add_argument("--text", default=None, help="preview text (preview mode only)")
    ap.add_argument("--keep-temp", action="store_true")
    args = ap.parse_args()

    fmt = args.format or os.path.splitext(args.output)[1].lstrip(".").lower()
    if not args.preview and fmt not in ("mp3", "m4b"):
        emit("error", message="Output must be .mp3 or .m4b")
        return 2
    if not args.preview and not args.input:
        emit("error", message="--input is required (omit only with --preview)")
        return 2
    if not args.preview and not os.path.isfile(args.input):
        emit("error", message=f"Input file not found: {args.input}")
        return 2
    if not os.path.isfile(args.voice):
        emit("error", message=f"Voice model not found: {args.voice}")
        return 2

    owns_tmpdir = args.temp_dir is None
    if args.temp_dir:
        tmpdir = os.path.abspath(args.temp_dir)
        os.makedirs(tmpdir, exist_ok=True)
    else:
        tmpdir = tempfile.mkdtemp(prefix="audiopdf_")

    job_start = time.monotonic()
    succeeded = False
    try:
        if args.preview:
            dur = synthesize_preview(args.voice, args.output, args.text, args.speaker_id, args.speed)
            emit("done", output=os.path.abspath(args.output), preview=True,
                 duration=round(dur, 2),
                 elapsed_seconds=round(time.monotonic() - job_start, 2), eta_seconds=0)
            succeeded = True
            return 0

        emit("started", message="Reading book…", elapsed_seconds=0, eta_seconds=None, temp_dir=tmpdir)
        ext = os.path.splitext(args.input)[1].lower()
        if ext == ".pdf":
            meta, raw_chapters = extract_pdf(args.input)
        elif ext == ".epub":
            meta, raw_chapters = extract_epub(args.input)
        else:
            emit("error", message="Input must be a .pdf or .epub file")
            return 2

        # Filter out any chapters that yield 0 speakable units
        chapters: list[Chapter] = []
        chapter_units: list[list[tuple[str, float]]] = []
        for ch in raw_chapters:
            units = build_chapter_units(ch)
            if units:
                chapters.append(ch)
                chapter_units.append(units)

        if not chapters:
            raise ValueError("No readable text found in this book (scanned-image PDFs are not supported).")

        author_tag = f" by {meta.author}" if meta.author else ""
        emit("progress", percent=2, elapsed_seconds=round(time.monotonic() - job_start, 2),
             eta_seconds=None,
             message=f'"{meta.title}"{author_tag} — {len(chapters)} chapter(s), synthesizing narration…')

        wav_paths, durations = synthesize_chapters(
            chapters, chapter_units, args.voice, tmpdir, job_start,
            speaker_id=args.speaker_id, speed=args.speed,
            workers=args.workers, resume=args.resume,
        )
        encode(wav_paths, durations, chapters, meta, fmt, args.output,
               find_ffmpeg(args.ffmpeg), tmpdir, job_start, bitrate=args.bitrate)

        emit("done", output=os.path.abspath(args.output),
             duration=round(sum(durations), 2), chapters=len(chapters),
             elapsed_seconds=round(time.monotonic() - job_start, 2), eta_seconds=0)
        succeeded = True
        return 0
    except KeyboardInterrupt:
        emit("error", message="Cancelled")
        return 130
    except Exception as e:  # noqa: BLE001 - surface any failure to the UI
        emit("error", message=str(e))
        return 1
    finally:
        # Remove temp dir if we own it, OR if conversion succeeded (unless --keep-temp)
        if not args.keep_temp and (owns_tmpdir or succeeded):
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
