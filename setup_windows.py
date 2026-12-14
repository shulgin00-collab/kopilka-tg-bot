"""Мастер настройки, фонового запуска и автозагрузки Telegram-бота Копилка на Windows.

Работает на стандартной библиотеке Python (не требует установленного aiogram для запуска),
автоматически создаёт .venv, проверяет токен через Telegram Bot API, умеет сам
определять Telegram ID пользователя, настраивает профиль бота и добавляет его
в автозагрузку Windows без прав администратора.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
ENV_EXAMPLE = BASE_DIR / ".env.example"
REQ_FILE = BASE_DIR / "requirements.txt"
TASK_NAME = "KopilkaTelegramBot"
VBS_NAME = "KopilkaTelegramBot.vbs"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DETACHED_PROCESS = 0x00000008 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0


# ------------------------- работа с .env -------------------------

def read_env_map(path: Path = ENV_FILE) -> dict[str, str]:
    result: dict[str, str] = {}
    if not path.exists():
        return result
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        result[key.strip()] = val.strip()
    return result


def upsert_env_values(updates: dict[str, str], env_path: Path = ENV_FILE, example_path: Path = ENV_EXAMPLE) -> None:
    """Обновляет или добавляет ключи в .env, сохраняя комментарии и структуру .env.example."""
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    elif example_path.exists():
        lines = example_path.read_text(encoding="utf-8", errors="replace").splitlines()
    else:
        lines = []

    remaining = dict(updates)
    new_lines: list[str] = []
    key_re = re.compile(r"^\s*#?\s*([A-Z0-9_]+)\s*=")

    for line in lines:
        m = key_re.match(line)
        if m and m.group(1) in remaining:
            k = m.group(1)
            val = remaining.pop(k)
            if val != "":
                new_lines.append(f"{k}={val}")
            else:
                new_lines.append(f"# {k}=")
        else:
            new_lines.append(line)

    for k, val in remaining.items():
        if val != "":
            new_lines.append(f"{k}={val}")

    env_path.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")


# ------------------------- Telegram Bot API -------------------------

def tg_api_call(token: str, method: str, payload: dict | None = None, timeout: int = 12) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return {"ok": False, "description": f"HTTP {e.code}: {body[:200]}"}
    except Exception as e:
        return {"ok": False, "description": str(e)}


def configure_telegram_profile(token: str) -> None:
    """Устанавливает описание бота в Telegram через Bot API."""
    tg_api_call(
        token,
        "setMyShortDescription",
        {"short_description": "Личная Копилка: файлы, ссылки, заметки, поиск, архивы и вечерний дайджест."},
    )
    tg_api_call(
        token,
        "setMyDescription",
        {
            "description": (
                "Отправьте файл, фото, голосовое, ссылку или заметку - "
                "бот разложит всё по категориям, сохранит в архив и найдёт за секунду. "
                "Нажмите /menu для управления."
            )
        },
    )


def detect_telegram_user_id(token: str) -> tuple[int, str] | None:
    """Ищет последнего пользователя, написавшего боту, через getUpdates."""
    res = tg_api_call(token, "getUpdates", {"limit": 20, "timeout": 1})
    if not res.get("ok"):
        return None
    for upd in reversed(res.get("result") or []):
        msg = upd.get("message") or upd.get("edited_message") or {}
        user = msg.get("from") or {}
        uid = user.get("id")
        if uid:
            name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or str(uid)
            uname = f" (@{user['username']})" if user.get("username") else ""
            return int(uid), f"{name}{uname}"
    return None


# ------------------------- окружение и Python -------------------------

def venv_python(base_dir: Path = BASE_DIR, windowed: bool = False) -> Path:
    if os.name == "nt":
        return base_dir / ".venv" / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
    return base_dir / ".venv" / "bin" / "python"


def ensure_venv(base_dir: Path = BASE_DIR) -> Path:
    py = venv_python(base_dir, windowed=False)
    if not py.exists():
        print("Создаю виртуальное окружение .venv ...")
        subprocess.run([sys.executable, "-m", "venv", str(base_dir / ".venv")], check=True)

    # Проверяем, установлен ли aiogram
    chk = subprocess.run(
        [str(py), "-c", "import aiogram, apscheduler, dotenv, aiohttp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if chk.returncode != 0:
        print("Устанавливаю зависимости из requirements.txt (это займёт 1-2 минуты)...")
        subprocess.run([str(py), "-m", "pip", "install", "--upgrade", "pip"], check=False)
        subprocess.run([str(py), "-m", "pip", "install", "-r", str(base_dir / "requirements.txt")], check=True)
    return py


# ------------------------- автозагрузка Windows -------------------------

def get_startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def build_startup_vbs(pythonw_exe: Path, launcher_py: Path, base_dir: Path) -> str:
    """Генерирует VBS-скрипт для полностью скрытого автозапуска без окна консоли."""
    py_s = str(pythonw_exe).replace('"', '""')
    ln_s = str(launcher_py).replace('"', '""')
    wd_s = str(base_dir).replace('"', '""')
    return (
        'Set sh = CreateObject("WScript.Shell")\n'
        f'sh.CurrentDirectory = "{wd_s}"\n'
        f'cmd = """{py_s}"" ""{ln_s}"" run"\n'
        'sh.Run cmd, 0, False\n'
    )


def is_autostart_enabled(startup_dir: Path | None = None) -> bool:
    sdir = startup_dir or get_startup_dir()
    return (sdir / VBS_NAME).exists()


def enable_autostart(base_dir: Path = BASE_DIR, startup_dir: Path | None = None) -> Path:
    py_w = venv_python(base_dir, windowed=True)
    if not py_w.exists():
        py_w = Path(sys.executable)
        if py_w.name.lower() == "python.exe" and py_w.with_name("pythonw.exe").exists():
            py_w = py_w.with_name("pythonw.exe")
    sdir = startup_dir or get_startup_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    vbs_path = sdir / VBS_NAME
    vbs_text = build_startup_vbs(py_w, base_dir / "launcher.py", base_dir)
    # VBS на Windows лучше писать в cp1251/utf-16 для корректной работы с кириллическими путями!
    vbs_path.write_text(vbs_text, encoding="utf-16")
    return vbs_path


def disable_autostart(startup_dir: Path | None = None) -> bool:
    sdir = startup_dir or get_startup_dir()
    vbs_path = sdir / VBS_NAME
    removed = False
    if vbs_path.exists():
        vbs_path.unlink(missing_ok=True)
        removed = True
    if os.name == "nt":
        subprocess.run(
            ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    return removed


# ------------------------- запуск / остановка -------------------------

def start_bot_background(base_dir: Path = BASE_DIR) -> bool:
    import launcher

    st = launcher.get_status(base_dir / "storage" / "logs" / "state.json")
    if st["running"]:
        print(f"Бот уже работает (bot PID={st['bot_pid']}, launcher PID={st['launcher_pid']}).")
        return True

    env_map = read_env_map(base_dir / ".env")
    token = env_map.get("BOT_TOKEN", "")
    if not token or "ваш-токен" in token:
        print("ОШИБКА: сначала настройте BOT_TOKEN (пункт 1 в меню).")
        return False

    ensure_venv(base_dir)
    py_w = venv_python(base_dir, windowed=True)
    if not py_w.exists():
        py_w = venv_python(base_dir, windowed=False)

    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    subprocess.Popen(
        [str(py_w), str(base_dir / "launcher.py"), "run"],
        cwd=str(base_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags if os.name == "nt" else 0,
        close_fds=True,
    )

    for _ in range(15):
        time.sleep(0.4)
        st = launcher.get_status(base_dir / "storage" / "logs" / "state.json")
        if st["running"] and st["bot_alive"]:
            print(f"OK: Бот запущен в фоне (bot PID={st['bot_pid']}, launcher PID={st['launcher_pid']}).")
            return True

    print("ВНИМАНИЕ: процесс стартовал, но бот не подтвердил запуск. Последние строки лога:")
    print(launcher.tail_logs(15, base_dir / "storage" / "logs" / "bot.log"))
    return False


# ------------------------- интерактивный мастер -------------------------

def run_wizard(base_dir: Path = BASE_DIR) -> bool:
    print("\n=== Мастер подключения бота Копилка к Telegram ===\n")
    env_map = read_env_map(base_dir / ".env")
    cur_token = env_map.get("BOT_TOKEN", "")
    if "ваш-токен" in cur_token:
        cur_token = ""

    print("Шаг 1. Токен Telegram-бота (от @BotFather)")
    print("  Если бота ещё нет: откройте @BotFather в Telegram -> /newbot -> скопируйте токен.")
    if cur_token:
        masked = cur_token[:10] + "..." + cur_token[-5:]
        raw_token = input(f"Введите BOT_TOKEN [Enter = оставить {masked}]: ").strip()
        token = raw_token or cur_token
    else:
        token = input("Введите BOT_TOKEN: ").strip()

    if not token:
        print("Отменено: токен не введён.")
        return False

    print("Проверяю токен через Telegram Bot API...")
    me = tg_api_call(token, "getMe")
    if not me.get("ok"):
        print(f"ОШИБКА: Telegram отклонил токен ({me.get('description', 'нет ответа')}).")
        return False

    bot_info = me["result"]
    bot_username = bot_info.get("username", "")
    print(f"OK: Бот найден: @{bot_username} ({bot_info.get('first_name', '')})")

    configure_telegram_profile(token)

    print("\nШаг 2. Ваш Telegram ID (ALLOWED_USERS)")
    cur_users = env_map.get("ALLOWED_USERS", "")
    if cur_users == "123456789":
        cur_users = ""
    if cur_users:
        print(f"Текущее значение: {cur_users}")
    print(f"Можно ввести ID вручную или оставить пустым, чтобы определить автоматически через @{bot_username}.")
    raw_users = input(f"Введите ALLOWED_USERS [Enter = {'оставить ' + cur_users if cur_users else 'автоопределение'}]: ").strip()

    if raw_users:
        allowed_users = raw_users
    elif cur_users:
        allowed_users = cur_users
    else:
        print(f"\nОткройте в Telegram вашего бота https://t.me/{bot_username} и нажмите Start (или отправьте «привет»).")
        input("После отправки сообщения нажмите Enter здесь...")
        found = detect_telegram_user_id(token)
        if found:
            uid, label = found
            print(f"OK: Определён пользователь: {label}, ID = {uid}")
            allowed_users = str(uid)
        else:
            print("Не удалось автоматически получить сообщение (бот подскажет ваш ID при первом /start).")
            allowed_users = ""

    print("\nШаг 3. Дополнительные настройки (можно пропустить нажатием Enter)")
    cur_gemini = env_map.get("GEMINI_API_KEY", "")
    raw_gemini = input(
        f"GEMINI_API_KEY для расшифровки голосовых/OCR/ИИ-сводок [Enter = {'оставить текущий' if cur_gemini else 'пропустить'}]: "
    ).strip()
    gemini_key = raw_gemini or cur_gemini

    cur_port = env_map.get("WEB_PORT", "8088")
    raw_port = input(f"Порт локальной веб-витрины (0 = выкл) [Enter = {cur_port}]: ").strip()
    web_port = raw_port or cur_port

    updates = {
        "BOT_TOKEN": token,
        "ALLOWED_USERS": allowed_users,
        "WEB_PORT": web_port,
    }
    if gemini_key:
        updates["GEMINI_API_KEY"] = gemini_key

    upsert_env_values(updates, base_dir / ".env", base_dir / ".env.example")
    print(f"\nOK: Настройки сохранены в {base_dir / '.env'}")
    return True


def print_status(base_dir: Path = BASE_DIR) -> None:
    import launcher

    st = launcher.get_status(base_dir / "storage" / "logs" / "state.json")
    env_map = read_env_map(base_dir / ".env")
    has_token = bool(env_map.get("BOT_TOKEN") and "ваш-токен" not in env_map.get("BOT_TOKEN", ""))
    auto = is_autostart_enabled()
    port = env_map.get("WEB_PORT", "8088")

    print("\n--- Состояние бота Копилка ---")
    print(f"Конфигурация (.env): {'НАСТРОЕНА' if has_token else 'НЕ НАСТРОЕНА'}")
    if st["running"]:
        print(
            f"Процесс бота:        РАБОТАЕТ (bot PID={st['bot_pid']}, "
            f"старт={st['started_at']}, перезапусков={st['restarts']})"
        )
    else:
        print("Процесс бота:        ОСТАНОВЛЕН")
    print(f"Автозагрузка Win:    {'ВКЛЮЧЕНА' if auto else 'выключена'}")
    if port and port != "0":
        print(f"Веб-витрина:         http://127.0.0.1:{port}/")
    print("------------------------------\n")


def interactive_menu(base_dir: Path = BASE_DIR) -> int:
    import launcher

    while True:
        print_status(base_dir)
        print("Выберите действие:")
        print("  [1] Мастер настройки Telegram (токен, автоопределение ID, .env)")
        print("  [2] Запустить бота сейчас (в фоне) и включить автозагрузку Windows")
        print("  [3] Только запустить бота сейчас (без автозагрузки)")
        print("  [4] Остановить бота")
        print("  [5] Показать последние 40 строк лога")
        print("  [6] Удалить бота из автозагрузки Windows")
        print("  [7] Открыть локальную веб-витрину в браузере")
        print("  [0] Выход")

        choice = input("\nВаш выбор [0-7]: ").strip()
        if choice == "1":
            if run_wizard(base_dir):
                ans = input("Запустить бота прямо сейчас и добавить в автозагрузку? [Y/n]: ").strip().lower()
                if ans in ("", "y", "yes", "д", "да"):
                    ensure_venv(base_dir)
                    vbs = enable_autostart(base_dir)
                    print(f"OK: Автозагрузка включена ({vbs})")
                    start_bot_background(base_dir)
        elif choice == "2":
            env_map = read_env_map(base_dir / ".env")
            if not env_map.get("BOT_TOKEN") or "ваш-токен" in env_map.get("BOT_TOKEN", ""):
                if not run_wizard(base_dir):
                    continue
            ensure_venv(base_dir)
            vbs = enable_autostart(base_dir)
            print(f"OK: Автозагрузка включена ({vbs})")
            start_bot_background(base_dir)
        elif choice == "3":
            start_bot_background(base_dir)
        elif choice == "4":
            ok = launcher.stop_bot(base_dir / "storage" / "logs" / "state.json", base_dir / "storage" / "logs" / "bot.log")
            print("OK: Бот остановлен." if ok else "Бот не был запущен.")
        elif choice == "5":
            print("\n" + launcher.tail_logs(40, base_dir / "storage" / "logs" / "bot.log") + "\n")
            input("Нажмите Enter для продолжения...")
        elif choice == "6":
            ok = disable_autostart()
            print("OK: Автозагрузка отключена." if ok else "Запись автозагрузки не найдена.")
        elif choice == "7":
            port = read_env_map(base_dir / ".env").get("WEB_PORT", "8088")
            if port and port != "0":
                webbrowser.open(f"http://127.0.0.1:{port}/")
            else:
                print("Веб-витрина отключена (WEB_PORT=0).")
        elif choice == "0":
            return 0
        else:
            print("Неизвестный пункт.")


def main() -> int:
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else "menu"
    if cmd == "menu":
        return interactive_menu(BASE_DIR)
    if cmd == "wizard":
        return 0 if run_wizard(BASE_DIR) else 1
    if cmd == "start":
        return 0 if start_bot_background(BASE_DIR) else 1
    if cmd == "stop":
        import launcher

        ok = launcher.stop_bot()
        print("Бот остановлен." if ok else "Бот не был запущен.")
        return 0
    if cmd == "autostart-on":
        ensure_venv(BASE_DIR)
        vbs = enable_autostart(BASE_DIR)
        print(f"Автозагрузка включена: {vbs}")
        return 0
    if cmd == "autostart-off":
        ok = disable_autostart()
        print("Автозагрузка отключена." if ok else "Запись автозагрузки не найдена.")
        return 0
    if cmd == "status":
        print_status(BASE_DIR)
        return 0
    if cmd == "logs":
        import launcher

        print(launcher.tail_logs(40))
        return 0
    print("Использование: setup_windows.py [menu|wizard|start|stop|autostart-on|autostart-off|status|logs]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
