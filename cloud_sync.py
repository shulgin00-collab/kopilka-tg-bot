"""Интеграция с 5 облаками: Google Диск, Облако Mail.ru, Яндекс Диск, Microsoft OneDrive, Dropbox.

Поддерживает:
1. Потоковое скачивание (импорт) файлов по публичным ссылкам всех 5 облаков (до MAX_UPLOAD_MB, 2 ГБ).
2. Создание папки синхронизации и автоматическую пересылку файлов, ссылок и заметок во все 5 облаков
   (потоковая и чанковая/resumable выгрузка без переполнения RAM).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse, urlunparse

import aiohttp

from archive import safe_name, unique_path
from categories import CATEGORIES
from config import MB, Config
from scraper import USER_AGENT, _check_public_host_sync

log = logging.getLogger("collector.cloud_sync")

CLOUD_PROVIDERS: dict[str, tuple[str, str]] = {
    "gdrive": ("Google Диск", "🟢"),
    "mailru": ("Облако Mail.ru", "🔵"),
    "yandex": ("Яндекс Диск", "🟡"),
    "onedrive": ("Microsoft OneDrive", "🔷"),
    "dropbox": ("Dropbox", "📦"),
}

CHUNK_SIZE = 1 * MB


# =====================================================================
# 1. РАСПОЗНАВАНИЕ И ПОТОКОВОЕ СКАЧИВАНИЕ ИЗ 5 ОБЛАКОВ ПО ССЫЛКЕ
# =====================================================================

def detect_cloud_provider(url: str) -> str | None:
    """Определяет облачный провайдер по публичной ссылке."""
    try:
        host = (urlparse(url.strip()).hostname or "").lower()
    except Exception:
        return None
    if host in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        return "gdrive"
    if host in ("disk.yandex.ru", "disk.yandex.com", "yadi.sk", "disk.360.yandex.ru"):
        return "yandex"
    if host in ("cloud.mail.ru",):
        return "mailru"
    if host in ("1drv.ms", "onedrive.live.com") or host.endswith(".sharepoint.com"):
        return "onedrive"
    if host in ("dropbox.com", "www.dropbox.com", "dl.dropboxusercontent.com"):
        return "dropbox"
    return None


def is_cloud_url(url: str) -> bool:
    return detect_cloud_provider(url) is not None


def _filename_from_cd(cd: str | None, fallback: str) -> str:
    if not cd:
        return safe_name(fallback)
    m_star = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", cd)
    if m_star:
        return safe_name(unquote(m_star.group(1).strip().strip('"')))
    m_plain = re.search(r'filename\s*=\s*"?([^";]+)"?', cd)
    if m_plain:
        raw = m_plain.group(1).strip()
        try:
            raw = raw.encode("latin-1").decode("utf-8")
        except Exception:
            pass
        return safe_name(unquote(raw))
    return safe_name(fallback)


def _extract_gdrive_id(url: str) -> tuple[str | None, str | None]:
    """Возвращает (file_id, docs_export_ext_or_None)."""
    m_doc = re.search(r"docs\.google\.com/(document|spreadsheets|presentation)/d/([a-zA-Z0-9_-]{15,})", url)
    if m_doc:
        kind = m_doc.group(1)
        ext = {"document": "docx", "spreadsheets": "xlsx", "presentation": "pptx"}[kind]
        return m_doc.group(2), ext
    m_file = re.search(r"/file/d/([a-zA-Z0-9_-]{15,})", url)
    if m_file:
        return m_file.group(1), None
    qs = parse_qs(urlparse(url).query)
    if qs.get("id"):
        return qs["id"][0], None
    return None, None


async def _resolve_cloud_direct_url(url: str, provider: str, session: aiohttp.ClientSession) -> tuple[str, str]:
    """Преобразует публичную ссылку облака в прямую ссылку скачивания + подсказку имени файла."""
    if provider == "gdrive":
        fid, doc_ext = _extract_gdrive_id(url)
        if not fid:
            raise ValueError("Не удалось найти ID файла в ссылке Google Диска")
        if doc_ext:
            kind = "document" if doc_ext == "docx" else ("spreadsheets" if doc_ext == "xlsx" else "presentation")
            return f"https://docs.google.com/{kind}/d/{fid}/export?format={doc_ext}", f"google_{fid[:8]}.{doc_ext}"
        return f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t", f"gdrive_{fid[:8]}"

    if provider == "yandex":
        api_url = "https://cloud-api.yandex.net/v1/disk/public/resources/download?" + urlencode({"public_key": url})
        async with session.get(api_url) as r:
            if r.status >= 400:
                raise RuntimeError(f"Яндекс Диск API вернул HTTP {r.status}")
            data = await r.json()
            href = data.get("href")
            if not href:
                raise RuntimeError("Яндекс Диск не вернул ссылку скачивания")
            return href, "yandex_file"

    if provider == "mailru":
        m = re.search(r"cloud\.mail\.ru/public/([a-zA-Z0-9_-]+/[a-zA-Z0-9_.\-%/]+)", url)
        if not m:
            raise ValueError("Неверный формат публичной ссылки Облака Mail.ru")
        weblink = m.group(1).strip("/")
        async with session.get("https://cloud.mail.ru/api/v2/dispatcher") as r:
            if r.status >= 400:
                raise RuntimeError(f"Mail.ru dispatcher HTTP {r.status}")
            disp = await r.json()
        base = (((disp.get("body") or {}).get("weblink_get") or [{}])[0]).get("url")
        if not base:
            raise RuntimeError("Облако Mail.ru не вернуло адрес загрузки")
        direct = f"{base.rstrip('/')}/{weblink}"
        return direct, Path(unquote(weblink)).name or "mailru_file"

    if provider == "onedrive":
        b64 = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")
        return f"https://api.onedrive.com/v1.0/shares/u!{b64}/root/content", "onedrive_file"

    if provider == "dropbox":
        p = urlparse(url)
        q = parse_qs(p.query, keep_blank_values=True)
        q["dl"] = ["1"]
        new_q = urlencode([(k, v) for k, vals in q.items() for v in vals])
        direct = urlunparse((p.scheme, p.netloc, p.path, p.params, new_q, ""))
        return direct, Path(unquote(p.path)).name or "dropbox_file"

    return url, Path(unquote(urlparse(url).path)).name or "cloud_file"


async def download_from_cloud_url(url: str, dest_dir: Path, cfg: Config) -> tuple[Path, str, str]:
    """Потоково скачивает файл из облака на диск (до cfg.max_upload_mb).
    Возвращает (путь_на_диске, имя_файла, provider)."""
    if not await asyncio.to_thread(_check_public_host_sync, url):
        raise ValueError("Недопустимый или локальный адрес")
    provider = detect_cloud_provider(url) or "direct"
    max_bytes = cfg.max_upload_mb * MB
    dest_dir.mkdir(parents=True, exist_ok=True)
    timeout = aiohttp.ClientTimeout(total=1800, connect=20, sock_read=120)

    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": USER_AGENT}) as session:
        direct_url, fallback_name = await _resolve_cloud_direct_url(url, provider, session)
        async with session.get(direct_url, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"Ошибка загрузки из облака: HTTP {resp.status}")
            clen = resp.headers.get("Content-Length")
            if clen and clen.isdigit() and int(clen) > max_bytes:
                raise ValueError(f"Файл превышает лимит {cfg.max_upload_mb} МБ")

            cd = resp.headers.get("Content-Disposition")
            final_name = _filename_from_cd(cd, Path(unquote(urlparse(str(resp.url)).path)).name or fallback_name)
            dest = unique_path(dest_dir / final_name)
            written = 0
            try:
                with open(dest, "wb") as fp:
                    async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                        written += len(chunk)
                        if written > max_bytes:
                            raise ValueError(f"Файл превышает лимит {cfg.max_upload_mb} МБ")
                        fp.write(chunk)
            except Exception:
                dest.unlink(missing_ok=True)
                raise
            return dest, final_name, provider


# =====================================================================
# 2. СОЗДАНИЕ ПАПКИ И АВТОСИНХРОНИЗАЦИЯ В 5 ОБЛАКОВ
# =====================================================================

def _webdav_auth_header(login: str, secret: str) -> str:
    raw = f"{login}:{secret}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _encode_rel_path(rel_path: str) -> str:
    parts = [quote(p, safe="") for p in rel_path.strip("/").split("/") if p]
    return "/".join(parts)


async def _webdav_mkcol_tree(session: aiohttp.ClientSession, base_url: str, folder_path: str, headers: dict[str, str]) -> int:
    cur = ""
    last_status = 201
    for seg in [p for p in folder_path.strip("/").split("/") if p]:
        cur = f"{cur}/{quote(seg, safe='')}"
        async with session.request("MKCOL", f"{base_url.rstrip('/')}{cur}", headers=headers) as r:
            last_status = r.status
            if r.status not in (200, 201, 204, 301, 302, 405):
                return r.status
    return last_status


async def _file_chunks(path: Path, chunk_size: int = CHUNK_SIZE):
    with open(path, "rb") as fp:
        while True:
            data = await asyncio.to_thread(fp.read, chunk_size)
            if not data:
                break
            yield data


async def _refresh_oauth_token(target: dict, db, session: aiohttp.ClientSession) -> str:
    """Обновляет OAuth access_token через refresh_token (Google / OneDrive / Dropbox), если задан."""
    token = (target.get("auth_secret") or "").strip()
    rt = (target.get("refresh_token") or "").strip()
    cid = (target.get("client_id") or "").strip()
    csec = (target.get("client_secret") or "").strip()
    if not (rt and cid):
        return token

    prov = target["provider"]
    if prov == "gdrive":
        tok_url = "https://oauth2.googleapis.com/token"
        form = {"client_id": cid, "client_secret": csec, "refresh_token": rt, "grant_type": "refresh_token"}
    elif prov == "onedrive":
        tok_url = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
        form = {"client_id": cid, "client_secret": csec, "refresh_token": rt, "grant_type": "refresh_token"}
    elif prov == "dropbox":
        tok_url = "https://api.dropboxapi.com/oauth2/token"
        form = {"client_id": cid, "client_secret": csec, "refresh_token": rt, "grant_type": "refresh_token"}
    else:
        return token

    try:
        async with session.post(tok_url, data=form) as r:
            if r.status < 400:
                d = await r.json()
                new_tok = d.get("access_token")
                if new_tok:
                    db.update_cloud_target(target["id"], auth_secret=new_tok)
                    target["auth_secret"] = new_tok
                    return new_tok
    except Exception as e:
        log.debug("OAuth refresh failed for target %s: %s", target["id"], e)
    return token


async def _gdrive_ensure_folder_id(session: aiohttp.ClientSession, token: str, folder_path: str) -> str:
    headers = {"Authorization": f"Bearer {token}"}
    parent_id = "root"
    for seg in [p for p in folder_path.strip("/").split("/") if p]:
        q_seg = seg.replace("'", "\\'")
        q = f"name='{q_seg}' and mimeType='application/vnd.google-apps.folder' and '{parent_id}' in parents and trashed=false"
        async with session.get(
            "https://www.googleapis.com/drive/v3/files",
            params={"q": q, "fields": "files(id,name)", "pageSize": "1"},
            headers=headers,
        ) as r:
            if r.status >= 400:
                raise RuntimeError(f"Google Drive API HTTP {r.status}: {(await r.text())[:200]}")
            files = (await r.json()).get("files") or []
        if files:
            parent_id = files[0]["id"]
        else:
            meta = {"name": seg, "mimeType": "application/vnd.google-apps.folder", "parents": [parent_id]}
            async with session.post("https://www.googleapis.com/drive/v3/files", json=meta, headers=headers) as cr:
                if cr.status >= 400:
                    raise RuntimeError(f"Не удалось создать папку Google Диска: HTTP {cr.status}")
                parent_id = (await cr.json())["id"]
    return parent_id


async def ensure_cloud_folder(target: dict, db) -> tuple[bool, str]:
    """Создаёт папку синхронизации в выбранном облаке и проверяет доступ."""
    prov = target["provider"]
    folder = (target.get("folder_path") or "Kopilka_Sync").strip("/")
    login = (target.get("auth_login") or "").strip()
    secret = (target.get("auth_secret") or "").strip()
    timeout = aiohttp.ClientTimeout(total=45, connect=15)

    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if prov in ("yandex", "mailru"):
                if prov == "yandex" and not login and secret:
                    # Яндекс Диск REST API (OAuth-токен)
                    headers = {"Authorization": f"OAuth {secret}"}
                    cur = ""
                    for seg in folder.split("/"):
                        cur = f"{cur}/{seg}"
                        async with session.put(
                            "https://cloud-api.yandex.net/v1/disk/resources",
                            params={"path": f"disk:{cur}"},
                            headers=headers,
                        ) as r:
                            if r.status not in (200, 201, 409):
                                return False, f"Яндекс Диск HTTP {r.status}: {(await r.text())[:160]}"
                    return True, f"Папка disk:/{folder} готова (Яндекс REST API)"

                if not (login and secret):
                    return False, "Укажите логин и пароль приложения (или OAuth-токен для Яндекса)"
                base_url = "https://webdav.yandex.ru" if prov == "yandex" else "https://webdav.cloud.mail.ru"
                st = await _webdav_mkcol_tree(session, base_url, folder, {"Authorization": _webdav_auth_header(login, secret)})
                if st == 401 and prov == "yandex" and "@" in login:
                    short_login = login.split("@", 1)[0]
                    st = await _webdav_mkcol_tree(session, base_url, folder, {"Authorization": _webdav_auth_header(short_login, secret)})
                    if st in (200, 201, 204, 301, 302, 405):
                        db.update_cloud_target(target["id"], auth_login=short_login)
                if st in (200, 201, 204, 301, 302, 405):
                    return True, f"Папка /{folder} создана и доступна (WebDAV)"
                return False, f"WebDAV вернул HTTP {st} (проверьте логин и пароль приложения)"

            if prov == "gdrive":
                tok = await _refresh_oauth_token(target, db, session)
                if not tok:
                    return False, "Укажите OAuth Access Token (или Refresh Token + Client ID/Secret) для Google Диска"
                fid = await _gdrive_ensure_folder_id(session, tok, folder)
                return True, f"Папка /{folder} готова (Google Drive ID: {fid})"

            if prov == "onedrive":
                tok = await _refresh_oauth_token(target, db, session)
                if not tok:
                    return False, "Укажите OAuth Access Token для Microsoft OneDrive"
                headers = {"Authorization": f"Bearer {tok}"}
                parent_path = ""
                for seg in folder.split("/"):
                    url = (
                        f"https://graph.microsoft.com/v1.0/me/drive/root:/{_encode_rel_path(parent_path)}:/children"
                        if parent_path
                        else "https://graph.microsoft.com/v1.0/me/drive/root/children"
                    )
                    payload = {"name": seg, "folder": {}, "@microsoft.graph.conflictBehavior": "fail"}
                    async with session.post(url, json=payload, headers=headers) as r:
                        if r.status not in (200, 201, 409):
                            return False, f"OneDrive HTTP {r.status}: {(await r.text())[:160]}"
                    parent_path = f"{parent_path}/{seg}".strip("/")
                return True, f"Папка /{folder} готова (Microsoft OneDrive)"

            if prov == "dropbox":
                tok = await _refresh_oauth_token(target, db, session)
                if not tok:
                    return False, "Укажите OAuth Access Token для Dropbox"
                headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
                async with session.post(
                    "https://api.dropboxapi.com/2/files/create_folder_v2",
                    json={"path": f"/{folder}", "autorename": False},
                    headers=headers,
                ) as r:
                    txt = await r.text()
                    if r.status in (200, 201) or "conflict" in txt.lower():
                        return True, f"Папка /{folder} готова (Dropbox)"
                    return False, f"Dropbox HTTP {r.status}: {txt[:160]}"

            return False, f"Неизвестный провайдер: {prov}"
    except Exception as e:
        return False, str(e)[:200]


async def upload_file_to_target(target: dict, local_path: Path, rel_subpath: str, db) -> tuple[bool, str]:
    """Потоково выгружает файл (до 2 ГБ) в подключённое облако."""
    if not local_path.exists():
        return False, "Файл на диске не найден"
    prov = target["provider"]
    folder = (target.get("folder_path") or "Kopilka_Sync").strip("/")
    full_rel = f"{folder}/{rel_subpath.lstrip('/')}"
    parent_rel = str(Path(full_rel).parent).replace("\\", "/")
    fname = Path(full_rel).name
    fsize = local_path.stat().st_size
    login = (target.get("auth_login") or "").strip()
    secret = (target.get("auth_secret") or "").strip()
    timeout = aiohttp.ClientTimeout(total=1800, connect=20, sock_read=120)

    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if prov in ("yandex", "mailru"):
                if prov == "yandex" and not login and secret:
                    headers = {"Authorization": f"OAuth {secret}"}
                    cur = ""
                    for seg in parent_rel.split("/"):
                        cur = f"{cur}/{seg}"
                        await session.put("https://cloud-api.yandex.net/v1/disk/resources", params={"path": f"disk:{cur}"}, headers=headers)
                    async with session.get(
                        "https://cloud-api.yandex.net/v1/disk/resources/upload",
                        params={"path": f"disk:/{full_rel}", "overwrite": "true"},
                        headers=headers,
                    ) as r:
                        if r.status >= 400:
                            return False, f"Яндекс upload-url HTTP {r.status}"
                        href = (await r.json())["href"]
                    async with session.put(href, data=_file_chunks(local_path)) as up:
                        if up.status < 400:
                            return True, f"disk:/{full_rel}"
                        return False, f"Яндекс PUT HTTP {up.status}"

                base_url = "https://webdav.yandex.ru" if prov == "yandex" else "https://webdav.cloud.mail.ru"
                headers = {"Authorization": _webdav_auth_header(login, secret)}
                await _webdav_mkcol_tree(session, base_url, parent_rel, headers)
                put_url = f"{base_url.rstrip('/')}/{_encode_rel_path(full_rel)}"
                async with session.put(put_url, data=_file_chunks(local_path), headers=headers) as up:
                    if up.status in (200, 201, 204):
                        return True, f"/{full_rel}"
                    return False, f"WebDAV PUT HTTP {up.status}"

            if prov == "gdrive":
                tok = await _refresh_oauth_token(target, db, session)
                parent_id = await _gdrive_ensure_folder_id(session, tok, parent_rel)
                headers = {
                    "Authorization": f"Bearer {tok}",
                    "X-Upload-Content-Length": str(fsize),
                    "Content-Type": "application/json; charset=UTF-8",
                }
                async with session.post(
                    "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable",
                    json={"name": fname, "parents": [parent_id]},
                    headers=headers,
                ) as init_r:
                    if init_r.status >= 400:
                        return False, f"Google Drive init HTTP {init_r.status}"
                    upload_url = init_r.headers["Location"]
                chunk_sz = 8 * MB
                offset = 0
                with open(local_path, "rb") as fp:
                    while offset < fsize or fsize == 0:
                        data = await asyncio.to_thread(fp.read, chunk_sz)
                        end = offset + len(data) - 1
                        hdr = (
                            {"Content-Range": f"bytes {offset}-{end}/{fsize}"}
                            if fsize > 0
                            else {"Content-Length": "0"}
                        )
                        async with session.put(upload_url, data=data, headers=hdr) as cr:
                            if cr.status in (200, 201):
                                fid = (await cr.json()).get("id", "")
                                return True, f"https://drive.google.com/file/d/{fid}/view" if fid else f"/{full_rel}"
                            if cr.status != 308:
                                return False, f"Google Drive chunk HTTP {cr.status}"
                        offset += len(data)
                        if fsize == 0:
                            break
                return True, f"/{full_rel}"

            if prov == "onedrive":
                tok = await _refresh_oauth_token(target, db, session)
                headers = {"Authorization": f"Bearer {tok}"}
                enc = _encode_rel_path(full_rel)
                if fsize <= 4 * MB:
                    async with session.put(
                        f"https://graph.microsoft.com/v1.0/me/drive/root:/{enc}:/content",
                        data=_file_chunks(local_path),
                        headers=headers,
                    ) as r:
                        if r.status in (200, 201):
                            return True, f"/{full_rel}"
                        return False, f"OneDrive PUT HTTP {r.status}"
                async with session.post(
                    f"https://graph.microsoft.com/v1.0/me/drive/root:/{enc}:/createUploadSession",
                    json={"item": {"@microsoft.graph.conflictBehavior": "replace"}},
                    headers=headers,
                ) as sr:
                    if sr.status >= 400:
                        return False, f"OneDrive session HTTP {sr.status}"
                    up_url = (await sr.json())["uploadUrl"]
                chunk_sz = 5 * MB
                offset = 0
                with open(local_path, "rb") as fp:
                    while offset < fsize:
                        data = await asyncio.to_thread(fp.read, chunk_sz)
                        end = offset + len(data) - 1
                        async with session.put(up_url, data=data, headers={"Content-Range": f"bytes {offset}-{end}/{fsize}"}) as cr:
                            if cr.status not in (200, 201, 202):
                                return False, f"OneDrive chunk HTTP {cr.status}"
                        offset += len(data)
                return True, f"/{full_rel}"

            if prov == "dropbox":
                tok = await _refresh_oauth_token(target, db, session)
                api_arg = json.dumps({"path": f"/{full_rel}", "mode": "overwrite", "autorename": False})
                if fsize <= 100 * MB:
                    headers = {
                        "Authorization": f"Bearer {tok}",
                        "Dropbox-API-Arg": api_arg,
                        "Content-Type": "application/octet-stream",
                    }
                    async with session.post(
                        "https://content.dropboxapi.com/2/files/upload",
                        data=_file_chunks(local_path),
                        headers=headers,
                    ) as r:
                        if r.status < 400:
                            return True, f"/{full_rel}"
                        return False, f"Dropbox upload HTTP {r.status}"
                # Чанковая сессия для файлов > 100 МБ (до 2+ ГБ)
                chunk_sz = 8 * MB
                with open(local_path, "rb") as fp:
                    first = await asyncio.to_thread(fp.read, chunk_sz)
                    async with session.post(
                        "https://content.dropboxapi.com/2/files/upload_session/start",
                        data=first,
                        headers={"Authorization": f"Bearer {tok}", "Dropbox-API-Arg": json.dumps({"close": False}), "Content-Type": "application/octet-stream"},
                    ) as sr:
                        if sr.status >= 400:
                            return False, f"Dropbox start HTTP {sr.status}"
                        sid = (await sr.json())["session_id"]
                    offset = len(first)
                    while offset < fsize:
                        data = await asyncio.to_thread(fp.read, chunk_sz)
                        is_last = (offset + len(data)) >= fsize
                        if is_last:
                            fin_arg = json.dumps({"cursor": {"session_id": sid, "offset": offset}, "commit": {"path": f"/{full_rel}", "mode": "overwrite"}})
                            async with session.post(
                                "https://content.dropboxapi.com/2/files/upload_session/finish",
                                data=data,
                                headers={"Authorization": f"Bearer {tok}", "Dropbox-API-Arg": fin_arg, "Content-Type": "application/octet-stream"},
                            ) as fr:
                                if fr.status >= 400:
                                    return False, f"Dropbox finish HTTP {fr.status}"
                        else:
                            app_arg = json.dumps({"cursor": {"session_id": sid, "offset": offset}, "close": False})
                            async with session.post(
                                "https://content.dropboxapi.com/2/files/upload_session/append_v2",
                                data=data,
                                headers={"Authorization": f"Bearer {tok}", "Dropbox-API-Arg": app_arg, "Content-Type": "application/octet-stream"},
                            ) as ar:
                                if ar.status >= 400:
                                    return False, f"Dropbox append HTTP {ar.status}"
                        offset += len(data)
                return True, f"/{full_rel}"

            return False, f"Неподдерживаемый провайдер: {prov}"
    except Exception as e:
        return False, str(e)[:220]


def _render_item_note_md(item: dict) -> str:
    cat_title = CATEGORIES.get(item["category"], ("Прочее", ""))[0]
    title = (item.get("name") or item.get("url") or f"Материал #{item['id']}").replace("\u2014", "-")
    lines = [
        f"# {title}",
        "",
        f"- ID: {item['id']}",
        f"- Категория: {cat_title}",
        f"- Дата: {item['created_at']}",
    ]
    if item.get("url"):
        lines.append(f"- Ссылка: {item['url']}")
    if item.get("tags"):
        lines.append(f"- Теги: {item['tags']}")
    if item.get("collection"):
        lines.append(f"- Коллекция: {item['collection']}")
    if item.get("source"):
        lines.append(f"- Источник: {item['source']}")
    if item.get("summary"):
        lines.extend(["", "## Краткая выжимка", "", item["summary"].replace("\u2014", "-")])
    body = item.get("extracted_text") or item.get("text") or ""
    if body:
        lines.extend(["", "## Содержимое", "", body.replace("\u2014", "-")])
    return "\n".join(lines) + "\n"


async def sync_item_to_clouds(user_id: int, item: dict, db, cfg: Config, *, target_id: int | None = None) -> int:
    """Отправляет один материал (файл, ссылку или заметку) во все активные папки синхронизации облаков."""
    if target_id is not None:
        t = db.get_cloud_target(user_id, target_id)
        targets = [t] if t else []
    else:
        targets = db.list_cloud_targets(user_id, enabled_only=True, auto_only=True)
    if not targets:
        return 0

    cat_title = safe_name(CATEGORIES.get(item["category"], ("Прочее", ""))[0], 40)
    day = item.get("day") or datetime.now(cfg.tz).strftime("%Y-%m-%d")
    tmp_md: Path | None = None
    p = Path(item["path"]) if item.get("path") else None

    if p and p.exists():
        src_path = p
        rel_sub = f"{cat_title}/{day}/{safe_name(item.get('name') or p.name, 90)}"
    else:
        tmp_dir = cfg.storage_dir / ".tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{item['id']}_{safe_name(item.get('name') or item['kind'], 60)}.md"
        tmp_md = tmp_dir / fname
        await asyncio.to_thread(tmp_md.write_text, _render_item_note_md(item), "utf-8")
        src_path = tmp_md
        rel_sub = f"{cat_title}/{day}/{fname}"

    synced = 0
    now_iso = datetime.now(cfg.tz).strftime("%Y-%m-%d %H:%M:%S")
    try:
        for t in targets:
            ok, info = await upload_file_to_target(t, src_path, rel_sub, db)
            if ok:
                synced += 1
                db.update_cloud_target(t["id"], last_sync_at=now_iso, last_error=None)
            else:
                db.update_cloud_target(t["id"], last_error=info[:200])
                log.warning("Cloud sync failed (target #%s %s): %s", t["id"], t["provider"], info)
    finally:
        if tmp_md:
            tmp_md.unlink(missing_ok=True)
    return synced


async def sync_all_items_to_target(user_id: int, target_id: int, db, cfg: Config) -> tuple[int, int]:
    """Синхронизирует все активные материалы пользователя в указанную облачную папку."""
    items = db.list_items(user_id, status="active", newest_first=True, limit=500)
    ok_cnt = 0
    for it in items:
        res = await sync_item_to_clouds(user_id, it, db, cfg, target_id=target_id)
        if res > 0:
            ok_cnt += 1
    return ok_cnt, len(items)


# =====================================================================
# 3. ДВУСТОРОННЯЯ СИНХРОНИЗАЦИЯ: ОБЛАКО/Inbox -> КОПИЛКА
# =====================================================================

async def pull_from_cloud_target(user_id: int, target: dict, db, cfg: Config) -> int:
    """Забирает новые файлы из подпапки <folder_path>/Inbox подключённого облака в Копилку."""
    import mimetypes
    import xml.etree.ElementTree as ET
    from categories import categorize
    from extractor import extract_file_text

    prov = target["provider"]
    folder = (target.get("folder_path") or "Kopilka_Sync").strip("/")
    inbox_rel = f"{folder}/Inbox"
    login = (target.get("auth_login") or "").strip()
    secret = (target.get("auth_secret") or "").strip()
    now = datetime.now(cfg.tz)
    day_str = now.strftime("%Y-%m-%d")
    dest_dir = cfg.storage_dir / str(user_id) / day_str / "cloud_inbox"
    dest_dir.mkdir(parents=True, exist_ok=True)
    max_bytes = cfg.max_upload_mb * MB
    timeout = aiohttp.ClientTimeout(total=600, connect=20, sock_read=90)
    imported = 0

    def _already_imported(key: str) -> bool:
        return db.find_by_file_unique_id(user_id, key) is not None

    async def _save_stream(resp: aiohttp.ClientResponse, fname: str, fuid: str) -> bool:
        nonlocal imported
        clean = safe_name(fname)
        dest = unique_path(dest_dir / clean)
        written = 0
        try:
            with open(dest, "wb") as fp:
                async for ch in resp.content.iter_chunked(CHUNK_SIZE):
                    written += len(ch)
                    if written > max_bytes:
                        raise ValueError("limit")
                    fp.write(ch)
        except Exception:
            dest.unlink(missing_ok=True)
            return False
        cat = categorize(clean, mimetypes.guess_type(clean)[0])
        extracted = await asyncio.to_thread(extract_file_text, dest) if written <= 80 * MB else None
        prov_title = CLOUD_PROVIDERS.get(prov, (prov, "☁"))[0]
        fields = db.apply_rules_to_fields(
            user_id,
            {
                "user_id": user_id,
                "kind": "file",
                "category": cat,
                "name": clean,
                "path": str(dest),
                "size": written,
                "file_unique_id": fuid,
                "source": f"Inbox облака: {prov_title}",
                "extracted_text": extracted,
                "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "day": day_str,
            },
        )
        db.add_item(**fields)
        imported += 1
        return True

    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if prov in ("yandex", "mailru"):
                if prov == "yandex" and not login and secret:
                    headers = {"Authorization": f"OAuth {secret}"}
                    async with session.get(
                        "https://cloud-api.yandex.net/v1/disk/resources",
                        params={"path": f"disk:/{inbox_rel}", "limit": "50"},
                        headers=headers,
                    ) as r:
                        if r.status >= 400:
                            return 0
                        items_list = ((await r.json()).get("_embedded") or {}).get("items") or []
                    for it in items_list:
                        if it.get("type") != "file":
                            continue
                        fuid = f"yd:{it.get('md5') or it.get('path')}"
                        if _already_imported(fuid):
                            continue
                        dl_url = it.get("file")
                        if dl_url:
                            async with session.get(dl_url) as fr:
                                if fr.status < 400:
                                    await _save_stream(fr, it.get("name") or "file", fuid)
                elif login and secret:
                    base_url = "https://webdav.yandex.ru" if prov == "yandex" else "https://webdav.cloud.mail.ru"
                    headers = {"Authorization": _webdav_auth_header(login, secret), "Depth": "1"}
                    url = f"{base_url.rstrip('/')}/{_encode_rel_path(inbox_rel)}/"
                    async with session.request("PROPFIND", url, headers=headers) as r:
                        if r.status >= 400:
                            return 0
                        xml_txt = await r.text()
                    root = ET.fromstring(xml_txt)
                    for resp_el in root.iter():
                        if not resp_el.tag.lower().endswith("response"):
                            continue
                        href = ""
                        is_col = False
                        for ch in resp_el.iter():
                            t = ch.tag.lower()
                            if t.endswith("href") and not href:
                                href = (ch.text or "").strip()
                            elif t.endswith("collection"):
                                is_col = True
                        if is_col or not href or href.rstrip("/").endswith(quote("Inbox")):
                            continue
                        fname = unquote(href.rstrip("/").split("/")[-1])
                        fuid = f"wd:{prov}:{href}"
                        if not fname or _already_imported(fuid):
                            continue
                        full_get = href if href.startswith("http") else f"{base_url.rstrip('/')}/{href.lstrip('/')}"
                        async with session.get(full_get, headers={"Authorization": _webdav_auth_header(login, secret)}) as fr:
                            if fr.status < 400:
                                await _save_stream(fr, fname, fuid)

            elif prov == "gdrive":
                tok = await _refresh_oauth_token(target, db, session)
                if not tok:
                    return 0
                inbox_id = await _gdrive_ensure_folder_id(session, tok, inbox_rel)
                headers = {"Authorization": f"Bearer {tok}"}
                async with session.get(
                    "https://www.googleapis.com/drive/v3/files",
                    params={"q": f"'{inbox_id}' in parents and trashed=false and mimeType!='application/vnd.google-apps.folder'", "fields": "files(id,name)", "pageSize": "30"},
                    headers=headers,
                ) as r:
                    if r.status >= 400:
                        return 0
                    files = (await r.json()).get("files") or []
                for f in files:
                    fuid = f"gd:{f['id']}"
                    if _already_imported(fuid):
                        continue
                    async with session.get(f"https://www.googleapis.com/drive/v3/files/{f['id']}?alt=media", headers=headers) as fr:
                        if fr.status < 400:
                            await _save_stream(fr, f.get("name") or "file", fuid)

            elif prov == "onedrive":
                tok = await _refresh_oauth_token(target, db, session)
                if not tok:
                    return 0
                headers = {"Authorization": f"Bearer {tok}"}
                async with session.get(f"https://graph.microsoft.com/v1.0/me/drive/root:/{_encode_rel_path(inbox_rel)}:/children", headers=headers) as r:
                    if r.status >= 400:
                        return 0
                    entries = (await r.json()).get("value") or []
                for e in entries:
                    if "file" not in e:
                        continue
                    fuid = f"od:{e.get('id')}"
                    dl = e.get("@microsoft.graph.downloadUrl")
                    if not dl or _already_imported(fuid):
                        continue
                    async with session.get(dl) as fr:
                        if fr.status < 400:
                            await _save_stream(fr, e.get("name") or "file", fuid)

            elif prov == "dropbox":
                tok = await _refresh_oauth_token(target, db, session)
                if not tok:
                    return 0
                async with session.post(
                    "https://api.dropboxapi.com/2/files/list_folder",
                    json={"path": f"/{inbox_rel}"},
                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                ) as r:
                    if r.status >= 400:
                        return 0
                    entries = (await r.json()).get("entries") or []
                for e in entries:
                    if e.get(".tag") != "file":
                        continue
                    fuid = f"dbx:{e.get('id') or e.get('path_lower')}"
                    if _already_imported(fuid):
                        continue
                    async with session.post(
                        "https://content.dropboxapi.com/2/files/download",
                        headers={"Authorization": f"Bearer {tok}", "Dropbox-API-Arg": json.dumps({"path": e["path_lower"]})},
                    ) as fr:
                        if fr.status < 400:
                            await _save_stream(fr, e.get("name") or "file", fuid)

        db.update_cloud_target(target["id"], last_sync_at=now.strftime("%Y-%m-%d %H:%M:%S"), last_error=None)
    except Exception as e:
        log.debug("pull_from_cloud_target error (%s): %s", target["id"], e)
    return imported

