"""Встроенная веб-витрина и Telegram Mini App на aiohttp.web."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import mimetypes
import shutil
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from aiohttp import web

from archive import build_zips
from categories import CATEGORIES
from cloud import verify_signed_file_token
from config import Config
from db import DB

log = logging.getLogger("collector.webapp")


def effective_web_token(cfg: Config) -> str:
    if cfg.web_token:
        return cfg.web_token
    return hmac.new(cfg.bot_token.encode("utf-8"), b"kopilka_web_session", hashlib.sha256).hexdigest()[:20]


def verify_tg_init_data(init_data: str, bot_token: str) -> int | None:
    """Проверяет подпись Telegram WebApp initData и возвращает user_id при успехе."""
    if not init_data:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    recv_hash = pairs.pop("hash", None)
    if not recv_hash:
        return None
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, recv_hash):
        return None
    try:
        user_obj = json.loads(pairs.get("user", "{}"))
        uid = int(user_obj.get("id"))
        return uid
    except Exception:
        return None


def _fmt_size(n: int | None) -> str:
    val = float(n or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if val < 1024 or unit == "ГБ":
            return f"{val:.0f} {unit}" if unit == "Б" else f"{val:.1f} {unit}"
        val /= 1024
    return ""


def _resolve_uid(request: web.Request, cfg: Config, tg_uid: int | None = None) -> int:
    if tg_uid and tg_uid in cfg.allowed_users:
        return tg_uid
    q_uid = request.query.get("uid", "")
    if q_uid.isdigit() and int(q_uid) in cfg.allowed_users:
        return int(q_uid)
    if cfg.allowed_users:
        return sorted(cfg.allowed_users)[0]
    return 0


def _check_auth(request: web.Request, cfg: Config) -> tuple[bool, int | None, bool]:
    """Возвращает (authorized, tg_uid, set_cookie_needed)."""
    expected = effective_web_token(cfg)
    q_tok = request.query.get("token")
    if q_tok and hmac.compare_digest(q_tok, expected):
        return True, None, True
    c_tok = request.cookies.get("kopilka_token")
    if c_tok and hmac.compare_digest(c_tok, expected):
        return True, None, False
    h_tok = request.headers.get("X-Kopilka-Token")
    if h_tok and hmac.compare_digest(h_tok, expected):
        return True, None, False

    init_data = request.query.get("tgWebAppData") or request.headers.get("X-Telegram-Init-Data") or ""
    tg_uid = verify_tg_init_data(init_data, cfg.bot_token)
    if tg_uid and tg_uid in cfg.allowed_users:
        return True, tg_uid, True

    # Локальный доступ с того же ПК без WEB_TOKEN в .env
    peer = request.remote or ""
    if not cfg.web_token and cfg.web_host in ("127.0.0.1", "localhost", "::1") and peer in ("127.0.0.1", "::1", ""):
        return True, None, False

    return False, None, False


CSS = """
body { font-family: system-ui, -apple-system, Segoe UI, Arial, sans-serif; margin: 0; padding: 18px; color: #000000; background: #ffffff; }
.wrap { max-width: 1120px; margin: 0 auto; }
h1 { font-size: 22px; margin: 0 0 12px; }
form.filters { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; align-items: center; }
input, select, button, .btn { font: 14px system-ui, sans-serif; padding: 6px 10px; border: 1px solid #000000; background: #ffffff; color: #000000; text-decoration: none; cursor: pointer; }
button:hover, .btn:hover { text-decoration: underline; }
.tags-bar { margin-bottom: 12px; display: flex; flex-wrap: wrap; gap: 6px; font-size: 13px; }
.tag-pill { border: 1px solid #000000; padding: 2px 8px; text-decoration: none; color: #000000; background: #ffffff; }
table.strict { width: 100%; border-collapse: collapse; background: #ffffff; color: #000000; font-size: 14px; }
table.strict th, table.strict td { border: 1px solid #000000; padding: 7px 9px; text-align: left; vertical-align: top; color: #000000; background: transparent; }
table.strict a { color: #000000; }
.gallery { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 12px; margin-top: 12px; }
.card { border: 1px solid #000000; padding: 8px; background: #ffffff; color: #000000; }
.card img { width: 100%; height: 160px; object-fit: cover; display: block; margin-bottom: 6px; border: 1px solid #000000; }
.sub { font-size: 12px; margin-top: 3px; }
pre.content { white-space: pre-wrap; word-break: break-word; border: 1px solid #000000; padding: 12px; background: #ffffff; color: #000000; font-size: 14px; line-height: 1.5; }
"""


def create_web_app(cfg: Config, db: DB) -> web.Application:
    app = web.Application()

    def _apply_cookie(resp: web.StreamResponse, needed: bool) -> web.StreamResponse:
        if needed:
            resp.set_cookie("kopilka_token", effective_web_token(cfg), httponly=True, samesite="Lax", max_age=30 * 86400)
        return resp

    async def index(request: web.Request) -> web.Response:
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            # Страница авто-входа для Telegram Mini App (передаёт window.Telegram.WebApp.initData)
            login_html = (
                "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Копилка - вход</title>"
                "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
                f"<style>{CSS}</style></head><body><div class='wrap'>"
                "<h1>🔒 Доступ к витрине «Копилка»</h1>"
                "<p>Откройте ссылку из команды <code>/web</code> в боте или введите токен доступа:</p>"
                "<form method='get' class='filters'>"
                "<input type='password' name='token' placeholder='WEB_TOKEN' required>"
                "<button type='submit'>Войти</button></form>"
                "<script>"
                "if(window.Telegram&&Telegram.WebApp&&Telegram.WebApp.initData){"
                "const u=new URL(location.href);if(!u.searchParams.get('tgWebAppData')){"
                "u.searchParams.set('tgWebAppData',Telegram.WebApp.initData);location.replace(u.toString());}}"
                "</script></div></body></html>"
            )
            return web.Response(text=login_html, status=401, content_type="text/html")

        uid = _resolve_uid(request, cfg, tg_uid)
        q = (request.query.get("q") or "").strip() or None
        cat = (request.query.get("cat") or "").strip() or None
        tag = (request.query.get("tag") or "").strip() or None
        day_from = (request.query.get("day_from") or "").strip() or None
        day_to = (request.query.get("day_to") or "").strip() or None
        view = request.query.get("view") or "table"

        items = db.list_items(
            uid,
            category=cat,
            tag=tag,
            day_from=day_from,
            day_to=day_to,
            query=q,
            limit=200,
            newest_first=True,
        )
        tags = db.list_tags(uid)[:25]

        cat_opts = ["<option value=''>Все категории</option>"]
        for k, (title, emoji) in CATEGORIES.items():
            sel = " selected" if k == cat else ""
            cat_opts.append(f"<option value='{html.escape(k)}'{sel}>{emoji} {html.escape(title)}</option>")

        qs_export = urlencode({k: v for k, v in {"q": q, "cat": cat, "tag": tag, "day_from": day_from, "day_to": day_to}.items() if v})
        tag_links = "".join(
            f"<a class='tag-pill' href='/?{urlencode({'tag': t, 'view': view})}'>{html.escape(t)} ({cnt})</a>"
            for t, cnt in tags
        )

        if view == "gallery":
            cards: list[str] = []
            for it in items:
                img_tag = ""
                if it["category"] == "images" and it.get("path") and Path(it["path"]).exists():
                    img_tag = f"<a href='/item/{it['id']}'><img src='/file/{it['id']}' alt=''></a>"
                title_txt = html.escape(it.get("name") or it.get("url") or (it.get("text") or "")[:60] or f"#{it['id']}")
                cards.append(
                    f"<div class='card'>{img_tag}"
                    f"<div><b><a href='/item/{it['id']}' style='color:#000'>{title_txt}</a></b></div>"
                    f"<div class='sub'>ID {it['id']} · {html.escape(it['created_at'][:16])} · {_fmt_size(it.get('size'))}</div>"
                    f"<div class='sub'>{html.escape(it.get('tags') or '')}</div></div>"
                )
            body_html = f"<div class='gallery'>{''.join(cards) or '<p>Материалов не найдено.</p>'}</div>"
        else:
            rows: list[str] = []
            for it in items:
                cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
                if it["kind"] == "link":
                    main_cell = (
                        f"<a href='{html.escape(it['url'], quote=True)}' target='_blank' rel='noopener'>"
                        f"<b>{html.escape(it.get('name') or it['url'])}</b></a>"
                        f"<div class='sub'><a href='/item/{it['id']}'>Офлайн-карточка</a></div>"
                    )
                elif it["kind"] == "note":
                    snippet = html.escape((it.get("text") or "")[:140])
                    main_cell = f"<a href='/item/{it['id']}'>{snippet}</a>"
                else:
                    dl = f" · <a href='/file/{it['id']}?dl=1'>Скачать</a>" if it.get("path") and Path(it["path"]).exists() else ""
                    main_cell = f"<a href='/item/{it['id']}'><b>{html.escape(it.get('name') or 'файл')}</b></a>{dl}"

                if it.get("summary"):
                    main_cell += f"<div class='sub'>Кратко: {html.escape(it['summary'][:160])}</div>"
                elif it.get("tg_type") in ("voice", "video_note") and it.get("extracted_text"):
                    main_cell += f"<div class='sub'>Расшифровка: {html.escape(it['extracted_text'][:160])}</div>"

                meta_parts = [p for p in (it.get("tags"), f"из {it['source']}" if it.get("source") else None, f"папка {it['folder']}" if it.get("folder") else None) if p]
                rows.append(
                    f"<tr><td>{it['id']}</td>"
                    f"<td>{html.escape(it['created_at'][:16])}</td>"
                    f"<td>{emoji} {html.escape(cat_title)}</td>"
                    f"<td>{main_cell}</td>"
                    f"<td>{html.escape(' · '.join(meta_parts))}</td>"
                    f"<td>{_fmt_size(it.get('size')) if it['kind'] == 'file' else '-'}</td></tr>"
                )
            body_html = (
                "<table class='strict'><thead><tr>"
                "<th>ID</th><th>Дата</th><th>Категория</th><th>Материал</th><th>Теги / Источник</th><th>Размер</th>"
                f"</tr></thead><tbody>{''.join(rows) or '<tr><td colspan=6>Материалов не найдено.</td></tr>'}</tbody></table>"
            )

        page = (
            "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Копилка материалов</title>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"<style>{CSS}</style></head><body><div class='wrap'>"
            f"<h1>📥 Копилка материалов ({len(items)})</h1>"
            "<form method='get' action='/' class='filters'>"
            f"<input type='text' name='q' value='{html.escape(q or '')}' placeholder='Поиск по названию, тексту, PDF, OCR...'>"
            f"<select name='cat'>{''.join(cat_opts)}</select>"
            f"<input type='text' name='tag' value='{html.escape(tag or '')}' placeholder='#тег' style='width:110px'>"
            f"<input type='date' name='day_from' value='{html.escape(day_from or '')}'>"
            f"<input type='date' name='day_to' value='{html.escape(day_to or '')}'>"
            f"<select name='view'><option value='table'{' selected' if view != 'gallery' else ''}>Таблица</option>"
            f"<option value='gallery'{' selected' if view == 'gallery' else ''}>Галерея</option></select>"
            "<button type='submit'>Показать</button>"
            "<a class='btn' href='/'>Сброс</a>"
            f"<a class='btn' href='/export.zip?{qs_export}'>🗜 Скачать ZIP</a>"
            "</form>"
            f"<div class='tags-bar'>{tag_links}</div>"
            f"{body_html}</div></body></html>"
        )
        return _apply_cookie(web.Response(text=page, content_type="text/html"), set_cookie)

    async def item_detail(request: web.Request) -> web.Response:
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        item_id = int(request.match_info["id"])
        it = db.get_item(uid, item_id)
        if not it:
            raise web.HTTPNotFound(text="Материал не найден")

        cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
        p = Path(it["path"]) if it.get("path") else None
        actions = ["<a class='btn' href='/'>← Назад к списку</a>"]
        if it.get("url"):
            actions.append(f"<a class='btn' href='{html.escape(it['url'], quote=True)}' target='_blank'>🔗 Открыть оригинал</a>")
        if p and p.exists():
            actions.append(f"<a class='btn' href='/file/{it['id']}'>👁 Открыть файл</a>")
            actions.append(f"<a class='btn' href='/file/{it['id']}?dl=1'>⬇ Скачать ({_fmt_size(it.get('size'))})</a>")

        preview = ""
        if it["category"] == "images" and p and p.exists():
            preview = f"<p><img src='/file/{it['id']}' style='max-width:100%;max-height:520px;border:1px solid #000'></p>"

        text_content = it.get("extracted_text") or it.get("text") or ""
        sum_block = f"<p><b>Краткая выжимка:</b> {html.escape(it['summary'])}</p>" if it.get("summary") else ""

        meta_rows = [
            ("ID", str(it["id"])),
            ("Категория", f"{emoji} {cat_title}"),
            ("Дата", it["created_at"]),
            ("Теги", it.get("tags") or "-"),
            ("Источник", it.get("source") or "-"),
            ("Папка", it.get("folder") or "-"),
        ]
        meta_table = (
            "<table class='strict' style='margin:12px 0'><tbody>"
            + "".join(f"<tr><th style='width:160px'>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in meta_rows)
            + "</tbody></table>"
        )

        heading_title = it.get("name") or it.get("url") or f"Материал #{it['id']}"
        page = (
            "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Материал #{it['id']}</title><style>{CSS}</style></head><body><div class='wrap'>"
            f"<h1>{emoji} {html.escape(heading_title)}</h1>"
            f"<div class='filters'>{''.join(actions)}</div>"
            f"{meta_table}{sum_block}{preview}"
            + (f"<h3>Содержимое / извлечённый текст</h3><pre class='content'>{html.escape(text_content)}</pre>" if text_content else "")
            + "</div></body></html>"
        )
        return _apply_cookie(web.Response(text=page, content_type="text/html"), set_cookie)

    async def serve_file(request: web.Request) -> web.StreamResponse:
        item_id = int(request.match_info["id"])
        sig = request.query.get("sig")
        sig_ok = verify_signed_file_token(cfg.bot_token, item_id, sig)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not (ok or sig_ok):
            raise web.HTTPUnauthorized(text="Доступ закрыт")

        uid = _resolve_uid(request, cfg, tg_uid)
        it = db.get_item(uid, item_id)
        if not it and sig_ok:
            for u in cfg.allowed_users:
                it = db.get_item(u, item_id)
                if it:
                    break
        if not it or not it.get("path") or not Path(it["path"]).exists():
            raise web.HTTPNotFound(text="Файл на диске не найден")

        fpath = Path(it["path"])
        ctype = mimetypes.guess_type(fpath.name)[0] or "application/octet-stream"
        headers = {}
        if request.query.get("dl") == "1":
            fname = Path(it.get("name") or fpath.name).name.replace('"', "_")
            headers["Content-Disposition"] = f'attachment; filename="{fname}"'
        resp = web.FileResponse(fpath, headers=headers)
        resp.content_type = ctype
        return _apply_cookie(resp, set_cookie)

    async def export_zip(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        items = db.list_items(
            uid,
            category=(request.query.get("cat") or "").strip() or None,
            tag=(request.query.get("tag") or "").strip() or None,
            day_from=(request.query.get("day_from") or "").strip() or None,
            day_to=(request.query.get("day_to") or "").strip() or None,
            query=(request.query.get("q") or "").strip() or None,
        )
        files = [i for i in items if i.get("path") and Path(i["path"]).exists() and i["kind"] in ("file", "link")]
        texts = [i for i in items if i["kind"] in ("link", "note")]
        if not (files or texts):
            raise web.HTTPNotFound(text="Нет материалов для выгрузки")

        tmp_root = cfg.storage_dir / ".tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        tmp_dir = Path(tempfile.mkdtemp(dir=tmp_root))
        try:
            parts = await asyncio.to_thread(build_zips, files, texts, tmp_dir, "Копилка выгрузка", 10**12)
            data = await asyncio.to_thread(parts[0].read_bytes)
            return web.Response(
                body=data,
                content_type="application/zip",
                headers={"Content-Disposition": 'attachment; filename="Kopilka_export.zip"'},
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    async def api_items(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Unauthorized")
        uid = _resolve_uid(request, cfg, tg_uid)
        items = db.list_items(
            uid,
            category=(request.query.get("cat") or "").strip() or None,
            tag=(request.query.get("tag") or "").strip() or None,
            query=(request.query.get("q") or "").strip() or None,
            limit=100,
            newest_first=True,
        )
        return web.json_response({"count": len(items), "items": items})

    app.router.add_get("/", index)
    app.router.add_get("/item/{id:\\d+}", item_detail)
    app.router.add_get("/file/{id:\\d+}", serve_file)
    app.router.add_get("/export.zip", export_zip)
    app.router.add_get("/api/items", api_items)
    return app


async def start_web_server(cfg: Config, db: DB) -> web.AppRunner | None:
    if cfg.web_port <= 0:
        return None
    app = create_web_app(cfg, db)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, cfg.web_host, cfg.web_port)
    await site.start()
    log.info("Веб-витрина запущена: http://%s:%s/", cfg.web_host, cfg.web_port)
    return runner
