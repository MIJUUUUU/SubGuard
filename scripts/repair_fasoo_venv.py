"""Move DRM-wrapped optional package entry point metadata out of importlib's path."""
from pathlib import Path

venv = Path(__file__).resolve().parent.parent / ".venv"
for path in venv.rglob("entry_points.txt"):
    if path.read_bytes().startswith(b"\x9b DRMONE"):
        backup = path.with_name(path.name + ".fasoo-backup")
        path.rename(backup)
        print(f"Moved {path} -> {backup}")
