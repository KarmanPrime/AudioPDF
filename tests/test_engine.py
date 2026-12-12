"""Automated unit and end-to-end tests for AudioPDF."""
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python_engine"))

import convert  # noqa: E402

VOICE_PATH = os.path.join(ROOT, "voices", "en_US-lessac-medium.onnx")
FFMPEG_PATH = os.path.join(ROOT, "resources", "ffmpeg", "ffmpeg.exe")
PYTHON_EXE = sys.executable


def _tiny_png_bytes() -> bytes:
    """Create a valid minimal 4x4 PNG using PyMuPDF so cover tests need no Pillow."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=64, height=64)
    page.draw_rect(pymupdf.Rect(0, 0, 64, 64), fill=(0.1, 0.3, 0.7))
    data = page.get_pixmap().tobytes("png")
    doc.close()
    return data


def _probe_ffmpeg_info(media_path: str) -> str:
    """Use bundled ffmpeg -i (exits 1 when no output) to inspect streams/metadata/chapters."""
    proc = subprocess.run(
        [FFMPEG_PATH, "-hide_banner", "-i", media_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    return proc.stderr


def _parse_ffmpeg_duration(info: str) -> float:
    import re
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", info)
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


class TextProcessingTests(unittest.TestCase):
    def test_clean_text_preserves_paragraphs_and_dehyphenates(self):
        raw = "Hello-\nworld.\nNext line.\n\nSecond\u00ad paragraph — with “quotes”."
        out = convert.clean_text(raw)
        self.assertEqual(out, 'Helloworld. Next line.\n\nSecond paragraph , with "quotes".')

    def test_split_sentences_preserves_abbrev_case(self):
        text = "Mr. Smith studied U.S. history with Dr. Ellis. Then Capt. Lee arrived."
        sents = convert.split_sentences(text)
        self.assertEqual(len(sents), 2)
        self.assertIn("U.S. history", sents[0])
        self.assertIn("Mr. Smith", sents[0])
        self.assertIn("Dr. Ellis.", sents[0])
        self.assertEqual(sents[1], "Then Capt. Lee arrived.")

    def test_split_sentences_handles_closing_quotes_and_decimals(self):
        text = 'She said, "Run now." Then she paid $3.50! "Wait!" he shouted. Another sentence.'
        sents = convert.split_sentences(text)
        self.assertEqual(
            sents,
            [
                'She said, "Run now."',
                "Then she paid $3.50!",
                '"Wait!" he shouted.',
                "Another sentence.",
            ],
        )

    def test_split_long_punctuation_free_sentence(self):
        long_text = " ".join(["word"] * 400) + "."
        sents = convert.split_sentences(long_text)
        self.assertGreater(len(sents), 1)
        self.assertTrue(all(len(s) <= 950 for s in sents))

    def test_build_chapter_units_heading_and_paragraph_pauses(self):
        ch = convert.Chapter("Chapter One", "First sentence. Second sentence.\n\nNew paragraph.", speak_title=True)
        units = convert.build_chapter_units(ch)
        self.assertEqual(units[0], ("Chapter One", convert.HEADING_SILENCE_S))
        self.assertEqual(units[1], ("First sentence.", convert.SENTENCE_SILENCE_S))
        self.assertEqual(units[2], ("Second sentence.", convert.PARAGRAPH_SILENCE_S))
        self.assertEqual(units[3], ("New paragraph.", convert.SENTENCE_SILENCE_S))

    def test_build_chapter_units_avoids_duplicate_heading(self):
        ch = convert.Chapter("Chapter One", "Chapter One. The story begins.", speak_title=True)
        units = convert.build_chapter_units(ch)
        self.assertEqual(len(units), 2)
        self.assertEqual(units[0][0], "Chapter One.")


class PdfExtractionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="audiopdf_test_pdf_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_strip_headers_footers_and_page_numbers(self):
        pages = [
            f"THE GREAT BOOK\nBody text on page {i} with meaningful sentences.\n- {i} -"
            for i in range(1, 7)
        ]
        cleaned = convert.strip_pdf_headers_footers(pages)
        for i, p in enumerate(cleaned, start=1):
            self.assertNotIn("THE GREAT BOOK", p)
            self.assertNotIn(f"- {i} -", p)
            self.assertIn(f"Body text on page {i}", p)

    def test_pdf_toc_keeps_front_matter_and_handles_same_page_entries(self):
        import pymupdf

        pdf_path = os.path.join(self.tmp, "book.pdf")
        doc = pymupdf.open()
        texts = [
            "Preface: This is front matter text before chapter one begins, long enough to keep.",
            "Chapter One starts here on page two with plenty of story content to extract cleanly.",
            "Chapter Two starts on page three and continues the narrative cleanly to the end.",
        ]
        for t in texts:
            page = doc.new_page()
            page.insert_textbox(pymupdf.Rect(72, 72, 520, 700), t, fontsize=12)
        # Part I and Chapter One both point to page 2 (1-based)
        doc.set_toc([
            [1, "Part I", 2],
            [2, "Chapter One", 2],
            [1, "Chapter Two", 3],
        ])
        doc.set_metadata({"title": "TOC Test Book", "author": "Jane Author"})
        doc.save(pdf_path)
        doc.close()

        meta, chapters = convert.extract_pdf(pdf_path)
        self.assertEqual(meta.title, "TOC Test Book")
        self.assertEqual(meta.author, "Jane Author")
        self.assertIsNotNone(meta.cover_bytes)
        self.assertEqual(len(chapters), 3)
        self.assertEqual(chapters[0].title, "Front Matter")
        self.assertIn("Part I", chapters[1].title)
        self.assertIn("Chapter One", chapters[1].title)
        self.assertEqual(chapters[2].title, "Chapter Two")


class EpubExtractionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="audiopdf_test_epub_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_epub_percent_encoded_href_inline_tags_and_cover(self):
        epub_path = os.path.join(self.tmp, "encoded.epub")
        cover_png = _tiny_png_bytes()
        with zipfile.ZipFile(epub_path, "w") as z:
            z.writestr("mimetype", "application/epub+zip")
            z.writestr(
                "META-INF/container.xml",
                '<?xml version="1.0"?>'
                '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                "</rootfiles></container>",
            )
            z.writestr(
                "OEBPS/content.opf",
                '<?xml version="1.0"?>'
                '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
                '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:title>Encoded EPUB</dc:title><dc:creator>Ada Writer</dc:creator>"
                "</metadata>"
                "<manifest>"
                '<item id="cov" href="images/cover.png" media-type="image/png" properties="cover-image"/>'
                '<item id="c1" href="text/Chapter%201.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="c2" href="text/Chapter%202.xhtml" media-type="application/xhtml+xml"/>'
                "</manifest>"
                '<spine><itemref idref="c1"/><itemref idref="c2"/></spine>'
                "</package>",
            )
            z.writestr("OEBPS/images/cover.png", cover_png)
            z.writestr(
                "OEBPS/text/Chapter 1.xhtml",
                '<?xml version="1.0" encoding="utf-8"?>'
                "<html><body><h1>Chapter One</h1>"
                "<p>Hello, <em>world</em>! That was <i>un</i>believable, and long enough "
                "to stand as its own chapter without being folded into neighbours at all. "
                "Let us add one more full sentence to pass the two-hundred character threshold cleanly.</p>"
                "</body></html>",
            )
            z.writestr(
                "OEBPS/text/Chapter 2.xhtml",
                '<?xml version="1.0" encoding="utf-8"?>'
                "<html><body><h1>Chapter Two</h1>"
                "<p>Second chapter content with plenty of prose so that it stands cleanly on its own. "
                "Mara walked along the quiet pier while the lighthouse beam swept across the dark harbour water. "
                "She paused near the timber bollards, listening to the gentle slap of the tide against the hull.</p>"
                "</body></html>",
            )

        meta, chapters = convert.extract_epub(epub_path)
        self.assertEqual(meta.title, "Encoded EPUB")
        self.assertEqual(meta.author, "Ada Writer")
        self.assertEqual(meta.cover_bytes, cover_png)
        self.assertEqual(len(chapters), 2)
        self.assertEqual(chapters[0].title, "Chapter One")
        self.assertTrue(chapters[0].speak_title)
        self.assertIn("Hello, world!", chapters[0].text)
        self.assertIn("unbelievable", chapters[0].text)
        self.assertNotIn("<?xml", chapters[0].text)


@unittest.skipUnless(
    os.path.isfile(VOICE_PATH) and os.path.isfile(FFMPEG_PATH),
    "Requires local Piper voice and bundled FFmpeg",
)
class EndToEndConversionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="audiopdf_e2e_O'Brien_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_cli(self, *args) -> tuple[int, list[dict]]:
        proc = subprocess.run(
            [PYTHON_EXE, os.path.join(ROOT, "python_engine", "convert.py"), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )
        events = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        return proc.returncode, events

    def test_preview_speed_changes_duration(self):
        slow = os.path.join(self.tmp, "slow.wav")
        fast = os.path.join(self.tmp, "fast.wav")
        rc1, ev1 = self._run_cli(
            "--preview", "--voice", VOICE_PATH, "--output", slow, "--speed", "0.80",
            "--text", "Testing playback speed. Second sentence here.",
        )
        rc2, ev2 = self._run_cli(
            "--preview", "--voice", VOICE_PATH, "--output", fast, "--speed", "1.40",
            "--text", "Testing playback speed. Second sentence here.",
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        d_slow = [e for e in ev1 if e.get("event") == "done"][-1]["duration"]
        d_fast = [e for e in ev2 if e.get("event") == "done"][-1]["duration"]
        self.assertGreater(d_slow, d_fast * 1.25)

    def test_pdf_to_mp3_with_apostrophe_temp_dir_and_cover(self):
        sample_pdf = os.path.join(ROOT, "tests", "samples", "sample.pdf")
        out_mp3 = os.path.join(self.tmp, "out.mp3")
        work_dir = os.path.join(self.tmp, "O'Brien's work")
        rc, events = self._run_cli(
            "--input", sample_pdf, "--output", out_mp3, "--voice", VOICE_PATH,
            "--format", "mp3", "--ffmpeg", FFMPEG_PATH,
            "--workers", "2", "--temp-dir", work_dir,
        )
        self.assertEqual(rc, 0, msg=f"events={events}")
        self.assertTrue(os.path.isfile(out_mp3))
        self.assertFalse(os.path.exists(work_dir))  # auto-cleaned on success
        done_ev = [e for e in events if e.get("event") == "done"][-1]
        info = _probe_ffmpeg_info(out_mp3)
        self.assertIn("mp3", info.lower())
        self.assertIn("AudioPDF Sample Book", info)
        self.assertIn("attached pic", info.lower())
        actual_dur = _parse_ffmpeg_duration(info)
        self.assertGreater(actual_dur, 20.0, msg=f"MP3 audio was truncated! info=\n{info}")
        self.assertAlmostEqual(actual_dur, done_ev["duration"], delta=1.5)

    def test_pdf_to_m4b_with_cover_preserves_full_duration(self):
        sample_pdf = os.path.join(ROOT, "tests", "samples", "sample.pdf")
        out_m4b = os.path.join(self.tmp, "out_cover.m4b")
        rc, events = self._run_cli(
            "--input", sample_pdf, "--output", out_m4b, "--voice", VOICE_PATH,
            "--format", "m4b", "--ffmpeg", FFMPEG_PATH, "--workers", "2",
        )
        self.assertEqual(rc, 0, msg=f"events={events}")
        done_ev = [e for e in events if e.get("event") == "done"][-1]
        info = _probe_ffmpeg_info(out_m4b)
        self.assertIn("attached pic", info.lower())
        self.assertIn("Chapter One", info)
        self.assertIn("Chapter Two", info)
        actual_dur = _parse_ffmpeg_duration(info)
        self.assertGreater(actual_dur, 20.0, msg=f"M4B audio was truncated! info=\n{info}")
        self.assertAlmostEqual(actual_dur, done_ev["duration"], delta=1.5)

    def test_epub_to_m4b_parallel_and_resume(self):
        sample_epub = os.path.join(ROOT, "tests", "samples", "sample.epub")
        out_m4b = os.path.join(self.tmp, "out.m4b")
        work_dir = os.path.join(self.tmp, "resume_job")

        # First run with --keep-temp so we can simulate a resume
        rc1, events1 = self._run_cli(
            "--input", sample_epub, "--output", out_m4b, "--voice", VOICE_PATH,
            "--format", "m4b", "--ffmpeg", FFMPEG_PATH,
            "--workers", "2", "--temp-dir", work_dir, "--keep-temp",
        )
        self.assertEqual(rc1, 0, msg=f"events1={events1}")
        info = _probe_ffmpeg_info(out_m4b)
        self.assertIn("Chapter One", info)
        self.assertIn("Chapter Two", info)
        self.assertIn("AudioPDF Tests", info)  # author metadata

        # Delete chapter 1 WAV to simulate an interrupted run after chapter 0
        os.remove(os.path.join(work_dir, "chapter_0001.wav"))
        out_m4b_2 = os.path.join(self.tmp, "out_resumed.m4b")
        rc2, events2 = self._run_cli(
            "--input", sample_epub, "--output", out_m4b_2, "--voice", VOICE_PATH,
            "--format", "m4b", "--ffmpeg", FFMPEG_PATH,
            "--workers", "1", "--temp-dir", work_dir, "--resume",
        )
        self.assertEqual(rc2, 0, msg=f"events2={events2}")
        ch_done = [e for e in events2 if e.get("event") == "chapter_done"]
        self.assertTrue(any(e.get("index") == 0 and e.get("resumed") is True for e in ch_done))
        self.assertTrue(any(e.get("index") == 1 and not e.get("resumed") for e in ch_done))
        self.assertFalse(os.path.exists(work_dir))  # cleaned on successful completion


if __name__ == "__main__":
    unittest.main()
