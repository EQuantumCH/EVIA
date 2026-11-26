# ITGC Evidence Agent 3.0

Lehrprototyp (DIP, Gruppe 2) mit synthetischen Daten. Das Audit-Team beschreibt eine Kontrolle in
natürlicher Sprache, lädt die interne Stichprobe und beliebige Kundennachweise hoch. Die KI (Gemini)
schlägt Prüfkriterien, Spaltenzuordnungen und erkannte Werte vor; der Python-Code prüft die bestätigten
Kriterien je Stichprobenposition; das Audit-Team bestätigt jeden Schritt und entscheidet.

## Ablauf in der App
1. **Kontrolle beschreiben** (Textfeld) → «Prüfkriterien vorschlagen». Die KI leitet Prüfprozess,
   Prüfschema und ausführbare Regeln ab. Nicht eindeutige oder technisch nicht unterstützte
   Anforderungen erscheinen als **offene manuelle Prüfpunkte**. Korrektur in der Tabelle oder in Worten,
   dann bestätigen.
   Optional eine Richtlinie bzw. einen Standard (PDF/Text) hochladen, z.B. mit Fristen je Priorität.
2. **Hochladen**: Stichprobe (CSV/Excel mit beliebigen Spaltennamen; Vorgangs-ID, Benutzer, System und
   Zeitpunkt werden erkannt und können in «Stichprobe: Spaltenzuordnung» korrigiert werden),
   Kundennachweise (Excel, CSV, PDF mit Text oder Scan, PNG/JPG-Screenshots, TXT/MD/DOCX); Population, Berechtigungsliste und Richtlinien unter «Weitere Unterlagen».
3. **«Nachweise mit KI analysieren»**: Tabellen werden vollständig per Code eingelesen (Titelzeilen,
   eigene Spaltennamen, Zusatzspalten, getrennte Datum-/Uhrzeitspalten, Zeitzonenspalte); die KI sieht nur
   Spaltenköpfe und Beispielwerte. PDF/Bilder werden von der KI gelesen; unsichere Werte gelten nicht als Fakt.
   Rollen je Datei: Vorgangsnachweis, **Population**, Berechtigungsliste oder Kontext.
   **Einmalige Bestätigung an einem Beispiel**: Stichprobe ↔ Population ↔ Nachweis nebeneinander mit
   Schlüsselabgleich und Original darunter (eine Kachel). Alle übrigen Dateien laufen im Hintergrund;
   Einzelansicht je Datei nur über einen optionalen Schalter.
4. **Verknüpfungsübersicht** je Sample (Population, Treffer, Duplikate, andere Systeme) → «Prüfung starten».
5. **Ergebnis**: Zusammenfassung und kurze Begründung je Sample, Nachforderung als E-Mail-Entwurf
   (Download als .eml öffnet in Outlook einen bearbeitbaren Entwurf), Review und ZIP-Export.
   Manuelle Prüfpunkte (nicht automatisierbar) werden auf Kontrollebene gelistet und nachgefordert,
   sie verändern den Sample-Status nicht.

Unterstützte Regeltypen: Wert vorhanden, Vergleiche, Listen, Zeitreihenfolge, Frist in Stunden und
**Berechtigung zum Zeitpunkt** (`authorized_at`, gegen eine Rollenliste mit Gültigkeiten).

## Lokal starten
```bash
pip install -r requirements.txt
streamlit run app.py
```
API-Schlüssel in der Seitenleiste erfassen oder `GOOGLE_API_KEY` in `.env` bzw. Streamlit-Secrets.
Modell optional über `GEMINI_MODEL` (Standard `gemini-flash-latest`).

## Demo und Tests
- Demo-Paket: `data/demo/` (neu erzeugen mit `python scripts/generate_demo.py`). Kontrollbeschreibung in
  `Kontrollbeschreibung.txt`; Export mit 2'000 Zeilen × 16 Spalten; erwartetes Ergebnis:
  17 erfüllt, 3 Ausnahmen (S016–S018), 5 offen (S019 unsichere Angabe im Scan, S021 Widerspruch,
  S022 Uhrzeit fehlt, S023 nur anderes System, S025 Genehmiger fehlt).
- Tests ohne API-Aufruf: `python -m pytest -q tests`

Weitere Hinweise: [docs/UPDATE_ANLEITUNG.md](docs/UPDATE_ANLEITUNG.md)
