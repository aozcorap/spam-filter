"""Lernendes Verfahren: logistische Regression über Wörter und Eigenschaften der Mail.

Gleiche Schnittstelle wie `Classifier` (train, score, ready, docs, save). Gespeichert werden die gelernten
Beispiele (nur Merkmale, kein Mailtext) und die Gewichte. Neu gelernt wird gesammelt, nicht bei jeder einzelnen Mail.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sys
import time
from pathlib import Path

from .classifier import tokenize2

MAX_PER_CLASS = 800      # ältere Beispiele fallen heraus
REFIT_EVERY = 300        # frühestens alle 5 Minuten neu rechnen
EPOCHS_FULL, EPOCHS_WARM = 25, 10


_MID = re.compile(rb"^message-id:[ \t]*(.+)$", re.I | re.M)


def _sigmoid(z: float) -> float:
    z = max(min(z, 50), -50)
    return 1 / (1 + math.exp(-z))


class Model:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.samples: list[dict] = []   # {"k": Kennung, "y": 0/1, "t": [Merkmale]}
        self.w: dict[str, float] = {}
        self.b = 0.0
        self.dirty = False              # es gibt neue Beispiele, die noch nicht eingerechnet sind
        self.fitted_at = 0.0
        self._changed = False
        self.stamp = None
        if path and path.exists():
            d = json.loads(path.read_text())
            self.samples, self.w, self.b = d["samples"], d["w"], d["b"]
            for smp in self.samples:  # gleiche Merkmale nur einmal im Speicher halten
                smp["t"] = [sys.intern(t) for t in smp["t"]]
            self.dirty, self.fitted_at = d.get("dirty", False), d.get("fitted_at", 0.0)
            self.stamp = self._stamp()

    def _stamp(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except (OSError, AttributeError):
            return None

    def changed_on_disk(self) -> bool:
        """Hat ein anderer Prozess (z. B. der Lernlauf) die Datei verändert?"""
        return self._stamp() != self.stamp

    # ---- Schnittstelle wie Classifier ----
    @property
    def docs(self) -> dict:
        return {"spam": sum(s["y"] for s in self.samples), "ham": sum(1 - s["y"] for s in self.samples)}

    @property
    def ready(self) -> bool:
        d = self.docs
        return bool(self.w) and d["spam"] >= 30 and d["ham"] >= 30

    def train(self, raw: bytes, label: str) -> None:
        assert label in ("spam", "ham")
        toks = sorted(tokenize2(raw))
        mid = _MID.search(raw[:20000])  # gleiche Mail zweimal gelernt zählt einmal, verschiedene Mails mit gleichen Merkmalen zählen einzeln
        key = hashlib.sha1(("\0".join(toks) + "\1" + (mid.group(1).decode(errors="replace").strip() if mid else "")).encode()).hexdigest()[:16]
        y = 1 if label == "spam" else 0
        for s in self.samples:
            if s["k"] == key:
                if s["y"] != y:      # Meinung geändert: das Neueste gilt
                    s["y"] = y
                    self.dirty = self._changed = True
                return
        self.samples.append({"k": key, "y": y, "t": toks})
        same = [i for i, s in enumerate(self.samples) if s["y"] == y]
        if len(same) > MAX_PER_CLASS:
            del self.samples[same[0]]
        self.dirty = self._changed = True

    def score(self, raw: bytes) -> float:
        return self.score_tokens(tokenize2(raw))

    def score_tokens(self, toks) -> float:
        return _sigmoid(self.b + sum(self.w.get(t, 0.0) for t in toks))

    def save(self, force_fit: bool = False) -> None:
        if not self.path:
            return
        if self.dirty and (force_fit or time.time() - self.fitted_at >= REFIT_EVERY):
            self.fit(warm=bool(self.w) and not force_fit)
        if not self._changed:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"samples": self.samples, "w": self.w, "b": self.b, "dirty": self.dirty,
                                   "fitted_at": self.fitted_at}, separators=(",", ":")))
        tmp.replace(self.path)
        d = self.docs
        meta = self.path.with_name(self.path.stem + ".meta.json")  # kleine Kurzfassung für die Web-App
        meta.write_text(json.dumps({"spam": d["spam"], "ham": d["ham"], "ready": self.ready}))
        self.stamp = self._stamp()
        self._changed = False

    # ---- Rechnen ----
    def fit(self, warm: bool = False, l2: float = 3e-4, lr0: float = 0.3, min_df: int = 2) -> None:
        df: dict[str, int] = {}
        for s in self.samples:
            for t in s["t"]:
                df[t] = df.get(t, 0) + 1
        keep = {t for t, n in df.items() if n >= min_df}
        data = [([t for t in s["t"] if t in keep], s["y"]) for s in self.samples]
        n1 = sum(y for _, y in data)
        n0 = len(data) - n1
        if n1 == 0 or n0 == 0:
            return
        wt = {1: len(data) / (2 * n1), 0: len(data) / (2 * n0)}
        w = {t: v for t, v in self.w.items() if t in keep} if warm else {}
        b = self.b if warm else 0.0
        rnd = random.Random(7)
        epochs = EPOCHS_WARM if warm else EPOCHS_FULL
        for ep in range(epochs):
            rnd.shuffle(data)
            lr = lr0 / (1 + 0.15 * ep) * (0.5 if warm else 1.0)
            for toks, y in data:
                z = b + sum(w.get(t, 0.0) for t in toks)
                g = (_sigmoid(z) - y) * wt[y]
                b -= lr * g
                for t in toks:
                    v = w.get(t, 0.0)
                    w[t] = v - lr * (g + l2 * v)
        self.w = {t: round(v, 5) for t, v in w.items() if abs(v) > 1e-4}
        self.b = round(b, 5)
        self.dirty = False
        self.fitted_at = time.time()
        self._changed = True
