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
        (self.d / "decisions.jsonl").write_text(
            json.dumps({"ts": int(time.time()), "action": "moved", "mid": "<a@b>", "frm": "x@y.top", "subject": "<script>Gewinn"}) + "\n")
        self.calls = []
        outer = self

        class MB:
            def find_by_mid(s, f, mid): return 7
            def move(s, f, uid, dest): outer.calls.append((f, uid, dest))
            def close(s): pass

        h = make_handler("geheimgeheimgeheim", self.d, MB, "Spam", "INBOX")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}"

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
        code, _, _ = self._req("/rescue", b"mid=%3Ca%40b%3E")
        self.assertEqual(code, 401)
        self.assertEqual(self.calls, [])

    def test_login_list_escape_and_rescue(self):
        code, _, h = self._req("/login", b"t=falsch")
        self.assertNotIn("Set-Cookie", h)
        code, _, h = self._req("/login", b"t=geheimgeheimgeheim")
        self.assertEqual(code, 303)
        ck = h["Set-Cookie"].split(";")[0]
        self.assertNotIn("geheimgeheimgeheim", ck)
        code, body, _ = self._req("/", cookie=ck)
        self.assertIn("&lt;script&gt;Gewinn", body)
        self.assertNotIn("<script>Gewinn", body)
        code, _, _ = self._req("/rescue", b"mid=%3Ca%40b%3E", cookie=ck)
        self.assertEqual(code, 303)
        self.assertEqual(self.calls, [("Spam", 7, "INBOX")])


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


