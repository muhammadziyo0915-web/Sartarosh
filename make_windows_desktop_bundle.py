from pathlib import Path
import zipfile

root = Path(__file__).resolve().parent
output = root / "barber_aura_windows_desktop_bundle.zip"

include = [
    "START_BARBER_AURA.bat",
    "RUN_BOT.bat",
    "manage.py",
    "requirements.txt",
    "db.sqlite3",
    "README.md",
    "bot.py",
    "bot_lang.json",
    "translit.py",
    "desktop_shortcut.vbs",
    "config",
    "core",
    "media",
    ".env",
]

with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for item in include:
        p = root / item
        if not p.exists():
            continue
        if p.is_dir():
            for file_path in sorted(p.rglob("*")):
                if file_path.is_file():
                    rel = file_path.relative_to(root)
                    zf.write(file_path, rel.as_posix())
        else:
            rel = p.relative_to(root)
            zf.write(p, rel.as_posix())

print(f"Created: {output}")
