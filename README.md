# spam-filter

> **Neue Session? Zuerst [`docs/UEBERGABE.md`](docs/UEBERGABE.md) lesen:** aktueller Stand, getroffene Entscheidungen, offene Punkte, Arbeitsweise.

Eigener, lernender Spam-Filter für ein IMAP-Postfach (IONOS). Läuft rund um die Uhr auf dem gemeinsamen
Hetzner-Server, hat eine Web-App (Handy und Mac) und meldet Spam-Verdacht per Benachrichtigung.
Python-Standardbibliothek, dazu nur `pywebpush` und `tzdata`. Keine KI, kein Mail-Inhalt verlässt den Server.

## So funktioniert es

1. Der Filter holt alle 60 Sekunden neue Mails per IMAP (`imap.ionos.de:993`).
2. Er bewertet jede Mail mit einem lernenden Verfahren (logistische Regression). Bewertet werden Wörter, Absender-Domain,
   Betreffwörter, Link-Domains, die Echtheitsprüfungen des Mailservers (SPF, DKIM, DMARC), Unstimmigkeiten bei Absender und
   Rücksendeadresse, Aufbau der Mail (Bilder, Links, Textmenge) und ein paar Kopfzeilen. Es werden nur diese Merkmale gespeichert, kein Mailtext.
3. Ab 90 % Spam-Wahrscheinlichkeit (`THRESHOLD`) gilt eine Mail als Spam-Verdacht.
4. Er lernt aus deinen Entscheidungen, ohne Regeln von Hand:
   - Mail in den Spam-Ordner gezogen (Outlook, iPhone, Web-App): wird als Spam gelernt.
   - Mail aus dem Spam-Ordner zurückgeholt: wird als normal gelernt, Absender kommt auf die Whitelist.
   - Gelesene Mails im Posteingang: werden als normal gelernt.
   - "Ist Spam" / "Kein Spam" in der Web-App: wirkt genauso.
5. Automatisch handeln darf der Filter erst, wenn er mindestens 30 Spam- und 30 normale Mails gelernt hat.

Der Filter **löscht nie etwas**. Er markiert oder verschiebt nur. "Löschen" in der Web-App verschiebt in den Papierkorb.

## Betriebsart
- `DRY_RUN=1` (Standard im Workflow mit `live` aus): **nur markieren.** Nichts wird verschoben. Verdachtsmails siehst du
  in der Web-App (Zahl am App-Symbol, Benachrichtigung). Entscheiden tust du per Knopf. **So läuft es aktuell.**
- `DRY_RUN=0` (Workflow `deploy` mit `live` an): neuer Spam wird automatisch in den Spam-Ordner verschoben.

## Web-App
Adresse: `https://spam.204-168-249-66.sslip.io`, Anmeldung mit `WEB_TOKEN` (mind. 16 Zeichen, Cookie 30 Tage).

- **Posteingang:** Chips *Ungelesen* (Standard, blau), *Spam-Verdacht* (rot, pulsiert solange es Verdacht gibt), *Alle*.
  Neueste zuerst, deutsche Zeit. Knöpfe: Ist Spam, Kein Spam, Löschen, bei Verdacht auch "Alle verschieben".
- **Spam:** Inhalt des Spam-Ordners, "Doch kein Spam" holt Fehlgriffe zurück.
- **Bilanz:** Wie gut arbeitet der Filter? Neben den Spalten zählt der Satz oben auch Spam, den IONOS direkt aussortiert hat (zählt nicht mit). Pro Woche: *erkannt* (gemeldet und wirklich Spam), *durchgerutscht* (du hast es als
  Spam markiert, der Filter nicht), *Fehlalarm* (gemeldet, aber du sagtest "Kein Spam"), *offen* (noch nicht entschieden).
  Jede Mail im Posteingang zeigt außerdem ihren *Spam-Wert* in Prozent (bei Mails unter der Schwelle klein, bei Verdacht als rotes Schild). Offene Meldungen stehen darunter mit Knöpfen (Ist Spam, Kein Spam, Löschen). Gemeldete Mails, die ohne Entscheidung aus dem Posteingang verschwunden sind, zählen neutral als *gelöscht* (Prüfung alle 10 Minuten). Gerechnet aus dem Verlauf, zählt ab dem Einbau, nicht rückwirkend. Mails aus der einmaligen Prüfung des Altbestands (`sweep`) zählen nicht mit (neue Einträge sind gekennzeichnet, ältere erkennt die Bilanz daran, dass 8 oder mehr Meldungen in einer Minute stehen).
  **Wann auf Automatik umschalten:** Fehlalarme selten (Richtwert höchstens 1 auf 50 Meldungen), Erkennung mindestens etwa 80 %, und mindestens 30 bis 50 entschiedene Mails. Das sind Richtwerte, keine feste Regel. Umgeschaltet wird nur auf Zuruf: Workflow `deploy` mit `live` an.
- **Verlauf:** was der Filter entschieden hat.
- **Als App:** iPhone: Safari, Teilen, "Zum Home-Bildschirm" (Icon: Türsteher mit Brief). Mac: Chrome, "Seite als App installieren",
  oder Safari, "Zum Dock hinzufügen".
- **Benachrichtigungen:** Web-Push (VAPID) plus Zahl am App-Symbol. iPhone ab iOS 16.4, nur wenn die App auf dem
  Home-Bildschirm liegt. Pro Durchlauf höchstens eine Sammelmeldung. Schalter und "Test senden" ganz oben im Posteingang.

## Betrieb auf dem Server
Alles läuft per GitHub Actions (`.github/workflows/deploy.yml`), nichts wird von Hand auf dem Server gemacht.
Jeder Push auf `main` (außer reine README- oder Test-Änderungen) deployt automatisch. Von Hand: Actions, "Deploy", "Run workflow".

| Aktion | Wirkung |
|---|---|
| `deploy` | Code übertragen, Container neu bauen und starten. Mit `live` an: automatisch verschieben, sonst nur markieren. |
| `train` | Einmal lernen aus Spam-Ordner und Posteingang. Stoppt vorher den Filter. |
| `sweep` | Einmal alle vorhandenen Posteingangs-Mails prüfen (trocken, mit `live` wirklich verschieben). |
| `nginx` | Web-Adresse einrichten (nginx-Block plus Zertifikat). Nur einmal nötig. |
| `status` | Zeigt nur an: Sicherungen, Dateien im Datenordner, laufende Container, freier Platz, Bilanz und offene Meldungen (nur Zahlen). Startet nichts neu. |
| `restore` | Neueste Sicherung des Lernstands zurückspielen. |
| `evaluate` | Misst auf den echten Mails, wie gut verschiedene Verfahren trennen. Ändert nichts, Protokoll enthält nur Zahlen. |

Nur `deploy` setzt die Betriebsart neu. Alle anderen Aktionen behalten sie bei.

**Secrets** (GitHub, Einstellungen, Secrets): `HETZNER_SSH_KEY`, `IMAP_USER`, `IMAP_PASSWORD`, `WEB_TOKEN`.
Optional: `NTFY_URL`, `CERTBOT_EMAIL`. Optionale Variablen: `SPAM_FOLDER` (Standard `Spam`), `HAM_FOLDERS`.
Passwörter stehen nur dort, nie im Code und nie im Log (der Workflow zeigt nur Längen).

**Server:** `/opt/spam-filter` auf dem gemeinsamen Hetzner-Server. Drei Container (Compose):
`spamfilter` (Dauerbetrieb, 224 MB), `web` (nur `127.0.0.1:3200`, 160 MB, von außen nur über nginx mit HTTPS), `train` (nur auf Abruf, 512 MB).
Daten in `/opt/spam-filter/data`:

| Datei | Inhalt |
|---|---|
| `model_lr.json` | Gelerntes: bis zu 800 Beispiele je Art (nur Merkmale) und die Gewichte. `model.json` ist das frühere Verfahren und wird nicht mehr benutzt. |
| `state.json` | Merkzettel, welche Mails schon gesehen sind |
| `view.json` | Schnappschuss für die Web-App (150 Posteingang, 60 Spam) |
| `decisions.jsonl` | Verlauf, nur die letzten 5.000 Einträge |
| `backups/` | Sicherungen des Lernstands (siehe unten) |
| `feedback.jsonl` | Knopfdrücke aus der Web-App, bis der Filter sie verarbeitet hat |
| `push_subs.json`, `vapid_*` | Geräte für Benachrichtigungen und deren Schlüssel |

**Wachstum:** Es werden keine Mails gespeichert, nur Merkmale. Je Art (Spam, normal) bleiben höchstens die letzten 800 Beispiele, der Verlauf ist auf
5.000 Einträge begrenzt. Der Speicherbedarf bleibt dadurch klein. Neu gelernt wird gesammelt, höchstens alle 5 Minuten.

**Sicherung:** Der Filter sichert den Lernstand (`model.json`, `state.json`, Verlauf, Geräte für Benachrichtigungen) einmal täglich nach
`data/backups/`, die letzten 14 bleiben. Vor jedem `train` wird zusätzlich gesichert. Ein leeres oder kaputtes Modell wird nie gesichert,
damit es keine gute Sicherung verdrängt. Zurückspielen: Workflow, Aktion `restore` (nimmt die neueste Sicherung, sichert den aktuellen Stand vorher).
Grenze: Die Sicherungen liegen auf demselben Server. Sie schützen vor Fehlern und Überschreiben, **nicht** vor einem Totalverlust des Servers.
Dafür ist eine Hetzner-Server-Sicherung (Snapshot/Backups in der Hetzner-Konsole) die richtige Lösung. Dieses Repo ist öffentlich,
darum werden Lerndaten (Absender, Betreffs) bewusst nicht dort abgelegt.

**Wofür die Sicherung da ist und wer sie nutzt:** Niemand im Alltag. Der Filter legt sie selbst an, ohne Zutun. Sie ist eine Versicherung für den
Fehlerfall: Ist das Modell kaputt oder leer (die Web-App zeigt dann "Gelernt: 0 Spam", oder der Filter meldet alles oder nichts), holt die Aktion
`restore` den letzten guten Stand zurück. `status` zeigt nur an, welche Sicherungen es gibt. Es bleiben die letzten 14 Tage (eine pro Tag, ca. 1 MB je Stand, also höchstens etwa 15 MB).
Bewusst so gewählt: täglich sichern, damit im Fehlerfall höchstens ein Tag Lernen verloren geht.

**Schutz vor Aussperrung:** Schlägt die Anmeldung bei IONOS fehl, wartet der Filter 15 Minuten, bevor er es wieder versucht.

## Befehle und Einstellungen
- `python -m spamfilter train` einmalig lernen
- `python -m spamfilter once` ein Durchlauf, `run` Dauerbetrieb
- `python -m spamfilter web` Web-App (Port 8080)
- `python -m spamfilter sweep` vorhandene Posteingangs-Mails prüfen
- `python -m spamfilter backup` / `restore [Name]` Lernstand sichern / zurückspielen (ohne Postfach-Anmeldung)

Umgebungsvariablen: `IMAP_USER`, `IMAP_PASSWORD` (Pflicht), `IMAP_HOST` (imap.ionos.de), `SPAM_FOLDER` (Spam),
`INBOX_FOLDER`, `HAM_FOLDERS`, `THRESHOLD` (0.9), `DRY_RUN` (1), `POLL_SECONDS` (60), `DATA_DIR` (data),
`WEB_TOKEN`, `TZ_NAME` (Europe/Berlin), `PUSH_CONTACT`, `NTFY_URL` (optional).

Tests: `python -m unittest discover -s tests -t .`

## Wie gut ist die Erkennung (Messung vom 24.12.2026)
Auf den echten Mails des Postfachs (114 Spam aus dem Spam-Ordner, 600 gelesene normale Mails, 5-fache Kreuzvalidierung):
das frühere Verfahren (Naive Bayes) war nicht brauchbar (kaum Treffer bei wenigen Fehlalarmen), die logistische Regression mit Zusatzmerkmalen
erkannte bei Schwelle 0,9 rund 92 % des Spams bei etwa 1 % Fehlalarmen. Einschränkung: Der Spam-Ordner enthält überwiegend Mails, die IONOS schon
selbst aussortiert hat. Spam, der durch den IONOS-Filter bis in den Posteingang kommt, ist schwerer. Dafür gab es nur 3 Messfälle, die Zahl
für diesen Fall ist also offen. Die Aktion `evaluate` wiederholt die Messung (nur Zahlen im Protokoll).

## Bekannte Grenzen
- Der Spam-Ordner heißt auf dem Server `Spam`, Outlook zeigt ihn als "Junk E-Mail".
- Gelernt wird aus dem, was du tust. Lag früher Spam im Posteingang, steckt er teils in den "normalen" Beispielen.
- Es werden nur die ersten 250 KB einer Mail gelesen.
- Zustellung der Benachrichtigungen hängt an iOS/Browser. Sie ist von uns nicht über Monate erprobt.
- Spammer ändern ihre Tricks. Alte Beispiele zählen aktuell genauso viel wie neue.
