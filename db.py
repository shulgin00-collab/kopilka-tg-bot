"""Хранилище метаданных (SQLite + полнотекстовый индекс FTS5 + напоминания)."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

TAG_RE = re.compile(r"(?:^|(?<=[\s,;(\[«\"']))#([a-zA-Zа-яА-ЯёЁ][\w\-]{0,39})", flags=re.UNICODE)


def normalize_url(url: str) -> str:
    """Нормализует URL для дедупликации (регистр схемы/хоста, завершающий '/')."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/") if parts.path and parts.path != "/" else ("" if parts.path == "/" else parts.path)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, parts.fragment))


def extract_tags(text: str | None) -> list[str]:
    """Извлекает хештеги вида #тег из текста (игнорируя якоря внутри URL и числа #123)."""
    if not text:
        return []
    seen: list[str] = []
    for m in TAG_RE.finditer(text):
        tag = f"#{m.group(1).lower()}"
        if tag not in seen:
            seen.append(tag)
    return seen


def normalize_tags(tags: list[str] | str | None) -> str | None:
    """Приводит набор тегов к канонической строке '#тег1 #тег2' или None."""
    if not tags:
        return None
    tokens = re.split(r"[\s,;]+", tags.strip()) if isinstance(tags, str) else [str(x) for x in tags]
    raw: list[str] = []
    for tok in tokens:
        tok = tok.strip().lstrip("#").lower()
        if tok and re.match(r"^[a-zA-Zа-яА-ЯёЁ][\w\-]{0,39}$", tok):
            t = f"#{tok}"
            if t not in raw:
                raw.append(t)
    return " ".join(raw) if raw else None


SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL,
    kind            TEXT    NOT NULL,          -- file | link | note
    category        TEXT    NOT NULL,
    name            TEXT,
    path            TEXT,                      -- путь на диске (NULL, если файл не скачан)
    url             TEXT,
    text            TEXT,
    size            INTEGER DEFAULT 0,
    folder          TEXT,                      -- имя «папки» для файлов из распакованного архива
    tg_file_id      TEXT,
    file_unique_id  TEXT,
    tg_type         TEXT,                      -- document | photo | video | audio | voice | video_note | animation
    tags            TEXT,                      -- '#тег1 #тег2'
    source          TEXT,                      -- источник пересылки (канал/автор)
    source_url      TEXT,                      -- прямая ссылка на оригинал поста
    extracted_text  TEXT,                      -- текст статьи / PDF / DOCX / XLSX / OCR / расшифровка речи
    summary         TEXT,                      -- краткая выжимка (ИИ или автоаннотация)
    cloud_url       TEXT,                      -- ссылка на файл в облаке
    is_favorite     INTEGER NOT NULL DEFAULT 0,-- 1 = Избранное
    is_archived     INTEGER NOT NULL DEFAULT 0,-- 1 = Прочитано / Архив
    is_pinned       INTEGER NOT NULL DEFAULT 0,-- 1 = Закреплено сверху
    is_vault        INTEGER NOT NULL DEFAULT 0,-- 1 = Скрыто в Сейфе под PIN
    collection      TEXT,                      -- пользовательская коллекция / проект
    note            TEXT,                      -- личные заметки к материалу
    og_image        TEXT,                      -- URL обложки OpenGraph
    read_minutes    INTEGER DEFAULT 0,         -- примерное время чтения в минутах
    embedding       TEXT,                      -- JSON-вектор для семантического поиска
    deleted_at      TEXT,                      -- NULL = активен, иначе время переноса в корзину
    created_at      TEXT    NOT NULL,          -- локальное время 'YYYY-MM-DD HH:MM:SS'
    day             TEXT    NOT NULL           -- 'YYYY-MM-DD'
);
CREATE INDEX IF NOT EXISTS ix_items_user_day ON items(user_id, day);
CREATE INDEX IF NOT EXISTS ix_items_user_cat ON items(user_id, category);
CREATE INDEX IF NOT EXISTS ix_items_user_fuid ON items(user_id, file_unique_id);

CREATE TABLE IF NOT EXISTS users (
    user_id         INTEGER PRIMARY KEY,
    email           TEXT,
    digest_time     TEXT,
    last_digest_id  INTEGER DEFAULT 0,
    vault_pin_hash  TEXT
);

CREATE TABLE IF NOT EXISTS reminders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    item_id     INTEGER NOT NULL,
    remind_at   TEXT    NOT NULL,              -- локальное время 'YYYY-MM-DD HH:MM:SS'
    sent        INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_reminders_pending ON reminders(sent, remind_at);

CREATE TABLE IF NOT EXISTS highlights (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    item_id     INTEGER NOT NULL,
    quote       TEXT    NOT NULL,
    color       TEXT    NOT NULL DEFAULT 'yellow',
    comment     TEXT,
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_highlights_item ON highlights(user_id, item_id);

CREATE TABLE IF NOT EXISTS rules (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    name           TEXT    NOT NULL,
    match_field    TEXT    NOT NULL DEFAULT 'any',
    match_pattern  TEXT    NOT NULL,
    set_category   TEXT,
    add_tags       TEXT,
    set_collection TEXT,
    set_favorite   INTEGER NOT NULL DEFAULT 0,
    enabled        INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS shares (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    item_id     INTEGER NOT NULL,
    expires_at  TEXT,
    created_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS share_bundles (
    token         TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL,
    title         TEXT    NOT NULL,
    item_ids_json TEXT    NOT NULL,
    expires_at    TEXT,
    created_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS rss_feeds (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    url          TEXT    NOT NULL,
    title        TEXT,
    last_guid    TEXT,
    last_checked TEXT,
    enabled      INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS cloud_targets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    provider      TEXT    NOT NULL,          -- gdrive | mailru | yandex | onedrive | dropbox
    name          TEXT    NOT NULL,
    folder_path   TEXT    NOT NULL DEFAULT 'Kopilka_Sync',
    auth_login    TEXT,                      -- email / логин для WebDAV
    auth_secret   TEXT,                      -- пароль приложения или OAuth access_token
    refresh_token TEXT,                      -- OAuth refresh_token (Google/OneDrive/Dropbox)
    client_id     TEXT,                      -- OAuth client_id (необязательно)
    client_secret TEXT,                      -- OAuth client_secret (необязательно)
    auto_sync     INTEGER NOT NULL DEFAULT 1,
    enabled       INTEGER NOT NULL DEFAULT 1,
    last_sync_at  TEXT,
    last_error    TEXT,
    created_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_cloud_targets_user ON cloud_targets(user_id, enabled);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
    name,
    text,
    url,
    folder,
    tags,
    source,
    extracted_text,
    summary,
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS tr_items_ai AFTER INSERT ON items BEGIN
    INSERT INTO items_fts(rowid, name, text, url, folder, tags, source, extracted_text, summary)
    VALUES (
        new.id,
        COALESCE(new.name, ''),
        COALESCE(new.text, ''),
        COALESCE(new.url, ''),
        COALESCE(new.folder, ''),
        COALESCE(new.tags, ''),
        COALESCE(new.source, ''),
        COALESCE(new.extracted_text, ''),
        COALESCE(new.summary, '')
    );
END;

CREATE TRIGGER IF NOT EXISTS tr_items_ad AFTER DELETE ON items BEGIN
    DELETE FROM items_fts WHERE rowid = old.id;
END;

CREATE TRIGGER IF NOT EXISTS tr_items_au AFTER UPDATE ON items BEGIN
    DELETE FROM items_fts WHERE rowid = old.id;
    INSERT INTO items_fts(rowid, name, text, url, folder, tags, source, extracted_text, summary)
    VALUES (
        new.id,
        COALESCE(new.name, ''),
        COALESCE(new.text, ''),
        COALESCE(new.url, ''),
        COALESCE(new.folder, ''),
        COALESCE(new.tags, ''),
        COALESCE(new.source, ''),
        COALESCE(new.extracted_text, ''),
        COALESCE(new.summary, '')
    );
END;
"""

MIGRATION_COLUMNS: dict[str, str] = {
    "file_unique_id": "TEXT",
    "tags": "TEXT",
    "source": "TEXT",
    "source_url": "TEXT",
    "extracted_text": "TEXT",
    "summary": "TEXT",
    "cloud_url": "TEXT",
    "is_favorite": "INTEGER NOT NULL DEFAULT 0",
    "is_archived": "INTEGER NOT NULL DEFAULT 0",
    "is_pinned": "INTEGER NOT NULL DEFAULT 0",
    "is_vault": "INTEGER NOT NULL DEFAULT 0",
    "collection": "TEXT",
    "note": "TEXT",
    "og_image": "TEXT",
    "read_minutes": "INTEGER DEFAULT 0",
    "embedding": "TEXT",
    "deleted_at": "TEXT",
}


def _fts_query(raw: str) -> str | None:
    tokens = re.findall(r"[\w]+", raw.lower(), flags=re.UNICODE)
    if not tokens:
        return None
    return " AND ".join(f'"{t}"*' for t in tokens)


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.create_function("py_lower", 1, lambda s: s.lower() if isinstance(s, str) else s)
        self._conn.create_function("py_norm_url", 1, lambda s: normalize_url(s) if isinstance(s, str) else s)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA cache_size=-16000")
            self._conn.execute("PRAGMA temp_store=MEMORY")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA)
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(items)").fetchall()}
            for col_name, col_type in MIGRATION_COLUMNS.items():
                if col_name not in cols:
                    self._conn.execute(f"ALTER TABLE items ADD COLUMN {col_name} {col_type}")
            ucols = {r["name"] for r in self._conn.execute("PRAGMA table_info(users)").fetchall()}
            if "vault_pin_hash" not in ucols:
                self._conn.execute("ALTER TABLE users ADD COLUMN vault_pin_hash TEXT")
            self._conn.execute("CREATE INDEX IF NOT EXISTS ix_items_user_fuid ON items(user_id, file_unique_id)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS ix_items_user_active ON items(user_id, deleted_at, is_pinned, id)")
            self._conn.executescript(FTS_SCHEMA)
            cnt_items = self._conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            cnt_fts = self._conn.execute("SELECT COUNT(*) FROM items_fts").fetchone()[0]
            if cnt_items != cnt_fts:
                self._conn.execute("DELETE FROM items_fts")
                self._conn.execute(
                    "INSERT INTO items_fts(rowid, name, text, url, folder, tags, source, extracted_text, summary) "
                    "SELECT id, COALESCE(name,''), COALESCE(text,''), COALESCE(url,''), COALESCE(folder,''), "
                    "COALESCE(tags,''), COALESCE(source,''), COALESCE(extracted_text,''), COALESCE(summary,'') "
                    "FROM items"
                )
            self._conn.commit()

    # --- служебное -------------------------------------------------------
    def _write(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _rows(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # --- материалы -------------------------------------------------------
    def add_item(self, **fields: Any) -> int:
        if "tags" in fields and fields["tags"] is not None:
            fields["tags"] = normalize_tags(fields["tags"])
        cols = ",".join(fields)
        marks = ",".join("?" * len(fields))
        return self._write(f"INSERT INTO items ({cols}) VALUES ({marks})", tuple(fields.values())).lastrowid

    def update_item(self, user_id: int, item_id: int, **fields: Any) -> bool:
        if not fields:
            return False
        if "tags" in fields:
            fields["tags"] = normalize_tags(fields["tags"])
        sets = ", ".join(f"{k}=?" for k in fields)
        cur = self._write(
            f"UPDATE items SET {sets} WHERE user_id=? AND id=?",
            (*fields.values(), user_id, item_id),
        )
        return cur.rowcount > 0

    def get_item(self, user_id: int, item_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM items WHERE user_id=? AND id=?", (user_id, item_id))
        return rows[0] if rows else None

    def delete_item(self, user_id: int, item_id: int) -> None:
        self._write("DELETE FROM reminders WHERE user_id=? AND item_id=?", (user_id, item_id))
        self._write("DELETE FROM items WHERE user_id=? AND id=?", (user_id, item_id))

    def soft_delete_item(self, user_id: int, item_id: int, deleted_at: str) -> bool:
        cur = self._write(
            "UPDATE items SET deleted_at=? WHERE user_id=? AND id=? AND deleted_at IS NULL",
            (deleted_at, user_id, item_id),
        )
        return cur.rowcount > 0

    def restore_item(self, user_id: int, item_id: int) -> bool:
        cur = self._write(
            "UPDATE items SET deleted_at=NULL WHERE user_id=? AND id=? AND deleted_at IS NOT NULL",
            (user_id, item_id),
        )
        return cur.rowcount > 0

    def list_trash(self, user_id: int | None = None, older_than: str | None = None) -> list[dict]:
        where = ["deleted_at IS NOT NULL"]
        params: list[Any] = []
        if user_id is not None:
            where.append("user_id=?")
            params.append(user_id)
        if older_than:
            where.append("deleted_at<=?")
            params.append(older_than)
        return self._rows(f"SELECT * FROM items WHERE {' AND '.join(where)} ORDER BY deleted_at DESC", tuple(params))

    def toggle_favorite(self, user_id: int, item_id: int, value: bool | None = None) -> int | None:
        it = self.get_item(user_id, item_id)
        if not it:
            return None
        new_val = (1 if value else 0) if value is not None else (0 if it.get("is_favorite") else 1)
        self._write("UPDATE items SET is_favorite=? WHERE user_id=? AND id=?", (new_val, user_id, item_id))
        return new_val

    def toggle_archive(self, user_id: int, item_id: int, value: bool | None = None) -> int | None:
        it = self.get_item(user_id, item_id)
        if not it:
            return None
        new_val = (1 if value else 0) if value is not None else (0 if it.get("is_archived") else 1)
        self._write("UPDATE items SET is_archived=? WHERE user_id=? AND id=?", (new_val, user_id, item_id))
        return new_val

    def toggle_pin(self, user_id: int, item_id: int, value: bool | None = None) -> int | None:
        it = self.get_item(user_id, item_id)
        if not it:
            return None
        new_val = (1 if value else 0) if value is not None else (0 if it.get("is_pinned") else 1)
        self._write("UPDATE items SET is_pinned=? WHERE user_id=? AND id=?", (new_val, user_id, item_id))
        return new_val

    def toggle_vault(self, user_id: int, item_id: int, value: bool | None = None) -> int | None:
        it = self.get_item(user_id, item_id)
        if not it:
            return None
        new_val = (1 if value else 0) if value is not None else (0 if it.get("is_vault") else 1)
        self._write("UPDATE items SET is_vault=? WHERE user_id=? AND id=?", (new_val, user_id, item_id))
        return new_val

    # --- Сейф под PIN-кодом ----------------------------------------------
    def set_vault_pin(self, user_id: int, pin: str) -> None:
        salt = secrets.token_hex(12)
        dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("ascii"), 120_000).hex()
        self._write("INSERT OR IGNORE INTO users (user_id, digest_time) VALUES (?, '21:00')", (user_id,))
        self._write("UPDATE users SET vault_pin_hash=? WHERE user_id=?", (f"{salt}${dk}", user_id))

    def has_vault_pin(self, user_id: int) -> bool:
        rows = self._rows("SELECT vault_pin_hash FROM users WHERE user_id=?", (user_id,))
        return bool(rows and rows[0].get("vault_pin_hash"))

    def verify_vault_pin(self, user_id: int, pin: str) -> bool:
        rows = self._rows("SELECT vault_pin_hash FROM users WHERE user_id=?", (user_id,))
        raw = rows[0].get("vault_pin_hash") if rows else None
        if not raw or "$" not in raw:
            return False
        salt, expected = raw.split("$", 1)
        dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("ascii"), 120_000).hex()
        return secrets.compare_digest(dk, expected)

    # --- шаринг подборки (несколько файлов одной ссылкой) ----------------
    def create_share_bundle(
        self, token: str, user_id: int, title: str, item_ids: list[int], created_at: str, expires_at: str | None = None
    ) -> str:
        self._write(
            "INSERT OR REPLACE INTO share_bundles (token, user_id, title, item_ids_json, expires_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (token, user_id, (title or "Подборка Копилки")[:140], json.dumps([int(x) for x in item_ids]), expires_at, created_at),
        )
        return token

    def get_share_bundle(self, token: str) -> dict | None:
        rows = self._rows("SELECT * FROM share_bundles WHERE token=?", (token,))
        if not rows:
            return None
        row = rows[0]
        try:
            row["item_ids"] = [int(x) for x in json.loads(row["item_ids_json"])]
        except Exception:
            row["item_ids"] = []
        return row

    def list_collections(self, user_id: int) -> list[tuple[str, int]]:
        rows = self._rows(
            "SELECT collection, COUNT(*) AS cnt FROM items "
            "WHERE user_id=? AND deleted_at IS NULL AND collection IS NOT NULL AND collection!='' "
            "GROUP BY collection ORDER BY cnt DESC, collection ASC",
            (user_id,),
        )
        return [(r["collection"], int(r["cnt"])) for r in rows]

    # --- хайлайты (цитаты) -----------------------------------------------
    def add_highlight(
        self, user_id: int, item_id: int, quote: str, created_at: str, color: str = "yellow", comment: str | None = None
    ) -> int:
        c = color if color in ("yellow", "blue", "green", "pink") else "yellow"
        return self._write(
            "INSERT INTO highlights (user_id, item_id, quote, color, comment, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, item_id, quote.strip(), c, (comment or "").strip() or None, created_at),
        ).lastrowid

    def list_highlights(self, user_id: int, item_id: int | None = None) -> list[dict]:
        if item_id is not None:
            return self._rows(
                "SELECT * FROM highlights WHERE user_id=? AND item_id=? ORDER BY id DESC",
                (user_id, item_id),
            )
        return self._rows("SELECT * FROM highlights WHERE user_id=? ORDER BY id DESC LIMIT 200", (user_id,))

    def delete_highlight(self, user_id: int, hl_id: int) -> bool:
        return self._write("DELETE FROM highlights WHERE user_id=? AND id=?", (user_id, hl_id)).rowcount > 0

    # --- Smart Rules (правила автосортировки) ----------------------------
    def add_rule(
        self,
        user_id: int,
        name: str,
        match_field: str,
        match_pattern: str,
        *,
        set_category: str | None = None,
        add_tags: str | None = None,
        set_collection: str | None = None,
        set_favorite: bool = False,
    ) -> int:
        mf = match_field if match_field in ("any", "url", "name", "text", "source") else "any"
        return self._write(
            "INSERT INTO rules (user_id, name, match_field, match_pattern, set_category, add_tags, set_collection, set_favorite, enabled) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (
                user_id,
                name.strip()[:100],
                mf,
                match_pattern.strip()[:200],
                set_category or None,
                normalize_tags(add_tags),
                (set_collection or "").strip()[:80] or None,
                1 if set_favorite else 0,
            ),
        ).lastrowid

    def list_rules(self, user_id: int, enabled_only: bool = False) -> list[dict]:
        clause = "AND enabled=1" if enabled_only else ""
        return self._rows(f"SELECT * FROM rules WHERE user_id=? {clause} ORDER BY id ASC", (user_id,))

    def delete_rule(self, user_id: int, rule_id: int) -> bool:
        return self._write("DELETE FROM rules WHERE user_id=? AND id=?", (user_id, rule_id)).rowcount > 0

    def apply_rules_to_fields(self, user_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        """Применяет активные Smart Rules к полям нового материала."""
        rules = self.list_rules(user_id, enabled_only=True)
        if not rules:
            return fields
        out = dict(fields)
        for r in rules:
            pat = (r.get("match_pattern") or "").strip().lower()
            if not pat:
                continue
            mf = r.get("match_field") or "any"
            if mf == "any":
                hay = " ".join(str(out.get(k) or "") for k in ("name", "url", "text", "source", "extracted_text")).lower()
            else:
                hay = str(out.get(mf) or "").lower()
            if pat not in hay:
                continue
            if r.get("set_category"):
                out["category"] = r["set_category"]
            if r.get("add_tags"):
                out["tags"] = normalize_tags(" ".join(filter(None, [out.get("tags") or "", r["add_tags"]])))
            if r.get("set_collection"):
                out["collection"] = r["set_collection"]
            if r.get("set_favorite"):
                out["is_favorite"] = 1
        return out

    # --- публичный шаринг ------------------------------------------------
    def create_share(self, token: str, user_id: int, item_id: int, created_at: str, expires_at: str | None = None) -> str:
        self._write(
            "INSERT OR REPLACE INTO shares (token, user_id, item_id, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
            (token, user_id, item_id, expires_at, created_at),
        )
        return token

    def get_share(self, token: str) -> dict | None:
        rows = self._rows("SELECT * FROM shares WHERE token=?", (token,))
        return rows[0] if rows else None

    def delete_share(self, user_id: int, token: str) -> bool:
        return self._write("DELETE FROM shares WHERE user_id=? AND token=?", (user_id, token)).rowcount > 0

    # --- RSS-подписки ----------------------------------------------------
    def add_rss(self, user_id: int, url: str, title: str | None = None) -> int:
        return self._write(
            "INSERT INTO rss_feeds (user_id, url, title, enabled) VALUES (?, ?, ?, 1)",
            (user_id, url.strip(), (title or "").strip()[:160] or None),
        ).lastrowid

    def list_rss(self, user_id: int | None = None, enabled_only: bool = False) -> list[dict]:
        where: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            where.append("user_id=?")
            params.append(user_id)
        if enabled_only:
            where.append("enabled=1")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        return self._rows(f"SELECT * FROM rss_feeds {clause} ORDER BY id ASC", tuple(params))

    def update_rss_state(self, feed_id: int, *, title: str | None = None, last_guid: str | None = None, last_checked: str | None = None) -> None:
        upd: dict[str, Any] = {}
        if title:
            upd["title"] = title[:160]
        if last_guid is not None:
            upd["last_guid"] = last_guid[:300]
        if last_checked:
            upd["last_checked"] = last_checked
        if upd:
            sets = ", ".join(f"{k}=?" for k in upd)
            self._write(f"UPDATE rss_feeds SET {sets} WHERE id=?", (*upd.values(), feed_id))

    def delete_rss(self, user_id: int, feed_id: int) -> bool:
        return self._write("DELETE FROM rss_feeds WHERE user_id=? AND id=?", (user_id, feed_id)).rowcount > 0

    # --- облачная синхронизация (5 облаков) ------------------------------
    def add_cloud_target(
        self,
        user_id: int,
        provider: str,
        name: str,
        folder_path: str,
        created_at: str,
        *,
        auth_login: str | None = None,
        auth_secret: str | None = None,
        refresh_token: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        auto_sync: bool = True,
    ) -> int:
        prov = provider.strip().lower()
        return self._write(
            "INSERT INTO cloud_targets "
            "(user_id, provider, name, folder_path, auth_login, auth_secret, refresh_token, client_id, client_secret, auto_sync, enabled, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (
                user_id,
                prov,
                (name or prov).strip()[:100],
                (folder_path or "Kopilka_Sync").strip().strip("/") or "Kopilka_Sync",
                (auth_login or "").strip() or None,
                (auth_secret or "").strip() or None,
                (refresh_token or "").strip() or None,
                (client_id or "").strip() or None,
                (client_secret or "").strip() or None,
                1 if auto_sync else 0,
                created_at,
            ),
        ).lastrowid

    def list_cloud_targets(self, user_id: int, enabled_only: bool = False, auto_only: bool = False) -> list[dict]:
        where = ["user_id=?"]
        if enabled_only:
            where.append("enabled=1")
        if auto_only:
            where.append("auto_sync=1")
        return self._rows(f"SELECT * FROM cloud_targets WHERE {' AND '.join(where)} ORDER BY id ASC", (user_id,))

    def get_cloud_target(self, user_id: int, target_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM cloud_targets WHERE user_id=? AND id=?", (user_id, target_id))
        return rows[0] if rows else None

    def update_cloud_target(self, target_id: int, **fields: Any) -> bool:
        if not fields:
            return False
        sets = ", ".join(f"{k}=?" for k in fields)
        return self._write(f"UPDATE cloud_targets SET {sets} WHERE id=?", (*fields.values(), target_id)).rowcount > 0

    def delete_cloud_target(self, user_id: int, target_id: int) -> bool:
        return self._write("DELETE FROM cloud_targets WHERE user_id=? AND id=?", (user_id, target_id)).rowcount > 0

    # --- здоровье базы и аудит ------------------------------------------
    def health_audit(self, user_id: int, storage_dir: Path) -> dict[str, Any]:
        items = self._rows("SELECT * FROM items WHERE user_id=? AND deleted_at IS NULL", (user_id,))
        missing_files: list[dict] = []
        known_paths: set[str] = set()
        dup_groups: dict[tuple[str, int], list[int]] = {}
        for it in items:
            if it.get("path"):
                p = Path(it["path"])
                try:
                    known_paths.add(str(p.resolve()))
                except OSError:
                    known_paths.add(str(p))
                if not p.exists():
                    missing_files.append({"id": it["id"], "name": it.get("name") or p.name})
            if it["kind"] == "file" and it.get("name") and (it.get("size") or 0) > 0:
                key = (it["name"].lower(), int(it["size"]))
                dup_groups.setdefault(key, []).append(it["id"])
        duplicates = [{"name": k[0], "size": k[1], "ids": v} for k, v in dup_groups.items() if len(v) > 1]

        orphan_files: list[str] = []
        user_dir = storage_dir / str(user_id)
        if user_dir.exists():
            for fp in user_dir.rglob("*"):
                if not fp.is_file() or fp.name.endswith(".txt"):
                    continue
                try:
                    res = str(fp.resolve())
                except OSError:
                    res = str(fp)
                if res not in known_paths:
                    orphan_files.append(str(fp))

        return {
            "total_active": len(items),
            "missing_files": missing_files[:50],
            "duplicates": duplicates[:50],
            "orphan_files": orphan_files[:50],
        }

    def _build_filter_clause(
        self,
        user_id: int,
        *,
        category: str | None = None,
        tag: str | None = None,
        day_from: str | None = None,
        day_to: str | None = None,
        after_id: int | None = None,
        query: str | None = None,
        status: str = "active",
        collection: str | None = None,
        extra_filter: str | None = None,
        today_str: str | None = None,
        week_ago_str: str | None = None,
    ) -> tuple[str, list[Any]]:
        where: list[str] = ["user_id=?"]
        params: list[Any] = [user_id]
        if status == "trash":
            where.append("deleted_at IS NOT NULL")
        elif status == "vault":
            where.append("deleted_at IS NULL AND is_vault=1")
        elif status == "favorites":
            where.append("deleted_at IS NULL AND is_vault=0 AND is_favorite=1")
        elif status == "archived":
            where.append("deleted_at IS NULL AND is_vault=0 AND is_archived=1")
        elif status == "inbox":
            where.append("deleted_at IS NULL AND is_vault=0 AND is_archived=0")
        elif status == "all":
            where.append("is_vault=0")
        else:
            where.append("deleted_at IS NULL AND is_vault=0")

        if collection:
            where.append("collection=?")
            params.append(collection)

        if extra_filter == "today" and today_str:
            where.append("day=?")
            params.append(today_str)
        elif extra_filter == "week" and week_ago_str:
            where.append("day>=?")
            params.append(week_ago_str)
        elif extra_filter == "transcribed":
            where.append("(tg_type IN ('voice','video_note') OR (extracted_text IS NOT NULL AND extracted_text!=''))")
        elif extra_filter == "large":
            where.append("COALESCE(size,0) >= 5242880")
        elif extra_filter == "untagged":
            where.append("(tags IS NULL OR tags='')")

        if category:
            where.append("category=?")
            params.append(category)
        if tag:
            clean_tag = f"#{tag.strip().lstrip('#').lower()}"
            where.append("(' ' || COALESCE(py_lower(tags),'') || ' ') LIKE ?")
            params.append(f"% {clean_tag} %")
        if day_from:
            where.append("day>=?")
            params.append(day_from)
        if day_to:
            where.append("day<=?")
            params.append(day_to)
        if after_id is not None:
            where.append("id>?")
            params.append(after_id)
        if query:
            q_low = query.strip().lower()
            like_pat = f"%{q_low}%"
            like_clause = (
                "(py_lower(COALESCE(name,'')) LIKE ? OR py_lower(COALESCE(url,'')) LIKE ? "
                "OR py_lower(COALESCE(text,'')) LIKE ? OR py_lower(COALESCE(folder,'')) LIKE ? "
                "OR py_lower(COALESCE(tags,'')) LIKE ? OR py_lower(COALESCE(source,'')) LIKE ? "
                "OR py_lower(COALESCE(extracted_text,'')) LIKE ? OR py_lower(COALESCE(summary,'')) LIKE ?)"
            )
            fts_q = _fts_query(q_low)
            if fts_q:
                where.append(f"(id IN (SELECT rowid FROM items_fts WHERE items_fts MATCH ?) OR {like_clause})")
                params.append(fts_q)
                params.extend([like_pat] * 8)
            else:
                where.append(like_clause)
                params.extend([like_pat] * 8)
        return " AND ".join(where), params

    def list_items(
        self,
        user_id: int,
        *,
        category: str | None = None,
        tag: str | None = None,
        day_from: str | None = None,
        day_to: str | None = None,
        after_id: int | None = None,
        query: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        newest_first: bool = False,
        status: str = "active",
        collection: str | None = None,
        sort: str | None = None,
        extra_filter: str | None = None,
        today_str: str | None = None,
        week_ago_str: str | None = None,
    ) -> list[dict]:
        where_sql, params = self._build_filter_clause(
            user_id,
            category=category,
            tag=tag,
            day_from=day_from,
            day_to=day_to,
            after_id=after_id,
            query=query,
            status=status,
            collection=collection,
            extra_filter=extra_filter,
            today_str=today_str,
            week_ago_str=week_ago_str,
        )
        pin_prefix = "is_pinned DESC, " if status != "trash" else ""
        if sort == "oldest":
            order_sql = f"{pin_prefix}id ASC"
        elif sort == "size_desc":
            order_sql = f"{pin_prefix}COALESCE(size,0) DESC, id DESC"
        elif sort == "name_asc":
            order_sql = f"{pin_prefix}py_lower(COALESCE(name, url, text, '')) ASC, id DESC"
        elif sort == "newest":
            order_sql = f"{pin_prefix}id DESC"
        else:
            order_sql = f"{pin_prefix}id DESC" if newest_first else "id ASC"

        sql = f"SELECT * FROM items WHERE {where_sql} ORDER BY {order_sql}"
        if limit:
            sql += f" LIMIT {int(limit)}"
            if offset > 0:
                sql += f" OFFSET {int(offset)}"
        return self._rows(sql, tuple(params))

    def count_items(
        self,
        user_id: int,
        *,
        category: str | None = None,
        tag: str | None = None,
        day_from: str | None = None,
        day_to: str | None = None,
        query: str | None = None,
        status: str = "active",
        collection: str | None = None,
        extra_filter: str | None = None,
        today_str: str | None = None,
        week_ago_str: str | None = None,
    ) -> int:
        where_sql, params = self._build_filter_clause(
            user_id,
            category=category,
            tag=tag,
            day_from=day_from,
            day_to=day_to,
            query=query,
            status=status,
            collection=collection,
            extra_filter=extra_filter,
            today_str=today_str,
            week_ago_str=week_ago_str,
        )
        rows = self._rows(f"SELECT COUNT(*) AS cnt FROM items WHERE {where_sql}", tuple(params))
        return int(rows[0]["cnt"]) if rows else 0

    def find_by_file_unique_id(self, user_id: int, file_unique_id: str) -> dict | None:
        rows = self._rows(
            "SELECT * FROM items WHERE user_id=? AND file_unique_id=? AND deleted_at IS NULL ORDER BY id ASC LIMIT 1",
            (user_id, file_unique_id),
        )
        return rows[0] if rows else None

    def find_by_url(self, user_id: int, url: str) -> dict | None:
        rows = self._rows(
            "SELECT * FROM items WHERE user_id=? AND kind='link' AND deleted_at IS NULL AND py_norm_url(url)=? ORDER BY id ASC LIMIT 1",
            (user_id, normalize_url(url)),
        )
        return rows[0] if rows else None

    def stats(self, user_id: int) -> list[dict]:
        return self._rows(
            "SELECT category, COUNT(*) AS cnt, COALESCE(SUM(size),0) AS size "
            "FROM items WHERE user_id=? AND deleted_at IS NULL GROUP BY category",
            (user_id,),
        )

    def get_dashboard_stats(self, user_id: int, today_str: str | None = None, week_ago_str: str | None = None) -> dict[str, Any]:
        """Сводная статистика для навигации и страницы /stats."""
        counts_row = self._rows(
            "SELECT "
            "SUM(CASE WHEN deleted_at IS NULL AND is_vault=0 THEN 1 ELSE 0 END) AS active, "
            "SUM(CASE WHEN deleted_at IS NULL AND is_vault=0 AND is_archived=0 THEN 1 ELSE 0 END) AS inbox, "
            "SUM(CASE WHEN deleted_at IS NULL AND is_vault=0 AND is_favorite=1 THEN 1 ELSE 0 END) AS favorites, "
            "SUM(CASE WHEN deleted_at IS NULL AND is_vault=0 AND is_archived=1 THEN 1 ELSE 0 END) AS archived, "
            "SUM(CASE WHEN deleted_at IS NULL AND is_vault=1 THEN 1 ELSE 0 END) AS vault, "
            "SUM(CASE WHEN deleted_at IS NOT NULL THEN 1 ELSE 0 END) AS trash, "
            "COALESCE(SUM(CASE WHEN deleted_at IS NULL THEN size ELSE 0 END), 0) AS total_size, "
            "SUM(CASE WHEN deleted_at IS NULL AND is_vault=0 AND (tags IS NULL OR tags='') THEN 1 ELSE 0 END) AS untagged, "
            "SUM(CASE WHEN deleted_at IS NULL AND is_vault=0 AND COALESCE(size,0) >= 5242880 THEN 1 ELSE 0 END) AS large, "
            "SUM(CASE WHEN deleted_at IS NULL AND is_vault=0 AND (tg_type IN ('voice','video_note') OR (extracted_text IS NOT NULL AND extracted_text!='')) THEN 1 ELSE 0 END) AS transcribed "
            "FROM items WHERE user_id=?",
            (user_id,),
        )[0]
        by_cat = self.stats(user_id)
        by_day = self._rows(
            "SELECT day, COUNT(*) AS cnt, COALESCE(SUM(size),0) AS size "
            "FROM items WHERE user_id=? AND deleted_at IS NULL GROUP BY day ORDER BY day DESC LIMIT 14",
            (user_id,),
        )
        today_cnt = 0
        week_cnt = 0
        if today_str:
            r = self._rows("SELECT COUNT(*) AS c FROM items WHERE user_id=? AND deleted_at IS NULL AND day=?", (user_id, today_str))
            today_cnt = int(r[0]["c"]) if r else 0
        if week_ago_str:
            r = self._rows("SELECT COUNT(*) AS c FROM items WHERE user_id=? AND deleted_at IS NULL AND day>=?", (user_id, week_ago_str))
            week_cnt = int(r[0]["c"]) if r else 0
        return {
            "counts": {k: int(v or 0) for k, v in counts_row.items()},
            "today": today_cnt,
            "week": week_cnt,
            "by_cat": by_cat,
            "by_day": list(reversed(by_day)),
            "top_tags": self.list_tags(user_id)[:25],
            "collections": self.list_collections(user_id),
        }

    def list_tags(self, user_id: int) -> list[tuple[str, int]]:
        rows = self._rows(
            "SELECT tags FROM items WHERE user_id=? AND deleted_at IS NULL AND tags IS NOT NULL AND tags!=''",
            (user_id,),
        )
        counter: Counter[str] = Counter()
        for r in rows:
            for t in (r["tags"] or "").split():
                if t.startswith("#"):
                    counter[t] += 1
        return counter.most_common()

    # --- напоминания -----------------------------------------------------
    def add_reminder(self, user_id: int, item_id: int, remind_at: str) -> int:
        return self._write(
            "INSERT INTO reminders (user_id, item_id, remind_at, sent) VALUES (?, ?, ?, 0)",
            (user_id, item_id, remind_at),
        ).lastrowid

    def get_reminder(self, reminder_id: int) -> dict | None:
        rows = self._rows("SELECT * FROM reminders WHERE id=?", (reminder_id,))
        return rows[0] if rows else None

    def list_reminders(self, user_id: int | None = None, pending_only: bool = True) -> list[dict]:
        where: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            where.append("user_id=?")
            params.append(user_id)
        if pending_only:
            where.append("sent=0")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        return self._rows(f"SELECT * FROM reminders {clause} ORDER BY remind_at ASC, id ASC", tuple(params))

    def mark_reminder_sent(self, reminder_id: int) -> None:
        self._write("UPDATE reminders SET sent=1 WHERE id=?", (reminder_id,))

    def clear_user_data(self, user_id: int) -> tuple[list[dict], list[int]]:
        """Удаляет все материалы и напоминания пользователя, сбрасывает last_digest_id.
        Возвращает (список удалённых items, список удалённых reminder_id)."""
        items = self._rows("SELECT * FROM items WHERE user_id=?", (user_id,))
        rems = self._rows("SELECT id FROM reminders WHERE user_id=?", (user_id,))
        rem_ids = [int(r["id"]) for r in rems]
        with self._lock:
            self._conn.execute("DELETE FROM items WHERE user_id=?", (user_id,))
            self._conn.execute("DELETE FROM reminders WHERE user_id=?", (user_id,))
            self._conn.execute("DELETE FROM highlights WHERE user_id=?", (user_id,))
            self._conn.execute("DELETE FROM shares WHERE user_id=?", (user_id,))
            self._conn.execute("UPDATE users SET last_digest_id=0 WHERE user_id=?", (user_id,))
            self._conn.commit()
        return items, rem_ids

    def delete_reminder(self, user_id: int, reminder_id: int) -> bool:
        cur = self._write("DELETE FROM reminders WHERE user_id=? AND id=?", (user_id, reminder_id))
        return cur.rowcount > 0

    # --- пользователи ----------------------------------------------------
    def get_user(self, user_id: int, default_time: str) -> dict:
        self._write("INSERT OR IGNORE INTO users (user_id, digest_time) VALUES (?, ?)", (user_id, default_time))
        return self._rows("SELECT * FROM users WHERE user_id=?", (user_id,))[0]

    def set_email(self, user_id: int, email: str | None) -> None:
        self._write("UPDATE users SET email=? WHERE user_id=?", (email, user_id))

    def set_digest_time(self, user_id: int, hhmm: str) -> None:
        self._write("UPDATE users SET digest_time=? WHERE user_id=?", (hhmm, user_id))

    def set_last_digest(self, user_id: int, item_id: int) -> None:
        self._write("UPDATE users SET last_digest_id=? WHERE user_id=?", (item_id, user_id))
