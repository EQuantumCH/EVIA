# Update-Anleitung: Version 3.0 auf GitHub und Streamlit

## Was sich ändert
- Keine Prozessauswahl, keine Kontrollvorlagen, kein control.json-Upload mehr. Die Kontrolle wird im
  Textfeld beschrieben; die KI schlägt Kriterien vor, das Team bestätigt oder korrigiert.
- Keine 80'000-Zeichen-Grenze mehr: Tabellen bis 100'000 Zeilen / 100 Spalten / 20 MB werden vollständig
  verarbeitet. Grenzen lösen eine sichtbare Fehlermeldung aus, nie eine stille Kürzung.
- Neue Nachweisformate: PDF (Text und Scan), PNG/JPG, TXT/MD/DOCX, mit Vorschau und Fundstellen.
- Neue Regel «zum Zeitpunkt berechtigt» gegen eine Berechtigungsliste.
- Neue Dateien: `audit_agent/interpret.py`, `audit_agent/pipeline.py`, `scripts/generate_demo.py`,
  `data/demo/*`, `tests/*`. Entfernt: `data/leavers|joiners|changes|approvals|configuration`,
  `generate_examples.py`. Neue Abhängigkeit: `pypdfium2` (PDF-Vorschau).

## 1. GitHub
Variante A (empfohlen): Pull Request vom Branch `claude/project-thread-tn38zl` nach `version2`
öffnen, prüfen und mergen.

Variante B (Web-Upload): Im Branch `version2` die geänderten Dateien hochladen
(«Add file → Upload files», Ordnerstruktur beibehalten) und die oben genannten alten Dateien löschen.

## 2. Streamlit Community Cloud
1. App öffnen → «⋮» → **Settings**.
2. Unter *General* Branch auf `version2` (bzw. den gemergten Branch) und Main file `app.py` prüfen.
3. Python-Version 3.12 (unter *Advanced settings*; bei Wechsel App neu deployen).
4. Unter **Secrets** optional hinterlegen:
   ```toml
   GOOGLE_API_KEY = "…"
   GEMINI_MODEL = "gemini-flash-latest"
   ```
   Ohne Secret wird der Schlüssel in der Seitenleiste eingegeben.
5. «Reboot app». Die neuen Pakete aus `requirements.txt` werden dabei installiert.
6. Die Upload-Grenze steht in `.streamlit/config.toml` (`maxUploadSize = 25` MB).

## 3. Funktionstest nach dem Update
1. Text aus `data/demo/Kontrollbeschreibung.txt` einfügen → «Prüfkriterien vorschlagen».
   Erwartet: Genehmiger vorhanden, Genehmigung vor Produktivsetzung, Berechtigung als Senior zum Zeitpunkt.
2. Kriterien bestätigen, `Stichprobe.csv` sowie Export, Berechtigungsliste, Scan-PDF und Screenshot
   hochladen, Policy als Kontext.
3. «Nachweise mit KI analysieren», Zuordnungen und Vorschau prüfen und bestätigen.
4. Name erfassen, Verknüpfung bestätigen, «Prüfung starten».
   Richtwert: 17 erfüllt, 3 Ausnahmen, 5 offen. Abweichungen der KI (z.B. andere Zuordnung) in der
   Oberfläche korrigieren und für Folie 15 (Golden Set) dokumentieren.

Hinweis: Nur synthetische Daten verwenden; Inhalte werden an Gemini gesendet.
