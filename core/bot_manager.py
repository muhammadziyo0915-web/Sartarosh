import os
import subprocess
import sys
from pathlib import Path

PID_FILE = Path(__file__).resolve().parent.parent / ".bot_pid"
LOG_FILE = Path(__file__).resolve().parent.parent / ".bot.log"


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _python_executable() -> str:
    exe = Path(sys.executable)
    if exe.exists() and "python" in exe.name.lower():
        return str(exe)
    venv_py = _project_root() / ".venv" / "Scripts" / "python.exe"
    if venv_py.exists():
        return str(venv_py)
    return "py"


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
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def is_bot_running() -> bool:
    pid = _read_pid()
    if pid is None:
        return False
    if os.name == "nt":
        alive = _is_windows_pid_alive(pid)
        if not alive:
            _remove_pid()
        return alive
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        _remove_pid()
        return False


def start_bot() -> bool:
    if is_bot_running():
        return True

    # Bitta marta ishga tushirish uchun vaqtinchalik start lock.
    lock_file = _project_root() / ".bot_start.lock"
    try:
        lock_file.touch(exist_ok=False)
    except FileExistsError:
        # Boshqa boshlash jarayoni tugashini kutamiz.
        import time

        for _ in range(40):
            time.sleep(0.1)
            if is_bot_running():
                return True
            if not lock_file.exists():
                break
        try:
            lock_file.unlink(missing_ok=True)
        except Exception:
            pass
    except Exception:
        return False

    try:
        if is_bot_running():
            return True
        project_root = _project_root()
        startupinfo = None
        creationflags = 0
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        log_fh = open(LOG_FILE, "a", encoding="utf-8")
        process = subprocess.Popen(
            [_python_executable(), "bot.py"],
            cwd=str(project_root),
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            creationflags=creationflags,
            startupinfo=startupinfo,
            shell=False,
        )
        log_fh.close()
        _write_pid(process.pid)
        return True
    except Exception:
        return False
    finally:
        try:
            lock_file.unlink(missing_ok=True)
        except Exception:
            pass


def stop_bot() -> bool:
    pid = _read_pid()
    if pid is None:
        return False
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            os.kill(pid, 15)
    except Exception:
        return False
    finally:
        _remove_pid()
    return True
