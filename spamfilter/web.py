"""Web-Oberfläche (Handy-tauglich): Postfach ansehen, Spam markieren, Fehlgriffe zurückholen."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
from html import escape
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from .classifier import Classifier

CSS = """*{box-sizing:border-box}body{font:16px/1.4 system-ui,-apple-system,sans-serif;margin:0;background:#f4f4f6;color:#111}
header{background:#1c2733;color:#fff;padding:14px 16px;font-weight:700}
nav{display:flex;background:#1c2733}nav a{flex:1;text-align:center;padding:10px 4px;color:#b8c2cc;text-decoration:none;font-size:15px;border-bottom:3px solid transparent}
nav a.on{color:#fff;border-color:#4aa3df}
main{padding:12px;max-width:640px;margin:auto}
.stat{font-size:13px;color:#555;margin:2px 0 8px}
.h{font-size:13px;text-transform:uppercase;letter-spacing:.04em;color:#555;margin:16px 2px 4px}
.card{background:#fff;border-radius:10px;padding:12px;margin:8px 0;box-shadow:0 1px 3px #0002}
.card.sus{border-left:5px solid #c0392b}
.s{color:#555;font-size:13px;word-break:break-word}.subj{font-weight:600;word-break:break-word}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#2471a3;margin-right:6px}
.row{display:flex;gap:8px;margin-top:8px}.row form{flex:1;margin:0}
button{font:inherit;font-size:15px;padding:11px 8px;border:0;border-radius:8px;background:#2471a3;color:#fff;width:100%;cursor:pointer}
button.red{background:#c0392b}button.grey{background:#e3e6ea;color:#222}
.msg{background:#e8f4ea;border:1px solid #b7dfbf;border-radius:8px;padding:10px;margin:8px 0}
.warn{background:#fff4e0;border:1px solid #f0d49a}
input{font-size:16px;padding:10px;width:100%}
.badge{font-size:11px;color:#fff;background:#c0392b;border-radius:4px;padding:2px 6px;margin-left:4px}
.tag{font-size:11px;color:#fff;background:#c0392b;border-radius:4px;padding:2px 6px}.tag.would_move{background:#d68910}.tag.rescued{background:#27ae60}
.tag.learned_ham{background:#27ae60}"""

LABEL = {"moved": "Aussortiert", "would_move": "Wäre aussortiert", "rescued": "Zurückgeholt",
         "learned_spam": "Als Spam gelernt", "learned_ham": "Als normal gelernt", "kept": "Behalten"}


def page(body: str, tab: str = "", title: str = "Spam-Filter") -> bytes:
    def a(href, name, label):
        return f"<a href='{href}' class='{'on' if tab == name else ''}'>{label}</a>"
    nav = f"<nav>{a('/', 'inbox', 'Posteingang')}{a('/spam', 'spam', 'Spam-Ordner')}{a('/log', 'log', 'Verlauf')}</nav>" if tab else ""
    return (f"<!doctype html><html lang=de><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{escape(title)}</title>"
            f"<style>{CSS}</style><header>Spam-Filter</header>{nav}<main>{body}</main></html>").encode()


def _fmt(ts: int) -> str:
    return time.strftime("%d.%m. %H:%M", time.localtime(ts)) if ts else ""


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def read_decisions(path: Path, limit: int = 100) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines()[-2000:]:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return [r for r in rows[::-1] if r.get("action") in LABEL and r["action"] != "kept"][:limit]


def make_handler(token: str, data: Path, mailbox_factory, spam_folder: str, inbox: str, threshold: float = 0.9):
    session = hmac.new(token.encode(), b"session", hashlib.sha256).hexdigest()
    lock = threading.Lock()
    view_path = data / "view.json"

    def save_view(v: dict) -> None:
        tmp = view_path.with_suffix(".web")
        tmp.write_text(json.dumps(v, ensure_ascii=False))
        os.replace(tmp, view_path)

    def feedback(mid: str, frm: str) -> None:
        with (data / "feedback.jsonl").open("a") as f:
            f.write(json.dumps({"mid": mid, "frm": frm, "label": "ham"}, ensure_ascii=False) + "\n")

    def suspects(v: dict) -> list[dict]:
        white = set(v.get("whitelist", []))
        out = []
        for m in v.get("inbox", []):
            frm = m["from"]
            addr = frm[frm.rfind("<") + 1:].rstrip(">").strip().lower() if "<" in frm else frm.strip().lower()
            if v.get("ready") and m.get("score", 0) >= v.get("threshold", threshold) and addr not in white and not m.get("ok"):
                out.append(m)
        return out

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body: bytes, code=200, headers=()):
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, to="/", headers=()):
            self._send(b"", 303, [("Location", to), *headers])

        def _authed(self) -> bool:
            c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            return "s" in c and hmac.compare_digest(c["s"].value, session)

        def _form(self) -> dict:
            n = min(int(self.headers.get("Content-Length", 0)), 8192)
            return {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}

        def _login_page(self, err=""):
            self._send(page(f"<div class=card><form method=post action=/login>{err}"
                            "<input type=password name=t placeholder=Zugangscode autofocus>"
                            "<div class=row><button>Anmelden</button></div></form></div>"))

        # ---------- Ansichten ----------
        def _mail_card(self, m: dict, buttons: str, sus: bool = False) -> str:
            dot = "" if m.get("seen") else "<span class=dot></span>"
            badge = f"<span class=badge>Spam-Verdacht {int(m.get('score', 0) * 100)} %</span>" if sus else ""
            return (f"<div class='card{' sus' if sus else ''}'><div class=subj>{dot}{escape(m['subject'] or '(kein Betreff)')}</div>"
                    f"<div class=s>{escape(m['from'])}</div><div class=s>{_fmt(m['ts'])}{badge}</div>{buttons}</div>")

        def _btn(self, op: str, mid: str, label: str, cls: str = "") -> str:
            return (f"<form method=post action=/act><input type=hidden name=op value={op}>"
                    f"<input type=hidden name=mid value=\"{escape(mid, True)}\">"
                    f"<button class='{cls}'>{label}</button></form>")

        def _status(self, v: dict) -> str:
            clf = Classifier(data / "model.json")
            age = f" Stand: {_fmt(v['ts'])}." if v.get("ts") else ""
            return (f"<div class=stat>Gelernt: {clf.docs['spam']} Spam, {clf.docs['ham']} normale Mails. "
                    f"{'Filter aktiv.' if clf.ready else 'Noch zu wenig Beispiele, es wird nichts verschoben.'}{age}</div>")

        def _view_inbox(self, msg: str):
            v = read_json(view_path, None)
            body = []
            if msg:
                body.append(f"<div class=msg>{escape(msg)}</div>")
            if not v:
                body.append("<div class='msg warn'>Die Ansicht wird gerade aufgebaut. In ein bis zwei Minuten neu laden.</div>")
                return self._send(page("".join(body), "inbox"))
            body.append(self._status(v))
            sus = suspects(v)
            sus_ids = {m["mid"] for m in sus}
            if sus:
                body.append(f"<div class=h>Spam-Verdacht ({len(sus)})</div>")
                body.append("<div class=card><form method=post action=/act><input type=hidden name=op value=bulk>"
                            f"<button class=red>Alle {len(sus)} in den Spam-Ordner verschieben</button></form>"
                            "<div class=s style='margin-top:6px'>Oder einzeln entscheiden:</div></div>")
                for m in sus:
                    btns = ("<div class=row>" + self._btn("spam", m["mid"], "Ist Spam", "red")
                            + self._btn("ham", m["mid"], "Kein Spam", "grey") + "</div>")
                    body.append(self._mail_card(m, btns, True))
            rest = [m for m in v.get("inbox", []) if m["mid"] not in sus_ids]
            body.append(f"<div class=h>Übriger Posteingang ({len(rest)})</div>")
            for m in rest:
                body.append(self._mail_card(m, "<div class=row>" + self._btn("spam", m["mid"], "Das ist Spam", "grey") + "</div>"))
            if not v.get("inbox"):
                body.append("<div class=card>Posteingang ist leer.</div>")
            self._send(page("".join(body), "inbox"))

        def _view_spam(self, msg: str):
            v = read_json(view_path, None)
            body = []
            if msg:
                body.append(f"<div class=msg>{escape(msg)}</div>")
            if not v:
                body.append("<div class='msg warn'>Die Ansicht wird gerade aufgebaut. In ein bis zwei Minuten neu laden.</div>")
                return self._send(page("".join(body), "spam"))
            body.append(self._status(v))
            if not v.get("spam"):
                body.append("<div class=card>Der Spam-Ordner ist leer.</div>")
            for m in v.get("spam", []):
                body.append(self._mail_card(m, "<div class=row>" + self._btn("back", m["mid"], "Doch kein Spam") + "</div>"))
            self._send(page("".join(body), "spam"))

        def _view_log(self):
            rows = read_decisions(data / "decisions.jsonl")
            body = ["<div class=h>Was der Filter getan hat</div>"] if rows else ["<div class=card>Noch nichts.</div>"]
            for r in rows:
                body.append(f"<div class=card><span class='tag {r['action']}'>{LABEL[r['action']]}</span> "
                            f"<span class=s>{_fmt(r['ts'])}</span><div class=subj>{escape(r.get('subject') or '')}</div>"
                            f"<div class=s>{escape(r.get('frm', ''))}</div></div>")
            self._send(page("".join(body), "log"))

        def do_GET(self):
            u = urlsplit(self.path)
            if u.path == "/health":
                return self._send(b"ok")
            if not self._authed():
                return self._login_page()
            msg = parse_qs(u.query).get("m", [""])[0]
            if u.path == "/spam":
                return self._view_spam(msg)
            if u.path == "/log":
                return self._view_log()
            self._view_inbox(msg)

        # ---------- Aktionen ----------
        def _do(self, op: str, mid: str) -> str:
            with lock:
                v = read_json(view_path, {"inbox": [], "spam": []})
                if op == "ham":
                    for m in v.get("inbox", []):
                        if m["mid"] == mid:
                            m["ok"] = True
                            feedback(mid, m["from"])
                            save_view(v)
                            return "Gemerkt: Absender wird nicht mehr aussortiert."
                    return "Mail nicht gefunden."
                mb = mailbox_factory()
                try:
                    if op == "spam":
                        uid = mb.find_by_mid(inbox, mid)
                        if uid is None:
                            return "Mail nicht mehr im Posteingang gefunden."
                        mb.move(inbox, uid, spam_folder)
                        v["inbox"] = [m for m in v.get("inbox", []) if m["mid"] != mid]
                        save_view(v)
                        return "In den Spam-Ordner verschoben. Der Filter lernt daraus."
                    if op == "back":
                        uid = mb.find_by_mid(spam_folder, mid)
                        if uid is None:
                            return "Mail nicht mehr im Spam-Ordner gefunden."
                        mb.move(spam_folder, uid, inbox)
                        entry = next((m for m in v.get("spam", []) if m["mid"] == mid), None)
                        v["spam"] = [m for m in v.get("spam", []) if m["mid"] != mid]
                        if entry:
                            entry["ok"] = True
                            entry["score"] = 0.0
                            v.setdefault("inbox", []).insert(0, entry)
                            feedback(mid, entry["from"])
                        save_view(v)
                        return "Zurück im Posteingang. Der Absender wird nicht mehr aussortiert."
                    if op == "bulk":
                        n = 0
                        for m in suspects(v)[:100]:
                            uid = mb.find_by_mid(inbox, m["mid"])
                            if uid is not None:
                                mb.move(inbox, uid, spam_folder)
                                n += 1
                        gone = {m["mid"] for m in suspects(v)[:100]}
                        v["inbox"] = [m for m in v.get("inbox", []) if m["mid"] not in gone]
                        save_view(v)
                        return f"{n} Mails in den Spam-Ordner verschoben. Der Filter lernt daraus."
                finally:
                    mb.close()
            return "Unbekannte Aktion."

        def do_POST(self):
            form = self._form()
            if self.path == "/login":
                if hmac.compare_digest(form.get("t", ""), token):
                    ck = f"s={session}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=2592000"
                    return self._redirect("/", [("Set-Cookie", ck)])
                time.sleep(1)
                return self._login_page("<p>Falscher Code.</p>")
            if not self._authed():
                return self._send(b"", 401)
            if self.path == "/act":
                op = form.get("op", "")
                try:
                    msg = self._do(op, form.get("mid", ""))
                except Exception:
                    msg = "Das hat nicht geklappt. Bitte nochmal versuchen."
                target = "/spam" if op == "back" else "/"
                return self._redirect(f"{target}?m={quote(msg)}")
            self._send(b"", 404)

    return H


def serve() -> None:
    from .mailbox import Mailbox
    env = os.environ
    for k in ("WEB_TOKEN", "IMAP_USER", "IMAP_PASSWORD"):
        if not env.get(k):
            raise SystemExit(f"Fehlt: {k}")
    if len(env["WEB_TOKEN"]) < 16:
        raise SystemExit("WEB_TOKEN muss mindestens 16 Zeichen haben")
    factory = lambda: Mailbox(env.get("IMAP_HOST", "imap.ionos.de"), env["IMAP_USER"].strip(),
                              env["IMAP_PASSWORD"].strip("\r\n"))
    h = make_handler(env["WEB_TOKEN"], Path(env.get("DATA_DIR", "data")), factory,
                     env.get("SPAM_FOLDER", "Spam"), env.get("INBOX_FOLDER", "INBOX"),
                     float(env.get("THRESHOLD", "0.9")))
    ThreadingHTTPServer(("0.0.0.0", int(env.get("WEB_PORT", "8080"))), h).serve_forever()
