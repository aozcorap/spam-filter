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

    def test_not_ready_never_moves(self):
        self.sent = []
        eng = self.engine()
        eng.baseline()
        self.mb.add("INBOX", mail("x@neu.top", "Kredit Gewinn", "Gratis Kredit klicken Casino", "ns4"))
        self.assertEqual(eng.run_once()["moved"], 0)


if __name__ == "__main__":
    unittest.main()
