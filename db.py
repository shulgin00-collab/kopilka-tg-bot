"""Хранилище метаданных (SQLite + полнотекстовый индекс FTS5 + напоминания)."""
from __future__ import annotations

import re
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
    last_digest_id  INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reminders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    item_id     INTEGER NOT NULL,
    remind_at   TEXT    NOT NULL,              -- локальное время 'YYYY-MM-DD HH:MM:SS'
    sent        INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_reminders_pending ON reminders(sent, remind_at);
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
            self._conn.executescript(SCHEMA)
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(items)").fetchall()}
            for col_name, col_type in MIGRATION_COLUMNS.items():
                if col_name not in cols:
                    self._conn.execute(f"ALTER TABLE items ADD COLUMN {col_name} {col_type}")
            self._conn.execute("CREATE INDEX IF NOT EXISTS ix_items_user_fuid ON items(user_id, file_unique_id)")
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
        newest_first: bool = False,
    ) -> list[dict]:
        where: list[str] = ["user_id=?"]
        params: list[Any] = [user_id]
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
        sql = f"SELECT * FROM items WHERE {' AND '.join(where)} ORDER BY id {'DESC' if newest_first else 'ASC'}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self._rows(sql, tuple(params))

    def find_by_file_unique_id(self, user_id: int, file_unique_id: str) -> dict | None:
        rows = self._rows(
            "SELECT * FROM items WHERE user_id=? AND file_unique_id=? ORDER BY id ASC LIMIT 1",
            (user_id, file_unique_id),
        )
        return rows[0] if rows else None

    def find_by_url(self, user_id: int, url: str) -> dict | None:
        rows = self._rows(
            "SELECT * FROM items WHERE user_id=? AND kind='link' AND py_norm_url(url)=? ORDER BY id ASC LIMIT 1",
            (user_id, normalize_url(url)),
        )
        return rows[0] if rows else None

    def stats(self, user_id: int) -> list[dict]:
        return self._rows(
            "SELECT category, COUNT(*) AS cnt, COALESCE(SUM(size),0) AS size "
            "FROM items WHERE user_id=? GROUP BY category",
            (user_id,),
        )

    def list_tags(self, user_id: int) -> list[tuple[str, int]]:
        rows = self._rows("SELECT tags FROM items WHERE user_id=? AND tags IS NOT NULL AND tags!=''", (user_id,))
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
