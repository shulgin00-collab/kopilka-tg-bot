"""Формирование и отправка дайджеста по электронной почте (с ИИ-сводкой и облачными ссылками)."""
from __future__ import annotations

import base64
import html
import json
import smtplib
import ssl
import urllib.error
import urllib.request
from collections import defaultdict
from email.message import EmailMessage
from pathlib import Path

from ai_enrich import build_local_digest_overview
from archive import build_zips
from categories import CATEGORIES
from cloud import resolve_cloud_url_sync
from config import MB, Config


def _fmt_size(n: int) -> str:
    val = float(n or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if val < 1024 or unit == "ГБ":
            return f"{val:.0f} {unit}" if unit == "Б" else f"{val:.1f} {unit}"
        val /= 1024
    return ""


def build_digest(
    items: list[dict],
    cfg: Config,
    tmp_dir: Path,
    period: str,
    overview: str | None = None,
):
    """Возвращает (subject, text, html, attachments, skipped_items, cloud_links_by_id)."""
    disk_items = [
        i for i in items
        if i.get("path") and Path(i["path"]).exists() and i["kind"] in ("file", "link")
    ]
    texts = [i for i in items if i["kind"] in ("link", "note")]

    # во вложение берём файлы, пока не исчерпан лимит письма (учитываем ~33% оверхеда Base64)
    budget = int(cfg.email_max_mb * MB * 0.74)
    attach: list[dict] = []
    skipped: list[dict] = []
    for it in disk_items:
        sz = Path(it["path"]).stat().st_size
        if sz <= budget:
            attach.append(it)
            budget -= sz
        elif it["kind"] == "file":
            skipped.append(it)

    on_disk_file_ids = {i["id"] for i in disk_items if i["kind"] == "file"}
    skipped += [i for i in items if i["kind"] == "file" and i["id"] not in on_disk_file_ids]

    cloud_links: dict[int, str] = {}
    for it in skipped:
        cu = resolve_cloud_url_sync(it, cfg)
        if cu:
            cloud_links[it["id"]] = cu

    attachments: list[Path] = []
    if attach or texts:
        attachments = build_zips(attach, texts, tmp_dir, f"Материалы {period}", part_limit=10**12)

    if overview is None and items:
        overview = build_local_digest_overview(items)

    groups: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        groups[it["category"]].append(it)

    subject = f"Дайджест материалов за {period}: {len(items)} шт."
    text_lines = [subject, ""]
    html_parts = [
        "<div style='font-family:Arial,sans-serif;font-size:14px;color:#000;background:#fff'>",
        f"<h2 style='margin:0 0 12px'>📥 {html.escape(subject)}</h2>",
    ]

    if overview:
        text_lines.extend(["Краткая сводка:", overview, ""])
        ov_lines = [ln.strip().lstrip("-• ").strip() for ln in overview.splitlines() if ln.strip()]
        ov_html = "".join(f"<li>{html.escape(ln)}</li>" for ln in ov_lines)
        html_parts.append(
            "<div style='border:1px solid #000;padding:10px 14px;margin:0 0 16px'>"
            "<b>Краткая сводка за период:</b>"
            f"<ul style='margin:6px 0 0;padding-left:18px'>{ov_html}</ul></div>"
        )

    skipped_ids = {i["id"] for i in skipped}
    for key, (title, emoji) in CATEGORIES.items():
        group = groups.get(key)
        if not group:
            continue
        text_lines.append(f"{emoji} {title} ({len(group)})")
        html_parts.append(f"<h3 style='margin:16px 0 6px'>{emoji} {title} ({len(group)})</h3><ul style='margin:0;padding-left:18px'>")
        for it in group:
            when = it["created_at"][:16]
            tags_txt = f" [{it['tags']}]" if it.get("tags") else ""
            tags_html = f" <span style='color:#333'>{html.escape(it['tags'])}</span>" if it.get("tags") else ""
            src_txt = f" (из {it['source']})" if it.get("source") else ""
            if it.get("source") and it.get("source_url"):
                src_html = f" <span style='color:#555'>(из <a href='{html.escape(it['source_url'], quote=True)}'>{html.escape(it['source'])}</a>)</span>"
            elif it.get("source"):
                src_html = f" <span style='color:#555'>(из {html.escape(it['source'])})</span>"
            else:
                src_html = ""

            extra_txt = ""
            extra_html = ""
            if it.get("tg_type") in ("voice", "video_note") and it.get("extracted_text"):
                tr = it["extracted_text"].strip().replace("\n", " ")[:400]
                extra_txt = f"\n    Расшифровка: {tr}"
                extra_html = f"<br><span style='color:#333'><i>Расшифровка:</i> {html.escape(tr)}</span>"
            elif it.get("summary"):
                sm = it["summary"].strip().replace("\n", " ")[:300]
                extra_txt = f"\n    Кратко: {sm}"
                extra_html = f"<br><span style='color:#333'><i>Кратко:</i> {html.escape(sm)}</span>"

            if it["kind"] == "link":
                text_lines.append(f"  {when}  {it.get('name') or ''} - {it['url']}{src_txt}{tags_txt}{extra_txt}")
                html_parts.append(
                    f"<li style='margin-bottom:6px'>{when} - <a href='{html.escape(it['url'], quote=True)}'>"
                    f"{html.escape(it.get('name') or it['url'])}</a>{src_html}{tags_html}"
                    f"<br><span style='color:#555;font-size:12px'>{html.escape(it['url'])}</span>{extra_html}</li>"
                )
            elif it["kind"] == "note":
                note = (it.get("text") or "").strip()
                text_lines.append(f"  {when}  {note}{src_txt}{tags_txt}{extra_txt}")
                html_parts.append(
                    f"<li style='margin-bottom:6px'>{when} - {html.escape(note).replace(chr(10), '<br>')}"
                    f"{src_html}{tags_html}{extra_html}</li>"
                )
            else:
                folder = f" [папка {it['folder']}]" if it.get("folder") else ""
                mark_txt = ""
                mark_html = ""
                if it["id"] in skipped_ids:
                    cu = cloud_links.get(it["id"])
                    if cu:
                        mark_txt = f" - не вложен (ссылка: {cu} или /get {it['id']})"
                        mark_html = (
                            f" - <a href='{html.escape(cu, quote=True)}'><b>Скачать файл по ссылке</b></a> "
                            f"<span style='color:#555'>(или /get {it['id']} в боте)</span>"
                        )
                    else:
                        mark_txt = f" - не вложен (превышен лимит письма), получите в боте: /get {it['id']}"
                        mark_html = f"<b style='color:#b45309'> - не вложен (получите в боте: /get {it['id']})</b>"

                text_lines.append(
                    f"  {when}  {it.get('name') or ''} ({_fmt_size(it.get('size') or 0)}){folder}{src_txt}{tags_txt}{mark_txt}{extra_txt}"
                )
                html_parts.append(
                    f"<li style='margin-bottom:6px'>{when} - {html.escape(it.get('name') or '')} "
                    f"<span style='color:#555'>({_fmt_size(it.get('size') or 0)}){html.escape(folder)}</span>"
                    f"{src_html}{tags_html}{mark_html}{extra_html}</li>"
                )
        text_lines.append("")
        html_parts.append("</ul>")

    if not items:
        text_lines.append("Новых материалов не поступало.")
        html_parts.append("<p>Новых материалов не поступало.</p>")
    if attachments:
        note = "Файлы, офлайн-копии статей, ссылки и заметки приложены архивом."
        text_lines.append(note)
        html_parts.append(f"<p style='color:#333'>📎 {note}</p>")
    html_parts.append("</div>")
    return subject, "\n".join(text_lines), "".join(html_parts), attachments, skipped


def _send_via_webhook(
    cfg: Config,
    to: str,
    subject: str,
    text: str,
    html_body: str,
    attachments: list[Path],
) -> None:
    """Отправляет письмо по HTTPS (порт 443) через Google Apps Script / почтовый webhook."""
    payload = {
        "secret": cfg.mail_webhook_secret or "",
        "to": to,
        "subject": subject,
        "text": text,
        "html": html_body,
        "attachments": [
            {
                "filename": p.name,
                "mime": "application/zip",
                "data_b64": base64.b64encode(p.read_bytes()).decode("ascii"),
            }
            for p in attachments
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        cfg.mail_webhook_url or "",
        data=raw,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if resp.status >= 400:
                raise RuntimeError(f"Mail webhook HTTP {resp.status}: {body[:200]}")
            try:
                data = json.loads(body)
                if isinstance(data, dict) and data.get("ok") is False:
                    raise RuntimeError(data.get("error") or "Mail webhook rejected request")
            except json.JSONDecodeError:
                pass
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Mail webhook HTTP {e.code}: {err_body[:200]}") from e


def send_mail(cfg: Config, to: str, subject: str, text: str, html_body: str, attachments: list[Path]) -> None:
    if cfg.mail_webhook_url:
        _send_via_webhook(cfg, to, subject, text, html_body, attachments)
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.smtp_from
    msg["To"] = to
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    for p in attachments:
        msg.add_attachment(p.read_bytes(), maintype="application", subtype="zip", filename=p.name)

    context = ssl.create_default_context()
    if cfg.smtp_ssl:
        with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, context=context, timeout=60) as s:
            if cfg.smtp_user:
                s.login(cfg.smtp_user, cfg.smtp_password or "")
            s.send_message(msg)
    else:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=60) as s:
            s.starttls(context=context)
            if cfg.smtp_user:
                s.login(cfg.smtp_user, cfg.smtp_password or "")
            s.send_message(msg)
