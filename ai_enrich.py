"""ИИ-обогащение материалов: расшифровка голосовых/кружков, мультимодальный OCR и саммари."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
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


async def auto_tag_item(
    text: str | None,
    title_hint: str | None,
    cfg: Config,
) -> tuple[list[str], str | None]:
    """Подбирает 2-4 релевантных #тега и краткую суть через Gemini (с локальным фолбэком)."""
    source = "\n".join(p.strip() for p in (title_hint or "", text or "") if p and p.strip())
    if len(source) < 12:
        return [], None

    if cfg.gemini_api_key:
        prompt = (
            "Проанализируй материал и верни строго две строки на русском языке (без длинного тире):\n"
            "TAGS: 2-4 коротких тега через пробел в формате #слово (нижний регистр, без пробелов внутри тега)\n"
            "SUMMARY: 1 короткое предложение сути (до 140 символов)\n\n"
            + source[:8000]
        )
        raw = await call_gemini(cfg, [{"text": prompt}], max_output_tokens=160)
        if raw:
            tags: list[str] = []
            summary: str | None = None
            for line in raw.splitlines():
                low = line.strip().lower()
                if low.startswith("tags:"):
                    found = re.findall(r"#([a-zA-Zа-яА-ЯёЁ][\w\-]{1,28})", line, flags=re.UNICODE)
                    for t in found:
                        tag_s = f"#{t.lower()}"
                        if tag_s not in tags:
                            tags.append(tag_s)
                elif low.startswith("summary:"):
                    s = line.split(":", 1)[1].strip().replace("\u2014", "-")
                    if s:
                        summary = s[:200]
            if tags or summary:
                return tags[:4], summary

    # Локальный эвристический фолбэк по частым словам
    stop = {
        "это", "как", "для", "или", "что", "при", "под", "над", "без", "про", "все", "его",
        "она", "они", "так", "уже", "есть", "быть", "того", "этого", "через", "после", "перед",
        "the", "and", "for", "with", "from", "that", "this", "http", "https", "www", "html",
    }
    words = [w.lower() for w in re.findall(r"[a-zA-Zа-яА-ЯёЁ]{4,18}", source) if w.lower() not in stop]
    top = [f"#{w}" for w, _ in Counter(words).most_common(3)]
    return top, extractive_summary(text, max_len=160)


async def ask_knowledge_base(
    question: str,
    items: list[dict],
    cfg: Config,
    *,
    history: list[dict[str, str]] | None = None,
    mode: str = "answer",
) -> str:
    """Отвечает на вопрос по найденным материалам Копилки (диалоговый RAG через Gemini с фолбэком)."""
    q = (question or "").strip()
    if not q:
        return "Задайте вопрос, чтобы поискать ответ в Копилке."
    if not items:
        return "В Копилке не нашлось подходящих материалов по этому вопросу."

    context_blocks: list[str] = []
    for it in items[:10]:
        cat_title = CATEGORIES.get(it["category"], ("Прочее", ""))[0]
        title = it.get("name") or it.get("url") or f"Заметка #{it['id']}"
        body = it.get("summary") or it.get("extracted_text") or it.get("text") or it.get("url") or ""
        body = re.sub(r"\s+", " ", body).strip()[:1500]
        tags = f" | теги: {it['tags']}" if it.get("tags") else ""
        context_blocks.append(f"[#{it['id']} | {cat_title} | {it['created_at'][:10]}{tags}] {title}\n{body}")

    if cfg.gemini_api_key:
        hist_txt = ""
        if history:
            h_lines = [f"{m.get('role', 'user')}: {(m.get('text') or '')[:300]}" for m in history[-6:]]
            hist_txt = "Предыдущий диалог:\n" + "\n".join(h_lines) + "\n\n"
        mode_hint = (
            "Сравни эти материалы и оформи ответ в виде компактной Markdown-таблицы + короткого вывода."
            if mode == "compare"
            else (
                "Сделай структурированный конспект по всем этим материалам с ключевыми выводами."
                if mode == "summary"
                else "Ответь на вопрос пользователя чётко и по делу."
            )
        )
        prompt = (
            "Ты личный ассистент базы знаний «Копилка». Отвечай на русском языке, "
            "опираясь ТОЛЬКО на приведённые фрагменты. Обязательно ссылайся на номера материалов в формате [#ID]. "
            f"Не используй длинное тире. {mode_hint}\n\n"
            f"{hist_txt}Вопрос: {q}\n\nМатериалы:\n" + "\n\n".join(context_blocks)
        )
        ans = await call_gemini(cfg, [{"text": prompt}], max_output_tokens=900)
        if ans:
            return ans.replace("\u2014", "-")

    lines = [f"Найдено релевантных материалов: {len(items[:5])}"]
    for it in items[:5]:
        title = it.get("name") or it.get("url") or f"Заметка #{it['id']}"
        snippet = re.sub(r"\s+", " ", it.get("summary") or it.get("extracted_text") or it.get("text") or "").strip()[:180]
        lines.append(f"- [#{it['id']}] {title}" + (f": {snippet}" if snippet else ""))
    return "\n".join(lines)


def _local_hash_embedding(text: str, dim: int = 64) -> list[float]:
    """Компактный локальный вектор по словам и триграммам (работает офлайн без API)."""
    vec = [0.0] * dim
    tokens = re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9]{2,}", (text or "").lower())
    if not tokens:
        return vec
    for tok in tokens[:500]:
        grams = [tok] + ([tok[i : i + 3] for i in range(len(tok) - 2)] if len(tok) >= 4 else [])
        for g in grams:
            h = int(hashlib.md5(g.encode("utf-8")).hexdigest()[:8], 16)
            idx = h % dim
            sign = 1.0 if (h & 1) == 0 else -1.0
            vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 4) for v in vec]


async def compute_embedding(text: str, cfg: Config) -> list[float]:
    """Вычисляет векторное представление текста (Gemini embedding-001 с локальным фолбэком)."""
    clean = re.sub(r"\s+", " ", text or "").strip()[:4000]
    if not clean:
        return []
    if cfg.gemini_api_key:
        url = f"{GEMINI_API_BASE}/gemini-embedding-001:embedContent"
        payload = {"model": "models/gemini-embedding-001", "content": {"parts": [{"text": clean}]}, "outputDimensionality": 128}
        headers = {"Content-Type": "application/json", "x-goog-api-key": cfg.gemini_api_key}
        try:
            timeout = aiohttp.ClientTimeout(total=15, connect=6)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    if resp.status < 400:
                        data = await resp.json()
                        vals = (data.get("embedding") or {}).get("values")
                        if vals and isinstance(vals, list):
                            return [round(float(x), 5) for x in vals]
        except Exception as e:
            log.debug("Gemini embedding fallback: %s", e)
    return _local_hash_embedding(clean)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


async def semantic_search_items(query: str, items: list[dict], cfg: Config, top_k: int = 30) -> list[dict]:
    """Семантическое ранжирование материалов по смысловой близости к запросу."""
    if not query or not items:
        return []
    q_vec = await compute_embedding(query, cfg)
    if not q_vec:
        return []
    scored: list[tuple[float, dict]] = []
    for it in items:
        vec: list[float] = []
        if it.get("embedding"):
            try:
                parsed = json.loads(it["embedding"])
                if isinstance(parsed, list) and len(parsed) == len(q_vec):
                    vec = parsed
            except Exception:
                pass
        if not vec:
            txt = " ".join(
                str(it.get(k) or "") for k in ("name", "tags", "summary", "text", "extracted_text", "url")
            )[:2000]
            vec = _local_hash_embedding(txt, dim=len(q_vec))
        sim = cosine_similarity(q_vec, vec)
        if sim > 0.05:
            scored.append((sim, it))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [it for _, it in scored[:top_k]]
