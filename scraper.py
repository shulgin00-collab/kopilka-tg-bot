"""Загрузка заголовка (<title>, OpenGraph) и сохранение офлайн-копии веб-страниц."""
from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
import re
import socket
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import aiohttp

from archive import safe_name, unique_path

log = logging.getLogger("collector.scraper")

SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form", "iframe"}
BLOCK_TAGS = {"p", "div", "section", "article", "main", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "tr", "br"}
CHARSET_RE = re.compile(rb'charset=["\']?([a-zA-Z0-9_\-]+)', re.IGNORECASE)
MAX_HTML_BYTES = 3 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (compatible; KopilkaBot/0.3; +https://t.me)"


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self._skip_depth = 0
        self.title_parts: list[str] = []
        self.og_title: str | None = None
        self.og_image: str | None = None
        self.description: str | None = None
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in SKIP_TAGS:
            self._skip_depth += 1
            return
        if t == "title":
            self.in_title = True
        elif t == "meta":
            ad = {(k or "").lower(): (v or "").strip() for k, v in attrs}
            prop = ad.get("property", "").lower()
            name = ad.get("name", "").lower()
            content = ad.get("content", "")
            if content:
                if prop == "og:title" and not self.og_title:
                    self.og_title = content
                elif prop in ("og:image", "twitter:image") and not self.og_image:
                    self.og_image = content
                elif (prop == "og:description" or name == "description") and not self.description:
                    self.description = content
        elif t in BLOCK_TAGS and self._skip_depth == 0:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "title":
            self.in_title = False
        elif t in BLOCK_TAGS and self._skip_depth == 0:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        elif self._skip_depth == 0:
            cleaned = re.sub(r"[ \t\r\f\v]+", " ", data)
            if cleaned.strip():
                self._chunks.append(cleaned)

    def result(self) -> tuple[str | None, str | None, str]:
        raw_title = " ".join(self.title_parts).strip() or self.og_title or ""
        title = re.sub(r"\s+", " ", raw_title).strip()[:240] or None
        desc = re.sub(r"\s+", " ", self.description or "").strip()[:600] or None
        raw_text = "".join(self._chunks)
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw_text.splitlines()]
        lines = [ln for ln in lines if len(ln) >= 2]
        # Убираем подряд идущие одинаковые строки меню
        dedup_lines: list[str] = []
        for ln in lines:
            if not dedup_lines or dedup_lines[-1] != ln:
                dedup_lines.append(ln)
        body = "\n\n".join(dedup_lines)[:50_000]
        return title, desc, body


def estimate_read_minutes(text: str | None) -> int:
    if not text:
        return 0
    words = len(re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9]+", text))
    if words < 40:
        return 0
    return max(1, round(words / 180))


def parse_html_content(raw_html: str) -> tuple[str | None, str | None, str]:
    parser = PageParser()
    parser.feed(raw_html)
    parser.close()
    return parser.result()


def parse_html_full(raw_html: str, base_url: str = "") -> tuple[str | None, str | None, str, str | None, int]:
    parser = PageParser()
    parser.feed(raw_html)
    parser.close()
    title, desc, body = parser.result()
    img = parser.og_image
    if img and base_url and not img.startswith(("http://", "https://", "data:")):
        img = urljoin(base_url, img)
    if img and not img.startswith(("http://", "https://")):
        img = None
    return title, desc, body, img, estimate_read_minutes(body)


def _decode_html(raw: bytes, header_charset: str | None) -> str:
    candidates: list[str] = []
    if header_charset:
        candidates.append(header_charset)
    m = CHARSET_RE.search(raw[:4096])
    if m:
        candidates.append(m.group(1).decode("ascii", errors="ignore"))
    candidates.extend(["utf-8", "cp1251", "latin-1"])
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _check_public_host_sync(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            return False
    return True


def build_offline_html(url: str, title: str, description: str | None, body_text: str, saved_at: datetime) -> str:
    paras = "\n".join(f"<p>{html.escape(p)}</p>" for p in body_text.split("\n\n") if p.strip())
    desc_block = f"<blockquote class='desc'>{html.escape(description)}</blockquote>" if description else ""
    return (
        "<!doctype html>\n<html lang='ru'><head><meta charset='utf-8'>\n"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>\n"
        f"<title>{html.escape(title)}</title>\n"
        "<style>"
        "body{max-width:780px;margin:28px auto;padding:0 16px;font:16px/1.6 system-ui,-apple-system,Segoe UI,sans-serif;color:#111;background:#fff}"
        "header{border-bottom:1px solid #000;padding-bottom:12px;margin-bottom:20px}"
        "h1{font-size:24px;line-height:1.3;margin:0 0 8px}"
        ".meta{font-size:13px;color:#444;word-break:break-all}"
        ".desc{margin:0 0 18px;padding:10px 14px;border-left:3px solid #000;color:#222}"
        "p{margin:0 0 14px}"
        "</style></head><body>\n"
        f"<header><h1>{html.escape(title)}</h1>"
        f"<div class='meta'>Источник: <a href='{html.escape(url, quote=True)}'>{html.escape(url)}</a><br>"
        f"Сохранено офлайн: {saved_at:%d.%m.%Y %H:%M}</div></header>\n"
        f"{desc_block}\n<main>\n{paras or '<p>(Текст страницы пуст или загружается динамически.)</p>'}\n</main>\n"
        "</body></html>\n"
    )


async def fetch_page_snapshot(
    url: str,
    dest_dir: Path | None = None,
    *,
    save_html: bool = True,
    saved_at: datetime | None = None,
) -> dict[str, str | None]:
    """Скачивает веб-страницу, извлекает заголовок/текст и при необходимости пишет офлайн-копию .html."""
    if not await asyncio.to_thread(_check_public_host_sync, url):
        return {"title": None, "description": None, "text": None, "snapshot_path": None}

    timeout = aiohttp.ClientTimeout(total=15, connect=7)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": USER_AGENT}) as session:
            async with session.get(url, allow_redirects=True) as resp:
                if resp.status >= 400:
                    return {"title": None, "description": None, "text": None, "snapshot_path": None}
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "html" not in ctype and "xml" not in ctype and "text/" not in ctype:
                    return {"title": None, "description": None, "text": None, "snapshot_path": None}
                raw = await resp.content.read(MAX_HTML_BYTES)
                header_charset = resp.charset
    except Exception as e:
        log.debug("fetch_page_snapshot failed for %s: %s", url, e)
        return {"title": None, "description": None, "text": None, "snapshot_path": None}

    decoded = _decode_html(raw, header_charset)
    title, desc, body, og_image, read_minutes = await asyncio.to_thread(parse_html_full, decoded, url)
    if not (title or desc or body):
        return {"title": None, "description": None, "text": None, "snapshot_path": None, "og_image": None, "read_minutes": 0}

    snapshot_path: str | None = None
    ts = saved_at or datetime.now()
    if save_html and dest_dir is not None and (title or body):
        dest_dir.mkdir(parents=True, exist_ok=True)
        slug = safe_name(title or urlparse(url).netloc or "article", 70)
        out_file = unique_path(dest_dir / f"{ts:%H%M%S}_{slug}.html")
        doc = build_offline_html(url, title or url, desc, body, ts)
        await asyncio.to_thread(out_file.write_text, doc, "utf-8")
        snapshot_path = str(out_file)

    combined_text = "\n".join(x for x in (title, desc, body) if x).strip() or None
    return {
        "title": title,
        "description": desc,
        "text": combined_text,
        "snapshot_path": snapshot_path,
        "og_image": og_image,
        "read_minutes": read_minutes,
    }
