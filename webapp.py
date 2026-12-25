"""Встроенная веб-витрина, Telegram Mini App и REST API на aiohttp.web (v1.0, стиль Windows 11)."""
from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import html
import io
import json
import logging
import mimetypes
import re
import secrets
import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from aiohttp import web

from ai_enrich import (
    ask_knowledge_base,
    auto_tag_item,
    compute_embedding,
    cosine_similarity,
    ocr_with_gemini,
    semantic_search_items,
    summarize_item_text,
    transcribe_media,
)
from archive import build_zips, safe_name
from categories import CATEGORIES, categorize
from cloud import (
    build_signed_export_token,
    build_signed_file_token,
    verify_signed_export_token,
    verify_signed_file_token,
)
from cloud_sync import (
    CLOUD_PROVIDERS,
    download_from_cloud_url,
    ensure_cloud_folder,
    pull_from_cloud_target,
    sync_all_items_to_target,
    sync_item_to_clouds,
)
from config import MB, Config
from db import DB, extract_tags, normalize_tags
from extractor import IMAGE_OCR_EXTENSIONS, extract_file_text
from rss_poller import check_single_feed
from scraper import estimate_read_minutes, fetch_page_snapshot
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


def _ext_badge_class(ext: str) -> str:
    e = ext.lower()
    if e == "pdf":
        return "ext-badge ext-pdf"
    if e in ("doc", "docx", "odt", "rtf"):
        return "ext-badge ext-doc"
    if e in ("xls", "xlsx", "ods", "csv"):
        return "ext-badge ext-xls"
    if e in ("ppt", "pptx", "odp"):
        return "ext-badge ext-ppt"
    if e in ("mp3", "ogg", "wav", "m4a", "flac", "opus"):
        return "ext-badge ext-aud"
    if e in ("zip", "rar", "7z", "tar", "gz"):
        return "ext-badge ext-zip"
    return "ext-badge"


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
        "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
        "Access-Control-Allow-Credentials": "true",
    }


def _now_dates(cfg: Config) -> tuple[datetime, str, str]:
    now = datetime.now(cfg.tz)
    return now, now.strftime("%Y-%m-%d"), (now - timedelta(days=7)).strftime("%Y-%m-%d")


def _vault_cookie_token(cfg: Config, uid: int) -> str:
    return hmac.new(cfg.bot_token.encode("utf-8"), f"vault:{uid}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def _is_vault_unlocked(request: web.Request, cfg: Config, uid: int) -> bool:
    c = request.cookies.get("kopilka_vault") or request.headers.get("X-Kopilka-Vault") or ""
    return bool(c and hmac.compare_digest(c, _vault_cookie_token(cfg, uid)))


def _find_related_items(db: DB, uid: int, item: dict, limit: int = 5) -> list[dict]:
    """Находит похожие материалы по ручным ссылкам [[#ID]], эмбеддингам и общим тегам/коллекции."""
    pool = db.list_items(uid, status="active", limit=200, newest_first=True)
    by_id = {it["id"]: it for it in pool}
    manual_ids: list[int] = []
    full_txt = " ".join(str(item.get(k) or "") for k in ("text", "note", "extracted_text"))
    for m in re.findall(r"\[\[#(\d+)\]\]", full_txt):
        iid = int(m)
        if iid != item["id"] and iid in by_id and iid not in manual_ids:
            manual_ids.append(iid)

    my_vec: list[float] = []
    if item.get("embedding"):
        try:
            my_vec = json.loads(item["embedding"])
        except Exception:
            my_vec = []
    my_tags = set((item.get("tags") or "").split())

    scored: list[tuple[float, dict]] = []
    for cand in pool:
        if cand["id"] == item["id"] or cand["id"] in manual_ids:
            continue
        score = 0.0
        if my_vec and cand.get("embedding"):
            try:
                cv = json.loads(cand["embedding"])
                score += cosine_similarity(my_vec, cv) * 2.0
            except Exception:
                pass
        c_tags = set((cand.get("tags") or "").split())
        if my_tags and c_tags:
            score += 0.4 * len(my_tags & c_tags)
        if item.get("collection") and item.get("collection") == cand.get("collection"):
            score += 0.5
        if score > 0.15:
            scored.append((score, cand))
    scored.sort(key=lambda x: x[0], reverse=True)
    res = [by_id[i] for i in manual_ids] + [c for _, c in scored]
    return res[:limit]


def _render_sidebar(
    dash: dict[str, Any],
    *,
    active_status: str = "active",
    active_cat: str | None = None,
    active_collection: str | None = None,
    active_extra: str | None = None,
    view: str = "table",
    sort: str = "newest",
    active_page: str = "home",
) -> str:
    c = dash["counts"]
    cat_map = {r["category"]: int(r["cnt"]) for r in dash["by_cat"]}
    collections = dash.get("collections") or []
    on_home = active_page == "home"

    def nav_link(
        href: str, icon_html: str, label: str, cnt: int | None, is_active: bool, drop_act: str = "", drop_val: str = ""
    ) -> str:
        cnt_html = f"<span class='nav-cnt'>{cnt}</span>" if cnt is not None else ""
        drop_attr = f" data-drop-action='{html.escape(drop_act)}' data-drop-value='{html.escape(drop_val)}'" if drop_act else ""
        return (
            f"<a class='nav-item{' active' if is_active else ''}' href='{href}'{drop_attr}>"
            f"<span class='nav-left'>{icon_html}<span>{html.escape(label)}</span></span>{cnt_html}</a>"
        )

    def mk_url(**kw: Any) -> str:
        params = {"view": view, "sort": sort}
        params.update({k: v for k, v in kw.items() if v})
        return "/?" + urlencode(params)

    main_links = "".join([
        nav_link(mk_url(status="active"), ICONS["all"], "Все материалы", c["active"], on_home and active_status == "active" and not active_cat and not active_extra and not active_collection),
        nav_link(mk_url(status="inbox"), ICONS["inbox"], "Входящие (Inbox)", c["inbox"], on_home and active_status == "inbox" and not active_cat and not active_extra),
        nav_link(mk_url(status="favorites"), ICONS["star"], "Избранное", c["favorites"], on_home and active_status == "favorites", "favorite"),
        nav_link(mk_url(status="archived"), ICONS["archive"], "Архив / Прочитано", c["archived"], on_home and active_status == "archived", "archive"),
        nav_link(mk_url(status="vault"), ICONS["lock"], "Сейф (PIN)", c.get("vault", 0), on_home and active_status == "vault", "vault"),
        nav_link(mk_url(status="trash"), ICONS["trash"], "Корзина", c["trash"], on_home and active_status == "trash", "trash"),
    ])

    smart_links = "".join([
        nav_link(mk_url(extra="today"), ICONS["clock"], "Сегодня", dash["today"], on_home and active_extra == "today"),
        nav_link(mk_url(extra="week"), ICONS["clock"], "За 7 дней", dash["week"], on_home and active_extra == "week"),
        nav_link(mk_url(extra="transcribed"), ICONS["spark"], "С текстом / STT", c["transcribed"], on_home and active_extra == "transcribed"),
        nav_link(mk_url(extra="large"), ICONS["file"], "Крупные (>5 МБ)", c["large"], on_home and active_extra == "large"),
        nav_link(mk_url(extra="untagged"), ICONS["tag"], "Без тегов", c["untagged"], on_home and active_extra == "untagged"),
    ])

    col_links = "".join([
        nav_link(mk_url(collection=name), ICONS["folder"], name, cnt, on_home and active_collection == name, "collection", name)
        for name, cnt in collections[:15]
    ])

    cat_links = "".join([
        nav_link(mk_url(cat=k), f"<span>{emoji}</span>", title, cat_map.get(k, 0), on_home and active_cat == k)
        for k, (title, emoji) in CATEGORIES.items()
        if cat_map.get(k, 0) > 0 or active_cat == k
    ])

    tools_links = "".join([
        nav_link("/cloud", ICONS["cloud"], "Облака и синхронизация", None, active_page == "cloud"),
        nav_link("/graph", ICONS["graph"], "Граф связей", None, active_page == "graph"),
        nav_link("/rules", ICONS["rules"], "Правила (Smart Rules)", None, active_page == "rules"),
        nav_link("/rss", ICONS["rss"], "RSS-подписки", None, active_page == "rss"),
        nav_link("/stats", ICONS["stats"], "Статистика и здоровье", None, active_page == "stats"),
    ])

    return (
        "<div id='sidebarBackdrop' class='sidebar-backdrop'></div>"
        "<aside id='sidebar' class='sidebar'>"
        "<div class='sidebar-brand'>"
        "<span class='brand-icon'>📥</span>"
        f"<div><div class='sidebar-title'>Копилка v2.0</div><div class='sidebar-sub'>{_fmt_size(c['total_size'])} в базе</div></div>"
        "</div>"
        f"<div class='nav-group'><div class='nav-head'>Разделы</div>{main_links}</div>"
        + (f"<div class='nav-group'><div class='nav-head'>Коллекции</div>{col_links}</div>" if col_links else "")
        + f"<div class='nav-group'><div class='nav-head'>Умные подборки</div>{smart_links}</div>"
        + (f"<div class='nav-group'><div class='nav-head'>Категории</div>{cat_links}</div>" if cat_links else "")
        + f"<div class='nav-group'><div class='nav-head'>Инструменты</div>{tools_links}</div>"
        "</aside>"
    )


def create_web_app(cfg: Config, db: DB) -> web.Application:
    app = web.Application(client_max_size=0)
    bg_tasks: set[asyncio.Task] = set()

    def _spawn_web_bg(coro) -> None:
        try:
            task = asyncio.create_task(coro)
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)
        except RuntimeError:
            pass

    def _apply_cookies(
        resp: web.StreamResponse,
        auth_needed: bool,
        theme: str | None = None,
        theme_needed: bool = False,
        cors_req: web.Request | None = None,
        req: web.Request | None = None,
    ) -> web.StreamResponse:
        is_https = bool(
            req and (req.secure or (req.headers.get("X-Forwarded-Proto") or "").lower() == "https")
        )
        samesite = "None" if is_https else "Lax"
        if auth_needed:
            resp.set_cookie(
                "kopilka_token",
                effective_web_token(cfg),
                httponly=True,
                samesite=samesite,
                secure=is_https,
                max_age=30 * 86400,
            )
        if theme_needed and theme:
            resp.set_cookie(
                "kopilka_theme",
                theme,
                httponly=False,
                samesite=samesite,
                secure=is_https,
                max_age=365 * 86400,
            )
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
        collection = (request.query.get("collection") or "").strip() or None
        day_from = (request.query.get("day_from") or "").strip() or None
        day_to = (request.query.get("day_to") or "").strip() or None
        semantic = request.query.get("semantic") == "1"
        status = (request.query.get("status") or "active").strip().lower()
        if status not in ("active", "inbox", "favorites", "archived", "vault", "trash"):
            status = "active"
        extra = (request.query.get("extra") or "").strip().lower() or None
        sort = (request.query.get("sort") or "newest").strip().lower()
        if sort not in ("newest", "oldest", "size_desc", "name_asc"):
            sort = "newest"
        view = request.query.get("view") or "table"
        if view not in ("table", "gallery", "kanban", "calendar"):
            view = "table"
        vault_locked = status == "vault" and not _is_vault_unlocked(request, cfg, uid)
        try:
            limit = max(PAGE_SIZE, min(500, int(request.query.get("limit") or PAGE_SIZE)))
        except ValueError:
            limit = PAGE_SIZE

        if vault_locked:
            items = []
            total_count = 0
        elif semantic and q:
            pool = db.list_items(
                uid, category=cat, tag=tag, collection=collection, status=status, extra_filter=extra,
                today_str=today_str, week_ago_str=week_ago_str, limit=300, newest_first=True,
            )
            items = await semantic_search_items(q, pool, cfg, top_k=limit)
            total_count = len(items)
        else:
            total_count = db.count_items(
                uid, category=cat, tag=tag, collection=collection, day_from=day_from, day_to=day_to,
                query=q, status=status, extra_filter=extra, today_str=today_str, week_ago_str=week_ago_str,
            )
            items = db.list_items(
                uid, category=cat, tag=tag, collection=collection, day_from=day_from, day_to=day_to,
                query=q, limit=limit, status=status, sort=sort, extra_filter=extra,
                today_str=today_str, week_ago_str=week_ago_str,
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
        sort_html = "".join(f"<option value='{k}'{' selected' if k == sort else ''}>{lbl}</option>" for k, lbl in sort_opts)

        base_params = {
            k: v
            for k, v in {
                "q": q, "cat": cat, "tag": tag, "collection": collection,
                "day_from": day_from, "day_to": day_to,
                "status": status if status != "active" else None,
                "extra": extra, "sort": sort if sort != "newest" else None,
                "semantic": "1" if semantic else None,
            }.items()
            if v
        }
        export_sig = build_signed_export_token(cfg.bot_token, uid)
        qs_export = urlencode({**{k: v for k, v in base_params.items() if k in ("q", "cat", "tag", "day_from", "day_to")}, "uid": uid, "sig": export_sig})
        qs_table = urlencode({**base_params, "view": "table"})
        qs_gallery = urlencode({**base_params, "view": "gallery"})
        qs_kanban = urlencode({**base_params, "view": "kanban"})
        qs_calendar = urlencode({**base_params, "view": "calendar"})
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
            "vault": "Сейф (под PIN-кодом)",
            "trash": "Корзина",
        }
        heading_text = section_titles.get(status, "Копилка материалов")
        if collection:
            heading_text = f"Коллекция: {collection}"
        elif cat and cat in CATEGORIES:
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

        # Breadcrumbs в стиле Проводника Windows 11
        bc_parts = ["<a href='/'>Копилка</a>"]
        if status != "active":
            bc_parts.append(f"<a href='/?status={status}'>{html.escape(section_titles[status])}</a>")
        if collection:
            bc_parts.append(f"<span class='bc-cur'>{html.escape(collection)}</span>")
        if cat and cat in CATEGORIES:
            bc_parts.append(f"<span class='bc-cur'>{html.escape(CATEGORIES[cat][0])}</span>")
        if tag:
            bc_parts.append(f"<span class='bc-cur'>{html.escape(tag)}</span>")
        if q:
            bc_parts.append(f"<span class='bc-cur'>Поиск: «{html.escape(q)}»</span>")
        breadcrumbs_html = "<nav class='breadcrumbs' aria-label='Путь'>" + " <span>›</span> ".join(bc_parts) + "</nav>"

        trash_banner = (
            "<div class='surface' style='display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap'>"
            "<span>Материалы в корзине хранятся 7 дней, затем удаляются автоматически.</span>"
            "<button type='button' class='btn btn-danger' onclick='emptyTrash()'>"
            f"{ICONS['trash']} Очистить корзину</button></div>"
            if status == "trash" and items
            else ""
        )

        if vault_locked:
            has_pin = db.has_vault_pin(uid)
            pin_action = "unlock" if has_pin else "setup"
            pin_title = "Введите PIN-код для доступа к Сейфу" if has_pin else "Задайте PIN-код для Сейфа (4-12 символов)"
            pin_btn = "Разблокировать Сейф" if has_pin else "Создать PIN-код"
            body_html = (
                "<div class='empty-state' style='max-width:420px;margin:20px auto'>"
                "<div class='empty-ico'>🔒</div>"
                f"<h3>{pin_title}</h3>"
                "<p>Материалы Сейфа скрыты из общего списка, поиска, дайджеста и ИИ-ответов.</p>"
                f"<form id='vaultPinForm' class='filters' style='justify-content:center'>"
                "<input id='vaultPinInput' type='password' minlength='4' maxlength='12' placeholder='PIN-код' required style='width:180px'>"
                f"<button type='submit' class='btn-primary'>{pin_btn}</button></form>"
                "<script>document.getElementById('vaultPinForm').addEventListener('submit',async e=>{"
                "e.preventDefault();const pin=document.getElementById('vaultPinInput').value;"
                f"try{{await kopilkaApi('/api/vault/{pin_action}',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{pin}})}});"
                "location.reload();}catch(err){kopilkaToast('Ошибка: '+err.message);}});</script></div>"
            )
        elif not items:
            body_html = (
                "<div class='empty-state'>"
                "<div class='empty-ico'>📭</div>"
                "<h3>Материалов не найдено</h3>"
                "<p>Сбросьте фильтры, перетащите файлы в окно браузера, нажмите Ctrl+V для скриншота или Ctrl+K для палитры команд.</p>"
                "<div class='actions-row' style='justify-content:center'>"
                "<button type='button' class='btn btn-primary' onclick='openUploadModal()'>+ Добавить материал</button>"
                "<a class='btn' href='/'>Сбросить фильтры</a>"
                "</div></div>"
            )
        elif view == "kanban":
            cols = [
                ("inbox", "📥 Входящие", [i for i in items if not i.get("is_archived") and not i.get("is_favorite")]),
                ("favorites", "⭐ Избранное", [i for i in items if i.get("is_favorite")]),
                ("archived", "✅ Архив / Прочитано", [i for i in items if i.get("is_archived") and not i.get("is_favorite")]),
            ]
            col_blocks: list[str] = []
            for ck, clbl, citems in cols:
                c_cards = []
                for it in citems[:60]:
                    cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
                    raw_t = it.get("name") or it.get("url") or (it.get("text") or "")[:60] or f"#{it['id']}"
                    c_cards.append(
                        f"<div class='card' draggable='true' data-item-row='{it['id']}'>"
                        f"<div class='card-title'><a href='javascript:void(0)' onclick='openQuickLook({it['id']})'>{emoji} {_highlight(raw_t, q)}</a></div>"
                        f"<div class='sub'>#{it['id']} · {html.escape(it['created_at'][:10])} · {html.escape(it.get('tags') or cat_title)}</div></div>"
                    )
                col_blocks.append(
                    f"<div class='kanban-col' data-drop-action='kanban' data-drop-value='{ck}'>"
                    f"<div class='kanban-head'><span>{clbl}</span><span class='nav-cnt'>{len(citems)}</span></div>"
                    f"<div class='kanban-list'>{''.join(c_cards) or '<div class=\"sub\">Перетащите карточку сюда</div>'}</div></div>"
                )
            body_html = f"<div class='kanban-board'>{''.join(col_blocks)}</div>"
        elif view == "calendar":
            by_day: dict[str, list[dict]] = {}
            for it in items:
                by_day.setdefault(it["day"], []).append(it)
            day_blocks: list[str] = []
            for d_key in sorted(by_day.keys(), reverse=True):
                d_cards = []
                for it in by_day[d_key]:
                    cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
                    raw_t = it.get("name") or it.get("url") or (it.get("text") or "")[:70] or f"#{it['id']}"
                    d_cards.append(
                        f"<div class='card' draggable='true' data-item-row='{it['id']}'>"
                        f"<div class='card-title'><a href='javascript:void(0)' onclick='openQuickLook({it['id']})'>{emoji} {_highlight(raw_t, q)}</a></div>"
                        f"<div class='sub'>{html.escape(it['created_at'][11:16])} · #{it['id']} · {html.escape(it.get('tags') or cat_title)}</div></div>"
                    )
                day_blocks.append(
                    f"<div class='cal-day'><div class='cal-date'>📅 {html.escape(d_key)} ({len(by_day[d_key])})</div>"
                    f"<div class='gallery'>{''.join(d_cards)}</div></div>"
                )
            body_html = "".join(day_blocks)
        elif view == "gallery":
            cards: list[str] = []
            for it in items:
                cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
                ext = Path(it.get("name") or it.get("path") or "").suffix.lstrip(".").upper()[:6]
                is_fav = bool(it.get("is_favorite"))
                is_pin = bool(it.get("is_pinned"))
                unread_dot = "<span class='unread-dot' title='Входящее'></span>" if not it.get("is_archived") and not it.get("deleted_at") else ""
                pin_mark = "<span class='pin-badge' title='Закреплено'>📌</span>" if is_pin else ""
                if it["category"] == "images" and it.get("path") and Path(it["path"]).exists():
                    media_html = f"<a href='javascript:void(0)' onclick='openLightbox(\"/file/{it['id']}\")'><img class='thumb' src='/file/{it['id']}' alt='' loading='lazy'></a>"
                elif it.get("og_image"):
                    media_html = f"<a href='javascript:void(0)' onclick='openQuickLook({it['id']})'><img class='thumb' src='{html.escape(it['og_image'], quote=True)}' alt='' loading='lazy' onerror='this.style.display=\"none\"'></a>"
                else:
                    badge_ext = f"<span class='{_ext_badge_class(ext)}'>{html.escape(ext)}</span>" if ext else f"<span class='sub'>{html.escape(cat_title)}</span>"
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
                read_m = f"<span class='read-badge'>~{it['read_minutes']} мин</span>" if it.get("read_minutes") else ""
                dl_btn = ""
                if it.get("path") and Path(it["path"]).exists():
                    fsig = build_signed_file_token(cfg.bot_token, it["id"])
                    fname_js = html.escape(json.dumps(it.get("name") or Path(it["path"]).name), quote=True)
                    dl_btn = f"<button type='button' class='icon-btn' title='Скачать файл' onclick='downloadSmart(\"/file/{it['id']}?dl=1&sig={fsig}\",{fname_js})'>{ICONS['zip']}</button>"
                hover_btns = (
                    dl_btn
                    + f"<button type='button' class='icon-btn' title='Закрепить' onclick='itemAction({it['id']},\"pin\")'>{ICONS['pin']}</button>"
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
                    f"<div class='card' draggable='true' data-item-row='{it['id']}'>"
                    f"<input type='checkbox' class='card-check item-chk' data-id='{it['id']}' aria-label='Выбрать #{it['id']}'>"
                    f"<div class='card-hover-bar'>{hover_btns}</div>"
                    f"{media_html}"
                    f"<div class='card-title'>{pin_mark}{unread_dot}{fav_img}<a href='javascript:void(0)' onclick='openQuickLook({it['id']})'>{_highlight(raw_title, q)}</a>{read_m}</div>"
                    f"<div class='sub'>#{it['id']} · {html.escape(it['created_at'][:16])} · {_fmt_size(it.get('size'))}</div>"
                    f"{tags_sub}</div>"
                )
            density_bar = (
                "<div style='display:flex;justify-content:flex-end;gap:8px;margin-bottom:10px;flex-wrap:wrap'>"
                "<div class='segmented' aria-label='Размер плиток'>"
                "<button type='button' data-density='large' onclick=\"setDensity('large')\">Крупные</button>"
                "<button type='button' class='active' data-density='medium' onclick=\"setDensity('medium')\">Средние</button>"
                "<button type='button' data-density='compact' onclick=\"setDensity('compact')\">Компактные</button>"
                "</div></div>"
            )
            body_html = f"{density_bar}<div id='galleryGrid' class='gallery masonry'>{''.join(cards)}</div>"
        else:
            rows: list[str] = []
            for it in items:
                cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
                is_fav = bool(it.get("is_favorite"))
                is_pin = bool(it.get("is_pinned"))
                pin_prefix = "📌 " if is_pin else ""
                read_m = f" (~{it['read_minutes']} мин)" if it.get("read_minutes") else ""
                if it["kind"] == "link":
                    main_cell = (
                        f"{pin_prefix}<a href='{html.escape(it['url'], quote=True)}' target='_blank' rel='noopener'>"
                        f"<b>{_highlight(it.get('name') or it['url'], q)}</b></a>{read_m}"
                        f"<div class='sub'><a href='javascript:void(0)' onclick='openQuickLook({it['id']})'>Предпросмотр</a> · "
                        f"<a href='/item/{it['id']}'>Карточка</a></div>"
                    )
                elif it["kind"] == "note":
                    snippet = (it.get("text") or "")[:140]
                    main_cell = f"{pin_prefix}<a href='javascript:void(0)' onclick='openQuickLook({it['id']})'>{_highlight(snippet, q)}</a>"
                else:
                    if it.get("path") and Path(it["path"]).exists():
                        fsig = build_signed_file_token(cfg.bot_token, it["id"])
                        fname_js = html.escape(json.dumps(it.get("name") or Path(it["path"]).name), quote=True)
                        dl = f" · <a href='javascript:void(0)' onclick='downloadSmart(\"/file/{it['id']}?dl=1&sig={fsig}\",{fname_js})'>⬇ Скачать</a>"
                    else:
                        dl = ""
                    main_cell = f"{pin_prefix}<a href='javascript:void(0)' onclick='openQuickLook({it['id']})'><b>{_highlight(it.get('name') or 'файл', q)}</b></a>{dl}"

                if it.get("summary"):
                    main_cell += f"<div class='sub'>Кратко: {_highlight(it['summary'][:160], q)}</div>"
                elif it.get("tg_type") in ("voice", "video_note") and it.get("extracted_text"):
                    main_cell += f"<div class='sub'>Расшифровка: {_highlight(it['extracted_text'][:160], q)}</div>"

                meta_parts = [
                    p
                    for p in (
                        it.get("tags"),
                        f"коллекция: {it['collection']}" if it.get("collection") else None,
                        f"из {it['source']}" if it.get("source") else None,
                        f"папка {it['folder']}" if it.get("folder") else None,
                    )
                    if p
                ]
                if status == "trash":
                    act_html = (
                        f"<div class='row-actions'>"
                        f"<button type='button' class='row-act' title='Восстановить' onclick='itemAction({it['id']},\"restore\")'>↩</button>"
                        f"<button type='button' class='row-act' title='Удалить навсегда' onclick='itemAction({it['id']},\"delete\")'>✕</button>"
                        "</div>"
                    )
                else:
                    dl_act = ""
                    if it.get("path") and Path(it["path"]).exists():
                        fsig = build_signed_file_token(cfg.bot_token, it["id"])
                        fname_js = html.escape(json.dumps(it.get("name") or Path(it["path"]).name), quote=True)
                        dl_act = f"<button type='button' class='row-act' title='Скачать файл' onclick='downloadSmart(\"/file/{it['id']}?dl=1&sig={fsig}\",{fname_js})'>⬇</button>"
                    act_html = (
                        f"<div class='row-actions'>"
                        f"{dl_act}"
                        f"<button type='button' class='row-act' title='Закрепить' onclick='itemAction({it['id']},\"pin\")'>📌</button>"
                        f"<button type='button' class='row-act' title='Избранное' onclick='itemAction({it['id']},\"favorite\",this)'>{'★' if is_fav else '☆'}</button>"
                        f"<button type='button' class='row-act' title='Архив' onclick='itemAction({it['id']},\"archive\")'>✓</button>"
                        f"<button type='button' class='row-act' title='В корзину' onclick='itemAction({it['id']},\"trash\")'>🗑</button>"
                        "</div>"
                    )
                rows.append(
                    f"<tr draggable='true' data-item-row='{it['id']}'><td style='width:28px'><input type='checkbox' class='item-chk' data-id='{it['id']}'></td>"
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
                "<th>ID</th><th>Дата</th><th>Категория</th><th>Материал</th><th>Теги / Коллекция</th><th>Размер</th><th>Действия</th>"
                f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
            )

        load_more_html = (
            f"<div class='load-more-wrap'><a class='btn' href='/?{qs_more}'>Показать ещё ({len(items)} из {total_count})</a></div>"
            if len(items) < total_count
            else ""
        )

        sidebar_html = _render_sidebar(
            dash, active_status=status, active_cat=cat, active_collection=collection, active_extra=extra, view=view, sort=sort
        )
        tags_section = f"<div class='tags-bar'>{tag_links}</div>" if tag_links else ""
        cat_json = json.dumps([[k, v[0], v[1]] for k, v in CATEGORIES.items()], ensure_ascii=False)

        modals_html = (
            "<div id='globalDrop' class='global-drop'>Отпустите файлы, чтобы сохранить в Копилку</div>"
            "<div id='lightbox' class='lightbox' onclick='if(event.target===this)closeLightbox()'>"
            "<div class='lightbox-bar'><button type='button' class='btn' onclick='closeLightbox()'>Закрыть (Esc)</button></div>"
            "<button type='button' class='lightbox-nav prev' onclick='stepLightbox(-1)'>‹</button>"
            "<img id='lightboxImg' src='' alt=''>"
            "<button type='button' class='lightbox-nav next' onclick='stepLightbox(1)'>›</button></div>"
            "<div id='cmdModal' class='modal-backdrop' onclick='if(event.target===this)closeCmdPalette()'>"
            "<div class='modal'>"
            "<div class='modal-head'><h2>Палитра команд (Ctrl+K)</h2>"
            f"<button type='button' class='icon-btn' onclick='closeCmdPalette()'>{ICONS['close']}</button></div>"
            "<input id='cmdInput' type='text' style='width:100%' placeholder='Команда, раздел, тема или поиск по базе...'>"
            "<div id='cmdList' class='cmd-list'></div></div></div>"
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
            "<div class='field'><label>Файлы (до 2 ГБ с прогресс-баром и докачкой, Drag & Drop или Ctrl+V)</label><input type='file' name='file' multiple></div>"
            "<div id='uploadProgress' class='upload-progress'><div id='uploadProgressLabel' class='sub' style='margin:0'>Загрузка...</div>"
            "<div class='progress-track'><div id='uploadProgressFill' class='progress-fill'></div></div></div>"
            "<div class='field'><label>Ссылка (URL)</label><input type='url' name='url' placeholder='https://...'></div>"
            "<div class='field'><label>Заметка или описание (поддерживается Markdown и чек-листы)</label>"
            "<div class='md-toolbar'>"
            "<button type='button' onclick=\"mdInsert('upNote','**','**')\"><b>B</b></button>"
            "<button type='button' onclick=\"mdInsert('upNote','*','*')\"><i>I</i></button>"
            "<button type='button' onclick=\"mdInsert('upNote','## ','')\">H2</button>"
            "<button type='button' onclick=\"mdInsert('upNote','`','`')\">Код</button>"
            "<button type='button' onclick=\"mdInsert('upNote','- ','')\">Список</button>"
            "<button type='button' onclick=\"mdInsert('upNote','- [ ] ','')\">Чек-лист</button></div>"
            "<textarea id='upNote' name='text' rows='3' placeholder='Текст заметки...'></textarea></div>"
            "<div class='field'><label>Коллекция / проект</label><input type='text' name='collection' placeholder='Например: Работа'></div>"
            "<div class='field'><label>Теги (необязательно)</label><input type='text' name='tags' placeholder='#работа #важно'></div>"
            "<div class='actions-row'><button type='submit' class='btn-primary'>Сохранить</button>"
            "<button type='button' class='btn' onclick='closeUploadModal()'>Отмена</button></div>"
            "</form></div></div>"
            "<div id='askModal' class='modal-backdrop' onclick='if(event.target===this)closeAskModal()'>"
            "<div class='modal'>"
            "<div class='modal-head'><h2>Спросить Копилку (мини-NotebookLM)</h2>"
            f"<button type='button' class='icon-btn' onclick='closeAskModal()'>{ICONS['close']}</button></div>"
            "<div id='askScopeHint' class='sub' style='margin-bottom:8px'></div>"
            "<form id='askForm'>"
            "<div class='field'><label>Режим анализа</label>"
            "<select id='askMode'><option value='answer'>Ответ на вопрос</option>"
            "<option value='compare'>Сравнить материалы в таблице</option>"
            "<option value='summary'>Сводный конспект</option></select></div>"
            "<div class='field'><label>Вопрос (поддерживается история диалога)</label>"
            "<input id='askInput' type='text' placeholder='Например: какой срок сдачи по договору?' required></div>"
            "<div class='actions-row'><button type='submit' class='btn-primary'>Спросить ИИ</button>"
            "<button type='button' class='btn' onclick='closeAskModal()'>Закрыть</button></div>"
            "</form><div id='askResult' style='margin-top:12px'></div></div></div>"
            "<div id='bulkBar' class='bulk-bar'>"
            "<span>Выбрано: <b id='bulkCount'>0</b></span>"
            "<button type='button' class='btn btn-primary' onclick='openAskModal()'>✨ Спросить ИИ</button>"
            "<button type='button' class='btn' onclick=\"runBulk('bundle')\">🔗 Поделиться подборкой</button>"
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
            "<link rel='manifest' href='/manifest.webmanifest'>"
            "<meta name='theme-color' content='#0067c0'>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body>"
            f"<div class='app-shell'>{sidebar_html}<main class='main-area'>"
            "<header class='topbar'>"
            "<div class='brand'>"
            f"<button type='button' id='menuToggleBtn' class='btn menu-btn' aria-label='Меню'>{ICONS['menu']}</button>"
            f"<h1>{html.escape(heading_text)}<span class='badge-count'>{total_count}</span></h1></div>"
            "<div class='topbar-actions'>"
            f"<button type='button' class='btn btn-primary' onclick='openUploadModal()'>{ICONS['plus']} Добавить</button>"
            f"<button type='button' class='btn' title='Обновить список' onclick='location.reload()'>{ICONS['restore']} Обновить</button>"
            f"<button type='button' class='btn' onclick='openAskModal()'>{ICONS['spark']} ИИ</button>"
            f"<button type='button' class='btn' title='Панель предпросмотра (Split-View)' onclick='toggleSplitView()'>{ICONS['split']}</button>"
            "<div class='segmented' role='tablist' aria-label='Вид списка'>"
            f"<a href='/?{qs_table}' class='{'active' if view == 'table' else ''}'>{ICONS['table']} Таблица</a>"
            f"<a href='/?{qs_gallery}' class='{'active' if view == 'gallery' else ''}'>{ICONS['grid']} Галерея</a>"
            f"<a href='/?{qs_kanban}' class='{'active' if view == 'kanban' else ''}' title='Канбан-доска'>{ICONS['kanban']} Канбан</a>"
            f"<a href='/?{qs_calendar}' class='{'active' if view == 'calendar' else ''}' title='Календарь'>{ICONS['calendar']} Календарь</a>"
            "</div>"
            f"<button type='button' class='btn' title='Скачать все файлы одним ZIP-архивом' onclick='downloadSmart(\"/export.zip?{qs_export}\",\"Kopilka_export.zip\")'>{ICONS['zip']} Скачать всё (ZIP)</button>"
            f"{theme_selector_html(theme)}"
            "</div></header>"
            f"{breadcrumbs_html}"
            "<section class='surface'>"
            "<form id='filterForm' method='get' action='/' class='filters'>"
            f"<input type='hidden' name='view' value='{html.escape(view)}'>"
            f"<input type='hidden' name='status' value='{html.escape(status)}'>"
            + (f"<input type='hidden' name='extra' value='{html.escape(extra)}'>" if extra else "")
            + (f"<input type='hidden' name='collection' value='{html.escape(collection)}'>" if collection else "")
            + f"<div class='search-wrap'>{ICONS['search']}"
            f"<input id='searchInput' type='text' name='q' value='{html.escape(q or '')}' placeholder='Поиск по названию, тексту, PDF, OCR... (J/K навигация)'>"
            "<span class='kbd-hint'>Ctrl+K</span></div>"
            f"<label class='btn' style='padding:6px 9px' title='Семантический поиск по смыслу (Gemini Embeddings)'>"
            f"<input type='checkbox' name='semantic' value='1'{' checked' if semantic else ''} onchange='this.form.submit()' style='margin:0'> По смыслу</label>"
            f"<select name='cat' onchange='this.form.submit()'>{''.join(cat_opts)}</select>"
            f"<select name='sort' onchange='this.form.submit()' title='Сортировка'>{sort_html}</select>"
            f"<input type='text' name='tag' value='{html.escape(tag or '')}' placeholder='#тег' style='width:100px'>"
            f"<input type='date' name='day_from' value='{html.escape(day_from or '')}' title='Дата с'>"
            f"<input type='date' name='day_to' value='{html.escape(day_to or '')}' title='Дата по'>"
            "<button type='submit' class='btn-primary'>Найти</button>"
            "<a class='btn' href='/'>Сброс</a>"
            "</form>"
            f"{tags_section}</section>"
            f"{trash_banner}"
            "<div class='content-grid'>"
            f"<div id='listContainer'>{body_html}{load_more_html}</div>"
            "<aside id='splitPane' class='split-pane'><div class='sub'>Выберите материал в списке (или клавишами J / K), чтобы открыть предпросмотр здесь.</div></aside>"
            "</div>"
            "</main></div>"
            "<footer class='status-bar'>"
            f"<span>Всего: <b>{dash['counts']['active']}</b> · Объём: <b>{_fmt_size(dash['counts']['total_size'])}</b> · Лимит файла: <b>{cfg.max_upload_mb} МБ</b></span>"
            "<div class='st-right'>"
            "<span>Акцент:</span>"
            "<button type='button' class='accent-dot' style='background:#0067c0' title='Синий Windows' onclick=\"setAccent('blue')\"></button>"
            "<button type='button' class='accent-dot' style='background:#0f766e' title='Изумруд' onclick=\"setAccent('emerald')\"></button>"
            "<button type='button' class='accent-dot' style='background:#475569' title='Графит' onclick=\"setAccent('slate')\"></button>"
            "<button type='button' class='accent-dot' style='background:#6d28d9' title='Фиолетовый' onclick=\"setAccent('violet')\"></button>"
            "<button type='button' class='accent-dot' style='background:#b45309' title='Янтарь' onclick=\"setAccent('amber')\"></button>"
            "<select aria-label='Масштаб шрифта' onchange='setScale(this.value)' style='padding:2px 5px;font-size:11.5px'>"
            "<option value='normal'>100%</option><option value='compact'>90%</option><option value='large'>115%</option></select>"
            "</div></footer>"
            "<nav class='bottom-tabs' aria-label='Мобильная навигация'>"
            f"<a href='/' class='{'active' if status == 'active' else ''}'>{ICONS['all']}<span>Все</span></a>"
            f"<a href='/?status=inbox' class='{'active' if status == 'inbox' else ''}'>{ICONS['inbox']}<span>Inbox</span></a>"
            f"<button type='button' onclick='openUploadModal()'>{ICONS['plus']}<span>Добавить</span></button>"
            f"<button type='button' onclick='openCmdPalette()'>{ICONS['search']}<span>Поиск</span></button>"
            f"<a href='/cloud'>{ICONS['cloud']}<span>Облака</span></a>"
            "</nav>"
            f"{modals_html}"
            f"<script>window.KOPILKA_STATE={{categories:{cat_json},token:{json.dumps(effective_web_token(cfg))}}};</script>"
            f"{THEME_BIND_SCRIPT}{APP_CLIENT_JS}</body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie, req=request)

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
        is_pin = bool(it.get("is_pinned"))
        is_trash = bool(it.get("deleted_at"))

        actions = [f"<a class='btn' href='/'>{ICONS['back']} Назад</a>"]
        if it.get("url"):
            actions.append(f"<a class='btn btn-primary' href='{html.escape(it['url'], quote=True)}' target='_blank' rel='noopener'>🔗 Открыть оригинал</a>")
        if exists:
            fsig = build_signed_file_token(cfg.bot_token, it["id"])
            fname_js = html.escape(json.dumps(it.get("name") or p.name), quote=True)
            actions.append(f"<a class='btn' href='/file/{it['id']}?sig={fsig}'>Открыть файл</a>")
            actions.append(f"<button type='button' class='btn btn-primary' onclick='downloadSmart(\"/file/{it['id']}?dl=1&sig={fsig}\",{fname_js})'>{ICONS['zip']} Скачать ({_fmt_size(it.get('size'))})</button>")
        actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"pin\")'>{'📌 Открепить' if is_pin else '📌 Закрепить'}</button>")
        actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"favorite\",this)'>{'★ В избранном' if is_fav else '☆ В избранное'}</button>")
        actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"archive\")'>{'Вернуть в Inbox' if is_arch else '✓ В архив'}</button>")
        actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"vault\")'>{ICONS['lock']} {'Убрать из Сейфа' if it.get('is_vault') else 'В Сейф'}</button>")
        actions.append(f"<button type='button' class='btn' onclick='shareItem({it['id']})'>{ICONS['share']} Поделиться</button>")
        actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"autotag\")'>{ICONS['spark']} ИИ-теги</button>")
        if is_trash:
            actions.append(f"<button type='button' class='btn' onclick='itemAction({it['id']},\"restore\")'>{ICONS['restore']} Восстановить</button>")
            actions.append(f"<button type='button' class='btn btn-danger' onclick='itemAction({it['id']},\"delete\")'>{ICONS['trash']} Удалить навсегда</button>")
        else:
            actions.append(f"<button type='button' class='btn btn-danger' onclick='itemAction({it['id']},\"trash\")'>{ICONS['trash']} В корзину</button>")

        preview = ""
        if exists:
            if it["category"] == "images":
                preview = f"<div class='surface'><img class='preview-img' src='/file/{it['id']}' alt='' onclick='openLightbox(\"/file/{it['id']}\")' style='cursor:zoom-in'></div>"
            elif ext == ".pdf":
                preview = f"<div class='surface'><iframe class='pdf-frame' src='/file/{it['id']}'></iframe></div>"
            elif ext in (".mp3", ".ogg", ".oga", ".wav", ".m4a", ".flac", ".opus") or it.get("tg_type") == "voice":
                preview = f"<div class='surface'><h3 class='sec-title' style='margin-top:0'>Аудиоплеер</h3><audio class='media-player' controls src='/file/{it['id']}'></audio></div>"
            elif ext in (".mp4", ".webm", ".mov", ".mkv") or it.get("tg_type") == "video_note":
                preview = f"<div class='surface'><h3 class='sec-title' style='margin-top:0'>Видеоплеер</h3><video class='media-player' controls src='/file/{it['id']}'></video></div>"

        text_content = it.get("extracted_text") or it.get("text") or ""
        sum_block = f"<div class='callout'><b>Краткая выжимка:</b> {html.escape(it['summary'])}</div>" if it.get("summary") else ""
        note_block = f"<div class='callout'><b>Личная заметка:</b> {html.escape(it['note'])}</div>" if it.get("note") else ""

        highlights = db.list_highlights(uid, item_id)
        hl_items = "".join(
            f"<div class='hl-item hl-{html.escape(hl['color'])}'>"
            f"<div>«{html.escape(hl['quote'])}»</div>"
            + (f"<div class='sub'>{html.escape(hl['comment'])}</div>" if hl.get("comment") else "")
            + f"<div class='sub'>{html.escape(hl['created_at'][:16])} · "
            f"<a href='javascript:void(0)' onclick='deleteHighlight({hl['id']})'>Удалить</a></div></div>"
            for hl in highlights
        )
        hl_section = (
            "<div class='surface'>"
            "<div style='display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px'>"
            f"<h3 class='sec-title' style='margin:0'>Хайлайты / цитаты ({len(highlights)})</h3>"
            "<div class='actions-row'>"
            f"<button type='button' class='btn' onclick='saveSelectionHighlight({it['id']},\"yellow\")'>+ Жёлтая цитата</button>"
            f"<button type='button' class='btn' onclick='saveSelectionHighlight({it['id']},\"blue\")'>+ Идея</button>"
            f"<button type='button' class='btn' onclick='saveSelectionHighlight({it['id']},\"pink\")'>+ Вопрос</button>"
            "</div></div>"
            f"{hl_items or '<div class=\"sub\">Выделите фрагмент текста ниже и нажмите кнопку, чтобы сохранить цитату.</div>'}</div>"
        )

        meta_rows = [
            ("ID", str(it["id"])),
            ("Категория", f"{emoji} {cat_title}"),
            ("Коллекция", it.get("collection") or "-"),
            ("Статус", "Корзина" if is_trash else ("Архив" if is_arch else "Входящие")),
            ("Избранное / Закреп", f"{'Да' if is_fav else 'Нет'} / {'Да' if is_pin else 'Нет'}"),
            ("Дата", it["created_at"]),
            ("Теги", it.get("tags") or "-"),
            ("Источник", it.get("source") or "-"),
            ("Папка", it.get("folder") or "-"),
        ]
        meta_table = (
            "<div class='table-card' style='margin-bottom:14px'><table class='strict'><tbody>"
            + "".join(f"<tr><th style='width:170px'>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in meta_rows)
            + "</tbody></table></div>"
        )

        content_block = ""
        if text_content:
            content_block = (
                "<div class='surface'>"
                "<div style='display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap'>"
                "<h3 class='sec-title' style='margin:0'>Содержимое / извлечённый текст</h3>"
                "<div class='actions-row'>"
                f"<button type='button' class='btn' onclick='speakText(\"rawText\")'>{ICONS['audio']} Прослушать</button>"
                "<button type='button' class='btn' onclick='toggleReaderMode()'>Режим чтения</button>"
                f"<button type='button' class='btn' onclick='copyText(document.getElementById(\"rawText\").textContent,\"Текст скопирован\")'>{ICONS['copy']} Копировать</button>"
                "</div></div>"
                f"<pre id='rawText' class='content'>{html.escape(text_content)}</pre></div>"
            )

        related = _find_related_items(db, uid, it, limit=5) if not it.get("is_vault") else []
        related_block = ""
        if related:
            rel_links = "".join(
                f"<a class='tag-pill' href='/item/{r['id']}'>{CATEGORIES.get(r['category'], ('', '📦'))[1]} #{r['id']} {html.escape((r.get('name') or r.get('url') or 'запись')[:55])}</a>"
                for r in related
            )
            related_block = f"<div class='surface'><h3 class='sec-title' style='margin-top:0'>Похожие и связанные материалы</h3><div class='tags-bar'>{rel_links}</div></div>"

        tok_json = json.dumps(effective_web_token(cfg))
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
            f"<div class='surface'><div class='actions-row'>{''.join(actions)}</div>{sum_block}{note_block}</div>"
            f"{meta_table}{preview}{hl_section}{content_block}{related_block}"
            "<div id='lightbox' class='lightbox' onclick='if(event.target===this)closeLightbox()'>"
            "<div class='lightbox-bar'><button type='button' class='btn' onclick='closeLightbox()'>Закрыть</button></div>"
            "<img id='lightboxImg' src='' alt=''></div>"
            f"</div><script>window.KOPILKA_STATE={{token:{tok_json}}};</script>{THEME_BIND_SCRIPT}{APP_CLIENT_JS}</body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie, req=request)

    async def share_page(request: web.Request) -> web.Response:
        """Публичная страница расшаренного материала (не требует WEB_TOKEN)."""
        token = request.match_info["token"]
        sh = db.get_share(token)
        if not sh:
            raise web.HTTPNotFound(text="Ссылка не найдена или удалена")
        if sh.get("expires_at"):
            now_iso = datetime.now(cfg.tz).strftime("%Y-%m-%d %H:%M:%S")
            if now_iso > sh["expires_at"]:
                raise web.HTTPGone(text="Срок действия ссылки истёк")
        it = db.get_item(sh["user_id"], sh["item_id"])
        if not it:
            raise web.HTTPNotFound(text="Материал удалён")

        cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
        title = it.get("name") or it.get("url") or f"Материал #{it['id']}"
        body = it.get("extracted_text") or it.get("text") or ""
        link_btn = (
            f"<a class='btn btn-primary' href='{html.escape(it['url'], quote=True)}' target='_blank' rel='noopener'>Открыть оригинал</a>"
            if it.get("url")
            else ""
        )
        page = (
            "<!doctype html><html lang='ru' data-theme='win11'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)} - Копилка</title><style>{CSS}</style></head><body><div class='wrap'>"
            "<header class='topbar'>"
            f"<div class='brand'><span class='brand-icon'>{emoji}</span><h1>{html.escape(title)}</h1></div>"
            f"<div class='topbar-actions'>{link_btn}</div></header>"
            f"<div class='surface'><div class='sub'>Категория: {html.escape(cat_title)} · {html.escape(it['created_at'][:16])}</div>"
            + (f"<div class='callout'><b>Кратко:</b> {html.escape(it['summary'])}</div>" if it.get("summary") else "")
            + (f"<pre class='content'>{html.escape(body)}</pre>" if body else "")
            + "</div></div></body></html>"
        )
        return web.Response(text=page, content_type="text/html")

    async def rules_page(request: web.Request) -> web.Response:
        theme, set_theme_cookie = _resolve_theme(request)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        dash = db.get_dashboard_stats(uid, today_str=today_str, week_ago_str=week_ago_str)
        rules = db.list_rules(uid)
        sidebar_html = _render_sidebar(dash, active_page="rules")

        cat_opts = ["<option value=''>Не менять категорию</option>"] + [
            f"<option value='{k}'>{emoji} {html.escape(title)}</option>" for k, (title, emoji) in CATEGORIES.items()
        ]
        rows = "".join(
            f"<tr><td>{r['id']}</td><td><b>{html.escape(r['name'])}</b></td>"
            f"<td>{html.escape(r['match_field'])}: <code>{html.escape(r['match_pattern'])}</code></td>"
            f"<td>{html.escape(r.get('set_category') or '-')}</td>"
            f"<td>{html.escape(r.get('add_tags') or '-')}</td>"
            f"<td>{html.escape(r.get('set_collection') or '-')}</td>"
            f"<td>{'Да' if r.get('set_favorite') else 'Нет'}</td>"
            f"<td><button type='button' class='row-act' onclick='delRule({r['id']})'>Удалить</button></td></tr>"
            for r in rules
        )
        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Smart Rules - Копилка</title>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body>"
            f"<div class='app-shell'>{sidebar_html}<main class='main-area'>"
            "<header class='topbar'>"
            f"<div class='brand'><button type='button' id='menuToggleBtn' class='btn menu-btn'>{ICONS['menu']}</button>"
            "<h1>Правила автосортировки (Smart Rules)</h1></div>"
            f"<div class='topbar-actions'><a class='btn' href='/'>{ICONS['back']} К материалам</a>{theme_selector_html(theme)}</div></header>"
            "<section class='surface'><h3 class='sec-title' style='margin-top:0'>Новое правило</h3>"
            "<form id='ruleForm' class='filters'>"
            "<input name='name' type='text' placeholder='Название правила' required>"
            "<select name='match_field'><option value='any'>Любое поле</option><option value='url'>URL</option>"
            "<option value='name'>Имя файла/заголовок</option><option value='text'>Текст</option><option value='source'>Источник</option></select>"
            "<input name='match_pattern' type='text' placeholder='Содержит текст (напр. habr.com)' required>"
            f"<select name='set_category'>{''.join(cat_opts)}</select>"
            "<input name='add_tags' type='text' placeholder='Добавить #теги'>"
            "<input name='set_collection' type='text' placeholder='Коллекция'>"
            "<label class='btn'><input type='checkbox' name='set_favorite' value='1'> ⭐ В избранное</label>"
            "<button type='submit' class='btn-primary'>Добавить правило</button></form></section>"
            "<div class='table-card'><table class='strict'><thead><tr>"
            "<th>ID</th><th>Название</th><th>Условие</th><th>Категория</th><th>Теги</th><th>Коллекция</th><th>Избранное</th><th>Действие</th>"
            f"</tr></thead><tbody>{rows or '<tr><td colspan=8>Правил пока нет.</td></tr>'}</tbody></table></div>"
            "</main></div>"
            f"<script>window.KOPILKA_STATE={{token:{json.dumps(effective_web_token(cfg))}}};</script>"
            f"{THEME_BIND_SCRIPT}{APP_CLIENT_JS}"
            "<script>"
            "document.getElementById('ruleForm').addEventListener('submit',async e=>{"
            "e.preventDefault();const fd=new FormData(e.target);"
            "await kopilkaApi('/api/rules',{method:'POST',headers:{'Content-Type':'application/json'},"
            "body:JSON.stringify({name:fd.get('name'),match_field:fd.get('match_field'),match_pattern:fd.get('match_pattern'),"
            "set_category:fd.get('set_category'),add_tags:fd.get('add_tags'),set_collection:fd.get('set_collection'),set_favorite:!!fd.get('set_favorite')})});"
            "location.reload();});"
            "async function delRule(id){await kopilkaApi('/api/rules/'+id,{method:'DELETE'});location.reload();}"
            "</script></body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie, req=request)

    async def rss_page(request: web.Request) -> web.Response:
        theme, set_theme_cookie = _resolve_theme(request)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        dash = db.get_dashboard_stats(uid, today_str=today_str, week_ago_str=week_ago_str)
        feeds = db.list_rss(uid)
        sidebar_html = _render_sidebar(dash, active_page="rss")

        rows = "".join(
            f"<tr><td>{f['id']}</td><td><b>{html.escape(f.get('title') or f['url'])}</b></td>"
            f"<td><a href='{html.escape(f['url'], quote=True)}' target='_blank'>{html.escape(f['url'])}</a></td>"
            f"<td>{html.escape(f.get('last_checked') or '-')}</td>"
            f"<td><button type='button' class='row-act' onclick='delRss({f['id']})'>Удалить</button></td></tr>"
            for f in feeds
        )
        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>RSS-подписки - Копилка</title>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body>"
            f"<div class='app-shell'>{sidebar_html}<main class='main-area'>"
            "<header class='topbar'>"
            f"<div class='brand'><button type='button' id='menuToggleBtn' class='btn menu-btn'>{ICONS['menu']}</button>"
            "<h1>RSS-подписки и авто-сбор</h1></div>"
            "<div class='topbar-actions'>"
            "<button type='button' class='btn btn-primary' onclick='checkRss()'>Проверить ленты сейчас</button>"
            f"<a class='btn' href='/'>{ICONS['back']} К материалам</a>{theme_selector_html(theme)}</div></header>"
            "<section class='surface'><form id='rssForm' class='filters'>"
            "<input name='url' type='url' style='flex:1' placeholder='https://habr.com/ru/rss/articles/' required>"
            "<input name='title' type='text' placeholder='Название (необязательно)'>"
            "<button type='submit' class='btn-primary'>Подписаться</button></form></section>"
            "<div class='table-card'><table class='strict'><thead><tr>"
            "<th>ID</th><th>Название</th><th>Адрес ленты</th><th>Последняя проверка</th><th>Действие</th>"
            f"</tr></thead><tbody>{rows or '<tr><td colspan=5>Подписок пока нет.</td></tr>'}</tbody></table></div>"
            "</main></div>"
            f"<script>window.KOPILKA_STATE={{token:{json.dumps(effective_web_token(cfg))}}};</script>"
            f"{THEME_BIND_SCRIPT}{APP_CLIENT_JS}"
            "<script>"
            "document.getElementById('rssForm').addEventListener('submit',async e=>{"
            "e.preventDefault();const fd=new FormData(e.target);"
            "await kopilkaApi('/api/rss',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:fd.get('url'),title:fd.get('title')})});"
            "location.reload();});"
            "async function delRss(id){await kopilkaApi('/api/rss/'+id,{method:'DELETE'});location.reload();}"
            "async function checkRss(){const r=await kopilkaApi('/api/rss/check',{method:'POST'});kopilkaToast('Новых материалов: '+r.added);setTimeout(()=>location.reload(),600);}"
            "</script></body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie, req=request)

    async def stats_page(request: web.Request) -> web.Response:
        theme, set_theme_cookie = _resolve_theme(request)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        dash = db.get_dashboard_stats(uid, today_str=today_str, week_ago_str=week_ago_str)
        health = db.health_audit(uid, cfg.storage_dir)
        c = dash["counts"]

        sidebar_html = _render_sidebar(dash, active_page="stats")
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

        health_html = (
            "<div class='surface'>"
            "<h3 class='sec-title' style='margin-top:0'>Здоровье базы и экспорт реестра</h3>"
            "<div class='actions-row' style='margin-bottom:10px'>"
            "<a class='btn btn-primary' href='/export.csv'>Скачать каталог (CSV / Excel)</a>"
            "<a class='btn' href='/export.md'>Скачать реестр (Markdown)</a>"
            + (
                f"<button type='button' class='btn btn-danger' onclick='cleanOrphans()'>Удалить осиротевшие файлы ({len(health['orphan_files'])})</button>"
                if health["orphan_files"]
                else ""
            )
            + "</div>"
            "<div class='table-card'><table class='strict'><thead><tr><th>Проверка</th><th>Результат</th></tr></thead><tbody>"
            f"<tr><td>Похожие дубликаты (имя + размер)</td><td>{len(health['duplicates'])}</td></tr>"
            f"<tr><td>Записи с отсутствующим файлом на диске</td><td>{len(health['missing_files'])}</td></tr>"
            f"<tr><td>Осиротевшие файлы на диске (не в БД)</td><td>{len(health['orphan_files'])}</td></tr>"
            "</tbody></table></div></div>"
        )

        tag_pills = "".join(
            f"<a class='tag-pill' href='/?{urlencode({'tag': t})}'>{html.escape(t)} ({cnt})</a>"
            for t, cnt in dash["top_tags"]
        )
        tags_card = f"<div class='surface'><h3 class='sec-title' style='margin-top:0'>Популярные теги</h3><div class='tags-bar'>{tag_pills or '<span class=\"sub\">Тегов пока нет</span>'}</div></div>"

        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Статистика и здоровье Копилки</title>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body>"
            f"<div class='app-shell'>{sidebar_html}<main class='main-area'>"
            "<header class='topbar'>"
            f"<div class='brand'><button type='button' id='menuToggleBtn' class='btn menu-btn'>{ICONS['menu']}</button>"
            "<h1>Статистика и здоровье базы</h1></div>"
            f"<div class='topbar-actions'><a class='btn' href='/'>{ICONS['back']} К материалам</a>{theme_selector_html(theme)}</div>"
            "</header>"
            f"{kpis}{chart_html}{cat_table}{health_html}{tags_card}"
            "</main></div>"
            f"<script>window.KOPILKA_STATE={{token:{json.dumps(effective_web_token(cfg))}}};</script>"
            f"{THEME_BIND_SCRIPT}{APP_CLIENT_JS}"
            "<script>async function cleanOrphans(){if(!(await kopilkaConfirm('Удалить осиротевшие файлы с диска?')))return;"
            "const r=await kopilkaApi('/api/health/clean-orphans',{method:'POST'});"
            "kopilkaToast('Удалено файлов: '+r.removed);setTimeout(()=>location.reload(),500);}</script>"
            "</body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie, req=request)

    async def export_csv(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        items = db.list_items(uid, newest_first=True)
        buf = io.StringIO()
        buf.write("\ufeff")
        w = csv.writer(buf, delimiter=";")
        w.writerow(["ID", "Дата", "Тип", "Категория", "Коллекция", "Название", "URL", "Теги", "Источник", "Размер (байт)", "Избранное", "Архив"])
        for it in items:
            w.writerow([
                it["id"], it["created_at"], it["kind"], it["category"], it.get("collection") or "",
                it.get("name") or "", it.get("url") or "", it.get("tags") or "", it.get("source") or "",
                it.get("size") or 0, it.get("is_favorite") or 0, it.get("is_archived") or 0,
            ])
        return web.Response(
            body=buf.getvalue().encode("utf-8"),
            content_type="text/csv",
            charset="utf-8",
            headers={"Content-Disposition": 'attachment; filename="Kopilka_catalog.csv"'},
        )

    async def export_md(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        items = db.list_items(uid, newest_first=True)
        lines = [f"# Каталог Копилки ({len(items)} материалов)\n"]
        for it in items:
            cat_title = CATEGORIES.get(it["category"], ("Прочее", ""))[0]
            title = (it.get("name") or it.get("url") or (it.get("text") or "")[:60] or f"#{it['id']}").replace("\u2014", "-")
            extra = " | ".join(filter(None, [it.get("tags"), it.get("collection"), it.get("url")]))
            lines.append(f"- **#{it['id']}** [{cat_title}] ({it['created_at'][:10]}) {title}" + (f" - {extra}" if extra else ""))
        return web.Response(
            body=("\n".join(lines) + "\n").encode("utf-8"),
            content_type="text/markdown",
            charset="utf-8",
            headers={"Content-Disposition": 'attachment; filename="Kopilka_catalog.md"'},
        )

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
            ascii_name = re.sub(r"[^\x20-\x7E]+", "_", fname) or "file"
            headers["Content-Disposition"] = f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(fname)}'
        resp = web.FileResponse(fpath, headers=headers)
        resp.content_type = ctype
        return _apply_cookies(resp, set_cookie, req=request)

    async def export_zip(request: web.Request) -> web.StreamResponse:
        ok, tg_uid, _ = _check_auth(request, cfg)
        sig = request.query.get("sig")
        q_uid = request.query.get("uid", "")
        sig_uid = int(q_uid) if q_uid.isdigit() else None
        sig_ok = bool(sig_uid is not None and verify_signed_export_token(cfg.bot_token, sig_uid, sig))
        if not (ok or sig_ok):
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = sig_uid if (sig_ok and sig_uid is not None) else _resolve_uid(request, cfg, tg_uid)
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
            parts = await asyncio.to_thread(build_zips, files, texts, tmp_dir, "Kopilka_export", 10**12)
            zip_path = parts[0]
            fsize = zip_path.stat().st_size
            resp = web.StreamResponse(
                status=200,
                headers={
                    "Content-Type": "application/zip",
                    "Content-Length": str(fsize),
                    "Content-Disposition": "attachment; filename=\"Kopilka_export.zip\"; filename*=UTF-8''Kopilka_export.zip",
                },
            )
            await resp.prepare(request)
            with open(zip_path, "rb") as fp:
                while True:
                    chunk = await asyncio.to_thread(fp.read, 1024 * 1024)
                    if not chunk:
                        break
                    await resp.write(chunk)
            await resp.write_eof()
            return resp
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    # --- JSON API ---
    async def api_items(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        try:
            limit = max(1, min(200, int(request.query.get("limit") or 100)))
        except ValueError:
            limit = 100
        try:
            offset = max(0, int(request.query.get("offset") or 0))
        except ValueError:
            offset = 0
        status = (request.query.get("status") or "active").strip().lower()
        q = (request.query.get("q") or "").strip() or None
        if request.query.get("semantic") == "1" and q:
            pool = db.list_items(uid, status=status, limit=300, newest_first=True)
            items = await semantic_search_items(q, pool, cfg, top_k=limit)
            return web.json_response({"count": len(items), "total": len(items), "has_more": False, "items": items}, headers=_cors_headers(request))
        items = db.list_items(
            uid,
            category=(request.query.get("cat") or "").strip() or None,
            tag=(request.query.get("tag") or "").strip() or None,
            collection=(request.query.get("collection") or "").strip() or None,
            query=q,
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
            collection=(request.query.get("collection") or "").strip() or None,
            query=q,
            status=status,
            extra_filter=(request.query.get("extra") or "").strip().lower() or None,
            today_str=today_str,
            week_ago_str=week_ago_str,
        )
        return web.json_response({"count": len(items), "total": total, "has_more": offset + len(items) < total, "items": items}, headers=_cors_headers(request))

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
        it["highlights"] = db.list_highlights(uid, it["id"])
        return web.json_response(it, headers=_cors_headers(request))

    async def api_item_update(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        item_id = int(request.match_info["id"])
        if not db.get_item(uid, item_id):
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        data = await request.json()
        updates: dict[str, Any] = {}
        if "name" in data and data["name"] is not None:
            updates["name"] = str(data["name"]).strip()[:260]
        if "tags" in data:
            updates["tags"] = normalize_tags(str(data["tags"] or ""))
        if "collection" in data:
            updates["collection"] = str(data["collection"] or "").strip()[:80] or None
        if "note" in data:
            updates["note"] = str(data["note"] or "").strip() or None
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
            return web.json_response({"ok": True, "is_favorite": db.toggle_favorite(uid, item_id)}, headers=_cors_headers(request))
        if act == "pin":
            return web.json_response({"ok": True, "is_pinned": db.toggle_pin(uid, item_id)}, headers=_cors_headers(request))
        if act == "archive":
            return web.json_response({"ok": True, "is_archived": db.toggle_archive(uid, item_id)}, headers=_cors_headers(request))
        if act == "vault":
            return web.json_response({"ok": True, "is_vault": db.toggle_vault(uid, item_id)}, headers=_cors_headers(request))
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

    async def api_highlight_add(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        item_id = int(request.match_info["id"])
        if not db.get_item(uid, item_id):
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        body = await request.json()
        quote = (body.get("quote") or "").strip()
        if not quote:
            return web.json_response({"error": "Пустая цитата"}, status=400, headers=_cors_headers(request))
        now, _, _ = _now_dates(cfg)
        hl_id = db.add_highlight(uid, item_id, quote, now.strftime("%Y-%m-%d %H:%M:%S"), body.get("color") or "yellow", body.get("comment"))
        return web.json_response({"ok": True, "id": hl_id}, headers=_cors_headers(request))

    async def api_highlight_del(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        db.delete_highlight(uid, int(request.match_info["id"]))
        return web.json_response({"ok": True}, headers=_cors_headers(request))

    async def api_item_share(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        item_id = int(request.match_info["id"])
        if not db.get_item(uid, item_id):
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        body = await request.json()
        hours = int(body.get("hours") or 168)
        now, _, _ = _now_dates(cfg)
        exp = (now + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S") if hours > 0 else None
        tok = secrets.token_urlsafe(12)
        db.create_share(tok, uid, item_id, now.strftime("%Y-%m-%d %H:%M:%S"), exp)
        return web.json_response({"ok": True, "token": tok, "url": f"/share/{tok}", "expires_at": exp}, headers=_cors_headers(request))

    async def api_rules_add(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        b = await request.json()
        rid = db.add_rule(
            uid,
            b.get("name") or "Правило",
            b.get("match_field") or "any",
            b.get("match_pattern") or "",
            set_category=b.get("set_category") or None,
            add_tags=b.get("add_tags") or None,
            set_collection=b.get("set_collection") or None,
            set_favorite=bool(b.get("set_favorite")),
        )
        return web.json_response({"ok": True, "id": rid}, headers=_cors_headers(request))

    async def api_rules_del(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        db.delete_rule(uid, int(request.match_info["id"]))
        return web.json_response({"ok": True}, headers=_cors_headers(request))

    async def api_rss_add(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        b = await request.json()
        fid = db.add_rss(uid, b.get("url") or "", b.get("title"))
        return web.json_response({"ok": True, "id": fid}, headers=_cors_headers(request))

    async def api_rss_del(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        db.delete_rss(uid, int(request.match_info["id"]))
        return web.json_response({"ok": True}, headers=_cors_headers(request))

    async def api_rss_check(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        now, today_str, _ = _now_dates(cfg)
        added = 0
        for feed in db.list_rss(uid, enabled_only=True):
            added += await check_single_feed(feed, db, now.strftime("%Y-%m-%d %H:%M:%S"), today_str)
        return web.json_response({"ok": True, "added": added}, headers=_cors_headers(request))

    async def api_clean_orphans(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        audit = db.health_audit(uid, cfg.storage_dir)
        removed = 0
        for fp in audit["orphan_files"]:
            try:
                Path(fp).unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
        return web.json_response({"ok": True, "removed": removed}, headers=_cors_headers(request))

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
        max_bytes = cfg.max_upload_mb * MB

        streamed_files: list[tuple[str, str | None, Path, int]] = []
        url_val = ""
        text_val = ""
        tags_val = ""
        title_val = ""
        col_val = ""

        ctype = (request.content_type or "").lower()
        if "application/json" in ctype:
            data = await request.json()
            url_val = (data.get("url") or "").strip()
            text_val = (data.get("text") or "").strip()
            tags_val = (data.get("tags") or "").strip()
            title_val = (data.get("title") or data.get("name") or "").strip()
            col_val = (data.get("collection") or "").strip()
        else:
            reader = await request.multipart()
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name == "file" and part.filename:
                    clean_name = safe_name(part.filename)
                    fmime = part.headers.get("Content-Type")
                    cat = categorize(clean_name, fmime)
                    dest_dir = cfg.storage_dir / str(uid) / today_str / cat
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    dest = dest_dir / clean_name
                    i = 1
                    while dest.exists():
                        dest = dest_dir / f"{Path(clean_name).stem}_{i}{Path(clean_name).suffix}"
                        i += 1
                    written = 0
                    try:
                        with open(dest, "wb") as fp:
                            while True:
                                chunk = await part.read_chunk(1024 * 1024)
                                if not chunk:
                                    break
                                written += len(chunk)
                                if written > max_bytes:
                                    raise ValueError(f"Превышен лимит файла ({cfg.max_upload_mb} МБ)")
                                await asyncio.to_thread(fp.write, chunk)
                    except ValueError as ve:
                        dest.unlink(missing_ok=True)
                        return web.json_response({"error": str(ve)}, status=413, headers=_cors_headers(request))
                    streamed_files.append((clean_name, fmime, dest, written))
                elif part.name == "url":
                    url_val = (await part.text()).strip()
                elif part.name == "text":
                    text_val = (await part.text()).strip()
                elif part.name == "tags":
                    tags_val = (await part.text()).strip()
                elif part.name == "collection":
                    col_val = (await part.text()).strip()
                elif part.name in ("title", "name"):
                    title_val = (await part.text()).strip()

        merged_tags = normalize_tags(" ".join(filter(None, [tags_val, " ".join(extract_tags(text_val))])))

        if streamed_files:
            created_ids: list[int] = []
            for clean_name, fmime, dest, fsize in streamed_files:
                cat = categorize(clean_name, fmime)
                extracted = await asyncio.to_thread(extract_file_text, dest) if fsize <= 80 * MB else None
                if not extracted and cfg.gemini_api_key and fsize <= 18 * MB:
                    if dest.suffix.lower() in IMAGE_OCR_EXTENSIONS:
                        extracted = await ocr_with_gemini(dest, fmime, cfg)
                    elif cat == "audio":
                        extracted = await transcribe_media(dest, fmime, cfg)
                summary = await summarize_item_text(extracted, cfg) if extracted else None
                emb = await compute_embedding(" ".join(filter(None, [clean_name, extracted or "", text_val])), cfg)
                fields = db.apply_rules_to_fields(
                    uid,
                    {
                        "user_id": uid,
                        "kind": "file",
                        "category": cat,
                        "name": clean_name,
                        "path": str(dest),
                        "text": text_val or None,
                        "size": fsize,
                        "tags": merged_tags,
                        "collection": col_val or None,
                        "source": "Веб-витрина",
                        "extracted_text": extracted,
                        "summary": summary,
                        "read_minutes": estimate_read_minutes(extracted),
                        "embedding": json.dumps(emb) if emb else None,
                        "created_at": created_at,
                        "day": today_str,
                    },
                )
                iid = db.add_item(**fields)
                created_ids.append(iid)
                if (new_it := db.get_item(uid, iid)):
                    _spawn_web_bg(sync_item_to_clouds(uid, new_it, db, cfg))
            return web.json_response({"ok": True, "id": created_ids[0], "ids": created_ids, "kind": "file"}, headers=_cors_headers(request))

        if url_val:
            dup = db.find_by_url(uid, url_val)
            if dup:
                return web.json_response({"ok": True, "id": dup["id"], "duplicate": True}, headers=_cors_headers(request))
            snap: dict[str, Any] = {}
            if cfg.fetch_page_meta:
                snap = await fetch_page_snapshot(url_val, cfg.storage_dir / str(uid) / today_str / "links", save_html=True, saved_at=now)
            emb = await compute_embedding(" ".join(filter(None, [title_val or snap.get("title") or url_val, snap.get("text") or text_val])), cfg)
            fields = db.apply_rules_to_fields(
                uid,
                {
                    "user_id": uid,
                    "kind": "link",
                    "category": "links",
                    "name": title_val or snap.get("title") or url_val[:120],
                    "url": url_val,
                    "path": snap.get("snapshot_path"),
                    "text": text_val or snap.get("description") or None,
                    "extracted_text": snap.get("text"),
                    "og_image": snap.get("og_image"),
                    "read_minutes": snap.get("read_minutes") or 0,
                    "tags": merged_tags,
                    "collection": col_val or None,
                    "source": "Браузер / Веб",
                    "embedding": json.dumps(emb) if emb else None,
                    "created_at": created_at,
                    "day": today_str,
                },
            )
            item_id = db.add_item(**fields)
            if (new_it := db.get_item(uid, item_id)):
                _spawn_web_bg(sync_item_to_clouds(uid, new_it, db, cfg))
            return web.json_response({"ok": True, "id": item_id, "kind": "link"}, headers=_cors_headers(request))

        if text_val:
            summary = await summarize_item_text(text_val, cfg)
            emb = await compute_embedding(text_val, cfg)
            fields = db.apply_rules_to_fields(
                uid,
                {
                    "user_id": uid,
                    "kind": "note",
                    "category": "notes",
                    "name": title_val or text_val[:80].replace("\n", " "),
                    "text": text_val,
                    "tags": merged_tags,
                    "collection": col_val or None,
                    "source": "Веб-витрина",
                    "summary": summary,
                    "read_minutes": estimate_read_minutes(text_val),
                    "embedding": json.dumps(emb) if emb else None,
                    "created_at": created_at,
                    "day": today_str,
                },
            )
            item_id = db.add_item(**fields)
            if (new_it := db.get_item(uid, item_id)):
                _spawn_web_bg(sync_item_to_clouds(uid, new_it, db, cfg))
            return web.json_response({"ok": True, "id": item_id, "kind": "note"}, headers=_cors_headers(request))

        return web.json_response({"error": "Передайте файл, ссылку или текст заметки"}, status=400, headers=_cors_headers(request))

    async def cloud_page(request: web.Request) -> web.Response:
        theme, set_theme_cookie = _resolve_theme(request)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        dash = db.get_dashboard_stats(uid, today_str=today_str, week_ago_str=week_ago_str)
        targets = db.list_cloud_targets(uid)
        sidebar_html = _render_sidebar(dash, active_page="cloud")

        prov_opts = "".join(
            f"<option value='{k}'>{emoji} {html.escape(title)}</option>"
            for k, (title, emoji) in CLOUD_PROVIDERS.items()
        )
        rows = "".join(
            f"<tr><td>{t['id']}</td>"
            f"<td>{CLOUD_PROVIDERS.get(t['provider'], (t['provider'], '☁'))[1]} <b>{html.escape(t['name'])}</b></td>"
            f"<td><code>/{html.escape(t['folder_path'])}</code></td>"
            f"<td>{'Авто' if t.get('auto_sync') else 'Вручную'}</td>"
            f"<td>{html.escape(t.get('last_sync_at') or '-')}</td>"
            f"<td>{html.escape(t.get('last_error') or 'OK')}</td>"
            f"<td><div class='row-actions'>"
            f"<button type='button' class='row-act' onclick='testTarget({t['id']})'>Папка/Тест</button>"
            f"<button type='button' class='row-act' onclick='syncAllTarget({t['id']})'>Синхр. всё</button>"
            f"<button type='button' class='row-act' onclick='pullTarget({t['id']})'>Забрать Inbox</button>"
            f"<button type='button' class='row-act' onclick='delTarget({t['id']})'>Удалить</button>"
            "</div></td></tr>"
            for t in targets
        )
        tok_json = json.dumps(effective_web_token(cfg))
        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Облака и синхронизация - Копилка</title>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body>"
            f"<div class='app-shell'>{sidebar_html}<main class='main-area'>"
            "<header class='topbar'>"
            f"<div class='brand'><button type='button' id='menuToggleBtn' class='btn menu-btn'>{ICONS['menu']}</button>"
            f"<h1>Облака и автосинхронизация (до {cfg.max_upload_mb} МБ)</h1></div>"
            f"<div class='topbar-actions'><a class='btn' href='/'>{ICONS['back']} К материалам</a>{theme_selector_html(theme)}</div></header>"
            "<section class='surface'><h3 class='sec-title' style='margin-top:0'>1. Скачать файл из облака в Копилку (Google Диск, Mail.ru, Яндекс Диск, OneDrive, Dropbox)</h3>"
            "<form id='cloudImportForm' class='filters'>"
            "<input name='url' type='url' style='flex:1' placeholder='Вставьте публичную ссылку Google Drive / Яндекс Диск / Облако Mail.ru / OneDrive / Dropbox...' required>"
            "<input name='tags' type='text' placeholder='#облако' style='width:140px'>"
            "<button type='submit' class='btn-primary'>Скачать в Копилку</button></form></section>"
            "<section class='surface'><h3 class='sec-title' style='margin-top:0'>2. Создать папку автосинхронизации в облаке</h3>"
            "<p class='sub' style='margin-bottom:10px'>Все новые файлы, ссылки и заметки из бота и веб-витрины будут автоматически пересылаться в указанную папку. "
            "Для Яндекс Диска и Облака Mail.ru укажите логин и пароль приложения WebDAV (или OAuth-токен для Яндекса); для Google Диска, OneDrive и Dropbox - OAuth Access Token (при наличии Refresh Token + Client ID/Secret токен обновляется автоматически).</p>"
            "<form id='cloudTargetForm' class='filters'>"
            f"<select name='provider'>{prov_opts}</select>"
            "<input name='name' type='text' placeholder='Название (напр. Мой Яндекс)' required>"
            "<input name='folder_path' type='text' value='Kopilka_Sync' placeholder='Папка в облаке' required>"
            "<input name='auth_login' type='text' placeholder='Логин WebDAV (Яндекс/Mail.ru)'>"
            "<input name='auth_secret' type='password' placeholder='Пароль приложения или OAuth Token' required>"
            "<input name='refresh_token' type='password' placeholder='Refresh Token (необяз.)'>"
            "<input name='client_id' type='text' placeholder='Client ID (необяз.)'>"
            "<input name='client_secret' type='password' placeholder='Client Secret (необяз.)'>"
            "<label class='btn'><input type='checkbox' name='auto_sync' value='1' checked> Автопересылка</label>"
            "<button type='submit' class='btn-primary'>Создать папку и подключить</button></form></section>"
            "<div class='table-card'><table class='strict'><thead><tr>"
            "<th>ID</th><th>Облако</th><th>Папка</th><th>Режим</th><th>Последняя синхр.</th><th>Статус</th><th>Действия</th>"
            f"</tr></thead><tbody>{rows or '<tr><td colspan=7>Подключённых облаков пока нет.</td></tr>'}</tbody></table></div>"
            "</main></div>"
            f"<script>window.KOPILKA_STATE={{token:{tok_json}}};</script>"
            f"{THEME_BIND_SCRIPT}{APP_CLIENT_JS}"
            "<script>"
            "document.getElementById('cloudImportForm').addEventListener('submit',async e=>{"
            "e.preventDefault();const fd=new FormData(e.target);kopilkaToast('Скачиваю файл из облака...');"
            "try{const r=await kopilkaApi('/api/cloud/import',{method:'POST',headers:{'Content-Type':'application/json'},"
            "body:JSON.stringify({url:fd.get('url'),tags:fd.get('tags')})});"
            "kopilkaToast('Файл загружен (#'+r.id+': '+r.name+')');e.target.reset();}catch(err){kopilkaToast('Ошибка: '+err.message);}});"
            "document.getElementById('cloudTargetForm').addEventListener('submit',async e=>{"
            "e.preventDefault();const fd=new FormData(e.target);kopilkaToast('Создаю папку в облаке...');"
            "try{const r=await kopilkaApi('/api/cloud/targets',{method:'POST',headers:{'Content-Type':'application/json'},"
            "body:JSON.stringify({provider:fd.get('provider'),name:fd.get('name'),folder_path:fd.get('folder_path'),"
            "auth_login:fd.get('auth_login'),auth_secret:fd.get('auth_secret'),refresh_token:fd.get('refresh_token'),"
            "client_id:fd.get('client_id'),client_secret:fd.get('client_secret'),auto_sync:!!fd.get('auto_sync')})});"
            "kopilkaToast(r.folder_msg||'Подключено');setTimeout(()=>location.reload(),700);}catch(err){kopilkaToast('Ошибка: '+err.message);}});"
            "async function testTarget(id){try{const r=await kopilkaApi('/api/cloud/targets/'+id+'/test',{method:'POST'});kopilkaToast((r.ok?'OK: ':'Ошибка: ')+r.message);setTimeout(()=>location.reload(),700);}catch(err){kopilkaToast(err.message);}}"
            "async function syncAllTarget(id){kopilkaToast('Синхронизация запущена...');try{const r=await kopilkaApi('/api/cloud/targets/'+id+'/sync-all',{method:'POST'});kopilkaToast('Отправлено: '+r.synced+' из '+r.total);setTimeout(()=>location.reload(),700);}catch(err){kopilkaToast(err.message);}}"
            "async function pullTarget(id){kopilkaToast('Проверяю папку Inbox в облаке...');try{const r=await kopilkaApi('/api/cloud/targets/'+id+'/pull',{method:'POST'});kopilkaToast('Импортировано новых файлов: '+r.imported);setTimeout(()=>location.reload(),700);}catch(err){kopilkaToast(err.message);}}"
            "async function delTarget(id){if(!(await kopilkaConfirm('Отключить это облако?')))return;await kopilkaApi('/api/cloud/targets/'+id,{method:'DELETE'});location.reload();}"
            "</script></body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie, req=request)

    async def api_cloud_import(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        b = await request.json()
        url = (b.get("url") or "").strip()
        tags = normalize_tags(b.get("tags") or "")
        if not url:
            return web.json_response({"error": "Укажите ссылку на файл в облаке"}, status=400, headers=_cors_headers(request))
        now, today_str, _ = _now_dates(cfg)
        dest_dir = cfg.storage_dir / str(uid) / today_str / "cloud_imports"
        try:
            fpath, fname, prov = await download_from_cloud_url(url, dest_dir, cfg)
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400, headers=_cors_headers(request))
        fsize = fpath.stat().st_size
        cat = categorize(fname, mimetypes.guess_type(fname)[0])
        extracted = await asyncio.to_thread(extract_file_text, fpath) if fsize <= 80 * MB else None
        summary = await summarize_item_text(extracted, cfg) if extracted else None
        prov_title = CLOUD_PROVIDERS.get(prov, (prov, "☁"))[0]
        fields = db.apply_rules_to_fields(
            uid,
            {
                "user_id": uid,
                "kind": "file",
                "category": cat,
                "name": fname,
                "path": str(fpath),
                "url": url,
                "size": fsize,
                "tags": tags,
                "source": f"Облако: {prov_title}",
                "extracted_text": extracted,
                "summary": summary,
                "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "day": today_str,
            },
        )
        iid = db.add_item(**fields)
        if (new_it := db.get_item(uid, iid)):
            _spawn_web_bg(sync_item_to_clouds(uid, new_it, db, cfg))
        return web.json_response({"ok": True, "id": iid, "name": fname, "size": fsize, "provider": prov}, headers=_cors_headers(request))

    async def api_cloud_target_add(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        b = await request.json()
        prov = (b.get("provider") or "").strip().lower()
        if prov not in CLOUD_PROVIDERS:
            return web.json_response({"error": "Неизвестный облачный провайдер"}, status=400, headers=_cors_headers(request))
        now, _, _ = _now_dates(cfg)
        tid = db.add_cloud_target(
            uid,
            prov,
            b.get("name") or CLOUD_PROVIDERS[prov][0],
            b.get("folder_path") or "Kopilka_Sync",
            now.strftime("%Y-%m-%d %H:%M:%S"),
            auth_login=b.get("auth_login"),
            auth_secret=b.get("auth_secret"),
            refresh_token=b.get("refresh_token"),
            client_id=b.get("client_id"),
            client_secret=b.get("client_secret"),
            auto_sync=bool(b.get("auto_sync", True)),
        )
        target = db.get_cloud_target(uid, tid)
        folder_ok, folder_msg = (False, "")
        if target and b.get("verify", True):
            folder_ok, folder_msg = await ensure_cloud_folder(target, db)
            db.update_cloud_target(tid, last_error=None if folder_ok else folder_msg[:200])
        return web.json_response({"ok": True, "id": tid, "folder_ok": folder_ok, "folder_msg": folder_msg}, headers=_cors_headers(request))

    async def api_cloud_target_test(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        target = db.get_cloud_target(uid, int(request.match_info["id"]))
        if not target:
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        f_ok, f_msg = await ensure_cloud_folder(target, db)
        db.update_cloud_target(target["id"], last_error=None if f_ok else f_msg[:200])
        return web.json_response({"ok": f_ok, "message": f_msg}, headers=_cors_headers(request))

    async def api_cloud_target_sync_all(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        tid = int(request.match_info["id"])
        if not db.get_cloud_target(uid, tid):
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        synced, total = await sync_all_items_to_target(uid, tid, db, cfg)
        return web.json_response({"ok": True, "synced": synced, "total": total}, headers=_cors_headers(request))

    async def api_cloud_target_del(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        db.delete_cloud_target(uid, int(request.match_info["id"]))
        return web.json_response({"ok": True}, headers=_cors_headers(request))

    async def api_cloud_target_pull(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        target = db.get_cloud_target(uid, int(request.match_info["id"]))
        if not target:
            return web.json_response({"error": "Not found"}, status=404, headers=_cors_headers(request))
        imported = await pull_from_cloud_target(uid, target, db, cfg)
        return web.json_response({"ok": True, "imported": imported}, headers=_cors_headers(request))

    # --- PWA (Manifest, Service Worker, Web Share Target) ---
    async def pwa_manifest(request: web.Request) -> web.Response:
        manifest = {
            "name": "Копилка материалов",
            "short_name": "Копилка",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#f3f3f3",
            "theme_color": "#0067c0",
            "share_target": {
                "action": "/share-target",
                "method": "POST",
                "enctype": "multipart/form-data",
                "params": {"title": "title", "text": "text", "url": "url", "files": [{"name": "file", "accept": ["*/*"]}]},
            },
        }
        return web.json_response(manifest, content_type="application/manifest+json")

    async def pwa_sw(request: web.Request) -> web.Response:
        sw_js = (
            "const C='kopilka-v2';self.addEventListener('install',e=>{self.skipWaiting();});"
            "self.addEventListener('activate',e=>{e.waitUntil(clients.claim());});"
            "self.addEventListener('fetch',e=>{if(e.request.method!=='GET')return;"
            "e.respondWith(fetch(e.request).catch(()=>caches.match(e.request)));});"
        )
        return web.Response(text=sw_js, content_type="application/javascript")

    async def pwa_share_target(request: web.Request) -> web.Response:
        resp = await api_upload(request)
        if resp.status < 400:
            raise web.HTTPFound("/")
        return resp

    # --- Чанковая загрузка с докачкой (Resumable Chunked Upload до 2 ГБ) ---
    chunk_sessions: dict[str, dict[str, Any]] = {}

    async def api_upload_init(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        b = await request.json()
        fname = safe_name(b.get("filename") or "file.bin")
        size = int(b.get("size") or 0)
        if size > cfg.max_upload_mb * MB:
            return web.json_response({"error": f"Превышен лимит {cfg.max_upload_mb} МБ"}, status=413, headers=_cors_headers(request))
        up_id = secrets.token_hex(12)
        tmp_dir = cfg.storage_dir / ".tmp" / "chunks"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = tmp_dir / f"{up_id}.part"
        tmp_path.write_bytes(b"")
        chunk_sessions[up_id] = {"uid": uid, "filename": fname, "mime": b.get("mime") or "", "size": size, "path": tmp_path, "written": 0}
        return web.json_response({"ok": True, "upload_id": up_id}, headers=_cors_headers(request))

    async def api_upload_chunk(request: web.Request) -> web.Response:
        ok, _, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        up_id = (request.query.get("upload_id") or "").strip()
        sess = chunk_sessions.get(up_id)
        if not sess:
            return web.json_response({"error": "Сессия загрузки не найдена"}, status=404, headers=_cors_headers(request))
        data = await request.read()
        if sess["written"] + len(data) > cfg.max_upload_mb * MB:
            return web.json_response({"error": f"Превышен лимит {cfg.max_upload_mb} МБ"}, status=413, headers=_cors_headers(request))
        offset = int(request.query.get("offset") or sess["written"])
        def _write_at():
            with open(sess["path"], "r+b") as fp:
                fp.seek(offset)
                fp.write(data)
        await asyncio.to_thread(_write_at)
        sess["written"] = max(sess["written"], offset + len(data))
        return web.json_response({"ok": True, "written": sess["written"]}, headers=_cors_headers(request))

    async def api_upload_finish(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        b = await request.json()
        up_id = (b.get("upload_id") or "").strip()
        sess = chunk_sessions.pop(up_id, None)
        if not sess or not sess["path"].exists():
            return web.json_response({"error": "Сессия загрузки не найдена"}, status=404, headers=_cors_headers(request))
        now, today_str, _ = _now_dates(cfg)
        clean_name = sess["filename"]
        cat = categorize(clean_name, sess["mime"] or mimetypes.guess_type(clean_name)[0])
        dest_dir = cfg.storage_dir / str(uid) / today_str / cat
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / clean_name
        i = 1
        while dest.exists():
            dest = dest_dir / f"{Path(clean_name).stem}_{i}{Path(clean_name).suffix}"
            i += 1
        shutil.move(str(sess["path"]), str(dest))
        fsize = dest.stat().st_size
        extracted = await asyncio.to_thread(extract_file_text, dest) if fsize <= 80 * MB else None
        summary = await summarize_item_text(extracted, cfg) if extracted else None
        tags = normalize_tags(b.get("tags") or "")
        fields = db.apply_rules_to_fields(
            uid,
            {
                "user_id": uid,
                "kind": "file",
                "category": cat,
                "name": clean_name,
                "path": str(dest),
                "text": (b.get("text") or "").strip() or None,
                "size": fsize,
                "tags": tags,
                "collection": (b.get("collection") or "").strip() or None,
                "source": "Веб-витрина (чанки)",
                "extracted_text": extracted,
                "summary": summary,
                "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "day": today_str,
            },
        )
        iid = db.add_item(**fields)
        if (new_it := db.get_item(uid, iid)):
            _spawn_web_bg(sync_item_to_clouds(uid, new_it, db, cfg))
        return web.json_response({"ok": True, "id": iid, "size": fsize}, headers=_cors_headers(request))

    # --- Сейф под PIN-кодом ---
    async def api_vault_setup(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        if db.has_vault_pin(uid):
            return web.json_response({"error": "PIN уже задан"}, status=400, headers=_cors_headers(request))
        pin = str((await request.json()).get("pin") or "").strip()
        if len(pin) < 4:
            return web.json_response({"error": "PIN должен быть от 4 символов"}, status=400, headers=_cors_headers(request))
        db.set_vault_pin(uid, pin)
        resp = web.json_response({"ok": True}, headers=_cors_headers(request))
        resp.set_cookie("kopilka_vault", _vault_cookie_token(cfg, uid), httponly=True, samesite="Lax", max_age=3600)
        return resp

    async def api_vault_unlock(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        pin = str((await request.json()).get("pin") or "").strip()
        if not db.verify_vault_pin(uid, pin):
            return web.json_response({"error": "Неверный PIN-код"}, status=403, headers=_cors_headers(request))
        resp = web.json_response({"ok": True}, headers=_cors_headers(request))
        resp.set_cookie("kopilka_vault", _vault_cookie_token(cfg, uid), httponly=True, samesite="Lax", max_age=3600)
        return resp

    async def api_vault_lock(request: web.Request) -> web.Response:
        resp = web.json_response({"ok": True}, headers=_cors_headers(request))
        resp.del_cookie("kopilka_vault")
        return resp

    # --- Шаринг подборки (несколько файлов одной ссылкой) ---
    async def api_share_bundle(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        b = await request.json()
        ids = [int(x) for x in (b.get("ids") or []) if str(x).isdigit()]
        if not ids:
            return web.json_response({"error": "Выберите материалы"}, status=400, headers=_cors_headers(request))
        now, _, _ = _now_dates(cfg)
        hours = int(b.get("hours") or 168)
        exp = (now + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S") if hours > 0 else None
        tok = secrets.token_urlsafe(12)
        db.create_share_bundle(tok, uid, b.get("title") or "Подборка Копилки", ids, now.strftime("%Y-%m-%d %H:%M:%S"), exp)
        return web.json_response({"ok": True, "token": tok, "url": f"/bundle/{tok}"}, headers=_cors_headers(request))

    async def bundle_page(request: web.Request) -> web.Response:
        tok = request.match_info["token"]
        b = db.get_share_bundle(tok)
        if not b:
            raise web.HTTPNotFound(text="Подборка не найдена")
        if b.get("expires_at") and datetime.now(cfg.tz).strftime("%Y-%m-%d %H:%M:%S") > b["expires_at"]:
            raise web.HTTPGone(text="Срок действия ссылки истёк")
        items = [it for iid in b["item_ids"] if (it := db.get_item(b["user_id"], iid)) and not it.get("is_vault")]
        rows = []
        for it in items:
            fsig = build_signed_file_token(cfg.bot_token, it["id"])
            link = (
                f"<a href='/file/{it['id']}?dl=1&sig={fsig}'>⬇ Скачать</a>"
                if it.get("path") and Path(it["path"]).exists()
                else (f"<a href='{html.escape(it['url'], quote=True)}' target='_blank'>Открыть</a>" if it.get("url") else "-")
            )
            rows.append(
                f"<tr><td>{it['id']}</td><td><b>{html.escape(it.get('name') or it.get('url') or 'Заметка')}</b></td>"
                f"<td>{_fmt_size(it.get('size')) if it['kind'] == 'file' else '-'}</td><td>{link}</td></tr>"
            )
        exp_sig = build_signed_export_token(cfg.bot_token, b["user_id"])
        ids_csv = ",".join(str(i["id"]) for i in items)
        zip_href = f"/export.zip?uid={b['user_id']}&sig={exp_sig}&ids={ids_csv}"
        page = (
            "<!doctype html><html lang='ru' data-theme='win11'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(b['title'])} - Копилка</title><style>{CSS}</style></head><body><div class='wrap'>"
            "<header class='topbar'>"
            f"<div class='brand'><span class='brand-icon'>📦</span><h1>{html.escape(b['title'])} ({len(items)})</h1></div>"
            f"<div class='topbar-actions'><a class='btn btn-primary' href='{zip_href}'>⬇ Скачать всё (ZIP)</a></div></header>"
            "<div class='table-card'><table class='strict'><thead><tr><th>ID</th><th>Материал</th><th>Размер</th><th>Ссылка</th></tr></thead>"
            f"<tbody>{''.join(rows) or '<tr><td colspan=4>Пусто</td></tr>'}</tbody></table></div></div></body></html>"
        )
        return web.Response(text=page, content_type="text/html")

    # --- Визуальный граф связей (/graph) ---
    async def graph_page(request: web.Request) -> web.Response:
        import math
        theme, set_theme_cookie = _resolve_theme(request)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            raise web.HTTPUnauthorized(text="Доступ закрыт")
        uid = _resolve_uid(request, cfg, tg_uid)
        _, today_str, week_ago_str = _now_dates(cfg)
        dash = db.get_dashboard_stats(uid, today_str=today_str, week_ago_str=week_ago_str)
        items = db.list_items(uid, status="active", limit=60, newest_first=True)
        sidebar_html = _render_sidebar(dash, active_page="graph")

        n = max(1, len(items))
        cx, cy, rad = 450, 260, 200
        pos: dict[int, tuple[float, float]] = {}
        for idx, it in enumerate(items):
            ang = 2 * math.pi * idx / n
            pos[it["id"]] = (cx + rad * math.cos(ang), cy + rad * math.sin(ang))

        edges_svg: list[str] = []
        seen_e: set[tuple[int, int]] = set()
        for i, a in enumerate(items):
            atags = set((a.get("tags") or "").split())
            for b in items[i + 1 :]:
                linked = False
                if a.get("collection") and a.get("collection") == b.get("collection"):
                    linked = True
                elif atags and (atags & set((b.get("tags") or "").split())):
                    linked = True
                elif f"[[#{b['id']}]]" in (a.get("text") or "") + (a.get("note") or ""):
                    linked = True
                if linked:
                    pair = (min(a["id"], b["id"]), max(a["id"], b["id"]))
                    if pair not in seen_e:
                        seen_e.add(pair)
                        x1, y1 = pos[a["id"]]
                        x2, y2 = pos[b["id"]]
                        edges_svg.append(f"<line x1='{x1:.1f}' y1='{y1:.1f}' x2='{x2:.1f}' y2='{y2:.1f}' stroke='var(--border-strong)' stroke-width='1.2'/>")

        nodes_svg: list[str] = []
        for it in items:
            x, y = pos[it["id"]]
            lbl = html.escape((it.get("name") or it.get("url") or f"#{it['id']}")[:22])
            nodes_svg.append(
                f"<a href='/item/{it['id']}'><circle cx='{x:.1f}' cy='{y:.1f}' r='7' fill='var(--accent)'/>"
                f"<text x='{x + 10:.1f}' y='{y + 4:.1f}' font-size='11' fill='var(--text)'>#{it['id']} {lbl}</text></a>"
            )

        tok_json = json.dumps(effective_web_token(cfg))
        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Граф связей - Копилка</title>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body>"
            f"<div class='app-shell'>{sidebar_html}<main class='main-area'>"
            "<header class='topbar'>"
            f"<div class='brand'><button type='button' id='menuToggleBtn' class='btn menu-btn'>{ICONS['menu']}</button>"
            f"<h1>Граф связей материалов ({len(items)} узлов, {len(edges_svg)} связей)</h1></div>"
            f"<div class='topbar-actions'><a class='btn' href='/'>{ICONS['back']} К материалам</a>{theme_selector_html(theme)}</div></header>"
            "<div class='surface'>"
            f"<svg class='graph-canvas' viewBox='0 0 900 520'>{''.join(edges_svg)}{''.join(nodes_svg)}</svg>"
            "</div></main></div>"
            f"<script>window.KOPILKA_STATE={{token:{tok_json}}};</script>{THEME_BIND_SCRIPT}{APP_CLIENT_JS}</body></html>"
        )
        return _apply_cookies(web.Response(text=page, content_type="text/html"), set_cookie, theme, set_theme_cookie, req=request)

    async def api_ask(request: web.Request) -> web.Response:
        ok, tg_uid, _ = _check_auth(request, cfg)
        if not ok:
            return web.json_response({"error": "Unauthorized"}, status=401, headers=_cors_headers(request))
        uid = _resolve_uid(request, cfg, tg_uid)
        body = await request.json()
        question = (body.get("question") or "").strip()
        mode = (body.get("mode") or "answer").strip().lower()
        history = body.get("history") if isinstance(body.get("history"), list) else None
        sel_ids = [int(x) for x in (body.get("ids") or []) if str(x).isdigit()]
        if not question:
            return web.json_response({"error": "Пустой вопрос"}, status=400, headers=_cors_headers(request))
        if sel_ids:
            found = [it for iid in sel_ids[:10] if (it := db.get_item(uid, iid))]
        else:
            found = db.list_items(uid, query=question, limit=8, newest_first=True)
            if not found:
                pool = db.list_items(uid, limit=120, newest_first=True)
                found = await semantic_search_items(question, pool, cfg, top_k=8)
        answer = await ask_knowledge_base(question, found, cfg, history=history, mode=mode)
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
    app.router.add_get("/share/{token}", share_page)
    app.router.add_get("/bundle/{token}", bundle_page)
    app.router.add_get("/manifest.webmanifest", pwa_manifest)
    app.router.add_get("/sw.js", pwa_sw)
    app.router.add_post("/share-target", pwa_share_target)
    app.router.add_get("/rules", rules_page)
    app.router.add_get("/rss", rss_page)
    app.router.add_get("/cloud", cloud_page)
    app.router.add_get("/graph", graph_page)
    app.router.add_get("/stats", stats_page)
    app.router.add_get("/file/{id:\\d+}", serve_file)
    app.router.add_get("/export.zip", export_zip)
    app.router.add_get("/export.csv", export_csv)
    app.router.add_get("/export.md", export_md)
    app.router.add_route("OPTIONS", "/api/{tail:.*}", cors_preflight)
    app.router.add_get("/api/items", api_items)
    app.router.add_get("/api/items/{id:\\d+}", api_item_get)
    app.router.add_post("/api/items/{id:\\d+}", api_item_update)
    app.router.add_post("/api/items/{id:\\d+}/action", api_item_action)
    app.router.add_post("/api/items/{id:\\d+}/highlights", api_highlight_add)
    app.router.add_delete("/api/highlights/{id:\\d+}", api_highlight_del)
    app.router.add_post("/api/items/{id:\\d+}/share", api_item_share)
    app.router.add_post("/api/rules", api_rules_add)
    app.router.add_delete("/api/rules/{id:\\d+}", api_rules_del)
    app.router.add_post("/api/rss", api_rss_add)
    app.router.add_delete("/api/rss/{id:\\d+}", api_rss_del)
    app.router.add_post("/api/rss/check", api_rss_check)
    app.router.add_post("/api/health/clean-orphans", api_clean_orphans)
    app.router.add_post("/api/bulk", api_bulk)
    app.router.add_post("/api/trash/empty", api_trash_empty)
    app.router.add_post("/api/upload", api_upload)
    app.router.add_post("/api/upload/init", api_upload_init)
    app.router.add_post("/api/upload/chunk", api_upload_chunk)
    app.router.add_post("/api/upload/finish", api_upload_finish)
    app.router.add_post("/api/vault/setup", api_vault_setup)
    app.router.add_post("/api/vault/unlock", api_vault_unlock)
    app.router.add_post("/api/vault/lock", api_vault_lock)
    app.router.add_post("/api/share-bundle", api_share_bundle)
    app.router.add_post("/api/cloud/import", api_cloud_import)
    app.router.add_post("/api/cloud/targets", api_cloud_target_add)
    app.router.add_post("/api/cloud/targets/{id:\\d+}/test", api_cloud_target_test)
    app.router.add_post("/api/cloud/targets/{id:\\d+}/sync-all", api_cloud_target_sync_all)
    app.router.add_post("/api/cloud/targets/{id:\\d+}/pull", api_cloud_target_pull)
    app.router.add_delete("/api/cloud/targets/{id:\\d+}", api_cloud_target_del)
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
