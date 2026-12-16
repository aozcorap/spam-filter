"""Kleine Web-Oberfläche (Handy-tauglich): Aussortiertes ansehen, Fehler zurückholen."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from html import escape
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .classifier import Classifier

LABEL = {"moved": "Aussortiert", "would_move": "Würde aussortieren (Trockenlauf)",
         "rescued": "Zurückgeholt", "learned_spam": "Von dir als Spam gelernt", "kept": "Behalten"}
SHOWN = ("moved", "would_move", "rescued")

CSS = """body{font:16px system-ui;margin:0;background:#f4f4f6;color:#111}
header{background:#1c2733;color:#fff;padding:14px 16px}main{padding:12px;max-width:640px;margin:auto}
.card{background:#fff;border-radius:10px;padding:12px;margin:10px 0;box-shadow:0 1px 3px #0002}
.s{color:#555;font-size:14px;word-break:break-word}.tag{font-size:12px;color:#fff;background:#c0392b;border-radius:4px;padding:2px 6px}
.tag.would_move{background:#d68910}.tag.rescued{background:#27ae60}
button{font-size:16px;padding:10px 14px;border:0;border-radius:8px;background:#2471a3;color:#fff;width:100%;margin-top:8px}
input{font-size:16px;padding:10px;width:100%;box-sizing:border-box}"""


def page(body: str, title: str = "Spam-Filter") -> bytes:
    return (f"<!doctype html><html lang=de><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)}</title><style>{CSS}</style><header><b>Spam-Filter</b></header><main>{body}</main></html>").encode()


def read_decisions(path: Path, limit: int = 100) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines()[-2000:]:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("action") in SHOWN:
            rows.append(r)
    return rows[::-1][:limit]


def make_handler(token: str, data: Path, mailbox_factory, spam_folder: str, inbox: str):
    session = hmac.new(token.encode(), b"session", hashlib.sha256).hexdigest()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keine Zugriffs-Logs mit Inhalten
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
            n = min(int(self.headers.get("Content-Length", 0)), 4096)
            return {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}

        def _login_page(self, err=""):
            self._send(page(f"<div class=card><form method=post action=/login>{err}"
                            "<input type=password name=t placeholder=Zugangscode autofocus>"
                            "<button>Anmelden</button></form></div>"))

        def do_GET(self):
            if self.path == "/health":
                return self._send(b"ok")
            if not self._authed():
                return self._login_page()
            msg = parse_qs(self.path.partition("?")[2]).get("m", [""])[0]
            clf = Classifier(data / "model.json")
            rows = read_decisions(data / "decisions.jsonl")
            body = [f"<div class=s>Gelernt: {clf.docs['spam']} Spam, {clf.docs['ham']} normale Mails. "
                    f"{'Filter aktiv.' if clf.ready else 'Noch zu wenig Beispiele, es wird nichts verschoben.'}</div>"]
            if msg:
                body.append(f"<div class=card>{escape(msg)}</div>")
            if not rows:
                body.append("<div class=card>Noch nichts aussortiert.</div>")
            for r in rows:
                t = time.strftime("%d.%m. %H:%M", time.localtime(r["ts"]))
                btn = ""
                if r["action"] == "moved":
                    btn = (f"<form method=post action=/rescue><input type=hidden name=mid value=\"{escape(r['mid'], True)}\">"
                           "<button>Doch kein Spam</button></form>")
                body.append(f"<div class=card><span class='tag {r['action']}'>{LABEL[r['action']]}</span> "
                            f"<span class=s>{t}</span><div><b>{escape(r.get('subject') or '(kein Betreff)')}</b></div>"
                            f"<div class=s>{escape(r.get('frm', ''))}</div>{btn}</div>")
            self._send(page("".join(body)))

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
            if self.path == "/rescue":
                mid = form.get("mid", "")
                mb = None
                try:
                    mb = mailbox_factory()
                    uid = mb.find_by_mid(spam_folder, mid)
                    if uid is None:
                        return self._redirect("/?m=Mail+nicht+mehr+im+Spam-Ordner+gefunden")
                    mb.move(spam_folder, uid, inbox)
                except Exception:
                    return self._redirect("/?m=Zur%C3%BCckholen+fehlgeschlagen")
                finally:
                    if mb:
                        mb.close()
                return self._redirect("/?m=Zur%C3%BCckgeholt.+Der+Filter+lernt+daraus.")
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
    factory = lambda: Mailbox(env.get("IMAP_HOST", "imap.ionos.de"), env["IMAP_USER"], env["IMAP_PASSWORD"])
    h = make_handler(env["WEB_TOKEN"], Path(env.get("DATA_DIR", "data")), factory,
                     env.get("SPAM_FOLDER", "Spam"), env.get("INBOX_FOLDER", "INBOX"))
    ThreadingHTTPServer(("0.0.0.0", int(env.get("WEB_PORT", "8080"))), h).serve_forever()
