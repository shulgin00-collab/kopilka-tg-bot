"""Telegram-бот «Копилка»: принимает ссылки, файлы, медиа, заметки и «папки» (ZIP),
сортирует их по формату, дате и #тегам, индексирует содержимое (FTS5/OCR/STT),
синхронизирует с Obsidian, ежедневно присылает дайджест и отдаёт витрину в вебе."""
from __future__ import annotations

import asyncio
import html
import logging
import mimetypes
import re
import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from ai_enrich import (
    ask_knowledge_base,
    auto_tag_item,
    compute_embedding,
    ocr_with_gemini,
    semantic_search_items,
    summarize_digest_items,
    summarize_item_text,
    transcribe_media,
)
from archive import build_zips, extract_member, iter_zip_members, safe_name, unique_path
from categories import CATEGORIES, categorize, find_category
from cloud import build_signed_export_token, build_signed_file_token
from cloud_sync import (
    CLOUD_PROVIDERS,
    download_from_cloud_url,
    is_cloud_url,
    pull_from_cloud_target,
    sync_all_items_to_target,
    sync_item_to_clouds,
)
from config import MB, Config, load_config
from db import DB, extract_tags, normalize_tags
from extractor import IMAGE_OCR_EXTENSIONS, extract_file_text
from mailer import build_digest, send_mail
from obsidian import sync_day_note
from rss_poller import check_single_feed
from scraper import fetch_page_snapshot
from webapp import effective_web_token, start_web_server
from ytdlp_dl import download_media_url, is_media_url

log = logging.getLogger("collector")
router = Router()

cfg: Config
db: DB
bot: Bot
scheduler: AsyncIOScheduler | None = None
_bg_tasks: set[asyncio.Task] = set()

URL_RE = re.compile(r"(?i)\b((?:https?://|www\.)[^\s<>\"'«»]+)")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
REL_RE = re.compile(r"^\+?(\d+)\s*(m|min|м|мин|h|ч|час|d|д|дн)$", re.IGNORECASE)

MEDIA_GROUP_DELAY = 0.8
_media_groups: dict[tuple[int, str], dict] = {}

HELP = """<b>📥 Копилка материалов</b>

Просто присылайте мне что угодно - с телефона или компьютера:
• ссылки (подтяну заголовок, описание и офлайн-копию статьи);
• файлы, PDF, Word, Excel, фото/сканы, видео, аудио, голосовые;
• <b>#теги</b> прямо в тексте или подписи (<code>#проект #отчёт</code>);
• пересланные посты - сохраню источник канала/автора;
• <b>папки</b> - упакуйте в ZIP, я распакую и разложу содержимое.

<b>Просмотр и поиск</b>
/menu - категории, теги и Mini App витрина
/today - материалы за сегодня
/day 12.12.2026 - материалы за день
/list [категория или #тег] - последние материалы
/tags - все хештеги
/search запрос - полнотекстовый поиск (названия, статьи, PDF, DOCX, XLSX, OCR)
/get 15 16 - прислать материалы по ID
/zip [дата1] [дата2] [категория] [#тег] - скачать архивом

<b>Организация и инструменты</b>
/move 15 видео - сменить категорию
/tag 15 #проект #важно - задать теги (<code>/tag 15 -</code> очистить)
/remind 15 завтра 10:00 - напомнить о материале (<code>+2ч</code>, <code>суббота</code>)
/reminders - активные напоминания
/ytdl 15 [audio] - скачать видео/аудио по ссылке через yt-dlp
/del 15 - удалить материал
/clear - очистить все файлы и ссылки
/web - ссылка на веб-витрину
/obsidian - синхронизация базы знаний Obsidian

<b>Почта</b>
/setemail you@mail.ru - адрес для дайджеста
/settime 21:00 - время ежедневной отправки
/digest - отправить дайджест прямо сейчас
/settings - настройки и статистика"""

COMMANDS = [
    BotCommand(command="menu", description="Категории, теги и витрина"),
    BotCommand(command="fav", description="Избранные материалы"),
    BotCommand(command="inbox", description="Входящие (непрочитанные)"),
    BotCommand(command="review", description="Быстрый разбор Входящих"),
    BotCommand(command="ask", description="Спросить Копилку (ИИ-поиск)"),
    BotCommand(command="rss", description="RSS-подписки и авто-сбор"),
    BotCommand(command="cloud", description="Облака (5 сервисов) и автосинк"),
    BotCommand(command="today", description="Материалы за сегодня"),
    BotCommand(command="day", description="Материалы за дату"),
    BotCommand(command="list", description="Последние материалы"),
    BotCommand(command="tags", description="Список #тегов"),
    BotCommand(command="search", description="Полнотекстовый поиск"),
    BotCommand(command="get", description="Получить по ID"),
    BotCommand(command="zip", description="Скачать архивом за период"),
    BotCommand(command="remind", description="Напомнить о материале"),
    BotCommand(command="trash", description="Корзина (хранение 7 дней)"),
    BotCommand(command="web", description="Веб-витрина материалов"),
    BotCommand(command="digest", description="Отправить дайджест на почту"),
    BotCommand(command="clear", description="Очистить все файлы и ссылки"),
    BotCommand(command="settings", description="Настройки и статистика"),
    BotCommand(command="help", description="Справка"),
]


# ------------------------- вспомогательные функции -------------------------

def h(value) -> str:
    return html.escape(str(value or ""))


def now_local() -> datetime:
    return datetime.now(cfg.tz)


def _spawn_bg(coro) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


def fmt_size(n: int | None) -> str:
    val = float(n or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if val < 1024 or unit == "ГБ":
            return f"{val:.0f} {unit}" if unit == "Б" else f"{val:.1f} {unit}"
        val /= 1024
    return ""


def parse_day(s: str) -> str | None:
    s = s.strip().lower()
    today = now_local().date()
    if s in ("", "сегодня", "today"):
        return today.isoformat()
    if s in ("вчера", "yesterday"):
        return (today - timedelta(days=1)).isoformat()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    try:
        return datetime.strptime(f"{s}.{today.year}", "%d.%m.%Y").date().isoformat()
    except ValueError:
        return None


def parse_remind_time(spec: str, base: datetime | None = None) -> datetime | None:
    """Разбирает время напоминания: '+2ч', '+30м', '18:30', 'завтра 10:00', 'суббота', '15.12 09:00'."""
    now = base or now_local()
    s = re.sub(r"\s+", " ", (spec or "").strip().lower())
    if not s:
        return None

    m_rel = REL_RE.match(s)
    if m_rel:
        val, unit = int(m_rel.group(1)), m_rel.group(2)[0]
        if unit in ("m", "м"):
            return now + timedelta(minutes=max(1, val))
        if unit in ("h", "ч"):
            return now + timedelta(hours=max(1, val))
        return now + timedelta(days=max(1, val))

    m_time = TIME_RE.match(s)
    if m_time:
        cand = now.replace(hour=int(m_time.group(1)), minute=int(m_time.group(2)), second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(days=1)
        return cand

    weekdays = {
        "понедельник": 0, "пн": 0, "вторник": 1, "вт": 1, "среда": 2, "ср": 2,
        "четверг": 3, "чт": 3, "пятница": 4, "пт": 4, "суббота": 5, "сб": 5,
        "воскресенье": 6, "вс": 6,
    }
    parts = s.split(" ")
    hh, mm = 9, 0
    if len(parts) >= 2 and TIME_RE.match(parts[-1]):
        tm = TIME_RE.match(parts[-1])
        assert tm is not None
        hh, mm = int(tm.group(1)), int(tm.group(2))
        date_part = " ".join(parts[:-1])
    else:
        date_part = s

    if date_part in ("завтра", "tomorrow"):
        d = now.date() + timedelta(days=1)
        return datetime(d.year, d.month, d.day, hh, mm, tzinfo=now.tzinfo)
    if date_part in ("послезавтра",):
        d = now.date() + timedelta(days=2)
        return datetime(d.year, d.month, d.day, hh, mm, tzinfo=now.tzinfo)
    if date_part in weekdays:
        target_wd = weekdays[date_part]
        days_ahead = (target_wd - now.weekday()) % 7 or 7
        d = now.date() + timedelta(days=days_ahead)
        return datetime(d.year, d.month, d.day, hh, mm, tzinfo=now.tzinfo)

    parsed_d = parse_day(date_part)
    if parsed_d:
        dt_d = datetime.strptime(parsed_d, "%Y-%m-%d").date()
        cand = datetime(dt_d.year, dt_d.month, dt_d.day, hh, mm, tzinfo=now.tzinfo)
        if cand > now:
            return cand
    return None


def _parse_ids(args: str | None) -> list[int]:
    return [int(t) for t in re.split(r"[\s,;]+", (args or "").strip()) if t.isdigit()]


def ru_day(day: str) -> str:
    return datetime.strptime(day, "%Y-%m-%d").strftime("%d.%m.%Y")


def extract_forward_source(message: Message) -> tuple[str | None, str | None]:
    """Извлекает название источника и ссылку на оригинал для пересланного сообщения."""
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        otype = getattr(origin, "type", "")
        if otype == "channel" and getattr(origin, "chat", None):
            ch = origin.chat
            uname = getattr(ch, "username", None)
            title = getattr(ch, "title", None) or (f"@{uname}" if uname else "Канал")
            mid = getattr(origin, "message_id", None)
            url = f"https://t.me/{uname}/{mid}" if uname and mid else (f"https://t.me/{uname}" if uname else None)
            if uname and f"@{uname}".lower() not in title.lower():
                title = f"{title} (@{uname})"
            return title, url
        if otype == "user" and getattr(origin, "sender_user", None):
            u = origin.sender_user
            uname = getattr(u, "username", None)
            full = getattr(u, "full_name", None) or getattr(u, "first_name", None) or "Пользователь"
            if uname:
                full = f"{full} (@{uname})"
            return full, None
        if otype == "hidden_user" and getattr(origin, "sender_user_name", None):
            return str(origin.sender_user_name), None
        if otype == "chat" and getattr(origin, "sender_chat", None):
            ch = origin.sender_chat
            return getattr(ch, "title", None) or "Чат", None

    f_chat = getattr(message, "forward_from_chat", None)
    if f_chat is not None:
        uname = getattr(f_chat, "username", None)
        title = getattr(f_chat, "title", None) or (f"@{uname}" if uname else "Канал")
        mid = getattr(message, "forward_from_message_id", None)
        url = f"https://t.me/{uname}/{mid}" if uname and mid else None
        return title, url
    f_user = getattr(message, "forward_from", None)
    if f_user is not None:
        return getattr(f_user, "full_name", None) or getattr(f_user, "first_name", None), None
    f_name = getattr(message, "forward_sender_name", None)
    if f_name:
        return str(f_name), None
    return None, None


def item_line(it: dict) -> str:
    emoji = CATEGORIES.get(it["category"], ("", "📦"))[1]
    when = f"{it['created_at'][8:10]}.{it['created_at'][5:7]} {it['created_at'][11:16]}"
    if it["kind"] == "link":
        body = f'<a href="{h(it["url"])}">{h(it["name"] or it["url"])}</a>'
    elif it["kind"] == "note":
        body = h((it["text"] or "").replace("\n", " ")[:90])
    else:
        body = f"{h(it['name'])} · {fmt_size(it['size'])}"
        if not it["path"]:
            body += " · ☁️ только в Telegram"
    folder = f" 📁{h(it['folder'])}" if it.get("folder") else ""
    tags = f" <i>{h(it['tags'])}</i>" if it.get("tags") else ""
    src = f" ↩️{h(it['source'])}" if it.get("source") else ""
    return f"{emoji} <code>{it['id']}</code> {when} - {body}{folder}{src}{tags}"


def item_actions_kb(item_id: int, *, media_dl: bool = False, cloud_dl: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="⬇ Скачать", callback_data=f"act:dl:{item_id}")
    kb.button(text="⭐", callback_data=f"act:fav:{item_id}")
    kb.button(text="📁 Категория", callback_data=f"act:cat:{item_id}")
    kb.button(text="🏷 Тег", callback_data=f"act:tag:{item_id}")
    kb.button(text="✨ ИИ-теги", callback_data=f"act:aitag:{item_id}")
    kb.button(text="✅ Архив", callback_data=f"act:arch:{item_id}")
    kb.button(text="⏰ Напомнить", callback_data=f"act:rem:{item_id}")
    kb.button(text="🗑 В корзину", callback_data=f"act:del:{item_id}")
    if cfg.web_public_url and cfg.web_public_url.lower().startswith("https://"):
        base = cfg.web_public_url.rstrip("/")
        kb.button(text="🌐 Карточка", web_app=WebAppInfo(url=f"{base}/item/{item_id}"))
    if cloud_dl:
        kb.button(text="☁ Скачать из облака", callback_data=f"clouddl:{item_id}")
    if media_dl and cfg.ytdlp_enabled:
        kb.button(text="🎬 Скачать видео", callback_data=f"ytdl:v:{item_id}")
        kb.button(text="🎧 Скачать аудио", callback_data=f"ytdl:a:{item_id}")
    kb.adjust(4, 4, 2)
    return kb.as_markup()


async def sync_obsidian_for_day(uid: int, day: str) -> None:
    if not cfg.obsidian_sync:
        return
    day_items = db.list_items(uid, day_from=day, day_to=day)
    await asyncio.to_thread(sync_day_note, cfg, day_items, day)


async def answer_long(message: Message, header: str, lines: list[str], reply_markup=None) -> None:
    """Отправляет список, разбивая его на сообщения не длиннее лимита Telegram."""
    chunks, cur = [], header
    for line in lines:
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + line
    chunks.append(cur)
    for i, chunk in enumerate(chunks):
        await message.answer(chunk, reply_markup=reply_markup if i == len(chunks) - 1 else None)


def day_keyboard(day: str):
    kb = InlineKeyboardBuilder()
    kb.button(text="🗜 Скачать ZIP", callback_data=f"dayzip:{day}")
    kb.button(text="📬 На почту", callback_data=f"daymail:{day}")
    return kb.as_markup()


# ------------------------- доступ -------------------------

class AccessMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None or user.id not in cfg.allowed_users:
            uid = user.id if user else "?"
            if isinstance(event, Message):
                await event.answer(
                    f"⛔ Доступ закрыт.\nВаш Telegram ID: <code>{uid}</code>\n"
                    "Добавьте его в ALLOWED_USERS в файле .env и перезапустите бота."
                )
            elif isinstance(event, CallbackQuery):
                await event.answer("Доступ закрыт", show_alert=True)
            return None
        return await handler(event, data)


# ------------------------- сохранение и обогащение -------------------------

def extract_urls(message: Message) -> list[str]:
    raw_text = message.text if isinstance(getattr(message, "text", None), str) else None
    raw_cap = message.caption if isinstance(getattr(message, "caption", None), str) else None
    text = raw_text or raw_cap or ""
    entities = (message.entities if raw_text else None) or (message.caption_entities if raw_cap else None) or []
    found: list[str] = []
    for e in entities:
        if e.type == "url":
            found.append(e.extract_from(text))
        elif e.type == "text_link" and e.url:
            found.append(e.url)
    found += URL_RE.findall(text)
    result: list[str] = []
    for u in found:
        u = u.strip().rstrip(".,;:!?)]}»")
        if not re.match(r"(?i)^[a-z][a-z0-9+.\-]*://", u):
            u = "https://" + u
        if u not in result:
            result.append(u)
    return result


def save_links(
    uid: int,
    urls: list[str],
    context: str | None,
    ts: datetime,
    *,
    tags: str | list[str] | None = None,
    source: str | None = None,
    source_url: str | None = None,
) -> tuple[list[int], list[int]]:
    saved_ids: list[int] = []
    dup_ids: list[int] = []
    norm_tags = normalize_tags(tags if tags is not None else extract_tags(context))
    for u in urls:
        dup = db.find_by_url(uid, u)
        if dup:
            dup_ids.append(dup["id"])
            continue
        domain = urlparse(u).netloc.lower().removeprefix("www.") or u
        fields = db.apply_rules_to_fields(
            uid,
            {
                "user_id": uid,
                "kind": "link",
                "category": "links",
                "name": domain,
                "url": u,
                "text": context,
                "tags": norm_tags,
                "source": source,
                "source_url": source_url,
                "created_at": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "day": ts.strftime("%Y-%m-%d"),
            },
        )
        saved_ids.append(db.add_item(**fields))
    return saved_ids, dup_ids


async def enrich_saved_link(uid: int, item_id: int, url: str, day: str, ts: datetime) -> None:
    if not cfg.fetch_page_meta:
        return
    try:
        dest_dir = cfg.storage_dir / "links" / day
        snap = await fetch_page_snapshot(url, dest_dir, save_html=cfg.save_offline_html, saved_at=ts)
        updates: dict = {}
        if snap.get("title"):
            updates["name"] = snap["title"]
        if snap.get("snapshot_path"):
            updates["path"] = snap["snapshot_path"]
            p = Path(snap["snapshot_path"])
            if p.exists():
                updates["size"] = p.stat().st_size
        if snap.get("og_image"):
            updates["og_image"] = snap["og_image"]
        if snap.get("read_minutes"):
            updates["read_minutes"] = int(snap["read_minutes"])
        if snap.get("text"):
            updates["extracted_text"] = snap["text"]
            summary = await summarize_item_text(snap["text"], cfg)
            if summary:
                updates["summary"] = summary
            emb = await compute_embedding((snap.get("title") or "") + " " + snap["text"][:3000], cfg)
            if emb:
                import json as _json
                updates["embedding"] = _json.dumps(emb)
        if updates:
            db.update_item(uid, item_id, **updates)
            await sync_obsidian_for_day(uid, day)
    except Exception as e:
        log.debug("enrich_saved_link error for #%s: %s", item_id, e)


async def enrich_saved_media_ai(
    uid: int,
    item_id: int,
    path: Path,
    mime: str | None,
    tg_type: str,
    day: str,
    already_extracted: str | None,
    notify_msg: Message | None = None,
) -> None:
    """Асинхронное ИИ-обогащение: расшифровка голосовых/кружков, облачный OCR и саммари."""
    try:
        extracted = already_extracted
        if tg_type in ("voice", "video_note") and cfg.gemini_api_key:
            transcript = await transcribe_media(path, mime, cfg)
            if transcript:
                extracted = transcript
                db.update_item(uid, item_id, extracted_text=transcript)
                if notify_msg is not None:
                    preview = transcript if len(transcript) <= 900 else transcript[:900] + "..."
                    await notify_msg.reply(f"🗣 <b>Расшифровка ID <code>{item_id}</code>:</b>\n{h(preview)}")

        ext = path.suffix.lower().lstrip(".")
        if not extracted and cfg.gemini_api_key and (ext in IMAGE_OCR_EXTENSIONS or ext == "pdf"):
            ocr_txt = await ocr_with_gemini(path, mime, cfg)
            if ocr_txt:
                extracted = ocr_txt
                db.update_item(uid, item_id, extracted_text=ocr_txt)

        if extracted:
            summary = await summarize_item_text(extracted, cfg)
            if summary:
                db.update_item(uid, item_id, summary=summary)
        await sync_obsidian_for_day(uid, day)
    except Exception as e:
        log.debug("enrich_saved_media_ai error for #%s: %s", item_id, e)


def unpack_folder(
    uid: int,
    zpath: Path,
    original_name: str,
    ts: datetime,
    *,
    tags: str | None = None,
    source: str | None = None,
    source_url: str | None = None,
) -> str:
    folder = safe_name(Path(original_name).stem, 80)
    day = ts.strftime("%Y-%m-%d")
    base = unique_path(cfg.storage_dir / "folders" / day / folder)
    counts: dict[str, int] = {}
    remaining = cfg.unpack_max_mb * MB
    try:
        for zf, info, parts in iter_zip_members(zpath, cfg.unpack_max_mb * MB):
            if len(parts) > 1 and parts[0] == folder:  # «Проект.zip/Проект/...» -> без повтора
                parts = parts[1:]
            dest = extract_member(zf, info, base, parts, max_bytes=remaining)
            real_size = dest.stat().st_size
            remaining -= real_size
            cat = categorize(parts[-1])
            extracted = extract_file_text(dest, cfg.tesseract_cmd)
            db.add_item(
                user_id=uid,
                kind="file",
                category=cat,
                name="/".join(parts),
                path=str(dest),
                size=real_size,
                folder=folder,
                tags=tags,
                source=source,
                source_url=source_url,
                extracted_text=extracted,
                created_at=ts.strftime("%Y-%m-%d %H:%M:%S"),
                day=day,
            )
            counts[cat] = counts.get(cat, 0) + 1
    except ValueError as e:
        shutil.rmtree(base, ignore_errors=True)
        return f"\n⚠️ Архив не распакован: {h(e)}."
    except Exception as e:
        shutil.rmtree(base, ignore_errors=True)
        log.warning("unpack failed: %s", e)
        return "\n⚠️ Архив не удалось распаковать (повреждён или защищён паролем)."
    if not counts:
        return ""
    summary = ", ".join(f"{CATEGORIES[c][1]} {n}" for c, n in counts.items())
    return f"\n📁 Распакован как папка «{h(folder)}»: {sum(counts.values())} файлов ({summary})"


async def _flush_media_group(key: tuple[int, str]) -> None:
    await asyncio.sleep(MEDIA_GROUP_DELAY)
    entry = _media_groups.pop(key, None)
    if not entry:
        return
    msg: Message = entry["message"]
    lines: list[str] = entry["lines"]
    await answer_long(msg, f"<b>✅ Альбом ({len(lines)} шт.)</b>", lines)


async def _queue_media_group_reply(message: Message, line: str) -> None:
    key = (message.chat.id, str(message.media_group_id))
    entry = _media_groups.get(key)
    if entry is None:
        entry = {"message": message, "lines": [], "task": None}
        _media_groups[key] = entry
    entry["lines"].append(line)
    if entry["task"] is not None:
        entry["task"].cancel()
    entry["task"] = asyncio.create_task(_flush_media_group(key))


async def store_file(
    message: Message,
    file_id: str,
    filename: str,
    mime: str | None,
    size: int | None,
    tg_type: str,
    file_unique_id: str | None = None,
) -> None:
    uid = message.from_user.id
    if file_unique_id and (dup := db.find_by_file_unique_id(uid, file_unique_id)):
        reply = f"♻️ Уже в копилке · {h(dup['name'])} · ID <code>{dup['id']}</code>"
        if message.media_group_id:
            await _queue_media_group_reply(message, reply)
        else:
            await message.reply(reply)
        return

    ts = now_local()
    day = ts.strftime("%Y-%m-%d")
    category = categorize(filename, mime)
    caption = getattr(message, "caption", None)
    tags_str = normalize_tags(extract_tags(caption))
    source, source_url = extract_forward_source(message)
    path: Path | None = None
    extracted: str | None = None
    warning = ""

    if size and size > cfg.tg_download_limit:
        warning = (
            "Файл больше 20 МБ - Telegram не позволяет ботам скачивать такие файлы. "
            "Он сохранён в каталоге и выдаётся по /get, но не попадёт в ZIP и письмо."
        )
    else:
        dest = unique_path(cfg.storage_dir / category / day / f"{ts:%H%M%S}_{safe_name(filename)}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            await message.bot.download(file_id, destination=dest, timeout=600)
            path = dest
            size = size or dest.stat().st_size
            extracted = await asyncio.to_thread(extract_file_text, dest, cfg.tesseract_cmd)
        except (TelegramAPIError, OSError, asyncio.TimeoutError) as e:
            dest.unlink(missing_ok=True)
            warning = f"Не удалось скачать файл на диск ({h(e)}); он доступен по /get."

    item_id = db.add_item(
        user_id=uid,
        kind="file",
        category=category,
        name=filename,
        path=str(path) if path else None,
        text=caption,
        size=size or 0,
        tg_file_id=file_id,
        file_unique_id=file_unique_id,
        tg_type=tg_type,
        tags=tags_str,
        source=source,
        source_url=source_url,
        extracted_text=extracted,
        created_at=ts.strftime("%Y-%m-%d %H:%M:%S"),
        day=day,
    )

    title, emoji = CATEGORIES[category]
    reply = f"✅ {emoji} <b>{title}</b> · {h(filename)} · {fmt_size(size)} · ID <code>{item_id}</code>"
    if source:
        reply += f"\n↩️ Источник: {h(source)}"
    if tags_str:
        reply += f"\n🏷 Теги: <i>{h(tags_str)}</i>"
    if warning:
        reply += f"\n⚠️ {warning}"
    if path and cfg.unpack_zip and path.suffix.lower() == ".zip":
        reply += await asyncio.to_thread(
            unpack_folder,
            uid,
            path,
            filename,
            ts,
            tags=tags_str,
            source=source,
            source_url=source_url,
        )
    urls = extract_urls(message) if caption else []
    if urls:
        saved_ids, dup_ids = save_links(uid, urls, caption, ts, tags=tags_str, source=source, source_url=source_url)
        for lid in saved_ids:
            lit = db.get_item(uid, lid)
            if lit and lit.get("url"):
                _spawn_bg(enrich_saved_link(uid, lid, lit["url"], day, ts))
                _spawn_bg(sync_item_to_clouds(uid, lit, db, cfg))
        if saved_ids:
            reply += f"\n🔗 Из подписи сохранено ссылок: {len(saved_ids)}"
        if dup_ids:
            reply += f"\n♻️ Дубликаты ссылок: {', '.join(f'<code>{i}</code>' for i in dup_ids)}"

    await sync_obsidian_for_day(uid, day)
    if (saved_it := db.get_item(uid, item_id)):
        _spawn_bg(sync_item_to_clouds(uid, saved_it, db, cfg))
    if path is not None:
        _spawn_bg(enrich_saved_media_ai(uid, item_id, path, mime, tg_type, day, extracted, message))
    elif size and size > cfg.tg_download_limit and cfg.web_public_url:
        reply += f"\n💡 Файлы до <b>{cfg.max_upload_mb} МБ (2 ГБ)</b> можно загрузить через веб-витрину: {cfg.web_public_url}"

    if message.media_group_id:
        await _queue_media_group_reply(message, reply)
    else:
        await message.reply(reply, reply_markup=item_actions_kb(item_id))


@router.message(F.animation)
async def on_animation(m: Message):
    a = m.animation
    await store_file(
        m, a.file_id, a.file_name or f"animation_{a.file_unique_id}.mp4",
        a.mime_type or "video/mp4", a.file_size, "animation", a.file_unique_id,
    )


@router.message(F.document)
async def on_document(m: Message):
    d = m.document
    await store_file(
        m, d.file_id, d.file_name or f"file_{d.file_unique_id}",
        d.mime_type, d.file_size, "document", d.file_unique_id,
    )


@router.message(F.photo)
async def on_photo(m: Message):
    p = m.photo[-1]
    await store_file(
        m, p.file_id, f"photo_{now_local():%Y%m%d_%H%M%S}_{p.file_unique_id[-6:]}.jpg",
        "image/jpeg", p.file_size, "photo", p.file_unique_id,
    )


@router.message(F.video)
async def on_video(m: Message):
    v = m.video
    await store_file(
        m, v.file_id, v.file_name or f"video_{now_local():%Y%m%d_%H%M%S}.mp4",
        v.mime_type or "video/mp4", v.file_size, "video", v.file_unique_id,
    )


@router.message(F.audio)
async def on_audio(m: Message):
    a = m.audio
    ext = mimetypes.guess_extension(a.mime_type or "") or ".mp3"
    ext = {".mpga": ".mp3", ".mpeg": ".mp3", ".oga": ".ogg"}.get(ext, ext)
    base = " - ".join(x for x in (a.performer, a.title) if x)
    name = a.file_name or (f"{base}{ext}" if base else f"audio_{a.file_unique_id}{ext}")
    await store_file(m, a.file_id, name, a.mime_type, a.file_size, "audio", a.file_unique_id)


@router.message(F.voice)
async def on_voice(m: Message):
    v = m.voice
    if (m.caption or "").strip().startswith("?"):
        tmp_dir = Path(tempfile.mkdtemp())
        try:
            vp = tmp_dir / "q.ogg"
            await m.bot.download(v.file_id, destination=vp, timeout=120)
            q_txt = await transcribe_media(vp, "audio/ogg", cfg)
            if not q_txt:
                await m.reply("Не удалось распознать голосовой вопрос (проверьте GEMINI_API_KEY).")
                return
            found = db.list_items(m.from_user.id, query=q_txt, limit=8, newest_first=True)
            if not found:
                pool = db.list_items(m.from_user.id, limit=120, newest_first=True)
                found = await semantic_search_items(q_txt, pool, cfg, top_k=8)
            ans = await ask_knowledge_base(q_txt, found, cfg)
            await m.reply(f"🎤 <i>{h(q_txt)}</i>\n\n<b>✨ Ответ Копилки:</b>\n{h(ans)}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return
    await store_file(
        m, v.file_id, f"voice_{now_local():%Y%m%d_%H%M%S}.ogg",
        "audio/ogg", v.file_size, "voice", v.file_unique_id,
    )


@router.message(F.video_note)
async def on_video_note(m: Message):
    v = m.video_note
    await store_file(
        m, v.file_id, f"circle_{now_local():%Y%m%d_%H%M%S}.mp4",
        "video/mp4", v.file_size, "video_note", v.file_unique_id,
    )


# ------------------------- команды -------------------------

@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(m: Message):
    db.get_user(m.from_user.id, cfg.digest_time)
    await m.answer(HELP)


@router.message(Command("menu"))
async def cmd_menu(m: Message):
    await show_menu(m, m.from_user.id)


async def show_menu(m: Message, uid: int):
    stats = {r["category"]: r["cnt"] for r in db.stats(uid)}
    dash = db.get_dashboard_stats(uid)
    cnts = dash["counts"]
    kb = InlineKeyboardBuilder()
    for key, (title, emoji) in CATEGORIES.items():
        if stats.get(key):
            kb.button(text=f"{emoji} {title} ({stats[key]})", callback_data=f"cat:{key}")
    kb.button(text=f"⭐ Избранное ({cnts['favorites']})", callback_data="menu:fav")
    kb.button(text="📅 Сегодня", callback_data=f"day:{now_local().date().isoformat()}")
    if db.list_tags(uid):
        kb.button(text="🏷 Все теги", callback_data="tags:all")
    if cnts["trash"]:
        kb.button(text=f"🗑 Корзина ({cnts['trash']})", callback_data="menu:trash")
    kb.button(text="⬇ Скачать всё (ZIP)", callback_data="dl:all")
    kb.button(text="📬 Дайджест сейчас", callback_data="digest")
    if cfg.web_public_url and cfg.web_public_url.lower().startswith("https://"):
        base_u = cfg.web_public_url.rstrip("/")
        kb.button(text="🌐 Витрина (Mini App)", web_app=WebAppInfo(url=base_u))
        kb.button(text="☁ Облака (5 сервисов)", web_app=WebAppInfo(url=f"{base_u}/cloud"))
    kb.button(text="🧹 Очистить всё", callback_data="clear:ask")
    kb.adjust(2)
    total = sum(stats.values())
    await m.answer(f"<b>Всего материалов: {total}</b>\nВыберите категорию или действие:", reply_markup=kb.as_markup())


@router.message(Command("fav"))
async def cmd_fav(m: Message):
    items = db.list_items(m.from_user.id, status="favorites", newest_first=True, limit=50)
    if not items:
        await m.answer("В избранном пока пусто. Нажмите ⭐ под любым материалом.")
        return
    await answer_long(m, f"<b>⭐ Избранное ({len(items)}):</b>", [item_line(i) for i in items])


@router.message(Command("inbox"))
async def cmd_inbox(m: Message):
    items = db.list_items(m.from_user.id, status="inbox", newest_first=True, limit=50)
    if not items:
        await m.answer("Входящие пусты - все материалы разобраны!")
        return
    await answer_long(m, f"<b>📥 Входящие ({len(items)}):</b>", [item_line(i) for i in items])


@router.message(Command("trash"))
async def cmd_trash(m: Message):
    items = db.list_trash(m.from_user.id)
    if not items:
        await m.answer("🗑 Корзина пуста.")
        return
    kb = InlineKeyboardBuilder()
    for it in items[:6]:
        kb.button(text=f"↩ Вернуть #{it['id']}", callback_data=f"trash:restore:{it['id']}")
    kb.button(text="🧹 Очистить корзину", callback_data="trash:empty")
    kb.adjust(2)
    await answer_long(
        m,
        f"<b>🗑 Корзина ({len(items)}, хранится 7 дней):</b>",
        [item_line(i) for i in items[:30]],
        reply_markup=kb.as_markup(),
    )


@router.message(Command("ask"))
async def cmd_ask(m: Message, command: CommandObject):
    question = (command.args or "").strip()
    if not question:
        await m.answer("Задайте вопрос после команды. Пример: <code>/ask какой срок сдачи договора?</code>")
        return
    found = db.list_items(m.from_user.id, query=question, limit=8, newest_first=True)
    if not found:
        pool = db.list_items(m.from_user.id, limit=120, newest_first=True)
        found = await semantic_search_items(question, pool, cfg, top_k=8)
    ans = await ask_knowledge_base(question, found, cfg)
    await m.answer(f"<b>✨ Ответ по базе Копилки:</b>\n\n{h(ans)}")


def _review_card(uid: int, offset: int = 0) -> tuple[str, InlineKeyboardMarkup | None]:
    items = db.list_items(uid, status="inbox", newest_first=True, limit=1, offset=max(0, offset))
    total = db.count_items(uid, status="inbox")
    if not items:
        return "🎉 Все входящие материалы разобраны!", None
    it = items[0]
    cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
    title = it.get("name") or it.get("url") or (it.get("text") or "")[:120] or f"#{it['id']}"
    snippet = (it.get("summary") or it.get("extracted_text") or it.get("text") or "")[:360]
    text = (
        f"<b>📥 Разбор Входящих ({offset + 1}/{total})</b>\n"
        f"{emoji} <b>{h(cat_title)}</b> · ID <code>{it['id']}</code> · {h(it['created_at'][:16])}\n"
        f"{h(title)}"
        + (f"\n\n{h(snippet)}" if snippet else "")
        + (f"\n🏷 {h(it['tags'])}" if it.get("tags") else "")
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="⭐ Избр.", callback_data=f"rev:fav:{it['id']}:{offset}")
    kb.button(text="📌 Закреп", callback_data=f"rev:pin:{it['id']}:{offset}")
    kb.button(text="✅ Готово", callback_data=f"rev:arch:{it['id']}:{offset}")
    kb.button(text="🗑 Корзина", callback_data=f"rev:trash:{it['id']}:{offset}")
    if offset + 1 < total:
        kb.button(text="➡ Следующая", callback_data=f"rev:next:{it['id']}:{offset + 1}")
    kb.adjust(2, 2, 1)
    return text, kb.as_markup()


@router.message(Command("review"))
async def cmd_review(m: Message):
    txt, kb = _review_card(m.from_user.id, 0)
    await m.answer(txt, reply_markup=kb)


@router.callback_query(F.data.startswith("rev:"))
async def cb_review(c: CallbackQuery):
    _, act, raw_id, raw_off = c.data.split(":", 3)
    uid = c.from_user.id
    item_id, off = int(raw_id), int(raw_off)
    if act == "fav":
        val = db.toggle_favorite(uid, item_id)
        await c.answer("⭐ В избранном" if val else "Убрано из избранного")
    elif act == "pin":
        val = db.toggle_pin(uid, item_id)
        await c.answer("📌 Закреплено" if val else "Откреплено")
    elif act == "arch":
        db.toggle_archive(uid, item_id, True)
        await c.answer("✅ Перенесено в архив")
    elif act == "trash":
        db.soft_delete_item(uid, item_id, now_local().strftime("%Y-%m-%d %H:%M:%S"))
        await c.answer("🗑 В корзине")
    else:
        await c.answer()
    txt, kb = _review_card(uid, off)
    try:
        await c.message.edit_text(txt, reply_markup=kb)
    except TelegramAPIError:
        await c.message.answer(txt, reply_markup=kb)


@router.message(Command("rss"))
async def cmd_rss(m: Message, command: CommandObject):
    uid = m.from_user.id
    args = (command.args or "").strip().split(maxsplit=1)
    sub = args[0].lower() if args else "list"
    if sub == "add" and len(args) == 2:
        fid = db.add_rss(uid, args[1].strip())
        await m.answer(f"📡 RSS-подписка добавлена (ID <code>{fid}</code>). Проверить сейчас: <code>/rss check</code>")
        return
    if sub == "del" and len(args) == 2 and args[1].strip().isdigit():
        ok = db.delete_rss(uid, int(args[1].strip()))
        await m.answer("Подписка удалена." if ok else "Подписка не найдена.")
        return
    if sub == "check":
        now = now_local()
        added = 0
        for feed in db.list_rss(uid, enabled_only=True):
            added += await check_single_feed(feed, db, now.strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d"))
        await m.answer(f"📡 Проверка RSS завершена. Новых материалов: <b>{added}</b>.")
        return
    feeds = db.list_rss(uid)
    if not feeds:
        await m.answer("📡 RSS-подписок пока нет.\nДобавить: <code>/rss add https://habr.com/ru/rss/articles/</code>")
        return
    lines = [f"<code>{f['id']}</code> · {h(f.get('title') or f['url'])}\n{h(f['url'])}" for f in feeds]
    await answer_long(m, f"<b>📡 RSS-подписки ({len(feeds)}):</b>\nУдалить: <code>/rss del ID</code> · Проверить: <code>/rss check</code>\n", lines)


@router.message(Command("today"))
async def cmd_today(m: Message):
    await show_day(m, m.from_user.id, now_local().date().isoformat())


@router.message(Command("day"))
async def cmd_day(m: Message, command: CommandObject):
    day = parse_day(command.args or "")
    if not day:
        await m.answer("Не понял дату. Примеры: <code>/day 12.12.2026</code>, <code>/day вчера</code>")
        return
    await show_day(m, m.from_user.id, day)


async def show_day(m: Message, uid: int, day: str):
    items = db.list_items(uid, day_from=day, day_to=day)
    if not items:
        await m.answer(f"За {ru_day(day)} ничего не сохранено.")
        return
    lines = []
    for key, (title, emoji) in CATEGORIES.items():
        group = [i for i in items if i["category"] == key]
        if group:
            lines.append(f"\n<b>{emoji} {title} ({len(group)})</b>")
            lines += [item_line(i) for i in group]
    await answer_long(m, f"<b>📅 {ru_day(day)} - {len(items)} материалов</b>", lines, day_keyboard(day))


@router.message(Command("list"))
async def cmd_list(m: Message, command: CommandObject):
    arg = (command.args or "").strip()
    if arg.startswith("#"):
        await show_tag_items(m, m.from_user.id, arg)
        return
    category = find_category(arg) if arg else None
    if arg and not category:
        names = ", ".join(t.lower() for t, _ in CATEGORIES.values())
        await m.answer(f"Неизвестная категория. Доступны: {names} (или укажите <code>#тег</code>)")
        return
    await show_category(m, m.from_user.id, category)


async def show_category(m: Message, uid: int, category: str | None):
    items = db.list_items(uid, category=category, limit=30, newest_first=True)
    title = CATEGORIES[category][0] if category else "Все категории"
    if not items:
        await m.answer(f"{title}: пока пусто.")
        return
    kb = None
    if category:
        b = InlineKeyboardBuilder()
        b.button(text="🗜 Скачать всю категорию ZIP", callback_data=f"catzip:{category}")
        kb = b.as_markup()
    await answer_long(m, f"<b>{title}: последние {len(items)}</b>", [item_line(i) for i in items], kb)


async def show_tag_items(m: Message, uid: int, tag: str):
    clean = f"#{tag.strip().lstrip('#').lower()}"
    items = db.list_items(uid, tag=clean, limit=40, newest_first=True)
    if not items:
        await m.answer(f"По тегу <i>{h(clean)}</i> ничего не найдено.")
        return
    b = InlineKeyboardBuilder()
    b.button(text=f"🗜 Скачать {clean} в ZIP", callback_data=f"tagzip:{clean[1:]}")
    await answer_long(m, f"<b>🏷 {h(clean)}: найдено {len(items)}</b>", [item_line(i) for i in items], b.as_markup())


@router.message(Command("tags"))
async def cmd_tags(m: Message):
    await send_tags_overview(m, m.from_user.id)


async def send_tags_overview(m: Message, uid: int):
    tags = db.list_tags(uid)
    if not tags:
        await m.answer("Тегов пока нет. Добавляйте <code>#тег</code> в текст/подпись или командой <code>/tag ID #тег</code>.")
        return
    kb = InlineKeyboardBuilder()
    for t, cnt in tags[:24]:
        kb.button(text=f"{t} ({cnt})", callback_data=f"tagview:{t[1:]}")
    kb.adjust(3)
    lines = [f"{h(t)} - {cnt} шт." for t, cnt in tags]
    await answer_long(m, f"<b>🏷 Ваши теги ({len(tags)}):</b>", lines, kb.as_markup())


@router.message(Command("tag"))
async def cmd_tag(m: Message, command: CommandObject):
    raw = (command.args or "").strip()
    parts = raw.split(maxsplit=1)
    if not parts or not parts[0].isdigit():
        await m.answer("Пример: <code>/tag 15 #учёба #отчёт</code> (очистить: <code>/tag 15 -</code>)")
        return
    item_id = int(parts[0])
    it = db.get_item(m.from_user.id, item_id)
    if not it:
        await m.answer(f"ID {item_id} не найден.")
        return
    rest = parts[1].strip() if len(parts) > 1 else ""
    if rest in ("-", "off", "нет", "clear"):
        db.update_item(m.from_user.id, item_id, tags=None)
        await sync_obsidian_for_day(m.from_user.id, it["day"])
        await m.answer(f"🏷 Теги материала <code>{item_id}</code> очищены.")
        return
    new_tags = normalize_tags(rest)
    if not new_tags:
        await m.answer("Укажите хотя бы один тег: <code>/tag 15 #проект</code>")
        return
    db.update_item(m.from_user.id, item_id, tags=new_tags)
    await sync_obsidian_for_day(m.from_user.id, it["day"])
    await m.answer(f"🏷 Материалу <code>{item_id}</code> заданы теги: <i>{h(new_tags)}</i>")


@router.message(Command("move"))
async def cmd_move(m: Message, command: CommandObject):
    parts = (command.args or "").strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[0].isdigit():
        await m.answer("Пример: <code>/move 15 документы</code>")
        return
    item_id = int(parts[0])
    cat = find_category(parts[1])
    if not cat:
        names = ", ".join(t.lower() for t, _ in CATEGORIES.values())
        await m.answer(f"Неизвестная категория. Доступны: {names}")
        return
    msg_txt = await move_item_category(m.from_user.id, item_id, cat)
    await m.answer(msg_txt)


async def move_item_category(uid: int, item_id: int, new_cat: str) -> str:
    it = db.get_item(uid, item_id)
    if not it:
        return f"ID {item_id} не найден."
    updates: dict = {"category": new_cat}
    if it["kind"] == "file" and it.get("path") and not it.get("folder"):
        old_p = Path(it["path"])
        if old_p.exists():
            new_dest = unique_path(cfg.storage_dir / new_cat / it["day"] / old_p.name)
            new_dest.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(shutil.move, str(old_p), str(new_dest))
            updates["path"] = str(new_dest)
    db.update_item(uid, item_id, **updates)
    await sync_obsidian_for_day(uid, it["day"])
    title, emoji = CATEGORIES[new_cat]
    return f"📁 Материал <code>{item_id}</code> перемещён в категорию {emoji} <b>{title}</b>."


@router.message(Command("search"))
async def cmd_search(m: Message, command: CommandObject):
    q = (command.args or "").strip()
    if len(q) < 2:
        await m.answer("Укажите запрос: <code>/search договор</code>")
        return
    items = db.list_items(m.from_user.id, query=q, limit=40, newest_first=True)
    if not items:
        await m.answer("Ничего не найдено.")
        return
    await answer_long(m, f"<b>🔎 «{h(q)}»: найдено {len(items)}</b>", [item_line(i) for i in items])


@router.message(Command("get"))
async def cmd_get(m: Message, command: CommandObject):
    ids = _parse_ids(command.args)
    if not ids:
        await m.answer("Укажите ID: <code>/get 15</code> или <code>/get 15 16 17</code>")
        return
    for item_id in ids[:20]:
        it = db.get_item(m.from_user.id, item_id)
        if not it:
            await m.answer(f"ID {item_id} не найден.")
        else:
            await send_item(m.chat.id, it)


async def send_item(chat_id: int, it: dict) -> None:
    if it["kind"] == "link":
        extra = f"\n<i>{h(it['summary'])}</i>" if it.get("summary") else ""
        await bot.send_message(chat_id, f"🔗 <code>{it['id']}</code> <b>{h(it.get('name') or '')}</b>\n{h(it['url'])}{extra}")
        return
    if it["kind"] == "note":
        note_text = it["text"] or ""
        prefix = f"📝 <code>{it['id']}</code>\n"
        buf = prefix
        for line in note_text.splitlines(keepends=True) or [note_text]:
            while len(buf) + len(h(line)) > 3900:
                if buf != prefix and buf:
                    await bot.send_message(chat_id, buf)
                    buf = ""
                else:
                    take = min(len(line), 2000)
                    await bot.send_message(chat_id, buf + h(line[:take]))
                    line = line[take:]
                    buf = ""
            buf += h(line)
        if buf:
            await bot.send_message(chat_id, buf)
        return
    caption = f"<code>{it['id']}</code> · {h(it['name'])}"
    if it.get("tags"):
        caption += f" · {h(it['tags'])}"
    senders = {
        "photo": bot.send_photo,
        "video": bot.send_video,
        "audio": bot.send_audio,
        "voice": bot.send_voice,
        "animation": bot.send_animation,
        "document": bot.send_document,
    }
    if it["tg_file_id"]:
        try:
            if it["tg_type"] == "video_note":
                await bot.send_video_note(chat_id, it["tg_file_id"])
            else:
                await senders.get(it["tg_type"], bot.send_document)(chat_id, it["tg_file_id"], caption=caption)
            return
        except TelegramBadRequest as e:
            log.info("resend by file_id failed: %s", e)
    path = Path(it["path"]) if it["path"] else None
    if path and path.exists() and path.stat().st_size <= cfg.tg_upload_limit:
        await bot.send_document(chat_id, FSInputFile(path, filename=Path(it["name"]).name), caption=caption)
    else:
        await bot.send_message(chat_id, f"⚠️ Не удалось отправить <code>{it['id']}</code> {h(it['name'])}.")


@router.message(Command("del"))
async def cmd_del(m: Message, command: CommandObject):
    ids = _parse_ids(command.args)
    done = []
    affected_days: set[str] = set()
    for item_id in ids:
        it = db.get_item(m.from_user.id, item_id)
        if it:
            if it["path"]:
                Path(it["path"]).unlink(missing_ok=True)
            affected_days.add(it["day"])
            db.delete_item(m.from_user.id, item_id)
            done.append(str(item_id))
    for d in affected_days:
        await sync_obsidian_for_day(m.from_user.id, d)
    await m.answer(f"🗑 Удалено: {', '.join(done)}" if done else "Нечего удалять. Пример: <code>/del 15</code>")


async def clear_all_user_items(uid: int) -> tuple[int, int]:
    """Полностью очищает все файлы, ссылки, заметки и напоминания пользователя."""
    items, rem_ids = db.clear_user_data(uid)
    freed = 0
    affected_days: set[str] = set()
    for it in items:
        if it.get("day"):
            affected_days.add(it["day"])
        if it.get("path"):
            p = Path(it["path"])
            try:
                if p.exists() and p.is_file():
                    freed += p.stat().st_size
                    p.unlink(missing_ok=True)
            except OSError:
                pass
            sidecar = p.with_name(p.name + ".txt")
            try:
                if sidecar.exists() and sidecar.is_file():
                    freed += sidecar.stat().st_size
                    sidecar.unlink(missing_ok=True)
            except OSError:
                pass
    for rid in rem_ids:
        if scheduler and scheduler.get_job(f"rem_{rid}"):
            scheduler.remove_job(f"rem_{rid}")
    for d in affected_days:
        await sync_obsidian_for_day(uid, d)
    return len(items), freed


def _clear_confirm_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Да, удалить всё", callback_data="clear:confirm")
    kb.button(text="❌ Отмена", callback_data="clear:cancel")
    kb.adjust(2)
    return kb.as_markup()


@router.message(Command("clear"))
async def cmd_clear(m: Message):
    rows = db.stats(m.from_user.id)
    total = sum(r["cnt"] for r in rows)
    total_size = sum(r["size"] for r in rows)
    if total == 0:
        await m.answer("🧹 Копилка уже пуста.")
        return
    await m.answer(
        f"⚠️ <b>Удалить ВСЕ материалы из Копилки?</b>\n"
        f"Будут удалены все файлы, ссылки, заметки и напоминания: <b>{total} шт.</b> ({fmt_size(total_size)}).\n"
        f"Это действие нельзя отменить.",
        reply_markup=_clear_confirm_kb(),
    )


@router.message(Command("zip"))
async def cmd_zip(m: Message, command: CommandObject):
    raw_args = (command.args or "").strip()
    tokens = raw_args.split() if raw_args else ["сегодня"]
    category = None
    tag = None
    days: list[str] = []
    for t in tokens:
        if t.startswith("#") and len(t) > 1:
            tag = f"#{t.lstrip('#').lower()}"
        elif (d := parse_day(t)):
            days.append(d)
        elif (c := find_category(t)):
            category = c
        else:
            await m.answer(f"Не понял «{h(t)}». Пример: <code>/zip 01.12 12.12 видео #проект</code>")
            return
    day_from = days[0] if days else (None if (tag or category) and raw_args else now_local().date().isoformat())
    day_to = days[1] if len(days) > 1 else day_from
    if day_from and day_to and day_from > day_to:
        day_from, day_to = day_to, day_from
    items = db.list_items(m.from_user.id, category=category, tag=tag, day_from=day_from, day_to=day_to)
    if day_from and day_to:
        label = ru_day(day_from) if day_from == day_to else f"{ru_day(day_from)}-{ru_day(day_to)}"
    else:
        label = "выборка"
    if category:
        label += f" {CATEGORIES[category][0]}"
    if tag:
        label += f" {tag[1:]}"
    await send_zip(m.chat.id, items, label)


async def send_zip(chat_id: int, items: list[dict], label: str) -> None:
    on_disk = [i for i in items if i["kind"] in ("file", "link") and i.get("path") and Path(i["path"]).exists()]
    fits = [i for i in on_disk if Path(i["path"]).stat().st_size <= cfg.tg_upload_limit]
    separately = [i for i in items if i["kind"] == "file" and i not in fits]
    texts = [i for i in items if i["kind"] in ("link", "note")]
    if not (fits or texts or separately):
        await bot.send_message(chat_id, "За выбранный период материалов нет.")
        return

    await bot.send_message(chat_id, f"⏳ Собираю архив: {len(items)} материалов…")
    tmp_root = cfg.storage_dir / ".tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=tmp_root))
    try:
        if fits or texts:
            parts = await asyncio.to_thread(build_zips, fits, texts, tmp, f"Копилка {label}", cfg.tg_upload_limit)
            for n, p in enumerate(parts, 1):
                cap = f"🗜 {h(label)}" + (f" - часть {n} из {len(parts)}" if len(parts) > 1 else "")
                await bot.send_document(chat_id, FSInputFile(p), caption=cap)
        for it in separately:
            await send_item(chat_id, it)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------- напоминания -------------------------

async def fire_reminder(reminder_id: int) -> None:
    rem = db.get_reminder(reminder_id)
    if not rem or rem["sent"]:
        return
    db.mark_reminder_sent(reminder_id)
    uid = rem["user_id"]
    it = db.get_item(uid, rem["item_id"])
    if not it:
        return
    try:
        await bot.send_message(uid, f"⏰ <b>Напоминание о материале ID <code>{it['id']}</code>:</b>\n{item_line(it)}")
        await send_item(uid, it)
    except TelegramAPIError as e:
        log.warning("reminder send failed: %s", e)


def schedule_reminder_job(reminder_id: int, dt: datetime) -> None:
    if scheduler is None:
        return
    run_dt = max(dt, now_local() + timedelta(seconds=2))
    scheduler.add_job(
        fire_reminder,
        DateTrigger(run_date=run_dt, timezone=cfg.tz),
        args=[reminder_id],
        id=f"rem_{reminder_id}",
        replace_existing=True,
        misfire_grace_time=86400,
    )


def create_user_reminder(uid: int, item_id: int, dt: datetime) -> int:
    rem_str = dt.strftime("%Y-%m-%d %H:%M:%S")
    rem_id = db.add_reminder(uid, item_id, rem_str)
    schedule_reminder_job(rem_id, dt)
    return rem_id


@router.message(Command("remind"))
async def cmd_remind(m: Message, command: CommandObject):
    parts = (command.args or "").strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[0].isdigit():
        await m.answer(
            "Примеры:\n"
            "<code>/remind 15 +2ч</code>\n"
            "<code>/remind 15 завтра 10:00</code>\n"
            "<code>/remind 15 суббота</code>"
        )
        return
    item_id = int(parts[0])
    it = db.get_item(m.from_user.id, item_id)
    if not it:
        await m.answer(f"ID {item_id} не найден.")
        return
    dt = parse_remind_time(parts[1])
    if not dt:
        await m.answer("Не удалось распознать время. Примеры: <code>+30м</code>, <code>+3ч</code>, <code>завтра 09:00</code>, <code>15.12 14:00</code>")
        return
    create_user_reminder(m.from_user.id, item_id, dt)
    await m.answer(f"⏰ Напомню о материале <code>{item_id}</code>: <b>{dt:%d.%m.%Y в %H:%M}</b>.")


@router.message(Command("reminders"))
async def cmd_reminders(m: Message):
    rems = db.list_reminders(m.from_user.id, pending_only=True)
    if not rems:
        await m.answer("Активных напоминаний нет. Создайте кнопкой под материалом или командой <code>/remind ID завтра 10:00</code>.")
        return
    lines = []
    kb = InlineKeyboardBuilder()
    for r in rems[:20]:
        it = db.get_item(m.from_user.id, r["item_id"])
        title = (it.get("name") or it.get("url") or (it.get("text") or "")[:40]) if it else f"ID {r['item_id']}"
        lines.append(f"• <b>{h(r['remind_at'][:16])}</b> - ID <code>{r['item_id']}</code> ({h(title)})")
        kb.button(text=f"❌ Отменить #{r['item_id']} ({r['remind_at'][11:16]})", callback_data=f"delrem:{r['id']}")
    kb.adjust(1)
    await answer_long(m, f"<b>⏰ Активные напоминания ({len(rems)}):</b>", lines, kb.as_markup())


# ------------------------- yt-dlp, Obsidian и веб-витрина -------------------------

async def run_ytdlp_for_user(message: Message, uid: int, url: str, audio_only: bool, tags: str | None = None) -> None:
    if not cfg.ytdlp_enabled:
        await message.answer("Скачивание через yt-dlp отключено в настройках.")
        return
    cat = "audio" if audio_only else "video"
    ts = now_local()
    day = ts.strftime("%Y-%m-%d")
    dest_dir = cfg.storage_dir / cat / day
    status_msg = await message.answer(f"⏳ Скачиваю {'аудио' if audio_only else 'видео'} по ссылке…")
    try:
        fpath = await download_media_url(
            url, dest_dir, audio_only=audio_only, max_mb=cfg.ytdlp_max_mb, filename_prefix=f"{ts:%H%M%S}"
        )
    except Exception as e:
        await status_msg.edit_text(f"❌ {h(e)}")
        return

    fsize = fpath.stat().st_size
    item_id = db.add_item(
        user_id=uid,
        kind="file",
        category=cat,
        name=fpath.name,
        path=str(fpath),
        url=url,
        size=fsize,
        tags=tags,
        created_at=ts.strftime("%Y-%m-%d %H:%M:%S"),
        day=day,
    )
    await sync_obsidian_for_day(uid, day)
    title, emoji = CATEGORIES[cat]
    await status_msg.edit_text(
        f"✅ {emoji} <b>{title}</b> скачано · {h(fpath.name)} · {fmt_size(fsize)} · ID <code>{item_id}</code>",
        reply_markup=item_actions_kb(item_id),
    )
    if fsize <= cfg.tg_upload_limit:
        try:
            await message.answer_document(FSInputFile(fpath), caption=f"<code>{item_id}</code> · {h(fpath.name)}")
        except TelegramAPIError:
            pass


@router.message(Command("ytdl"))
async def cmd_ytdl(m: Message, command: CommandObject):
    tokens = (command.args or "").strip().split()
    if not tokens:
        await m.answer("Пример: <code>/ytdl 15</code> (видео по ID ссылки) или <code>/ytdl https://youtu.be/... audio</code>")
        return
    audio_only = any(t.lower() in ("audio", "mp3", "аудио") for t in tokens[1:])
    target = tokens[0]
    tags = None
    if target.isdigit():
        it = db.get_item(m.from_user.id, int(target))
        if not it or not it.get("url"):
            await m.answer(f"Ссылка с ID {target} не найдена.")
            return
        url = it["url"]
        tags = it.get("tags")
    else:
        url = target if target.startswith(("http://", "https://")) else "https://" + target
    await run_ytdlp_for_user(m, m.from_user.id, url, audio_only, tags=tags)


@router.message(Command("obsidian"))
async def cmd_obsidian(m: Message):
    if not cfg.obsidian_sync:
        await m.answer("Синхронизация с Obsidian отключена (OBSIDIAN_SYNC=false).")
        return
    items = db.list_items(m.from_user.id)
    days = sorted({i["day"] for i in items})
    for d in days:
        await sync_obsidian_for_day(m.from_user.id, d)
    await m.answer(
        f"📓 <b>Хранилище Obsidian синхронизировано</b>\n"
        f"Папка Vault: <code>{h(cfg.obsidian_dir)}</code>\n"
        f"Дневных заметок: <b>{len(days)}</b> (всего материалов: {len(items)})."
    )


@router.message(Command("web"))
async def cmd_web(m: Message):
    if cfg.web_port <= 0 and not cfg.web_public_url:
        await m.answer("Веб-витрина отключена (WEB_PORT=0).")
        return
    tok = effective_web_token(cfg)
    base = cfg.web_public_url.rstrip("/") if cfg.web_public_url else f"http://{'127.0.0.1' if cfg.web_host in ('0.0.0.0', '::') else cfg.web_host}:{cfg.web_port}"
    url = f"{base}/?token={tok}"
    kb = None
    if cfg.web_public_url and cfg.web_public_url.lower().startswith("https://"):
        b = InlineKeyboardBuilder()
        b.button(text="🌐 Открыть Mini App", web_app=WebAppInfo(url=cfg.web_public_url))
        kb = b.as_markup()
    await m.answer(
        f"🌐 <b>Веб-витрина «Копилка»</b>\n"
        f"Ссылка для браузера: <a href=\"{h(url)}\">{h(base)}</a>\n"
        f"Токен доступа: <code>{h(tok)}</code>",
        reply_markup=kb,
    )


# ------------------------- почта и настройки -------------------------

@router.message(Command("setemail"))
async def cmd_setemail(m: Message, command: CommandObject):
    email = (command.args or "").strip()
    if email.lower() in ("off", "нет", "-"):
        db.set_email(m.from_user.id, None)
        await m.answer("Адрес удалён. Будет использоваться адрес по умолчанию из .env (если задан).")
        return
    if not EMAIL_RE.match(email):
        await m.answer("Укажите адрес: <code>/setemail you@example.com</code>")
        return
    db.get_user(m.from_user.id, cfg.digest_time)
    db.set_email(m.from_user.id, email)
    await m.answer(f"📬 Дайджест будет приходить на <b>{h(email)}</b>.")


@router.message(Command("settime"))
async def cmd_settime(m: Message, command: CommandObject):
    match = TIME_RE.match((command.args or "").strip())
    if not match:
        await m.answer("Укажите время в формате ЧЧ:ММ, например <code>/settime 21:30</code>")
        return
    hhmm = f"{int(match[1]):02d}:{match[2]}"
    db.get_user(m.from_user.id, cfg.digest_time)
    db.set_digest_time(m.from_user.id, hhmm)
    schedule_user(m.from_user.id, hhmm)
    await m.answer(f"⏰ Дайджест будет отправляться ежедневно в <b>{hhmm}</b> ({cfg.tz.key}).")


@router.message(Command("settings"))
async def cmd_settings(m: Message):
    u = db.get_user(m.from_user.id, cfg.digest_time)
    stats = db.stats(m.from_user.id)
    tags = db.list_tags(m.from_user.id)
    rems = db.list_reminders(m.from_user.id, pending_only=True)
    total_cnt = sum(r["cnt"] for r in stats)
    total_size = sum(r["size"] for r in stats)
    email = u["email"] or (f"{cfg.email_to} (по умолчанию)" if cfg.email_to else "не задан - /setemail")
    lines = [
        "<b>⚙️ Настройки</b>",
        f"Почта: {h(email)}",
        f"Время дайджеста: {u['digest_time']} ({cfg.tz.key})",
        f"SMTP: {'настроен' if cfg.smtp_ready else '❌ не настроен в .env'}",
        f"ИИ (Gemini STT/OCR/Summary): {'включён' if cfg.gemini_api_key else 'выключен (локальный режим)'}",
        f"Obsidian Vault: {'включён' if cfg.obsidian_sync else 'выключен'}",
        f"Веб-витрина: {f'порт {cfg.web_port}' if cfg.web_port > 0 else 'выключена'}",
        f"Тегов: {len(tags)} · Активных напоминаний: {len(rems)}",
        "",
        f"<b>📊 Хранилище: {total_cnt} материалов, {fmt_size(total_size)}</b>",
    ]
    for key, (title, emoji) in CATEGORIES.items():
        r = next((x for x in stats if x["category"] == key), None)
        if r:
            lines.append(f"{emoji} {title}: {r['cnt']}" + (f" · {fmt_size(r['size'])}" if r["size"] else ""))
    await m.answer("\n".join(lines))


@router.message(Command("digest"))
async def cmd_digest(m: Message):
    await m.answer("⏳ Формирую дайджест…")
    await m.answer(await send_digest(m.from_user.id, manual=True))


# ------------------------- текст и прочее -------------------------

@router.message(F.text & ~F.text.startswith("/"))
async def on_text(m: Message):
    ts = now_local()
    day = ts.strftime("%Y-%m-%d")
    uid = m.from_user.id
    urls = extract_urls(m)
    tags_str = normalize_tags(extract_tags(m.text))
    source, source_url = extract_forward_source(m)

    if urls:
        saved_ids, dup_ids = save_links(uid, urls, m.text, ts, tags=tags_str, source=source, source_url=source_url)
        parts = []
        if saved_ids:
            id_list = ", ".join(f"<code>{i}</code>" for i in saved_ids)
            parts.append(f"✅ 🔗 Сохранено ссылок: {len(saved_ids)} (ID {id_list})")
        if dup_ids:
            dup_list = ", ".join(f"<code>{i}</code>" for i in dup_ids)
            parts.append(f"♻️ Уже в копилке: {dup_list}")
        if source:
            parts.append(f"↩️ Источник: {h(source)}")
        if tags_str:
            parts.append(f"🏷 Теги: <i>{h(tags_str)}</i>")

        await sync_obsidian_for_day(uid, day)
        for item_id in saved_ids:
            it = db.get_item(uid, item_id)
            if it and it.get("url"):
                _spawn_bg(enrich_saved_link(uid, item_id, it["url"], day, ts))
                _spawn_bg(sync_item_to_clouds(uid, it, db, cfg))

        kb = None
        if len(saved_ids) == 1:
            first_item = db.get_item(uid, saved_ids[0])
            media_dl = bool(first_item and is_media_url(first_item.get("url")))
            cloud_dl = bool(first_item and is_cloud_url(first_item.get("url") or ""))
            kb = item_actions_kb(saved_ids[0], media_dl=media_dl, cloud_dl=cloud_dl)
        await m.reply("\n".join(parts), reply_markup=kb)
    else:
        summary = await summarize_item_text(m.text, cfg) if len(m.text or "") >= 300 else None
        fields = db.apply_rules_to_fields(
            uid,
            {
                "user_id": uid,
                "kind": "note",
                "category": "notes",
                "name": m.text[:60],
                "text": m.text,
                "tags": tags_str,
                "source": source,
                "source_url": source_url,
                "summary": summary,
                "created_at": ts.strftime("%Y-%m-%d %H:%M:%S"),
                "day": day,
            },
        )
        item_id = db.add_item(**fields)
        await sync_obsidian_for_day(uid, day)
        if (note_it := db.get_item(uid, item_id)):
            _spawn_bg(sync_item_to_clouds(uid, note_it, db, cfg))
        reply = f"✅ 📝 Заметка сохранена · ID <code>{item_id}</code>"
        if source:
            reply += f"\n↩️ Источник: {h(source)}"
        if tags_str:
            reply += f"\n🏷 Теги: <i>{h(tags_str)}</i>"
        await m.reply(reply, reply_markup=item_actions_kb(item_id))


@router.message(F.sticker)
async def on_sticker(m: Message):
    await m.reply("Стикеры не сохраняю 🙂")


@router.message()
async def on_other(m: Message):
    await m.reply("Этот тип сообщений я пока не сохраняю. Пришлите ссылку, файл, фото, видео или ZIP-папку.")


# ------------------------- кнопки -------------------------

@router.callback_query(F.data.startswith("cat:"))
async def cb_category(c: CallbackQuery):
    await c.answer()
    await show_category(c.message, c.from_user.id, c.data.split(":", 1)[1])


@router.callback_query(F.data.startswith("catzip:"))
async def cb_category_zip(c: CallbackQuery):
    await c.answer("Собираю архив…")
    cat = c.data.split(":", 1)[1]
    await send_zip(c.message.chat.id, db.list_items(c.from_user.id, category=cat), f"{CATEGORIES[cat][0]} все")


@router.callback_query(F.data == "tags:all")
async def cb_tags_all(c: CallbackQuery):
    await c.answer()
    await send_tags_overview(c.message, c.from_user.id)


@router.callback_query(F.data.startswith("tagview:"))
async def cb_tag_view(c: CallbackQuery):
    await c.answer()
    await show_tag_items(c.message, c.from_user.id, c.data.split(":", 1)[1])


@router.callback_query(F.data.startswith("tagzip:"))
async def cb_tag_zip(c: CallbackQuery):
    await c.answer("Собираю архив…")
    t = c.data.split(":", 1)[1]
    await send_zip(c.message.chat.id, db.list_items(c.from_user.id, tag=f"#{t}"), f"тег {t}")


@router.callback_query(F.data.startswith("day:"))
async def cb_day(c: CallbackQuery):
    await c.answer()
    await show_day(c.message, c.from_user.id, c.data.split(":", 1)[1])


@router.callback_query(F.data.startswith("dayzip:"))
async def cb_day_zip(c: CallbackQuery):
    await c.answer("Собираю архив…")
    day = c.data.split(":", 1)[1]
    await send_zip(c.message.chat.id, db.list_items(c.from_user.id, day_from=day, day_to=day), ru_day(day))


@router.callback_query(F.data.startswith("daymail:"))
async def cb_day_mail(c: CallbackQuery):
    await c.answer("Отправляю на почту…")
    await c.message.answer(await send_digest(c.from_user.id, manual=True, day=c.data.split(":", 1)[1]))


@router.callback_query(F.data == "digest")
async def cb_digest(c: CallbackQuery):
    await c.answer("Формирую дайджест…")
    await c.message.answer(await send_digest(c.from_user.id, manual=True))


@router.callback_query(F.data.startswith("act:dl:"))
async def cb_act_dl(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    uid = c.from_user.id
    it = db.get_item(uid, item_id)
    if not it:
        await c.answer("Материал не найден", show_alert=False)
        return
    await c.answer("Готовлю скачивание...")
    p = Path(it["path"]) if it.get("path") else None
    if p and p.exists():
        fsize = p.stat().st_size
        if fsize <= cfg.tg_upload_limit:
            await send_item(c.message.chat.id, it)
        if cfg.web_public_url:
            sig = build_signed_file_token(cfg.bot_token, item_id)
            dl_url = f"{cfg.web_public_url.rstrip('/')}/file/{item_id}?dl=1&sig={sig}"
            await c.message.answer(f"⬇ Прямая ссылка для скачивания на ПК/телефон ({fmt_size(fsize)}):\n{dl_url}")
    else:
        await send_item(c.message.chat.id, it)


@router.callback_query(F.data == "dl:all")
async def cb_dl_all(c: CallbackQuery):
    uid = c.from_user.id
    items = db.list_items(uid, status="active")
    if not items:
        await c.answer("Копилка пуста", show_alert=False)
        return
    await c.answer("Собираю архив...")
    if cfg.web_public_url:
        sig = build_signed_export_token(cfg.bot_token, uid)
        url = f"{cfg.web_public_url.rstrip('/')}/export.zip?uid={uid}&sig={sig}"
        await c.message.answer(f"⬇ <b>Скачать все материалы одним ZIP-архивом (ПК / телефон):</b>\n{url}")
    files = [i for i in items if i.get("path") and Path(i["path"]).exists() and i["kind"] in ("file", "link")]
    texts = [i for i in items if i["kind"] in ("link", "note")]
    total_sz = sum(Path(i["path"]).stat().st_size for i in files)
    if total_sz <= cfg.tg_upload_limit:
        await send_zip_for_items(c.message.chat.id, items, f"Копилка_всё_{now_local():%Y-%m-%d}")


@router.callback_query(F.data.startswith("clouddl:"))
async def cb_cloud_dl(c: CallbackQuery):
    item_id = int(c.data.split(":")[1])
    uid = c.from_user.id
    it = db.get_item(uid, item_id)
    if not it or not it.get("url"):
        await c.answer("Ссылка не найдена", show_alert=False)
        return
    await c.answer("Скачиваю из облака...")
    status_msg = await c.message.answer("☁ Скачиваю файл из облака в Копилку...")
    ts = now_local()
    day = ts.strftime("%Y-%m-%d")
    try:
        fpath, fname, prov = await download_from_cloud_url(it["url"], cfg.storage_dir / str(uid) / day / "cloud_imports", cfg)
        fsize = fpath.stat().st_size
        cat = categorize(fname, mimetypes.guess_type(fname)[0])
        prov_title = CLOUD_PROVIDERS.get(prov, (prov, "☁"))[0]
        new_id = db.add_item(
            user_id=uid,
            kind="file",
            category=cat,
            name=fname,
            path=str(fpath),
            url=it["url"],
            size=fsize,
            tags=it.get("tags"),
            source=f"Облако: {prov_title}",
            created_at=ts.strftime("%Y-%m-%d %H:%M:%S"),
            day=day,
        )
        if (new_it := db.get_item(uid, new_id)):
            _spawn_bg(sync_item_to_clouds(uid, new_it, db, cfg))
        sig = build_signed_file_token(cfg.bot_token, new_id)
        dl_hint = f"\n⬇ Скачать: {cfg.web_public_url.rstrip('/')}/file/{new_id}?dl=1&sig={sig}" if cfg.web_public_url else ""
        await status_msg.edit_text(
            f"✅ Скачано из <b>{h(prov_title)}</b>: <b>{h(fname)}</b> ({fmt_size(fsize)}) · ID <code>{new_id}</code>{dl_hint}",
            reply_markup=item_actions_kb(new_id),
        )
    except Exception as e:
        await status_msg.edit_text(f"❌ Не удалось скачать из облака: {h(str(e)[:250])}")


@router.message(Command("cloud"))
async def cmd_cloud(m: Message, command: CommandObject):
    uid = m.from_user.id
    args = (command.args or "").strip().split(maxsplit=1)
    sub = args[0].lower() if args else "list"
    if sub == "get" and len(args) == 2:
        url = args[1].strip()
        st = await m.answer("☁ Скачиваю файл из облака...")
        ts = now_local()
        day = ts.strftime("%Y-%m-%d")
        try:
            fpath, fname, prov = await download_from_cloud_url(url, cfg.storage_dir / str(uid) / day / "cloud_imports", cfg)
            fsize = fpath.stat().st_size
            cat = categorize(fname, mimetypes.guess_type(fname)[0])
            prov_title = CLOUD_PROVIDERS.get(prov, (prov, "☁"))[0]
            new_id = db.add_item(
                user_id=uid,
                kind="file",
                category=cat,
                name=fname,
                path=str(fpath),
                url=url,
                size=fsize,
                source=f"Облако: {prov_title}",
                created_at=ts.strftime("%Y-%m-%d %H:%M:%S"),
                day=day,
            )
            if (new_it := db.get_item(uid, new_id)):
                _spawn_bg(sync_item_to_clouds(uid, new_it, db, cfg))
            await st.edit_text(
                f"✅ Файл из <b>{h(prov_title)}</b> сохранён: <b>{h(fname)}</b> ({fmt_size(fsize)}) · ID <code>{new_id}</code>",
                reply_markup=item_actions_kb(new_id),
            )
        except Exception as e:
            await st.edit_text(f"❌ Ошибка скачивания: {h(str(e)[:250])}")
        return

    if sub == "sync":
        targets = db.list_cloud_targets(uid, enabled_only=True)
        if not targets:
            await m.answer("Нет подключённых облаков. Настройте их в веб-витрине -> раздел «Облака».")
            return
        st = await m.answer(f"☁ Синхронизирую материалы в {len(targets)} облак(о/а)...")
        total_ok = 0
        for t in targets:
            ok_cnt, _ = await sync_all_items_to_target(uid, t["id"], db, cfg)
            total_ok += ok_cnt
        await st.edit_text(f"✅ Синхронизация завершена. Выгружено материалов: <b>{total_ok}</b>.")
        return

    if sub == "pull":
        targets = db.list_cloud_targets(uid, enabled_only=True)
        if not targets:
            await m.answer("Нет подключённых облаков.")
            return
        st = await m.answer("☁ Проверяю папки Inbox в подключённых облаках...")
        imported = 0
        for t in targets:
            imported += await pull_from_cloud_target(uid, t, db, cfg)
        await st.edit_text(f"✅ Проверка завершена. Импортировано новых файлов: <b>{imported}</b>.")
        return

    targets = db.list_cloud_targets(uid)
    kb = InlineKeyboardBuilder()
    if cfg.web_public_url and cfg.web_public_url.lower().startswith("https://"):
        kb.button(text="☁ Настроить облака (Mini App)", web_app=WebAppInfo(url=f"{cfg.web_public_url.rstrip('/')}/cloud"))
    lines = [
        f"<code>{t['id']}</code> · {CLOUD_PROVIDERS.get(t['provider'], (t['provider'], '☁'))[1]} <b>{h(t['name'])}</b> -> <code>/{h(t['folder_path'])}</code> ({'Авто' if t['auto_sync'] else 'Вручную'})"
        for t in targets
    ]
    body = "\n".join(lines) if lines else "Подключённых облачных папок пока нет."
    await m.answer(
        f"<b>☁ Облака и автосинхронизация (Google Диск, Mail.ru, Яндекс Диск, OneDrive, Dropbox)</b>\n\n"
        f"{body}\n\n"
        "Команды:\n"
        "<code>/cloud get ССЫЛКА</code> - скачать файл из любого из 5 облаков (до 2 ГБ)\n"
        "<code>/cloud sync</code> - синхронизировать все материалы сейчас",
        reply_markup=kb.as_markup() if kb.buttons else None,
    )


@router.callback_query(F.data.startswith("act:del:"))
async def cb_act_del(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    it = db.get_item(c.from_user.id, item_id)
    if not it:
        await c.answer("Уже удалено", show_alert=False)
        return
    db.soft_delete_item(c.from_user.id, item_id, now_local().strftime("%Y-%m-%d %H:%M:%S"))
    await sync_obsidian_for_day(c.from_user.id, it["day"])
    kb = InlineKeyboardBuilder()
    kb.button(text="↩ Восстановить", callback_data=f"trash:restore:{item_id}")
    await c.answer("Перемещено в корзину")
    try:
        await c.message.edit_text(
            f"🗑 Материал <code>{item_id}</code> ({h(it.get('name') or it.get('url') or 'запись')}) перемещён в корзину (хранится 7 дней).",
            reply_markup=kb.as_markup(),
        )
    except TelegramAPIError:
        await c.message.answer(f"🗑 Материал <code>{item_id}</code> перемещён в корзину.", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("act:fav:"))
async def cb_act_fav(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    val = db.toggle_favorite(c.from_user.id, item_id)
    if val is None:
        await c.answer("Материал не найден", show_alert=False)
        return
    await c.answer("⭐ Добавлено в избранное" if val else "Убрано из избранного")


@router.callback_query(F.data.startswith("act:arch:"))
async def cb_act_arch(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    val = db.toggle_archive(c.from_user.id, item_id)
    if val is None:
        await c.answer("Материал не найден", show_alert=False)
        return
    await c.answer("✅ Перенесено в архив" if val else "📥 Возвращено во входящие")


@router.callback_query(F.data.startswith("act:aitag:"))
async def cb_act_aitag(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    it = db.get_item(c.from_user.id, item_id)
    if not it:
        await c.answer("Материал не найден", show_alert=False)
        return
    await c.answer("Подбираю теги...")
    src_txt = it.get("extracted_text") or it.get("text") or it.get("url") or ""
    new_tags, new_sum = await auto_tag_item(src_txt, it.get("name"), cfg)
    merged = normalize_tags(" ".join(filter(None, [it.get("tags") or "", " ".join(new_tags)])))
    upd: dict = {}
    if merged:
        upd["tags"] = merged
    if new_sum and not it.get("summary"):
        upd["summary"] = new_sum
    if upd:
        db.update_item(c.from_user.id, item_id, **upd)
        await c.message.answer(f"✨ Теги для ID <code>{item_id}</code>: {h(merged or '-')}" + (f"\nКратко: {h(new_sum)}" if new_sum else ""))
    else:
        await c.message.answer(f"Для ID <code>{item_id}</code> не удалось подобрать новые теги.")


@router.callback_query(F.data.startswith("trash:restore:"))
async def cb_trash_restore(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    if db.restore_item(c.from_user.id, item_id):
        await c.answer("Восстановлено")
        try:
            await c.message.edit_text(f"↩ Материал <code>{item_id}</code> восстановлен из корзины.")
        except TelegramAPIError:
            pass
    else:
        await c.answer("Уже восстановлено или удалено")


@router.callback_query(F.data == "trash:empty")
async def cb_trash_empty(c: CallbackQuery):
    items = db.list_trash(c.from_user.id)
    for it in items:
        if it.get("path"):
            p = Path(it["path"])
            p.unlink(missing_ok=True)
            p.with_suffix(p.suffix + ".txt").unlink(missing_ok=True)
        db.delete_item(c.from_user.id, it["id"])
    await c.answer(f"Удалено: {len(items)}")
    try:
        await c.message.edit_text(f"🧹 Корзина очищена (удалено навсегда: {len(items)}).")
    except TelegramAPIError:
        pass


@router.callback_query(F.data == "menu:fav")
async def cb_menu_fav(c: CallbackQuery):
    await c.answer()
    items = db.list_items(c.from_user.id, status="favorites", newest_first=True, limit=50)
    if not items:
        await c.message.answer("В избранном пока пусто.")
        return
    await answer_long(c.message, f"<b>⭐ Избранное ({len(items)}):</b>", [item_line(i) for i in items])


@router.callback_query(F.data == "menu:trash")
async def cb_menu_trash(c: CallbackQuery):
    await c.answer()
    items = db.list_trash(c.from_user.id)
    if not items:
        await c.message.answer("🗑 Корзина пуста.")
        return
    kb = InlineKeyboardBuilder()
    for it in items[:6]:
        kb.button(text=f"↩ Вернуть #{it['id']}", callback_data=f"trash:restore:{it['id']}")
    kb.button(text="🧹 Очистить корзину", callback_data="trash:empty")
    kb.adjust(2)
    await answer_long(c.message, f"<b>🗑 Корзина ({len(items)}):</b>", [item_line(i) for i in items[:30]], reply_markup=kb.as_markup())


@router.inline_query()
async def on_inline_query(iq: InlineQuery):
    """Inline-режим: @Kopilka00bot <запрос> для быстрой вставки материала в любой чат."""
    if cfg.allowed_users and iq.from_user.id not in cfg.allowed_users:
        await iq.answer([], cache_time=5, is_personal=True)
        return
    q = (iq.query or "").strip() or None
    items = db.list_items(iq.from_user.id, query=q, limit=15, newest_first=True)
    results: list[InlineQueryResultArticle] = []
    for it in items:
        cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
        title = (it.get("name") or it.get("url") or (it.get("text") or "")[:60] or f"Материал #{it['id']}")[:100]
        desc = f"{emoji} {cat_title} · {it['created_at'][:10]}" + (f" · {it['tags']}" if it.get("tags") else "")
        body_parts = [f"<b>{h(title)}</b>"]
        if it.get("url"):
            body_parts.append(h(it["url"]))
        elif it.get("text"):
            body_parts.append(h(it["text"][:1000]))
        elif it.get("summary"):
            body_parts.append(h(it["summary"]))
        if it.get("tags"):
            body_parts.append(h(it["tags"]))
        results.append(
            InlineQueryResultArticle(
                id=str(it["id"]),
                title=title,
                description=desc[:120],
                input_message_content=InputTextMessageContent(
                    message_text="\n".join(body_parts),
                    parse_mode=ParseMode.HTML,
                ),
            )
        )
    await iq.answer(results, cache_time=5, is_personal=True)


@router.callback_query(F.data.startswith("act:cat:"))
async def cb_act_cat(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    kb = InlineKeyboardBuilder()
    for key, (title, emoji) in CATEGORIES.items():
        kb.button(text=f"{emoji} {title}", callback_data=f"setcat:{item_id}:{key}")
    kb.adjust(3)
    await c.answer()
    await c.message.answer(f"Выберите новую категорию для ID <code>{item_id}</code>:", reply_markup=kb.as_markup())


@router.callback_query(F.data.startswith("setcat:"))
async def cb_set_cat(c: CallbackQuery):
    _, raw_id, new_cat = c.data.split(":", 2)
    msg_txt = await move_item_category(c.from_user.id, int(raw_id), new_cat)
    await c.answer("Категория обновлена")
    try:
        await c.message.edit_text(msg_txt)
    except TelegramAPIError:
        await c.message.answer(msg_txt)


@router.callback_query(F.data.startswith("act:tag:"))
async def cb_act_tag(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    tags = db.list_tags(c.from_user.id)[:9]
    kb = InlineKeyboardBuilder()
    for t, _ in tags:
        kb.button(text=t, callback_data=f"addtag:{item_id}:{t[1:][:28]}")
    kb.button(text="🧹 Очистить теги", callback_data=f"clrtag:{item_id}")
    kb.adjust(3)
    await c.answer()
    await c.message.answer(
        f"Выберите тег для добавления к ID <code>{item_id}</code> или отправьте команду:\n"
        f"<code>/tag {item_id} #ваш_тег</code>",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("addtag:"))
async def cb_add_tag(c: CallbackQuery):
    _, raw_id, tag_bare = c.data.split(":", 2)
    item_id = int(raw_id)
    it = db.get_item(c.from_user.id, item_id)
    if not it:
        await c.answer("Материал не найден", show_alert=True)
        return
    combined = normalize_tags(f"{it.get('tags') or ''} #{tag_bare}")
    db.update_item(c.from_user.id, item_id, tags=combined)
    await sync_obsidian_for_day(c.from_user.id, it["day"])
    await c.answer(f"Тег #{tag_bare} добавлен")
    try:
        await c.message.edit_text(f"🏷 Теги материала <code>{item_id}</code>: <i>{h(combined)}</i>")
    except TelegramAPIError:
        pass


@router.callback_query(F.data.startswith("clrtag:"))
async def cb_clear_tag(c: CallbackQuery):
    item_id = int(c.data.split(":")[1])
    it = db.get_item(c.from_user.id, item_id)
    if it:
        db.update_item(c.from_user.id, item_id, tags=None)
        await sync_obsidian_for_day(c.from_user.id, it["day"])
    await c.answer("Теги очищены")
    try:
        await c.message.edit_text(f"🏷 Теги материала <code>{item_id}</code> очищены.")
    except TelegramAPIError:
        pass


@router.callback_query(F.data.startswith("act:rem:"))
async def cb_act_rem(c: CallbackQuery):
    item_id = int(c.data.split(":")[2])
    kb = InlineKeyboardBuilder()
    kb.button(text="+1 ч", callback_data=f"setrem:{item_id}:1h")
    kb.button(text="+3 ч", callback_data=f"setrem:{item_id}:3h")
    kb.button(text="Завтра 09:00", callback_data=f"setrem:{item_id}:tom")
    kb.button(text="Суббота 10:00", callback_data=f"setrem:{item_id}:sat")
    kb.adjust(2)
    await c.answer()
    await c.message.answer(
        f"Когда напомнить о материале ID <code>{item_id}</code>?\n"
        f"(Или вручную: <code>/remind {item_id} 18:30</code>)",
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data.startswith("setrem:"))
async def cb_set_rem(c: CallbackQuery):
    _, raw_id, preset = c.data.split(":", 2)
    item_id = int(raw_id)
    spec_map = {"1h": "+1ч", "3h": "+3ч", "tom": "завтра 09:00", "sat": "суббота 10:00"}
    dt = parse_remind_time(spec_map.get(preset, "+1ч"))
    if not dt:
        await c.answer("Ошибка времени", show_alert=True)
        return
    create_user_reminder(c.from_user.id, item_id, dt)
    await c.answer("Напоминание создано")
    try:
        await c.message.edit_text(f"⏰ Напомню о материале <code>{item_id}</code>: <b>{dt:%d.%m.%Y в %H:%M}</b>.")
    except TelegramAPIError:
        pass


@router.callback_query(F.data.startswith("delrem:"))
async def cb_del_rem(c: CallbackQuery):
    rem_id = int(c.data.split(":")[1])
    db.delete_reminder(c.from_user.id, rem_id)
    if scheduler and scheduler.get_job(f"rem_{rem_id}"):
        scheduler.remove_job(f"rem_{rem_id}")
    await c.answer("Напоминание отменено")
    try:
        await c.message.edit_text("🗑 Напоминание отменено.")
    except TelegramAPIError:
        pass


@router.callback_query(F.data == "clear:ask")
async def cb_clear_ask(c: CallbackQuery):
    rows = db.stats(c.from_user.id)
    total = sum(r["cnt"] for r in rows)
    total_size = sum(r["size"] for r in rows)
    await c.answer()
    if total == 0:
        await c.message.answer("🧹 Копилка уже пуста.")
        return
    await c.message.answer(
        f"⚠️ <b>Удалить ВСЕ материалы из Копилки?</b>\n"
        f"Будут удалены все файлы, ссылки, заметки и напоминания: <b>{total} шт.</b> ({fmt_size(total_size)}).\n"
        f"Это действие нельзя отменить.",
        reply_markup=_clear_confirm_kb(),
    )


@router.callback_query(F.data == "clear:confirm")
async def cb_clear_confirm(c: CallbackQuery):
    count, freed = await clear_all_user_items(c.from_user.id)
    await c.answer("Копилка очищена")
    text = (
        f"🧹 Копилка полностью очищена: удалено <b>{count}</b> материалов (освобождено {fmt_size(freed)})."
        if count
        else "🧹 Копилка уже была пуста."
    )
    try:
        await c.message.edit_text(text)
    except TelegramAPIError:
        await c.message.answer(text)


@router.callback_query(F.data == "clear:cancel")
async def cb_clear_cancel(c: CallbackQuery):
    await c.answer("Отменено")
    try:
        await c.message.edit_text("Очистка отменена.")
    except TelegramAPIError:
        pass


@router.callback_query(F.data.startswith("ytdl:"))
async def cb_ytdl(c: CallbackQuery):
    _, mode, raw_id = c.data.split(":", 2)
    it = db.get_item(c.from_user.id, int(raw_id))
    if not it or not it.get("url"):
        await c.answer("Ссылка не найдена", show_alert=True)
        return
    await c.answer("Запускаю загрузку…")
    await run_ytdlp_for_user(c.message, c.from_user.id, it["url"], audio_only=(mode == "a"), tags=it.get("tags"))


# ------------------------- дайджест и расписание -------------------------

async def send_digest(uid: int, manual: bool = False, day: str | None = None) -> str:
    """Отправляет письмо. Без day - все материалы, появившиеся после прошлого дайджеста."""
    user = db.get_user(uid, cfg.digest_time)
    to = user["email"] or cfg.email_to
    if not cfg.smtp_ready:
        return "❌ Почта не настроена: заполните SMTP_* в файле .env."
    if not to:
        return "❌ Не указан адрес. Задайте его командой /setemail you@example.com"

    if day:
        items = db.list_items(uid, day_from=day, day_to=day)
        period = ru_day(day)
    else:
        items = db.list_items(uid, after_id=user["last_digest_id"])
        period = now_local().strftime("%d.%m.%Y")
        if not items and not (manual or cfg.digest_send_empty):
            return ""
    if not items and manual:
        return "Новых материалов с прошлого дайджеста нет - письмо не отправлено."

    overview = await summarize_digest_items(items, cfg) if items else None

    tmp_root = cfg.storage_dir / ".tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=tmp_root))
    try:
        subject, text, html_body, attachments, skipped = await asyncio.to_thread(
            build_digest, items, cfg, tmp, period, overview
        )
        await asyncio.to_thread(send_mail, cfg, to, subject, text, html_body, attachments)
    except Exception as e:
        log.exception("digest failed")
        return f"❌ Не удалось отправить письмо: {h(e)}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not day and items:
        db.set_last_digest(uid, max(i["id"] for i in items))
    msg = f"📬 Дайджест за {period} отправлен на <b>{h(to)}</b>: {len(items)} материалов."
    if skipped:
        msg += f"\n⚠️ Не вложено из-за лимита письма: {len(skipped)} (ID: {', '.join(str(i['id']) for i in skipped[:20])})"
    return msg


async def scheduled_digest(uid: int) -> None:
    result = await send_digest(uid)
    if result:
        try:
            await bot.send_message(uid, result)
        except TelegramAPIError as e:
            log.warning("notify failed: %s", e)


def schedule_user(uid: int, hhmm: str) -> None:
    if scheduler is None:
        return
    hour, minute = map(int, hhmm.split(":"))
    scheduler.add_job(
        scheduled_digest,
        CronTrigger(hour=hour, minute=minute, timezone=cfg.tz),
        args=[uid],
        id=f"digest_{uid}",
        replace_existing=True,
        misfire_grace_time=3600,
        coalesce=True,
    )
    log.info("digest for %s scheduled at %s", uid, hhmm)


def purge_old_trash_sync() -> int:
    """Удаляет из корзины материалы старше 7 дней."""
    cutoff = (now_local() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    old = db.list_trash(older_than=cutoff)
    for it in old:
        if it.get("path"):
            p = Path(it["path"])
            p.unlink(missing_ok=True)
            p.with_suffix(p.suffix + ".txt").unlink(missing_ok=True)
        db.delete_item(it["user_id"], it["id"])
    return len(old)


async def poll_all_cloud_inboxes() -> None:
    for uid in cfg.allowed_users:
        for t in db.list_cloud_targets(uid, enabled_only=True, auto_only=True):
            try:
                await pull_from_cloud_target(uid, t, db, cfg)
            except Exception as e:
                log.debug("Cloud inbox poll error: %s", e)


async def poll_all_rss_feeds() -> None:
    now = now_local()
    for feed in db.list_rss(enabled_only=True):
        try:
            await check_single_feed(feed, db, now.strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d"))
        except Exception as e:
            log.debug("RSS scheduled poll error: %s", e)


def restore_pending_reminders() -> None:
    for r in db.list_reminders(pending_only=True):
        try:
            dt = datetime.strptime(r["remind_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=cfg.tz)
            schedule_reminder_job(r["id"], dt)
        except ValueError:
            pass


# ------------------------- запуск -------------------------

async def main() -> None:
    global cfg, db, bot, scheduler
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    cfg.storage_dir.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(cfg.storage_dir / ".tmp", ignore_errors=True)
    db = DB(cfg.db_path)

    session = None
    if cfg.local_api_url:
        session = AiohttpSession(api=TelegramAPIServer.from_base(cfg.local_api_url, is_local=True))
    bot = Bot(
        cfg.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )

    dp = Dispatcher()
    access = AccessMiddleware()
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    dp.include_router(router)

    if not cfg.allowed_users:
        log.warning("ALLOWED_USERS пуст: бот ответит каждому его Telegram ID, но ничего не сохранит.")
    scheduler = AsyncIOScheduler(timezone=cfg.tz)
    for uid in cfg.allowed_users:
        schedule_user(uid, db.get_user(uid, cfg.digest_time)["digest_time"])
    restore_pending_reminders()
    scheduler.add_job(
        purge_old_trash_sync,
        CronTrigger(hour=4, minute=15, timezone=cfg.tz),
        id="purge_old_trash",
        replace_existing=True,
        coalesce=True,
    )
    scheduler.add_job(
        poll_all_rss_feeds,
        CronTrigger(hour="*/2", minute=5, timezone=cfg.tz),
        id="poll_all_rss_feeds",
        replace_existing=True,
        coalesce=True,
    )
    scheduler.add_job(
        poll_all_cloud_inboxes,
        CronTrigger(minute="*/15", timezone=cfg.tz),
        id="poll_all_cloud_inboxes",
        replace_existing=True,
        coalesce=True,
    )
    scheduler.start()

    web_runner = await start_web_server(cfg, db)
    try:
        await bot.set_my_commands(COMMANDS)
        if cfg.web_public_url and cfg.web_public_url.startswith("https://"):
            try:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text="Копилка",
                        web_app=WebAppInfo(url=cfg.web_public_url.rstrip("/") + "/"),
                    )
                )
            except TelegramAPIError as e:
                log.warning("set_chat_menu_button skipped: %s", e)
        await bot.delete_webhook(drop_pending_updates=False)
        if cfg.gemini_api_key:
            from ai_enrich import call_gemini

            probe = await call_gemini(cfg, [{"text": "Ответь одним словом: OK"}], max_output_tokens=16)
            if probe:
                log.info("Gemini API: ключ работает (модель %s)", cfg.gemini_model)
            else:
                log.warning("Gemini API: проверочный запрос не прошёл - см. предупреждение выше")
        if cfg.mail_webhook_url:
            def _webhook_probe() -> str:
                import json
                import urllib.request

                req = urllib.request.Request(cfg.mail_webhook_url, method="GET")
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    if resp.status >= 400:
                        raise RuntimeError(f"HTTP {resp.status}")
                    try:
                        data = json.loads(raw)
                        if isinstance(data, dict) and data.get("ok") is False:
                            raise RuntimeError(data.get("error") or "webhook error")
                    except json.JSONDecodeError:
                        pass
                return "ok"

            try:
                await asyncio.to_thread(_webhook_probe)
                log.info("Почта (HTTPS-шлюз): шлюз доступен и готов к отправке")
            except Exception as e:
                log.warning("Почта (HTTPS-шлюз): проверка не удалась: %s", e)
        elif cfg.smtp_ready and cfg.smtp_user and cfg.smtp_password:
            def _smtp_probe() -> str:
                import smtplib
                import ssl

                ctx = ssl.create_default_context()
                if cfg.smtp_ssl:
                    srv = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=15, context=ctx)
                else:
                    srv = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=15)
                    srv.starttls(context=ctx)
                try:
                    srv.login(cfg.smtp_user, cfg.smtp_password)
                finally:
                    try:
                        srv.quit()
                    except Exception:
                        pass
                return "ok"

            try:
                await asyncio.to_thread(_smtp_probe)
                log.info("SMTP: вход в почту %s выполнен успешно", cfg.smtp_host)
            except Exception as e:
                log.warning("SMTP: вход в почту не удался: %s", e)
        log.info("Бот запущен. Хранилище: %s", cfg.storage_dir)
        await dp.start_polling(bot)
    finally:
        if web_runner is not None:
            await web_runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit) as e:
        if isinstance(e, SystemExit) and e.code not in (None, 0):
            raise
