# spam-filter

Eigener, lernender Spam-Filter für ein IMAP-Postfach (IONOS). Nur Python-Standardbibliothek.

- `python -m spamfilter train` einmalig: lernt aus Spam-Ordner (Spam) und Posteingang (normale Post)
- `python -m spamfilter once` ein Durchlauf
- `python -m spamfilter run` Dauerbetrieb (alle `POLL_SECONDS`)

Einstellungen über Umgebungsvariablen: `IMAP_USER`, `IMAP_PASSWORD` (Pflicht), `IMAP_HOST` (imap.ionos.de),
`SPAM_FOLDER` (Spam), `INBOX_FOLDER`, `HAM_FOLDERS`, `THRESHOLD` (0.9), `DRY_RUN` (1 = nur anzeigen, 0 = verschieben),
`NTFY_URL` (Push), `DATA_DIR` (data), `POLL_SECONDS` (60).

Tests: `python -m unittest discover -s tests -t .`

Standard ist der Trockenlauf: `data/decisions.jsonl` zeigt, was verschoben würde.
