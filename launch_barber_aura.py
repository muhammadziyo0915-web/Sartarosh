import ctypes
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SERVER_PID_FILE = ROOT / ".server_pid"
SERVER_LOG_FILE = ROOT / ".server.log"
URL = "http://127.0.0.1:8000/"


def _python_exe() -> str:
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    if venv_py.exists():
        return str(venv_py)
    return sys.executable


def _is_port_open(host: str = "127.0.0.1", port: int = 8000) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.35):
            return True
    except OSError:
        return False


def _ensure_server_started() -> None:
    if _is_port_open():
        return

    py = _python_exe()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE

    subprocess.run(
        [py, "manage.py", "migrate", "--noinput"],
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        startupinfo=startupinfo,
        check=False,
    )

    log_fh = open(SERVER_LOG_FILE, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [py, "manage.py", "runserver", "0.0.0.0:8000", "--noreload"],
        cwd=str(ROOT),
        env={**os.environ, "TELEGRAM_BOT_AUTOSTART": "0"},
        stdin=subprocess.DEVNULL,
        stdout=log_fh,
        stderr=log_fh,
        creationflags=creationflags,
        startupinfo=startupinfo,
        shell=False,
    )
    log_fh.close()
    try:
        SERVER_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    except Exception:
        pass


def _ensure_bot_started() -> None:
    try:
        from dotenv import dotenv_values

        env_file = ROOT / ".env"
        vals = dotenv_values(env_file) if env_file.exists() else {}
        token = (vals.get("TELEGRAM_BOT_TOKEN") or "").strip()
        if not token or token.startswith(("PASTE_", "YOUR_")):
            return

        sys.path.insert(0, str(ROOT))
        from core.bot_manager import is_bot_running, start_bot

        if not is_bot_running():
            start_bot()
    except Exception:
        pass


def _wait_for_http(timeout_sec: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{URL}login/", timeout=1.0) as resp:
                if resp.status < 500:
                    return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def _open_app_window() -> None:
    candidates = [
        Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LocalAppData", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for browser in candidates:
        if browser.exists():
            subprocess.Popen(
                [str(browser), f"--app={URL}", "--new-window"],
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
            return
    webbrowser.open(URL)


def _alert(msg: str) -> None:
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(0, msg, "Barber Aura CRM", 0x10)
    else:
        print(msg)


def main() -> None:
    try:
        _ensure_server_started()
        _ensure_bot_started()
        if not _wait_for_http():
            _alert(
                "Barber Aura serveri 15 soniya ichida javob bermadi.\n"
                f"Tafsilotlar: {SERVER_LOG_FILE}"
            )
            return
        _open_app_window()
    except Exception as exc:
        _alert(f"Barber Aura ishga tushirishda xatolik: {exc}")


if __name__ == "__main__":
    main()
