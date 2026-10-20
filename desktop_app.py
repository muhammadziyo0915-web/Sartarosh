import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path


LOCK_FILE = Path(__file__).resolve().parent / ".desktop_launcher.lock"


def find_project_root():
    candidates = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir)
        candidates.append(exe_dir.parent)
        candidates.extend(exe_dir.parents)
    else:
        candidates.append(Path(__file__).resolve().parent)
        candidates.append(Path(__file__).resolve().parent.parent)

    for base in candidates:
        if (base / "manage.py").exists() and (base / "bot.py").exists():
            return base
    return Path.cwd()


def port_in_use(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            return sock.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False


def acquire_single_instance(lock_path: Path) -> bool:
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
        os.close(fd)
        return True
    except FileExistsError:
        return False


def release_single_instance(lock_path: Path):
    try:
        lock_path.unlink(missing_ok=True)
    except Exception:
        pass


def start_process(title, cmd, cwd):
    if os.name == "nt":
        return subprocess.Popen(
            cmd,
            cwd=str(cwd),
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            shell=False,
            stdout=None,
            stderr=None,
            stdin=None,
        )
    return subprocess.Popen(cmd, cwd=str(cwd), shell=False)


def main():
    project_root = find_project_root()
    lock_path = project_root / ".desktop_launcher.lock"

    if not acquire_single_instance(lock_path):
        if port_in_use(8000):
            try:
                webbrowser.open_new_tab("http://127.0.0.1:8000/")
            except Exception:
                pass
            print("Barber Aura already running. Existing instance reused.")
            return
        release_single_instance(lock_path)
        if not acquire_single_instance(lock_path):
            print("Another Barber Aura instance is starting.")
            return

    python_exe = Path(sys.executable).resolve()
    if not python_exe.exists():
        venv_py = project_root / ".venv" / "Scripts" / "python.exe"
        if venv_py.exists():
            python_exe = venv_py

    print(f"Project root: {project_root}")
    print(f"Python: {python_exe}")

    if not port_in_use(8000):
        server = start_process(
            "BARBER AURA SERVER",
            [str(python_exe), "manage.py", "runserver", "0.0.0.0:8000"],
            project_root,
        )
    else:
        server = None

    time.sleep(2)
    if server is not None and server.poll() is None:
        bot = start_process(
            "BARBER AURA BOT",
            [str(python_exe), "bot.py"],
            project_root,
        )
    else:
        bot = None

    try:
        webbrowser.open_new_tab("http://127.0.0.1:8000/")
    except Exception:
        pass

    print("Barber Aura desktop launcher is running.")
    print("Press Ctrl+C to stop server and bot.")

    try:
        while True:
            if server is not None and server.poll() is not None:
                break
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        if server is not None and server.poll() is None:
            print("Stopping services...")
            try:
                server.terminate()
                server.wait(timeout=10)
            except Exception:
                try:
                    server.kill()
                except Exception:
                    pass
        if bot is not None and bot.poll() is None:
            try:
                bot.terminate()
                bot.wait(timeout=10)
            except Exception:
                try:
                    bot.kill()
                except Exception:
                    pass
        release_single_instance(lock_path)
        print("Stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
