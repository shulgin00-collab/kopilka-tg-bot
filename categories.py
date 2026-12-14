"""Классификация материалов по формату."""
from __future__ import annotations

from pathlib import PurePosixPath

# ключ -> (название, эмодзи); порядок задаёт порядок в меню и в письме
CATEGORIES: dict[str, tuple[str, str]] = {
    "links": ("Ссылки", "🔗"),
    "notes": ("Заметки", "📝"),
    "images": ("Изображения", "🖼"),
    "video": ("Видео", "🎬"),
    "audio": ("Аудио", "🎧"),
    "documents": ("Документы", "📄"),
    "tables": ("Таблицы", "📊"),
    "presentations": ("Презентации", "📽"),
    "books": ("Книги", "📚"),
    "archives": ("Архивы", "🗜"),
    "code": ("Код и данные", "💻"),
    "other": ("Прочее", "📦"),
}

_EXT: dict[str, set[str]] = {
    "images": {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "bmp", "tif", "tiff", "svg", "ico", "raw", "cr2", "nef", "psd"},
    "video": {"mp4", "mov", "avi", "mkv", "webm", "m4v", "3gp", "wmv", "flv", "mpeg", "mpg"},
    "audio": {"mp3", "wav", "ogg", "oga", "m4a", "flac", "aac", "opus", "wma", "amr", "aiff"},
    "documents": {"pdf", "doc", "docx", "odt", "rtf", "txt", "md", "pages", "tex"},
    "tables": {"xls", "xlsx", "xlsm", "csv", "tsv", "ods", "numbers"},
    "presentations": {"ppt", "pptx", "odp", "key"},
    "books": {"epub", "fb2", "mobi", "djvu", "azw3"},
    "archives": {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz"},
    "code": {"py", "js", "ts", "html", "htm", "css", "json", "xml", "yaml", "yml", "sh", "bat", "ps1",
             "java", "kt", "c", "h", "cpp", "hpp", "cs", "go", "rs", "rb", "php", "sql", "ipynb", "r", "m", "swift"},
}
_BY_EXT = {ext: cat for cat, exts in _EXT.items() for ext in exts}

# категории, файлы которых уже сжаты: в ZIP кладём без повторного сжатия
PRECOMPRESSED = {"images", "video", "audio", "archives"}


def categorize(filename: str | None, mime: str | None = None) -> str:
    ext = PurePosixPath(filename or "").suffix.lower().lstrip(".")
    if ext in _BY_EXT:
        return _BY_EXT[ext]
    mime = (mime or "").lower()
    for prefix, cat in (("image/", "images"), ("video/", "video"), ("audio/", "audio")):
        if mime.startswith(prefix):
            return cat
    if mime == "application/pdf" or mime.startswith("text/"):
        return "documents"
    if "zip" in mime or "compressed" in mime:
        return "archives"
    return "other"


def find_category(token: str) -> str | None:
    """Распознаёт категорию по ключу или русскому названию (/zip сегодня видео)."""
    t = token.strip().lower()
    for key, (title, _) in CATEGORIES.items():
        if t == key or t == title.lower() or (len(t) >= 4 and title.lower().startswith(t)):
            return key
    return None
