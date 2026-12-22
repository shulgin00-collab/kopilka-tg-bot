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

DEFAULT_THEME = "win11"
THEMES: list[tuple[str, str]] = [
    ("win11", "Windows 11 (Светлая)"),
    ("win11-dark", "Windows 11 (Тёмная)"),
    ("paper", "Тёплая бумага"),
    ("emerald", "Изумрудная"),
    ("telegram", "Telegram"),
    ("strict", "Строгий классический"),
]
VALID_THEMES = {k for k, _ in THEMES}


def _resolve_theme(request: web.Request) -> tuple[str, bool]:
    """Определяет активную тему (по умолчанию Windows 11) и нужно ли обновить cookie."""
    q_theme = (request.query.get("theme") or "").strip().lower()
    if q_theme in VALID_THEMES:
        return q_theme, True
    c_theme = (request.cookies.get("kopilka_theme") or "").strip().lower()
    if c_theme in VALID_THEMES:
        return c_theme, False
    return DEFAULT_THEME, False


def _theme_selector_html(active_theme: str) -> str:
    opts = []
    for key, label in THEMES:
        sel = " selected" if key == active_theme else ""
        opts.append(f"<option value='{html.escape(key)}'{sel}>{html.escape(label)}</option>")
    return (
        "<label class='theme-picker' title='Выбор оформления'>"
        "<span class='theme-label'>Тема</span>"
        f"<select id='themeSelect' aria-label='Тема оформления'>{''.join(opts)}</select>"
        "</label>"
    )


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
:root,
html[data-theme="win11"] {
  --font: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif;
  --bg: #f3f3f3;
  --bg-grad: radial-gradient(circle at 12% 0%, #e7f0fb 0%, #f3f3f3 46%, #efefef 100%);
  --surface: rgba(255, 255, 255, 0.88);
  --surface-solid: #ffffff;
  --surface-hover: #f9f9f9;
  --control-bg: rgba(255, 255, 255, 0.92);
  --control-hover: #f6f6f6;
  --border: rgba(0, 0, 0, 0.08);
  --border-strong: rgba(0, 0, 0, 0.16);
  --text: #1a1a1a;
  --text-muted: #5d5d5d;
  --accent: #0067c0;
  --accent-hover: #1975c5;
  --accent-text: #ffffff;
  --accent-soft: rgba(0, 103, 192, 0.10);
  --pill-bg: rgba(255, 255, 255, 0.9);
  --radius-lg: 10px;
  --radius-md: 6px;
  --radius-pill: 999px;
  --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.04), 0 2px 8px rgba(0, 0, 0, 0.04);
  --shadow-md: 0 4px 14px rgba(0, 0, 0, 0.07);
  --input-bottom: 2px solid rgba(0, 0, 0, 0.35);
  --backdrop: blur(18px);
}

html[data-theme="win11-dark"] {
  --font: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif;
  --bg: #202020;
  --bg-grad: radial-gradient(circle at 15% 0%, #273242 0%, #202020 50%, #1c1c1c 100%);
  --surface: rgba(43, 43, 43, 0.88);
  --surface-solid: #2b2b2b;
  --surface-hover: #333333;
  --control-bg: rgba(50, 50, 50, 0.92);
  --control-hover: #3a3a3a;
  --border: rgba(255, 255, 255, 0.09);
  --border-strong: rgba(255, 255, 255, 0.18);
  --text: #f3f3f3;
  --text-muted: #b5b5b5;
  --accent: #60cdff;
  --accent-hover: #7bd6ff;
  --accent-text: #101010;
  --accent-soft: rgba(96, 205, 255, 0.14);
  --pill-bg: rgba(52, 52, 52, 0.92);
  --radius-lg: 10px;
  --radius-md: 6px;
  --radius-pill: 999px;
  --shadow-sm: 0 2px 8px rgba(0, 0, 0, 0.28);
  --shadow-md: 0 6px 18px rgba(0, 0, 0, 0.36);
  --input-bottom: 2px solid rgba(255, 255, 255, 0.32);
  --backdrop: blur(18px);
}

html[data-theme="paper"] {
  --font: "Segoe UI Variable", "Segoe UI", Georgia, serif;
  --bg: #f6f1e7;
  --bg-grad: linear-gradient(180deg, #f8f4ec 0%, #f2eadc 100%);
  --surface: #fffdf8;
  --surface-solid: #fffdf8;
  --surface-hover: #f7f0e2;
  --control-bg: #fffdf8;
  --control-hover: #f5ecdc;
  --border: #e1d6c3;
  --border-strong: #c8b89f;
  --text: #2a231b;
  --text-muted: #6c5e4c;
  --accent: #8b5a2b;
  --accent-hover: #734820;
  --accent-text: #ffffff;
  --accent-soft: rgba(139, 90, 43, 0.11);
  --pill-bg: #fffdf8;
  --radius-lg: 8px;
  --radius-md: 5px;
  --radius-pill: 999px;
  --shadow-sm: 0 1px 3px rgba(60, 40, 15, 0.06);
  --shadow-md: 0 4px 12px rgba(60, 40, 15, 0.08);
  --input-bottom: 1px solid #c8b89f;
  --backdrop: none;
}

html[data-theme="emerald"] {
  --font: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, Arial, sans-serif;
  --bg: #eef5f2;
  --bg-grad: radial-gradient(circle at 12% 0%, #dff0ea 0%, #eef5f2 52%, #e9f2ee 100%);
  --surface: rgba(255, 255, 255, 0.92);
  --surface-solid: #ffffff;
  --surface-hover: #f3faf7;
  --control-bg: #ffffff;
  --control-hover: #eff7f4;
  --border: #cfe0da;
  --border-strong: #a7c5bc;
  --text: #132a24;
  --text-muted: #4b6961;
  --accent: #0f766e;
  --accent-hover: #115e59;
  --accent-text: #ffffff;
  --accent-soft: rgba(15, 118, 110, 0.11);
  --pill-bg: #ffffff;
  --radius-lg: 10px;
  --radius-md: 6px;
  --radius-pill: 999px;
  --shadow-sm: 0 1px 3px rgba(15, 70, 60, 0.06);
  --shadow-md: 0 4px 14px rgba(15, 70, 60, 0.09);
  --input-bottom: 2px solid #8db7ab;
  --backdrop: blur(14px);
}

html[data-theme="telegram"] {
  --font: system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
  --bg: var(--tg-theme-secondary-bg-color, #f1f4f8);
  --bg-grad: none;
  --surface: var(--tg-theme-bg-color, #ffffff);
  --surface-solid: var(--tg-theme-bg-color, #ffffff);
  --surface-hover: var(--tg-theme-secondary-bg-color, #f5f7fa);
  --control-bg: var(--tg-theme-bg-color, #ffffff);
  --control-hover: var(--tg-theme-secondary-bg-color, #eef2f6);
  --border: rgba(36, 129, 204, 0.18);
  --border-strong: rgba(36, 129, 204, 0.34);
  --text: var(--tg-theme-text-color, #18222d);
  --text-muted: var(--tg-theme-hint-color, #6d7885);
  --accent: var(--tg-theme-button-color, #2481cc);
  --accent-hover: #1d6fb1;
  --accent-text: var(--tg-theme-button-text-color, #ffffff);
  --accent-soft: rgba(36, 129, 204, 0.12);
  --pill-bg: var(--tg-theme-bg-color, #ffffff);
  --radius-lg: 12px;
  --radius-md: 8px;
  --radius-pill: 999px;
  --shadow-sm: 0 1px 4px rgba(0, 0, 0, 0.06);
  --shadow-md: 0 4px 12px rgba(0, 0, 0, 0.08);
  --input-bottom: 1px solid rgba(36, 129, 204, 0.35);
  --backdrop: none;
}

html[data-theme="strict"] {
  --font: system-ui, -apple-system, "Segoe UI", Arial, sans-serif;
  --bg: #ffffff;
  --bg-grad: none;
  --surface: #ffffff;
  --surface-solid: #ffffff;
  --surface-hover: #f5f5f5;
  --control-bg: #ffffff;
  --control-hover: #f0f0f0;
  --border: #000000;
  --border-strong: #000000;
  --text: #000000;
  --text-muted: #333333;
  --accent: #000000;
  --accent-hover: #222222;
  --accent-text: #ffffff;
  --accent-soft: #efefef;
  --pill-bg: #ffffff;
  --radius-lg: 0px;
  --radius-md: 0px;
  --radius-pill: 0px;
  --shadow-sm: none;
  --shadow-md: none;
  --input-bottom: 1px solid #000000;
  --backdrop: none;
}

* { box-sizing: border-box; }

body {
  font-family: var(--font);
  margin: 0;
  padding: 18px 16px 32px;
  color: var(--text);
  background-color: var(--bg);
  background-image: var(--bg-grad);
  background-attachment: fixed;
  min-height: 100vh;
  line-height: 1.45;
  -webkit-font-smoothing: antialiased;
}

.wrap { max-width: 1180px; margin: 0 auto; }

.topbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px;
  margin-bottom: 14px;
  background: var(--surface);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
}

.brand {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.brand-icon {
  width: 36px;
  height: 36px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-md);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 19px;
  flex-shrink: 0;
}

.brand h1 {
  font-size: 20px;
  font-weight: 600;
  margin: 0;
  letter-spacing: -0.01em;
  word-break: break-word;
}

.badge-count {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  margin-left: 8px;
  font-size: 13px;
  font-weight: 600;
  border-radius: var(--radius-pill);
  background: var(--accent-soft);
  color: var(--accent);
  vertical-align: middle;
}

.topbar-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.theme-picker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 6px 3px 10px;
  background: var(--control-bg);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-md);
  font-size: 13px;
  color: var(--text-muted);
}

.theme-picker select {
  border: none;
  border-bottom: none;
  background: transparent;
  padding: 4px 4px;
  font-size: 13px;
  font-weight: 500;
  color: var(--text);
  box-shadow: none;
}

.theme-picker select:focus {
  outline: none;
  border-bottom: none;
}

.segmented {
  display: inline-flex;
  padding: 2px;
  background: var(--control-bg);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  gap: 2px;
}

.segmented a {
  padding: 5px 11px;
  font-size: 13px;
  font-weight: 500;
  text-decoration: none;
  color: var(--text-muted);
  border-radius: calc(var(--radius-md) - 2px);
  transition: background 0.15s ease, color 0.15s ease;
}

.segmented a:hover {
  color: var(--text);
  background: var(--control-hover);
}

.segmented a.active {
  background: var(--accent);
  color: var(--accent-text);
}

.surface {
  background: var(--surface);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 14px 16px;
  margin-bottom: 14px;
}

form.filters, .actions-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

input, select, button, .btn {
  font: 14px var(--font);
  padding: 7px 11px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-md);
  background: var(--control-bg);
  color: var(--text);
  text-decoration: none;
  transition: background 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
}

input[type="text"], input[type="password"], input[type="date"], select {
  border-bottom: var(--input-bottom);
}

input:focus, select:focus {
  outline: none;
  border-color: var(--accent);
  border-bottom: 2px solid var(--accent);
}

input.search-input {
  flex: 1 1 240px;
  min-width: 180px;
}

button, .btn {
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
  white-space: nowrap;
}

button:hover, .btn:hover {
  background: var(--control-hover);
  border-color: var(--border-strong);
}

.btn-primary, button[type="submit"] {
  background: var(--accent);
  color: var(--accent-text);
  border-color: var(--accent);
}

.btn-primary:hover, button[type="submit"]:hover {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}

.tags-bar {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
}

.tag-pill {
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-pill);
  padding: 3px 10px;
  text-decoration: none;
  color: var(--text);
  background: var(--pill-bg);
  font-size: 12.5px;
  transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.tag-pill:hover {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
}

.tag-pill.active {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-text);
}

.table-card {
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 12px;
  overflow-x: auto;
}

/* Единый строгий стиль всех таблиц: без заливки, чёрный текст, тонкие сплошные чёрные линии */
table.strict {
  width: 100%;
  border-collapse: collapse;
  background: transparent;
  color: #000000;
  font-size: 14px;
}

table.strict th, table.strict td {
  border: 1px solid #000000;
  padding: 8px 10px;
  text-align: left;
  vertical-align: top;
  color: #000000;
  background: transparent;
}

table.strict th { font-weight: 600; }
table.strict a { color: #000000; text-decoration: underline; text-underline-offset: 2px; }
table.strict .sub { color: #000000; }

.gallery {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(235px, 1fr));
  gap: 14px;
}

.card {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 12px;
  background: var(--surface);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  color: var(--text);
  box-shadow: var(--shadow-sm);
  transition: transform 0.15s ease, box-shadow 0.15s ease, border-color 0.15s ease;
}

.card:hover {
  transform: translateY(-2px);
  box-shadow: var(--shadow-md);
  border-color: var(--border-strong);
}

.card img {
  width: 100%;
  height: 165px;
  object-fit: cover;
  display: block;
  margin-bottom: 10px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
}

.card-placeholder {
  width: 100%;
  height: 110px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  margin-bottom: 10px;
  border-radius: var(--radius-md);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 28px;
}

.card-placeholder span.cat-cap {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-muted);
}

.card-title {
  font-weight: 600;
  font-size: 14.5px;
  margin-bottom: 4px;
  word-break: break-word;
}

.card-title a {
  color: var(--text);
  text-decoration: none;
}

.card-title a:hover {
  color: var(--accent);
  text-decoration: underline;
}

.sub {
  font-size: 12.5px;
  color: var(--text-muted);
  margin-top: 4px;
  word-break: break-word;
}

.callout {
  margin: 12px 0;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  background: var(--accent-soft);
  color: var(--text);
  font-size: 14px;
}

.preview-img {
  max-width: 100%;
  max-height: 540px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  box-shadow: var(--shadow-sm);
  display: block;
}

pre.content {
  white-space: pre-wrap;
  word-break: break-word;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 14px;
  background: var(--surface-solid);
  color: var(--text);
  font: 14px/1.55 var(--font);
  margin: 8px 0 0;
}

.login-card {
  max-width: 460px;
  margin: 56px auto 0;
  padding: 26px 24px;
  background: var(--surface);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-md);
}

.login-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 14px;
}

.login-card h1 {
  font-size: 20px;
  margin: 0;
}

.login-card p {
  margin: 0 0 16px;
  color: var(--text-muted);
  font-size: 14px;
}

code {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 13px;
}

h3.sec-title {
  margin: 16px 0 8px;
  font-size: 15.5px;
  font-weight: 600;
}

@media (max-width: 680px) {
  body { padding: 10px 10px 24px; }
  .topbar { padding: 12px 13px; }
  .brand h1 { font-size: 17px; }
  .surface { padding: 12px; }
  .table-card { padding: 8px; }
  table.strict { font-size: 13px; }
  table.strict th, table.strict td { padding: 6px 7px; }
}
"""

THEME_HEAD_SCRIPT = (
    "<script>"
    "(function(){"
    "var valid={'win11':1,'win11-dark':1,'paper':1,'emerald':1,'telegram':1,'strict':1};"
    "try{"
    "var u=new URL(location.href);var q=u.searchParams.get('theme');"
    "if(q&&valid[q]){localStorage.setItem('kopilka_theme',q);document.documentElement.dataset.theme=q;return;}"
    "var m=document.cookie.match(/(?:^|; )kopilka_theme=([^;]+)/);"
    "if(m&&valid[m[1]]){document.documentElement.dataset.theme=m[1];localStorage.setItem('kopilka_theme',m[1]);return;}"
    "var s=localStorage.getItem('kopilka_theme');"
    "if(s&&valid[s]){document.documentElement.dataset.theme=s;document.cookie='kopilka_theme='+s+'; path=/; max-age=31536000; SameSite=Lax';}"
    "}catch(e){}"
    "})();"
    "</script>"
)

THEME_BIND_SCRIPT = (
    "<script>"
    "(function(){"
    "var sel=document.getElementById('themeSelect');"
    "if(!sel)return;"
    "var cur=document.documentElement.dataset.theme||'win11';"
    "sel.value=cur;"
    "sel.addEventListener('change',function(){"
    "var v=sel.value||'win11';"
    "document.documentElement.dataset.theme=v;"
    "try{localStorage.setItem('kopilka_theme',v);}catch(e){}"
    "document.cookie='kopilka_theme='+encodeURIComponent(v)+'; path=/; max-age=31536000; SameSite=Lax';"
    "});"
    "})();"
    "</script>"
)


def create_web_app(cfg: Config, db: DB) -> web.Application:
    app = web.Application()

    def _apply_cookies(
        resp: web.StreamResponse,
        auth_needed: bool,
        theme: str | None = None,
        theme_needed: bool = False,
    ) -> web.StreamResponse:
        if auth_needed:
            resp.set_cookie("kopilka_token", effective_web_token(cfg), httponly=True, samesite="Lax", max_age=30 * 86400)
        if theme_needed and theme:
            resp.set_cookie("kopilka_theme", theme, httponly=False, samesite="Lax", max_age=365 * 86400)
        return resp

    async def index(request: web.Request) -> web.Response:
        theme, set_theme_cookie = _resolve_theme(request)
        ok, tg_uid, set_cookie = _check_auth(request, cfg)
        if not ok:
            # Страница авто-входа для Telegram Mini App (передаёт window.Telegram.WebApp.initData)
            login_html = (
                f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Копилка - вход</title>"
                "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
                f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body><div class='wrap'>"
                "<div class='login-card'>"
                "<div class='login-head'>"
                "<div class='brand'><span class='brand-icon'>🔒</span><h1>Доступ к «Копилке»</h1></div>"
                f"{_theme_selector_html(theme)}</div>"
                "<p>Откройте ссылку из команды <code>/web</code> в боте или введите токен доступа:</p>"
                "<form method='get' class='filters'>"
                "<input class='search-input' type='password' name='token' placeholder='WEB_TOKEN' required>"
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
        q = (request.query.get("q") or "").strip() or None
        cat = (request.query.get("cat") or "").strip() or None
        tag = (request.query.get("tag") or "").strip() or None
        day_from = (request.query.get("day_from") or "").strip() or None
        day_to = (request.query.get("day_to") or "").strip() or None
        view = request.query.get("view") or "table"
        if view not in ("table", "gallery"):
            view = "table"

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

        base_params = {k: v for k, v in {"q": q, "cat": cat, "tag": tag, "day_from": day_from, "day_to": day_to}.items() if v}
        qs_export = urlencode(base_params)
        qs_table = urlencode({**base_params, "view": "table"})
        qs_gallery = urlencode({**base_params, "view": "gallery"})

        tag_links = "".join(
            f"<a class='tag-pill{' active' if t == tag else ''}' href='/?{urlencode({'tag': t, 'view': view})}'>{html.escape(t)} ({cnt})</a>"
            for t, cnt in tags
        )

        if view == "gallery":
            cards: list[str] = []
            for it in items:
                cat_title, emoji = CATEGORIES.get(it["category"], ("Прочее", "📦"))
                if it["category"] == "images" and it.get("path") and Path(it["path"]).exists():
                    media_html = f"<a href='/item/{it['id']}'><img src='/file/{it['id']}' alt=''></a>"
                else:
                    media_html = (
                        f"<a href='/item/{it['id']}' style='text-decoration:none'>"
                        f"<div class='card-placeholder'><span>{emoji}</span>"
                        f"<span class='cat-cap'>{html.escape(cat_title)}</span></div></a>"
                    )
                title_txt = html.escape(it.get("name") or it.get("url") or (it.get("text") or "")[:60] or f"#{it['id']}")
                tags_sub = f"<div class='sub'>{html.escape(it['tags'])}</div>" if it.get("tags") else ""
                cards.append(
                    f"<div class='card'>{media_html}"
                    f"<div class='card-title'><a href='/item/{it['id']}'>{title_txt}</a></div>"
                    f"<div class='sub'>ID {it['id']} · {html.escape(it['created_at'][:16])} · {_fmt_size(it.get('size'))}</div>"
                    f"{tags_sub}</div>"
                )
            body_html = f"<div class='gallery'>{''.join(cards) or '<div class=\"surface\">Материалов не найдено.</div>'}</div>"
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
                "<div class='table-card'><table class='strict'><thead><tr>"
                "<th>ID</th><th>Дата</th><th>Категория</th><th>Материал</th><th>Теги / Источник</th><th>Размер</th>"
                f"</tr></thead><tbody>{''.join(rows) or '<tr><td colspan=6>Материалов не найдено.</td></tr>'}</tbody></table></div>"
            )

        tags_section = f"<div class='tags-bar'>{tag_links}</div>" if tag_links else ""
        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Копилка материалов</title>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body><div class='wrap'>"
            "<header class='topbar'>"
            "<div class='brand'><span class='brand-icon'>📥</span>"
            f"<h1>Копилка материалов<span class='badge-count'>{len(items)}</span></h1></div>"
            "<div class='topbar-actions'>"
            "<div class='segmented' role='tablist' aria-label='Вид списка'>"
            f"<a href='/?{qs_table}' class='{'active' if view == 'table' else ''}'>Таблица</a>"
            f"<a href='/?{qs_gallery}' class='{'active' if view == 'gallery' else ''}'>Галерея</a>"
            "</div>"
            f"<a class='btn' href='/export.zip?{qs_export}'>🗜 Скачать ZIP</a>"
            f"{_theme_selector_html(theme)}"
            "</div></header>"
            "<section class='surface'>"
            "<form method='get' action='/' class='filters'>"
            f"<input type='hidden' name='view' value='{html.escape(view)}'>"
            f"<input class='search-input' type='text' name='q' value='{html.escape(q or '')}' placeholder='Поиск по названию, тексту, PDF, OCR...'>"
            f"<select name='cat'>{''.join(cat_opts)}</select>"
            f"<input type='text' name='tag' value='{html.escape(tag or '')}' placeholder='#тег' style='width:120px'>"
            f"<input type='date' name='day_from' value='{html.escape(day_from or '')}' title='Дата с'>"
            f"<input type='date' name='day_to' value='{html.escape(day_to or '')}' title='Дата по'>"
            "<button type='submit' class='btn-primary'>Показать</button>"
            "<a class='btn' href='/'>Сброс</a>"
            "</form>"
            f"{tags_section}</section>"
            f"{body_html}</div>{THEME_BIND_SCRIPT}</body></html>"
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
        actions = ["<a class='btn' href='/'>← Назад к списку</a>"]
        if it.get("url"):
            actions.append(f"<a class='btn btn-primary' href='{html.escape(it['url'], quote=True)}' target='_blank'>🔗 Открыть оригинал</a>")
        if p and p.exists():
            actions.append(f"<a class='btn' href='/file/{it['id']}'>👁 Открыть файл</a>")
            actions.append(f"<a class='btn btn-primary' href='/file/{it['id']}?dl=1'>⬇ Скачать ({_fmt_size(it.get('size'))})</a>")

        preview = ""
        if it["category"] == "images" and p and p.exists():
            preview = f"<div class='surface'><img class='preview-img' src='/file/{it['id']}' alt=''></div>"

        text_content = it.get("extracted_text") or it.get("text") or ""
        sum_block = f"<div class='callout'><b>Краткая выжимка:</b> {html.escape(it['summary'])}</div>" if it.get("summary") else ""

        meta_rows = [
            ("ID", str(it["id"])),
            ("Категория", f"{emoji} {cat_title}"),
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

        heading_title = it.get("name") or it.get("url") or f"Материал #{it['id']}"
        content_block = (
            f"<div class='surface'><h3 class='sec-title' style='margin-top:0'>Содержимое / извлечённый текст</h3>"
            f"<pre class='content'>{html.escape(text_content)}</pre></div>"
            if text_content
            else ""
        )
        page = (
            f"<!doctype html><html lang='ru' data-theme='{html.escape(theme)}'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Материал #{it['id']}</title>"
            "<script src='https://telegram.org/js/telegram-web-app.js'></script>"
            f"{THEME_HEAD_SCRIPT}<style>{CSS}</style></head><body><div class='wrap'>"
            "<header class='topbar'>"
            f"<div class='brand'><span class='brand-icon'>{emoji}</span><h1>{html.escape(heading_title)}</h1></div>"
            f"<div class='topbar-actions'>{_theme_selector_html(theme)}</div></header>"
            f"<div class='surface'><div class='actions-row'>{''.join(actions)}</div>{sum_block}</div>"
            f"{meta_table}{preview}{content_block}"
            f"</div>{THEME_BIND_SCRIPT}</body></html>"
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
