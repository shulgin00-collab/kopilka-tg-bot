"""Стили, SVG Fluent-иконки, темы оформления и клиентские скрипты веб-витрины Копилка (Windows 11 по умолчанию)."""
from __future__ import annotations

import html

DEFAULT_THEME = "win11"
THEMES: list[tuple[str, str]] = [
    ("win11", "Windows 11 (Светлая)"),
    ("win11-auto", "Windows 11 (Авто)"),
    ("win11-dark", "Windows 11 (Тёмная)"),
    ("paper", "Тёплая бумага"),
    ("emerald", "Изумрудная"),
    ("telegram", "Telegram"),
    ("strict", "Строгий классический"),
]
VALID_THEMES = {k for k, _ in THEMES}

# Единые тонкие векторные иконки в стиле Fluent System Icons (16x16)
ICONS: dict[str, str] = {
    "inbox": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M2 9.5V3.5A1.5 1.5 0 0 1 3.5 2h9A1.5 1.5 0 0 1 14 3.5v6m-12 0h3.5l1 2h3l1-2H14m-12 0v3A1.5 1.5 0 0 0 3.5 14h9a1.5 1.5 0 0 0 1.5-1.5v-3'/></svg>",
    "all": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><rect x='2' y='2' width='5' height='5' rx='1'/><rect x='9' y='2' width='5' height='5' rx='1'/><rect x='2' y='9' width='5' height='5' rx='1'/><rect x='9' y='9' width='5' height='5' rx='1'/></svg>",
    "star": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M8 2.2l1.8 3.6 4 .6-2.9 2.8.7 4L8 11.3 4.4 13.2l.7-4-2.9-2.8 4-.6L8 2.2z'/></svg>",
    "star_fill": "<svg class='ico' viewBox='0 0 16 16' fill='currentColor'><path d='M8 1.8l1.95 3.95 4.35.63-3.15 3.07.74 4.34L8 11.74 4.11 13.79l.74-4.34L1.7 6.38l4.35-.63L8 1.8z'/></svg>",
    "archive": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><rect x='2' y='2.5' width='12' height='3' rx='0.8'/><path d='M3 5.5v7A1.5 1.5 0 0 0 4.5 14h7a1.5 1.5 0 0 0 1.5-1.5v-7M6.5 8.5h3'/></svg>",
    "trash": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M2.5 4h11M6 4V2.5h4V4m-5.5 0l.6 9.2A1.2 1.2 0 0 0 6.3 14.3h3.4a1.2 1.2 0 0 0 1.2-1.1L11.5 4'/></svg>",
    "plus": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.6'><path d='M8 3v10M3 8h10'/></svg>",
    "spark": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M8 1.8l1.3 3.9L13.2 7 9.3 8.3 8 12.2 6.7 8.3 2.8 7l3.9-1.3L8 1.8z'/></svg>",
    "zip": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M8 2.5v7.5m0 0l-2.8-2.8M8 10l2.8-2.8M3 12.5h10'/></svg>",
    "stats": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M3 13V8m5 5V3m5 10V6'/></svg>",
    "menu": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.5'><path d='M2.5 4.2h11M2.5 8h11M2.5 11.8h11'/></svg>",
    "search": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><circle cx='7' cy='7' r='4.5'/><path d='M10.5 10.5L14 14'/></svg>",
    "table": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><rect x='2' y='2.5' width='12' height='11' rx='1.2'/><path d='M2 6h12M6.5 6v7.5'/></svg>",
    "grid": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><rect x='2' y='2' width='5' height='5' rx='1'/><rect x='9' y='2' width='5' height='5' rx='1'/><rect x='2' y='9' width='5' height='5' rx='1'/><rect x='9' y='9' width='5' height='5' rx='1'/></svg>",
    "copy": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><rect x='5.5' y='5.5' width='8' height='8' rx='1.2'/><path d='M10.5 5.5V3.7A1.2 1.2 0 0 0 9.3 2.5H3.7A1.2 1.2 0 0 0 2.5 3.7v5.6a1.2 1.2 0 0 0 1.2 1.2h1.8'/></svg>",
    "restore": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M3.2 6.5A5.2 5.2 0 1 1 4.4 11.7M3 3v3.8h3.8'/></svg>",
    "close": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.5'><path d='M4 4l8 8M12 4l-8 8'/></svg>",
    "clock": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><circle cx='8' cy='8' r='5.8'/><path d='M8 4.8V8l2.2 1.5'/></svg>",
    "tag": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M2.5 8.3V3.7A1.2 1.2 0 0 1 3.7 2.5h4.6l5.2 5.2a1.2 1.2 0 0 1 0 1.7l-4.1 4.1a1.2 1.2 0 0 1-1.7 0L2.5 8.3z'/><circle cx='5.5' cy='5.5' r='0.9' fill='currentColor'/></svg>",
    "file": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.4'><path d='M4 2.2h5.2L12.8 5.8v8a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V3.2a1 1 0 0 1 1-1z'/><path d='M9 2.2V6h3.8'/></svg>",
    "back": "<svg class='ico' viewBox='0 0 16 16' fill='none' stroke='currentColor' stroke-width='1.5'><path d='M10 3.5L5.5 8l4.5 4.5'/></svg>",
}


def theme_selector_html(active_theme: str) -> str:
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


CSS = """
:root,
html[data-theme="win11"],
html[data-theme="win11-auto"] {
  --font: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif;
  --bg: #f3f3f3;
  --bg-grad: radial-gradient(circle at 12% 0%, #e7f0fb 0%, #f3f3f3 46%, #efefef 100%);
  --sidebar-bg: rgba(247, 249, 252, 0.84);
  --surface: rgba(255, 255, 255, 0.88);
  --surface-solid: #ffffff;
  --surface-hover: #f7f8fa;
  --control-bg: rgba(255, 255, 255, 0.94);
  --control-hover: #f3f5f8;
  --border: rgba(0, 0, 0, 0.08);
  --border-strong: rgba(0, 0, 0, 0.16);
  --text: #1a1a1a;
  --text-muted: #5d5d5d;
  --accent: #0067c0;
  --accent-hover: #1975c5;
  --accent-text: #ffffff;
  --accent-soft: rgba(0, 103, 192, 0.10);
  --danger: #c42b1c;
  --danger-soft: rgba(196, 43, 28, 0.10);
  --warn: #c77700;
  --pill-bg: rgba(255, 255, 255, 0.92);
  --radius-lg: 10px;
  --radius-md: 6px;
  --radius-pill: 999px;
  --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.04), 0 2px 8px rgba(0, 0, 0, 0.04);
  --shadow-md: 0 6px 20px rgba(0, 0, 0, 0.09);
  --shadow-lg: 0 12px 36px rgba(0, 0, 0, 0.16);
  --input-bottom: 2px solid rgba(0, 0, 0, 0.35);
  --backdrop: blur(18px);
}

@media (prefers-color-scheme: dark) {
  html[data-theme="win11-auto"] {
    --bg: #202020;
    --bg-grad: radial-gradient(circle at 15% 0%, #273242 0%, #202020 50%, #1c1c1c 100%);
    --sidebar-bg: rgba(34, 34, 34, 0.88);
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
    --danger: #ff7b72;
    --danger-soft: rgba(255, 123, 114, 0.15);
    --warn: #f2b84b;
    --pill-bg: rgba(52, 52, 52, 0.92);
    --shadow-sm: 0 2px 8px rgba(0, 0, 0, 0.28);
    --shadow-md: 0 8px 22px rgba(0, 0, 0, 0.42);
    --shadow-lg: 0 16px 42px rgba(0, 0, 0, 0.56);
    --input-bottom: 2px solid rgba(255, 255, 255, 0.32);
  }
}

html[data-theme="win11-dark"] {
  --font: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif;
  --bg: #202020;
  --bg-grad: radial-gradient(circle at 15% 0%, #273242 0%, #202020 50%, #1c1c1c 100%);
  --sidebar-bg: rgba(34, 34, 34, 0.88);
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
  --danger: #ff7b72;
  --danger-soft: rgba(255, 123, 114, 0.15);
  --warn: #f2b84b;
  --pill-bg: rgba(52, 52, 52, 0.92);
  --radius-lg: 10px;
  --radius-md: 6px;
  --radius-pill: 999px;
  --shadow-sm: 0 2px 8px rgba(0, 0, 0, 0.28);
  --shadow-md: 0 8px 22px rgba(0, 0, 0, 0.42);
  --shadow-lg: 0 16px 42px rgba(0, 0, 0, 0.56);
  --input-bottom: 2px solid rgba(255, 255, 255, 0.32);
  --backdrop: blur(18px);
}

html[data-theme="paper"] {
  --font: "Segoe UI Variable", "Segoe UI", Georgia, serif;
  --bg: #f6f1e7;
  --bg-grad: linear-gradient(180deg, #f8f4ec 0%, #f2eadc 100%);
  --sidebar-bg: #faf5eb;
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
  --danger: #a62c2b;
  --danger-soft: rgba(166, 44, 43, 0.10);
  --warn: #9a6510;
  --pill-bg: #fffdf8;
  --radius-lg: 8px;
  --radius-md: 5px;
  --radius-pill: 999px;
  --shadow-sm: 0 1px 3px rgba(60, 40, 15, 0.06);
  --shadow-md: 0 4px 12px rgba(60, 40, 15, 0.08);
  --shadow-lg: 0 10px 28px rgba(60, 40, 15, 0.14);
  --input-bottom: 1px solid #c8b89f;
  --backdrop: none;
}

html[data-theme="emerald"] {
  --font: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, Arial, sans-serif;
  --bg: #eef5f2;
  --bg-grad: radial-gradient(circle at 12% 0%, #dff0ea 0%, #eef5f2 52%, #e9f2ee 100%);
  --sidebar-bg: rgba(242, 249, 246, 0.92);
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
  --danger: #b91c1c;
  --danger-soft: rgba(185, 28, 28, 0.10);
  --warn: #b45309;
  --pill-bg: #ffffff;
  --radius-lg: 10px;
  --radius-md: 6px;
  --radius-pill: 999px;
  --shadow-sm: 0 1px 3px rgba(15, 70, 60, 0.06);
  --shadow-md: 0 4px 14px rgba(15, 70, 60, 0.09);
  --shadow-lg: 0 12px 30px rgba(15, 70, 60, 0.15);
  --input-bottom: 2px solid #8db7ab;
  --backdrop: blur(14px);
}

html[data-theme="telegram"] {
  --font: system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
  --bg: var(--tg-theme-secondary-bg-color, #f1f4f8);
  --bg-grad: none;
  --sidebar-bg: var(--tg-theme-bg-color, #ffffff);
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
  --danger: #d93025;
  --danger-soft: rgba(217, 48, 37, 0.10);
  --warn: #d97706;
  --pill-bg: var(--tg-theme-bg-color, #ffffff);
  --radius-lg: 12px;
  --radius-md: 8px;
  --radius-pill: 999px;
  --shadow-sm: 0 1px 4px rgba(0, 0, 0, 0.06);
  --shadow-md: 0 4px 12px rgba(0, 0, 0, 0.08);
  --shadow-lg: 0 10px 28px rgba(0, 0, 0, 0.15);
  --input-bottom: 1px solid rgba(36, 129, 204, 0.35);
  --backdrop: none;
}

html[data-theme="strict"] {
  --font: system-ui, -apple-system, "Segoe UI", Arial, sans-serif;
  --bg: #ffffff;
  --bg-grad: none;
  --sidebar-bg: #ffffff;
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
  --danger: #000000;
  --danger-soft: #efefef;
  --warn: #000000;
  --pill-bg: #ffffff;
  --radius-lg: 0px;
  --radius-md: 0px;
  --radius-pill: 0px;
  --shadow-sm: none;
  --shadow-md: none;
  --shadow-lg: none;
  --input-bottom: 1px solid #000000;
  --backdrop: none;
}

* { box-sizing: border-box; }
.ico { width: 15px; height: 15px; flex-shrink: 0; vertical-align: -2px; }

body {
  font-family: var(--font);
  margin: 0;
  padding: 0;
  color: var(--text);
  background-color: var(--bg);
  background-image: var(--bg-grad);
  background-attachment: fixed;
  min-height: 100vh;
  line-height: 1.45;
  -webkit-font-smoothing: antialiased;
}

/* Windows 11 2-column NavigationView */
.app-shell {
  display: grid;
  grid-template-columns: 248px minmax(0, 1fr);
  min-height: 100vh;
}

.sidebar {
  position: sticky;
  top: 0;
  height: 100vh;
  overflow-y: auto;
  padding: 14px 10px 24px;
  background: var(--sidebar-bg);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.sidebar-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 8px;
}

.brand-icon {
  width: 34px;
  height: 34px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-md);
  background: var(--accent);
  color: var(--accent-text);
  font-size: 17px;
  flex-shrink: 0;
}

.sidebar-title { font-size: 16px; font-weight: 650; margin: 0; letter-spacing: -0.01em; }
.sidebar-sub { font-size: 11.5px; color: var(--text-muted); }

.nav-group { display: flex; flex-direction: column; gap: 2px; }
.nav-head {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--text-muted);
  padding: 6px 10px 4px;
}

.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px 7px 13px;
  border-radius: var(--radius-md);
  color: var(--text);
  text-decoration: none;
  font-size: 13.5px;
  transition: background 0.14s ease;
}

.nav-item:hover { background: var(--control-hover); }
.nav-item.active {
  background: var(--accent-soft);
  font-weight: 600;
  color: var(--accent);
}
.nav-item.active::before {
  content: "";
  position: absolute;
  left: 3px;
  top: 7px;
  bottom: 7px;
  width: 3px;
  border-radius: 3px;
  background: var(--accent);
}

.nav-left { display: flex; align-items: center; gap: 8px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.nav-cnt {
  font-size: 11.5px;
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  background: var(--control-bg);
  border: 1px solid var(--border);
  color: var(--text-muted);
  flex-shrink: 0;
}
.nav-item.active .nav-cnt { background: var(--accent); color: var(--accent-text); border-color: transparent; }

.main-area {
  padding: 14px 18px 80px;
  min-width: 0;
  max-width: 1380px;
  width: 100%;
  margin: 0 auto;
}

.wrap { max-width: 1120px; margin: 0 auto; padding: 16px 14px 40px; }

.topbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 11px 14px;
  margin-bottom: 12px;
  background: var(--surface);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
}

.brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
.brand h1 { font-size: 18.5px; font-weight: 600; margin: 0; letter-spacing: -0.01em; word-break: break-word; }

.badge-count {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  margin-left: 8px;
  font-size: 12.5px;
  font-weight: 600;
  border-radius: var(--radius-pill);
  background: var(--accent-soft);
  color: var(--accent);
  vertical-align: middle;
}

.topbar-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; }
.menu-btn { display: none; }

.theme-picker {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 6px 2px 9px;
  background: var(--control-bg);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-md);
  font-size: 12.5px;
  color: var(--text-muted);
}

.theme-picker select {
  border: none;
  border-bottom: none;
  background: transparent;
  padding: 4px 2px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--text);
  box-shadow: none;
}
.theme-picker select:focus { outline: none; border-bottom: none; }

.segmented {
  display: inline-flex;
  padding: 2px;
  background: var(--control-bg);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  gap: 2px;
}

.segmented a, .segmented button {
  padding: 5px 10px;
  font-size: 12.5px;
  font-weight: 500;
  text-decoration: none;
  color: var(--text-muted);
  border: none;
  background: transparent;
  border-radius: calc(var(--radius-md) - 2px);
  cursor: pointer;
}
.segmented a:hover, .segmented button:hover { color: var(--text); background: var(--control-hover); }
.segmented a.active, .segmented button.active { background: var(--accent); color: var(--accent-text); }

.surface {
  background: var(--surface);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 13px 15px;
  margin-bottom: 12px;
}

form.filters, .actions-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }

input, select, textarea, button, .btn {
  font: 13.5px var(--font);
  padding: 7px 10px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-md);
  background: var(--control-bg);
  color: var(--text);
  text-decoration: none;
  transition: background 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
}

input[type="text"], input[type="password"], input[type="url"], input[type="date"], select, textarea {
  border-bottom: var(--input-bottom);
}

input:focus, select:focus, textarea:focus {
  outline: none;
  border-color: var(--accent);
  border-bottom: 2px solid var(--accent);
}

.search-wrap {
  position: relative;
  flex: 1 1 240px;
  min-width: 180px;
  display: flex;
  align-items: center;
}
.search-wrap .ico { position: absolute; left: 10px; color: var(--text-muted); pointer-events: none; }
.search-wrap input { width: 100%; padding-left: 31px; padding-right: 46px; }
.kbd-hint {
  position: absolute;
  right: 8px;
  font-size: 11px;
  padding: 1px 5px;
  border: 1px solid var(--border-strong);
  border-radius: 4px;
  color: var(--text-muted);
  pointer-events: none;
}

button, .btn {
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
  white-space: nowrap;
}
button:hover, .btn:hover { background: var(--control-hover); border-color: var(--border-strong); }

.btn-primary, button[type="submit"].btn-primary {
  background: var(--accent);
  color: var(--accent-text);
  border-color: var(--accent);
}
.btn-primary:hover, button[type="submit"].btn-primary:hover {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}

.btn-danger { color: var(--danger); border-color: var(--border-strong); }
.btn-danger:hover { background: var(--danger-soft); border-color: var(--danger); }

.icon-btn {
  padding: 5px 7px;
  border-radius: var(--radius-md);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-muted);
}
.icon-btn:hover { background: var(--control-hover); color: var(--text); border-color: var(--border); }
.icon-btn.fav-on { color: var(--warn); }

.tags-bar { margin-top: 10px; display: flex; flex-wrap: wrap; gap: 6px; font-size: 12.5px; }
.tag-pill {
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-pill);
  padding: 2px 9px;
  text-decoration: none;
  color: var(--text);
  background: var(--pill-bg);
  font-size: 12px;
  transition: all 0.14s ease;
}
.tag-pill:hover { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); }
.tag-pill.active { background: var(--accent); border-color: var(--accent); color: var(--accent-text); }

/* Единый строгий стиль всех таблиц: без заливки, чёрный текст #000000, тонкие сплошные чёрные границы */
.table-card {
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 12px;
  overflow-x: auto;
}
table.strict {
  width: 100%;
  border-collapse: collapse;
  background: transparent;
  color: #000000;
  font-size: 13.5px;
}
table.strict th, table.strict td {
  border: 1px solid #000000;
  padding: 7px 9px;
  text-align: left;
  vertical-align: top;
  color: #000000;
  background: transparent;
}
table.strict th { font-weight: 600; }
table.strict a { color: #000000; text-decoration: underline; text-underline-offset: 2px; }
table.strict .sub { color: #000000; }
table.strict .row-actions { display: flex; gap: 3px; flex-wrap: nowrap; }
table.strict .row-act {
  padding: 2px 5px;
  font-size: 12px;
  border: 1px solid #000000;
  border-radius: 3px;
  background: transparent;
  color: #000000;
  cursor: pointer;
}
table.strict .row-act:hover { text-decoration: underline; }
table.strict mark { background: #fff0a8; color: #000000; padding: 0 2px; }

/* Галерея с 3 плотностями */
.gallery { display: grid; grid-template-columns: repeat(auto-fill, minmax(245px, 1fr)); gap: 13px; }
.gallery.density-large { grid-template-columns: repeat(auto-fill, minmax(310px, 1fr)); }
.gallery.density-compact { grid-template-columns: repeat(auto-fill, minmax(185px, 1fr)); gap: 10px; }

.card {
  position: relative;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 11px;
  background: var(--surface);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  color: var(--text);
  box-shadow: var(--shadow-sm);
  transition: transform 0.15s ease, box-shadow 0.15s ease, border-color 0.15s ease;
}
.card:hover { transform: translateY(-2px); box-shadow: var(--shadow-md); border-color: var(--border-strong); }
.card img.thumb {
  width: 100%;
  height: 160px;
  object-fit: cover;
  display: block;
  margin-bottom: 9px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
}
.card-placeholder {
  width: 100%;
  height: 112px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  margin-bottom: 9px;
  border-radius: var(--radius-md);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 26px;
}
.ext-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.04em;
  background: var(--accent);
  color: var(--accent-text);
}
.card-hover-bar {
  position: absolute;
  top: 14px;
  right: 14px;
  display: flex;
  gap: 4px;
  padding: 3px;
  border-radius: var(--radius-md);
  background: var(--surface-solid);
  border: 1px solid var(--border-strong);
  box-shadow: var(--shadow-sm);
  opacity: 0;
  transition: opacity 0.14s ease;
}
.card:hover .card-hover-bar, .card:focus-within .card-hover-bar { opacity: 1; }
.card-check { position: absolute; top: 15px; left: 15px; width: 16px; height: 16px; accent-color: var(--accent); cursor: pointer; }
.card-title { font-weight: 600; font-size: 14px; margin-bottom: 4px; word-break: break-word; }
.card-title a { color: var(--text); text-decoration: none; }
.card-title a:hover { color: var(--accent); text-decoration: underline; }
.favicon { width: 14px; height: 14px; vertical-align: -2px; margin-right: 5px; border-radius: 2px; }
.sub { font-size: 12px; color: var(--text-muted); margin-top: 3px; word-break: break-word; }
mark { background: #fff0a8; color: #000000; border-radius: 2px; padding: 0 2px; }

/* Пустое состояние */
.empty-state {
  text-align: center;
  padding: 46px 20px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
}
.empty-state .empty-ico { font-size: 38px; margin-bottom: 10px; }
.empty-state h3 { margin: 0 0 6px; font-size: 17px; }
.empty-state p { margin: 0 0 16px; color: var(--text-muted); font-size: 13.5px; }

/* Пагинация */
.load-more-wrap { text-align: center; margin-top: 14px; }

/* Боковая шторка Quick Look */
.drawer-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.34);
  z-index: 90;
  display: none;
  justify-content: flex-end;
}
.drawer-backdrop.open { display: flex; }
.drawer {
  width: min(560px, 100vw);
  height: 100vh;
  overflow-y: auto;
  background: var(--surface-solid);
  border-left: 1px solid var(--border-strong);
  box-shadow: var(--shadow-lg);
  padding: 18px 20px 32px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.drawer-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.drawer-head h2 { margin: 0; font-size: 17px; word-break: break-word; }

/* Модальные окна (+ Добавить, Спросить ИИ) */
.modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.38);
  z-index: 100;
  display: none;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.modal-backdrop.open { display: flex; }
.modal {
  width: min(540px, 100%);
  max-height: 90vh;
  overflow-y: auto;
  background: var(--surface-solid);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  padding: 18px 20px;
}
.modal-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
.modal-head h2 { margin: 0; font-size: 17px; }
.field { display: flex; flex-direction: column; gap: 4px; margin-bottom: 10px; }
.field label { font-size: 12.5px; color: var(--text-muted); font-weight: 500; }
.dropzone {
  border: 2px dashed var(--border-strong);
  border-radius: var(--radius-md);
  padding: 18px;
  text-align: center;
  color: var(--text-muted);
  cursor: pointer;
  background: var(--accent-soft);
  transition: border-color 0.14s ease;
}
.dropzone.dragover { border-color: var(--accent); color: var(--accent); }

/* Глобальный оверлей Drag & Drop */
.global-drop {
  position: fixed;
  inset: 12px;
  z-index: 120;
  display: none;
  align-items: center;
  justify-content: center;
  background: rgba(0, 103, 192, 0.14);
  backdrop-filter: blur(8px);
  border: 3px dashed var(--accent);
  border-radius: var(--radius-lg);
  font-size: 20px;
  font-weight: 600;
  color: var(--accent);
  pointer-events: none;
}
.global-drop.show { display: flex; }

/* Плавающая панель массовых действий */
.bulk-bar {
  position: fixed;
  left: 50%;
  bottom: 18px;
  transform: translateX(-50%);
  z-index: 80;
  display: none;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 9px 14px;
  background: var(--surface-solid);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
}
.bulk-bar.show { display: flex; }

/* Toast-уведомления Windows 11 */
.toast-host {
  position: fixed;
  right: 18px;
  bottom: 18px;
  z-index: 150;
  display: flex;
  flex-direction: column;
  gap: 8px;
  pointer-events: none;
}
.toast {
  padding: 10px 14px;
  border-radius: var(--radius-md);
  background: var(--surface-solid);
  color: var(--text);
  border: 1px solid var(--border-strong);
  border-left: 3px solid var(--accent);
  box-shadow: var(--shadow-md);
  font-size: 13.5px;
  pointer-events: auto;
  animation: toastIn 0.18s ease;
}
@keyframes toastIn { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }

/* Карточка материала и Reader Mode */
.callout {
  margin: 10px 0 0;
  padding: 11px 13px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  background: var(--accent-soft);
  color: var(--text);
  font-size: 13.5px;
}
.media-box { margin: 10px 0; }
.preview-img { max-width: 100%; max-height: 520px; border-radius: var(--radius-md); border: 1px solid var(--border); display: block; }
.pdf-frame { width: 100%; height: 560px; border: 1px solid var(--border); border-radius: var(--radius-md); background: #ffffff; }
.media-player { width: 100%; max-height: 460px; border-radius: var(--radius-md); }
pre.content {
  white-space: pre-wrap;
  word-break: break-word;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 14px;
  background: var(--surface-solid);
  color: var(--text);
  font: 14px/1.6 var(--font);
  margin: 8px 0 0;
}
.reader-mode pre.content {
  max-width: 680px;
  margin: 12px auto 0;
  font-size: 16px;
  line-height: 1.75;
  padding: 22px 26px;
}

/* Статистика */
.kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 14px; }
.kpi {
  padding: 14px 16px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
}
.kpi .kpi-val { font-size: 24px; font-weight: 700; color: var(--accent); }
.kpi .kpi-lbl { font-size: 12.5px; color: var(--text-muted); margin-top: 2px; }
.bar-chart { display: flex; align-items: flex-end; gap: 6px; height: 130px; padding: 12px 6px 4px; }
.bar-col { flex: 1; display: flex; flex-direction: column; align-items: center; gap: 4px; min-width: 18px; }
.bar-fill { width: 100%; max-width: 28px; border-radius: 4px 4px 0 0; background: var(--accent); min-height: 4px; }
.bar-lbl { font-size: 10.5px; color: var(--text-muted); }

/* Страница входа */
.login-card {
  max-width: 470px;
  margin: 56px auto 0;
  padding: 24px;
  background: var(--surface);
  backdrop-filter: var(--backdrop);
  -webkit-backdrop-filter: var(--backdrop);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-md);
}
.login-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 14px; }
.login-card h1 { font-size: 19px; margin: 0; }
.login-card p { margin: 0 0 14px; color: var(--text-muted); font-size: 13.5px; }
code { padding: 1px 6px; border-radius: 4px; background: var(--accent-soft); color: var(--accent); font-size: 13px; }
h3.sec-title { margin: 14px 0 8px; font-size: 15px; font-weight: 600; }

/* Мобильный режим / Telegram Mini App */
.sidebar-backdrop { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.35); z-index: 60; }
@media (max-width: 920px) {
  .app-shell { grid-template-columns: 1fr; }
  .sidebar {
    position: fixed;
    left: 0;
    top: 0;
    bottom: 0;
    width: 268px;
    z-index: 70;
    transform: translateX(-105%);
    transition: transform 0.2s ease;
    box-shadow: var(--shadow-lg);
  }
  .sidebar.open { transform: translateX(0); }
  .sidebar-backdrop.open { display: block; }
  .menu-btn { display: inline-flex; }
  .main-area { padding: 10px 10px 80px; }
  .topbar { padding: 10px 11px; }
  .brand h1 { font-size: 16.5px; }
  .table-card { padding: 8px; }
  table.strict { font-size: 12.5px; }
  table.strict th, table.strict td { padding: 5px 6px; }
}
"""

THEME_HEAD_SCRIPT = (
    "<script>"
    "(function(){"
    "var valid={'win11':1,'win11-auto':1,'win11-dark':1,'paper':1,'emerald':1,'telegram':1,'strict':1};"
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
    "function syncTgHeader(){"
    "try{if(window.Telegram&&Telegram.WebApp){"
    "Telegram.WebApp.ready();Telegram.WebApp.expand();"
    "var bg=getComputedStyle(document.body).backgroundColor;"
    "if(bg&&Telegram.WebApp.setHeaderColor){"
    "var m=bg.match(/\\d+/g);if(m&&m.length>=3){"
    "var hex='#'+m.slice(0,3).map(function(x){return ('0'+parseInt(x,10).toString(16)).slice(-2);}).join('');"
    "Telegram.WebApp.setHeaderColor(hex);}}}}catch(e){}}"
    "var sel=document.getElementById('themeSelect');"
    "if(sel){"
    "var cur=document.documentElement.dataset.theme||'win11';"
    "sel.value=cur;"
    "sel.addEventListener('change',function(){"
    "var v=sel.value||'win11';"
    "document.documentElement.dataset.theme=v;"
    "try{localStorage.setItem('kopilka_theme',v);}catch(e){}"
    "document.cookie='kopilka_theme='+encodeURIComponent(v)+'; path=/; max-age=31536000; SameSite=Lax';"
    "syncTgHeader();"
    "});}"
    "syncTgHeader();"
    "})();"
    "</script>"
)

APP_CLIENT_JS = r"""
<script>
(function(){
  const state = window.KOPILKA_STATE || {};
  const selectedIds = new Set();
  let searchTimer = null;

  function toast(msg) {
    let host = document.getElementById('toastHost');
    if (!host) {
      host = document.createElement('div');
      host.id = 'toastHost';
      host.className = 'toast-host';
      document.body.appendChild(host);
    }
    const el = document.createElement('div');
    el.className = 'toast';
    el.textContent = msg;
    host.appendChild(el);
    setTimeout(() => { el.style.opacity = '0'; setTimeout(() => el.remove(), 220); }, 2800);
  }
  window.kopilkaToast = toast;

  async function api(url, opts) {
    const res = await fetch(url, Object.assign({ credentials: 'same-origin' }, opts || {}));
    const ct = res.headers.get('content-type') || '';
    const data = ct.includes('application/json') ? await res.json() : await res.text();
    if (!res.ok) throw new Error((data && data.error) || data || ('HTTP ' + res.status));
    return data;
  }

  // Мобильная боковая панель
  const sb = document.getElementById('sidebar');
  const sbb = document.getElementById('sidebarBackdrop');
  const mbtn = document.getElementById('menuToggleBtn');
  if (mbtn && sb && sbb) {
    mbtn.addEventListener('click', () => { sb.classList.toggle('open'); sbb.classList.toggle('open'); });
    sbb.addEventListener('click', () => { sb.classList.remove('open'); sbb.classList.remove('open'); });
  }

  // Массовый выбор чекбоксами
  function updateBulkBar() {
    const bar = document.getElementById('bulkBar');
    const cnt = document.getElementById('bulkCount');
    if (!bar || !cnt) return;
    cnt.textContent = String(selectedIds.size);
    bar.classList.toggle('show', selectedIds.size > 0);
  }

  document.addEventListener('change', (e) => {
    const t = e.target;
    if (t && t.classList && t.classList.contains('item-chk')) {
      const id = Number(t.dataset.id);
      if (t.checked) selectedIds.add(id); else selectedIds.delete(id);
      updateBulkBar();
    } else if (t && t.id === 'checkAll') {
      document.querySelectorAll('.item-chk').forEach(cb => {
        cb.checked = t.checked;
        const id = Number(cb.dataset.id);
        if (t.checked) selectedIds.add(id); else selectedIds.delete(id);
      });
      updateBulkBar();
    }
  });

  window.runBulk = async function(action) {
    const ids = Array.from(selectedIds);
    if (!ids.length) return;
    if (action === 'zip') {
      location.href = '/export.zip?ids=' + ids.join(',');
      return;
    }
    let value = null;
    if (action === 'tag') {
      value = prompt('Введите тег(и), например: #работа #важно');
      if (!value) return;
    }
    if (action === 'delete' && !confirm('Удалить выбранные материалы навсегда (' + ids.length + ')?')) return;
    try {
      await api('/api/bulk', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids, action, value })
      });
      toast('Готово (' + ids.length + ')');
      setTimeout(() => location.reload(), 350);
    } catch (err) { toast('Ошибка: ' + err.message); }
  };

  window.clearBulk = function() {
    selectedIds.clear();
    document.querySelectorAll('.item-chk, #checkAll').forEach(cb => cb.checked = false);
    updateBulkBar();
  };

  // Быстрые действия по одному элементу
  window.itemAction = async function(id, action, btn) {
    if (action === 'delete' && !confirm('Удалить материал #' + id + ' навсегда?')) return;
    try {
      const r = await api('/api/items/' + id + '/action', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action })
      });
      if (action === 'favorite') {
        toast(r.is_favorite ? 'Добавлено в избранное' : 'Убрано из избранного');
        if (btn) btn.classList.toggle('fav-on', !!r.is_favorite);
      } else if (action === 'archive') {
        toast(r.is_archived ? 'Перенесено в архив' : 'Возвращено во входящие');
        setTimeout(() => location.reload(), 300);
      } else if (action === 'trash') {
        toast('Перемещено в корзину');
        setTimeout(() => location.reload(), 300);
      } else if (action === 'restore') {
        toast('Восстановлено из корзины');
        setTimeout(() => location.reload(), 300);
      } else if (action === 'delete') {
        toast('Удалено навсегда');
        setTimeout(() => location.reload(), 300);
      } else if (action === 'autotag') {
        toast(r.tags ? ('Теги: ' + r.tags) : 'Новые теги не найдены');
        setTimeout(() => location.reload(), 450);
      }
    } catch (err) { toast('Ошибка: ' + err.message); }
  };

  window.copyText = function(txt, label) {
    navigator.clipboard.writeText(txt).then(() => toast(label || 'Скопировано')).catch(() => toast('Не удалось скопировать'));
  };

  window.emptyTrash = async function() {
    if (!confirm('Очистить всю корзину безвозвратно?')) return;
    try {
      const r = await api('/api/trash/empty', { method: 'POST' });
      toast('Корзина очищена (' + r.deleted + ')');
      setTimeout(() => location.reload(), 350);
    } catch (err) { toast('Ошибка: ' + err.message); }
  };

  // Плотность карточек галереи
  window.setDensity = function(d) {
    const g = document.getElementById('galleryGrid');
    if (!g) return;
    g.classList.remove('density-large', 'density-compact');
    if (d === 'large') g.classList.add('density-large');
    if (d === 'compact') g.classList.add('density-compact');
    try { localStorage.setItem('kopilka_density', d); } catch (e) {}
    document.querySelectorAll('[data-density]').forEach(b => b.classList.toggle('active', b.dataset.density === d));
  };
  try {
    const savedD = localStorage.getItem('kopilka_density');
    if (savedD && document.getElementById('galleryGrid')) window.setDensity(savedD);
  } catch (e) {}

  // Боковая шторка быстрого предпросмотра (Quick Look)
  function esc(s) {
    return String(s || '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  window.openQuickLook = async function(id) {
    const bd = document.getElementById('drawerBackdrop');
    const body = document.getElementById('drawerBody');
    const title = document.getElementById('drawerTitle');
    if (!bd || !body) { location.href = '/item/' + id; return; }
    title.textContent = 'Загрузка #' + id + '...';
    body.innerHTML = '<div class="sub">Загружаем материал...</div>';
    bd.classList.add('open');
    try {
      const it = await api('/api/items/' + id);
      title.textContent = (it.name || it.url || ('Материал #' + it.id));
      let media = '';
      if (it.file_exists) {
        const ext = (it.ext || '').toLowerCase();
        if (it.category === 'images') {
          media = '<div class="media-box"><img class="preview-img" src="/file/' + it.id + '" alt=""></div>';
        } else if (ext === '.pdf') {
          media = '<div class="media-box"><iframe class="pdf-frame" src="/file/' + it.id + '"></iframe></div>';
        } else if (['.mp3','.ogg','.oga','.wav','.m4a','.flac','.opus'].includes(ext) || it.tg_type === 'voice') {
          media = '<div class="media-box"><audio class="media-player" controls src="/file/' + it.id + '"></audio></div>';
        } else if (['.mp4','.webm','.mov','.mkv'].includes(ext) || it.tg_type === 'video_note') {
          media = '<div class="media-box"><video class="media-player" controls src="/file/' + it.id + '"></video></div>';
        }
      }
      const catOpts = (state.categories || []).map(c =>
        '<option value="' + esc(c[0]) + '"' + (c[0] === it.category ? ' selected' : '') + '>' + esc(c[2] + ' ' + c[1]) + '</option>'
      ).join('');
      const fullText = it.extracted_text || it.text || '';
      const sumHtml = it.summary ? '<div class="callout"><b>Кратко:</b> ' + esc(it.summary) + '</div>' : '';
      const actionsHtml =
        '<div class="actions-row">' +
        '<a class="btn btn-primary" href="/item/' + it.id + '">Полная карточка</a>' +
        (it.url ? '<a class="btn" href="' + esc(it.url) + '" target="_blank" rel="noopener">Оригинал</a>' : '') +
        (it.file_exists ? '<a class="btn" href="/file/' + it.id + '?dl=1">Скачать</a>' : '') +
        '<button type="button" class="btn" onclick="itemAction(' + it.id + ',\'favorite\',this)">' + (it.is_favorite ? '★ В избранном' : '☆ Избранное') + '</button>' +
        '<button type="button" class="btn" onclick="itemAction(' + it.id + ',\'archive\')">' + (it.is_archived ? 'Вернуть в Inbox' : 'В архив') + '</button>' +
        '<button type="button" class="btn" onclick="itemAction(' + it.id + ',\'autotag\')">ИИ-теги</button>' +
        '<button type="button" class="btn btn-danger" onclick="itemAction(' + it.id + ',\'trash\')">В корзину</button>' +
        '</div>';
      const editForm =
        '<form id="qlEditForm" class="surface" style="margin:6px 0 0">' +
        '<div class="field"><label>Название</label><input name="name" type="text" value="' + esc(it.name || '') + '"></div>' +
        '<div class="field"><label>Теги (#тег1 #тег2)</label><input name="tags" type="text" value="' + esc(it.tags || '') + '"></div>' +
        '<div class="field"><label>Категория</label><select name="category">' + catOpts + '</select></div>' +
        '<button type="submit" class="btn-primary">Сохранить изменения</button></form>';
      const textBlock = fullText
        ? '<h3 class="sec-title">Текст / расшифровка</h3><pre class="content" style="max-height:280px;overflow:auto">' + esc(fullText) + '</pre>'
        : '';
      body.innerHTML = actionsHtml + sumHtml + media + editForm + textBlock;
      document.getElementById('qlEditForm').addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const fd = new FormData(ev.target);
        try {
          await api('/api/items/' + it.id, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: fd.get('name'), tags: fd.get('tags'), category: fd.get('category') })
          });
          toast('Изменения сохранены');
          setTimeout(() => location.reload(), 350);
        } catch (err) { toast('Ошибка: ' + err.message); }
      });
    } catch (err) {
      body.innerHTML = '<div class="sub">Не удалось загрузить: ' + esc(err.message) + '</div>';
    }
  };

  window.closeQuickLook = function() {
    const bd = document.getElementById('drawerBackdrop');
    if (bd) bd.classList.remove('open');
  };

  // Модалка «+ Добавить»
  window.openUploadModal = function() {
    const m = document.getElementById('uploadModal');
    if (m) m.classList.add('open');
  };
  window.closeUploadModal = function() {
    const m = document.getElementById('uploadModal');
    if (m) m.classList.remove('open');
  };

  async function sendUpload(fd) {
    try {
      const r = await api('/api/upload', { method: 'POST', body: fd });
      toast('Сохранено в Копилку (#' + r.id + ')');
      closeUploadModal();
      setTimeout(() => location.reload(), 350);
    } catch (err) { toast('Ошибка загрузки: ' + err.message); }
  }

  const upForm = document.getElementById('uploadForm');
  if (upForm) {
    upForm.addEventListener('submit', (e) => {
      e.preventDefault();
      sendUpload(new FormData(upForm));
    });
  }

  // Глобальный Drag & Drop и вставка скриншотов Ctrl+V
  let dragDepth = 0;
  const gDrop = document.getElementById('globalDrop');
  if (gDrop) {
    window.addEventListener('dragenter', (e) => { e.preventDefault(); dragDepth++; gDrop.classList.add('show'); });
    window.addEventListener('dragleave', () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) gDrop.classList.remove('show'); });
    window.addEventListener('dragover', (e) => e.preventDefault());
    window.addEventListener('drop', (e) => {
      e.preventDefault();
      dragDepth = 0;
      gDrop.classList.remove('show');
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length) {
        const fd = new FormData();
        fd.append('file', files[0]);
        sendUpload(fd);
      }
    });
  }

  window.addEventListener('paste', (e) => {
    const tag = (document.activeElement && document.activeElement.tagName) || '';
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return;
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    for (const it of items) {
      if (it.kind === 'file') {
        const f = it.getAsFile();
        if (f) {
          const fd = new FormData();
          fd.append('file', f, f.name || ('screenshot_' + Date.now() + '.png'));
          toast('Загружаем файл из буфера...');
          sendUpload(fd);
          return;
        }
      }
    }
  });

  // Модалка «Спросить Копилку» (AI RAG)
  window.openAskModal = function() {
    const m = document.getElementById('askModal');
    if (m) { m.classList.add('open'); const inp = document.getElementById('askInput'); if (inp) inp.focus(); }
  };
  window.closeAskModal = function() {
    const m = document.getElementById('askModal');
    if (m) m.classList.remove('open');
  };
  const askForm = document.getElementById('askForm');
  if (askForm) {
    askForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const q = document.getElementById('askInput').value.trim();
      const out = document.getElementById('askResult');
      if (!q) return;
      out.innerHTML = '<div class="sub">Ищу по базе и формирую ответ...</div>';
      try {
        const r = await api('/api/ask', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ question: q })
        });
        const refs = (r.sources || []).map(s => '<a class="tag-pill" href="/item/' + s.id + '">#' + s.id + ' ' + esc(s.title) + '</a>').join(' ');
        out.innerHTML = '<pre class="content">' + esc(r.answer) + '</pre>' + (refs ? '<div class="tags-bar">' + refs + '</div>' : '');
      } catch (err) {
        out.innerHTML = '<div class="sub">Ошибка: ' + esc(err.message) + '</div>';
      }
    });
  }

  // Живой поиск с debounce + горячие клавиши (/ , Ctrl+K , N , Esc)
  const qInput = document.getElementById('searchInput');
  const filterForm = document.getElementById('filterForm');
  if (qInput && filterForm) {
    qInput.addEventListener('input', () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { filterForm.submit(); }, 550);
    });
  }

  document.addEventListener('keydown', (e) => {
    const tag = (document.activeElement && document.activeElement.tagName) || '';
    const inField = ['INPUT', 'TEXTAREA', 'SELECT'].includes(tag);
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (qInput) { qInput.focus(); qInput.select(); }
    } else if (e.key === '/' && !inField) {
      e.preventDefault();
      if (qInput) { qInput.focus(); qInput.select(); }
    } else if (e.key.toLowerCase() === 'n' && !inField && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      openUploadModal();
    } else if (e.key === 'Escape') {
      closeQuickLook();
      closeUploadModal();
      closeAskModal();
    }
  });

  // Режим чистого чтения (Reader Mode) на странице /item/{id}
  window.toggleReaderMode = function() {
    document.body.classList.toggle('reader-mode');
    const on = document.body.classList.contains('reader-mode');
    toast(on ? 'Режим чистого чтения включён' : 'Обычный режим');
  };
})();
</script>
"""
