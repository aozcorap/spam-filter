import unittest
from unittest import mock

from spamfilter.mailbox import Mailbox

RAW = b"From: a@b.de\r\nSubject: Hi\r\nMessage-ID: <1@x>\r\n\r\nText\r\n"


class FakeIMAP:
    """Verhält sich wie imaplib.IMAP4_SSL (Antwortformate wie beim echten Server)."""
    def __init__(self, host, port, move=True):
        self.caps = b"IMAP4REV1 UIDPLUS" + (b" MOVE" if move else b"")
        self.log = []

    def login(self, u, p): return "OK", [b"ok"]
    def list(self): return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Trash) "/" "Gel\xc3\xb6schte Elemente"']
    def capability(self): return "OK", [self.caps]
    def select(self, folder): self.log.append(("select", folder)); return "OK", [b"3"]
    def response(self, name): return name, [b"4242"]
    def logout(self): return "BYE", []
    def expunge(self): self.log.append(("expunge",)); return "OK", []

    def uid(self, cmd, *args):
        self.log.append((cmd, *args))
        if cmd == "SEARCH":
            return "OK", [b"2 5 9"]
        if cmd == "FETCH" and args[1] == "(FLAGS)":
            return "OK", [b"1 (UID 5 FLAGS (\\Seen \\Flagged))", b"2 (UID 9 FLAGS ())"]
        if cmd == "FETCH":
            return "OK", [(b"1 (UID 5 FLAGS (\\Seen \\Flagged) BODY[] {%d}" % len(RAW), RAW), b")"]
        return "OK", [b""]


def mailbox(move=True):
    with mock.patch("imaplib.IMAP4_SSL", lambda h, p: FakeIMAP(h, p, move)):
        return Mailbox("h", "u", "p")


class MailboxTests(unittest.TestCase):
    def test_login_detects_move(self):
        self.assertTrue(mailbox(True)._move_ok)
        self.assertFalse(mailbox(False)._move_ok)

    def test_basic_calls(self):
        mb = mailbox()
        self.assertEqual(mb.uidvalidity("INBOX"), 4242)
        self.assertEqual(mb.list_uids("INBOX", 5), [5, 9])
        raw, flags = mb.fetch("INBOX", 5)
        self.assertEqual(raw, RAW)
        self.assertEqual(flags, {"\\Seen", "\\Flagged"})

    def test_move_with_and_without_move_command(self):
        mb = mailbox(True)
        mb.move("INBOX", 5, "Spam")
        self.assertIn(("MOVE", "5", '"Spam"'), mb.conn.log)
        mb = mailbox(False)
        mb.move("INBOX", 5, "Spam")
        self.assertIn(("COPY", "5", '"Spam"'), mb.conn.log)
        self.assertIn(("expunge",), mb.conn.log)

    def test_fetch_is_partial_and_reuses_selected_folder(self):
        mb = mailbox()
        mb.fetch("INBOX", 5)
        mb.fetch("INBOX", 9)
        fetches = [e for e in mb.conn.log if e[0] == "FETCH"]
        self.assertIn("<0.250000>", fetches[0][2])
        self.assertEqual(len([e for e in mb.conn.log if e == ("select", '"INBOX"')]), 1)

    def test_flags_of_all_mails(self):
        self.assertEqual(mailbox().flags("INBOX"), {5: {"\\Seen", "\\Flagged"}, 9: set()})

    def test_trash_folder_from_special_use(self):
        self.assertEqual(mailbox().trash_folder(), "Gelöschte Elemente")

    def test_find_by_mid(self):
        self.assertEqual(mailbox().find_by_mid("Spam", "<1@x>"), 9)
        self.assertIsNone(mailbox().find_by_mid("Spam", '<a"b>'))


if __name__ == "__main__":
    unittest.main()
