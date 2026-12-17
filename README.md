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

## Web-Oberfläche
`python -m spamfilter web` (Port 8080, Zugangscode `WEB_TOKEN`, mind. 16 Zeichen). Zeigt Aussortiertes und holt Fehlgriffe mit "Doch kein Spam" zurück.
Erreichbar unter `https://spam.204-168-249-66.sslip.io`, nachdem der Workflow einmal mit Aktion `nginx` gelaufen ist.
Zusätzliches Secret dafür: `WEB_TOKEN`.

## Betriebsart
- `DRY_RUN=1` (Standard im Workflow mit `live` aus): **nur markieren.** Der Filter verschiebt nichts, meldet Spam-Verdacht in der Web-Oberfläche (Zahl am App-Symbol, Benachrichtigung). Entscheiden tust du per Knopf.
- `DRY_RUN=0` (Workflow `deploy` mit `live` an): neuer Spam wird automatisch in den Spam-Ordner verschoben.
