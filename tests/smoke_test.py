"""Автономная проверка всех модулей и 12 функций бота без реального Telegram и SMTP:
python tests/smoke_test.py"""
import asyncio
import hashlib
import hmac
import json
import os
import shutil
import smtplib
import sys
import zipfile
import zlib
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / "tests" / "_tmp"
sys.path.insert(0, str(ROOT))
os.environ.update(
    BOT_TOKEN="123456:ABCdefGhIJKlmNoPQRsTUVwxyZ1234567890",
    ALLOWED_USERS="42",
    STORAGE_DIR=str(TMP / "storage"),
    SMTP_HOST="smtp.test",
    SMTP_USER="a@b.ru",
    EMAIL_TO="me@x.ru",
    EMAIL_MAX_MB="1",
    FETCH_PAGE_META="false",
    OBSIDIAN_SYNC="true",
    WEB_PORT="8099",
    WEB_TOKEN="secret_test_token",
    WEB_PUBLIC_URL="https://kopilka.example.com",
)

import ai_enrich as AI
import bot as B
from aiogram import Dispatcher
from aiogram.types import Chat, Message, MessageEntity, User
from aiohttp.test_utils import TestClient, TestServer
from archive import build_zips, extract_member
from cloud import build_signed_file_token, resolve_cloud_url_sync, verify_signed_file_token
from config import load_config
from db import DB, extract_tags, normalize_tags
from extractor import extract_file_text
from scraper import _check_public_host_sync, build_offline_html, parse_html_content
from webapp import create_web_app, verify_tg_init_data
from ytdlp_dl import download_media_url, is_media_url

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
B.cfg = load_config()
B.db = DB(B.cfg.db_path)

# 1. Категоризация, даты и парсинг ID
assert B.categorize("Отчёт.PDF") == "documents"
assert B.categorize("x.heic") == "images"
assert B.categorize("a", "video/mp4") == "video"
assert B.find_category("видео") == "video"
assert B.find_category("докум") == "documents"
assert B.parse_day("2024-02-29") == "2024-02-29"
assert B.parse_day("29.02.2024") == "2024-02-29"
assert B.parse_day("29.02.2025") is None
assert B.parse_day("abc") is None
assert B._parse_ids("15, file20 30; 45x") == [15, 30]

# 2. Пункт 3: Хештеги #тег (без якорей URL и чисел)
tags = extract_tags("Смотри https://site.ru/doc#section #Учёба #политех_2026 и #123")
assert tags == ["#учёба", "#политех_2026"], tags
assert normalize_tags("проект, #Важно") == "#проект #важно"

# 3. Пункт 1: Парсинг <title>, OpenGraph, очистка текста и защита от SSRF
sample_html = """
<html><head><title>Расчёт прочности по ГОСТ</title>
<meta property="og:description" content="Методика расчёта резьбовых соединений">
<script>alert('xss')</script></head>
<body><nav>Меню сайта</nav><main><p>Первый абзац статьи про болты М12.</p>
<p>Второй абзац с важными формулами и выводами.</p></main></body></html>
"""
p_title, p_desc, p_body = parse_html_content(sample_html)
assert p_title == "Расчёт прочности по ГОСТ"
assert p_desc == "Методика расчёта резьбовых соединений"
assert "болты М12" in p_body and "alert" not in p_body and "Меню сайта" not in p_body
snap_html = build_offline_html("https://example.org/gost", p_title, p_desc, p_body, datetime.now())
assert "Сохранено офлайн" in snap_html and "болты М12" in snap_html
assert _check_public_host_sync("http://127.0.0.1:8080/admin") is False
assert _check_public_host_sync("http://localhost/secret") is False

# 4. Пункт 4: Источник пересланных сообщений (forward_origin)
fake_fwd_msg = SimpleNamespace(
    forward_origin=SimpleNamespace(
        type="channel",
        chat=SimpleNamespace(title="Новости Науки", username="scinews"),
        message_id=777,
    )
)
src_title, src_url = B.extract_forward_source(fake_fwd_msg)
assert src_title == "Новости Науки (@scinews)" and src_url == "https://t.me/scinews/777"

# 5. Ссылки, дедупликация URL, теги и источник
m = Message(
    message_id=1,
    date=datetime.now(),
    chat=Chat(id=42, type="private"),
    from_user=User(id=42, is_bot=False, first_name="a"),
    text="Смотри www.habr.com/ru/x и https://youtu.be/abc, а также ссылка #учёба #видео",
    entities=[
        MessageEntity(type="url", offset=7, length=17),
        MessageEntity(type="text_link", offset=59, length=6, url="https://example.org/p"),
    ],
)
urls = B.extract_urls(m)
assert urls == ["https://www.habr.com/ru/x", "https://example.org/p", "https://youtu.be/abc"], urls
ts = B.now_local()
saved, dups = B.save_links(42, urls, m.text, ts, source=src_title, source_url=src_url)
assert len(saved) == 3 and dups == []
saved2, dups2 = B.save_links(42, ["https://Example.ORG/p/"], "повтор", ts)
assert saved2 == [] and dups2 == [saved[1]]
assert len(B.db.list_items(42, tag="#учёба")) == 3
assert any(t == "#учёба" and cnt == 3 for t, cnt in B.db.list_tags(42))
assert len(B.db.list_items(42, query="@scinews")) == 3

# 6. Пункт 2 и Пункт 11: Inline-кнопки действий и распознавание yt-dlp
assert is_media_url("https://youtu.be/abc") is True
assert is_media_url("https://rutube.ru/video/123/") is True
assert is_media_url("https://example.org/p") is False
kb_yt = B.item_actions_kb(saved[2], media_dl=True)
cb_codes = [btn.callback_data for row in kb_yt.inline_keyboard for btn in row]
assert "act:cat:" + str(saved[2]) in cb_codes
assert "act:del:" + str(saved[2]) in cb_codes
assert "ytdl:v:" + str(saved[2]) in cb_codes and "ytdl:a:" + str(saved[2]) in cb_codes

# 7. Пункт 7: Извлечение текста из DOCX, XLSX, PDF и полнотекстовый поиск FTS5
docx_p = TMP / "Договор.docx"
with zipfile.ZipFile(docx_p, "w") as zf:
    zf.writestr(
        "word/document.xml",
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Спецификация поставки титанового сплава ВТ6</w:t></w:r></w:p></w:body></w:document>",
    )
assert "титанового сплава ВТ6" in (extract_file_text(docx_p) or "")

xlsx_p = TMP / "Смета.xlsx"
with zipfile.ZipFile(xlsx_p, "w") as zf:
    zf.writestr(
        "xl/sharedStrings.xml",
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<si><t>Квартальный бюджет лаборатории</t></si></sst>",
    )
    zf.writestr(
        "xl/worksheets/sheet1.xml",
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>450000</v></c></row></sheetData></worksheet>',
    )
assert "Квартальный бюджет лаборатории" in (extract_file_text(xlsx_p) or "")

pdf_p = TMP / "Тест.pdf"
utf16_hex = (b"\xfe\xff" + "Протокол испытаний образца 789".encode("utf-16-be")).hex().upper().encode("ascii")
pdf_stream = zlib.compress(b"BT /F1 12 Tf <" + utf16_hex + b"> Tj ET")
pdf_p.write_bytes(b"%PDF-1.4\n1 0 obj\n<< /Length " + str(len(pdf_stream)).encode() + b" /Filter /FlateDecode >>\nstream\n" + pdf_stream + b"\nendstream\nendobj\n%%EOF")
assert "Протокол испытаний образца 789" in (extract_file_text(pdf_p) or "")

# Записываем эти файлы в БД и ищем через SQLite FTS5
for fp, cat in ((docx_p, "documents"), (xlsx_p, "tables"), (pdf_p, "documents")):
    B.db.add_item(
        user_id=42,
        kind="file",
        category=cat,
        name=fp.name,
        path=str(fp),
        size=fp.stat().st_size,
        extracted_text=extract_file_text(fp),
        created_at=ts.strftime("%Y-%m-%d %H:%M:%S"),
        day=ts.strftime("%Y-%m-%d"),
    )
assert any(r["name"] == "Договор.docx" for r in B.db.list_items(42, query="титанового ВТ6"))
assert any(r["name"] == "Смета.xlsx" for r in B.db.list_items(42, query="бюджет 450000"))
assert any(r["name"] == "Тест.pdf" for r in B.db.list_items(42, query="испытаний 789"))

# 8. Распаковка ZIP: блокировка ../, защита от zip-бомб и индексация вложенных файлов
z = TMP / "Проект.zip"
with zipfile.ZipFile(z, "w") as zf:
    zf.writestr("Проект/docs/План.txt", "Секретный шифр проекта Орион-42".encode("utf-8"))
    zf.writestr("Проект/img/фото.jpg", os.urandom(900_000))  # превысит бюджет письма 1 МБ * 0.74 -> уйдёт в облачную ссылку!
    zf.writestr("../../evil.sh", b"rm -rf")
    zf.writestr("__MACOSX/._a", b"")
res_unpack = B.unpack_folder(42, z, "Проект.zip", ts, tags="#орион")
assert "Распакован как папка" in res_unpack
assert not list((TMP / "storage").rglob("*evil*"))
assert any("План.txt" in (r["name"] or "") for r in B.db.list_items(42, query="Орион-42"))

bomb = TMP / "bomb.zip"
with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    zf.writestr("big.txt", b"A" * 50_000)
try:
    with zipfile.ZipFile(bomb) as zf:
        extract_member(zf, zf.getinfo("big.txt"), TMP / "bomb_out", ["big.txt"], max_bytes=1024)
    raise AssertionError("Ожидался ValueError при превышении max_bytes")
except ValueError:
    pass

# 9. Пункт 5: Напоминания (разбор времени и БД)
base_dt = datetime(2026, 12, 13, 14, 0, 0, tzinfo=B.cfg.tz)
assert (B.parse_remind_time("+2ч", base=base_dt) - base_dt).total_seconds() == 7200
assert B.parse_remind_time("завтра 10:30", base=base_dt).strftime("%Y-%m-%d %H:%M") == "2026-12-14 10:30"
rem_id = B.db.add_reminder(42, saved[0], "2026-12-14 10:30:00")
assert len(B.db.list_reminders(42, pending_only=True)) == 1

# 10. Пункт 6, 8, 9, 10, 11 и 12 (асинхронные сценарии: STT, OCR, Саммари, Obsidian, Облако, yt-dlp, Веб-витрина)
sent_smtp = {}


class FakeSMTP:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def login(self, u, p):
        sent_smtp["login"] = u

    def send_message(self, msg):
        sent_smtp["msg"] = msg


smtplib.SMTP_SSL = FakeSMTP


async def run():
    fake_bot = MagicMock()
    fake_bot.send_message = AsyncMock()

    async def fake_download(file_id, destination, timeout=600):
        Path(destination).write_bytes(b"OggS_fake_voice_payload")

    fake_bot.download = AsyncMock(side_effect=fake_download)
    B.bot = fake_bot

    # Срабатывание напоминания
    await B.fire_reminder(rem_id)
    assert B.db.list_reminders(42, pending_only=True) == []
    assert fake_bot.send_message.call_count >= 1

    def make_msg(mid: int, media_group_id: str | None = None, caption: str | None = None):
        msg = MagicMock()
        msg.from_user = User(id=42, is_bot=False, first_name="a")
        msg.chat = Chat(id=42, type="private")
        msg.caption = caption
        msg.entities = None
        msg.caption_entities = None
        msg.media_group_id = media_group_id
        msg.forward_origin = None
        msg.forward_from_chat = None
        msg.forward_from = None
        msg.forward_sender_name = None
        msg.bot = fake_bot
        msg.reply = AsyncMock()
        msg.answer = AsyncMock()
        msg.message_id = mid
        return msg

    # Дедупликация файлов и смена категории (/move)
    m1 = make_msg(10, caption="#тест_переноса")
    await B.store_file(m1, "fid1", "doc1.txt", "text/plain", 5, "document", file_unique_id="u123")
    first = B.db.find_by_file_unique_id(42, "u123")
    assert first is not None and first["tags"] == "#тест_переноса"
    count_before = len(B.db.list_items(42))

    m2 = make_msg(11)
    await B.store_file(m2, "fid2", "doc1_copy.txt", "text/plain", 5, "document", file_unique_id="u123")
    assert len(B.db.list_items(42)) == count_before
    assert "Уже в копилке" in m2.reply.call_args.args[0]

    move_res = await B.move_item_category(42, first["id"], "books")
    assert "Книги" in move_res
    moved = B.db.get_item(42, first["id"])
    assert moved["category"] == "books" and Path(moved["path"]).exists()

    # Пункт 6: Расшифровка голосового через мок Gemini API
    voice_path = TMP / "voice_test.ogg"
    voice_path.write_bytes(b"fake_ogg_audio")
    cfg_ai = load_config()
    object.__setattr__(cfg_ai, "gemini_api_key", "test_key")
    with patch.object(AI, "call_gemini", AsyncMock(return_value="Расшифрованная мысль для вечернего отчёта")):
        tr = await AI.transcribe_media(voice_path, "audio/ogg", cfg_ai)
        assert tr == "Расшифрованная мысль для вечернего отчёта"
        assert (TMP / "voice_test.ogg.txt").exists()
        ocr_res = await AI.ocr_with_gemini(voice_path, "image/png", cfg_ai)
        assert "Расшифрованная" in (ocr_res or "")

    B.db.add_item(
        user_id=42,
        kind="file",
        category="audio",
        name="voice_1.ogg",
        path=str(voice_path),
        size=14,
        tg_type="voice",
        extracted_text=tr,
        created_at=ts.strftime("%Y-%m-%d %H:%M:%S"),
        day=ts.strftime("%Y-%m-%d"),
    )
    assert any(r["name"] == "voice_1.ogg" for r in B.db.list_items(42, query="вечернего отчёта"))

    # Пункт 8: Экстрактивное саммари без API и сводка дайджеста
    long_note = (
        "Первое важное предложение длинной инженерной заметки о калибровке датчиков давления в лаборатории. "
        "Второе предложение фиксирует допустимую погрешность измерений не более половины процента при комнатной температуре. "
        "Третье предложение описывает график плановой поверки оборудования в следующем квартале."
    )
    ext_sum = AI.extractive_summary(long_note)
    assert ext_sum and "калибровке датчиков" in ext_sum

    # Альбом (3 файла -> 1 ответ)
    orig_delay = B.MEDIA_GROUP_DELAY
    B.MEDIA_GROUP_DELAY = 0.05
    try:
        alb_msgs = [make_msg(20 + idx, media_group_id="grp1") for idx in range(3)]
        for idx, am in enumerate(alb_msgs):
            await B.store_file(am, f"afid{idx}", f"img{idx}.jpg", "image/jpeg", 5, "photo", file_unique_id=f"au{idx}")
        await asyncio.sleep(0.15)
        assert sum(am.answer.call_count for am in alb_msgs) == 1
    finally:
        B.MEDIA_GROUP_DELAY = orig_delay

    # Пункт 9: Проверка синхронизации хранилища Obsidian
    day_str = ts.strftime("%Y-%m-%d")
    await B.sync_obsidian_for_day(42, day_str)
    obs_note = B.cfg.obsidian_dir / "Daily" / f"{day_str}.md"
    assert obs_note.exists(), "Не создана заметка Obsidian Daily"
    obs_txt = obs_note.read_text(encoding="utf-8")
    assert "учёба" in obs_txt and "Расшифровка:" in obs_txt and "\u2014" not in obs_txt

    # Пункт 10 и 8: Дайджест со сводкой дня и облачной подписанной ссылкой на крупный файл (900 КБ > 1 МБ * 0.74)
    r = await B.send_digest(42, manual=True)
    assert "отправлен" in r and "Не вложено" in r, r
    email_msg = sent_smtp["msg"]
    html_part = email_msg.get_body(preferencelist=("html",)).get_content()
    assert "Краткая сводка за период:" in html_part
    assert "Скачать файл по ссылке" in html_part
    assert "Расшифровка:" in html_part

    # Пункт 11: Проверка yt-dlp обёртки с моком процесса
    class FakeProc:
        returncode = 0

        async def communicate(self):
            return b"ok", b""

    async def fake_exec(*args, **kwargs):
        out_idx = args.index("-o") + 1
        tpl_dir = Path(args[out_idx]).parent
        (tpl_dir / "Лекция по металловедению.mp4").write_bytes(b"video_bytes")
        return FakeProc()

    with patch("ytdlp_dl.find_ytdlp_binary", return_value="yt-dlp"), patch(
        "asyncio.create_subprocess_exec", side_effect=fake_exec
    ):
        dl_file = await download_media_url("https://youtu.be/abc", TMP / "ytdl_out", audio_only=False)
        assert dl_file.exists() and dl_file.suffix == ".mp4"

    # Пункт 12: Веб-витрина и Telegram Mini App на aiohttp
    app = create_web_app(B.cfg, B.db)
    async with TestClient(TestServer(app)) as client:
        # Без токена (если передан неверный) или при внешнем запросе: проверим вход по токену и тему по умолчанию Windows 11
        resp_ok = await client.get("/?token=secret_test_token&q=титанового")
        assert resp_ok.status == 200
        page_txt = await resp_ok.text()
        assert "Договор.docx" in page_txt and "\u2014" not in page_txt
        assert "data-theme='win11'" in page_txt and "id='themeSelect'" in page_txt

        # Переключение темы оформления и сохранение в cookie
        resp_dark = await client.get("/?theme=win11-dark&view=gallery")
        assert resp_dark.status == 200
        dark_txt = await resp_dark.text()
        assert "data-theme='win11-dark'" in dark_txt and "card-placeholder" in dark_txt
        first_item = B.db.list_items(42)[0]
        resp_item = await client.get(f"/item/{first_item['id']}")
        assert resp_item.status == 200
        item_txt = await resp_item.text()
        assert "data-theme='win11-dark'" in item_txt and "\u2014" not in item_txt

        # Новые функции v0.4-v0.6: /stats, CRUD, favorite/archive/trash/restore, bulk, upload, ask, CORS
        resp_stats = await client.get("/stats")
        assert resp_stats.status == 200 and "Статистика и здоровье базы" in (await resp_stats.text())

        r_fav = await client.post(f"/api/items/{first_item['id']}/action", json={"action": "favorite"})
        assert r_fav.status == 200 and (await r_fav.json())["is_favorite"] == 1
        r_arch = await client.post(f"/api/items/{first_item['id']}/action", json={"action": "archive"})
        assert r_arch.status == 200 and (await r_arch.json())["is_archived"] == 1
        r_upd = await client.post(f"/api/items/{first_item['id']}", json={"tags": "#учёба #важно #проверено"})
        assert r_upd.status == 200 and "#важно" in (await r_upd.json())["item"]["tags"]
        r_atag = await client.post(f"/api/items/{first_item['id']}/action", json={"action": "autotag"})
        assert r_atag.status == 200 and (await r_atag.json())["ok"] is True

        # Корзина (Soft Delete -> Restore)
        r_tr = await client.post(f"/api/items/{first_item['id']}/action", json={"action": "trash"})
        assert r_tr.status == 200 and len(B.db.list_trash(42)) == 1
        r_rs = await client.post(f"/api/items/{first_item['id']}/action", json={"action": "restore"})
        assert r_rs.status == 200 and len(B.db.list_trash(42)) == 0

        # Загрузка из браузера / расширения Chrome (/api/upload + CORS OPTIONS)
        r_opt = await client.options("/api/upload", headers={"Origin": "chrome-extension://test"})
        assert r_opt.status == 204 and "Access-Control-Allow-Origin" in r_opt.headers
        r_up = await client.post(
            "/api/upload",
            json={"url": "https://example.com/win11-guide", "title": "Гайд Win11", "tags": "#дизайн"},
        )
        assert r_up.status == 200
        up_id = (await r_up.json())["id"]

        # Массовые операции (/api/bulk) и RAG-ответ (/api/ask)
        r_bulk = await client.post("/api/bulk", json={"ids": [up_id], "action": "tag", "value": "#массово"})
        assert r_bulk.status == 200 and (await r_bulk.json())["affected"] == 1
        r_ask = await client.post("/api/ask", json={"question": "титанового ВТ6"})
        assert r_ask.status == 200
        ask_data = await r_ask.json()
        assert ask_data["ok"] is True and ask_data["sources"]

        # Валидация manifest.json расширения браузера
        ext_manifest = json.loads((ROOT / "browser_extension" / "manifest.json").read_text(encoding="utf-8"))
        assert ext_manifest["manifest_version"] == 3

        # Новые функции v0.7-v1.0: Pin, коллекции, хайлайты, Smart Rules, шаринг, RSS, семантика, CSV/MD
        r_pin = await client.post(f"/api/items/{first_item['id']}/action", json={"action": "pin"})
        assert r_pin.status == 200 and (await r_pin.json())["is_pinned"] == 1
        r_col = await client.post(f"/api/items/{first_item['id']}", json={"collection": "Диплом", "note": "Проверить таблицу 2"})
        assert r_col.status == 200 and (await r_col.json())["item"]["collection"] == "Диплом"

        # Хайлайты
        r_hl = await client.post(f"/api/items/{first_item['id']}/highlights", json={"quote": "Важная цитата", "color": "blue", "comment": "Идея"})
        assert r_hl.status == 200
        hl_id = (await r_hl.json())["id"]
        assert len(B.db.list_highlights(42, first_item["id"])) == 1
        r_hld = await client.delete(f"/api/highlights/{hl_id}")
        assert r_hld.status == 200

        # Smart Rules + срабатывание при загрузке
        r_rule = await client.post(
            "/api/rules",
            json={"name": "Хабр", "match_field": "url", "match_pattern": "habr.com", "add_tags": "#it", "set_collection": "Статьи", "set_favorite": True},
        )
        assert r_rule.status == 200
        rule_id = (await r_rule.json())["id"]
        r_up2 = await client.post("/api/upload", json={"url": "https://habr.com/ru/articles/999/", "title": "Статья с Хабра"})
        assert r_up2.status == 200
        habr_it = B.db.get_item(42, (await r_up2.json())["id"])
        assert habr_it["collection"] == "Статьи" and habr_it["is_favorite"] == 1 and "#it" in (habr_it["tags"] or "")
        assert (await client.get("/rules")).status == 200
        assert (await client.delete(f"/api/rules/{rule_id}")).status == 200

        # Публичный шаринг
        r_sh = await client.post(f"/api/items/{first_item['id']}/share", json={"hours": 24})
        assert r_sh.status == 200
        sh_url = (await r_sh.json())["url"]

        # Семантический поиск, диалоговый RAG (compare), экспорт CSV/MD и RSS
        r_sem = await client.get("/api/items?q=титанового&semantic=1")
        assert r_sem.status == 200 and (await r_sem.json())["count"] >= 1
        r_cmp = await client.post("/api/ask", json={"question": "Сравни", "mode": "compare", "ids": [first_item["id"], habr_it["id"]]})
        assert r_cmp.status == 200 and (await r_cmp.json())["ok"] is True
        r_csv = await client.get("/export.csv")
        assert r_csv.status == 200 and "Kopilka_catalog.csv" in r_csv.headers.get("Content-Disposition", "")
        r_md = await client.get("/export.md")
        assert r_md.status == 200 and "# Каталог Копилки" in (await r_md.text())
        assert (await client.get("/rss")).status == 200
        r_rss = await client.post("/api/rss", json={"url": "https://example.org/feed.xml", "title": "Test RSS"})
        assert r_rss.status == 200
        assert (await client.delete(f"/api/rss/{(await r_rss.json())['id']}")).status == 200

        # Проверка парсера RSS 2.0 и Rich Link Cards (og:image + read_minutes)
        from rss_poller import parse_feed_xml
        from scraper import parse_html_full

        ftitle, fentries = parse_feed_xml("<rss><channel><title>Блог</title><item><title>Пост 1</title><link>https://a.ru/1</link><description>Текст</description></item></channel></rss>")
        assert ftitle == "Блог" and len(fentries) == 1 and fentries[0]["url"] == "https://a.ru/1"
        _, _, _, og_img, r_min = parse_html_full("<html><head><meta property='og:image' content='/img/c.png'></head><body><p>" + ("слово " * 200) + "</p></body></html>", "https://site.ru/post")
        assert og_img == "https://site.ru/img/c.png" and r_min >= 1

        # Новые функции v1.1: 5 облаков, страница /cloud, подписанный ZIP-экспорт, лимит 2 ГБ
        from cloud import build_signed_export_token, verify_signed_export_token
        from cloud_sync import detect_cloud_provider

        assert detect_cloud_provider("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view") == "gdrive"
        assert detect_cloud_provider("https://cloud.mail.ru/public/abc1/def2") == "mailru"
        assert detect_cloud_provider("https://disk.yandex.ru/i/xyz123") == "yandex"
        assert detect_cloud_provider("https://1drv.ms/u/s!abc123") == "onedrive"
        assert detect_cloud_provider("https://www.dropbox.com/s/abc/test.pdf?dl=0") == "dropbox"

        assert (await client.get("/cloud")).status == 200
        r_ct = await client.post(
            "/api/cloud/targets",
            json={"provider": "yandex", "name": "Тест Яндекс", "folder_path": "Kopilka_Sync", "auth_login": "u", "auth_secret": "p", "verify": False},
        )
        assert r_ct.status == 200
        ct_id = (await r_ct.json())["id"]
        assert len(B.db.list_cloud_targets(42)) == 1
        assert (await client.delete(f"/api/cloud/targets/{ct_id}")).status == 200
        assert len(B.db.list_cloud_targets(42)) == 0

        exp_sig = build_signed_export_token(B.cfg.bot_token, 42)
        assert verify_signed_export_token(B.cfg.bot_token, 42, exp_sig)
        r_exp = await client.get(f"/export.zip?uid=42&sig={exp_sig}")
        assert r_exp.status == 200 and r_exp.content_type == "application/zip" and len(await r_exp.read()) > 50

        # Новые функции v1.2-v2.0: PWA, чанковая загрузка, Сейф под PIN, шаринг подборки, Канбан/Календарь/Граф
        r_man = await client.get("/manifest.webmanifest")
        assert r_man.status == 200 and (await r_man.json())["short_name"] == "Копилка"
        assert (await client.get("/sw.js")).status == 200
        assert (await client.get("/?view=kanban")).status == 200
        assert (await client.get("/?view=calendar")).status == 200
        assert (await client.get("/graph")).status == 200

        # Чанковая загрузка (init -> chunk -> finish)
        r_ci = await client.post("/api/upload/init", json={"filename": "chunk_demo.txt", "size": 12, "mime": "text/plain"})
        assert r_ci.status == 200
        up_id_ch = (await r_ci.json())["upload_id"]
        assert (await client.post(f"/api/upload/chunk?upload_id={up_id_ch}&offset=0", data=b"hello ")).status == 200
        assert (await client.post(f"/api/upload/chunk?upload_id={up_id_ch}&offset=6", data=b"world!")).status == 200
        r_cf = await client.post("/api/upload/finish", json={"upload_id": up_id_ch, "tags": "#чанки"})
        assert r_cf.status == 200
        ch_item_id = (await r_cf.json())["id"]
        assert Path(B.db.get_item(42, ch_item_id)["path"]).read_bytes() == b"hello world!"

        # Шаринг подборки (/api/share-bundle -> /bundle/<token>)
        r_bun = await client.post("/api/share-bundle", json={"ids": [first_item["id"], ch_item_id], "title": "Тест подборка"})
        assert r_bun.status == 200
        bun_url = (await r_bun.json())["url"]
        assert (await client.get(bun_url)).status == 200

        # Сейф под PIN: скрытие из обычного поиска и разблокировка по PIN
        assert (await client.post("/api/vault/setup", json={"pin": "2468"})).status == 200
        assert (await client.post(f"/api/items/{ch_item_id}/action", json={"action": "vault"})).status == 200
        assert all(i["id"] != ch_item_id for i in B.db.list_items(42, status="active"))
        assert any(i["id"] == ch_item_id for i in B.db.list_items(42, status="vault"))
        assert (await client.post("/api/vault/lock")).status == 200
        assert (await client.post("/api/vault/unlock", json={"pin": "0000"})).status == 403
        assert (await client.post("/api/vault/unlock", json={"pin": "2468"})).status == 200
        assert (await client.post(f"/api/items/{ch_item_id}/action", json={"action": "vault"})).status == 200

        # JSON API по cookie после входа
        resp_api = await client.get("/api/items?tag=%23учёба")
        assert resp_api.status == 200
        api_data = await resp_api.json()
        assert api_data["count"] == 3

        # Скачивание крупного файла по подписанной ссылке из письма (без cookie/токена!)
        big_item = next(i for i in B.db.list_items(42) if "фото.jpg" in (i["name"] or ""))
        sig = build_signed_file_token(B.cfg.bot_token, big_item["id"])
        assert verify_signed_file_token(B.cfg.bot_token, big_item["id"], sig)
        cloud_link = resolve_cloud_url_sync(big_item, B.cfg)
        assert cloud_link and f"sig={sig}" in cloud_link

    # Отдельный клиент без cookie проверяет доступ к /file/{id}?sig=... и валидацию Mini App initData
    async with TestClient(TestServer(app)) as anon_client:
        f_resp = await anon_client.get(f"/file/{big_item['id']}?sig={sig}")
        assert f_resp.status == 200
        assert len(await f_resp.read()) == 900_000

        # Выгрузка ZIP через витрину и анонимный доступ по /share/<token>
        z_resp = await anon_client.get("/export.zip?token=secret_test_token&tag=%23учёба")
        assert z_resp.status == 200 and z_resp.content_type == "application/zip"
        pub_resp = await anon_client.get(sh_url)
        assert pub_resp.status == 200 and "\u2014" not in (await pub_resp.text())

    # Проверка криптографической подписи Telegram Mini App initData
    user_json = json.dumps({"id": 42, "first_name": "Admin"})
    raw_pairs = {"auth_date": "1797187600", "query_id": "AAH123", "user": user_json}
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(raw_pairs.items()))
    secret_key = hmac.new(b"WebAppData", B.cfg.bot_token.encode(), hashlib.sha256).digest()
    raw_pairs["hash"] = hmac.new(secret_key, data_check.encode(), hashlib.sha256).hexdigest()
    init_qs = urlencode(raw_pairs)
    assert verify_tg_init_data(init_qs, B.cfg.bot_token) == 42
    assert verify_tg_init_data(init_qs + "tampered", B.cfg.bot_token) is None


asyncio.run(run())

# 11. Сборка многотомного ZIP и роутер aiogram
items = B.db.list_items(42)
parts = build_zips(
    [i for i in items if i["kind"] == "file" and i["path"] and Path(i["path"]).exists()],
    [i for i in items if i["kind"] in ("link", "note")],
    TMP / "out",
    "Копилка 12.12.2026",
    500_000,
)
assert len(parts) >= 2
assert "Ссылки и заметки.md" in zipfile.ZipFile(parts[0]).namelist()

dp = Dispatcher()
dp.include_router(B.router)
assert len(B.router.message.handlers) >= 25
assert len(B.router.callback_query.handlers) >= 15

# 12. Проверка лаунчера и мастера автозагрузки Windows
import launcher as L
import setup_windows as SW

env_tmp = TMP / ".env.test"
SW.upsert_env_values({"BOT_TOKEN": "999:TEST_TOKEN", "ALLOWED_USERS": "42", "WEB_PORT": "8099"}, env_tmp, ROOT / ".env.example")
env_parsed = SW.read_env_map(env_tmp)
assert env_parsed["BOT_TOKEN"] == "999:TEST_TOKEN"
assert env_parsed["ALLOWED_USERS"] == "42"
assert env_parsed["WEB_PORT"] == "8099"
assert "\u2014" not in env_tmp.read_text(encoding="utf-8")

startup_tmp = TMP / "Startup"
vbs_file = SW.enable_autostart(ROOT, startup_tmp)
assert vbs_file.exists() and SW.is_autostart_enabled(startup_tmp)
vbs_text = vbs_file.read_text(encoding="utf-16")
assert "launcher.py" in vbs_text and "WScript.Shell" in vbs_text
assert SW.disable_autostart(startup_tmp) is True
assert not SW.is_autostart_enabled(startup_tmp)

log_tmp = TMP / "test_bot.log"
log_tmp.write_text("x" * 2048, encoding="utf-8")
L.rotate_logs(log_tmp, max_bytes=1024, backups=2)
assert not log_tmp.exists() and (TMP / "test_bot.log.1").exists()
assert L.is_process_alive(os.getpid()) is True
assert L.is_process_alive(99999999) is False

# 13. Проверка отправки почты через HTTPS-шлюз (Google Apps Script / Webhook)
import mailer as M

cfg_wh = load_config()
object.__setattr__(cfg_wh, "mail_webhook_url", "https://script.google.com/macros/s/test/exec")
object.__setattr__(cfg_wh, "mail_webhook_secret", "sec_123")
object.__setattr__(cfg_wh, "smtp_host", None)
object.__setattr__(cfg_wh, "smtp_from", None)
assert cfg_wh.smtp_ready is True

wh_captured = {}

class _FakeResp:
    status = 200
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self):
        return b'{"ok": true}'

def _fake_urlopen(req, timeout=60):
    wh_captured["url"] = req.full_url
    wh_captured["body"] = json.loads(req.data.decode("utf-8"))
    return _FakeResp()

zip_sample = TMP / "wh_sample.zip"
zip_sample.write_bytes(b"PK\x03\x04test")
with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
    M.send_mail(cfg_wh, "u@example.com", "Тема", "Текст", "<b>HTML</b>", [zip_sample])
assert wh_captured["url"] == "https://script.google.com/macros/s/test/exec"
assert wh_captured["body"]["secret"] == "sec_123"
assert wh_captured["body"]["to"] == "u@example.com"
assert len(wh_captured["body"]["attachments"]) == 1
assert wh_captured["body"]["attachments"][0]["filename"] == "wh_sample.zip"

# 14. Проверка полной очистки всех файлов, ссылок и напоминаний (кнопка Очистить всё / /clear)
before_cnt = len(B.db.list_items(42))
assert before_cnt > 0
cleared_cnt, freed_bytes = asyncio.run(B.clear_all_user_items(42))
assert cleared_cnt == before_cnt and freed_bytes > 0
assert len(B.db.list_items(42)) == 0
assert len(B.db.list_reminders(42, pending_only=False)) == 0

shutil.rmtree(TMP, ignore_errors=True)
print("\nOK: все проверки выполнены")
