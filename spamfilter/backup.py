"""Sicherung des Lernstands: Kopien in data/backups, die letzten Stände bleiben erhalten."""
from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path

log = logging.getLogger(__name__)
FILES = ("model_lr.json", "model_lr.meta.json", "model.json", "state.json", "decisions.jsonl", "push_subs.json", "vapid_private.pem", "vapid_public.txt")
KEEP = 14


def _model_ok(folder: Path) -> bool:
    """Ein leeres oder kaputtes Modell darf keine gute Sicherung verdrängen. Prüft das neue Modell, sonst das alte."""
    try:
        if (folder / "model_lr.json").exists():
            d = json.loads((folder / "model_lr.json").read_text())
            return len(d["samples"]) > 0 and bool(d["w"])
        d = json.loads((folder / "model.json").read_text())
        return d["docs"]["spam"] + d["docs"]["ham"] > 0
    except (OSError, ValueError, KeyError, TypeError):
        return False


def list_backups(data: Path) -> list[Path]:
    root = data / "backups"
    return sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")), key=lambda p: p.name) if root.exists() else []


def snapshot(data: Path, tag: str = "", keep: int = KEEP, now: float | None = None) -> Path | None:
    """Legt eine Sicherung an. Gibt den Ordner zurück, oder None wenn das Modell unbrauchbar ist."""
    if not _model_ok(data):
        log.warning("Sicherung übersprungen: model.json ist leer oder kaputt.")
        return None
    name = time.strftime("%Y-%m-%d_%H%M%S", time.localtime(now)) + (f"_{tag}" if tag else "")
    root = data / "backups"
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f".{name}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    for f in FILES:
        if (data / f).exists():
            shutil.copy2(data / f, tmp / f)
    final = root / name
    tmp.rename(final)
    for old in list_backups(data)[:-keep]:
        shutil.rmtree(old, ignore_errors=True)
    return final


def daily(data: Path, now: float | None = None) -> Path | None:
    """Höchstens eine Sicherung pro Kalendertag."""
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    if any(p.name.startswith(today) for p in list_backups(data)):
        return None
    return snapshot(data, now=now)


def restore(data: Path, name: str = "") -> Path:
    """Spielt die neueste (oder genannte) brauchbare Sicherung zurück. Der aktuelle Stand wird vorher gesichert."""
    cands = [p for p in list_backups(data) if (not name or p.name == name) and _model_ok(p)]
    if not cands:
        raise SystemExit("Keine brauchbare Sicherung gefunden.")
    src = cands[-1]
    snapshot(data, tag="vor-restore")
    for f in FILES:
        if (src / f).exists():
            tmp = data / (f + ".restore")
            shutil.copy2(src / f, tmp)
            tmp.replace(data / f)
    return src
