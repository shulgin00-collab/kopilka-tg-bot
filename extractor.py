"""Извлечение текста из документов (DOCX, XLSX, PPTX, ODT, EPUB, FB2, PDF, TXT) и локальный OCR."""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

from scraper import parse_html_content

log = logging.getLogger("collector.extractor")

MAX_EXTRACTED_CHARS = 60_000
TEXT_EXTENSIONS = {
    "txt", "md", "rst", "csv", "tsv", "json", "xml", "yaml", "yml", "ini", "toml", "cfg",
    "py", "js", "ts", "html", "htm", "css", "sh", "bat", "ps1", "java", "kt", "c", "h",
    "cpp", "hpp", "cs", "go", "rs", "rb", "php", "sql", "r", "swift", "tex", "log",
}
IMAGE_OCR_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"}


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _read_plain_text(path: Path) -> str:
    raw = path.read_bytes()[:2 * 1024 * 1024]
    for enc in ("utf-8-sig", "utf-8", "cp1251", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_docx(path: Path) -> str:
    lines: list[str] = []
    with zipfile.ZipFile(path) as zf:
        for member in ("word/document.xml", "word/footnotes.xml", "word/endnotes.xml"):
            if member not in zf.namelist():
                continue
            root = ET.fromstring(zf.read(member))
            for elem in root.iter():
                ln = _local_name(elem.tag)
                if ln == "p":
                    texts = [t.text for t in elem.iter() if _local_name(t.tag) == "t" and t.text]
                    if texts:
                        lines.append("".join(texts).strip())
    return "\n".join(x for x in lines if x)


def _extract_xlsx(path: Path) -> str:
    shared: list[str] = []
    rows_out: list[str] = []
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root:
                if _local_name(si.tag) == "si":
                    parts = [t.text for t in si.iter() if _local_name(t.tag) == "t" and t.text]
                    shared.append("".join(parts))
        sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        for sheet in sheets:
            root = ET.fromstring(zf.read(sheet))
            for row in root.iter():
                if _local_name(row.tag) != "row":
                    continue
                vals: list[str] = []
                for cell in row:
                    if _local_name(cell.tag) != "c":
                        continue
                    ctype = cell.attrib.get("t", "")
                    if ctype == "inlineStr":
                        parts = [t.text for t in cell.iter() if _local_name(t.tag) == "t" and t.text]
                        if parts:
                            vals.append("".join(parts))
                    else:
                        v_el = next((ch for ch in cell if _local_name(ch.tag) == "v" and ch.text), None)
                        if v_el is not None and v_el.text is not None:
                            raw_v = v_el.text.strip()
                            if ctype == "s" and raw_v.isdigit():
                                idx = int(raw_v)
                                if 0 <= idx < len(shared):
                                    vals.append(shared[idx])
                            else:
                                vals.append(raw_v)
                if vals:
                    rows_out.append(" | ".join(vals))
    return "\n".join(rows_out)


def _extract_pptx(path: Path) -> str:
    slides_out: list[str] = []
    with zipfile.ZipFile(path) as zf:
        slides = sorted(n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
        for sl in slides:
            root = ET.fromstring(zf.read(sl))
            parts = [t.text.strip() for t in root.iter() if _local_name(t.tag) == "t" and t.text and t.text.strip()]
            if parts:
                slides_out.append(" ".join(parts))
    return "\n".join(slides_out)


def _extract_odf(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        if "content.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("content.xml"))
        return " ".join(t.strip() for t in root.itertext() if t and t.strip())


def _extract_epub(path: Path) -> str:
    chunks: list[str] = []
    with zipfile.ZipFile(path) as zf:
        for name in sorted(zf.namelist()):
            if name.lower().endswith((".xhtml", ".html", ".htm")):
                raw = zf.read(name).decode("utf-8", errors="ignore")
                _, _, body = parse_html_content(raw)
                if body:
                    chunks.append(body)
                if sum(len(c) for c in chunks) >= MAX_EXTRACTED_CHARS:
                    break
    return "\n\n".join(chunks)


def _extract_fb2(path: Path) -> str:
    raw = path.read_bytes()
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            fb_names = [n for n in zf.namelist() if n.lower().endswith(".fb2")]
            if fb_names:
                raw = zf.read(fb_names[0])
    root = ET.fromstring(raw)
    return " ".join(t.strip() for t in root.itertext() if t and t.strip())


def _decode_pdf_literal(raw: bytes) -> str:
    # Убираем базовые escape-последовательности PDF
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if b == 0x5C and i + 1 < n:  # '\'
            nxt = raw[i + 1]
            mapping = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("("): 40, ord(")"): 41, ord("\\"): 92}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if 48 <= nxt <= 55:  # восьмеричный код \ddd
                oct_digits = bytes([nxt])
                j = i + 2
                while j < min(i + 4, n) and 48 <= raw[j] <= 55:
                    oct_digits += bytes([raw[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
                continue
            out.append(nxt)
            i += 2
        else:
            out.append(b)
            i += 1
    data = bytes(out)
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", errors="ignore")
    for enc in ("utf-8", "cp1251", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


def _extract_pdf_builtin(path: Path) -> str:
    data = path.read_bytes()[:15 * 1024 * 1024]
    streams: list[bytes] = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, flags=re.DOTALL):
        chunk = m.group(1)
        for wbits in (15, -15):
            try:
                streams.append(zlib.decompress(chunk, wbits))
                break
            except zlib.error:
                continue
        else:
            streams.append(chunk)

    pieces: list[str] = []
    for st in streams:
        for bt in re.finditer(rb"BT\b(.*?)\bET", st, flags=re.DOTALL):
            block = bt.group(1)
            for tok in re.finditer(rb"\((?:\\.|[^\\)])*\)|<([0-9A-Fa-f\s]{4,})>", block):
                if tok.group(1) is not None:
                    hex_clean = re.sub(rb"\s+", b"", tok.group(1))
                    if len(hex_clean) % 2 == 1:
                        hex_clean += b"0"
                    raw_b = bytes.fromhex(hex_clean.decode("ascii"))
                    if raw_b.startswith(b"\xfe\xff") or len(raw_b) % 2 == 0:
                        try:
                            txt = (raw_b[2:] if raw_b.startswith(b"\xfe\xff") else raw_b).decode("utf-16-be")
                            if txt.strip():
                                pieces.append(txt)
                                continue
                        except UnicodeDecodeError:
                            pass
                    pieces.append(raw_b.decode("latin-1", errors="ignore"))
                else:
                    lit = tok.group(0)[1:-1]
                    txt = _decode_pdf_literal(lit)
                    if txt.strip():
                        pieces.append(txt)
    joined = " ".join(pieces)
    cleaned = re.sub(r"\s+", " ", joined).strip()
    return cleaned


def _extract_pdf(path: Path) -> str:
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(str(path))
        pages = []
        for page in reader.pages[:150]:
            txt = (page.extract_text() or "").strip()
            if txt:
                pages.append(txt)
            if sum(len(p) for p in pages) >= MAX_EXTRACTED_CHARS:
                break
        if pages:
            return "\n\n".join(pages)
    except Exception:
        pass
    return _extract_pdf_builtin(path)


def ocr_image_tesseract(path: Path, tesseract_cmd: str | None = None) -> str:
    cmd = tesseract_cmd or shutil.which("tesseract")
    if not cmd:
        return ""
    try:
        proc = subprocess.run(
            [cmd, str(path), "stdout", "-l", "rus+eng"],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout.decode("utf-8", errors="ignore").strip()
    except Exception as e:
        log.debug("tesseract failed on %s: %s", path, e)
    return ""


def extract_file_text(path: Path, tesseract_cmd: str | None = None) -> str | None:
    """Синхронно извлекает текст из файла для полнотекстового индекса FTS5 (запускать в to_thread)."""
    if not path.exists() or not path.is_file():
        return None
    ext = path.suffix.lower().lstrip(".")
    text = ""
    try:
        if ext in ("html", "htm", "xhtml"):
            _, desc, body = parse_html_content(_read_plain_text(path))
            text = "\n".join(x for x in (desc, body) if x)
        elif ext in TEXT_EXTENSIONS:
            text = _read_plain_text(path)
        elif ext == "docx":
            text = _extract_docx(path)
        elif ext == "xlsx":
            text = _extract_xlsx(path)
        elif ext == "pptx":
            text = _extract_pptx(path)
        elif ext in ("odt", "ods", "odp"):
            text = _extract_odf(path)
        elif ext == "epub":
            text = _extract_epub(path)
        elif ext == "fb2":
            text = _extract_fb2(path)
        elif ext == "pdf":
            text = _extract_pdf(path)
        elif ext in IMAGE_OCR_EXTENSIONS:
            text = ocr_image_tesseract(path, tesseract_cmd)
    except Exception as e:
        log.debug("extract_file_text failed for %s: %s", path, e)
        return None

    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:MAX_EXTRACTED_CHARS] if text else None
