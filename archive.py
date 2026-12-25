"""Сборка ZIP-архивов для выдачи и безопасная распаковка присланных «папок»."""
from __future__ import annotations

import re
import zipfile
from collections import defaultdict
from pathlib import Path, PurePosixPath

from categories import CATEGORIES, PRECOMPRESSED


def safe_name(name: str, limit: int = 120) -> str:
    name = re.sub(r"[^\w\-. ()]+", "_", name or "", flags=re.UNICODE).strip(" ._")
    return (name or "file")[:limit]


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix, i = path.stem, path.suffix, 1
    while (candidate := path.with_name(f"{stem}_{i}{suffix}")).exists():
        i += 1
    return candidate


def render_text_index(items: list[dict]) -> str:
    """Markdown-список ссылок, заметок и расшифровок, сгруппированный по дням."""
    by_day: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        by_day[it["day"]].append(it)
    out = ["# Ссылки и заметки", ""]
    for day in sorted(by_day):
        out += [f"## {day}", ""]
        for it in by_day[day]:
            t = it["created_at"][11:16]
            tags = f" `{it['tags']}`" if it.get("tags") else ""
            src = ""
            if it.get("source"):
                src = f" (из [{it['source']}]({it['source_url']}))" if it.get("source_url") else f" (из {it['source']})"
            if it["kind"] == "link":
                ctx = (it.get("text") or "").replace("\n", " ").strip()
                ctx = f" - {ctx[:200]}" if ctx and ctx != it["url"] else ""
                title = (it.get("name") or it["url"]).replace("\u2014", "-")
                out.append(f"- {t} [{title}]({it['url']}){src}{tags}{ctx}")
            else:
                note = (it.get("text") or "").strip().replace("\u2014", "-").replace("\n", "\n  ")
                out.append(f"- {t} {note}{src}{tags}")
            if it.get("summary"):
                out.append(f"  - Кратко: {it['summary'].replace(chr(10), ' ')}")
        out.append("")
    return "\n".join(out)


def _arcname(it: dict, used: set[str]) -> str:
    if it.get("folder"):
        arc = f"Папки/{it['folder']}/{it['name']}"
    else:
        title = CATEGORIES.get(it["category"], ("Прочее", ""))[0]
        arc = f"{title}/{it['day']}/{Path(it['path']).name}"
    base, i = arc, 1
    while arc in used:
        p = PurePosixPath(base)
        arc = str(p.with_name(f"{p.stem}_{i}{p.suffix}"))
        i += 1
    used.add(arc)
    return arc


def build_zips(files: list[dict], texts: list[dict], out_dir: Path, label: str, part_limit: int) -> list[Path]:
    """Упаковывает материалы в один или несколько архивов, каждый не больше part_limit байт."""
    out_dir.mkdir(parents=True, exist_ok=True)
    label = safe_name(label, 60)
    parts: list[Path] = []
    used: set[str] = set()
    zf: zipfile.ZipFile | None = None
    size = 0

    def new_part() -> None:
        nonlocal zf, size
        if zf:
            zf.close()
        p = out_dir / f"{label}_part{len(parts) + 1}.zip"
        parts.append(p)
        zf = zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True)
        size = 0

    try:
        new_part()
        assert zf is not None
        if texts:
            data = render_text_index(texts)
            zi = zipfile.ZipInfo("Ссылки и заметки.md")
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.flag_bits |= 0x800
            zf.writestr(zi, data.encode("utf-8"))
            size += len(data.encode("utf-8"))
        for it in files:
            fpath = Path(it["path"])
            if not fpath.exists():
                continue
            fsize = fpath.stat().st_size
            if size and size + fsize > part_limit:
                new_part()
            method = zipfile.ZIP_STORED if it["category"] in PRECOMPRESSED else zipfile.ZIP_DEFLATED
            zf.write(fpath, _arcname(it, used), compress_type=method)
            size += fsize
    finally:
        if zf:
            zf.close()

    if len(parts) == 1:
        single = parts[0].with_name(f"{label}.zip")
        parts[0].rename(single)
        parts = [single]
    return parts


def iter_zip_members(zpath: Path, max_total: int):
    """Перебирает файлы архива с защитой от «zip slip» и zip-бомб.
    Возвращает (ZipFile, ZipInfo, относительные части пути)."""
    with zipfile.ZipFile(zpath) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if sum(i.file_size for i in infos) > max_total:
            raise ValueError("слишком большой объём после распаковки")
        for info in infos:
            name = info.filename
            if not info.flag_bits & 0x800:  # имя не в UTF-8 - вероятно, архив из Windows
                try:
                    name = name.encode("cp437").decode("cp866")
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
            norm = name.replace("\\", "/")
            parts_raw = PurePosixPath(norm).parts
            if norm.startswith("/") or re.match(r"^[a-zA-Z]:", norm) or ".." in parts_raw:
                continue
            raw = [p for p in parts_raw if p not in ("", ".", "/")]
            if not raw or raw[0] == "__MACOSX" or raw[-1] in (".DS_Store", "Thumbs.db", "desktop.ini"):
                continue
            yield zf, info, [safe_name(p) for p in raw]


def extract_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    base: Path,
    parts: list[str],
    max_bytes: int | None = None,
) -> Path:
    dest = base.joinpath(*parts)
    if not dest.resolve().is_relative_to(base.resolve()):
        raise ValueError("недопустимый путь в архиве")
    dest = unique_path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    try:
        with zf.open(info) as src, open(dest, "wb") as dst:
            while chunk := src.read(65536):
                written += len(chunk)
                if max_bytes is not None and written > max_bytes:
                    raise ValueError("слишком большой объём после распаковки")
                dst.write(chunk)
    except ValueError:
        dest.unlink(missing_ok=True)
        raise
    return dest
