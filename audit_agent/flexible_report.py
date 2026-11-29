"""Generic workpapers include rule definitions, confirmed imports and row provenance."""
import html
import io
import json
import zipfile
from dataclasses import asdict
from .core import csv_bytes


def snapshot(case):
    return {"prototype": "EVIA – Evidence Valuation Intelligence Agent", "run_id": case.run_id,
            "created_at": case.created_at, "dataset_digest": case.dataset_digest(),
            "mode": case.mode, "model": case.model, "agent_completed": case.agent_completed,
            "agent_error": case.agent_error, "control": asdict(case.control),
            "samples": case.samples, "confirmed_imports": case.imports,
            "normalized_records": case.records, "authorization_list": case.roster, "population_rows": len(case.population or []), "input_errors": case.input_errors,
            "inventory": [d.public() for d in case.documents.values()],
            "findings": case.findings or [], "mapping_proposals": case.mappings,
            "llm_briefing_unverified": case.narrative, "follow_up_draft_unsent": case.request,
            "human_review": case.review, "analysis_seconds": case.analysis_seconds,
            "limitations": [
                "Prüfkriterien wurden von einem Sprachmodell aus der Kontrollbeschreibung vorgeschlagen und vom Audit-Team bestätigt; nur unterstützte Regeln werden im Code ausgeführt, alles andere bleibt als manueller Prüfpunkt offen.",
                "Aus PDF/Screenshots erkannte Werte: unsichere Werte werden nicht als Fakten verwendet; nur visuell erkannte Werte wurden vom Prüfer in der Vorschau bestätigt, nicht technisch verifiziert.",
                "Vorstrukturierung und Stichprobenprüfung ersetzen kein Prüfungsurteil und keinen Nachweis der Population.",
                "Importbestätigung ist eine nicht authentifizierte Demonstrationshandlung, keine unveränderbare Auditfreigabe.",
                "Unbekannte IDs, Konvertierungsfehler, widersprüchliche Werte und fehlende Uhrzeiten bleiben sichtbar.",
                "Es werden keine Namensähnlichkeiten als Identitätsbeweis verwendet und keine fehlenden Uhrzeiten erfunden.",
                "Farben und Formeln werden nicht als automatisch verifizierte Kontrollaussagen interpretiert.",
                "Einzelne festgestellte Ausnahmen können neben noch offenen Einzelregeln bestehen.",
                "Vollständigkeit, Herkunft und Verlässlichkeit der Originaldateien sind separat zu prüfen.",
                "KI-Zuordnungen und Briefing sind fachlich zu prüfen; Originaldateien separat aufbewahren.",
            ]}


def export_zip(case):
    data = snapshot(case)
    esc = lambda x: html.escape(str(x))
    def table(headers, rows):
        return "<table><tr>" + "".join("<th>"+esc(h)+"</th>" for h in headers) + "</tr>" + "".join(
            "<tr>"+"".join("<td>"+esc(v)+"</td>" for v in row)+"</tr>" for row in rows) + "</table>"
    rule_rows = [{"sample_id": f["sample_id"], **r} for f in case.findings or [] for r in f["rule_results"]]
    findings = [[f["sample_id"], f["user_id"], f["system"], f["reference_id"], f["status"], f.get("summary", f["reason"]),
                 "; ".join(s["name"]+" / "+s["locator"] for s in f["sources"])] for f in case.findings or []]
    document = """<!doctype html><html lang="de"><meta charset="utf-8"><title>ITGC Arbeitspapier 3.0</title>
<style>body{font:14px/1.5 system-ui,sans-serif;max-width:1200px;margin:35px auto;padding:15px;color:#173047}
table{border-collapse:collapse;width:100%;font-size:12px}td,th{border:1px solid #ccd4dc;padding:7px;text-align:left;overflow-wrap:anywhere}th{background:#edf3f7}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f6f8;padding:12px}</style>
<h1>EVIA – Vorprüfung und Review</h1><p>Lehrprototyp mit synthetischen Daten. Kein Prüfungsurteil.</p>"""
    c = case.control
    document += "<h2>Kontrolle</h2><p><b>Beschreibung des Audit-Teams:</b> "+esc(c.description)+"</p><p><b>Abgeleiteter Prüfprozess:</b> "+esc(c.process)+" · <b>Titel:</b> "+esc(c.title)+"</p>"
    document += "<h3>Bestätigte Prüfkriterien</h3>"+table(["ID", "Beschreibung", "Ausführung"], [[r["id"], r["label"], "automatisch (Code)"] for r in c.rules] + [[m["id"], m["text"], "manuell: "+m["reason"]] for m in c.manual_checks])
    document += "<h3>Annahmen</h3><pre>"+esc("\n".join(c.assumptions) or "–")+"</pre>"
    document += "<details><summary>Technische Kontrolldefinition</summary><pre>"+esc(json.dumps(asdict(c), ensure_ascii=False, indent=2))+"</pre></details>"
    document += "<p>Lauf: "+esc(case.run_id)+" · Modus/Modell: "+esc(case.mode)+" / "+esc(case.model)+" · KI vollständig: "+esc(case.agent_completed)+"</p>"
    document += "<p>KI-Hinweis: "+esc(case.agent_error)+" · Datenfingerabdruck: "+esc(case.dataset_digest())+"</p>"
    document += "<h2>Stichproben</h2>"+table(["Sample", "User-ID", "System", "Vorgang", "Status", "Begründung", "Quellen"], findings)
    document += "<h2>Einzelregeln</h2>"+table(["Sample", "Regel", "Status", "Links", "Rechts", "Begründung"],
        [[r["sample_id"], r["label"], r["status"], r["left"], r["right"], r["reason"]] for r in rule_rows])
    for title, value in [("Bestätigte Importe", case.imports), ("KI-Zuordnungsvorschläge", case.mappings),
                         ("Review-Briefing", case.narrative), ("Nachforderung", case.request), ("Menschliches Review", case.review), ("Aussagegrenzen", data["limitations"])]:
        document += "<h2>"+esc(title)+"</h2><pre>"+esc(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2))+"</pre>"
    document += "</html>"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Arbeitspapier.html", document)
        z.writestr("audit_result.json", json.dumps(data, ensure_ascii=False, indent=2))
        z.writestr("import_protocol.json", json.dumps(case.imports, ensure_ascii=False, indent=2))
        z.writestr("findings.csv", csv_bytes(case.findings or [], ["sample_id", "user_id", "system", "reference_id", "event_at", "status", "summary", "reason"]))
        if hasattr(case, "request_eml"):
            z.writestr("Nachforderung_ENTWURF.eml", case.request_eml())
        z.writestr("rule_results.csv", csv_bytes(rule_rows, ["sample_id", "rule_id", "label", "status", "left", "right", "reason", "elapsed_hours"]))
        rows = [{**{k: v for k, v in r.items() if not k.startswith("_")}, "source": json.dumps(r["_source"], ensure_ascii=False),
                 "conversion_errors": json.dumps(r["_errors"], ensure_ascii=False), "precision": json.dumps(r["_precision"], ensure_ascii=False)} for r in case.records]
        z.writestr("normalized_evidence.csv", csv_bytes(rows, [*case.control.fields, "source", "conversion_errors", "precision"]))
        z.writestr("event_log.csv", csv_bytes(case.events, ["case_id", "objective_id", "activity", "timestamp", "lifecycle", "resource", "details"]))
        z.writestr("Nachforderung_ENTWURF.txt", case.request)
    return output.getvalue()
