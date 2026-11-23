# ITGC Evidence Agent · DIP Gruppe 2

Enrique, dieses Paket enthält einen ausführbaren Lehrprototyp für euren Case
„IT-Audit-Evidenzen anfordern, prüfen und dokumentieren“. Es fokussiert den
Benutzeraustritt in einem fiktiven ERP-System. Alle Beispieldaten sind synthetisch.

**Status:** Regelengine und lokale Oberfläche geprüft. Der echte Google-ADK-Runner
wurde mit einem Skriptmodell und echten Werkzeugaufrufen getestet. Ein Live-Test
mit Gemini ist noch auszuführen, da hier kein persönlicher API-Schlüssel vorlag.
Ein Skriptmodell testet keine inhaltliche Intelligenz und keine Modellsicherheit.

## 1. Start unter Windows

1. ZIP vollständig entpacken, beispielsweise nach `C:\DIP\Audit_Evidence_Agent`.
   Programme nicht direkt innerhalb des ZIP-Archivs öffnen.
2. Python **3.12** von https://www.python.org/downloads/ installieren. Python
   Launcher mitinstallieren. Ein privater oder für die Installation freigegebener
   Rechner genügt.
3. `setup_windows.bat` doppelklicken. Die Erstinstallation braucht Internet.
4. Nach erfolgreicher Installation `start_windows.bat` doppelklicken.
5. Im Browser http://localhost:8501 öffnen. Das Konsolenfenster offen lassen.
6. „Synthetische Demo“ und „Regelbasierte Vorprüfung“ auswählen.
7. „Vorprüfung starten“ anklicken. Erwartung: **3 unauffällig, 2 Ausnahmen,
   5 offen und 1 ausserhalb Scope**.
8. Unter „Review und Export“ Reviewer, Entscheidung und Begründung ausfüllen.
   „Review dokumentieren“ anklicken und das Arbeitspapier herunterladen.

Bei einer Fehlermeldung bleibt das Fenster offen. Typische Lösungen stehen in
Abschnitt 11. Zum Beenden im Konsolenfenster `Strg+C` drücken.

## 2. Start mit Terminal, macOS oder Linux

Im entpackten Projektordner:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m streamlit run app.py
```

Unter Windows funktioniert derselbe Ablauf ohne Aktivierung der Umgebung:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Die Anwendung ist lokal auf `localhost` gebunden. Sie wurde nicht öffentlich
veröffentlicht. Der laufende Browser dient als Oberfläche für den Python-Prozess.

## 3. Echten KI-Agenten einschalten

1. In eurem eigenen Google-AI-Studio-Konto einen Gemini-API-Schlüssel erstellen:
   https://aistudio.google.com/apikey . Verfügbarkeit und Kontingent im Projekt
   prüfen. Kosten können anfallen. Ein ChatGPT-Abonnement enthält keinen
   Gemini-API-Zugang.
2. App starten und in der Seitenleiste „KI-Agent mit Google ADK“ auswählen.
3. Schlüssel im Passwortfeld eingeben. Er bleibt im lokalen Prozess und wird
   nicht in Ergebnisse oder Exportdateien geschrieben.
4. Eine im Projekt verfügbare Modell-ID eintragen. Voreinstellung:
   `gemini-flash-latest`. Für einen vergleichbaren Abschlusstest nach Möglichkeit
   einen festen Modellstand wählen und im Ergebnisprotokoll festhalten.
5. Bestätigen, dass nur synthetische Testdaten an die Gemini-API übertragen werden.
6. „Agentenlauf starten“ anklicken. Normalerweise einige Sekunden bis wenige
   Minuten warten. Pro Lauf gelten 150 Sekunden Gesamtzeit, 24 Modellaufrufe und
   60 Werkzeugaufrufe als Grenzen. Ein Abbruch bleibt sichtbar.
7. Unter „Evidenzen und Zuordnung“ die Vorschläge und wortgetreuen Zitate prüfen.
   Unter „Ablaufprotokoll“ die tatsächlich aufgerufenen Werkzeuge ansehen.
8. Bei einer Warnung „KI-Lauf unvollständig/abgebrochen“ die Ergebnisse als
   unvollständig behandeln. Eine verfügbare Regelvorprüfung beweist keinen
   erfolgreichen KI-Lauf.

Optional: `.env.example` nach `.env` kopieren und dort den eigenen Schlüssel
eintragen. `.env` niemals teilen oder in die Abgabe aufnehmen. Das Passwortfeld
der Anwendung vermeidet Probleme mit ausgeblendeten Dateiendungen unter Windows.

## 4. Was der Agent tut

Der Sprachmodell-Agent verfolgt ein Objective und entscheidet, welche der sechs
Werkzeugfunktionen er wann aufruft. Google ADK führt die Werkzeugaufrufe aus und
gibt die Ergebnisse für den nächsten Modellschritt zurück. Das ist die
Agentenschleife. Der Kontext und die bisher gelesenen Fundstellen bleiben während
des Laufs im Arbeitsspeicher erhalten.

| Komponente | Konkrete Umsetzung |
|---|---|
| Ziel | Evidenzen für ITGC-UM-01 einordnen und Review vorbereiten |
| Modell | Gemini über Google ADK, Modell-ID konfigurierbar |
| Werkzeuge | Kontext holen, Dateien auflisten/lesen, Zuordnung vorschlagen, Regeln prüfen, Nachforderung entwerfen |
| Kontext/Gedächtnis | Isolierte In-Memory-Session und Eingabesnapshot pro Lauf |
| Kontrolle | Explizite Werkzeugliste, Budget, Zeitlimit, Quellenprüfung, separate Regelengine |
| Feedback | Werkzeugfehler zur Korrektur und menschliches Review |

Die separate Workflow-Schicht führt Pflichtprüfungen auch dann aus, wenn das
Modell sie auslässt. Sie kann dadurch einen Arbeitspapierentwurf liefern, ohne
einen unvollständigen Agentenlauf als erfolgreich auszugeben.

**Regelbasierter Modus:** kein Sprachmodell und keine semantische Zuordnung.
Der Modus ist eine nachvollziehbare Vergleichsbasis und Demo-Reserve.

## 5. Der abgegrenzte Fachfall

Fiktive Kundenregel: Ein ERP-CH-Konto muss innerhalb von **24 verstrichenen
Stunden** nach dem wirksamen Austrittszeitpunkt deaktiviert sein. Genau 24 Stunden
sind zulässig. Diese Regel stammt aus dem synthetischen Case und ist kein
allgemeiner Prüfungsstandard. Für einen anderen Kunden ist sie anzupassen.

Eingaben sind Kontrollbeschreibung, vorgegebene Stichprobe, normalisierte
IAM-Exporte und ergänzende Dokumente. Die Population, Stichprobenziehung und
Verlässlichkeit der Exporte beurteilt das Audit-Team separat.

| Status | Bedeutung |
|---|---|
| VORPRUEFUNG_OHNE_AUFFAELLIGKEIT | Die vorliegenden normierten Daten erfüllen die definierte Fristregel |
| AUSNAHME | Die normierten Daten zeigen Fristüberschreitung oder ein noch aktives Konto nach Fristende |
| OFFEN | Nachweis fehlt, ist widersprüchlich, ungültig oder erfordert Plausibilisierung |
| AUSSERHALB_PERIODE | Stichprobenposition betrifft eine andere Periode oder ein anderes System |

Ein unauffälliger Treffer belegt weder die Wirksamkeit der Gesamtpopulation noch
die Echtheit oder Vollständigkeit des Exports. Eine offene Position kann sich
nach Eingang ergänzender Evidenz als unauffällig oder als Ausnahme erweisen.

## 6. Eigene synthetische Testdaten verwenden

1. `data/demo` kopieren und unter neuem Namen bearbeiten. Originaldemo für den
   Vortrag beibehalten.
2. In `control.json` Kontroll-ID, Zielsystem, Prüfperiode, Titel, Objective und
   `max_hours` anpassen. Die JSON-Struktur unverändert lassen.
3. In `samples.csv` eure ausgewählten Austritte definieren.
4. Die technischen Evidenzen als UTF-8-CSV mit genau benannten Pflichtspalten
   vorbereiten. Weitere Spalten sind zulässig. Datum und Uhrzeit mit Zeitzone.
5. In der App „Eigene synthetische Testdaten“ auswählen und alle Dateien laden.
6. Nach Änderungen einen neuen Lauf starten. Frühere Reviews werden in der App
   für veränderte Eingaben verworfen.

Stichprobe:

```csv
employee_id,system,termination_at
U001,ERP-CH,2026-09-01T17:00:00+02:00
```

Technische Evidenz:

```csv
employee_id,system,status,disabled_at,as_of
U001,ERP-CH,disabled,2026-09-01T20:00:00+02:00,2026-09-05T12:00:00+02:00
```

`status` muss `disabled` oder `active` sein. Bei `active` bleibt `disabled_at`
leer. `as_of` dokumentiert den Export-/Beobachtungsstichtag. Die Identität wird
über die Kombination aus `employee_id` und `system` abgeglichen. In einer echten
Umsetzung wäre eine verlässliche Zuordnung von Mitarbeitenden zu sämtlichen
relevanten Konten und Systemen erforderlich.

Eine Fundstelle „Datensatz 3“ meint den dritten logischen CSV-Datensatz nach dem
Header, nicht zwingend die vierte physische Textzeile. Semikolon, Komma und Tab
werden erkannt. Zeitstempel ohne Zeitzone werden nicht geraten.

**Formate:** CSV für technische Prüfung und Kontext, TXT/MD und textbasierte PDFs
für die semantische Einordnung, XLSX für Kontext. PDF-Scans brauchen zunächst OCR.
PDF, TXT und XLSX werden bewusst nicht ungeprüft in bestandene Fristtests
umgewandelt. Excel-Formeln werden nicht ausgeführt. Für weitere Kontrollen muss
zusätzliche Fachlogik implementiert werden.

Grenzen: 20 Dateien, 5 MiB pro Datei, 50 PDF-Seiten, 1000 CSV-Datensätze bzw.
XLSX-Zeilen je Blatt, 50 XLSX-Spalten, 80000 Textzeichen pro Datei und 200000 im
gesamten Lauf. Zu grosse oder fehlerhafte Inhalte werden sichtbar abgewiesen.
Identische Dateiinhalte werden anhand ihres Hashes zusammengeführt.

## 7. Code verstehen und ändern

| Datei | Funktion | Typische Anpassung |
|---|---|---|
| `app.py` | Oberfläche, Upload, Moduswahl, Review, Download | Beschriftung oder zusätzliche Ansicht |
| `audit_agent/agent.py` | ADK-Agent, Runner, Session, Abbruchgrenzen | Modell, Budget, Zeitlimit |
| `audit_agent/instruction.txt` | Agentenziel und Arbeitsanweisung | Zuordnungsanforderungen und Briefing |
| `audit_agent/tools.py` | Sechs eng abgegrenzte Werkzeuge | Neue geprüfte Funktion anbinden |
| `audit_agent/core.py` | Dateileser, Datenmodell, deterministische Regeln | Kontrolllogik, Feldschema, Datenvalidierung |
| `audit_agent/report.py` | HTML-, JSON- und CSV-Export | Zusätzliche Arbeitspapierfelder |
| `data/demo` | Kontrolle, Stichprobe, Evidenzen, erwartete Status | Neue synthetische Testszenarien |
| `tests` | Automatische Fach- und Integrationsprüfungen | Neue Grenzfälle |
| `docs/Prototyp_Prozess.bpmn` | Fachliches BPMN-Modell des Prototyps | Im BPMN-Editor fachlich überarbeiten |
| `docs/live_evaluation.csv` | Vorlage für echte KI-/Zeitvergleiche | Ergebnisse nach Live-Tests eintragen |

Zum Einstieg `agent.py` öffnen: Der Aufruf `LlmAgent(..., tools=tools.functions())`
verbindet das Modell mit euren Fähigkeiten. Ein Werkzeug ist eine normale
Python-Funktion mit klarer Eingabe, Rückgabe und Beschreibung. `Runner.run_async`
steuert den Austausch zwischen Modell und Werkzeugen.

Für die Präsentation reicht es, diesen Weg an einem Aufruf von `read_evidence`
und `propose_mapping` zu erklären. Ihr müsst nicht jedes ADK-Detail kennen.
Neue Kontrollfamilien gehören in eine eigene Regelklasse mit Tests und
Kontrollkonfiguration, nicht bloss in einen längeren Prompt.

## 8. Export und Prozessdaten

Das Exportpaket enthält:

- `Arbeitspapier.html`: im Browser öffnen, optional als PDF drucken.
- `audit_result.json`: strukturierte Ergebnisse, Quellen, Konfiguration,
  Datenfingerabdruck und Review.
- `findings.csv`: Übersicht der Stichprobenpositionen.
- `event_log.csv`: Case-ID, Aktivität, UTC-Zeitstempel, Lifecycle, Ressource und
  Details der Werkzeuge. Für eine spätere Analyse lassen sich beispielsweise
  Start-/Endereignisse derselben Aktivität paaren.
- `Nachforderung_ENTWURF.txt`: unversandter Text für den Kunden.

Die Case-ID ist die eindeutige Lauf-ID. Wiederholte Läufe desselben Objectives
sind verschiedene Prozessinstanzen. Dauer der automatischen Verarbeitung,
manuelle Reviewdauer und Kundenwartezeit sind unterschiedliche Messgrössen.
Ein Event-Log allein ist noch kein Process Mining. Es werden kein Discovery-
Algorithmus und kein Token-Replay ausgeführt.

Dateihashes dokumentieren den verwendeten Dateistand. Sie beweisen weder die
Authentizität der Ursprungsdaten noch bilden sie ein unveränderbares Archiv.
Vor einem Neustart oder Schliessen der Sitzung exportieren. Die App besitzt keine
persistente Fallverwaltung und keine Authentifizierung.

## 9. Prüfen und Demo üben

Im Projektordner mit dem Python aus der virtuellen Umgebung:

```bash
python -m unittest discover -s tests -v
python run_demo.py
```

Unter Windows gegebenenfalls `python` durch `.\.venv\Scripts\python.exe`
ersetzen, unter macOS/Linux durch `.venv/bin/python`.

Die Tests prüfen unter anderem elf erwartete Demostatus, genau 24 Stunden und
eine Sekunde zu spät, Zeitzonen, fehlende IDs, widersprüchliche/fehlerhafte
Nachweise, Quellenprüfung und Exporte. ADK-Integrationstests verwenden den echten
Runner mit einem Skriptmodell, das Werkzeugaufrufe erzeugt. Ein Test simuliert
einen Verbindungsabbruch. Die dabei absichtlich erzeugte Fehlerspur kann trotz
abschliessendem `OK` im Terminal erscheinen.

**Nicht getestet:** echte Gemini-Antworten, tatsächliche Modellkosten,
Zuverlässigkeit auf unbekannten Dokumenten, vollständige Abwehr von Prompt
Injection und Produktivbetrieb. Das sind offene Arbeitspunkte.

Vor dem 2. Dezember:

1. Mit eigenem Schlüssel drei echte KI-Läufe derselben Demo durchführen.
2. Zitate und fachliche Zuordnung gegen eine manuell erstellte Referenz prüfen.
3. Zwei zusätzliche, vorher nicht gemeinsam gelöste Dokumentensets verwenden.
4. Manipulationsdatei in der Demo bewusst prüfen. Die unveränderlichen
   Regelresultate sind geschützt; das Modellbriefing kann dennoch fehlerhaft sein.
5. Gesamtzeit inklusive Lesen, Review und Korrekturen gegen manuelle Bearbeitung
   vergleichen. `docs/live_evaluation.csv` ausfüllen.
6. Live-Demo vorab als Video oder Bildschirmaufnahme sichern. Eine Aufnahme
   kennzeichnen und den regelbasierten Reservemodus offen benennen.

## 10. Euer Umfang bis 2. Dezember

Beibehalten: ein Objective, ein Zielsystem, feste Stichprobe, synthetische Daten,
nachvollziehbare Quellen, menschliches Review und Export.

Nach hinten stellen: SharePoint/Teams-Anbindung, automatische E-Mails, OCR,
authentifizierte Rollen, Produktionsfreigabe, mehrere Agenten und umfassende
ITAC-/Regulierungsprüfungen. Diese Funktionen gehören zur Ausbauperspektive.

Erfolgskriterien sind vor dem Live-Test festzulegen, beispielsweise keine
erfundenen Fundstellen, Erkennung aller vorbereiteten kritischen Lücken,
fachlich korrekte Zuordnung und nachvollziehbare Reviewdokumentation. Eine kleine
Demo liefert keine verlässliche allgemeine Genauigkeitsquote.

## 11. Häufige Probleme

| Meldung/Problem | Vorgehen |
|---|---|
| `py` oder Python 3.12 fehlt | Python 3.12 inklusive Launcher installieren, neues Terminal öffnen |
| `No module named streamlit` | Setup im entpackten Projektordner durchführen, Python aus `.venv` verwenden |
| Port 8501 belegt | App mit `python -m streamlit run app.py --server.port 8502` starten |
| Modell nicht verfügbar / Abbruch | Modell-ID, API-Schlüssel, Projektfreigabe, Kontingent und Internet prüfen |
| Regelvorprüfung trotz KI-Fehler sichtbar | Erwartetes Verhalten. Warnung ernst nehmen, KI-Zuordnung nacharbeiten |
| CSV wird nur als Kontext erkannt | Pflichtspalten und Schreibweise prüfen, als UTF-8 speichern |
| Datum wird abgewiesen | ISO-Format mit `Z` oder Offset wie `+02:00` verwenden |
| PDF ohne Text | OCR vorab durchführen oder einen Textauszug als TXT bereitstellen |
| Exportstichtag liegt in Zukunft | Exportdaten und Zeitzone berichtigen |
| Nach Eingabeänderung verschwindet Ergebnis | Neuer Datenstand erfordert einen neuen Lauf und neues Review |

## 12. Quellen und Unterrichtsbezug

Primäre technische Dokumentation, abgerufen am 9. November 2026:

- Google ADK Python: https://google.github.io/adk-docs/get-started/python/
- Function Tools: https://google.github.io/adk-docs/tools-custom/function-tools/
- RunConfig: https://google.github.io/adk-docs/runtime/runconfig/
- Streamlit Installation: https://docs.streamlit.io/get-started/installation/command-line

Eure hochgeladenen Unterlagen: Job Insight Canvas/Prozess auf beiden Folien der
Gruppen-PowerPoint; Modulintro PDF-Seite 32 zum Leistungsnachweis, Seite 24 zum
Agentenverständnis und Seiten 27-30 zu kompliziert/komplex; Semesterplan Seiten
1-2; Process Orchestration PDF-Seiten 34, 50 und 80-81; Process Intelligence
PDF-Seiten 8, 12-14, 24 und 53; Process Modelling PDF-Seiten 43, 46-48 und 59-65.
Seitenangaben meinen PDF-Seiten, nicht abweichende gedruckte Foliennummern.

Terminstand laut hochgeladener E-Mail von Michaela Tanner vom 28.09.2026:
Abschlusspräsentation am **08.12.2026**, Einreichung voraussichtlich einen Tag
vorher. Euer Arbeitsziel bleibt **02.12.2026**. Zusätzliche Details zu Live-Demo
oder Konzept sollen laut E-Mail im Agentenunterricht folgen. Die entsprechenden
Unterrichtsfolien vom 10. und 24. November liegen diesem Paket nicht zugrunde.
