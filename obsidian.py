"""Экспорт и синхронизация материалов в Markdown-хранилище (Obsidian Vault)."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from categories import CATEGORIES
from config import Config


def _rel_md_link(target: Path, from_dir: Path) -> str:
    rel = Path(os.path.relpath(target, from_dir)).as_posix()
    return "/".join(quote(part) for part in rel.split("/"))


def ensure_vault_readme(cfg: Config) -> None:
    readme = cfg.obsidian_dir / "README_Vault.md"
    if readme.exists():
        return
    cfg.obsidian_dir.mkdir(parents=True, exist_ok=True)
    readme.write_text(
        "# Хранилище «Копилка» (Obsidian Vault)\n\n"
        "Откройте папку `storage/obsidian` (или весь каталог `storage`) как хранилище в **Obsidian**.\n\n"
        "- Папка `Daily/` содержит ежедневные заметки `ГГГГ-ММ-ДД.md` со всеми материалами, тегами, "
        "расшифровками голосовых, источниками пересылки и относительными ссылками на локальные файлы.\n"
        "- При добавлении, изменении тегов/категории или удалении материала дневная заметка обновляется автоматически.\n",
        encoding="utf-8",
    )


def sync_day_note(cfg: Config, items_of_day: list[dict], day: str) -> Path | None:
    """Пересобирает ежедневную Markdown-заметку Daily/<day>.md по актуальным данным БД."""
    if not cfg.obsidian_sync:
        return None
    ensure_vault_readme(cfg)
    daily_dir = cfg.obsidian_dir / "Daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    note_path = daily_dir / f"{day}.md"

    if not items_of_day:
        note_path.unlink(missing_ok=True)
        return None

    all_tags: list[str] = ["kopilka"]
    for it in items_of_day:
        for t in (it.get("tags") or "").split():
            clean = t.lstrip("#")
            if clean and clean not in all_tags:
                all_tags.append(clean)

    yaml_tags = "\n".join(f"  - {t}" for t in all_tags)
    lines: list[str] = [
        "---",
        f"date: {day}",
        f"items_count: {len(items_of_day)}",
        f"updated: {datetime.now():%Y-%m-%d %H:%M:%S}",
        "tags:",
        yaml_tags,
        "---",
        "",
        f"# Копилка за {day}",
        "",
    ]

    for cat_key, (cat_title, emoji) in CATEGORIES.items():
        group = [i for i in items_of_day if i["category"] == cat_key]
        if not group:
            continue
        lines.append(f"## {emoji} {cat_title} ({len(group)})")
        lines.append("")
        for it in group:
            tm = (it.get("created_at") or "")[11:16]
            tags_str = f" {it['tags']}" if it.get("tags") else ""
            src_str = ""
            if it.get("source"):
                if it.get("source_url"):
                    src_str = f" *(из [{it['source']}]({it['source_url']}))*"
                else:
                    src_str = f" *(из {it['source']})*"

            if it["kind"] == "link":
                title = (it.get("name") or it.get("url") or "Ссылка").replace("\u2014", "-")
                lines.append(f"- **{tm}** `{it['id']}` [{title}]({it['url']}){src_str}{tags_str}")
                if it.get("path") and Path(it["path"]).exists():
                    rel_u = _rel_md_link(Path(it["path"]), daily_dir)
                    lines.append(f"  - Офлайн-копия: [открыть снимок]({rel_u})")
            elif it["kind"] == "note":
                note_body = (it.get("text") or "").strip().replace("\u2014", "-").replace("\n", "\n  ")
                lines.append(f"- **{tm}** `{it['id']}` {note_body}{src_str}{tags_str}")
            else:
                fname = (it.get("name") or "файл").replace("\u2014", "-")
                p = Path(it["path"]) if it.get("path") else None
                if p and p.exists():
                    rel_u = _rel_md_link(p, daily_dir)
                    lines.append(f"- **{tm}** `{it['id']}` [{fname}]({rel_u}){src_str}{tags_str}")
                    if it["category"] == "images" and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
                        lines.append(f"  ![]({rel_u})")
                elif it.get("cloud_url"):
                    lines.append(f"- **{tm}** `{it['id']}` [{fname}]({it['cloud_url']}) *(в облаке)*{src_str}{tags_str}")
                else:
                    lines.append(f"- **{tm}** `{it['id']}` {fname} *(только в Telegram)*{src_str}{tags_str}")

            if it.get("summary"):
                sum_clean = it["summary"].strip().replace("\u2014", "-").replace("\n", " ")
                lines.append(f"  > Кратко: {sum_clean}")
            elif it.get("tg_type") in ("voice", "video_note") and it.get("extracted_text"):
                tr_clean = it["extracted_text"].strip().replace("\u2014", "-").replace("\n", " ")
                lines.append(f"  > Расшифровка: {tr_clean}")
        lines.append("")

    note_path.write_text("\n".join(lines), encoding="utf-8")
    return note_path
