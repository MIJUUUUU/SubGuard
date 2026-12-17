"""Undo Fasoo DRM damage to package metadata so importlib can read it again.

- .venv: move DRM-wrapped entry_points.txt files aside (*.fasoo-backup).
- project root: delete a DRM-wrapped *.egg-info folder; `pip install -e .` recreates it and it is not in git.
"""
import shutil
from pathlib import Path

DRM_HEADER = b"\x9b DRMONE"
project = Path(__file__).resolve().parent.parent


def wrapped(path: Path) -> bool:
    return path.is_file() and path.read_bytes().startswith(DRM_HEADER)


for path in (project / ".venv").rglob("entry_points.txt"):
    if wrapped(path):
        backup = path.with_name(path.name + ".fasoo-backup")
        path.rename(backup)
        print(f"Moved {path} -> {backup}")

for folder in project.glob("*.egg-info"):
    if any(wrapped(p) for p in folder.iterdir()):
        shutil.rmtree(folder)
        print(f"Removed DRM-wrapped {folder}")
