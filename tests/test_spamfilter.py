import tempfile
import unittest
from pathlib import Path

from spamfilter.classifier import Classifier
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
        self.flags = {}
        self.next = {"INBOX": 1, "Spam": 1}

    def add(self, folder, raw, flags=()):
        uid = self.next[folder]; self.next[folder] += 1
        self.f[folder][uid] = raw; self.flags[(folder, uid)] = set(flags)
        return uid

    def uidvalidity(self, folder): return 1
    def list_uids(self, folder, min_uid=1): return [u for u in sorted(self.f[folder]) if u >= min_uid]

    def fetch(self, folder, uid):
        if uid not in self.f[folder]:
            raise RuntimeError("weg")
        return self.f[folder][uid], self.flags[(folder, uid)]

    def move(self, folder, uid, dest):
        raw = self.f[folder].pop(uid)
        self.add(dest, raw)


class Tests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.mb = FakeMailbox()
        for m in SPAM: self.mb.add("Spam", m)
        for m in HAM: self.mb.add("INBOX", m)

    def engine(self, dry=False):
        eng = Engine(self.mb, Classifier(self.d / "m.json"), State.load(self.d / "s.json"),
                     Settings(dry_run=dry), self.d / "d.jsonl", lambda t, b: self.sent.append((t, b)))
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
        self.assertTrue(Classifier(self.d / "m.json").ready)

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
                "inbox": mails(("<a@b>", "x@y.top", "<script>Gewinn", 0.99), ("<c@d>", "chef@firma.de", "Projekt", 0.1)),
                "spam": mails(("<e@f>", "s@s.top", "Kredit", 0.0))}
        (self.d / "view.json").write_text(json.dumps(view))
        self.calls = []
        outer = self

        class MB:
            def find_by_mid(s, f, mid): return 7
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
        self.assertIn("Alle (2)", body)
        self.assertIn("data-badge=1", body)
        self.assertIn("&lt;script&gt;Gewinn", body)
        self.assertNotIn("<script>Gewinn", body)
        self.assertIn("Projekt", body)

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
        for m in HAM: self.mb.add("INBOX", m)

    def test_view_and_ham_feedback(self):
        import json
        eng = Engine(self.mb, Classifier(self.d / "m.json"), State.load(self.d / "s.json"),
                     Settings(dry_run=False), self.d / "d.jsonl")
        eng.bootstrap(["INBOX"])
        self.mb.add("INBOX", mail("x@neu.top", "Kredit Gewinn sofort", "Gratis Kredit klicken Casino günstig", "v1"))
        eng.run_once()  # verschiebt v1 in den Spam-Ordner, baut die Ansicht schrittweise auf
        eng.run_once()
        view = json.loads((self.d / "view.json").read_text())
        self.assertTrue(view["ready"])
        self.assertEqual(len(view["inbox"]), 40)
        self.assertEqual(len(view["spam"]), 41)
        # Nutzer: 'Kein Spam' für Absender -> Whitelist + Lernen
        (self.d / "feedback.jsonl").write_text(json.dumps({"mid": "<h1>", "frm": "kollege1@firma.de", "label": "ham"}) + "\n")
        before = eng.clf.docs["ham"]
        eng.run_once()
        self.assertIn("kollege1@firma.de", eng.st.data["whitelist"])
        self.assertEqual(eng.clf.docs["ham"], before + 1)
        self.assertFalse((self.d / "feedback.jsonl").exists())


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.mb = FakeMailbox()
        for m in SPAM: self.mb.add("Spam", m)
        for m in HAM: self.mb.add("INBOX", m)

    def _eng(self, dry):
        return Engine(self.mb, Classifier(self.d / "m.json"), State.load(self.d / "s.json"),
                      Settings(dry_run=dry), self.d / "d.jsonl")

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


