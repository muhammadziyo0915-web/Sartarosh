import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import ttk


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


def start_process(cmd, cwd, env=None):
    return subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        shell=False,
        stdout=None,
        stderr=None,
        stdin=None,
    )


class BarberAuraApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Barber Aura")
        self.root.geometry("420x220")
        self.root.resizable(False, False)

        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except Exception:
            pass

        self.project_root = find_project_root()
        self.python_exe = Path(sys.executable).resolve()
        if not self.python_exe.exists():
            venv_py = self.project_root / ".venv" / "Scripts" / "python.exe"
            if venv_py.exists():
                self.python_exe = venv_py

        self.server = None
        self.bot = None
        self.status_var = tk.StringVar(value="Ready")
        self.active = False

        title = tk.Label(root, text="Barber Aura CRM", font=("Segoe UI", 18, "bold"))
        title.pack(pady=(18, 8))

        info = tk.Label(root, text="Server va botni ishga tushirish uchun tugmani bosing.", font=("Segoe UI", 10))
        info.pack(pady=(0, 8))

        self.button = ttk.Button(root, text="Start Barber Aura", command=self.start_all)
        self.button.pack(pady=(8, 10), ipadx=18, ipady=8)

        status = tk.Label(root, textvariable=self.status_var, font=("Segoe UI", 10, "bold"), fg="#0b6b3a")
        status.pack()

    def start_all(self):
        if self.active:
            return

        self.active = True
        self.button.config(state="disabled")
        self.status_var.set("Ishga tushirilmoqda...")

        threading.Thread(target=self._run_services, daemon=True).start()

    def _run_services(self):
        try:
            server_env = {**os.environ, "TELEGRAM_BOT_AUTOSTART": "0"}
            self.server = start_process(
                [str(self.python_exe), "manage.py", "runserver", "0.0.0.0:8000"],
                self.project_root,
                env=server_env,
            )
            time.sleep(2)
            self.bot = start_process(
                [str(self.python_exe), "bot.py"],
                self.project_root,
            )

            try:
                webbrowser.open("http://127.0.0.1:8000/")
            except Exception:
                pass

            self.status_var.set("Server va bot ishlayapti. Login sahifasi ochildi.")
            self.root.after(0, lambda: self.button.configure(text="Started"))
            self.root.after(2000, self.root.destroy)

        except Exception as exc:
            self.status_var.set(f"Xatolik: {exc}")
            self.button.config(state="normal")
            self.active = False


def main():
    root = tk.Tk()
    app = BarberAuraApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
