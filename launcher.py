"""Фоновый watchdog-лаунчер для Telegram-бота Копилка (tg-collector).

Запускает bot.py без окна консоли (через pythonw.exe / CREATE_NO_WINDOW),
защищает от повторного запуска, автоматически перезапускает бота при обрывах
связи или сбоях и ведёт ротируемый лог storage/logs/bot.log.

Использование:
    python launcher.py run      - запустить watchdog-цикл (по умолчанию)
    python launcher.py status   - показать состояние бота
    python launcher.py stop     - остановить лаунчер и бота
    python launcher.py logs 40  - вывести последние N строк лога
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOGS_DIR = BASE_DIR / "storage" / "logs"
STATE_FILE = LOGS_DIR / "state.json"
LOG_FILE = LOGS_DIR / "bot.log"
MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 МБ
LOG_BACKUPS = 3
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def rotate_logs(log_path: Path = LOG_FILE, max_bytes: int = MAX_LOG_BYTES, backups: int = LOG_BACKUPS) -> None:
    """Простая ротация лог-файла по размеру без внешних зависимостей."""
    if not log_path.exists():
        return
    try:
        if log_path.stat().st_size < max_bytes:
            return
    except OSError:
        return
    for i in range(backups, 0, -1):
        src = log_path.with_name(f"{log_path.name}.{i}")
        dst = log_path.with_name(f"{log_path.name}.{i + 1}")
        if src.exists():
            if i == backups:
                src.unlink(missing_ok=True)
            else:
                try:
                    src.replace(dst)
                except OSError:
                    pass
    try:
        log_path.replace(log_path.with_name(f"{log_path.name}.1"))
    except OSError:
        pass


def append_log(message: str, log_path: Path = LOG_FILE) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    rotate_logs(log_path)
    line = f"[{_now_str()}] [launcher] {message}\n"
    with log_path.open("a", encoding="utf-8", errors="replace") as f:
        f.write(line)


def is_process_alive(pid: int | None) -> bool:
    """Проверяет, существует ли процесс с данным PID."""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(
                SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
            )
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    STILL_ACTIVE = 259
                    return exit_code.value == STILL_ACTIVE
                return True
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def read_state(state_file: Path = STATE_FILE) -> dict:
    if not state_file.exists():
        return {}
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(data: dict, state_file: Path = STATE_FILE) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(state_file)


def clear_state(state_file: Path = STATE_FILE) -> None:
    state_file.unlink(missing_ok=True)


def kill_pid(pid: int | None) -> None:
    if not pid or not is_process_alive(pid):
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    else:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass


def find_python_exe(base_dir: Path = BASE_DIR) -> str:
    """Возвращает интерпретатор Python из .venv (предпочтительно) или текущий."""
    if os.name == "nt":
        candidates = [
            base_dir / ".venv" / "Scripts" / "python.exe",
            base_dir / "venv" / "Scripts" / "python.exe",
        ]
    else:
        candidates = [
            base_dir / ".venv" / "bin" / "python",
            base_dir / "venv" / "bin" / "python",
        ]
    for p in candidates:
        if p.exists():
            return str(p)
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        sibling = exe.with_name("python.exe")
        if sibling.exists():
            return str(sibling)
    return str(exe)


def get_status(state_file: Path = STATE_FILE) -> dict:
    st = read_state(state_file)
    l_pid = st.get("launcher_pid")
    b_pid = st.get("bot_pid")
    l_alive = is_process_alive(l_pid)
    b_alive = is_process_alive(b_pid)
    return {
        "running": bool(l_alive or b_alive),
        "launcher_alive": l_alive,
        "bot_alive": b_alive,
        "launcher_pid": l_pid,
        "bot_pid": b_pid,
        "started_at": st.get("started_at"),
        "restarts": st.get("restarts", 0),
        "last_exit_code": st.get("last_exit_code"),
    }


def stop_bot(state_file: Path = STATE_FILE, log_path: Path = LOG_FILE) -> bool:
    st = read_state(state_file)
    if not st:
        return False
    b_pid = st.get("bot_pid")
    l_pid = st.get("launcher_pid")
    stopped_any = False
    if is_process_alive(b_pid):
        kill_pid(b_pid)
        stopped_any = True
    if is_process_alive(l_pid):
        kill_pid(l_pid)
        stopped_any = True
    clear_state(state_file)
    if stopped_any:
        append_log("Бот остановлен пользователем.", log_path)
    return stopped_any


def tail_logs(lines: int = 40, log_path: Path = LOG_FILE) -> str:
    if not log_path.exists():
        return "Лог-файл пока не создан."
    content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(content[-max(1, lines):])


def run_watchdog(base_dir: Path = BASE_DIR) -> int:
    logs_dir = base_dir / "storage" / "logs"
    state_file = logs_dir / "state.json"
    log_file = logs_dir / "bot.log"
    env_file = base_dir / ".env"

    st = read_state(state_file)
    if is_process_alive(st.get("launcher_pid")) and st.get("launcher_pid") != os.getpid():
        append_log(f"Лаунчер уже запущен (PID={st.get('launcher_pid')}), повторный старт отменён.", log_file)
        return 0

    if not env_file.exists():
        append_log("ОШИБКА: файл .env не найден. Запустите Запуск_и_автозагрузка.cmd для настройки.", log_file)
        return 2

    python_exe = find_python_exe(base_dir)
    bot_script = str(base_dir / "bot.py")
    stop_flag = False
    current_proc: subprocess.Popen | None = None

    def _handle_stop(_signum, _frame):
        nonlocal stop_flag
        stop_flag = True
        if current_proc and current_proc.poll() is None:
            current_proc.terminate()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_stop)
            except (OSError, ValueError):
                pass

    started_at = _now_str()
    restarts = 0
    backoff = 5

    append_log(f"Запуск watchdog (PID={os.getpid()}, Python={python_exe})", log_file)

    try:
        while not stop_flag:
            rotate_logs(log_file)
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"

            t0 = time.monotonic()
            with log_file.open("a", encoding="utf-8", errors="replace") as lf:
                lf.write(f"\n[{_now_str()}] [launcher] Старт bot.py (попытка #{restarts + 1})\n")
                lf.flush()
                current_proc = subprocess.Popen(
                    [python_exe, "-u", bot_script],
                    cwd=str(base_dir),
                    stdout=lf,
                    stderr=subprocess.STDOUT,
                    env=env,
                    creationflags=CREATE_NO_WINDOW,
                )
                write_state(
                    {
                        "launcher_pid": os.getpid(),
                        "bot_pid": current_proc.pid,
                        "started_at": started_at,
                        "restarts": restarts,
                        "last_exit_code": None,
                    },
                    state_file,
                )
                rc = current_proc.wait()

            elapsed = time.monotonic() - t0
            write_state(
                {
                    "launcher_pid": os.getpid(),
                    "bot_pid": None,
                    "started_at": started_at,
                    "restarts": restarts,
                    "last_exit_code": rc,
                },
                state_file,
            )

            if stop_flag or rc == 0:
                append_log(f"bot.py завершил работу (код={rc}). Выход из watchdog.", log_file)
                break

            # Проверяем, не фатальная ли ошибка конфигурации (нет BOT_TOKEN)
            tail = tail_logs(15, log_file)
            if "Не задан BOT_TOKEN" in tail or "Token is invalid" in tail or "Unauthorized" in tail:
                append_log(
                    "ОШИБКА конфигурации/токена Telegram. Автоперезапуск остановлен - проверьте BOT_TOKEN в .env.",
                    log_file,
                )
                return 3

            restarts += 1
            if elapsed > 60:
                backoff = 5
            else:
                backoff = min(backoff * 2, 60)
            append_log(f"bot.py завершился с кодом {rc} через {elapsed:.1f} с. Перезапуск через {backoff} с...", log_file)
            for _ in range(backoff):
                if stop_flag:
                    break
                time.sleep(1)
    finally:
        clear_state(state_file)

    return 0


def main() -> int:
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else "run"
    if cmd == "run":
        return run_watchdog()
    if cmd == "status":
        st = get_status()
        if "--json" in sys.argv:
            print(json.dumps(st, ensure_ascii=False))
        else:
            if st["running"]:
                print(
                    f"СТАТУС: РАБОТАЕТ (launcher PID={st['launcher_pid']}, "
                    f"bot PID={st['bot_pid']}, старт={st['started_at']}, перезапусков={st['restarts']})"
                )
            else:
                print("СТАТУС: ОСТАНОВЛЕН")
        return 0 if st["running"] else 1
    if cmd == "stop":
        ok = stop_bot()
        print("Бот остановлен." if ok else "Бот не был запущен.")
        return 0
    if cmd == "logs":
        n = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 40
        print(tail_logs(n))
        return 0
    print("Использование: launcher.py [run|status|stop|logs [N]]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
