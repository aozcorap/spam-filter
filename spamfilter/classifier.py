"""Lernender Spam-Filter (Naive Bayes) mit Mail-Tokenisierung. Nur Standardbibliothek."""
from __future__ import annotations

import email
import json
import math
import re
from collections import Counter
from email import policy
from email.message import Message
from html import unescape
from pathlib import Path

_WORD = re.compile(r"[^\W\d_]{3,20}|\$|€|!{2,}", re.UNICODE)
_URL = re.compile(r"https?://([^/\s\"'<>:]+)", re.I)
_TAG = re.compile(r"<(script|style).*?</\1>|<[^>]+>", re.S | re.I)
_ADDR = re.compile(r"[\w.+-]+@([\w.-]+\.\w+)")


def _body_text(msg: Message) -> str:
    parts: list[str] = []
    for part in msg.walk():
        if part.get_content_maintype() != "text":
            continue
        try:
            text = part.get_content()
        except Exception:
            continue
        if part.get_content_subtype() == "html":
            parts.append(unescape(_TAG.sub(" ", text)))
            parts.extend(_URL.findall(text))
        else:
            parts.append(text)
    return "\n".join(parts)


def tokenize(raw: bytes) -> set[str]:
    """Wandelt eine Roh-Mail in eine Menge von Merkmalen (Tokens) um."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    tokens: set[str] = set()
    sender = str(msg.get("From", ""))
    for dom in _ADDR.findall(sender):
        dom = dom.lower()
        tokens.add("fromdom:" + dom)
        tokens.add("fromtld:" + dom.rsplit(".", 1)[-1])
    for w in _WORD.findall(sender.lower()):
        tokens.add("from:" + w)
    subject = str(msg.get("Subject", ""))
    for w in _WORD.findall(subject.lower()):
        tokens.add("subj:" + w)
    if not subject.strip():
        tokens.add("hdr:nosubject")
    if msg.get("List-Unsubscribe"):
        tokens.add("hdr:listunsub")
    if msg.get("Precedence", "").lower() in ("bulk", "junk"):
        tokens.add("hdr:bulk")
    body = _body_text(msg)
    for w in _WORD.findall(body.lower()):
        tokens.add(w)
    for dom in _URL.findall(body):
        tokens.add("url:" + dom.lower())
    return tokens


MAX_TOKENS = 60000  # Obergrenze fürs Wörterbuch, darüber wird Seltenes aussortiert


class Classifier:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.counts = {"spam": Counter(), "ham": Counter()}
        self.docs = {"spam": 0, "ham": 0}
        if path and path.exists():
            data = json.loads(path.read_text())
            self.docs = data["docs"]
            self.counts = {k: Counter(v) for k, v in data["counts"].items()}

    def prune(self, limit: int = MAX_TOKENS) -> int:
        """Wirft die seltensten Wörter raus, wenn das Wörterbuch zu groß wird. Gibt die Anzahl zurück."""
        total = {t: self.counts["spam"].get(t, 0) + self.counts["ham"].get(t, 0)
                 for t in set(self.counts["spam"]) | set(self.counts["ham"])}
        if len(total) <= limit:
            return 0
        keep = set(sorted(total, key=total.get, reverse=True)[:limit])
        for label in self.counts:
            self.counts[label] = Counter({t: c for t, c in self.counts[label].items() if t in keep})
        return len(total) - len(keep)

    def save(self) -> None:
        if not self.path:
            return
        self.prune()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"docs": self.docs, "counts": self.counts}))
        tmp.replace(self.path)

    def train(self, raw: bytes, label: str) -> None:
        assert label in ("spam", "ham")
        self.docs[label] += 1
        self.counts[label].update(tokenize(raw))

    @property
    def ready(self) -> bool:
        """Erst mit genug Beispielen darf der Filter automatisch verschieben."""
        return self.docs["spam"] >= 30 and self.docs["ham"] >= 30

    def score(self, raw: bytes, top: int = 40) -> float:
        """Spam-Wahrscheinlichkeit 0..1."""
        ns, nh = max(self.docs["spam"], 1), max(self.docs["ham"], 1)
        ratios = []
        for t in tokenize(raw):
            s, h = self.counts["spam"].get(t, 0), self.counts["ham"].get(t, 0)
            if s + h == 0:
                continue
            ps = (s + 0.5) / (ns + 1)
            ph = (h + 0.5) / (nh + 1)
            ratios.append(math.log(ps / ph))
        ratios.sort(key=abs, reverse=True)
        z = sum(ratios[:top])
        z = max(min(z, 50), -50)
        return 1 / (1 + math.exp(-z))
