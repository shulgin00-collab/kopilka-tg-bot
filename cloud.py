"""Формирование облачных и подписанных веб-ссылок для крупных файлов."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

from config import Config

log = logging.getLogger("collector.cloud")


def build_signed_file_token(bot_token: str, item_id: int) -> str:
    """Строит короткую HMAC-подпись для безопасного скачивания одного файла по ссылке из письма."""
    mac = hmac.new(bot_token.encode("utf-8"), f"file:{item_id}".encode("utf-8"), hashlib.sha256)
    return mac.hexdigest()[:24]


def verify_signed_file_token(bot_token: str, item_id: int, sig: str | None) -> bool:
    if not sig:
        return False
    expected = build_signed_file_token(bot_token, item_id)
    return hmac.compare_digest(expected, sig.strip())


def build_signed_export_token(bot_token: str, user_id: int) -> str:
    """Строит HMAC-подпись для скачивания ZIP-архива в 1 клик (в том числе из Telegram Mini App)."""
    mac = hmac.new(bot_token.encode("utf-8"), f"export:{user_id}".encode("utf-8"), hashlib.sha256)
    return mac.hexdigest()[:24]


def verify_signed_export_token(bot_token: str, user_id: int, sig: str | None) -> bool:
    if not sig:
        return False
    expected = build_signed_export_token(bot_token, user_id)
    return hmac.compare_digest(expected, sig.strip())


def _upload_via_gdrive_cli(path: Path, folder_id: str | None) -> str | None:
    cmd = shutil.which("gdrive") or shutil.which("gdrive.cmd")
    if not cmd or not path.exists():
        return None
    args = [cmd, "files", "upload", str(path)]
    if folder_id:
        args.extend(["--parent", folder_id])
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=180, check=False)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode == 0:
            # Пытаемся достать ID файла из JSON или текстового вывода gdrive
            try:
                data = json.loads(proc.stdout)
                fid = data.get("id")
                if fid:
                    return f"https://drive.google.com/file/d/{fid}/view"
            except Exception:
                pass
            m = re.search(r"\b([a-zA-Z0-9_-]{25,45})\b", out)
            if m:
                return f"https://drive.google.com/file/d/{m.group(1)}/view"
    except Exception as e:
        log.warning("gdrive upload failed for %s: %s", path, e)
    return None


def resolve_cloud_url_sync(item: dict, cfg: Config) -> str | None:
    """Возвращает внешнюю или локальную веб-ссылку для скачивания файла, не вошедшего в письмо."""
    if item.get("cloud_url"):
        return item["cloud_url"]

    path = Path(item["path"]) if item.get("path") else None
    if path and path.exists():
        if cfg.gdrive_auto_upload:
            uploaded = _upload_via_gdrive_cli(path, cfg.gdrive_folder_id)
            if uploaded:
                return uploaded

        if cfg.cloud_public_base_url:
            try:
                rel = path.resolve().relative_to(cfg.storage_dir.resolve()).as_posix()
                encoded = "/".join(quote(part) for part in rel.split("/"))
                return f"{cfg.cloud_public_base_url.rstrip('/')}/{encoded}"
            except ValueError:
                pass

        sig = build_signed_file_token(cfg.bot_token, int(item["id"]))
        if cfg.web_public_url:
            return f"{cfg.web_public_url.rstrip('/')}/file/{item['id']}?sig={sig}"
        if cfg.web_port > 0:
            host = "127.0.0.1" if cfg.web_host in ("0.0.0.0", "::") else cfg.web_host
            return f"http://{host}:{cfg.web_port}/file/{item['id']}?sig={sig}"

    return None
