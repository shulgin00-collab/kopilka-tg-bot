"""Встроенная веб-витрина, Telegram Mini App и REST API на aiohttp.web (v0.6, стиль Windows 11)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import mimetypes
import re
import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from aiohttp import web

from ai_enrich import ask_knowledge_base, auto_tag_item, summarize_item_text
from archive import build_zips, safe_name
from categories import CATEGORIES, categorize
from cloud import verify_signed_file_token
from config import Config
from db import DB, extract_tags, normalize_tags
from extractor import extract_file_text
from webapp_ui import (
    APP_CLIENT_JS,
    CSS,
    DEFAULT_THEME,
    ICONS,
    THEME_BIND_SCRIPT,
    THEME_HEAD_SCRIPT,
    VALID_THEMES,
    theme_selector_html,
)

log = logging.getLogger("collector.webapp")

PAGE_SIZE = 50


def _resolve_theme(request: web.Request) -> tuple[str, bool]:
    q_theme = (request.query.get("theme") or "").strip().lower()
    if q_theme in VALID_THEMES:
        return q_theme, True
    c_theme = (request.cookies.get("kopilka_theme") or "").strip().lower()
    if c_theme in VALID_THEMES:
        return c_theme, False
    return DEFAULT_THEME, False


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
        return int(user_obj.get("id"))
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

    peer = request.remote or ""
    if not cfg.web_token and cfg.web_host in ("127.0.0.1", "localhost", "::1") and peer in ("127.0.0.1", "::1", ""):
        return True, None, False

    return False, None, False


def _highlight(text: str, query: str | None) -> str:
    escaped = html.escape(text)
    if not query:
        return escaped
    tokens = [t for t in re.findall(r"[\w]+", query, flags=re.UNICODE) if len(t) >= 2]
    if not tokens:
        return escaped
    pat = re.compile("(" + "|".join(re.escape(t) for t in tokens[:6]) + ")", flags=re.IGNORECASE)
    return pat.sub(r"<mark>\1</mark>", escaped)


def _domain_of(url: str | None) -> str:
    if not url:
        return ""
    try:
        return urlsplit(url).netloc.lower()
    except Exception:
        return ""


def _delete_item_files(it: dict) -> None:
    p = Path(it["path"]) if it.get("path") else None
    if p and p.exists():
        try:
            p.unlink()
        except OSError:
            pass
        sidecar = p.with_suffix(p.suffix + ".txt")
        if sidecar.exists():
            try:
                sidecar.unlink()
            except OSError:
                pass


def _cors_headers(request: web.Request) -> dict[str, str]:
    origin = request.headers.get("Origin") or "*"
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Headers": "Content-Type, X-Kopilka-Token, X-Telegram-Init-Data",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Credentials": "true",
    }


def _now_dates(cfg: Config) -> tuple[datetime, str, str]:
    now = datetime.now(cfg.tz)
    today_str = now.strftime("%Y-%m-%d")
    week_ago_str = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    return now, today_str, week_ago_str


def _render_sidebar(
    dash: dict[str, Any],
    *,
    active_status: str,
    active_cat: str | None,
    active_extra: str | None,
    view: str,
    sort: str,
    on_stats: bool = False,
) -> str:
    c = dash["counts"]
    cat_map = {r["category"]: int(r["cnt"]) for r in dash["by_cat"]}

    def nav_link(href: str, icon_html: str, label: str, cnt: int | None, is_active: bool) -> str:
        cnt_html = f"<span class='nav-cnt'>{cnt}</span>" if cnt is not None else ""
        return (
            f"<a class='nav-item{' active' if is_active else ''}' href='{href}'>"
            f"<span class='nav-left'>{icon_html}<span>{html.escape(label)}</span></span>{cnt_html}</a>"
        )

    def mk_url(**kw: Any) -> str:
        params = {"view": view, "sort": sort}
        params.update({k: v for k, v in kw.items() if v})
        return "/?" + urlencode(params)

    main_links = "".join([
        nav_link(mk_url(status="active"), ICONS["all"], "Все материалы", c["active"], not on_stats and active_status == "active" and not active_cat and not active_extra),
        nav_link(mk_url(status="inbox"), ICONS["inbox"], "Входящие (Inbox)", c["inbox"], not on_stats and active_status == "inbox" and not active_cat and not active_extra),
        nav_link(mk_url(status="favorites"), ICONS["star"], "Избранное", c["favorites"], not on_stats and active_status == "favorites"),
        nav_link(mk_url(status="archived"), ICONS["archive"], "Архив / Прочитано", c["archived"], not on_stats and active_status == "archived"),
        nav_link(mk_url(status="trash"), ICONS["trash"], "Корзина", c["trash"], not on_stats and active_status == "trash"),
    ])

    smart_links = "".join([
        nav_link(mk_url(extra="today"), ICONS["clock"], "Сегодня", dash["today"], not on_stats and active_extra == "today"),
        nav_link(mk_url(extra="week"), ICONS["clock"], "За 7 дней", dash["week"], not on_stats and active_extra == "week"),
        nav_link(mk_url(extra="transcribed"), ICONS["spark"], "С текстом / STT", c["transcribed"], not on_stats and active_extra == "transcribed"),
        nav_link(mk_url(extra="large"), ICONS["file"], "Крупные (>5 МБ)", c["large"], not on_stats and active_extra == "large"),
        nav_link(mk_url(extra="untagged"), ICONS["tag"], "Без тегов", c["untagged"], not on_stats and active_extra == "untagged"),
    ])

    cat_links = "".join([
        nav_link(mk_url(cat=k), f"<span>{emoji}</span>", title, cat_map.get(k, 0), not on_stats and active_cat == k)
        for k, (title, emoji) in CATEGORIES.items()
        if cat_map.get(k, 0) > 0 or active_cat == k
    ])

    stats_link = nav_link("/stats", ICONS["stats"], "Статистика и диск", None, on_stats)

    return (
        "<div id='sidebarBackdrop' class='sidebar-backdrop'></div>"
        "<aside id='sidebar' class='sidebar'>"
        "<div class='sidebar-brand'>"
        "<span class='brand-icon'>📥</span>"
        f"<div><div class='sidebar-title'>Копилка</div><div class='sidebar-sub'>{_fmt_size(c['total_size'])} в базе</div></div>"
        "</div>"
        f"<div class='nav-group'><div class='nav-head'>Разделы</div>{main_links}</div>"
        f"<div class='nav-group'><div class='nav-head'>Умные подборки</div>{smart_links}</div>"
        + (f"<div class='nav-group'><div class='nav-head'>Категории</div>{cat_links}</div>" if cat_links else "")
        + f"<div class='nav-group'><div class='nav-head'>Аналитика</div>{stats_link}</div>"
        "</aside>"
    )


def create_web_app(cfg: Config, db: DB) -> web.Application:
    app = web.Application(client_max_size=100 * 1024 * 1024)

    def _apply_cookies(
        resp: web.StreamResponse,
        auth_needed: bool,
        theme: str | None = None,
        theme_needed: bool = False,
        cors_req: web.Request | None = None,
    ) -> web.StreamResponse:
        if auth_needed:
            resp.set_cookie("kopilka_token", effective_web_token(cfg), httponly=True, samesite="Lax", max_age=30 * 86400)
        if theme_needed and theme:
            resp.set_cookie("kopilka_theme", theme, httponly=False, samesite="Lax", max_age=365 * 86400)
        if cors_req is not None:
            for k, v in _cors_headers(cors_req).items():
                resp.headers[k] = v
        return resp

    async def cors_preflight(request: web.Request) -> web.Response:
        return web.Response(status=204, headers=_cors_headers(request))

    async def index(request: web.Request) -> web.Response:
        theme, set_theme_cookie = _resolve_theme(request)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            login_html = (
                f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Копилка - вход</title>"
                "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
                f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body><div class='wrap'>"
                "<div class='login-card'>"
                "<div class='login-head'>"
                "<div class='brand'><span class='brand-icon'>🔒</span><h1>Доступ к «Копилке»</h1></div>"
                f"{theme_selector_html(theme)}</div>"
                "<p>Откройте ссылку из команды <code>/web</code> в боте или введите токен доступа:</p>"
                "<form method='get' class='filters'>"
                "<input style='flex:1' type='password' name='token' placeholder='WEB_TOKEN' required>"
                "<button type='submit' class='btn-primary'>Войти</button></form>"
                "</div>"
                "<script>"
                "if(window.Telegram&&Telegram.WebApp&&Telegram.WebApp.initData){"
                "const u=new URL(location.href);if(!u.searchParams.get('tgWebAppData')){"
                "u.searchParams.set('tgWebAppData',Telegram.WebApp.initData);location.replace(u.toString());}}"
                f"</script>{THEME_BIND_SCRIPT}</div></body></html>"
            )
            return _apply_cookies(web.Response(text=login_html, status=401, content_type="text/html"), False, theme, set_theme_cookie)

        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)

        q = (request.query.get("q") or "").strip() or None
        cat = (request.query.get("cat") or "").strip() or None
        tag = (request.query.get("tag") or "").strip() or None
        day_from = (request.query.get("day_from") or "").strip() or None
        day_to = (request.query.get("day_to") or "").strip() or None
        status = (request.query.get("status") or "active").strip().lower()
        if status not in ("active", "inbox", "favorites", "archived", "trash"):
            status = "active"
        extra = (request.query.get("extra") or "").strip().lower() or None
        sort = (request.query.get("sort") or "newest").strip().lower()
        if sort not in ("newest", "oldest", "size_desc", "name_asc"):
            sort = "newest"
        view = request.query.get("view") or "table"
        if view not in ("table", "gallery"):
            view = "table"
        try:
            limit = max(PAGE_SIZE, min(500, int(request.query.get("limit") or PAGE_SIZE)))
        except ValueError:
            limit = PAGE_SIZE

        total_count = db.count_items(
            uid,
            category=cat,
            tag=tag,
            day_from=day_from,
            day_to=day_to,
            query=q,
            status=status,
            extra_filter=extra,
            today_str=today_str,
            week_ago_str=week_ago_str,
        )
        items = db.list_items(
            uid,
            category=cat,
            tag=tag,
            day_from=day_from,
            day_to=day_to,
            query=q,
            limit=limit,
            status=status,
            sort=sort,
            extra_filter=extra,
            today_str=today_str,
            week_ago_str=week_ago_str,
        )
        dash = db.get_dashboard_stats(uid, today_str=today_str, week_ago_str=week_ago_str)
        tags = dash["top_tags"]

        cat_opts = ["<option value=''>Все категории</option>"]
        for k, (title, emoji) in CATEGORIES.items():
            sel = " selected" if k == cat else ""
            cat_opts.append(f"<option value='{html.escape(k)}'{sel}>{emoji} {html.escape(title)}</option>")

        sort_opts = [
            ("newest", "Сначала новые"),
            ("oldest", "Сначала старые"),
            ("size_desc", "По размеру"),
            ("name_asc", "По названию (А-Я)"),
        ]
        sort_html = "".join(
            f"<option value='{k}'{' selected' if k == sort else ''}>{lbl}</option>"
            for k, lbl in sort_opts
        )

        base_params = {
            k: v
            for k, v in {
                "q": q,
                "cat": cat,
                "tag": tag,
                "day_from": day_from,
                "day_to": day_to,
                "status": status if status != "active" else None,
                "extra": extra,
                "sort": sort if sort != "newest" else None,
            }.items()
            if v
        }
        qs_export = urlencode({k: v for k, v in base_params.items() if k in ("q", "cat", "tag", "day_from", "day_to")})
        qs_table = urlencode({**base_params, "view": "table"})
        qs_gallery = urlencode({**base_params, "view": "gallery"})
        qs_more = urlencode({**base_params, "view": view, "limit": limit + PAGE_SIZE})

        tag_links = "".join(
            f"<a class='tag-pill{' active' if t == tag else ''}' href='/?{urlencode({'tag': t, 'view': view, 'status': status})}'>{html.escape(t)} ({cnt})</a>"
            for t, cnt in tags
        )

        section_titles = {
            "active": "Все материалы",
            "inbox": "Входящие (Inbox)",
            "favorites": "Избранное",
            "archived": "Архив / Прочитано",
            "trash": "Корзина",
        }
        heading_text = section_titles.get(status, "Копилка материалов")
        if cat and cat in CATEGORIES:
            heading_text = f"{CATEGORIES[cat][1]} {CATEGORIES[cat][0]}"
        elif extra == "today":
            heading_text = "За сегодня"
        elif extra == "week":
            heading_text = "За 7 дней"
        elif extra == "transcribed":
            heading_text = "С текстом и расшифровкой"
        elif extra == "large":
            heading_text = "Крупные файлы (>5 МБ)"
        elif extra == "untagged":
            heading_text = "Без тегов"

        trash_banner = (
            "<div class='surface' style='display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap'>"
            "<span>Материалы в корзине хранятся 7 дней, затем удаляются автоматически.</span>"
            "<button type='button' class='btn btn-danger' onclick='emptyTrash()'>"
            f"{ICONS['trash']} Очистить корзину</button></div>"
            if status == "trash" and items
            else ""
        )

        if not items:
            body_html = (
                "<div class='empty-state'>"
                "<div class='empty-ico'>📭</div>"
                "<h3>Материалов не найдено</h3>"
                "<p>Попробуйте сбросить фильтры, перетащите файл в окно браузера или нажмите «+ Добавить».</p>"
                "<div class='actions-row' style='justify-content:center'>"
                "<button type='button' class='btn btn-primary' onclick='openUploadModal()'>+ Добавить материал</button>"
                "<a class='btn' href='/'>Сбросить фильтры</a>"
                "</div></div>"
            )
        elif view == "gallery":
            cards: list[str] = []
            for it in items:
                cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
                ext = Path(it.get("name") or it.get("path") or "").suffix.lstrip(".").upper()[:6]
                is_fav = bool(it.get("is_favorite"))
                if it["category"] == "images" and it.get("path") and Path(it["path"]).exists():
                    media_html = f"<a href='javascript:void(0)' onclick='openQuickLook({it['id']})'><img class='thumb' src='/file/{it['id']}' alt='' loading='lazy'></a>"
                else:
                    badge_ext = f"<span class='ext-badge'>{html.escape(ext)}</span>" if ext else f"<span class='sub'>{html.escape(cat_title)}</span>"
                    media_html = (
                        f"<a href='javascript:void(0)' onclick='openQuickLook({it['id']})' style='text-decoration:none'>"
                        f"<div class='card-placeholder'><span>{emoji}</span>{badge_ext}</div></a>"
                    )
                raw_title = it.get("name") or it.get("url") or (it.get("text") or "")[:70] or f"#{it['id']}"
                fav_img = ""
                if it["kind"] == "link" and it.get("url"):
                    dom = _domain_of(it["url"])
                    if dom:
                        fav_img = f"<img class='favicon' src='https://www.google.com/s2/favicons?sz=32&domain={html.escape(dom)}' alt='' onerror='this.style.display=\"none\"'>"
                hover_btns = (
                    f"<button type='button' class='icon-btn{' fav-on' if is_fav else ''}' title='Избранное' onclick='itemAction({it['id']},\"favorite\",this)'>{ICONS['star_fill' if is_fav else 'star']}</button>"
                    + (
                        f"<button type='button' class='icon-btn' title='Восстановить' onclick='itemAction({it['id']},\"restore\")'>{ICONS['restore']}</button>"
                        f"<button type='button' class='icon-btn' title='Удалить навсегда' onclick='itemAction({it['id']},\"delete\")'>{ICONS['trash']}</button>"
                        if status == "trash"
                        else f"<button type='button' class='icon-btn' title='В архив' onclick='itemAction({it['id']},\"archive\")'>{ICONS['archive']}</button>"
                        f"<button type='button' class='icon-btn' title='В корзину' onclick='itemAction({it['id']},\"trash\")'>{ICONS['trash']}</button>"
                    )
                )
                tags_sub = f"<div class='sub'>{_highlight(it['tags'], q)}</div>" if it.get("tags") else ""
                cards.append(
                    f"<div class='card'>"
                    f"<input type='checkbox' class='card-check item-chk' data-id='{it['id']}' aria-label='Выбрать #{it['id']}'>"
                    f"<div class='card-hover-bar'>{hover_btns}</div>"
                    f"{media_html}"
                    f"<div class='card-title'>{fav_img}<a href='javascript:void(0)' onclick='openQuickLook({it['id']})'>{_highlight(raw_title, q)}</a></div>"
                    f"<div class='sub'>#{it['id']} · {html.escape(it['created_at'][:16])} · {_fmt_size(it.get('size'))}</div>"
                    f"{tags_sub}</div>"
                )
            density_bar = (
                "<div style='display:flex;justify-content:flex-end;margin-bottom:10px'>"
                "<div class='segmented' aria-label='Размер плиток'>"
                "<button type='button' data-density='large' onclick=\"setDensity('large')\">Крупные</button>"
                "<button type='button' class='active' data-density='medium' onclick=\"setDensity('medium')\">Средние</button>"
                "<button type='button' data-density='compact' onclick=\"setDensity('compact')\">Компактные</button>"
                "</div></div>"
            )
            body_html = f"{density_bar}<div id='galleryGrid' class='gallery'>{''.join(cards)}</div>"
        else:
            rows: list[str] = []
            for it in items:
                cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
                is_fav = bool(it.get("is_favorite"))
                if it["kind"] == "link":
                    main_cell = (
                        f"<a href='{html.escape(it['url'], quote=True)}' target='_blank' rel='noopener'>"
                        f"<b>{_highlight(it.get('name') or it['url'], q)}</b></a>"
                        f"<div class='sub'><a href='javascript:void(0)' onclick='openQuickLook({it['id']})'>Предпросмотр</a> · "
                        f"<a href='/item/{it['id']}'>Карточка</a></div>"
                    )
                elif it["kind"] == "note":
                    snippet = (it.get("text") or "")[:140]
                    main_cell = f"<a href='javascript:void(0)' onclick='openQuickLook({it['id']})'>{_highlight(snippet, q)}</a>"
                else:
                    dl = f" · <a href='/file/{it['id']}?dl=1'>Скачать</a>" if it.get("path") and Path(it["path"]).exists() else ""
                    main_cell = f"<a href='javascript:void(0)' onclick='openQuickLook({it['id']})'><b>{_highlight(it.get('name') or 'файл', q)}</b></a>{dl}"

                if it.get("summary"):
                    main_cell += f"<div class='sub'>Кратко: {_highlight(it['summary'][:160], q)}</div>"
                elif it.get("tg_type") in ("voice", "video_note") and it.get("extracted_text"):
                    main_cell += f"<div class='sub'>Расшифровка: {_highlight(it['extracted_text'][:160], q)}</div>"

                meta_parts = [p for p in (it.get("tags"), f"из {it['source']}" if it.get("source") else None, f"папка {it['folder']}" if it.get("folder") else None) if p]
                if status == "trash":
                    act_html = (
                        f"<div class='row-actions'>"
                        f"<button type='button' class='row-act' title='Восстановить' onclick='itemAction({it['id']},\"restore\")'>↩</button>"
                        f"<button type='button' class='row-act' title='Удалить навсегда' onclick='itemAction({it['id']},\"delete\")'>✕</button>"
                        "</div>"
                    )
                else:
                    act_html = (
                        f"<div class='row-actions'>"
                        f"<button type='button' class='row-act' title='Избранное' onclick='itemAction({it['id']},\"favorite\",this)'>{'★' if is_fav else '☆'}</button>"
                        f"<button type='button' class='row-act' title='Архив' onclick='itemAction({it['id']},\"archive\")'>✓</button>"
                        f"<button type='button' class='row-act' title='В корзину' onclick='itemAction({it['id']},\"trash\")'>🗑</button>"
                        "</div>"
                    )
                rows.append(
                    f"<tr><td style='width:28px'><input type='checkbox' class='item-chk' data-id='{it['id']}'></td>"
                    f"<td>{it['id']}</td>"
                    f"<td>{html.escape(it['created_at'][:16])}</td>"
                    f"<td>{emoji} {html.escape(cat_title)}</td>"
                    f"<td>{main_cell}</td>"
                    f"<td>{_highlight(' · '.join(meta_parts), q)}</td>"
                    f"<td>{_fmt_size(it.get('size')) if it['kind'] == 'file' else '-'}</td>"
                    f"<td>{act_html}</td></tr>"
                )
            body_html = (
                "<div class='table-card'><table class='strict'><thead><tr>"
                "<th style='width:28px'><input type='checkbox' id='checkAll' aria-label='Выбрать всё'></th>"
                "<th>ID</th><th>Дата</th><th>Категория</th><th>Материал</th><th>Теги / Источник</th><th>Размер</th><th>Действия</th>"
                f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
            )

        load_more_html = (
            f"<div class='load-more-wrap'><a class='btn' href='/?{qs_more}'>Показать ещё ({len(items)} из {total_count})</a></div>"
            if len(items) < total_count
            else ""
        )

        sidebar_html = _render_sidebar(dash, active_status=status, active_cat=cat, active_extra=extra, view=view, sort=sort)
        tags_section = f"<div class='tags-bar'>{tag_links}</div>" if tag_links else ""
        cat_json = json.dumps([[k, v[0], v[1]] for k, v in CATEGORIES.items()], ensure_ascii=False)

        modals_html = (
            "<div id='globalDrop' class='global-drop'>Отпустите файл, чтобы сохранить в Копилку</div>"
            "<div id='drawerBackdrop' class='drawer-backdrop' onclick='if(event.target===this)closeQuickLook()'>"
            "<div class='drawer'>"
            "<div class='drawer-head'><h2 id='drawerTitle'>Предпросмотр</h2>"
            f"<button type='button' class='icon-btn' onclick='closeQuickLook()' aria-label='Закрыть'>{ICONS['close']}</button></div>"
            "<div id='drawerBody'></div></div></div>"
            "<div id='uploadModal' class='modal-backdrop' onclick='if(event.target===this)closeUploadModal()'>"
            "<div class='modal'>"
            "<div class='modal-head'><h2>Добавить в Копилку</h2>"
            f"<button type='button' class='icon-btn' onclick='closeUploadModal()'>{ICONS['close']}</button></div>"
            "<form id='uploadForm' enctype='multipart/form-data'>"
            "<div class='field'><label>Файл (или перетащите в окно / Ctrl+V скриншот)</label><input type='file' name='file'></div>"
            "<div class='field'><label>Ссылка (URL)</label><input type='url' name='url' placeholder='https://...'></div>"
            "<div class='field'><label>Заметка или описание</label><textarea name='text' rows='3' placeholder='Текст заметки...'></textarea></div>"
            "<div class='field'><label>Теги (необязательно)</label><input type='text' name='tags' placeholder='#работа #важно'></div>"
            "<div class='actions-row'><button type='submit' class='btn-primary'>Сохранить</button>"
            "<button type='button' class='btn' onclick='closeUploadModal()'>Отмена</button></div>"
            "</form></div></div>"
            "<div id='askModal' class='modal-backdrop' onclick='if(event.target===this)closeAskModal()'>"
            "<div class='modal'>"
            "<div class='modal-head'><h2>Спросить Копилку (ИИ-поиск по базе)</h2>"
            f"<button type='button' class='icon-btn' onclick='closeAskModal()'>{ICONS['close']}</button></div>"
            "<form id='askForm'>"
            "<div class='field'><label>Вопрос по вашим документам, заметкам и расшифровкам</label>"
            "<input id='askInput' type='text' placeholder='Например: какой срок сдачи по договору?' required></div>"
            "<div class='actions-row'><button type='submit' class='btn-primary'>Найти ответ</button>"
            "<button type='button' class='btn' onclick='closeAskModal()'>Закрыть</button></div>"
            "</form><div id='askResult' style='margin-top:12px'></div></div></div>"
            "<div id='bulkBar' class='bulk-bar'>"
            "<span>Выбрано: <b id='bulkCount'>0</b></span>"
            "<button type='button' class='btn' onclick=\"runBulk('zip')\">ZIP</button>"
            "<button type='button' class='btn' onclick=\"runBulk('favorite')\">★ Избранное</button>"
            "<button type='button' class='btn' onclick=\"runBulk('archive')\">✓ Архив</button>"
            "<button type='button' class='btn' onclick=\"runBulk('tag')\"># Тег</button>"
            + (
                "<button type='button' class='btn' onclick=\"runBulk('restore')\">↩ Восстановить</button>"
                "<button type='button' class='btn btn-danger' onclick=\"runBulk('delete')\">Удалить навсегда</button>"
                if status == "trash"
                else "<button type='button' class='btn btn-danger' onclick=\"runBulk('trash')\">В корзину</button>"
            )
            + "<button type='button' class='icon-btn' onclick='clearBulk()' title='Снять выбор'>✕</button></div>"
        )

        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Копилка материалов</title>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body>"
            f"<div class='app-shell'>{sidebar_html}<main class='main-area'>"
            "<header class='topbar'>"
            "<div class='brand'>"
            f"<button type='button' id='menuToggleBtn' class='btn menu-btn' aria-label='Меню'>{ICONS['menu']}</button>"
            f"<h1>{html.escape(heading_text)}<span class='badge-count'>{total_count}</span></h1></div>"
            "<div class='topbar-actions'>"
            f"<button type='button' class='btn btn-primary' onclick='openUploadModal()'>{ICONS['plus']} Добавить</button>"
            f"<button type='button' class='btn' onclick='openAskModal()'>{ICONS['spark']} Спросить ИИ</button>"
            "<div class='segmented' role='tablist' aria-label='Вид списка'>"
            f"<a href='/?{qs_table}' class='{'active' if view == 'table' else ''}'>{ICONS['table']} Таблица</a>"
            f"<a href='/?{qs_gallery}' class='{'active' if view == 'gallery' else ''}'>{ICONS['grid']} Галерея</a>"
            "</div>"
            f"<a class='btn' href='/export.zip?{qs_export}'>{ICONS['zip']} ZIP</a>"
            f"{theme_selector_html(theme)}"
            "</div></header>"
            "<section class='surface'>"
            "<form id='filterForm' method='get' action='/' class='filters'>"
            f"<input type='hidden' name='view' value='{html.escape(view)}'>"
            f"<input type='hidden' name='status' value='{html.escape(status)}'>"
            + (f"<input type='hidden' name='extra' value='{html.escape(extra)}'>" if extra else "")
            + f"<div class='search-wrap'>{ICONS['search']}"
            f"<input id='searchInput' type='text' name='q' value='{html.escape(q or '')}' placeholder='Поиск по названию, тексту, PDF, OCR...'>"
            "<span class='kbd-hint'>Ctrl+K</span></div>"
            f"<select name='cat' onchange='this.form.submit()'>{''.join(cat_opts)}</select>"
            f"<select name='sort' onchange='this.form.submit()' title='Сортировка'>{sort_html}</select>"
            f"<input type='text' name='tag' value='{html.escape(tag or '')}' placeholder='#тег' style='width:105px'>"
            f"<input type='date' name='day_from' value='{html.escape(day_from or '')}' title='Дата с'>"
            f"<input type='date' name='day_to' value='{html.escape(day_to or '')}' title='Дата по'>"
            "<button type='submit' class='btn-primary'>Найти</button>"
            "<a class='btn' href='/'>Сброс</a>"
            "</form>"
            f"{tags_section}</section>"
            f"{trash_banner}{body_html}{load_more_html}"
            "</main></div>"
            f"{modals_html}"
            f"<script>window.KOPILKA_STATE={{categories:{cat_json}}};</script>"
            f"{THEME_BIND_SCRIPT}{APP_CLIENT_JS}</body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie)

    async def item_detail(request: web.Request) -> web.Response:
        theme, set_theme_cookie = _resolve_theme(request)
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
        exists = bool(p and p.exists())
        ext = (p.suffix.lower() if p else Path(it.get("name") or "").suffix.lower())
        is_fav = bool(it.get("is_favorite"))
        is_arch = bool(it.get("is_archived"))
        is_trash = bool(it.get("deleted_at"))

        actions = [f"<a class='btn' href='/'>{ICONS['back']} Назад</a>"]
        if it.get("url"):
            actions.append(f"<a class='btn btn-primary' href='{html.escape(it['url'], quote=True)}' target='_blank' rel='noopener'>🔗 Открыть оригинал</a>")
        if exists:
            actions.append(f"<a class='btn' href='/file/{it['id']}'>Открыть файл</a>")
            actions.append(f"<a class='btn btn-primary' href='/file/{it['id']}?dl=1'>{ICONS['zip']} Скачать ({_fmt_size(it.get('size'))})</a>")
        actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"favorite\",this)'>{'★ В избранном' if is_fav else '☆ В избранное'}</button>")
        actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"archive\")'>{'Вернуть в Inbox' if is_arch else '✓ В архив'}</button>")
        actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"autotag\")'>{ICONS['spark']} ИИ-теги</button>")
        if is_trash:
            actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"restore\")'>{ICONS['restore']} Восстановить</button>")
            actions.append(f"<button type='button' class='btn btn-danger' onclick='itemAction({it['id']},\"delete\")'>{ICONS['trash']} Удалить навсегда</button>")
        else:
            actions.append(f"<button type='button' class='btn btn-danger' onclick='itemAction({it['id']},\"trash\")'>{ICONS['trash']} В корзину</button>")

        preview = ""
        if exists:
            if it["category"] == "images":
                preview = f"<div class='surface'><img class='preview-img' src='/file/{it['id']}' alt=''></div>"
            elif ext == ".pdf":
                preview = f"<div class='surface'><iframe class='pdf-frame' src='/file/{it['id']}'></iframe></div>"
            elif ext in (".mp3", ".ogg", ".oga", ".wav", ".m4a", ".flac", ".opus") or it.get("tg_type") == "voice":
                preview = f"<div class='surface'><h3 class='sec-title' style='margin-top:0'>Аудиоплеер</h3><audio class='media-player' controls src='/file/{it['id']}'></audio></div>"
            elif ext in (".mp4", ".webm", ".mov", ".mkv") or it.get("tg_type") == "video_note":
                preview = f"<div class='surface'><h3 class='sec-title' style='margin-top:0'>Видеоплеер</h3><video class='media-player' controls src='/file/{it['id']}'></video></div>"

        text_content = it.get("extracted_text") or it.get("text") or ""
        sum_block = f"<div class='callout'><b>Краткая выжимка:</b> {html.escape(it['summary'])}</div>" if it.get("summary") else ""

        meta_rows = [
            ("ID", str(it["id"])),
            ("Категория", f"{emoji} {cat_title}"),
            ("Статус", "Корзина" if is_trash else ("Архив" if is_arch else "Входящие")),
            ("Избранное", "Да" if is_fav else "Нет"),
            ("Дата", it["created_at"]),
            ("Теги", it.get("tags") or "-"),
            ("Источник", it.get("source") or "-"),
            ("Папка", it.get("folder") or "-"),
        ]
        meta_table = (
            "<div class='table-card' style='margin-bottom:14px'><table class='strict'><tbody>"
            + "".join(f"<tr><th style='width:160px'>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in meta_rows)
            + "</tbody></table></div>"
        )

        content_block = ""
        if text_content:
            content_block = (
                "<div class='surface'>"
                "<div style='display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap'>"
                "<h3 class='sec-title' style='margin:0'>Содержимое / извлечённый текст</h3>"
                "<div class='actions-row'>"
                "<button type='button' class='btn' onclick='toggleReaderMode()'>Режим чтения</button>"
                f"<button type='button' class='btn' onclick='copyText(document.getElementById(\"rawText\").textContent,\"Текст скопирован\")'>{ICONS['copy']} Копировать</button>"
                "</div></div>"
                f"<pre id='rawText' class='content'>{html.escape(text_content)}</pre></div>"
            )

        heading_title = it.get("name") or it.get("url") or f"Материал #{it['id']}"
        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Материал #{it['id']}</title>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body><div class='wrap'>"
            "<header class='topbar'>"
            f"<div class='brand'><span class='brand-icon'>{emoji}</span><h1>{html.escape(heading_title)}</h1></div>"
            f"<div class='topbar-actions'>{theme_selector_html(theme)}</div></header>"
            f"<div class='surface'><div class='actions-row'>{''.join(actions)}</div>{sum_block}</div>"
            f"{meta_table}{preview}{content_block}"
            f"</div>{THEME_BIND_SCRIPT}{APP_CLIENT_JS}</body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie)

    async def stats_page(request: web.Request) -> web.Response:
        theme, set_theme_cookie = _resolve_theme(request)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        dash = db.get_dashboard_stats(uid, today_str=today_str, week_ago_str=week_ago_str)
        c = dash["counts"]

        sidebar_html = _render_sidebar(dash, active_status="active", active_cat=None, active_extra=None, view="table", sort="newest", on_stats=True)

        kpis = (
            "<div class='kpi-grid'>"
            f"<div class='kpi'><div class='kpi-val'>{c['active']}</div><div class='kpi-lbl'>Всего материалов</div></div>"
            f"<div class='kpi'><div class='kpi-val'>{_fmt_size(c['total_size'])}</div><div class='kpi-lbl'>Объём файлов</div></div>"
            f"<div class='kpi'><div class='kpi-val'>{c['favorites']}</div><div class='kpi-lbl'>В избранном</div></div>"
            f"<div class='kpi'><div class='kpi-val'>{dash['week']}</div><div class='kpi-lbl'>За последние 7 дней</div></div>"
            f"<div class='kpi'><div class='kpi-val'>{c['trash']}</div><div class='kpi-lbl'>В корзине</div></div>"
            "</div>"
        )

        max_day = max((int(d["cnt"]) for d in dash["by_day"]), default=1) or 1
        bars = "".join(
            f"<div class='bar-col' title='{html.escape(d['day'])}: {d['cnt']}'>"
            f"<span class='bar-lbl'>{d['cnt']}</span>"
            f"<div class='bar-fill' style='height:{max(6, int(int(d['cnt']) * 90 / max_day))}px'></div>"
            f"<span class='bar-lbl'>{html.escape(d['day'][5:])}</span></div>"
            for d in dash["by_day"]
        )
        chart_html = (
            "<div class='surface'><h3 class='sec-title' style='margin-top:0'>Активность по дням (последние 14 дней)</h3>"
            f"<div class='bar-chart'>{bars or '<span class=\"sub\">Пока нет данных</span>'}</div></div>"
        )

        cat_rows = "".join(
            f"<tr><td>{CATEGORIES.get(r['category'], ('Прочее', '📦'))[1]} {html.escape(CATEGORIES.get(r['category'], ('Прочее', '📦'))[0])}</td>"
            f"<td>{r['cnt']}</td><td>{_fmt_size(r['size'])}</td></tr>"
            for r in sorted(dash["by_cat"], key=lambda x: int(x["cnt"]), reverse=True)
        )
        cat_table = (
            "<div class='table-card' style='margin-bottom:14px'><table class='strict'><thead>"
            "<tr><th>Категория</th><th>Количество</th><th>Размер</th></tr></thead>"
            f"<tbody>{cat_rows or '<tr><td colspan=3>Пусто</td></tr>'}</tbody></table></div>"
        )

        tag_pills = "".join(
            f"<a class='tag-pill' href='/?{urlencode({'tag': t})}'>{html.escape(t)} ({cnt})</a>"
            for t, cnt in dash["top_tags"]
        )
        tags_card = f"<div class='surface'><h3 class='sec-title' style='margin-top:0'>Популярные теги</h3><div class='tags-bar'>{tag_pills or '<span class=\"sub\">Тегов пока нет</span>'}</div></div>"

        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Статистика Копилки</title>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body>"
            f"<div class='app-shell'>{sidebar_html}<main class='main-area'>"
            "<header class='topbar'>"
            f"<div class='brand'><button type='button' id='menuToggleBtn' class='btn menu-btn'>{ICONS['menu']}</button>"
            "<h1>Статистика и хранилище</h1></div>"
            f"<div class='topbar-actions'><a class='btn' href='/'>{ICONS['back']} К материалам</a>{theme_selector_html(theme)}</div>"
            "</header>"
            f"{kpis}{chart_html}{cat_table}{tags_card}"
            "</main></div>"
            f"{THEME_BIND_SCRIPT}{APP_CLIENT_JS}</body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie)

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
        return _apply_cookies(resp, set_cookie)

    async def export_zip(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        ids_raw = (request.query.get("ids") or "").strip()
        if ids_raw:
            wanted = [int(x) for x in re.findall(r"\d+", ids_raw)]
            items = [it for iid in wanted if (it := db.get_item(uid, iid))]
        else:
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

    # --- JSON API ---
    async def api_items(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        limit = max(1, min(200, int(request.query.get("limit") or 100)))
        offset = max(0, int(request.query.get("offset") or 0))
        status = (request.query.get("status") or "active").strip().lower()
        items = db.list_items(
            uid,
            category=(request.query.get("cat") or "").strip() or None,
            tag=(request.query.get("tag") or "").strip() or None,
            query=(request.query.get("q") or "").strip() or None,
            status=status,
            sort=(request.query.get("sort") or "newest").strip().lower(),
            extra_filter=(request.query.get("extra") or "").strip().lower() or None,
            today_str=today_str,
            week_ago_str=week_ago_str,
            limit=limit,
            offset=offset,
        )
        total = db.count_items(
            uid,
            category=(request.query.get("cat") or "").strip() or None,
            tag=(request.query.get("tag") or "").strip() or None,
            query=(request.query.get("q") or "").strip() or None,
            status=status,
            extra_filter=(request.query.get("extra") or "").strip().lower() or None,
            today_str=today_str,
            week_ago_str=week_ago_str,
        )
        return web.json_response(
            {"count": len(items), "total": total, "has_more": offset + len(items) < total, "items": items},
            headers=_cors_headers(request),
        )

    async def api_item_get(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        it = db.get_item(uid, int(request.match_info["id"]))
        if not it:
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        p = Path(it["path"]) if it.get("path") else None
        it["file_exists"] = bool(p and p.exists())
        it["ext"] = p.suffix.lower() if p else Path(it.get("name") or "").suffix.lower()
        return web.json_response(it, headers=_cors_headers(request))

    async def api_item_update(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        item_id = int(request.match_info["id"])
        it = db.get_item(uid, item_id)
        if not it:
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        data = await request.json()
        updates: dict[str, Any] = {}
        if "name" in data and data["name"] is not None:
            updates["name"] = str(data["name"]).strip()[:260]
        if "tags" in data:
            updates["tags"] = normalize_tags(str(data["tags"] or ""))
        if "category" in data and data["category"] in CATEGORIES:
            updates["category"] = data["category"]
        if "text" in data and data["text"] is not None:
            updates["text"] = str(data["text"])
        if updates:
            db.update_item(uid, item_id, **updates)
        return web.json_response({"ok": True, "item": db.get_item(uid, item_id)}, headers=_cors_headers(request))

    async def api_item_action(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        item_id = int(request.match_info["id"])
        it = db.get_item(uid, item_id)
        if not it:
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        body = await request.json()
        act = (body.get("action") or "").strip().lower()
        now, _, _ = _now_dates(cfg)

        if act == "favorite":
            val = db.toggle_favorite(uid, item_id)
            return web.json_response({"ok": True, "is_favorite": val}, headers=_cors_headers(request))
        if act == "archive":
            val = db.toggle_archive(uid, item_id)
            return web.json_response({"ok": True, "is_archived": val}, headers=_cors_headers(request))
        if act == "trash":
            db.soft_delete_item(uid, item_id, now.strftime("%Y-%m-%d %H:%M:%S"))
            return web.json_response({"ok": True}, headers=_cors_headers(request))
        if act == "restore":
            db.restore_item(uid, item_id)
            return web.json_response({"ok": True}, headers=_cors_headers(request))
        if act == "delete":
            _delete_item_files(it)
            db.delete_item(uid, item_id)
            return web.json_response({"ok": True}, headers=_cors_headers(request))
        if act == "autotag":
            src_txt = it.get("extracted_text") or it.get("text") or it.get("url") or ""
            new_tags, new_sum = await auto_tag_item(src_txt, it.get("name"), cfg)
            merged_tags = normalize_tags(" ".join(filter(None, [it.get("tags") or "", " ".join(new_tags)])))
            upd: dict[str, Any] = {}
            if merged_tags:
                upd["tags"] = merged_tags
            if new_sum and not it.get("summary"):
                upd["summary"] = new_sum
            if upd:
                db.update_item(uid, item_id, **upd)
            return web.json_response({"ok": True, "tags": merged_tags, "summary": new_sum}, headers=_cors_headers(request))

        return web.json_response({"error": "Unknown action"}, status=400, headers=_cors_headers(request))

    async def api_bulk(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        body = await request.json()
        ids = [int(x) for x in (body.get("ids") or []) if str(x).isdigit()]
        act = (body.get("action") or "").strip().lower()
        val = body.get("value")
        now, _, _ = _now_dates(cfg)
        affected = 0
        for iid in ids:
            it = db.get_item(uid, iid)
            if not it:
                continue
            if act == "favorite":
                db.toggle_favorite(uid, iid, True)
            elif act == "unfavorite":
                db.toggle_favorite(uid, iid, False)
            elif act == "archive":
                db.toggle_archive(uid, iid, True)
            elif act == "unarchive":
                db.toggle_archive(uid, iid, False)
            elif act == "trash":
                db.soft_delete_item(uid, iid, now.strftime("%Y-%m-%d %H:%M:%S"))
            elif act == "restore":
                db.restore_item(uid, iid)
            elif act == "delete":
                _delete_item_files(it)
                db.delete_item(uid, iid)
            elif act == "tag" and val:
                merged = normalize_tags(" ".join(filter(None, [it.get("tags") or "", str(val)])))
                db.update_item(uid, iid, tags=merged)
            elif act == "category" and val in CATEGORIES:
                db.update_item(uid, iid, category=val)
            else:
                continue
            affected += 1
        return web.json_response({"ok": True, "affected": affected}, headers=_cors_headers(request))

    async def api_trash_empty(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        trash_items = db.list_trash(uid)
        for it in trash_items:
            _delete_item_files(it)
            db.delete_item(uid, it["id"])
        return web.json_response({"ok": True, "deleted": len(trash_items)}, headers=_cors_headers(request))

    async def api_upload(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        now, today_str, _ = _now_dates(cfg)
        created_at = now.strftime("%Y-%m-%d %H:%M:%S")

        file_bytes: bytes | None = None
        file_name: str | None = None
        file_mime: str | None = None
        url_val = ""
        text_val = ""
        tags_val = ""
        title_val = ""

        ctype = (request.content_type or "").lower()
        if "application/json" in ctype:
            data = await request.json()
            url_val = (data.get("url") or "").strip()
            text_val = (data.get("text") or "").strip()
            tags_val = (data.get("tags") or "").strip()
            title_val = (data.get("title") or data.get("name") or "").strip()
        else:
            reader = await request.multipart()
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name == "file" and part.filename:
                    file_name = part.filename
                    file_mime = part.headers.get("Content-Type")
                    file_bytes = await part.read(decode=False)
                elif part.name == "url":
                    url_val = (await part.text()).strip()
                elif part.name == "text":
                    text_val = (await part.text()).strip()
                elif part.name == "tags":
                    tags_val = (await part.text()).strip()
                elif part.name in ("title", "name"):
                    title_val = (await part.text()).strip()

        merged_tags = normalize_tags(" ".join(filter(None, [tags_val, " ".join(extract_tags(text_val))])))

        if file_bytes is not None and file_name:
            clean_name = safe_name(file_name)
            cat = categorize(clean_name, file_mime)
            dest_dir = cfg.storage_dir / str(uid) / today_str / cat
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / clean_name
            i = 1
            while dest.exists():
                dest = dest_dir / f"{Path(clean_name).stem}_{i}{Path(clean_name).suffix}"
                i += 1
            await asyncio.to_thread(dest.write_bytes, file_bytes)
            extracted = await asyncio.to_thread(extract_file_text, dest)
            summary = await summarize_item_text(extracted, cfg) if extracted else None
            item_id = db.add_item(
                user_id=uid,
                kind="file",
                category=cat,
                name=clean_name,
                path=str(dest),
                text=text_val or None,
                size=len(file_bytes),
                tags=merged_tags,
                source="Веб-витрина",
                extracted_text=extracted,
                summary=summary,
                created_at=created_at,
                day=today_str,
            )
            return web.json_response({"ok": True, "id": item_id, "kind": "file"}, headers=_cors_headers(request))

        if url_val:
            dup = db.find_by_url(uid, url_val)
            if dup:
                return web.json_response({"ok": True, "id": dup["id"], "duplicate": True}, headers=_cors_headers(request))
            item_id = db.add_item(
                user_id=uid,
                kind="link",
                category="links",
                name=title_val or url_val[:120],
                url=url_val,
                text=text_val or None,
                tags=merged_tags,
                source="Браузер / Веб",
                created_at=created_at,
                day=today_str,
            )
            return web.json_response({"ok": True, "id": item_id, "kind": "link"}, headers=_cors_headers(request))

        if text_val:
            summary = await summarize_item_text(text_val, cfg)
            item_id = db.add_item(
                user_id=uid,
                kind="note",
                category="notes",
                name=title_val or text_val[:80].replace("\n", " "),
                text=text_val,
                tags=merged_tags,
                source="Веб-витрина",
                summary=summary,
                created_at=created_at,
                day=today_str,
            )
            return web.json_response({"ok": True, "id": item_id, "kind": "note"}, headers=_cors_headers(request))

        return web.json_response({"error": "Передайте файл, ссылку или текст заметки"}, status=400, headers=_cors_headers(request))

    async def api_ask(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        body = await request.json()
        question = (body.get("question") or "").strip()
        if not question:
            return web.json_response({"error": "Пустой вопрос"}, status=400, headers=_cors_headers(request))
        found = db.list_items(uid, query=question, limit=8, newest_first=True)
        if not found:
            words = [w for w in re.findall(r"[a-zA-Zа-яА-ЯёЁ0-9]{3,}", question)][:4]
            for w in words:
                found.extend(db.list_items(uid, query=w, limit=4, newest_first=True))
            seen: set[int] = set()
            uniq: list[dict] = []
            for it in found:
                if it["id"] not in seen:
                    seen.add(it["id"])
                    uniq.append(it)
            found = uniq[:8]
        answer = await ask_knowledge_base(question, found, cfg)
        sources = [{"id": it["id"], "title": (it.get("name") or it.get("url") or f"#{it['id']}")[:60]} for it in found[:6]]
        return web.json_response({"ok": True, "answer": answer, "sources": sources}, headers=_cors_headers(request))

    async def api_stats(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        return web.json_response(db.get_dashboard_stats(uid, today_str=today_str, week_ago_str=week_ago_str), headers=_cors_headers(request))

    app.router.add_get("/", index)
    app.router.add_get("/item/{id:\\d+}", item_detail)
    app.router.add_get("/stats", stats_page)
    app.router.add_get("/file/{id:\\d+}", serve_file)
    app.router.add_get("/export.zip", export_zip)
    app.router.add_route("OPTIONS", "/api/{tail:.*}", cors_preflight)
    app.router.add_get("/api/items", api_items)
    app.router.add_get("/api/items/{id:\\d+}", api_item_get)
    app.router.add_post("/api/items/{id:\\d+}", api_item_update)
    app.router.add_post("/api/items/{id:\\d+}/action", api_item_action)
    app.router.add_post("/api/bulk", api_bulk)
    app.router.add_post("/api/trash/empty", api_trash_empty)
    app.router.add_post("/api/upload", api_upload)
    app.router.add_post("/api/ask", api_ask)
    app.router.add_get("/api/stats", api_stats)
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
