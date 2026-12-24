"""Ablauf: neue Mails prüfen, aussortieren, aus Korrekturen lernen."""
from __future__ import annotations

import email
import hashlib
import json
import logging
import os
import time
from email.utils import parsedate_to_datetime
from dataclasses import dataclass, field
from email import policy
from pathlib import Path
from typing import Callable, Protocol

from .classifier import Classifier
from .stats import bilanz
from .util import is_suspect

log = logging.getLogger("spamfilter")
HAM_KEEP_SECONDS = 14 * 86400


class MailboxLike(Protocol):
    def uidvalidity(self, folder: str) -> int: ...
    def list_uids(self, folder: str, min_uid: int = 1) -> list[int]: ...
    def fetch(self, folder: str, uid: int) -> tuple[bytes, set[str]]: ...
    def move(self, folder: str, uid: int, dest: str) -> None: ...
    def find_by_mid(self, folder: str, mid: str) -> int | None: ...
    def flags(self, folder: str) -> dict[int, set[str]]: ...


@dataclass
class Settings:
    inbox: str = "INBOX"
    spam_folder: str = "Spam"
    threshold: float = 0.9
    dry_run: bool = True


@dataclass
class State:
    path: Path
    data: dict = field(default_factory=lambda: {
        "folders": {}, "moved": {}, "ham_pending": {}, "whitelist": []})

    @classmethod
    def load(cls, path: Path) -> "State":
        s = cls(path)
        if path.exists():
            s.data.update(json.loads(path.read_text()))
        return s

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data))
        tmp.replace(self.path)


def _headers(raw: bytes) -> tuple[str, str, str]:
    msg = email.message_from_bytes(raw, policy=policy.default)
    mid = str(msg.get("Message-ID", "")).strip()
    frm, subj = str(msg.get("From", "")), str(msg.get("Subject", ""))
    if not mid:
        mid = "h:" + hashlib.sha1(f"{frm}|{subj}|{msg.get('Date','')}".encode()).hexdigest()
    return mid, frm, subj


VIEW_INBOX, VIEW_SPAM, VIEW_FETCH_PER_CYCLE = 150, 60, 80


def _meta(raw: bytes, flags: set[str]) -> dict:
    msg = email.message_from_bytes(raw, policy=policy.default)
    mid, frm, subj = _headers(raw)
    try:
        ts = int(parsedate_to_datetime(str(msg.get("Date", ""))).timestamp())
    except Exception:
        ts = 0
    return {"mid": mid, "from": frm, "subject": subj, "ts": ts, "seen": "\\Seen" in flags}


def _addr(frm: str) -> str:
    return frm[frm.rfind("<") + 1:].rstrip(">").strip().lower() if "<" in frm else frm.strip().lower()


class Engine:
    def __init__(self, mb: MailboxLike, clf: Classifier, state: State, cfg: Settings,
                 decisions: Path, notify: Callable[[str, str], None] | None = None,
                 push: Callable[[str, str, int], None] | None = None):
        self.mb, self.clf, self.st, self.cfg = mb, clf, state, cfg
        self.decisions, self.notify, self.push = decisions, notify, push

    def _log_decision(self, **kw) -> None:
        self.decisions.parent.mkdir(parents=True, exist_ok=True)
        with self.decisions.open("a") as f:
            f.write(json.dumps({"ts": int(time.time()), **kw}, ensure_ascii=False) + "\n")
        self._trim_decisions()

    def _trim_decisions(self, keep: int = 5000) -> None:
        """Hält den Verlauf klein: nur die letzten `keep` Einträge bleiben."""
        try:
            if self.decisions.stat().st_size < keep * 400:  # grobe Vorprüfung, spart das Lesen
                return
            # Nur "\n" trennt Einträge. splitlines() würde auch U+2028 usw. in Betreffs als Zeilenende werten.
            lines = [line for line in self.decisions.read_text().split("\n") if line]
            if len(lines) > keep:
                tmp = self.decisions.with_suffix(".tmp")
                tmp.write_text("\n".join(lines[-keep:]) + "\n")
                tmp.replace(self.decisions)
        except OSError:
            pass

    def _new_uids(self, folder: str) -> list[int]:
        """Neue UIDs seit dem letzten Lauf. Beim allerersten Lauf: nichts (Altbestand ignorieren)."""
        validity = self.mb.uidvalidity(folder)
        fs = self.st.data["folders"].get(folder)
        uids = self.mb.list_uids(folder, 1 if not fs else fs["last_uid"] + 1)
        if not fs or fs["validity"] != validity:
            self.st.data["folders"][folder] = {"validity": validity, "last_uid": max(uids, default=0)}
            return []
        new = [u for u in uids if u > fs["last_uid"]]
        if new:
            fs["last_uid"] = max(new)
        return new

    def baseline(self) -> None:
        """Aktuellen Stand als 'bereits gesehen' markieren."""
        for folder in (self.cfg.inbox, self.cfg.spam_folder):
            v = self.mb.uidvalidity(folder)
            uids = self.mb.list_uids(folder, 1)
            self.st.data["folders"][folder] = {"validity": v, "last_uid": max(uids, default=0)}
        self.st.save()

    def _reload(self) -> None:
        """Modell und Stand von der Platte holen: `train` läuft in einem anderen Prozess."""
        if self.clf.path and self.clf.path.exists() and getattr(self.clf, "changed_on_disk", lambda: True)():
            self.clf = type(self.clf)(self.clf.path)
        if self.st.path.exists():
            self.st = State.load(self.st.path)

    def run_once(self) -> dict:
        self._reload()
        self.process_feedback()
        stats = {"spam_learned": 0, "ham_learned": 0, "moved": 0, "would_move": 0, "checked": 0}
        now = time.time()
        # 1. Vom Nutzer markierter Spam -> lernen (eigene Verschiebungen überspringen)
        for uid in self._new_uids(self.cfg.spam_folder):
            raw, _ = self.mb.fetch(self.cfg.spam_folder, uid)
            mid, frm, subj = _headers(raw)
            if mid in self.st.data["moved"]:
                continue
            self.clf.train(raw, "spam")
            stats["spam_learned"] += 1
            self._log_decision(action="learned_spam", mid=mid, frm=frm, subject=subj)
        # 2. Neue Mails im Posteingang
        for uid in self._new_uids(self.cfg.inbox):
            raw, flags = self.mb.fetch(self.cfg.inbox, uid)
            mid, frm, subj = _headers(raw)
            stats["checked"] += 1
            if mid in self.st.data["moved"]:  # Nutzer hat Mail zurückgeholt -> Fehler korrigieren
                del self.st.data["moved"][mid]
                self.clf.train(raw, "ham")
                self.st.data["whitelist"].append(_addr(frm))
                stats["ham_learned"] += 1
                self._log_decision(action="rescued", mid=mid, frm=frm, subject=subj)
                continue
            if _addr(frm) in self.st.data["whitelist"]:
                continue
            score = self.clf.score(raw)
            if self.clf.ready and score >= self.cfg.threshold:
                if self.cfg.dry_run:
                    stats["would_move"] += 1
                    self._log_decision(action="would_move", mid=mid, frm=frm, subject=subj, score=round(score, 3))
                else:
                    self.mb.move(self.cfg.inbox, uid, self.cfg.spam_folder)
                    self.st.data["moved"][mid] = now
                    stats["moved"] += 1
                    self._log_decision(action="moved", mid=mid, frm=frm, subject=subj, score=round(score, 3))
                    if self.notify:
                        self.notify("Spam aussortiert", f"{frm}\n{subj}")
            else:
                self.st.data["ham_pending"][str(uid)] = {"ts": now, "mid": mid}
                self._log_decision(action="kept", mid=mid, frm=frm, subject=subj, score=round(score, 3), ready=self.clf.ready)
        # 3. Gelesene Mails im Posteingang gelten als echte Post -> lernen
        for uid_s, info in list(self.st.data["ham_pending"].items()):
            if now - info["ts"] > HAM_KEEP_SECONDS:
                del self.st.data["ham_pending"][uid_s]
                continue
            try:
                raw, flags = self.mb.fetch(self.cfg.inbox, int(uid_s))
            except Exception:
                del self.st.data["ham_pending"][uid_s]  # verschoben/gelöscht
                continue
            if "\\Seen" in flags:
                self.clf.train(raw, "ham")
                stats["ham_learned"] += 1
                del self.st.data["ham_pending"][uid_s]
        self._check_gone(now)
        view = self.update_view()
        self._maybe_push(view, stats["moved"])
        # Alte 'moved'-Einträge nach 30 Tagen vergessen
        self.st.data["moved"] = {k: v for k, v in self.st.data["moved"].items() if now - v < 30 * 86400}
        self.clf.save()
        self.st.save()
        return stats

    def _check_gone(self, now: float) -> None:
        """Gemeldete Mails ohne Entscheidung, die nicht mehr im Posteingang liegen, als 'gone' vermerken.
        Läuft höchstens alle 10 Minuten und nur für die letzten 30 Tage, damit die Bilanz nicht 'offen' bleibt."""
        if now - self.st.data.get("gone_checked", 0) < 600:
            return
        self.st.data["gone_checked"] = now
        try:
            rows = [json.loads(l) for l in self.decisions.read_text().split("\n") if l.strip()]
        except (OSError, ValueError):
            return
        for o in bilanz(rows)["offen"]:
            if now - o["ts"] > 30 * 86400:
                continue
            try:
                uid = self.mb.find_by_mid(self.cfg.inbox, o["mid"])
            except Exception:
                return  # Verbindung weg: später nochmal
            if uid is None:
                self._log_decision(action="gone", mid=o["mid"], frm=o.get("frm", ""), subject="")

    def process_feedback(self) -> None:
        """Rückmeldungen aus der Web-Oberfläche ('kein Spam') lernen."""
        fb = self.decisions.parent / "feedback.jsonl"
        pending = self.st.data.setdefault("pending_ham", [])
        if fb.exists():
            tmp = fb.with_suffix(".processing")
            os.replace(fb, tmp)
            for line in tmp.read_text().split("\n"):
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("label") == "ham" and r.get("mid"):
                    pending.append({"mid": r["mid"], "frm": r.get("frm", ""), "ts": time.time()})
                elif r.get("label") == "deleted" and r.get("mid"):
                    self._log_decision(action="deleted", mid=r["mid"], frm=r.get("frm", ""), subject=r.get("subject", ""))
            tmp.unlink()
        keep = []
        for item in pending:
            addr = _addr(item["frm"])
            if addr and addr not in self.st.data["whitelist"]:
                self.st.data["whitelist"].append(addr)
            self.st.data["moved"].pop(item["mid"], None)
            uid = None
            try:
                uid = self.mb.find_by_mid(self.cfg.inbox, item["mid"])
            except Exception:
                pass
            if uid is not None:
                raw, _ = self.mb.fetch(self.cfg.inbox, uid)
                self.clf.train(raw, "ham")
                self._log_decision(action="learned_ham", mid=item["mid"], frm=item["frm"], subject="")
            elif time.time() - item["ts"] < 3600:
                keep.append(item)  # Mail ist evtl. noch unterwegs, später nochmal versuchen
        self.st.data["pending_ham"] = keep

    def _maybe_push(self, view: dict, moved_now: int) -> None:
        """Eine Sammel-Nachricht pro Durchlauf: neu aussortiert und/oder mehr Spam-Verdacht als zuletzt."""
        sus = sum(1 for m in view.get("inbox", []) if is_suspect(m, view, self.cfg.threshold))
        last = self.st.data.get("last_sus")
        self.st.data["last_sus"] = sus
        parts = []
        if moved_now:
            parts.append(f"{moved_now} Mail{'s' if moved_now != 1 else ''} als Spam aussortiert")
        if sus > (last or 0):
            parts.append(f"{sus} Spam-Verdacht im Posteingang")
        if parts and self.push:
            try:
                self.push("Spam-Filter", ", ".join(parts), sus)
            except Exception as e:
                log.warning("Push fehlgeschlagen: %s", e)

    def update_view(self) -> dict:
        """Schreibt eine Kopie der letzten Mails (Posteingang + Spam-Ordner) für die Web-Oberfläche."""
        cache = self.st.data.setdefault("view_cache", {})
        fresh: dict[str, dict] = {}
        fetched = 0
        out = {}
        for name, folder, limit in (("inbox", self.cfg.inbox, VIEW_INBOX), ("spam", self.cfg.spam_folder, VIEW_SPAM)):
            validity = self.mb.uidvalidity(folder)
            rows = []
            try:
                flagmap = self.mb.flags(folder)
            except Exception:
                flagmap = {}
            for uid in self.mb.list_uids(folder)[-limit:][::-1]:
                key = f"{validity}:{folder}:{uid}"
                meta = cache.get(key)
                if meta is None:
                    if fetched >= VIEW_FETCH_PER_CYCLE:
                        continue
                    try:
                        raw, flags = self.mb.fetch(folder, uid)
                    except Exception:
                        continue
                    fetched += 1
                    meta = _meta(raw, flags)
                    meta["score"] = round(self.clf.score(raw), 3) if name == "inbox" and self.clf.ready else 0.0
                meta["uid"], meta["uv"] = uid, validity  # damit die Web-App die Mail auch ohne brauchbare Message-ID findet
                if uid in flagmap:  # gelesen/ungelesen kann sich in Outlook oder am Handy ändern
                    meta["seen"] = "\\Seen" in flagmap[uid]
                fresh[key] = meta
                rows.append(meta)
            rows.sort(key=lambda m: m["ts"], reverse=True)
            out[name] = rows
        self.st.data["view_cache"] = fresh
        out.update(ts=int(time.time()), ready=self.clf.ready, threshold=self.cfg.threshold,
                   whitelist=list(self.st.data["whitelist"]))
        path = self.decisions.parent / "view.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False))
        os.replace(tmp, path)
        return out

    def sweep(self, limit: int = 300) -> dict:
        """Einmalige Prüfung der Mails, die schon im Posteingang liegen.
        Trockenlauf: nur melden. Scharf: verschieben und als Spam lernen (der Nutzer hat vorher geprüft)."""
        self._reload()
        stats = {"checked": 0, "would_move": 0, "moved": 0, "skipped_whitelist": 0, "not_ready": not self.clf.ready}
        now = time.time()
        if not self.clf.ready:
            return stats
        for uid in self.mb.list_uids(self.cfg.inbox)[-limit:]:
            try:
                raw, flags = self.mb.fetch(self.cfg.inbox, uid)
            except Exception:
                continue
            mid, frm, subj = _headers(raw)
            stats["checked"] += 1
            if _addr(frm) in self.st.data["whitelist"]:
                stats["skipped_whitelist"] += 1
                continue
            score = self.clf.score(raw)
            if score < self.cfg.threshold:
                continue
            if self.cfg.dry_run:
                stats["would_move"] += 1
                self._log_decision(action="would_move", mid=mid, frm=frm, subject=subj, score=round(score, 3), via="sweep")
            else:
                self.mb.move(self.cfg.inbox, uid, self.cfg.spam_folder)
                self.clf.train(raw, "spam")
                self.st.data["moved"][mid] = now
                stats["moved"] += 1
                self._log_decision(action="moved", mid=mid, frm=frm, subject=subj, score=round(score, 3), via="sweep")
        self.clf.save()
        self.st.save()
        return stats

    def bootstrap(self, ham_folders: list[str], limit: int = 600) -> dict:
        """Startwissen: Spam-Ordner = Spam, gelesene Mails im Posteingang/Archiv = normale Post.
        Ungelesene Mails zählen nicht: darunter kann Spam sein, den du noch nicht markiert hast."""
        out = {"spam": 0, "ham": 0}
        for folder, label in [(self.cfg.spam_folder, "spam")] + [(f, "ham") for f in ham_folders]:
            for uid in self.mb.list_uids(folder)[-limit:]:
                try:
                    raw, flags = self.mb.fetch(folder, uid)
                except Exception:
                    continue
                if label == "ham" and "\\Seen" not in flags:
                    continue
                self.clf.train(raw, label)
                out[label] += 1
        self.clf.save(force_fit=True)
        self.st.data["view_cache"] = {}  # alle Mails mit dem neuen Modell neu bewerten
        self.baseline()
        return out
