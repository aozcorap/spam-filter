"""Kommandozeile: `train` einmalig, `run` dauerhaft, `once` einzelner Durchlauf."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
import urllib.request
from pathlib import Path

from .classifier import Classifier
from .engine import Engine, Settings, State
from .mailbox import Mailbox


def _notifier():
    url = os.environ.get("NTFY_URL")
    if not url:
        return None

    def send(title: str, body: str) -> None:
        req = urllib.request.Request(url, data=body.encode(), headers={"Title": title})
        try:
            urllib.request.urlopen(req, timeout=10).close()
        except Exception as e:
            logging.getLogger("spamfilter").warning("Push fehlgeschlagen: %s", e)
    return send


def _build() -> tuple[Engine, Mailbox, Settings]:
    env = os.environ
    for key in ("IMAP_USER", "IMAP_PASSWORD"):
        if not env.get(key):
            sys.exit(f"Fehlt: Umgebungsvariable {key}")
    data = Path(env.get("DATA_DIR", "data"))
    cfg = Settings(
        inbox=env.get("INBOX_FOLDER", "INBOX"),
        spam_folder=env.get("SPAM_FOLDER", "Spam"),
        threshold=float(env.get("THRESHOLD", "0.9")),
        dry_run=env.get("DRY_RUN", "1") != "0",
    )
    mb = Mailbox(env.get("IMAP_HOST", "imap.ionos.de"), env["IMAP_USER"], env["IMAP_PASSWORD"])
    eng = Engine(mb, Classifier(data / "model.json"), State.load(data / "state.json"), cfg,
                 data / "decisions.jsonl", _notifier())
    return eng, mb, cfg


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="spamfilter")
    p.add_argument("command", choices=["train", "once", "run", "web"])
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.command == "web":
        from .web import serve
        return serve()
    eng, mb, cfg = _build()
    try:
        if args.command == "train":
            ham = [f for f in os.environ.get("HAM_FOLDERS", cfg.inbox).split(",") if f]
            print(eng.bootstrap(ham))
        elif args.command == "once":
            print(eng.run_once())
        else:
            interval = int(os.environ.get("POLL_SECONDS", "60"))
            logging.info("Start. Trockenlauf: %s", cfg.dry_run)
            while True:
                try:
                    stats = eng.run_once()
                    if any(stats.values()):
                        logging.info("%s", stats)
                except Exception:
                    logging.exception("Durchlauf fehlgeschlagen")
                    try:
                        mb.close()
                        eng.mb = mb = Mailbox(os.environ.get("IMAP_HOST", "imap.ionos.de"),
                                              os.environ["IMAP_USER"], os.environ["IMAP_PASSWORD"])
                    except Exception:
                        logging.exception("Neuverbindung fehlgeschlagen")
                time.sleep(interval)
    finally:
        mb.close()


if __name__ == "__main__":
    main()
