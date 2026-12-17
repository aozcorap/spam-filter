"""Web-Push (Benachrichtigungen aufs Handy/den Mac): Schlüssel, Geräte-Liste, Versand."""
from __future__ import annotations

import base64
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def _lock(d: Path):
    d.mkdir(parents=True, exist_ok=True)
    with open(d / ".push.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def ensure_keys(d: Path) -> str:
    """Erzeugt beim ersten Aufruf ein Schlüsselpaar und liefert den öffentlichen Schlüssel."""
    priv, pub = d / "vapid_private.pem", d / "vapid_public.txt"
    with _lock(d):
        if priv.exists() and pub.exists():
            return pub.read_text().strip()
        from cryptography.hazmat.primitives import serialization
        from py_vapid import Vapid
        v = Vapid()
        v.generate_keys()
        tmp = priv.with_suffix(".tmp")
        v.save_key(str(tmp))
        os.chmod(tmp, 0o600)
        os.replace(tmp, priv)
        raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        key = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        pub.write_text(key)
        return key


def load_subs(d: Path) -> list[dict]:
    try:
        return json.loads((d / "push_subs.json").read_text())
    except (OSError, ValueError):
        return []


def _save_subs(d: Path, subs: list[dict]) -> None:
    tmp = d / "push_subs.tmp"
    tmp.write_text(json.dumps(subs))
    os.replace(tmp, d / "push_subs.json")


def add_sub(d: Path, sub: dict) -> bool:
    keys = sub.get("keys") or {}
    if not str(sub.get("endpoint", "")).startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        return False
    clean = {"endpoint": sub["endpoint"], "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}}
    with _lock(d):
        subs = [s for s in load_subs(d) if s["endpoint"] != clean["endpoint"]][-9:]  # höchstens 10 Geräte
        _save_subs(d, subs + [clean])
    return True


def send_all(d: Path, title: str, body: str, badge: int, contact: str) -> int:
    """Schickt eine Nachricht an alle angemeldeten Geräte. Liefert die Zahl der erfolgreichen Sendungen."""
    subs = load_subs(d)
    if not subs:
        return 0
    ensure_keys(d)
    from pywebpush import WebPushException, webpush
    payload = json.dumps({"title": title, "body": body, "badge": badge}, ensure_ascii=False)
    ok, keep = 0, []
    for s in subs:
        try:
            webpush(subscription_info=s, data=payload, vapid_private_key=str(d / "vapid_private.pem"),
                    vapid_claims={"sub": contact}, ttl=3600)
            ok += 1
            keep.append(s)
        except WebPushException as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code not in (404, 410):  # 404/410: Gerät hat sich abgemeldet
                keep.append(s)
        except Exception:
            keep.append(s)
    if len(keep) != len(subs):
        with _lock(d):
            current = load_subs(d)
            dead = {s["endpoint"] for s in subs} - {s["endpoint"] for s in keep}
            _save_subs(d, [s for s in current if s["endpoint"] not in dead])
    return ok
