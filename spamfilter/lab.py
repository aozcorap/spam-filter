"""Auswertung auf dem Server: wie gut trennen verschiedene Verfahren Spam von normaler Post?
Gibt nur Zahlen aus (die Protokolle sind öffentlich): keine Absender, keine Betreffs, keine Wörter aus Mails."""
from __future__ import annotations

import json
import math
import random
from pathlib import Path

from .classifier import tokenize, tokenize2
from .engine import _headers


def _hard_mids(decisions: Path) -> set[str]:
    """Spam, der im Posteingang lag und vom Filter nicht gemeldet wurde: die schwierigen Fälle."""
    kept, spam = set(), set()
    if decisions.exists():
        for line in decisions.read_text().split("\n"):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("action") == "kept":
                kept.add(r.get("mid"))
            elif r.get("action") == "learned_spam":
                spam.add(r.get("mid"))
    return kept & spam


def collect(mb, spam_folder: str, ham_folder: str, decisions: Path, limit: int = 600) -> list[dict]:
    hard = _hard_mids(decisions)
    rows = []
    for folder, y in ((spam_folder, 1), (ham_folder, 0)):
        for uid in mb.list_uids(folder)[-limit:]:
            try:
                raw, flags = mb.fetch(folder, uid)
            except Exception:
                continue
            mid, _, _ = _headers(raw)
            rows.append({"y": y, "hard": y == 1 and mid in hard, "t1": tokenize(raw), "t2": (t2 := tokenize2(raw)),
                         "t3": {t for t in t2 if not t.startswith(("auth:", "mismatch:", "hn:"))}})
    return rows


# ---------- Verfahren ----------

def sigmoid(z: float) -> float:
    z = max(min(z, 50), -50)
    return 1 / (1 + math.exp(-z))


class NB:
    """Naive Bayes mit wählbarer Auswertung."""
    def __init__(self, key: str, top: int | None, alpha: float, prior: bool):
        self.key, self.top, self.alpha, self.prior = key, top, alpha, prior

    def fit(self, rows):
        self.n = [0, 0]
        self.c = [{}, {}]
        for r in rows:
            self.n[r["y"]] += 1
            d = self.c[r["y"]]
            for t in r[self.key]:
                d[t] = d.get(t, 0) + 1
        return self

    def score(self, tokens) -> float:
        a = self.alpha
        n0, n1 = self.n
        ratios = []
        for t in tokens:
            s, h = self.c[1].get(t, 0), self.c[0].get(t, 0)
            if s + h == 0:
                continue
            ratios.append(math.log(((s + a) / (n1 + 2 * a)) / ((h + a) / (n0 + 2 * a))))
        if self.top:
            ratios.sort(key=abs, reverse=True)
            ratios = ratios[:self.top]
        z = sum(ratios) + (math.log((n1 + 1) / (n0 + 1)) if self.prior else 0)
        return sigmoid(z)


class LR:
    """Logistische Regression (SGD) über vorhandene/fehlende Merkmale."""
    def __init__(self, key: str, epochs: int = 25, lr: float = 0.3, l2: float = 3e-4, min_df: int = 2, boost: float = 1.0):
        self.boost = boost  # Gewicht für Spam, der im Posteingang lag
        self.key, self.epochs, self.lr, self.l2, self.min_df = key, epochs, lr, l2, min_df

    def fit(self, rows):
        df = {}
        for r in rows:
            for t in r[self.key]:
                df[t] = df.get(t, 0) + 1
        keep = {t for t, n in df.items() if n >= self.min_df}
        data = [([t for t in r[self.key] if t in keep], r["y"], self.boost if r.get("hard") else 1.0) for r in rows]
        n1 = sum(y for _, y, _ in data)
        n0 = len(data) - n1
        wt = {1: len(data) / (2 * max(n1, 1)), 0: len(data) / (2 * max(n0, 1))}
        self.w, self.b = {}, 0.0
        rnd = random.Random(7)
        for ep in range(self.epochs):
            rnd.shuffle(data)
            lr = self.lr / (1 + 0.15 * ep)
            for toks, y, boost in data:
                z = self.b + sum(self.w.get(t, 0.0) for t in toks)
                g = (sigmoid(z) - y) * wt[y] * boost
                self.b -= lr * g
                for t in toks:
                    wv = self.w.get(t, 0.0)
                    self.w[t] = wv - lr * (g + self.l2 * wv)
        return self

    def score(self, tokens) -> float:
        return sigmoid(self.b + sum(self.w.get(t, 0.0) for t in tokens))


# Nur diese Merkmalsnamen dürfen ausgegeben werden (feste Eigenschaften, nie Wörter oder Adressen aus Mails)
SICHER = {f"auth:{k}={v}" for k in ("spf", "dkim", "dmarc") for v in ("pass", "fail", "softfail", "neutral", "none", "temperror", "permerror", "policy")}
SICHER |= {"auth:none", "mismatch:retpath", "mismatch:msgid", "mismatch:sender", "mismatch:replyto",
           "ct:plain+html", "ct:html", "ct:plain", "ct:other", "shape:imageonly",
           "subj:shouting", "subj:exclaim", "subj:emoji", "subj:digits"}
for _p, _edges in (("words", (20, 80, 250, 800)), ("links", (0, 3, 10, 30)), ("imgs", (0, 2, 6)), ("subj:len", (20, 45, 80))):
    SICHER |= {f"{_p}:<={e}" for e in _edges} | {f"{_p}:>{_edges[-1]}"}
SICHER = {t.replace("subj:len:", "subj:len") for t in SICHER}

VARIANTEN = {
    "aktuell (NB, Top40, v1)":      lambda: NB("t1", 40, 0.5, False),
    "NB alle Merkmale, Prior, v1":  lambda: NB("t1", None, 1.0, True),
    "NB Top25, Prior, v1":          lambda: NB("t1", 25, 1.0, True),
    "NB Top40, v2 (Zusatzmerkm.)":  lambda: NB("t2", 40, 0.5, False),
    "NB Top25, Prior, v2":          lambda: NB("t2", 25, 1.0, True),
    "LogReg v1":                    lambda: LR("t1"),
    "LogReg v2 (Zusatzmerkm.)":     lambda: LR("t2"),
    "LogReg v2 ohne Prüfmerkmale":  lambda: LR("t3"),
    "LogReg v2, stärker geglättet": lambda: LR("t2", l2=3e-3),
    "LogReg v2, min_df 3":          lambda: LR("t2", min_df=3),
    "LogReg v2, Posteingang x5":    lambda: LR("t2", boost=5),
    "LogReg v2, Posteingang x15":   lambda: LR("t2", boost=15),
}


def auc(pos: list[float], neg: list[float]) -> float:
    allv = sorted([(s, 1) for s in pos] + [(s, 0) for s in neg])
    rank_sum, i = 0.0, 0
    while i < len(allv):
        j = i
        while j < len(allv) and allv[j][0] == allv[i][0]:
            j += 1
        avg = (i + 1 + j) / 2
        rank_sum += avg * sum(y for _, y in allv[i:j])
        i = j
    n1, n0 = len(pos), len(neg)
    return (rank_sum - n1 * (n1 + 1) / 2) / (n1 * n0) if n1 and n0 else float("nan")


def crossval(rows: list[dict], make, folds: int = 5, seed: int = 3) -> list[tuple[float, dict]]:
    idx = list(range(len(rows)))
    random.Random(seed).shuffle(idx)
    out = []
    for k in range(folds):
        test = set(idx[k::folds])
        model = make().fit([rows[i] for i in idx if i not in test])
        key = model.key
        for i in test:
            out.append((model.score(rows[i][key]), rows[i]))
    return out


def report(scored: list[tuple[float, dict]], fpr: float) -> tuple[float, float, float]:
    """Schwelle so wählen, dass höchstens `fpr` der normalen Mails gemeldet werden. Gibt (Schwelle, Treffer alle, Treffer schwierige)."""
    ham = sorted((s for s, r in scored if r["y"] == 0), reverse=True)
    allow = int(len(ham) * fpr)
    thr = ham[allow] if allow < len(ham) else 0.0
    sp = [(s, r) for s, r in scored if r["y"] == 1]
    tp_all = sum(s > thr for s, _ in sp) / max(len(sp), 1)
    hd = [(s, r) for s, r in sp if r["hard"]]
    tp_hard = sum(s > thr for s, _ in hd) / len(hd) if hd else float("nan")
    return thr, tp_all, tp_hard


def run(mb, spam_folder: str, ham_folder: str, decisions: Path) -> None:
    rows = collect(mb, spam_folder, ham_folder, decisions)
    ns = sum(r["y"] for r in rows)
    nh = len(rows) - ns
    nhard = sum(r["hard"] for r in rows)
    print(f"Daten: {ns} Spam (davon {nhard} schwierige: lagen im Posteingang und wurden nicht gemeldet), {nh} normale Mails")
    # Häufigkeit der Zusatzmerkmale (nur Eigenschaften, keine Inhalte)
    for pref in ("auth:", "mismatch:", "ct:", "words:", "links:", "imgs:", "shape:", "subj:"):
        feats = sorted({t for r in rows for t in r["t2"] if t.startswith(pref) and t in SICHER})
        print(f"  {pref}")
        for t in feats:
            s = sum(t in r["t2"] for r in rows if r["y"] == 1)
            h = sum(t in r["t2"] for r in rows if r["y"] == 0)
            print(f"    {t:<28} Spam {100*s/max(ns,1):5.1f} %   normal {100*h/max(nh,1):5.1f} %")
    print()
    print("Treffer bei höchstens 0,5 % / 1 % / 3 % Fehlalarmen unter den normalen Mails (alle Spam | schwierige):")
    for name, make in VARIANTEN.items():
        try:
            sc = crossval(rows, make)
        except Exception as e:  # eine kaputte Variante soll die anderen nicht verhindern
            print(f"{name:<32} Fehler: {type(e).__name__}: {e}")
            continue
        a = auc([s for s, r in sc if r["y"] == 1], [s for s, r in sc if r["y"] == 0])
        cells = []
        for fpr in (0.005, 0.01, 0.03):
            thr, ta, th = report(sc, fpr)
            cells.append(f"{ta*100:3.0f}% | {th*100:3.0f}%")
        print(f"{name:<32} AUC {a:.3f}   " + "    ".join(cells))
        if name.startswith("LogReg"):
            fixed = []
            for t in (0.5, 0.7, 0.8, 0.9, 0.95):
                hamv = [s_ for s_, r in sc if r["y"] == 0]
                spv = [s_ for s_, r in sc if r["y"] == 1]
                fixed.append(f"@{t}: Fehlalarm {100*sum(x > t for x in hamv)/len(hamv):.1f}% Treffer {100*sum(x > t for x in spv)/len(spv):.0f}%")
            print("      feste Schwellen  " + " | ".join(fixed))
            hard = sorted(round(s_, 3) for s_, r in sc if r["hard"])
            print(f"      Posteingangs-Spam einzeln (Spam-Wert, ungesehen getestet): {hard}")
