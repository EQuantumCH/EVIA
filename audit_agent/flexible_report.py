"""Generic workpapers include rule definitions, confirmed imports and row provenance."""
import io
import json
import zipfile
from dataclasses import asdict
from .core import csv_bytes
from .pdf_report import workpaper_pdf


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
    rule_rows = [{"sample_id": f["sample_id"], **r} for f in case.findings or [] for r in f["rule_results"]]
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Arbeitspapier.pdf", workpaper_pdf(case))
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
