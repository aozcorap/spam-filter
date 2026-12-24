# Übergabe: Spam-Filter (Stand 24.12.2026)

Dieses Dokument ist für eine **neue Session** gedacht. Es sagt, was gebaut ist, was entschieden wurde, was offen ist und wie wir arbeiten.
Ausführliche Beschreibung des Systems: [`README.md`](../README.md). Server-Seite: Repo `aozcorap/server-infrastruktur`, Datei `spam-filter-server.md` (privat).

## Worum es geht
Ahmet (Postfach bei IONOS, Mac-Outlook und iPhone) hatte keinen Erfolg mit den IONOS-Spamfiltern. Ziel: **eigener Filter, der aus seinen Entscheidungen lernt, ohne Regeln von Hand**,
mit Web-App (Handy und Mac) und Benachrichtigung. Sein Maßstab am Ende: **Spam wird erkannt und aussortiert, ohne dass er es merken muss.** Berichte über Auswertungen interessieren ihn nicht, nur das Ergebnis.

## Was gebaut ist (alles auf `main`, deployt)
- Python-Programm (Standardbibliothek, dazu `pywebpush`, `tzdata`) in Docker auf dem gemeinsamen Hetzner-Server `204.168.249.66` (`/opt/spam-filter`). Prüft alle 60 s per IMAP (`imap.ionos.de`), Spam-Ordner heißt auf dem Server `Spam` (Outlook zeigt "Junk E-Mail").
- **Erkennung seit 24.12.2026: logistische Regression** (`spamfilter/model.py`) mit Zusatzmerkmalen (`classifier.py`: `tokenize2`, `extra_features`: SPF/DKIM/DMARC, Absender-Unstimmigkeiten, Aufbau). Das frühere Naive Bayes (`Classifier`) ist nur noch für Tests und die Auswertung da. Modelldatei `data/model_lr.json`.
- Lernen: Spam-Ordner-Zugänge = Spam; gelesene Posteingangsmails = normal; Web-Knöpfe "Ist Spam"/"Kein Spam" wirken genauso. Neu gerechnet wird gesammelt, höchstens alle 5 Minuten. Ab 30 Spam und 30 normalen Beispielen ist der Filter "bereit".
- **Betriebsart: nur markieren** (`DRY_RUN=1`). Nichts wird verschoben. Schwelle 0,9.
- Web-App `https://spam.204-168-249-66.sslip.io` (PWA, iPhone und Mac installiert): Posteingang (Ungelesen / Spam-Verdacht pulsiert rot / Alle, mit Spam-Wert je Mail), Spam, **Bilanz**, Verlauf. Benachrichtigungen per Web-Push, Zahl am App-Symbol.
- Tägliche Sicherung (14 Tage, `data/backups`), Aktionen `restore`, `status`, `evaluate`, `train`, `sweep`, `nginx`, `deploy` im Workflow `.github/workflows/deploy.yml`.
- Aufräumen: Verlauf auf 5.000 Einträge, je Art höchstens 800 Lernbeispiele.

## Entscheidungen von Ahmet (nicht erneut aufrollen)
- Geteilter Hetzner-Server, kein eigener. **Keine KI/LLM für die Bewertung** (Datenschutz, Mail-Inhalt verlässt den Server nicht), klassisches Lernverfahren.
- Modus bleibt "nur markieren", bis die Zahlen stimmen. Umschalten nur auf sein Wort: Workflow `deploy` mit `live` an. Richtwerte: höchstens 1 Fehlalarm auf 50 Meldungen, Erkennung mindestens etwa 80 %, mindestens 30 bis 50 entschiedene Mails.
- Hetzner-Server-Sicherung (+20 %) **bewusst nicht** eingeschaltet. Sicherung nur auf dem Server, täglich, 14 Tage.
- Löschen einer gemeldeten Mail in der Web-App zählt weder als Spam noch als Fehler ("Gelöscht"). Newsletter, die ihn nicht interessieren, sind für ihn **nicht Spam**.
- Alles automatisch per GitHub Actions, nichts von Hand auf dem Server. Passwörter nie im Chat, nur als GitHub-Secrets.

## Stand der Qualität (ehrlich)
- Messung vom 24.12. (Kreuzvalidierung auf den echten Mails, 114 Spam aus dem Spam-Ordner, 600 gelesene normale): altes Verfahren unbrauchbar, neues ca. 92 % Treffer bei ca. 1 % Fehlalarm (Schwelle 0,9).
  **Einschränkung:** Der Spam-Ordner enthält überwiegend Spam, den IONOS schon selbst aussortiert hat. Spam, der bis in den Posteingang kommt, ist schwerer. Dafür gab es nur 3 Messfälle.
- Erste Rückmeldung nach dem Wechsel: von 3 gemeldeten Mails war nur 1 echter Spam. Das neue Verfahren ist in den ersten Stunden vermutlich zu scharf. **Dies ist der nächste Prüfpunkt:** Bilanz anschauen, ob Fehlalarme sinken, wenn Ahmet "Kein Spam"/"Ist Spam" tippt.
- Frühere Bilanzen waren verzerrt (IONOS-aussortierter Spam zählte als "durchgerutscht", Sammelmeldungen der Altbestand-Prüfung). Beides ist behoben (Kategorie `provider`, `via="sweep"`/Burst-Regel).

## Offene Punkte
1. **Qualität im Alltag beobachten** (siehe oben). Wenn Fehlalarme hoch bleiben: Schwelle höher (`THRESHOLD`), Datenqualität prüfen (Messung zeigte ca. 1 % "Fehlalarm" auch bei hoher Schwelle: vermutlich Spam/Werbung unter den "normalen" Mails), `evaluate` wiederholen.
2. Runtime-Schwäche: Im Dauerbetrieb werden **gelesene Posteingangsmails als normal gelernt** (`ham_pending`). Öffnet Ahmet Spam und markiert ihn nicht, lernt der Filter ihn als normal. Beim `train` zählen nur gelesene Mails.
3. Whitelist gilt je Absenderadresse ("Kein Spam" setzt sie). Ein Newsletter-Absender, der später auch Spam schickt, würde nie mehr gemeldet.
4. **Deploy-Schlüssel trennen:** Der Spam-Filter nutzt denselben root-SSH-Schlüssel (`falconix_vps`) wie Falconix. Besser: eigener Schlüssel/Benutzer. Ahmet will das später angehen.
5. Frage an Ahmet offen: Dürfen uninteressante Newsletter bei Automatik im Spam-Ordner landen, und welche will er behalten (einmal "Kein Spam")?
6. Optional: ntfy-Push (nicht eingerichtet), Hetzner-Backup für die anderen Apps auf dem Server (Falconix ist ein Kundenprojekt, keine Spam-Filter-Frage).

## So arbeiten wir (wichtig)
- **Sprache Deutsch, kurz, ehrlich, ohne Fachjargon, unbequeme Wahrheit zuerst**, nichts erfinden, Gesichertes von Vermutung trennen, nachfragen wenn unklar. Keine langen Berichte, wenn er danach nicht fragt.
- Ahmet hat Autonomie erteilt: interne Fixes, eigene PRs mergen und deployen ohne Rückfrage. Entscheidungen nur, wenn sie wirklich seine sind. Er will **Ergebnisse**, keine Zwischenberichte.
- **Das Repo `aozcorap/spam-filter` ist öffentlich, die GitHub-Protokolle ebenfalls.** Darum: keine Absender, Betreffs, Mailinhalte oder Adressen in Protokolle, Commits oder Doku. Auswertungen geben nur Zahlen aus. `server-infrastruktur` ist privat.
- Git: arbeiten auf Branch `claude/<...>`, Änderung per REST-PR mergen (`gh api -X POST repos/aozcorap/spam-filter/pulls ...`, dann `gh api -X PUT .../pulls/N/merge -f merge_method=squash`). `gh pr` ist gesperrt. Branch vorher auf `origin/main` zurücksetzen. Commit-Zeilen und PR-Texte wie in der Session-Vorgabe.
- Deploy läuft automatisch bei Push auf `main` (nicht bei reinen README-/Test-Änderungen), dauert ca. 2 Minuten. Test per Aktion im Workflow: `gh api -X POST repos/aozcorap/spam-filter/actions/workflows/deploy.yml/dispatches -f ref=main -f 'inputs[action]=status'`, Log über `.../actions/jobs/<id>/logs` lesen.
- Nach einem Wechsel des Erkennungsverfahrens einmal Aktion `train` starten.
- Tests: `python3 -m unittest discover -s tests -t .` (für alle Tests `pip install pywebpush tzdata` in eine venv).
- Eigene Ausführung auf dem Server nur über den Workflow (kein SSH vom Agenten). Der Agent hat Lesezugriff auf `server-infrastruktur` nur nach `add_repo`.

## Prompt für die neue Session
Siehe `docs/NEUE_SESSION_PROMPT.md`.
