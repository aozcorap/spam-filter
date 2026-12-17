"""IMAP-Zugriff (Standardbibliothek)."""
from __future__ import annotations

import imaplib
import re


class Mailbox:
    def __init__(self, host: str, user: str, password: str, port: int = 993):
        self.conn = imaplib.IMAP4_SSL(host, port)
        self.conn.login(user, password)
        typ, data = self.conn.capability()
        caps = data[0].decode(errors="replace").upper().split() if typ == "OK" and data and data[0] else []
        self._move_ok = "MOVE" in caps

    def close(self) -> None:
        try:
            self.conn.logout()
        except Exception:
            pass

    _current: str | None = None

    def _select(self, folder: str) -> int:
        self._current = None
        typ, data = self.conn.select(f'"{folder}"')
        if typ != "OK":
            raise RuntimeError(f"Ordner nicht gefunden: {folder}")
        self._current = folder
        typ, resp = self.conn.response("UIDVALIDITY")
        return int(resp[0]) if resp and resp[0] else 0

    def uidvalidity(self, folder: str) -> int:
        return self._select(folder)

    def list_uids(self, folder: str, min_uid: int = 1) -> list[int]:
        self._select(folder)
        typ, data = self.conn.uid("SEARCH", None, f"UID {min_uid}:*")
        uids = [int(x) for x in data[0].split()] if data and data[0] else []
        return [u for u in uids if u >= min_uid]

    MAX_BYTES = 250_000

    def fetch(self, folder: str, uid: int) -> tuple[bytes, set[str]]:
        """Liest Flags und die ersten MAX_BYTES der Mail (ohne sie als gelesen zu markieren)."""
        if self._current != folder:
            self._select(folder)
        typ, data = self.conn.uid("FETCH", str(uid), f"(FLAGS BODY.PEEK[]<0.{self.MAX_BYTES}>)")
        if typ != "OK" or not data or not isinstance(data[0], tuple):
            raise RuntimeError(f"Mail {uid} nicht lesbar")
        meta = data[0][0].decode(errors="replace")
        flags = set(re.findall(r"\\\w+", " ".join(re.findall(r"FLAGS \(([^)]*)\)", meta))))
        return data[0][1], flags

    def move(self, folder: str, uid: int, dest: str) -> None:
        self._select(folder)
        if self._move_ok:
            typ, _ = self.conn.uid("MOVE", str(uid), f'"{dest}"')
            if typ != "OK":
                raise RuntimeError("MOVE fehlgeschlagen")
            return
        typ, _ = self.conn.uid("COPY", str(uid), f'"{dest}"')
        if typ != "OK":
            raise RuntimeError("COPY fehlgeschlagen")
        self.conn.uid("STORE", str(uid), "+FLAGS", r"(\Deleted)")
        self.conn.expunge()

    def find_by_mid(self, folder: str, mid: str) -> int | None:
        """UID der Mail mit dieser Message-ID, oder None."""
        if not mid.isascii() or '"' in mid or "\\" in mid or "\n" in mid:
            return None
        self._select(folder)
        typ, data = self.conn.uid("SEARCH", None, "HEADER", "Message-ID", f'"{mid}"')
        uids = data[0].split() if typ == "OK" and data and data[0] else []
        return int(uids[-1]) if uids else None

    def trash_folder(self, default: str = "Trash") -> str:
        """Name des Papierkorb-Ordners (laut Server), sonst `default`."""
        try:
            typ, data = self.conn.list()
            for raw in data or []:
                line = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
                m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?:"(?P<q>(?:[^"\\]|\\.)*)"|(?P<u>\S+))$', line)
                if m and "\\trash" in m.group("flags").lower():
                    return m.group("q") or m.group("u")
        except Exception:
            pass
        return default

    def flags(self, folder: str) -> dict[int, set[str]]:
        """Flags (z. B. \\Seen) aller Mails eines Ordners in einem Aufruf."""
        if self._current != folder:
            self._select(folder)
        try:
            typ, data = self.conn.uid("FETCH", "1:*", "(FLAGS)")
        except Exception:
            return {}
        out: dict[int, set[str]] = {}
        for item in data or []:
            line = item if isinstance(item, bytes) else (item[0] if item else b"")
            text = line.decode(errors="replace")
            u, f = re.search(r"UID (\d+)", text), re.search(r"FLAGS \(([^)]*)\)", text)
            if u and f:
                out[int(u.group(1))] = set(re.findall(r"\\\w+", f.group(1)))
        return out
