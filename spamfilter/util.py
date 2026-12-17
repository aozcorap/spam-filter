"""Kleinigkeiten, die Filter und Web-Oberfläche teilen."""
from __future__ import annotations


def addr_of(frm: str) -> str:
    return frm[frm.rfind("<") + 1:].rstrip(">").strip().lower() if "<" in frm else frm.strip().lower()


def is_suspect(m: dict, view: dict, threshold: float = 0.9) -> bool:
    """Mail im Posteingang, die der Filter für Spam hält (und der Nutzer nicht freigegeben hat)."""
    return bool(view.get("ready")) and m.get("score", 0) >= view.get("threshold", threshold) \
        and addr_of(m["from"]) not in set(view.get("whitelist", [])) and not m.get("ok")
