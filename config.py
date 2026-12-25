"""Загрузка настроек бота из файла .env / переменных окружения."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

MB = 1024 * 1024


def _str(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _bool(name: str, default: bool = False) -> bool:
    value = _str(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on", "да"}


def _int(name: str, default: int) -> int:
    value = _str(name)
    return int(value) if value else default


@dataclass(frozen=True)
class Config:
    bot_token: str
    allowed_users: frozenset[int]
    tz: ZoneInfo
    storage_dir: Path
    db_path: Path
    digest_time: str
    digest_send_empty: bool
    unpack_zip: bool
    unpack_max_mb: int
    local_api_url: str | None
    smtp_host: str | None
    smtp_port: int
    smtp_user: str | None
    smtp_password: str | None
    smtp_ssl: bool
    smtp_from: str | None
    email_to: str | None
    email_max_mb: int
    # Новые возможности v0.3
    fetch_page_meta: bool = True
    save_offline_html: bool = True
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    tesseract_cmd: str | None = None
    obsidian_sync: bool = True
    cloud_public_base_url: str | None = None
    gdrive_auto_upload: bool = False
    gdrive_folder_id: str | None = None
    ytdlp_enabled: bool = True
    ytdlp_max_mb: int = 1024
    max_upload_mb: int = 2048
    web_host: str = "127.0.0.1"
    web_port: int = 8088
    web_token: str | None = None
    web_public_url: str | None = None
    mail_webhook_url: str | None = None
    mail_webhook_secret: str | None = None

    @property
    def tg_download_limit(self) -> int:
        """Сколько бот может скачать из Telegram (облачный Bot API - 20 МБ)."""
        return 2000 * MB if self.local_api_url else 20 * MB

    @property
    def tg_upload_limit(self) -> int:
        """Сколько бот может отправить одним файлом (облачный Bot API - 50 МБ, берём с запасом)."""
        return 1900 * MB if self.local_api_url else 45 * MB

    @property
    def smtp_ready(self) -> bool:
        return bool(self.mail_webhook_url or (self.smtp_host and self.smtp_from))

    @property
    def obsidian_dir(self) -> Path:
        return self.storage_dir / "obsidian"


def load_config() -> Config:
    token = _str("BOT_TOKEN")
    if not token:
        raise SystemExit("Не задан BOT_TOKEN. Скопируйте .env.example в .env и заполните его.")

    raw_users = (_str("ALLOWED_USERS", "") or "").replace(";", ",").replace(" ", ",")
    allowed = frozenset(int(x) for x in raw_users.split(",") if x.strip().lstrip("-").isdigit())

    digest_time = _str("DIGEST_TIME", "21:00") or "21:00"
    storage = Path(_str("STORAGE_DIR", "storage") or "storage").expanduser().resolve()
    smtp_user = _str("SMTP_USER")

    return Config(
        bot_token=token,
        allowed_users=allowed,
        tz=ZoneInfo(_str("TIMEZONE", "Europe/Moscow") or "Europe/Moscow"),
        storage_dir=storage,
        db_path=Path(_str("DB_PATH", str(storage / "collector.db")) or "").expanduser().resolve(),
        digest_time=digest_time,
        digest_send_empty=_bool("DIGEST_SEND_EMPTY", False),
        unpack_zip=_bool("UNPACK_ZIP", True),
        unpack_max_mb=_int("UNPACK_MAX_MB", 2048),
        local_api_url=_str("LOCAL_API_URL"),
        smtp_host=_str("SMTP_HOST"),
        smtp_port=_int("SMTP_PORT", 465),
        smtp_user=smtp_user,
        smtp_password=_str("SMTP_PASSWORD"),
        smtp_ssl=_bool("SMTP_SSL", True),
        smtp_from=_str("SMTP_FROM", smtp_user),
        email_to=_str("EMAIL_TO"),
        email_max_mb=_int("EMAIL_MAX_MB", 24),
        fetch_page_meta=_bool("FETCH_PAGE_META", True),
        save_offline_html=_bool("SAVE_OFFLINE_HTML", True),
        gemini_api_key=_str("GEMINI_API_KEY"),
        gemini_model=_str("GEMINI_MODEL", "gemini-3.5-flash-lite") or "gemini-3.5-flash-lite",
        tesseract_cmd=_str("TESSERACT_CMD"),
        obsidian_sync=_bool("OBSIDIAN_SYNC", True),
        cloud_public_base_url=_str("CLOUD_PUBLIC_BASE_URL"),
        gdrive_auto_upload=_bool("GDRIVE_AUTO_UPLOAD", False),
        gdrive_folder_id=_str("GDRIVE_FOLDER_ID"),
        ytdlp_enabled=_bool("YTDLP_ENABLED", True),
        ytdlp_max_mb=_int("YTDLP_MAX_MB", 1024),
        max_upload_mb=_int("MAX_UPLOAD_MB", 2048),
        web_host=_str("WEB_HOST", "0.0.0.0" if os.getenv("RAILWAY_ENVIRONMENT") else "127.0.0.1") or "127.0.0.1",
        web_port=_int("WEB_PORT", _int("PORT", 8088)),
        web_token=_str("WEB_TOKEN"),
        web_public_url=_str("WEB_PUBLIC_URL")
        or (f"https://{os.getenv('RAILWAY_PUBLIC_DOMAIN').strip()}" if os.getenv("RAILWAY_PUBLIC_DOMAIN") else None),
        mail_webhook_url=_str("MAIL_WEBHOOK_URL"),
        mail_webhook_secret=_str("MAIL_WEBHOOK_SECRET"),
    )
