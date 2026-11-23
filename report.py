"""Portable workpaper export with evidence inventory, trace and human review."""
from __future__ import annotations

import html
import io
import json
import zipfile
from collections import Counter
from dataclasses import asdict
from .core import AuditCase, csv_bytes


def snapshot(case: AuditCase) -> dict:
    return {
        "prototype": "DIP ITGC Evidence Agent 1.0",
        "run_id": case.run_id, "created_at": case.created_at,
        "dataset_digest": case.dataset_digest(),
        "mode": case.mode, "model": case.model,
        "agent_completed": case.agent_completed, "agent_error": case.agent_error,
        "control": asdict(case.control), "samples": case.samples,
        "input_errors": case.input_errors,
        "inventory": [d.public() for d in case.documents.values()],
        "findings": case.findings or [], "mapping_proposals": case.mappings,
        "llm_briefing_unverified": case.narrative,
        "follow_up_draft_unsent": case.request,
        "human_review": case.review, "analysis_seconds": case.analysis_seconds,
        "limitations": [
            "Fiktive Kundenregel. Kein allgemein verbindlicher 24-Stunden-Prüfungsstandard.",
            "Keine Gesamtbeurteilung der Kontrollwirksamkeit, Vollständigkeit oder Echtheit der Systemexporte.",
            "Die vorgegebene Stichprobe ist keine automatisch aus einer Population gezogene Prüfungsstichprobe.",
            "TXT, PDF und XLSX dienen der semantischen Einordnung. Fristprüfung ausschliesslich auf normalisierten IAM-CSV-Daten.",
            "Technisch verifizierte Zitate bestätigen die Existenz des Textes, nicht dessen Richtigkeit oder Relevanz.",
            "Fundstellen beziehen sich auf extrahierte Texte. CSV-Datensätze werden mit ihren Feldnamen normalisiert dargestellt.",
            "LLM-Briefing und Zuordnungen erfordern fachliche Durchsicht. Menschen können falsch liegen.",
            "Lokales Demonstrationsreview ohne Authentifizierung oder unveränderbares Archiv.",
            "Dateihashes belegen Dateistand, nicht die Echtheit der ursprünglichen Quelle.",
        ],
    }


def workpaper_html(case: AuditCase) -> str:
    def esc(value):
        return html.escape(str(value if value is not None else ""))
    def table(headers, rows):
        return "<table><thead><tr>" + "".join(f"<th>{esc(x)}</th>" for x in headers) + "</tr></thead><tbody>" + "".join(
            "<tr>" + "".join(f"<td>{esc(x)}</td>" for x in row) + "</tr>" for row in rows) + "</tbody></table>"
    data = snapshot(case)
    findings = case.findings or []
    rows = [[f["employee_id"], f["system"], f["status"], f["reason"],
             "; ".join(f"{s['document_id']} / {s['name']} / {s['locator']}" for s in f["sources"])] for f in findings]
    mapped = [[m["document_id"], m["classification"], m["locator"], m["quote"], m["reason"]] for m in case.mappings]
    inventory = [[d.document_id, d.name, d.kind, d.sha256, "; ".join(d.issues)] for d in case.documents.values()]
    count = Counter(f["status"] for f in findings)
    metrics = ", ".join(f"{k}: {v}" for k, v in count.items())
    review = json.dumps(case.review, ensure_ascii=False, indent=2) if case.review else "Ausstehend."
    return f"""<!doctype html><html lang="de"><meta charset="utf-8">
<title>ITGC-Arbeitspapier {esc(case.run_id)}</title>
<style>body{{font:15px/1.55 system-ui,sans-serif;max-width:1200px;margin:40px auto;padding:0 24px;color:#173047}}
h1,h2{{color:#123d59}}h1{{font-size:30px}}h2{{margin-top:32px;font-size:21px}}table{{border-collapse:collapse;width:100%;font-size:12px}}
th,td{{border:1px solid #c8d3dc;text-align:left;vertical-align:top;padding:8px;overflow-wrap:anywhere}}th{{background:#edf3f7}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f6f8;padding:16px}}.note{{border-left:4px solid #d6a13c;padding:12px;background:#fff8e9}}
@media print{{body{{margin:0;font-size:11px}}table{{font-size:9px}}h2{{break-after:avoid}}tr{{break-inside:avoid}}}}</style>
<h1>ITGC-Evidenzen: Vorprüfung und Review</h1>
<p class="note">Lehrprototyp mit synthetischen Daten. Kein Prüfungsurteil. Reviewstatus: {esc(case.review['decision'] if case.review else 'ausstehend')}.</p>
<p><b>Kontrolle:</b> {esc(case.control.control_id)} - {esc(case.control.title)}<br>
<b>Objective:</b> {esc(case.control.objective)}<br><b>System:</b> {esc(case.control.system)}<br>
<b>Periode:</b> {esc(case.control.period_start)} bis {esc(case.control.period_end)}<br>
<b>Regel:</b> höchstens {esc(case.control.max_hours)} verstrichene Stunden<br>
<b>Lauf:</b> {esc(case.run_id)}<br><b>Datenfingerabdruck:</b> {esc(case.dataset_digest())}<br>
<b>Modus/Modell:</b> {esc(case.mode)} / {esc(case.model)}<br>
<b>KI-Lauf vollständig:</b> {esc(case.agent_completed)}<br><b>KI-Hinweis:</b> {esc(case.agent_error)}<br>
<b>Automatische Bearbeitungszeit:</b> {case.analysis_seconds:.3f} Sekunden, ohne menschliches Review und Wartezeiten beim Kunden.</p>
<h2>1. Stichprobenbezogene Ergebnisse</h2><p>{esc(metrics)}</p>
{table(['Person','System','Status','Begründung','Evidenzfundstellen'], rows)}
<h2>2. KI-Zuordnungsvorschläge mit Fundstellen</h2>
<p>Die Zitate wurden auf Textidentität geprüft. Die Bedeutung und fachliche Einordnung erfordern Review. Ein relevanter Nachweis kann unzureichend sein.</p>
{table(['Evidenz','Kategorie','Fundstelle','Wortgetreues Zitat','Begründung'], mapped)}
<h2>3. Review-Briefing</h2><p>KI-generiert, fachlich noch zu prüfen. Die strukturierte Ergebnistabelle hat Vorrang.</p>
<pre>{esc(case.narrative)}</pre>
<h2>4. Nachforderung</h2><pre>{esc(case.request)}</pre>
<h2>5. Menschliches Review</h2><pre>{esc(review)}</pre>
<h2>6. Dateiinventar</h2>{table(['Evidenz-ID','Dateiname','Typ','SHA-256','Lesehinweise'], inventory)}
<h2>7. Eingabefehler</h2><pre>{esc(json.dumps(case.input_errors, ensure_ascii=False, indent=2))}</pre>
<h2>8. Aussagegrenzen</h2><ul>{''.join('<li>'+esc(x)+'</li>' for x in data['limitations'])}</ul>
<p>Werkzeugaufrufe und Prozessereignisse stehen in event_log.csv im Exportpaket. Originalevidenzen bleiben separat aufzubewahren.</p></html>"""


def export_zip(case: AuditCase) -> bytes:
    out = io.BytesIO()
    fields = ["employee_id", "system", "termination_at", "deadline_utc", "status", "reason", "elapsed_hours"]
    event_fields = ["case_id", "objective_id", "activity", "timestamp", "lifecycle", "resource", "details"]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Arbeitspapier.html", workpaper_html(case))
        archive.writestr("audit_result.json", json.dumps(snapshot(case), ensure_ascii=False, indent=2))
        archive.writestr("event_log.csv", csv_bytes(case.events, event_fields))
        archive.writestr("findings.csv", csv_bytes(case.findings or [], fields))
        archive.writestr("Nachforderung_ENTWURF.txt", case.request)
    return out.getvalue()
