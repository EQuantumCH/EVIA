# Update-Anleitung: EVIA auf GitHub und Streamlit

## Was sich ändert
- Export im Schritt «Review und Export»: Das Arbeitspapier ist jetzt ein übersichtliches PDF (Querformat)
  mit Ergebnis auf einen Blick, Kontrolle und Kriterien, Ergebnis je Stichprobe, Ausnahmen/offene Punkte im
  Detail, Review und Aussagegrenzen. Die Rohdaten (CSV/JSON) gibt es separat als ZIP. Neue Abhängigkeit:
  `reportlab` (in requirements.txt).
- Neues Design: Kopfbereich, nummerierte Schritte, Fortschritt in der Seitenleiste, Kennzahlen in Kacheln,
  Status mit Farbsymbolen, ruhiges Blau statt Rot.
- Teilnachweise (z.B. Vertragsstamm und Earning-Lauf) gelten nicht mehr als widersprüchlich, wenn sie sich
  nur in Feldern unterscheiden, die keine Regel braucht, oder wenn derselbe Code einmal mit Beschreibung
  geschrieben ist («EP-RA18 – Risk Attaching kurz» = «EP-RA18»).
- Alter Code der Version 1 (Austritte/24-Stunden-Regel) und ungenutzte Funktionen entfernt.
- Neuer Name: **EVIA – Evidence Valuation Intelligence Agent** (für beliebige Kontrollen, nicht nur ITGC).
- Der Agent erkennt die Art der Kontrolle: Eine Berechtigungsliste wird nur bei echten Berechtigungsprüfungen
  verlangt. Bei Konfigurations-, Stammdaten- oder Berechnungskontrollen prüft er Soll-Werte aus einer
  Referenztabelle (z.B. Mapping-Matrix der Richtlinie als Excel in Schritt 1) und rechnet Werte nach.
  Regeln können eine Bedingung haben (z.B. «nur bei Override»; dann Genehmigung im Register prüfen).
- Die Vorgangs-ID der Stichprobe wird auch ohne bekannten Spaltennamen erkannt: bevorzugt die Spalte mit
  eindeutigen ID-Werten, die in den Dateinamen der Nachweise vorkommen (z.B. «Vertrags-ID»).
- Werte, die nicht im Nachweis stehen, aber in der Stichprobe (z.B. Sparte, Deckungsbasis, Stichtag),
  werden aus der Stichprobe übernommen und im Beispiel als solche angezeigt.
- Keine Prozessauswahl, keine Kontrollvorlagen, kein control.json-Upload mehr. Die Kontrolle wird im
  Textfeld beschrieben; die KI schlägt Kriterien vor, das Team bestätigt oder korrigiert.
- Keine 80'000-Zeichen-Grenze mehr: Tabellen bis 100'000 Zeilen / 100 Spalten / 20 MB werden vollständig
  verarbeitet. Grenzen lösen eine sichtbare Fehlermeldung aus, nie eine stille Kürzung.
- Neue Nachweisformate: PDF (Text und Scan), PNG/JPG, TXT/MD/DOCX, mit Vorschau und Fundstellen.
- Neue Regel «zum Zeitpunkt berechtigt» gegen eine Berechtigungsliste.
- Stichprobe mit beliebigen Spaltennamen und Reihenfolge: Der Agent erkennt Vorgangs-ID, Benutzer, System und
  Zeitpunkt (Zuordnung unter «Stichprobe: Spaltenzuordnung» anpassbar). Ohne Sample-Nr. wird S01, S02 …
  vergeben; ohne System-Spalte wird nur über die Vorgangs-ID zugeordnet. Übrige Spalten bleiben sichtbar.
- Neue Regel «innerhalb Frist je Kategorie» (z.B. P1 4 h, P2 24 h, P3 3 Arbeitstage). Nicht gelöste
  Tickets mit abgelaufener Frist sind Ausnahmen.
- In Schritt 1 kann eine Richtlinie bzw. ein Standard (PDF/Text) hochgeladen werden; die KI übernimmt
  Fristen und Vorgaben daraus in die Kriterien.
- Bis 100 Dateien pro Lauf (vorher 30).
- Upload: «Kundennachweise» nur für die Evidenzen (z.B. Screenshots, Exporte), «Weitere Unterlagen» für
  Population, Berechtigungsliste und Richtlinien. Intern werden beide Felder gleich behandelt; die Rolle
  jeder Datei erkennt der Agent selbst.
- Drei deutlich markierte Bestätigungen (gelber Kasten mit Button, danach grüner Haken mit
  «Zurücknehmen»): Annahmen der KI, Prüfkriterien und das Beispiel in Schritt 3. Ohne Bestätigung geht es
  nicht weiter.
- Hinweistexte unter den Uploads, in der Seitenleiste und neben dem Analyse-Button entfernt.
- Schritt 3: nur noch eine Kachel. Vor der Analyse eine Übersicht («12 Nachweise hochgeladen»), danach ein
  Beispiel (Stichprobe ↔ Population ↔ Nachweis), das einmal bestätigt wird. Alle übrigen Dateien werden im
  Hintergrund mit den Vorschlägen des Agenten verarbeitet; Einzelansicht nur über den Schalter
  «Alle Dateien einzeln anzeigen und anpassen».
- Schritt 5: kurze Begründungen, Zusammenfassung, Nachforderung als Outlook-Entwurf (.eml);
  Tabs «Einzelkriterien» und «Fundstellen» entfernt (Details weiterhin im ZIP-Export).
- Neue Dateien: `audit_agent/interpret.py`, `audit_agent/pipeline.py`, `scripts/generate_demo.py`,
  `data/demo/*`, `tests/*`. Entfernt: `data/leavers|joiners|changes|approvals|configuration`,
  `generate_examples.py`. Neue Abhängigkeit: `pypdfium2` (PDF-Vorschau).

## 1. GitHub
Änderungen kommen als Pull Request in einem kurzlebigen Branch nach `main`. PR prüfen und mergen; der
Branch wird danach automatisch gelöscht (Einstellung «Automatically delete head branches»). Dauerhaft
bleibt nur `main`.

## 2. Streamlit Community Cloud
1. App öffnen → «⋮» → **Settings**.
2. Unter *General* Branch `main` und Main file `app.py` prüfen.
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
2. «Annahmen bestätigen» und «Prüfkriterien bestätigen». `Stichprobe.csv` links hochladen, rechts
   Export, Scan-PDF und Screenshot; Berechtigungsliste und Policy unter «Weitere Unterlagen».
3. «Nachweise mit KI analysieren», Beispiel prüfen und «Beispiel bestätigen».
4. Name erfassen, «Prüfung starten».
   Richtwert: 17 erfüllt, 3 Ausnahmen, 5 offen. SAP-Testfall (Ordner testfall-sap-changes, mit
   Berechtigungsliste und Population): 5 erfüllt, 4 Ausnahmen, 1 offen. Oracle-Testfall (Ordner
   testfall-oracle-processing-errors, Incident Standard in Schritt 1): 13 erfüllt, 2 Ausnahmen (S01, S11). Earning-Pattern-Testfall (Ordner testfall-earning-pattern, Policy-PDF und
   Pattern-Excel in Schritt 1, Screenshots als Kundennachweise, AER unter «Weitere Unterlagen»): 14 erfüllt, 1 Ausnahme (S09). Abweichungen der KI (z.B. andere Zuordnung) in der
   Oberfläche korrigieren und für Folie 15 (Golden Set) dokumentieren.

Hinweis: Nur synthetische Daten verwenden; Inhalte werden an Gemini gesendet.
