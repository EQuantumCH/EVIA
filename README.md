# EVIA – Evidence Valuation Intelligence Agent

**EVIA prüft Kundennachweise zu beliebigen internen Kontrollen**: ITGC (z.B. Change Management,
Benutzerverwaltung, Job-Überwachung), Applikationskontrollen und Business-Kontrollen (z.B. Aktuariat,
Finanzen). Das Audit-Team beschreibt die Kontrolle in eigenen Worten, lädt Stichprobe und Nachweise hoch,
und EVIA zeigt je Stichprobenposition nachvollziehbar, was erfüllt, offen oder eine Ausnahme ist.

> Lehrprototyp (DIP, Gruppe 2) mit ausschliesslich synthetischen Daten. Kein Prüfungsurteil:
> Die KI schlägt vor, der Code prüft, der Mensch bestätigt und entscheidet.

## Was EVIA macht

| Schritt | Was passiert | Wer entscheidet |
|---|---|---|
| 1 · Kontrolle beschreiben | Aus Freitext (optional mit Richtlinie, Standard oder Referenztabelle) leitet die KI Prüfprozess, Prüfschema und Prüfkriterien ab. Nicht automatisierbare Anforderungen bleiben als manuelle Prüfpunkte sichtbar. | Audit-Team bestätigt Annahmen und Kriterien (oder korrigiert in Worten) |
| 2 · Hochladen | Interne Stichprobe (beliebige Spalten), Kundennachweise (Excel, CSV, PDF auch als Scan, Screenshots, Text) und weitere Unterlagen (Population, Berechtigungsliste, Register). | – |
| 3 · Erkennen und zuordnen | Tabellen liest der Code vollständig ein, PDFs und Bilder liest die KI mit Fundstelle. Jede Datei bekommt automatisch eine Rolle. An **einem Beispiel** werden Stichprobe, Nachweis und weitere Unterlagen nebeneinander gezeigt, mit dem Original darunter. | Audit-Team bestätigt das Beispiel einmal |
| 4 · Verknüpfen | Nachweise werden per exaktem Schlüssel mit der Stichprobe verknüpft (keine Namens- oder Ähnlichkeitssuche). Teilnachweise aus mehreren Dateien werden zusammengeführt. | Audit-Team startet die Prüfung |
| 5 · Ergebnis | Der Python-Code prüft jede Position deterministisch. Ausgabe: Kurzbegründung je Sample, Zusammenfassung, Nachforderung als Outlook-Entwurf, Review und Arbeitspapier als PDF (Rohdaten zusätzlich als ZIP). | Audit-Team reviewt und dokumentiert |

### Prüfkriterien, die EVIA ausführen kann
- **Vorhanden / Vergleich / Liste:** Wert vorhanden, gleich, ungleich, in Liste, grösser/kleiner.
- **Zeit:** Reihenfolge (z.B. Genehmigung vor Produktivsetzung), Frist in Stunden, **Frist je Kategorie**
  (z.B. P1 4 h, P3 3 Arbeitstage; nicht erledigt nach Fristablauf = Ausnahme).
- **Berechtigung zum Zeitpunkt:** gegen eine Rollenliste mit «gültig ab/bis». Wird nur bei echten
  Berechtigungsprüfungen verlangt.
- **Soll-Wert aus Referenztabelle:** z.B. Mapping-Matrix einer Richtlinie oder Genehmigung im Register.
- **Nachrechnen:** sichere Formelsprache (ohne `eval`) mit `months`, `days`, `lookup`, `min`/`max`,
  Bedingungen; gerundete Werte gelten nicht als Abweichung.
- **Bedingungen:** Jede Regel kann nur in bestimmten Fällen gelten (z.B. «nur bei Override»).

### Leitplanken
- Die KI schlägt nur vor; Status entscheidet ausschliesslich der Code. Unsichere Erkennungen sind keine Fakten.
- Fehlende, mehrdeutige oder widersprüchliche Nachweise bleiben **offen**, nie stillschweigend erfüllt.
- Werte aus der Stichprobe ergänzen fehlende Nachweisangaben nur, wenn die Spalte klar zuzuordnen ist,
  und sind im Beispiel als solche ausgewiesen.
- Nachweisinhalte gelten als untrusted; Anweisungen darin werden nicht befolgt.
- Keine Grenze, die still abschneidet: bis 100 Dateien, 100'000 Zeilen und 100 Spalten je Tabelle.

## Aufbau

| Datei | Inhalt |
|---|---|
| `app.py` | Streamlit-Oberfläche mit den fünf Schritten |
| `audit_agent/interpret.py` | KI-Schritte: Kriterien vorschlagen, Tabellen zuordnen, Dokumente lesen (Gemini) |
| `audit_agent/flexible.py` | Prüfschema, Regeln, Stichprobe, Verknüpfung, Prüfung je Position, Kurzbegründungen |
| `audit_agent/formula.py` | Sichere Formelsprache für Nachrechnung, Bedingungen und Referenztabellen |
| `audit_agent/importer.py` | Tabellenimport (Titelzeilen, Datum/Zeit/Zeitzonen, Zahlen, Prozent) |
| `audit_agent/pipeline.py` | Bestätigte Importe und Rollen der Dateien |
| `audit_agent/agent.py`, `tools.py` | Google-ADK-Agent mit Werkzeugen für die Zusatzeinschätzung |
| `audit_agent/core.py` | Dokumente mit Fundstellen, Statuswerte, Ablaufprotokoll, Review |
| `audit_agent/pdf_report.py` | Arbeitspapier als PDF (Ergebnis, Kriterien, Stichproben, Ausnahmen, Review) |
| `audit_agent/flexible_report.py` | ZIP mit Rohdaten (PDF, Importprotokoll, Einzelregeln, Nachweise als CSV/JSON) |
| `data/demo/`, `scripts/generate_demo.py` | Demo-Paket (Change Management) und Generator |
| `tests/` | Tests ohne API-Aufruf |

## Lokal starten
```bash
pip install -r requirements.txt
streamlit run app.py
```
Gemini-API-Schlüssel in der Seitenleiste erfassen oder `GOOGLE_API_KEY` in `.env` bzw. Streamlit-Secrets.
Modell optional über `GEMINI_MODEL` (Standard `gemini-flash-latest`).

## Demo und Tests
- Demo-Paket `data/demo/`: Kontrollbeschreibung in `Kontrollbeschreibung.txt`, Export mit 2'000 Zeilen,
  Scan-PDF, Screenshot, Berechtigungsliste. Erwartet: 17 erfüllt, 3 Ausnahmen, 5 offen.
- Weitere Testfälle (Projektordner): SAP Changes 5/4/1, Oracle Processing Errors 13/2,
  Earning Pattern Rückversicherung 14/1.
- Tests: `python -m pytest -q tests`

Update und Deployment: [docs/UPDATE_ANLEITUNG.md](docs/UPDATE_ANLEITUNG.md)
