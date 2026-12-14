"""Скачивание видео и аудио по ссылкам через yt-dlp."""
from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from archive import safe_name, unique_path

MEDIA_HOSTS = (
    "youtube.com",
    "youtu.be",
    "rutube.ru",
    "vk.com",
    "vkvideo.ru",
    "vimeo.com",
    "tiktok.com",
    "instagram.com",
    "twitch.tv",
    "dzen.ru",
    "soundcloud.com",
    "redd.it",
    "reddit.com",
)


def is_media_url(url: str | None) -> bool:
    """Определяет, ведёт ли ссылка на поддерживаемый видео/аудио-хостинг."""
    if not url:
        return False
    host = (urlparse(url).hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if not host:
        return False
    return any(host == h or host.endswith("." + h) for h in MEDIA_HOSTS)


def find_ytdlp_binary() -> str | None:
    venv_bin = Path(sys.executable).parent
    for name in ("yt-dlp.exe", "yt-dlp"):
        cand = venv_bin / name
        if cand.exists():
            return str(cand)
    return shutil.which("yt-dlp")


async def download_media_url(
    url: str,
    dest_dir: Path,
    *,
    audio_only: bool = False,
    max_mb: int = 200,
    filename_prefix: str = "",
) -> Path:
    """Скачивает видео или аудиодорожку по URL через yt-dlp в dest_dir и возвращает путь к файлу."""
    binary = find_ytdlp_binary()
    if not binary:
        raise RuntimeError("На сервере не установлен yt-dlp (установите: pip install yt-dlp)")

    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_base = dest_dir.parent / ".tmp_ytdl"
    tmp_base.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(dir=tmp_base))
    try:
        out_tpl = str(tmp_dir / "%(title).90B.%(ext)s")
        args = [
            binary,
            "--no-playlist",
            "--no-warnings",
            "--max-filesize",
            f"{max_mb}M",
            "-o",
            out_tpl,
        ]
        if audio_only:
            args.extend(["-f", "bestaudio/best"])
        else:
            args.extend(["-f", "best[ext=mp4]/best"])
        args.append(url)

        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=300)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError("Превышено время ожидания загрузки (5 мин).")

        files = [p for p in tmp_dir.iterdir() if p.is_file() and not p.name.endswith(".part")]
        if proc.returncode != 0 or not files:
            err = (stderr or b"").decode("utf-8", errors="ignore").strip().splitlines()
            reason = err[-1][:200] if err else f"код возврата {proc.returncode}"
            raise RuntimeError(f"yt-dlp не смог скачать ролик: {reason}")

        downloaded = max(files, key=lambda p: p.stat().st_size)
        clean_name = safe_name(downloaded.stem, 90) + downloaded.suffix.lower()
        if filename_prefix:
            clean_name = f"{filename_prefix}_{clean_name}"
        final_path = unique_path(dest_dir / clean_name)
        shutil.move(str(downloaded), str(final_path))
        return final_path
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
