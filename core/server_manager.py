import os
import subprocess
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PID_FILE = ROOT / ".server_pid"


def _read_pid() -> int | None:
    try:
        value = PID_FILE.read_text(encoding="utf-8").strip()
        return int(value) if value else None
    except Exception:
        return None


def _write_pid(pid: int) -> None:
    try:
        PID_FILE.write_text(str(pid), encoding="utf-8")
    except Exception:
        pass


def _remove_pid() -> None:
    try:
        PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def _is_windows_pid_alive(pid: int) -> bool:
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x100000, False, pid)
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


def is_server_running() -> bool:
    pid = _read_pid()
    if pid is None:
        return False
    if os.name == "nt":
        return _is_windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        _remove_pid()
        return False


def start_server() -> bool:
    if is_server_running():
        try:
            webbrowser.open("http://127.0.0.1:8000/")
        except Exception:
            pass
        return True

    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE

    try:
        process = subprocess.Popen(
            [sys.executable, "manage.py", "runserver", "0.0.0.0:8000"],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            startupinfo=startupinfo,
            shell=False,
        )
        _write_pid(process.pid)
        try:
            webbrowser.open("http://127.0.0.1:8000/")
        except Exception:
            pass
        return True
    except Exception:
        return False


def stop_server() -> bool:
    pid = _read_pid()
    if pid is None:
        return False
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, check=False)
        else:
            os.kill(pid, 15)
    except Exception:
        return False
    finally:
        _remove_pid()
    return True
