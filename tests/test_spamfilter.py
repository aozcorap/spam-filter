import tempfile
import unittest
from pathlib import Path

from spamfilter.classifier import Classifier
from spamfilter.model import Model
from spamfilter.engine import Engine, Settings, State


def mail(frm, subj, body, mid):
    return (f"From: {frm}\nSubject: {subj}\nMessage-ID: <{mid}>\n"
            f"Content-Type: text/plain; charset=utf-8\n\n{body}\n").encode()


SPAM = [mail(f"deal{i}@promo{i}.xyz", "Gewinn!!! Jetzt Kredit sichern",
             "Gratis Gewinn Kredit klicken sofort günstig Viagra Casino https://win.example/x", f"s{i}") for i in range(40)]
HAM = [mail(f"kollege{i}@firma.de", "Besprechung Projekt Angebot",
            "Hallo, anbei die Unterlagen zum Projekt und dem Termin morgen, Gruß", f"h{i}") for i in range(40)]


class FakeMailbox:
    def __init__(self):
        self.f = {"INBOX": {}, "Spam": {}}
        self._flags = {}
        self.next = {"INBOX": 1, "Spam": 1}

    def add(self, folder, raw, flags=()):
        uid = self.next[folder]; self.next[folder] += 1
        self.f[folder][uid] = raw; self._flags[(folder, uid)] = set(flags)
        return uid

    def flags(self, folder): return {u: set(self._flags[(folder, u)]) for u in self.f[folder]}
    def uidvalidity(self, folder): return 1
    def list_uids(self, folder, min_uid=1): return [u for u in sorted(self.f[folder]) if u >= min_uid]

    def fetch(self, folder, uid):
        if uid not in self.f[folder]:
            raise RuntimeError("weg")
        return self.f[folder][uid], self._flags[(folder, uid)]

    def move(self, folder, uid, dest):
        raw = self.f[folder].pop(uid)
        self.add(dest, raw)


class Tests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.mb = FakeMailbox()
        for m in SPAM: self.mb.add("Spam", m)
        for m in HAM: self.mb.add("INBOX", m, ("\\Seen",))

    def engine(self, dry=False):
        eng = Engine(self.mb, Model(self.d / "m.json"), State.load(self.d / "s.json"),
                     Settings(dry_run=dry, threshold=0.8), self.d / "d.jsonl", lambda t, b: self.sent.append((t, b)))
        return eng

    def test_end_to_end(self):
        self.sent = []
        eng = self.engine()
        eng.bootstrap(["INBOX"])
        self.assertTrue(eng.clf.ready)
        new_spam = mail("x@neu-domain.top", "Kredit Gewinn sofort", "Gratis Kredit klicken Casino günstig", "ns1")
        new_ham = mail("chef@firma.de", "Projekt Termin", "Hallo, Unterlagen zum Projekt anbei, Gruß", "nh1")
        self.mb.add("INBOX", new_spam); self.mb.add("INBOX", new_ham)
        stats = eng.run_once()
        self.assertEqual(stats["moved"], 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.mb.f["INBOX"]), 41)

    def test_dry_run_moves_nothing(self):
        self.sent = []
        eng = self.engine(dry=True)
        eng.bootstrap(["INBOX"])
        self.mb.add("INBOX", mail("x@neu.top", "Kredit Gewinn", "Gratis Kredit klicken Casino", "ns2"))
        stats = eng.run_once()
        self.assertEqual((stats["would_move"], stats["moved"]), (1, 0))
        self.assertEqual(len(self.mb.f["INBOX"]), 41)

    def test_rescue_teaches_ham_and_whitelists(self):
        self.sent = []
        eng = self.engine()
        eng.bootstrap(["INBOX"])
        self.mb.add("INBOX", mail("x@neu.top", "Kredit Gewinn", "Gratis Kredit klicken Casino", "ns3"))
        eng.run_once()
        spam_uid = max(self.mb.f["Spam"])
        self.mb.move("Spam", spam_uid, "INBOX")  # Nutzer holt zurück
        stats = eng.run_once()
        self.assertEqual(stats["ham_learned"], 1)
        self.assertIn("x@neu.top", eng.st.data["whitelist"])
        self.assertEqual(stats["moved"], 0)

    def test_user_marked_spam_is_learned(self):
        self.sent = []
        eng = self.engine()
        eng.bootstrap(["INBOX"])
        before = eng.clf.docs["spam"]
        self.mb.add("Spam", mail("a@b.top", "Hallo", "Kredit", "um1"))
        stats = eng.run_once()
        self.assertEqual(stats["spam_learned"], 1)
        self.assertEqual(eng.clf.docs["spam"], before + 1)

    def test_old_mail_not_touched_on_first_run(self):
        self.sent = []
        eng = self.engine()
        # kein bootstrap: erster Lauf darf Altbestand nicht anfassen
        self.assertEqual(eng.run_once()["checked"], 0)

    def test_picks_up_training_from_other_process(self):
        self.sent = []
        eng = self.engine()  # Dauerbetrieb: Modell leer im Speicher
        eng.baseline()
        other = self.engine()  # separater Lernlauf schreibt Modell auf die Platte
        other.bootstrap(["INBOX"])
        self.assertFalse(eng.clf.ready)
        eng.run_once()
        self.assertTrue(eng.clf.ready)
        # leeres Modell darf das gelernte nicht überschreiben
        self.assertTrue(Model(self.d / "m.json").ready)

    def test_not_ready_never_moves(self):
        self.sent = []
        eng = self.engine()
        eng.baseline()
        self.mb.add("INBOX", mail("x@neu.top", "Kredit Gewinn", "Gratis Kredit klicken Casino", "ns4"))
        self.assertEqual(eng.run_once()["moved"], 0)


if __name__ == "__main__":
    unittest.main()


class WebTests(unittest.TestCase):
    def setUp(self):
        import json, threading, time
        from http.server import ThreadingHTTPServer
        from spamfilter.web import make_handler
        self.d = Path(tempfile.mkdtemp())
        now = int(time.time())
        mails = lambda *xs: [{"mid": m, "from": f, "subject": s, "ts": now, "seen": False, "score": sc} for m, f, s, sc in xs]
        view = {"ts": now, "ready": True, "threshold": 0.9, "whitelist": [],
                "inbox": mails(("<a@b>", "x@y.top", "<script>Gewinn", 0.99), ("<c@d>", "chef@firma.de", "Projekt", 0.1))
                         + [{"mid": "<r@r>", "from": "alt@firma.de", "subject": "Schon gelesen", "ts": now - 9, "seen": True, "score": 0.0}],
                "spam": mails(("<e@f>", "s@s.top", "Kredit", 0.0))}
        (self.d / "view.json").write_text(json.dumps(view))
        self.calls = []
        outer = self

        class MB:
            def find_by_mid(s, f, mid): return None if mid.startswith("h:") else 7
            def uidvalidity(s, f): return 5
            def list_uids(s, f, min_uid=1): return [u for u in (42, 43) if u >= min_uid]
            def move(s, f, uid, dest): outer.calls.append((f, uid, dest))
            def trash_folder(s, default="Trash"): return "Papierkorb"
            def close(s): pass

        h = make_handler("geheimgeheimgeheim", self.d, MB, "Spam", "INBOX")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}"
        code, _, h = self._req("/login", b"t=geheimgeheimgeheim")
        self.ck = h["Set-Cookie"].split(";")[0]

    def tearDown(self):
        self.srv.shutdown()

    def test_spam_ohne_brauchbare_message_id_wird_ueber_uid_verschoben(self):
        import json
        v = json.loads((self.d / "view.json").read_text())
        v["inbox"].append({"mid": "h:abc", "from": "x@y.top", "subject": "Ohne ID", "ts": 5, "seen": False,
                           "score": 0.99, "uid": 42, "uv": 5})
        (self.d / "view.json").write_text(json.dumps(v))
        code, body, _ = self._req("/act", b"op=spam&mid=h%3Aabc&f=", cookie=self.ck)
        self.assertIn(("INBOX", 42, "Spam"), self.calls)

    def test_offene_meldung_in_der_bilanz_hat_knoepfe(self):
        import json, time
        (self.d / "decisions.jsonl").write_text(json.dumps(
            {"ts": int(time.time()), "action": "would_move", "mid": "<a@b>", "frm": "x@y.top", "subject": "Offen"}) + "\n")
        _, body, _ = self._req("/bilanz", cookie=self.ck)
        body = body.decode() if isinstance(body, bytes) else body
        for label in ("Ist Spam", "Kein Spam", "Löschen", "value=bilanz"):
            self.assertIn(label, body)

    def test_kein_spam_fuer_alte_meldung_ausserhalb_der_ansicht(self):
        import json, time
        (self.d / "decisions.jsonl").write_text(json.dumps(
            {"ts": int(time.time()), "action": "would_move", "mid": "<alt@x>", "frm": "n@l.de", "subject": "Alt"}) + "\n")
        _, body, _ = self._req("/bilanz", cookie=self.ck)
        self.assertIn("Kein Spam", body)
        code, _, h = self._req("/act", b"op=ham&mid=%3Calt%40x%3E&f=bilanz", cookie=self.ck)
        self.assertTrue(h["Location"].startswith("/bilanz?"))
        fb = json.loads((self.d / "feedback.jsonl").read_text().strip())
        self.assertEqual((fb["mid"], fb["frm"], fb["label"]), ("<alt@x>", "n@l.de", "ham"))

    def test_bilanz_seite(self):
        import json, time
        t = int(time.time())
        rows = [{"ts": t, "action": "would_move", "mid": "a"}, {"ts": t, "action": "learned_spam", "mid": "a"},
                {"ts": t, "action": "kept", "mid": "b"}, {"ts": t, "action": "learned_spam", "mid": "b"}]
        (self.d / "decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        code, body, _ = self._req("/bilanz", cookie=self.ck)
        self.assertEqual(code, 200)
        self.assertIn("Von 2 Spam-Mails hat der Filter 1 erkannt (50 %)", body)
        self.assertIn("Gesamt", body)

    def test_bilanz_zeigt_offene_mails(self):
        import json, time
        t = int(time.time())
        rows = [{"ts": t, "action": "would_move", "mid": "<a@b>", "frm": "x@y.top", "subject": "Gewinn!!"}]
        (self.d / "decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        code, body, _ = self._req("/bilanz", cookie=self.ck)
        self.assertIn("Gewinn!!", body)
        self.assertIn("Bitte entscheiden", body)

    def _req(self, path, data=None, cookie=None):
        import urllib.request, urllib.error
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        op = urllib.request.build_opener(NoRedirect)
        r = urllib.request.Request(self.base + path, data=data, headers={"Cookie": cookie} if cookie else {})
        try:
            resp = op.open(r)
            return resp.status, resp.read().decode(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers

    def test_requires_login(self):
        code, body, _ = self._req("/")
        self.assertIn("Anmelden", body)
        self.assertNotIn("Gewinn", body)
        code, _, _ = self._req("/act", b"op=spam&mid=%3Ca%40b%3E")
        self.assertEqual(code, 401)
        self.assertEqual(self.calls, [])
        code, _, h = self._req("/login", b"t=falsch")
        self.assertNotIn("Set-Cookie", h)

    def test_inbox_shows_suspects_and_rest_escaped(self):
        code, body, _ = self._req("/", cookie=self.ck)
        self.assertIn("Spam-Verdacht (1)", body)
        self.assertIn("Ungelesen (2)", body)
        self.assertIn("Alle (3)", body)
        self.assertIn("data-badge=1", body)
        self.assertIn("data-confirm=", body)  # eigener Dialog statt Browser-Fenster
        self.assertNotIn("onsubmit", body)
        self.assertIn("&lt;script&gt;Gewinn", body)
        self.assertNotIn("<script>Gewinn", body)
        self.assertIn("Projekt", body)

    def test_default_view_is_unread_only_and_all_shows_read(self):
        _, body, _ = self._req("/", cookie=self.ck)
        self.assertNotIn("Schon gelesen", body)
        _, body, _ = self._req("/?f=all", cookie=self.ck)
        self.assertIn("Schon gelesen", body)

    def test_times_are_german(self):
        from spamfilter.web import _fmt
        self.assertEqual(_fmt(1767225600), "01.01. 01:00")  # 00:00 UTC im Winter = 01:00 deutsche Zeit
        self.assertEqual(_fmt(1782907200), "01.07. 14:00")  # 12:00 UTC im Sommer = 14:00 (Sommerzeit)

    def test_filter_shows_only_suspects_with_bulk_button(self):
        _, body, _ = self._req("/?f=sus", cookie=self.ck)
        self.assertIn("Alle 1 in den Spam-Ordner verschieben", body)
        self.assertNotIn("Projekt", body)

    def test_delete_goes_to_trash_folder(self):
        code, _, _ = self._req("/act", b"op=del&mid=%3Cc%40d%3E", cookie=self.ck)
        self.assertEqual(code, 303)
        self.assertEqual(self.calls, [("INBOX", 7, "Papierkorb")])
        _, body, _ = self._req("/", cookie=self.ck)
        self.assertNotIn("Projekt", body)

    def test_inbox_is_newest_first(self):
        import json
        v = json.loads((self.d / "view.json").read_text())
        v["inbox"][1]["ts"] += 5000  # 'Projekt' jetzt neuer als die Spam-Mail
        (self.d / "view.json").write_text(json.dumps(v))
        _, body, _ = self._req("/", cookie=self.ck)
        self.assertLess(body.index("Projekt"), body.index("Gewinn"))

    def test_push_subscribe_requires_login_and_validates(self):
        import json as j
        sub = j.dumps({"endpoint": "https://push.example.test/x", "keys": {"p256dh": "a", "auth": "b"}}).encode()
        self.assertEqual(self._req("/push/subscribe", sub)[0], 401)
        self.assertEqual(self._req("/push/subscribe", b"kaputt", cookie=self.ck)[0], 400)
        self.assertEqual(self._req("/push/subscribe", sub, cookie=self.ck)[0], 200)
        self.assertIn("push.example.test", (self.d / "push_subs.json").read_text())
        self.assertEqual(self._req("/push/key")[0] in (200, 503), True)  # ohne Anmeldung: Login-Seite statt Schlüssel
        _, body, _ = self._req("/push/key")
        self.assertIn("Anmelden", body)

    def test_inbox_has_push_box(self):
        _, body, _ = self._req("/", cookie=self.ck)
        self.assertIn("id=pushbox", body)

    def test_app_files_are_public(self):
        code, body, h = self._req("/manifest.webmanifest")
        self.assertEqual(code, 200)
        self.assertIn("standalone", body)
        import urllib.request
        for path in ("/icon-192.png", "/icon-512.png", "/apple-touch-icon.png", "/sw.js"):
            with urllib.request.urlopen(self.base + path) as r:
                self.assertEqual(r.status, 200, path)
                self.assertGreater(len(r.read()), 50, path)

    def test_mark_spam_moves_mail(self):
        code, _, _ = self._req("/act", b"op=spam&mid=%3Cc%40d%3E", cookie=self.ck)
        self.assertEqual(code, 303)
        self.assertEqual(self.calls, [("INBOX", 7, "Spam")])
        _, body, _ = self._req("/", cookie=self.ck)
        self.assertNotIn("Projekt", body)

    def test_bulk_moves_only_suspects(self):
        self._req("/act", b"op=bulk&mid=", cookie=self.ck)
        self.assertEqual(self.calls, [("INBOX", 7, "Spam")])
        _, body, _ = self._req("/", cookie=self.ck)
        self.assertIn("Spam-Verdacht (0)", body)
        self.assertIn("Projekt", body)

    def test_not_spam_writes_feedback_and_hides_suspect(self):
        self._req("/act", b"op=ham&mid=%3Ca%40b%3E", cookie=self.ck)
        self.assertEqual(self.calls, [])
        self.assertIn('"label": "ham"', (self.d / "feedback.jsonl").read_text())
        _, body, _ = self._req("/", cookie=self.ck)
        self.assertIn("Spam-Verdacht (0)", body)

    def test_back_from_spam_folder(self):
        _, body, _ = self._req("/spam", cookie=self.ck)
        self.assertIn("Kredit", body)
        code, _, _ = self._req("/act", b"op=back&mid=%3Ce%40f%3E", cookie=self.ck)
        self.assertEqual(self.calls, [("Spam", 7, "INBOX")])
        self.assertIn("s@s.top", (self.d / "feedback.jsonl").read_text())


class ViewAndFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.mb = FakeMailbox()
        self.mb.find_by_mid = lambda folder, mid: next(
            (u for u, r in self.mb.f[folder].items() if f"<{mid.strip('<>')}>".encode() in r), None)
        for m in SPAM: self.mb.add("Spam", m)
        for m in HAM: self.mb.add("INBOX", m, ("\\Seen",))

    def test_view_and_ham_feedback(self):
        import json
        eng = Engine(self.mb, Model(self.d / "m.json"), State.load(self.d / "s.json"),
                     Settings(dry_run=False, threshold=0.8), self.d / "d.jsonl")
        eng.bootstrap(["INBOX"])
        self.mb.add("INBOX", mail("x@neu.top", "Kredit Gewinn sofort", "Gratis Kredit klicken Casino günstig", "v1"))
        eng.run_once()  # verschiebt v1 in den Spam-Ordner, baut die Ansicht schrittweise auf
        eng.run_once()
        view = json.loads((self.d / "view.json").read_text())
        self.assertTrue(view["ready"])
        self.assertEqual(len(view["inbox"]), 40)
        self.assertEqual(len(view["spam"]), 41)
        self.assertTrue(all(m["seen"] is True for m in view["inbox"]))
        # in Outlook wieder als ungelesen markiert -> die Ansicht merkt es beim nächsten Durchlauf
        self.mb._flags[("INBOX", 1)] = set()
        eng.run_once()
        view = json.loads((self.d / "view.json").read_text())
        self.assertEqual(sum(1 for m in view["inbox"] if not m["seen"]), 1)
        # Nutzer: 'Kein Spam' für Absender -> Whitelist + Lernen
        (self.d / "feedback.jsonl").write_text(json.dumps({"mid": "<h1>", "frm": "kollege1@firma.de", "label": "ham"}) + "\n")
        before = eng.clf.docs["ham"]
        eng.run_once()
        self.assertIn("kollege1@firma.de", eng.st.data["whitelist"])
        self.assertEqual(eng.clf.docs["ham"], before)  # diese Mail war schon gelernt: zählt nicht doppelt
        self.assertFalse((self.d / "feedback.jsonl").exists())


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.mb = FakeMailbox()
        for m in SPAM: self.mb.add("Spam", m)
        for m in HAM: self.mb.add("INBOX", m, ("\\Seen",))

    def _eng(self, dry):
        return Engine(self.mb, Model(self.d / "m.json"), State.load(self.d / "s.json"),
                      Settings(dry_run=dry, threshold=0.8), self.d / "d.jsonl")

    def test_sweep_dry_then_live(self):
        eng = self._eng(True)
        eng.bootstrap(["INBOX"])
        self.mb.add("INBOX", mail("x@alt.top", "Kredit Gewinn sofort", "Gratis Kredit klicken Casino günstig", "old1"))
        eng.baseline()  # Altbestand: der normale Durchlauf ignoriert ihn
        self.assertEqual(eng.run_once()["checked"], 0)
        st = self._eng(True).sweep()
        self.assertEqual((st["would_move"], st["moved"]), (1, 0))
        self.assertEqual(len(self.mb.f["INBOX"]), 41)
        st = self._eng(False).sweep()
        self.assertEqual(st["moved"], 1)
        self.assertEqual(len(self.mb.f["INBOX"]), 40)




import importlib.util
HAVE_PUSH = importlib.util.find_spec("pywebpush") is not None


class PushLogicTests(unittest.TestCase):
    def _eng(self, push):
        d = Path(tempfile.mkdtemp())
        return Engine(FakeMailbox(), Classifier(d / "m.json"), State.load(d / "s.json"),
                      Settings(dry_run=False, threshold=0.8), d / "d.jsonl", None, push)

    def _view(self, n_sus):
        m = lambda i, sc: {"mid": f"<{i}>", "from": f"a{i}@x.top", "subject": "s", "ts": 1, "score": sc}
        return {"ready": True, "threshold": 0.9, "whitelist": [],
                "inbox": [m(i, 0.99) for i in range(n_sus)] + [m(99, 0.1)]}

    def test_push_only_when_more_suspects_or_moved(self):
        sent = []
        eng = self._eng(lambda t, b, n: sent.append((b, n)))
        eng._maybe_push(self._view(8), 0)
        self.assertEqual(sent, [("8 Spam-Verdacht im Posteingang", 8)])
        eng._maybe_push(self._view(8), 0)  # unverändert: keine neue Nachricht
        self.assertEqual(len(sent), 1)
        eng._maybe_push(self._view(5), 0)  # weniger: keine Nachricht
        self.assertEqual(len(sent), 1)
        eng._maybe_push(self._view(7), 2)  # mehr + aussortiert
        self.assertEqual(sent[-1], ("2 Mails als Spam aussortiert, 7 Spam-Verdacht im Posteingang", 7))

    def test_push_error_does_not_break_cycle(self):
        def boom(*a): raise RuntimeError("x")
        self._eng(boom)._maybe_push(self._view(3), 1)


@unittest.skipUnless(HAVE_PUSH, "pywebpush nicht installiert")
class PushTransportTests(unittest.TestCase):
    def setUp(self):
        import base64, os
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        self.d = Path(tempfile.mkdtemp())
        k = ec.generate_private_key(ec.SECP256R1())
        raw = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
        self.sub = {"endpoint": "https://push.example.test/abc", "keys": {"p256dh": b64(raw), "auth": b64(os.urandom(16))}}

    def test_keys_and_subscription_storage(self):
        from spamfilter import push
        key = push.ensure_keys(self.d)
        self.assertEqual(len(key), 87)
        self.assertEqual(push.ensure_keys(self.d), key)  # stabil
        self.assertFalse(push.add_sub(self.d, {"endpoint": "http://evil", "keys": {}}))
        self.assertTrue(push.add_sub(self.d, self.sub))
        self.assertTrue(push.add_sub(self.d, self.sub))
        self.assertEqual(len(push.load_subs(self.d)), 1)

    def test_send_encrypts_and_drops_dead_devices(self):
        from unittest import mock
        import requests
        from spamfilter import push
        push.add_sub(self.d, self.sub)
        calls = []

        def fake_post(url, data=None, headers=None, **kw):
            calls.append((url, headers))
            r = requests.models.Response(); r.status_code = 201; return r
        with mock.patch("requests.post", fake_post):
            self.assertEqual(push.send_all(self.d, "T", "B", 3, "https://spam.example.test"), 1)
        self.assertEqual(calls[0][0], self.sub["endpoint"])
        self.assertTrue(calls[0][1]["authorization"].lower().startswith("vapid"))

        def gone(url, data=None, headers=None, **kw):
            r = requests.models.Response(); r.status_code = 410; r.reason = "Gone"; r.url = url; return r
        with mock.patch("requests.post", gone):
            self.assertEqual(push.send_all(self.d, "T", "B", 3, "https://spam.example.test"), 0)
        self.assertEqual(push.load_subs(self.d), [])


class AufraeumenTest(unittest.TestCase):
    def test_prune_behaelt_haeufige_woerter(self):
        c = Classifier()
        c.counts["spam"].update({"haeufig": 9, **{f"selten{i}": 1 for i in range(50)}})
        c.counts["ham"].update({"normal": 7})
        removed = c.prune(limit=5)
        self.assertEqual(removed, 47)
        self.assertIn("haeufig", c.counts["spam"])
        self.assertIn("normal", c.counts["ham"])
        self.assertEqual(c.prune(limit=5), 0)

    def test_verlauf_wird_gekappt(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "decisions.jsonl"
            e = Engine.__new__(Engine)
            e.decisions = path
            path.write_text("".join('{"n": %d, "pad": "%s"}\n' % (i, "x" * 380) for i in range(120)))
            e._trim_decisions(keep=100)
            lines = path.read_text().splitlines()
            self.assertEqual(len(lines), 100)
            self.assertIn('"n": 119', lines[-1])


class JsonlZeilenTest(unittest.TestCase):
    def test_unicode_zeilentrenner_im_betreff_zerstoert_keine_zeile(self):
        # U+2028 steht roh im JSON (ensure_ascii=False). splitlines() würde den Eintrag zerteilen.
        import json
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            path = d / "decisions.jsonl"
            rows = [{"ts": 1, "action": "kept", "mid": "a", "subject": "x\u2028y\u0085z"},
                    {"ts": 1, "action": "learned_spam", "mid": "a", "subject": "x\u2028y\u0085z"},
                    {"ts": 2, "action": "kept", "mid": "b", "subject": "normal"},
                    {"ts": 2, "action": "learned_spam", "mid": "b", "subject": "normal"}]
            path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
            from spamfilter.lab import _hard_mids
            self.assertEqual(_hard_mids(path), {"a", "b"})


class GoneTest(unittest.TestCase):
    def test_verschwundene_gemeldete_mail_ist_neutral_nicht_offen(self):
        from spamfilter.stats import bilanz
        t = 1_700_000_000
        rows = [{"ts": t, "action": "would_move", "mid": "x"}, {"ts": t + 9, "action": "gone", "mid": "x"},
                {"ts": t, "action": "would_move", "mid": "y"}]
        g = bilanz(rows)["gesamt"]
        self.assertEqual((g["geloescht"], g["offen"]), (1, 1))

    def test_check_gone_vermerkt_nur_fehlende_offene_mails(self):
        import json
        from spamfilter.engine import Engine, State
        t = 1_700_000_000
        class MB:
            def find_by_mid(self, folder, mid):
                return 7 if mid == "da" else None
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            path = d / "decisions.jsonl"
            rows = [{"ts": t, "action": "would_move", "mid": "weg", "frm": "a"},
                    {"ts": t, "action": "would_move", "mid": "da", "frm": "b"}]
            path.write_text("".join(json.dumps(r) + "\n" for r in rows))
            e = Engine.__new__(Engine)
            e.decisions = path
            e.st = State(d / "state.json")
            e.mb = MB()
            e.cfg = type("C", (), {"inbox": "INBOX"})()
            e._check_gone(t + 60)
            acts = [json.loads(l)["action"] for l in path.read_text().split("\n") if l.strip()]
            self.assertEqual(acts, ["would_move", "would_move", "gone"])


class BilanzTest(unittest.TestCase):
    def test_zuordnung(self):
        from spamfilter.stats import bilanz
        t = 1_700_000_000
        rows = [
            {"ts": t, "action": "would_move", "mid": "a"}, {"ts": t + 5, "action": "learned_spam", "mid": "a"},   # erkannt
            {"ts": t, "action": "kept", "mid": "b"}, {"ts": t + 5, "action": "learned_spam", "mid": "b"},        # durchgerutscht
            {"ts": t, "action": "would_move", "mid": "c"}, {"ts": t + 5, "action": "learned_ham", "mid": "c"},   # Fehlalarm
            {"ts": t, "action": "would_move", "mid": "d"},                                                       # offen
            {"ts": t, "action": "moved", "mid": "e"},                                                            # Automatik, erkannt
            {"ts": t, "action": "moved", "mid": "f"}, {"ts": t + 5, "action": "rescued", "mid": "f"},            # Fehlalarm
            {"ts": t, "action": "kept", "mid": "g"},                                                             # normale Mail
            {"ts": t, "action": "would_move", "mid": "h", "via": "sweep"},                                       # Altbestand: ignoriert
        ]
        b = bilanz(rows)
        self.assertEqual(b["gesamt"], {"erkannt": 2, "durchgerutscht": 1, "fehlalarm": 2, "geloescht": 0, "offen": 1, "provider": 0})
        self.assertEqual(len(b["wochen"]), 1)
        self.assertIn("2 Fehlalarme", b["text"])

    def test_leer(self):
        from spamfilter.stats import bilanz
        self.assertIn("Noch keine Daten", bilanz([])["text"])

    def test_altbestand_pruefung_ohne_kennzeichnung_zaehlt_nicht(self):
        from spamfilter.stats import bilanz
        t = 1_700_000_000
        rows = [{"ts": t + i % 30, "action": "would_move", "mid": f"s{i}"} for i in range(12)]
        rows += [{"ts": t + 99999, "action": "would_move", "mid": "echt"}]
        b = bilanz(rows)
        self.assertEqual(b["gesamt"]["offen"], 1)


class BackupTest(unittest.TestCase):
    def setUp(self):
        from spamfilter import backup
        self.b = backup
        self.d = Path(tempfile.mkdtemp())
        c = Classifier(self.d / "model.json")
        c.docs = {"spam": 3, "ham": 4}
        c.save()
        (self.d / "state.json").write_text('{"x": 1}')

    def test_sicherung_und_rueckspielen(self):
        snap = self.b.snapshot(self.d)
        self.assertTrue((snap / "model.json").exists())
        (self.d / "model.json").write_text('{"docs": {"spam": 0, "ham": 0}, "counts": {"spam": {}, "ham": {}}}')  # wie der alte Fehler
        self.assertIsNone(self.b.snapshot(self.d))  # leeres Modell wird nicht gesichert
        self.b.restore(self.d)
        self.assertEqual(Classifier(self.d / "model.json").docs, {"spam": 3, "ham": 4})

    def test_nur_eine_pro_tag_und_aufraeumen(self):
        import time
        self.assertIsNotNone(self.b.daily(self.d, now=time.time()))
        self.assertIsNone(self.b.daily(self.d, now=time.time()))
        for i in range(20):
            self.b.snapshot(self.d, keep=5, now=time.time() + i + 1)
        self.assertEqual(len(self.b.list_backups(self.d)), 5)

    def test_restore_ohne_sicherung(self):
        with self.assertRaises(SystemExit):
            self.b.restore(self.d)

    def test_geloeschte_gemeldete_mail_ist_neutral(self):
        from spamfilter.stats import bilanz
        t = 1_700_000_000
        rows = [{"ts": t, "action": "would_move", "mid": "n"}, {"ts": t + 9, "action": "deleted", "mid": "n"},
                {"ts": t, "action": "would_move", "mid": "x"}]
        g = bilanz(rows)["gesamt"]
        self.assertEqual((g["geloescht"], g["offen"], g["erkannt"], g["fehlalarm"]), (1, 1, 0, 0))


class GeloeschtLogTest(unittest.TestCase):
    def test_feedback_deleted_landet_im_verlauf(self):
        import json
        d = Path(tempfile.mkdtemp())
        (d / "feedback.jsonl").write_text(json.dumps({"mid": "<n@x>", "frm": "News <n@x>", "label": "deleted", "subject": "Newsletter"}) + "\n")
        e = Engine.__new__(Engine)
        e.decisions = d / "decisions.jsonl"
        e.st = State(d / "state.json")
        e.clf = Classifier()
        e.cfg = None
        e.mb = None
        e.process_feedback()
        rows = [json.loads(l) for l in (d / "decisions.jsonl").read_text().splitlines()]
        self.assertEqual([r["action"] for r in rows], ["deleted"])

    def test_vom_anbieter_aussortiert_zaehlt_nicht_als_durchgerutscht(self):
        from spamfilter.stats import bilanz
        t = 1_700_000_000
        rows = [{"ts": t, "action": "learned_spam", "mid": "ionos"},                      # nie im Posteingang geprüft
                {"ts": t, "action": "kept", "mid": "echt"}, {"ts": t + 5, "action": "learned_spam", "mid": "echt"}]
        g = bilanz(rows)["gesamt"]
        self.assertEqual((g["durchgerutscht"], g["provider"]), (1, 1))


class ModelTest(unittest.TestCase):
    def test_lernen_speichern_laden(self):
        from spamfilter.model import Model
        d = Path(tempfile.mkdtemp())
        m = Model(d / "m.json")
        for s_, h_ in zip(SPAM, HAM):
            m.train(s_, "spam")
            m.train(h_, "ham")
        m.train(SPAM[0], "spam")  # doppelt gelernt zählt einmal
        self.assertEqual(m.docs, {"spam": 40, "ham": 40})
        self.assertFalse(m.ready)  # noch nicht gerechnet
        m.save(force_fit=True)
        m2 = Model(d / "m.json")
        self.assertTrue(m2.ready)
        self.assertGreater(m2.score(SPAM[3]), 0.8)
        self.assertLess(m2.score(HAM[3]), 0.2)

    def test_begrenzung(self):
        from spamfilter import model as M
        old = M.MAX_PER_CLASS
        M.MAX_PER_CLASS = 5
        try:
            m = M.Model()
            for i in range(12):
                m.train(mail(f"a{i}@x{i}.top", "Gewinn", "Kredit", f"c{i}"), "spam")
            self.assertEqual(m.docs["spam"], 5)
        finally:
            M.MAX_PER_CLASS = old
