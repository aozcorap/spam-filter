"""Web-Oberfläche (Handy-tauglich, als App installierbar): Postfach ansehen, Spam markieren, löschen."""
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
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlsplit
from zoneinfo import ZoneInfo

from . import push as webpush
from .stats import bilanz
from .util import is_suspect

STATIC = Path(__file__).parent / "static"
STATIC_FILES = {"/icon-192.png": "image/png", "/icon-512.png": "image/png",
                "/apple-touch-icon.png": "image/png", "/sw.js": "text/javascript"}
MANIFEST = json.dumps({
    "name": "Spam-Filter", "short_name": "Spam-Filter", "start_url": "/", "scope": "/",
    "display": "standalone", "background_color": "#1c2733", "theme_color": "#1c2733",
    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]})

CSS = """*{box-sizing:border-box}body{font:16px/1.4 system-ui,-apple-system,sans-serif;margin:0;background:#eef3f8;color:#111}
header{background:linear-gradient(135deg,#1c2733,#2b5f8a);color:#fff;padding:14px 16px;font-weight:700;display:flex;justify-content:space-between;align-items:center;padding-top:max(14px,env(safe-area-inset-top))}
header a{color:#fff;text-decoration:none;font-size:22px;padding:0 6px}
nav{display:flex;gap:6px;padding:8px 8px 10px;background:linear-gradient(180deg,#2b5f8a,#1c2733)}
nav a{flex:1;min-width:0;display:flex;flex-direction:column;align-items:center;gap:2px;padding:7px 2px 6px;border-radius:12px;color:#c9d6e2;text-decoration:none;font-size:12.5px;white-space:nowrap}
nav a i{font-style:normal;font-size:19px;line-height:1.1}
nav a.on{background:#fff;color:#1c2733;font-weight:700;box-shadow:0 2px 6px #0004}
main{padding:12px;max-width:640px;margin:auto}
.chips{display:flex;gap:8px;margin:6px 0 10px}.chips a{flex:1;text-align:center;padding:9px 4px;border-radius:20px;background:#dde6ef;color:#222;text-decoration:none;font-size:13px}
.chips a.on{background:#2471a3;color:#fff}.chips a.c-sus.on{background:#c0392b}.chips a.alert{background:#c0392b;color:#fff;font-weight:700;animation:pulse 1.4s ease-in-out infinite}@keyframes pulse{0%,100%{box-shadow:0 0 0 0 #c0392b99}50%{box-shadow:0 0 0 8px #c0392b00;background:#e74c3c}}@media (prefers-reduced-motion:reduce){.chips a.alert{animation:none}}.chips a.c-all.on{background:#1c2733}
.tb{width:100%;border-collapse:collapse;font-size:13px}.tb th{font-size:12px;color:#555;text-align:right;padding:4px}.tb th:first-child,.tb td:first-child{text-align:left}.tb td{padding:6px 4px;text-align:right;border-top:1px solid #e3e6ea}.tb td.bad{color:#c0392b;font-weight:700}.tb tr.sum td{font-weight:700}
.stat{font-size:13px;color:#555;margin:2px 0 8px}
.card{background:#fff;border-radius:10px;padding:12px;margin:8px 0;box-shadow:0 1px 3px #0002}
.card.sus{border-left:5px solid #c0392b;background:#fdf1ef}.card.unr{border-left:5px solid #2471a3;background:#eaf3fb}
.s{color:#555;font-size:13px;word-break:break-word}.subj{font-weight:600;word-break:break-word}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#2471a3;margin-right:6px}
.row{display:flex;gap:8px;margin-top:8px}.row form{flex:1;margin:0}
button{font:inherit;font-size:15px;padding:11px 8px;border:0;border-radius:8px;background:#2471a3;color:#fff;width:100%;cursor:pointer}
button.red{background:#c0392b}button.grey{background:#e3e6ea;color:#222}button.del{background:#fff;color:#a93226;border:1px solid #e0b4af}
#modal{position:fixed;inset:0;background:#0007;display:none;align-items:flex-end;justify-content:center;z-index:9}
#modal.on{display:flex}.sheet{background:#fff;width:100%;max-width:640px;border-radius:16px 16px 0 0;padding:18px 16px max(18px,env(safe-area-inset-bottom))}
.sheet p{margin:0 0 14px;font-size:17px;font-weight:600}.sheet .row button{padding:14px 8px}
.msg{background:#e8f4ea;border:1px solid #b7dfbf;border-radius:8px;padding:10px;margin:8px 0}
.warn{background:#fff4e0;border:1px solid #f0d49a}
input[type=password]{font-size:16px;padding:10px;width:100%}
.sc{font-size:11px;color:#8a97a5;margin-left:6px}.badge{font-size:11px;color:#fff;background:#c0392b;border-radius:4px;padding:2px 6px;margin-left:4px}
.tag{font-size:11px;color:#fff;background:#c0392b;border-radius:4px;padding:2px 6px}.tag.would_move{background:#d68910}.tag.rescued,.tag.learned_ham{background:#27ae60}"""

JS = """<div id=modal><div class=sheet><p id=mtext></p><div class=row><button class=grey id=mno type=button>Abbrechen</button><button class=red id=myes type=button>OK</button></div></div></div>
<script>
let pend=null;const md=document.getElementById('modal');
document.addEventListener('submit',e=>{const f=e.target;if(f.dataset&&f.dataset.confirm&&!f.dataset.ok){e.preventDefault();pend=f;
 document.getElementById('mtext').textContent=f.dataset.confirm;document.getElementById('myes').textContent=f.dataset.yes||'OK';md.classList.add('on')}});
document.getElementById('mno').onclick=()=>{md.classList.remove('on');pend=null};
md.onclick=e=>{if(e.target===md){md.classList.remove('on');pend=null}};
document.getElementById('myes').onclick=()=>{if(pend){pend.dataset.ok=1;md.classList.remove('on');pend.submit()}};
try{if(matchMedia('(display-mode: standalone)').matches&&innerWidth>900){window.resizeTo(460,820)}}catch(e){}
const n=Number(document.body.dataset.badge||0);
try{n>0?navigator.setAppBadge&&navigator.setAppBadge(n):navigator.clearAppBadge&&navigator.clearAppBadge()}catch(e){}
if(n>0)document.title='('+n+') Spam-Filter';
if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js').catch(()=>{});
(async()=>{
 const box=document.getElementById('pushbox');if(!box)return;
 const u8=s=>{s=s.replace(/-/g,'+').replace(/_/g,'/');const r=atob(s+'='.repeat((4-s.length%4)%4));return Uint8Array.from(r,c=>c.charCodeAt(0))};
 const show=h=>{box.style.display='block';box.innerHTML=h};
 if(!('serviceWorker' in navigator)||!('PushManager' in window)||!('Notification' in window)){
  show('Benachrichtigungen gehen in diesem Fenster nicht. <span class=s>iPhone: Seite erst zum Home-Bildschirm hinzufügen und von dort öffnen.</span>');return}
 const post=sub=>fetch('/push/subscribe',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(sub)});
 const reg=await navigator.serviceWorker.ready;let sub=await reg.pushManager.getSubscription();
 const draw=()=>{
  if(sub&&Notification.permission==='granted'){show('&#10003; Benachrichtigungen sind an. <button class=grey id=ptest style="margin-top:8px">Test senden</button><div class=s id=pmsg></div>');
   document.getElementById('ptest').onclick=async()=>{document.getElementById('pmsg').textContent=await (await fetch('/push/test',{method:'POST'})).text()}}
  else{show('<button id=pon>Benachrichtigungen aktivieren</button><div class=s id=pmsg style="margin-top:6px">Zeigt dir neue Spam-Verdachte, auch wenn die App zu ist.</div>');
   document.getElementById('pon').onclick=async()=>{const m=document.getElementById('pmsg');
    try{const p=await Notification.requestPermission();if(p!=='granted'){m.textContent='Nicht erlaubt. In den Einstellungen des Geräts freigeben.';return}
     const key=await (await fetch('/push/key')).text();
     sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:u8(key)});await post(sub);draw()}
    catch(e){m.textContent='Hat nicht geklappt: '+e.message}}}};
 if(sub)post(sub);draw()})();
const t0=Date.now();document.addEventListener('visibilitychange',()=>{if(!document.hidden&&Date.now()-t0>30000)location.reload()});
</script>"""

LABEL = {"moved": "Aussortiert", "would_move": "Spam-Verdacht gemeldet", "rescued": "Zurückgeholt",
         "learned_spam": "Als Spam gelernt", "learned_ham": "Als normal gelernt", "kept": "Behalten"}


def page(body: str, tab: str = "", badge: int = 0, refresh: str = "/", title: str = "Spam-Filter") -> bytes:
    def a(href, name, label, icon):
        return f"<a href='{href}' class='{'on' if tab == name else ''}'><i>{icon}</i>{label}</a>"
    nav = f"<nav>{a('/', 'inbox', 'Posteingang', '&#128229;')}{a('/spam', 'spam', 'Spam', '&#128683;')}{a('/bilanz', 'bilanz', 'Bilanz', '&#128202;')}{a('/log', 'log', 'Verlauf', '&#128337;')}</nav>" if tab else ""
    return (f"<!doctype html><html lang=de><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'><title>{escape(title)}</title>"
            "<link rel=icon type=image/png href=/icon-192.png><link rel=manifest href=/manifest.webmanifest><link rel=apple-touch-icon href=/apple-touch-icon.png>"
            "<meta name=theme-color content='#1c2733'><meta name=apple-mobile-web-app-capable content=yes>"
            "<meta name=mobile-web-app-capable content=yes><meta name=apple-mobile-web-app-title content='Spam-Filter'>"
            "<meta name=apple-mobile-web-app-status-bar-style content=black-translucent>"
            f"<style>{CSS}</style><body data-badge={badge}>"
            f"<header><span>Spam-Filter</span><a href='{escape(refresh, True)}' title=Aktualisieren aria-label=Aktualisieren>&#x21bb;</a></header>"
            f"{nav}<main>{body}</main>{JS}</body></html>").encode()


try:
    TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Berlin"))
except Exception:  # ohne Zeitzonendaten: mitteleuropäische Winterzeit als Notbehelf
    TZ = timezone(timedelta(hours=1))


def _fmt(ts: int) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%d.%m. %H:%M") if ts else ""


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def read_decisions(path: Path, limit: int = 100) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().split("\n")[-2000:]:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return [r for r in rows[::-1] if r.get("action") in LABEL and r["action"] != "kept"][:limit]


def make_handler(token: str, data: Path, mailbox_factory, spam_folder: str, inbox: str,
                 threshold: float = 0.9, trash_default: str = "Trash", contact: str = "https://localhost"):
    session = hmac.new(token.encode(), b"session", hashlib.sha256).hexdigest()
    lock = threading.Lock()
    view_path = data / "view.json"

    def save_view(v: dict) -> None:
        tmp = view_path.with_suffix(".web")
        tmp.write_text(json.dumps(v, ensure_ascii=False))
        os.replace(tmp, view_path)

    def feedback(mid: str, frm: str, label: str = "ham", subject: str = "") -> None:
        with (data / "feedback.jsonl").open("a") as f:
            f.write(json.dumps({"mid": mid, "frm": frm, "label": label, "subject": subject}, ensure_ascii=False) + "\n")

    def flagged_row(mid: str) -> dict | None:
        """Meldung aus dem Verlauf (für Mails, die nicht mehr in der Ansicht stehen)."""
        for r in reversed(read_decisions(data / "decisions.jsonl", 5000)):
            if r.get("mid") == mid and r.get("action") in ("would_move", "moved"):
                return r
        return None

    def suspects(v: dict) -> list[dict]:
        return [m for m in v.get("inbox", []) if is_suspect(m, v, threshold)]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body: bytes, code=200, headers=(), ctype="text/html; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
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
            self._raw = self.rfile.read(n)
            return {k: v[0] for k, v in parse_qs(self._raw.decode(errors="replace")).items()}

        def _login_page(self, err=""):
            self._send(page(f"<div class=card><form method=post action=/login>{err}"
                            "<input type=password name=t placeholder=Zugangscode autofocus>"
                            "<div class=row><button>Anmelden</button></div></form></div>"))

        # ---------- Ansichten ----------
        def _btn(self, op: str, mid: str, label: str, cls: str = "", f: str = "", confirm: str = "", yes: str = "OK") -> str:
            conf = f" data-confirm=\"{escape(confirm, True)}\" data-yes=\"{escape(yes, True)}\"" if confirm else ""
            return (f"<form method=post action=/act{conf}><input type=hidden name=op value={op}>"
                    f"<input type=hidden name=f value={f}>"
                    f"<input type=hidden name=mid value=\"{escape(mid, True)}\">"
                    f"<button class='{cls}'>{label}</button></form>")

        def _mail_card(self, m: dict, buttons: str, sus: bool = False) -> str:
            dot = "" if m.get("seen") else "<span class=dot></span>"
            badge = (f"<span class=badge>Spam-Verdacht {int(m.get('score', 0) * 100)} %</span>" if sus
                     else f" <span class=sc>Spam-Wert {int(m.get('score', 0) * 100)} %</span>" if m.get("score") else "")
            cls = " sus" if sus else ("" if m.get("seen") else " unr")
            return (f"<div class='card{cls}'><div class=subj>{dot}{escape(m['subject'] or '(kein Betreff)')}</div>"
                    f"<div class=s>{escape(m['from'])}</div><div class=s>{_fmt(m['ts'])}{badge}</div>{buttons}</div>")

        def _status(self, v: dict) -> str:
            meta = read_json(data / "model_lr.meta.json", {"spam": 0, "ham": 0, "ready": False})
            age = f" Stand: {_fmt(v['ts'])}." if v.get("ts") else ""
            return (f"<div class=stat>Gelernt: {meta['spam']} Spam, {meta['ham']} normale Mails. "
                    f"{'Filter aktiv.' if meta['ready'] else 'Noch zu wenig Beispiele, es wird nichts verschoben.'}{age}</div>")

        def _building(self, tab: str, msg: str):
            body = (f"<div class=msg>{escape(msg)}</div>" if msg else "") + \
                   "<div class='msg warn'>Die Ansicht wird gerade aufgebaut. In ein bis zwei Minuten neu laden.</div>"
            self._send(page(body, tab))

        def _view_inbox(self, msg: str, flt: str):
            v = read_json(view_path, None)
            if not v:
                return self._building("inbox", msg)
            sus = suspects(v)
            sus_ids = {m["mid"] for m in sus}
            mails = sorted(v.get("inbox", []), key=lambda m: m["ts"], reverse=True)  # neueste zuerst
            unread = [m for m in mails if not m.get("seen")]
            shown = {"sus": [m for m in mails if m["mid"] in sus_ids], "all": mails}.get(flt, unread)
            refresh = {"sus": "/?f=sus", "all": "/?f=all"}.get(flt, "/")
            body = []
            if msg:
                body.append(f"<div class=msg>{escape(msg)}</div>")
            body.append(self._status(v))
            body.append("<div class=card id=pushbox style='display:none'></div>")
            on = lambda k: "on" if flt == k else ""
            body.append(f"<div class=chips><a href='/' class='{on('')}'>Ungelesen ({len(unread)})</a>"
                        f"<a href='/?f=sus' class='c-sus {on('sus')}{" alert" if sus else ""}'>Spam-Verdacht ({len(sus)})</a>"
                        f"<a href='/?f=all' class='c-all {on('all')}'>Alle ({len(mails)})</a></div>")
            if flt == "sus" and sus:
                body.append("<div class=card>" + self._btn("bulk", "", f"Alle {len(sus)} in den Spam-Ordner verschieben",
                                                           "red", "sus", f"Alle {len(sus)} Verdachts-Mails in den Spam-Ordner verschieben?",
                                                           "Verschieben") + "</div>")
            for m in shown:
                if m["mid"] in sus_ids:
                    btns = ("<div class=row>" + self._btn("spam", m["mid"], "Ist Spam", "red", flt)
                            + self._btn("ham", m["mid"], "Kein Spam", "grey", flt) + "</div>"
                            "<div class=row>" + self._btn("del", m["mid"], "Löschen", "del", flt,
                                                         "Diese Mail in den Papierkorb legen?", "In den Papierkorb") + "</div>")
                else:
                    btns = ("<div class=row>" + self._btn("spam", m["mid"], "Das ist Spam", "grey", flt)
                            + self._btn("del", m["mid"], "Löschen", "del", flt,
                                        "Diese Mail in den Papierkorb legen?", "In den Papierkorb") + "</div>")
                body.append(self._mail_card(m, btns, m["mid"] in sus_ids))
            if not shown:
                body.append("<div class=card>" + ("Keine ungelesenen Mails." if flt == "" else "Nichts zu zeigen.") + "</div>")
            self._send(page("".join(body), "inbox", len(sus), refresh))

        def _view_spam(self, msg: str):
            v = read_json(view_path, None)
            if not v:
                return self._building("spam", msg)
            body = []
            if msg:
                body.append(f"<div class=msg>{escape(msg)}</div>")
            body.append(self._status(v))
            if not v.get("spam"):
                body.append("<div class=card>Der Spam-Ordner ist leer.</div>")
            for m in v.get("spam", []):
                body.append(self._mail_card(m, "<div class=row>" + self._btn("back", m["mid"], "Doch kein Spam")
                                            + self._btn("delspam", m["mid"], "Löschen", "del", "", "Diese Mail in den Papierkorb legen?", "In den Papierkorb") + "</div>"))
            self._send(page("".join(body), "spam", len(suspects(v)), "/spam"))

        def _view_bilanz(self, msg: str = ""):
            v = read_json(view_path, {})
            path = data / "decisions.jsonl"
            rows = []
            if path.exists():
                for line in path.read_text().split("\n"):
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
            b = bilanz(rows, TZ)
            t = b["gesamt"]
            body = [f"<div class=card><div class=subj>{escape(b['text'])}</div>"
                    "<div class=s>Erkannt: Filter hat gemeldet und es war Spam. Durchgerutscht: du hast es als Spam markiert, "
                    "der Filter nicht. Fehlalarm: gemeldet, aber du sagtest 'Kein Spam'. Gelöscht: gemeldet und gelöscht oder verschoben, zählt weder als Spam noch als Fehler (z. B. ein Newsletter, der dich nicht interessiert). Offen: noch nicht entschieden.</div></div>"]
            if t["fehlalarm"] or t["durchgerutscht"] or t["erkannt"] or t["offen"] or t["geloescht"]:
                body.append("<div class=card><table class=tb><tr><th>Woche ab</th><th>Erkannt</th><th>Durch&shy;gerutscht</th>"
                            "<th>Fehl&shy;alarm</th><th>Ge&shy;löscht</th><th>Offen</th></tr>")
                for w in b["wochen"]:
                    d = datetime.fromisoformat(w["woche"]).strftime("%d.%m.")
                    body.append(f"<tr><td>{d}</td><td>{w['erkannt']}</td><td>{w['durchgerutscht']}</td>"
                                f"<td class='{'bad' if w['fehlalarm'] else ''}'>{w['fehlalarm']}</td><td>{w['geloescht']}</td><td>{w['offen']}</td></tr>")
                body.append(f"<tr class=sum><td>Gesamt</td><td>{t['erkannt']}</td><td>{t['durchgerutscht']}</td>"
                            f"<td>{t['fehlalarm']}</td><td>{t['geloescht']}</td><td>{t['offen']}</td></tr></table></div>")
            if b["offen"]:
                in_inbox = {m["mid"]: m for m in v.get("inbox", [])}
                body.append("<div class=stat>Offen: gemeldet, aber nicht entschieden</div>")
                for o in b["offen"][:30]:
                    m, btns = in_inbox.get(o["mid"]), ""
                    if m is not None and m.get("ok"):
                        hint = "Als kein Spam gemerkt, wird gleich gezählt."
                    else:  # auch ältere Mails: die Ansicht hält nur die neuesten, verschwundene sortiert der Filter aus
                        hint = "Bitte entscheiden."
                        btns = ("<div class=row>" + self._btn("spam", o["mid"], "Ist Spam", "red", "bilanz")
                                + self._btn("ham", o["mid"], "Kein Spam", "grey", "bilanz") + "</div>"
                                "<div class=row>" + self._btn("del", o["mid"], "Löschen", "del", "bilanz",
                                                             "Diese Mail in den Papierkorb legen?", "In den Papierkorb") + "</div>")
                    body.append(f"<div class=card><div class=subj>{escape(o['subject'] or '(kein Betreff)')}</div>"
                                f"<div class=s>{escape(o['frm'])}</div><div class=s>{_fmt(o['ts'])} · {hint}</div>{btns}</div>")
            if msg:
                body.insert(0, f"<div class=msg>{escape(msg)}</div>")
            self._send(page("".join(body), "bilanz", len(suspects(v)) if v else 0, "/bilanz"))

        def _view_log(self):
            v = read_json(view_path, {})
            rows = read_decisions(data / "decisions.jsonl")
            body = ["<div class=stat>Was der Filter getan hat</div>"] if rows else ["<div class=card>Noch nichts.</div>"]
            for r in rows:
                body.append(f"<div class=card><span class='tag {r['action']}'>{LABEL[r['action']]}</span> "
                            f"<span class=s>{_fmt(r['ts'])}</span><div class=subj>{escape(r.get('subject') or '')}</div>"
                            f"<div class=s>{escape(r.get('frm', ''))}</div></div>")
            self._send(page("".join(body), "log", len(suspects(v)) if v else 0, "/log"))

        def do_GET(self):
            u = urlsplit(self.path)
            if u.path == "/health":
                return self._send(b"ok")
            if u.path == "/manifest.webmanifest":
                return self._send(MANIFEST.encode(), ctype="application/manifest+json")
            if u.path in STATIC_FILES:
                f = STATIC / u.path.lstrip("/")
                if u.path == "/sw.js":
                    return self._send(SW.encode(), ctype="text/javascript", headers=[("Service-Worker-Allowed", "/")])
                return self._send(f.read_bytes(), ctype=STATIC_FILES[u.path], headers=[("Cache-Control", "public, max-age=86400")])
            if not self._authed():
                return self._login_page()
            if u.path == "/push/key":
                try:
                    return self._send(webpush.ensure_keys(data).encode(), ctype="text/plain")
                except Exception:
                    return self._send(b"", 503)
            q = parse_qs(u.query)
            msg = q.get("m", [""])[0]
            if u.path == "/spam":
                return self._view_spam(msg)
            if u.path == "/bilanz":
                return self._view_bilanz(msg)
            if u.path == "/log":
                return self._view_log()
            self._view_inbox(msg, q.get("f", [""])[0] if q.get("f", [""])[0] in ("sus", "all") else "")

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
                    r = flagged_row(mid)
                    if r:
                        feedback(mid, r.get("frm", ""))
                        return "Gemerkt: Absender wird nicht mehr aussortiert."
                    return "Mail nicht gefunden."
                mb = mailbox_factory()

                def locate(folder: str, key: str):
                    """UID der Mail: erst über die Message-ID, sonst über die gemerkte UID (Spam hat oft keine brauchbare ID)."""
                    entry = next((m for m in v.get(key, []) if m["mid"] == mid), None)
                    uid = None if mid.startswith("h:") else mb.find_by_mid(folder, mid)
                    if uid is None and entry and entry.get("uid") and entry.get("uv") == mb.uidvalidity(folder):
                        if mb.list_uids(folder, entry["uid"])[:1] == [entry["uid"]]:
                            uid = entry["uid"]
                    return uid

                try:
                    if op == "spam":
                        uid = locate(inbox, "inbox")
                        if uid is None:
                            return "Mail nicht mehr im Posteingang gefunden."
                        mb.move(inbox, uid, spam_folder)
                        v["inbox"] = [m for m in v.get("inbox", []) if m["mid"] != mid]
                        save_view(v)
                        return "In den Spam-Ordner verschoben. Der Filter lernt daraus."
                    if op in ("del", "delspam"):
                        src, key = (inbox, "inbox") if op == "del" else (spam_folder, "spam")
                        uid = locate(src, key)
                        if uid is None:
                            return "Mail nicht gefunden."
                        mb.move(src, uid, mb.trash_folder(trash_default))
                        gone = next((m for m in v.get(key, []) if m["mid"] == mid), None)
                        if gone is None and key == "inbox" and (r := flagged_row(mid)):
                            gone = {"from": r.get("frm", ""), "subject": r.get("subject", "")}
                        if gone and key == "inbox":  # nur zur Bilanz: gelöscht heißt weder Spam noch gewollte Post
                            feedback(mid, gone["from"], "deleted", gone.get("subject", ""))
                        v[key] = [m for m in v.get(key, []) if m["mid"] != mid]
                        save_view(v)
                        return "In den Papierkorb verschoben."
                    if op == "back":
                        uid = locate(spam_folder, "spam")
                        if uid is None:
                            return "Mail nicht mehr im Spam-Ordner gefunden."
                        mb.move(spam_folder, uid, inbox)
                        entry = next((m for m in v.get("spam", []) if m["mid"] == mid), None)
                        v["spam"] = [m for m in v.get("spam", []) if m["mid"] != mid]
                        if entry:
                            entry["ok"] = True
                            entry["score"] = 0.0
                            v.setdefault("inbox", []).insert(0, entry)
                            v["inbox"].sort(key=lambda m: m["ts"], reverse=True)
                            feedback(mid, entry["from"])
                        save_view(v)
                        return "Zurück im Posteingang. Der Absender wird nicht mehr aussortiert."
                    if op == "bulk":
                        batch = suspects(v)[:100]
                        n = 0
                        for m in batch:
                            mid = m["mid"]
                            uid = locate(inbox, "inbox")
                            if uid is not None:
                                mb.move(inbox, uid, spam_folder)
                                n += 1
                        gone = {m["mid"] for m in batch}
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
            if self.path == "/push/subscribe":
                try:
                    ok = webpush.add_sub(data, json.loads(self._raw))
                except ValueError:
                    ok = False
                return self._send(b"ok" if ok else b"bad", 200 if ok else 400, ctype="text/plain")
            if self.path == "/push/test":
                v = read_json(view_path, {})
                try:
                    n = webpush.send_all(data, "Spam-Filter", "Test: So sehen Benachrichtigungen aus.", len(suspects(v)), contact)
                except Exception:
                    return self._send("Senden fehlgeschlagen.".encode(), ctype="text/plain")
                return self._send(f"Test an {n} Gerät(e) gesendet.".encode(), ctype="text/plain")
            if self.path == "/act":
                op = form.get("op", "")
                try:
                    msg = self._do(op, form.get("mid", ""))
                except Exception:
                    msg = "Das hat nicht geklappt. Bitte nochmal versuchen."
                if op in ("back", "delspam"):
                    target = "/spam?"
                elif form.get("f") == "bilanz":
                    target = "/bilanz?"
                else:
                    target = f"/?f={form['f']}&" if form.get("f") in ("sus", "all") else "/?"
                return self._redirect(f"{target}m={quote(msg)}")
            self._send(b"", 404)

    return H


SW = """self.addEventListener('install',()=>self.skipWaiting());
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
self.addEventListener('fetch',e=>{e.respondWith(fetch(e.request))});
self.addEventListener('push',e=>{
  let d={};try{d=e.data.json()}catch(_){d={title:'Spam-Filter',body:e.data?e.data.text():''}}
  const jobs=[self.registration.showNotification(d.title||'Spam-Filter',{body:d.body||'',icon:'/icon-192.png',badge:'/icon-192.png',tag:'spam',renotify:true,data:{url:'/?f=sus'}})];
  if(self.navigator.setAppBadge&&typeof d.badge==='number'){jobs.push(d.badge>0?self.navigator.setAppBadge(d.badge):self.navigator.clearAppBadge())}
  e.waitUntil(Promise.all(jobs.map(p=>Promise.resolve(p).catch(()=>{}))))});
self.addEventListener('notificationclick',e=>{e.notification.close();
  e.waitUntil(self.clients.matchAll({type:'window',includeUncontrolled:true}).then(cs=>{
    for(const c of cs){if('focus' in c){c.navigate&&c.navigate('/?f=sus');return c.focus()}}
    return self.clients.openWindow('/?f=sus')}))});
"""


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
                     float(env.get("THRESHOLD", "0.9")), env.get("TRASH_FOLDER", "Trash"),
                     env.get("PUSH_CONTACT", "https://localhost"))
    ThreadingHTTPServer(("0.0.0.0", int(env.get("WEB_PORT", "8080"))), h).serve_forever()
