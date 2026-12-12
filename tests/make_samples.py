"""Generate tiny sample PDF + EPUB fixtures for backend tests."""
import os

OUT = os.path.join(os.path.dirname(__file__), "samples")
os.makedirs(OUT, exist_ok=True)

CH1 = ("The road to the harbour was quiet before dawn. "
       "Mara carried a small lantern and thought about the letter in her pocket. "
       "\"We leave at sunrise,\" the captain had said. "
       "By noon the storm had passed, and the bay was calm again.")
CH2 = ("In the second chapter, Mara opened the wooden gate and listened. "
       "Dr. Ellis was waiting beside the old lighthouse, as he had promised. "
       "Together they read the map twice, then folded it away carefully. "
       "The journey, they decided, would begin tomorrow morning.")

# --- PDF with bookmarks ---
import pymupdf

doc = pymupdf.open()
for text in (CH1, CH2):
    page = doc.new_page()
    page.insert_text((72, 72), "Sample chapter text that is long enough to extract cleanly from the page.", fontsize=11)
    rect = pymupdf.Rect(72, 100, 520, 700)
    page.insert_textbox(rect, text, fontsize=12)
doc.set_toc([[1, "Chapter One", 1], [1, "Chapter Two", 2]])
doc.set_metadata({"title": "AudioPDF Sample Book"})
doc.save(os.path.join(OUT, "sample.pdf"))
doc.close()

# --- EPUB ---
from ebooklib import epub

book = epub.EpubBook()
book.set_identifier("audiopdf-sample-1")
book.set_title("AudioPDF Sample Book")
book.set_language("en")
book.add_author("AudioPDF Tests")

for i, (title, body) in enumerate([("Chapter One", CH1), ("Chapter Two", CH2)], start=1):
    c = epub.EpubHtml(title=title, file_name=f"chap_{i}.xhtml", lang="en")
    c.content = f"<html><head></head><body><h1>{title}</h1><p>{body}</p></body></html>"
    book.add_item(c)
    book.spine.append(c)

book.toc = []
epub.write_epub(os.path.join(OUT, "sample.epub"), book, {})

# --- PDF with heading lines but NO bookmarks (heading-detection path) ---
doc2 = pymupdf.open()
for head, body in (("Chapter One", CH1), ("Chapter Two", CH2), ("Chapter Three", CH1)):
    page = doc2.new_page()
    page.insert_text((72, 72), head, fontsize=16)
    page.insert_textbox(pymupdf.Rect(72, 110, 520, 700), body, fontsize=12)
doc2.set_metadata({"title": "Headings Sample Book"})
doc2.save(os.path.join(OUT, "sample_headings.pdf"))
doc2.close()

# --- EPUB: ONE spine document containing 3 sections (h2 split path) ---
book2 = epub.EpubBook()
book2.set_identifier("audiopdf-sample-single")
book2.set_title("Single File Sample Book")
book2.set_language("en")
single = epub.EpubHtml(title="Everything", file_name="everything.xhtml", lang="en")
single.content = (
    "<html><head></head><body>"
    f"<h2>Alpha Section</h2><p>{CH1}</p>"
    f"<h2>Beta Section</h2><p>{CH2}</p>"
    f"<h2>Gamma Section</h2><p>{CH1}</p>"
    "</body></html>"
)
book2.add_item(single)
book2.spine.append(single)
book2.add_item(epub.EpubNcx())
book2.add_item(epub.EpubNav())
book2.toc = []
epub.write_epub(os.path.join(OUT, "sample_single.epub"), book2, {})

print("samples written to", OUT)
