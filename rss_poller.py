"""Лёгкий RSS 2.0 / Atom парсер на стандартной библиотеке (без внешних зависимостей)."""
from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any

import aiohttp

from scraper import USER_AGENT, _check_public_host_sync

log = logging.getLogger("collector.rss")
TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _clean_text(raw: str | None, limit: int = 1200) -> str:
    if not raw:
        return ""
    txt = TAG_STRIP_RE.sub(" ", raw)
    txt = re.sub(r"\s+", " ", txt).strip().replace("\u2014", "-")
    return txt[:limit]


def parse_feed_xml(xml_text: str) -> tuple[str | None, list[dict[str, str]]]:
    """Разбирает RSS 2.0 или Atom XML. Возвращает (название_ленты, список_записей)."""
    root = ET.fromstring(xml_text)
    rname = _strip_ns(root.tag)
    feed_title: str | None = None
    entries: list[dict[str, str]] = []

    if rname == "rss" or any(_strip_ns(c.tag) == "channel" for c in root):
        ch = next((c for c in root if _strip_ns(c.tag) == "channel"), root)
        for child in ch:
            t = _strip_ns(child.tag)
            if t == "title" and not feed_title:
                feed_title = _clean_text(child.text, 160)
            elif t == "item":
                rec = {"guid": "", "title": "", "url": "", "summary": ""}
                for itc in child:
                    ct = _strip_ns(itc.tag)
                    if ct == "title":
                        rec["title"] = _clean_text(itc.text, 220)
                    elif ct == "link":
                        rec["url"] = (itc.text or "").strip()
                    elif ct == "guid":
                        rec["guid"] = (itc.text or "").strip()
                    elif ct in ("description", "encoded"):
                        if not rec["summary"]:
                            rec["summary"] = _clean_text(itc.text, 800)
                if rec["url"] or rec["title"]:
                    rec["guid"] = rec["guid"] or rec["url"] or rec["title"]
                    entries.append(rec)
    elif rname == "feed":
        for child in root:
            t = _strip_ns(child.tag)
            if t == "title" and not feed_title:
                feed_title = _clean_text(child.text, 160)
            elif t == "entry":
                rec = {"guid": "", "title": "", "url": "", "summary": ""}
                for itc in child:
                    ct = _strip_ns(itc.tag)
                    if ct == "title":
                        rec["title"] = _clean_text(itc.text, 220)
                    elif ct == "id":
                        rec["guid"] = (itc.text or "").strip()
                    elif ct == "link":
                        href = (itc.attrib.get("href") or "").strip()
                        if href and not rec["url"]:
                            rec["url"] = href
                    elif ct in ("summary", "content"):
                        if not rec["summary"]:
                            rec["summary"] = _clean_text(itc.text, 800)
                if rec["url"] or rec["title"]:
                    rec["guid"] = rec["guid"] or rec["url"] or rec["title"]
                    entries.append(rec)
    return feed_title, entries[:25]


async def fetch_rss_feed(url: str) -> tuple[str | None, list[dict[str, str]]]:
    """Скачивает и разбирает RSS/Atom ленту (с защитой от SSRF)."""
    if not await asyncio.to_thread(_check_public_host_sync, url):
        raise ValueError("Недопустимый или локальный адрес ленты")
    timeout = aiohttp.ClientTimeout(total=15, connect=7)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": USER_AGENT}) as session:
        async with session.get(url, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status}")
            raw = await resp.text(errors="replace")
    return await asyncio.to_thread(parse_feed_xml, raw)


async def check_single_feed(feed: dict[str, Any], db, now_iso: str, day_str: str) -> int:
    """Проверяет одну RSS-ленту и сохраняет новые статьи в Копилку."""
    try:
        feed_title, entries = await fetch_rss_feed(feed["url"])
    except Exception as e:
        log.warning("RSS fetch failed (%s): %s", feed["url"], e)
        db.update_rss_state(feed["id"], last_checked=now_iso)
        return 0

    added = 0
    last_guid = feed.get("last_guid")
    newest_guid = entries[0]["guid"] if entries else last_guid
    uid = int(feed["user_id"])

    for entry in entries:
        if last_guid and entry["guid"] == last_guid:
            break
        url = entry["url"]
        if url and db.find_by_url(uid, url):
            continue
        fields = db.apply_rules_to_fields(
            uid,
            {
                "user_id": uid,
                "kind": "link" if url else "note",
                "category": "links" if url else "notes",
                "name": entry["title"] or url[:120],
                "url": url or None,
                "text": entry["summary"] or None,
                "summary": entry["summary"][:220] if entry["summary"] else None,
                "tags": "#rss",
                "source": feed_title or feed.get("title") or "RSS",
                "created_at": now_iso,
                "day": day_str,
            },
        )
        db.add_item(**fields)
        added += 1
        if added >= 10:
            break

    db.update_rss_state(feed["id"], title=feed_title, last_guid=newest_guid, last_checked=now_iso)
    return added
