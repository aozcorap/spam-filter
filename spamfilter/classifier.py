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


_AUTH = re.compile(r"\b(spf|dkim|dmarc)=(pass|fail|softfail|neutral|none|temperror|permerror|policy)", re.I)
_IMG = re.compile(r"<img\b", re.I)
_HREF = re.compile(r"https?://", re.I)


def _regdom(addr_or_host: str) -> str:
    m = _ADDR.search(addr_or_host)
    host = (m.group(1) if m else addr_or_host).strip("<> ").lower()
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _bucket(n: int, edges: tuple[int, ...]) -> str:
    for e in edges:
        if n <= e:
            return f"<={e}"
    return f">{edges[-1]}"


def extra_features(raw: bytes) -> set[str]:
    """Zusatzmerkmale: Echtheitsprüfungen, Struktur der Mail, Absender-Unstimmigkeiten. Keine Inhalte, nur Eigenschaften."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    f: set[str] = set()
    auth = " ".join(str(msg.get(h, "")) for h in ("Authentication-Results", "Received-SPF", "ARC-Authentication-Results"))
    for k, v in _AUTH.findall(auth):
        f.add(f"auth:{k.lower()}={v.lower()}")
    if not _AUTH.search(auth):
        f.add("auth:none")
    frm = _regdom(str(msg.get("From", "")))
    for hdr, tag in (("Return-Path", "retpath"), ("Message-ID", "msgid"), ("Sender", "sender"), ("Reply-To", "replyto")):
        val = str(msg.get(hdr, ""))
        if val and frm and _regdom(val.replace("<", "").replace(">", "")) != frm:
            f.add(f"mismatch:{tag}")
    for name in {k.lower() for k in msg.keys()}:
        if name.startswith("x-") or name in ("list-unsubscribe", "list-id", "precedence", "feedback-id", "reply-to", "sender"):
            f.add("hn:" + name)
    has_plain = has_html = False
    html_len = text_len = imgs = links = 0
    for part in msg.walk():
        if part.get_content_maintype() != "text":
            if part.get_content_maintype() == "image":
                imgs += 1
            continue
        try:
            body = part.get_content()
        except Exception:
            continue
        if part.get_content_subtype() == "html":
            has_html = True
            imgs += len(_IMG.findall(body))
            links += len(_HREF.findall(body))
            text_len += len(unescape(_TAG.sub(" ", body)).split())
            html_len += len(body)
        else:
            has_plain = True
            links += len(_HREF.findall(body))
            text_len += len(body.split())
    f.add("ct:" + ("plain+html" if has_plain and has_html else "html" if has_html else "plain" if has_plain else "other"))
    f.add("words:" + _bucket(text_len, (20, 80, 250, 800)))
    f.add("links:" + _bucket(links, (0, 3, 10, 30)))
    f.add("imgs:" + _bucket(imgs, (0, 2, 6)))
    if has_html and imgs and text_len < 40:
        f.add("shape:imageonly")
    subj = str(msg.get("Subject", ""))
    letters = [c for c in subj if c.isalpha()]
    if len(letters) > 6 and sum(c.isupper() for c in letters) / len(letters) > 0.6:
        f.add("subj:shouting")
    if subj.count("!") >= 1:
        f.add("subj:exclaim")
    if any(ord(c) > 0x2600 for c in subj):
        f.add("subj:emoji")
    if sum(c.isdigit() for c in subj) >= 4:
        f.add("subj:digits")
    f.add("subj:len" + _bucket(len(subj), (20, 45, 80)))
    return f


def tokenize2(raw: bytes) -> set[str]:
    """Wie `tokenize`, plus Zusatzmerkmale."""
    return tokenize(raw) | extra_features(raw)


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

    def save(self, force_fit: bool = False) -> None:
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
