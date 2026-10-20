import os
import subprocess
from pathlib import Path

PID_FILE = Path(__file__).resolve().parent.parent / ".bot_pid"


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _read_pid() -> int | None:
    try:
        value = PID_FILE.read_text(encoding="utf-8").strip()
        if not value:
            return None
        return int(value)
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


def is_bot_running() -> bool:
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


def start_bot() -> bool:
    if is_bot_running():
        return True
    project_root = _project_root()
    startupinfo = None
    creationflags = 0
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE

    try:
        process = subprocess.Popen(
            ["py", "bot.py"],
            cwd=str(project_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            startupinfo=startupinfo,
            shell=False,
        )
        _write_pid(process.pid)
        return True
    except Exception:
        return False


def stop_bot() -> bool:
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
