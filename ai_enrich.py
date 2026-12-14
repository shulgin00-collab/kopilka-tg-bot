"""ИИ-обогащение материалов: расшифровка голосовых/кружков, мультимодальный OCR и саммари."""
from __future__ import annotations

import asyncio
import base64
import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any

import aiohttp

from categories import CATEGORIES
from config import MB, Config

log = logging.getLogger("collector.ai")

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
MAX_INLINE_BYTES = 18 * MB


async def call_gemini(
    cfg: Config,
    parts: list[dict[str, Any]],
    *,
    system_instruction: str | None = None,
    max_output_tokens: int = 1024,
) -> str | None:
    """Отправляет запрос в Gemini REST API. Возвращает текст ответа или None при отсутствии ключа/ошибке."""
    if not cfg.gemini_api_key:
        return None
    url = f"{GEMINI_API_BASE}/{cfg.gemini_model}:generateContent"
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_output_tokens},
    }
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

    timeout = aiohttp.ClientTimeout(total=45, connect=10)
    headers = {"Content-Type": "application/json", "x-goog-api-key": cfg.gemini_api_key}
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                if resp.status >= 400:
                    body = await resp.text()
                    log.warning("Gemini API HTTP %s: %s", resp.status, body[:300])
                    return None
                data = await resp.json()
    except Exception as e:
        log.warning("Gemini API call failed: %s", e)
        return None

    try:
        cands = data.get("candidates") or []
        if not cands:
            return None
        out_parts = cands[0].get("content", {}).get("parts") or []
        text = "".join(p.get("text", "") for p in out_parts).strip()
        text = text.replace("\u2014", "-")
        return text or None
    except Exception:
        return None


async def transcribe_media(path: Path, mime_type: str | None, cfg: Config) -> str | None:
    """Расшифровывает речь из голосового сообщения, аудио или видеокружка через Gemini API."""
    if not cfg.gemini_api_key or not path.exists():
        return None
    size = path.stat().st_size
    if size == 0 or size > MAX_INLINE_BYTES:
        return None
    raw_b64 = await asyncio.to_thread(lambda: base64.b64encode(path.read_bytes()).decode("ascii"))
    mime = mime_type or ("video/mp4" if path.suffix.lower() == ".mp4" else "audio/ogg")
    prompt = (
        "Точно расшифруй речь из этого медиафайла на языке оригинала. "
        "Верни только чистый текст расшифровки с нормальной пунктуацией, без вводных фраз и комментариев. "
        "Если разборчивой речи нет, верни пустую строку."
    )
    transcript = await call_gemini(
        cfg,
        [{"inline_data": {"mime_type": mime, "data": raw_b64}}, {"text": prompt}],
        max_output_tokens=2048,
    )
    if transcript:
        txt_sidecar = path.with_suffix(path.suffix + ".txt")
        await asyncio.to_thread(txt_sidecar.write_text, transcript, "utf-8")
    return transcript


async def ocr_with_gemini(path: Path, mime_type: str | None, cfg: Config) -> str | None:
    """Извлекает текст со скриншота, фото документа или скана PDF через Gemini API."""
    if not cfg.gemini_api_key or not path.exists():
        return None
    size = path.stat().st_size
    if size == 0 or size > MAX_INLINE_BYTES:
        return None
    raw_b64 = await asyncio.to_thread(lambda: base64.b64encode(path.read_bytes()).decode("ascii"))
    ext = path.suffix.lower().lstrip(".")
    default_mime = "application/pdf" if ext == "pdf" else f"image/{'jpeg' if ext in ('jpg', 'jpeg') else ext or 'png'}"
    prompt = (
        "Извлеки весь видимый текст с этого изображения или документа без искажений. "
        "Верни только распознанный текст. Если текста нет, верни пустую строку."
    )
    return await call_gemini(
        cfg,
        [{"inline_data": {"mime_type": mime_type or default_mime, "data": raw_b64}}, {"text": prompt}],
        max_output_tokens=2048,
    )


def extractive_summary(text: str | None, max_len: int = 220) -> str | None:
    """Быстрая локальная выжимка без внешнего ИИ (первые содержательные предложения)."""
    if not text:
        return None
    cleaned = re.sub(r"\s+", " ", text).strip().replace("\u2014", "-")
    if len(cleaned) < 120:
        return None
    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    acc: list[str] = []
    cur = 0
    for s in sentences:
        s = s.strip()
        if len(s) < 15:
            continue
        if cur + len(s) + 1 > max_len and acc:
            break
        acc.append(s)
        cur += len(s) + 1
        if len(acc) >= 2:
            break
    result = " ".join(acc) if acc else cleaned[:max_len].rsplit(" ", 1)[0] + "..."
    return result[:max_len]


async def summarize_item_text(text: str | None, cfg: Config) -> str | None:
    """Строит краткую аннотацию материала (через Gemini API при наличии ключа, иначе экстрактивно)."""
    if not text or len(text.strip()) < 160:
        return None
    if cfg.gemini_api_key:
        snippet = text.strip()[:12_000]
        prompt = (
            "Сделай очень краткую и информативную аннотацию этого материала на русском языке "
            "(1-2 предложения, до 220 символов, без вводных слов и без длинного тире):\n\n" + snippet
        )
        ai_sum = await call_gemini(cfg, [{"text": prompt}], max_output_tokens=180)
        if ai_sum:
            return ai_sum[:260]
    return extractive_summary(text)


def build_local_digest_overview(items: list[dict]) -> str | None:
    """Аналитическая сводка по материалам дня без облачного ИИ."""
    if not items:
        return None
    by_cat: Counter[str] = Counter(it["category"] for it in items)
    tags: Counter[str] = Counter()
    sources: Counter[str] = Counter()
    for it in items:
        for t in (it.get("tags") or "").split():
            tags[t] += 1
        if it.get("source"):
            sources[it["source"]] += 1

    cat_str = ", ".join(f"{CATEGORIES.get(c, (c, ''))[0].lower()}: {n}" for c, n in by_cat.most_common(5))
    bullets = [f"Собрано материалов: {len(items)} ({cat_str})."]
    if tags:
        top_tags = ", ".join(f"{t} ({n})" for t, n in tags.most_common(5))
        bullets.append(f"Ключевые темы и теги: {top_tags}.")
    if sources:
        top_src = ", ".join(f"{s} ({n})" for s, n in sources.most_common(3))
        bullets.append(f"Основные источники пересылки: {top_src}.")
    highlights = [
        (it.get("name") or it.get("summary") or it.get("text") or "")[:90].strip()
        for it in items
        if it.get("summary") or it.get("kind") in ("link", "note")
    ]
    highlights = [h.replace("\n", " ").replace("\u2014", "-") for h in highlights if h][:3]
    if highlights:
        bullets.append("Заметные записи: " + "; ".join(highlights) + ".")
    return "\n".join(f"- {b}" for b in bullets)


async def summarize_digest_items(items: list[dict], cfg: Config) -> str | None:
    """Формирует краткую сводку дня (3-5 пунктов) для шапки почтового дайджеста."""
    if not items:
        return None
    if cfg.gemini_api_key:
        brief_lines: list[str] = []
        for it in items[:40]:
            cat_title = CATEGORIES.get(it["category"], ("Прочее", ""))[0]
            body = it.get("summary") or it.get("extracted_text") or it.get("text") or it.get("url") or ""
            body = re.sub(r"\s+", " ", body).strip()[:240]
            tag_part = f" [{it['tags']}]" if it.get("tags") else ""
            brief_lines.append(f"[{cat_title}] {it.get('name') or ''}{tag_part}: {body}")
        prompt = (
            "На основе списка собранных за день материалов составь краткую сводку дня на русском языке "
            "из 3-4 маркированных пунктов (каждый пункт начинается с '- ', без длинного тире, по сути контента):\n\n"
            + "\n".join(brief_lines)
        )
        ai_overview = await call_gemini(cfg, [{"text": prompt}], max_output_tokens=360)
        if ai_overview:
            return ai_overview
    return build_local_digest_overview(items)
