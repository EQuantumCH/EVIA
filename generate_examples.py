"""Recreate the synthetic v2 demonstration files. No external data or network."""
import csv
import json
from datetime import datetime, date, time
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

ROOT = Path(__file__).parent / "data" / "v2"
PERIOD = {"schema_version": 2, "system": "ERP-CH", "period_start": "2026-07-01T00:00:00+02:00",
          "period_end": "2026-09-30T23:59:59+02:00", "timezone": "Europe/Zurich", "id_case_sensitive": False}


def dtfield(label, aliases, time_aliases=None):
    return {"type": "datetime", "label": label, "aliases": aliases, "time_aliases": time_aliases or []}


def rule(id, label, op, left, **kwargs):
    return {"id": id, "label": label, "op": op, "left": "evidence."+left, **kwargs}


def write_example(name, title, fields, rules, samples, headers, rows, match_fields=None, time_columns=None):
    folder = ROOT / name
    folder.mkdir(parents=True, exist_ok=True)
    control = {**PERIOD, "control_id": "DEMO-"+name.upper(), "title": title,
               "objective": title+" anhand der bestätigten Daten und konfigurierten Einzelregeln vorprüfen. Fiktive Kundenregel; menschliches Review erforderlich.",
               "match_fields": match_fields or ["user_id", "system"], "fields": fields, "rules": rules}
    (folder/"control.json").write_text(json.dumps(control, ensure_ascii=False, indent=2), encoding="utf-8")
    with (folder/"samples.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["sample_id", "user_id", "system", "event_at", "reference_id"])
        for i, (user, event, ref) in enumerate(samples, 1):
            writer.writerow([f"S{i:03d}", user, "ERP-CH", event, ref])
    wb = Workbook()
    ws = wb.active
    ws.title = "Kundenexport"
    ws.append(["Synthetischer Export – Titelzeile ist keine Tabellenüberschrift"])
    ws.append([])
    ws.append(headers)
    for cell in ws[3]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="005C91")
    for row in rows:
        ws.append(row)
    for row in ws.iter_rows(min_row=4):
        for cell in row:
            if isinstance(cell.value, datetime):
                cell.number_format = "dd.mm.yyyy hh:mm:ss"
            elif isinstance(cell.value, date):
                cell.number_format = "dd.mm.yyyy"
            elif isinstance(cell.value, time):
                cell.number_format = "hh:mm:ss"
    for key in ws.column_dimensions:
        ws.column_dimensions[key].width = 23
    ws.freeze_panes = "A4"
    wb.save(folder/"Kundenexport.xlsx")


def main():
    event = "2026-09-01T17:00:00+02:00"
    write_example("leavers", "Austritte: Konten innerhalb von 24 Stunden deaktiviert",
        {"status": {"type": "enum", "label": "Kontostatus", "aliases": ["Benutzerstatus"], "values": ["active", "disabled"]},
         "disabled_at": dtfield("Deaktivierungszeitpunkt", ["Gesperrt am", "Sperrdatum", "Deaktiviert am"], ["Sperrzeit"]),
         "as_of": dtfield("Exportstichtag", ["Exportstand", "Exportdatum"])},
        [rule("STATE", "Konto deaktiviert", "equals", "status", value="disabled", defer_failure_until={"event":"sample.event_at","observed":"evidence.as_of","hours":24}),
         rule("TIME", "Deaktivierung spätestens 24 Stunden nach Austritt", "within_hours", "disabled_at", right="sample.event_at", max=24),
         rule("PLAUSIBLE", "Deaktivierung nicht vor Austritt", "on_or_after", "disabled_at", right="sample.event_at", on_failure="open"),
         rule("SOURCE", "Export nach dokumentierter Deaktivierung", "on_or_after", "as_of", right="evidence.disabled_at", on_failure="open")],
        [("ECAST", event, ""), ("IGMAN", event, ""), ("VIRGINIA", event, ""), ("NOTIME", event, ""), ("DUPROW", event, ""), ("OUTSIDE", "2026-10-01T17:00:00+02:00", "")],
        ["Login", "Benutzerstatus", "Gesperrt am", "Sperrzeit", "Exportstand"],
        [[" ecast ", "Gesperrt", date(2026,9,1), time(18), datetime(2026,9,5,10)],
         ["IGMAN", "Gesperrt", date(2026,9,3), time(19), datetime(2026,9,5,10)],
         ["NOTIME", "Gesperrt", date(2026,9,1), None, datetime(2026,9,5,10)],
         ["DUPROW", "Gesperrt", date(2026,9,1), time(18), datetime(2026,9,5,10)],
         ["DUPROW", "Gesperrt", date(2026,9,1), time(20), datetime(2026,9,5,10)],
         ["OUTSIDE", "Gesperrt", date(2026,10,1), time(18), datetime(2026,10,5,10)]])
    write_example("joiners", "Eintritte: Kontoanlage genehmigt und im erlaubten Zeitfenster",
        {"approved": {"type": "boolean", "label": "Genehmigt", "aliases": ["Freigabe vorhanden"]},
         "approved_at": dtfield("Genehmigungszeitpunkt", ["Genehmigung am"]),
         "created_at": dtfield("Anlagezeitpunkt", ["Konto erstellt am"])},
        [rule("APPROVED", "Genehmigung vorhanden", "equals", "approved", value=True),
         rule("ORDER", "Genehmigung vor oder bei Kontoanlage", "on_or_before", "approved_at", right="evidence.created_at"),
         rule("WINDOW", "Anlage frühestens 168 Stunden vor bis 24 Stunden nach Eintritt", "within_hours", "created_at", right="sample.event_at", min=-168, max=24)],
        [("ECAST", "2026-09-01T08:00:00+02:00", "REQ-01"), ("IGMAN", "2026-09-01T08:00:00+02:00", "REQ-02"), ("VIRGINIA", "2026-09-01T08:00:00+02:00", "REQ-03")],
        ["Benutzerkennung", "Applikation", "Request ID", "Freigabe vorhanden", "Genehmigung am", "Konto erstellt am"],
        [["ECAST", "ERP-CH", "REQ-01", "Ja", "30.08.2026 09:00", "31.08.2026 10:00"],
         ["IGMAN", "ERP-CH", "REQ-02", "Ja", "01.09.2026 10:00", "01.09.2026 09:00"],
         ["VIRGINIA", "ERP-CH", "REQ-03", "Ja", None, "01.09.2026 09:00"]],
        ["user_id", "system", "reference_id"])
    write_example("changes", "System Changes: Freigabe, Test und Funktionentrennung vor Deployment",
        {"approved": {"type": "boolean", "label": "Freigabe", "aliases": ["Freigabe vorhanden"]},
         "approved_at": dtfield("Freigabezeitpunkt", ["Freigabe am"]),
         "tested_at": dtfield("Testzeitpunkt", ["Test abgeschlossen"]),
         "deployed_at": dtfield("Deploymentzeitpunkt", ["Produktivsetzung"]),
         "approver": {"type": "id", "label": "Genehmiger", "aliases": ["Freigegeben durch"]},
         "deployer": {"type": "id", "label": "Deployer", "aliases": ["Deployment durch"]}},
        [rule("APPROVED", "Freigabe vorhanden", "equals", "approved", value=True),
         rule("ORDER", "Freigabe vor oder bei Deployment", "on_or_before", "approved_at", right="evidence.deployed_at"),
         rule("TEST", "Test vor oder bei Deployment", "on_or_before", "tested_at", right="evidence.deployed_at"),
         rule("SOD", "Genehmiger und Deployer unterschiedlich", "not_equals", "approver", right="evidence.deployer"),
         rule("AUTH", "Genehmiger in fiktiver Freigabeliste", "in", "approver", value=["MGR01", "MGR02"])],
        [("ECAST", "2026-09-01T12:00:00+02:00", "CH-001"), ("ECAST", "2026-09-01T13:00:00+02:00", "CH-002"), ("IGMAN", "2026-09-01T12:00:00+02:00", "CH-003")],
        ["User ID", "System", "Change ID", "Freigabe vorhanden", "Freigabe am", "Test abgeschlossen", "Produktivsetzung", "Freigegeben durch", "Deployment durch"],
        [["ECAST", "ERP-CH", "CH-001", "Ja", datetime(2026,9,1,9), datetime(2026,9,1,10), datetime(2026,9,1,12), "MGR01", "ECAST"],
         ["ECAST", "ERP-CH", "CH-002", "Ja", datetime(2026,9,1,14), datetime(2026,9,1,10), datetime(2026,9,1,13), "ECAST", "ECAST"],
         ["IGMAN", "ERP-CH", "CH-003", "Ja", datetime(2026,9,1,9), None, datetime(2026,9,1,12), "MGR02", "IGMAN"]],
        ["user_id", "system", "reference_id"])
    write_example("approvals", "Genehmigungsprozess: Vieraugenprinzip und Betragsgrenze",
        {"approved": {"type": "boolean", "label": "Genehmigt", "aliases": ["Genehmigt"]},
         "approver": {"type": "id", "label": "Genehmiger", "aliases": ["Genehmiger"]},
         "approved_at": dtfield("Genehmigungszeitpunkt", ["Freigabedatum"]),
         "executed_at": dtfield("Ausführungszeitpunkt", ["Ausgeführt am"]),
         "amount": {"type": "number", "label": "Betrag", "aliases": ["Betrag CHF"]}},
        [rule("APPROVED", "Genehmigt", "equals", "approved", value=True),
         rule("SOD", "Keine Selbstgenehmigung", "not_equals", "approver", right="sample.user_id"),
         rule("ORDER", "Genehmigung vor oder bei Ausführung", "on_or_before", "approved_at", right="evidence.executed_at"),
         rule("LIMIT", "Betrag höchstens fiktive CHF 100000", "lte", "amount", value=100000)],
        [("ECAST", "2026-09-01T12:00:00+02:00", "AP-01"), ("IGMAN", "2026-09-01T12:00:00+02:00", "AP-02"), ("VIRGINIA", "2026-09-01T12:00:00+02:00", "AP-03")],
        ["Antragsteller", "System", "Vorgang", "Genehmigt", "Genehmiger", "Freigabedatum", "Ausgeführt am", "Betrag CHF"],
        [["ECAST", "ERP-CH", "AP-01", "Ja", "MGR01", "01.09.2026 10:00", "01.09.2026 12:00", "10'000.00"],
         ["IGMAN", "ERP-CH", "AP-02", "Ja", "IGMAN", "01.09.2026 10:00", "01.09.2026 12:00", "120000"],
         ["VIRGINIA", "ERP-CH", "AP-03", "Ja", "MGR02", None, "01.09.2026 12:00", "5000"]],
        ["user_id", "system", "reference_id"])
    write_example("configuration", "Konfigurationskontrolle: MFA und Passwortmindestlänge",
        {"mfa_enabled": {"type": "boolean", "label": "MFA aktiviert", "aliases": ["MFA aktiviert"]},
         "password_length": {"type": "number", "label": "Passwortmindestlänge", "aliases": ["Passwort Mindestlänge"]}},
        [rule("MFA", "MFA aktiviert", "equals", "mfa_enabled", value=True),
         rule("LENGTH", "Fiktive Passwortmindestlänge 12", "gte", "password_length", value=12)],
        [("ECAST", event, ""), ("IGMAN", event, ""), ("VIRGINIA", event, "")],
        ["Login", "System", "MFA aktiviert", "Passwort Mindestlänge"],
        [["ECAST", "ERP-CH", "Ja", 14], ["IGMAN", "ERP-CH", "Nein", 8], ["VIRGINIA", "ERP-CH", "Unklar", 12]])


if __name__ == "__main__":
    main()
