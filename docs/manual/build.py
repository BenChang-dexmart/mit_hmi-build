"""Build the manual PDF: print with Chrome, read where each heading landed, write the TOC page numbers, print again."""
import re, subprocess, sys
from pathlib import Path

here = Path(__file__).resolve().parent
html, pdf = here / "manual.html", here / "DexmartHMI-Manual.pdf"


def squash(text):
    return re.sub(r"\s+", "", text)


def render():
    subprocess.run(["google-chrome", "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                    f"--print-to-pdf={pdf}", html.as_uri()], check=True, capture_output=True)


def pages():
    n = int(re.search(r"Pages:\s+(\d+)", subprocess.run(["pdfinfo", pdf], capture_output=True, text=True).stdout)[1])
    return [subprocess.run(["pdftotext", "-f", str(i), "-l", str(i), "-layout", pdf, "-"],
                           capture_output=True, text=True).stdout for i in range(1, n + 1)]


for _ in range(2):
    render()
    texts = pages()
    s = html.read_text()
    found = {}
    for hid, title in re.findall(r'<h[12] id="([^"]+)">([^<]+)</h[12]>', s):
        found[hid] = next(i for i, t in enumerate(texts[2:], 3) if squash(title) in map(squash, t.splitlines()))
    s2 = re.sub(r'(<a href="#([^"]+)">[^<]+<span class="dots"></span><span class="pn">)\d*(</span>)',
                lambda m: f"{m[1]}{found[m[2]]}{m[3]}", s)
    if s2 == s:
        break
    html.write_text(s2)
print(pdf, len(texts), "pages")
