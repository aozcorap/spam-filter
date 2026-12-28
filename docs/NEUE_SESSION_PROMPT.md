Ich arbeite weiter an meinem eigenen Spam-Filter für mein IONOS-Postfach. Lies zuerst `docs/UEBERGABE.md` und `README.md` im Repo `aozcorap/spam-filter` (dort steht Stand, Entscheidungen, offene Punkte, Arbeitsweise). Füge bei Bedarf auch das private Repo `aozcorap/server-infrastruktur` hinzu (Datei `spam-filter-server.md`).

Kurz: Der Filter läuft auf meinem Hetzner-Server, im Modus "nur markieren", seit dem 24.12. mit einem neuen Erkennungsverfahren. Meine Anforderung ist unverändert: Spam soll zuverlässig erkannt und aussortiert werden, ohne dass ich es merken muss. Berichte über Auswertungen interessieren mich nicht, nur das Ergebnis.

Als Erstes: Schau in die Bilanz-Daten (Aktion `status`, nur Zahlen, keine Mailinhalte in öffentliche Protokolle!). Stand 28.12.: seit dem Wechsel 14 von 15 Spam erkannt, 1 Fehlalarm. Prüfe, ob das so bleibt, löse Probleme, und frage mich wegen Automatik erst, wenn die Richtwerte aus der Übergabe erfüllt sind.

Arbeitsweise: Deutsch, kurz, ehrlich, ohne Fachjargon, unbequeme Wahrheit zuerst, nichts erfinden, Gesichertes von Vermutung trennen. Du darfst eigene Fixes bauen, mergen und deployen, ohne mich zu fragen. Passwörter nie im Chat. Das Repo und die GitHub-Protokolle sind öffentlich, also nie Absender, Betreffs oder Mailtexte dort ausgeben.
