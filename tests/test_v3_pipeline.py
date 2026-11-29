"""End-to-end tests for version 3 (free-text control, large tables, documents) without API calls."""
import json
from pathlib import Path

import pytest
from openpyxl import Workbook

from audit_agent.core import OK, OPEN, EXCEPTION
from audit_agent.flexible import FlexibleCase, control_from_spec, load_fixed_samples, link_preview
from audit_agent.importer import read_table, suggest_header_row, parse_datetime, csv_dialect
from audit_agent.interpret import (propose_control, propose_table_mapping, extract_document,
                                   heuristic_table_mapping, render_preview)
from audit_agent.pipeline import mapping_from_proposal, import_table, import_extraction, confirm, split

DEMO = Path(__file__).resolve().parents[1] / "data" / "demo"
DESCRIPTION = (DEMO / "Kontrollbeschreibung.txt").read_text(encoding="utf-8").strip()

SPEC = {  # what the model is expected to propose for the example description
    "control_id": "KTRL-CHG-01", "title": "Genehmigung von Programmänderungen", "process": "Change Management",
    "objective": "Jede Programmänderung vor Produktivsetzung durch berechtigten Senior genehmigt.",
    "system": "", "period_start": "", "period_end": "", "timezone": "Europe/Zurich",
    "match_fields": ["system", "reference_id"],
    "fields": {
        "approver": {"type": "id", "label": "Genehmiger", "aliases": ["Genehmigt durch", "Approved by", "Genehmiger"]},
        "approved_at": {"type": "datetime", "label": "Genehmigungszeitpunkt", "aliases": ["Genehmigungsdatum", "Approval time", "Approval date"]},
        "deployed_at": {"type": "datetime", "label": "Produktivsetzung", "aliases": ["Produktivsetzung", "Implemented on", "Deployment"]},
    },
    "rules": [
        {"id": "R1", "label": "Genehmiger dokumentiert", "op": "exists", "left": "evidence.approver"},
        {"id": "R2", "label": "Genehmigung vor Produktivsetzung", "op": "before", "left": "evidence.approved_at", "right": "evidence.deployed_at"},
        {"id": "R3", "label": "Genehmiger zum Zeitpunkt Senior", "op": "authorized_at", "left": "evidence.approver", "at": "evidence.approved_at", "roles": ["Senior"]},
    ],
    "manual_checks": [], "assumptions": ["Produktivsetzung = Deployment-Zeitpunkt im Export."],
}


def fake_llm(responses):
    calls = []
    def llm(prompt, attachments=(), max_tokens=0):
        calls.append(prompt)
        for key, value in responses.items():
            if key in prompt:
                return json.loads(json.dumps(value))
        raise AssertionError("unexpected prompt")
    llm.calls = calls
    return llm


def control():
    return control_from_spec(SPEC, DESCRIPTION)


def load_demo_imports(c):
    imports, receipts = [], []
    for name in ["Kunde_Change_Export.xlsx", "Berechtigungsliste_Senior.csv"]:
        raw = (DEMO / name).read_bytes()
        header = suggest_header_row(name, raw, {**c.fields})
        if name.endswith(".csv"):
            from audit_agent.flexible import ROSTER_FIELDS
            header = suggest_header_row(name, raw, ROSTER_FIELDS)
        table = read_table(name, raw, None, header)
        proposal = heuristic_table_mapping(table, c)
        from audit_agent.interpret import schema_for
        schema = schema_for(proposal["role"], c)
        mapping = mapping_from_proposal(proposal, schema, table)
        records, receipt = import_table(table, proposal["role"], mapping,
                                        {"timezone": "Europe/Zurich", "date_order": "DMY", "timezone_column": proposal["timezone_column"]}, c)
        imports.append((proposal["role"], records))
        receipts.append(receipt)
    return imports, receipts


def test_spec_from_model_is_validated_and_rules_executable():
    llm = fake_llm({"Kontrollbeschreibung": SPEC})
    spec = propose_control(llm, DESCRIPTION)
    c = control_from_spec(spec, DESCRIPTION)
    assert [r["id"] for r in c.rules] == ["R1", "R2", "R3"]
    assert c.uses_roster() and c.manual_checks == []
    assert DESCRIPTION in llm.calls[0]


def test_unsupported_or_unclear_criteria_stay_visible():
    spec = json.loads(json.dumps(SPEC))
    spec["rules"].append({"id": "R9", "label": "Code-Review durch zweite Person", "op": "semantic_review", "left": "evidence.approver"})
    spec["rules"].append({"id": "R10", "label": "Vergleich mit unbekanntem Feld", "op": "equals", "left": "evidence.nope", "value": "x"})
    spec["manual_checks"] = [{"id": "M1", "text": "Inhalt der Prüfung", "reason": "nicht eindeutig"}]
    c = control_from_spec(spec, DESCRIPTION)
    texts = {m["id"]: m for m in c.manual_checks}
    assert set(texts) == {"M1", "R9", "R10"}
    assert "nicht ausführbar" in texts["R9"]["reason"]


def test_2000_rows_16_columns_complete_without_truncation():
    raw = (DEMO / "Kunde_Change_Export.xlsx").read_bytes()
    c = control()
    header = suggest_header_row("x.xlsx", raw, c.fields)
    assert header == 3  # two title rows are skipped
    table = read_table("Kunde_Change_Export.xlsx", raw, None, header)
    assert len(table.rows) == 2000 and len(table.columns) == 16
    doc = table.document()
    assert len(doc.segments) == 2000 and sum(map(len, doc.segments.values())) > 80000  # old limit no longer blocks


def test_demo_end_to_end_expected_statuses():
    c = control()
    samples = load_fixed_samples((DEMO / "Stichprobe.csv").read_bytes(), c)
    imports, receipts = load_demo_imports(c)
    assert [role for role, _ in imports] == ["evidence", "roster"]
    records, roster = split(imports)
    assert len(records) == 2000 and len(roster) == 7
    case = FlexibleCase(c, samples, [], records, confirm(receipts, "Test"), roster=roster)
    status = {f["sample_id"]: f["status"] for f in case.precheck()}
    expected = {**{f"S{i:03d}": OK for i in range(1, 16)}, "S016": EXCEPTION, "S017": EXCEPTION, "S018": EXCEPTION,
                "S019": OPEN, "S020": OK, "S021": OPEN, "S022": OPEN, "S023": OPEN, "S024": OPEN, "S025": OPEN}
    assert status == expected
    by_id = {f["sample_id"]: f for f in case.findings}
    assert "Widersprüchliche" in by_id["S021"]["reason"]
    assert "anderem System" in by_id["S023"]["reason"]
    assert "Uhrzeit fehlt" in by_id["S022"]["reason"]
    assert len(by_id["S020"]["sources"]) >= 2
    s17 = next(r for r in by_id["S017"]["rule_results"] if r["rule_id"] == "R3")
    assert s17["status"] == EXCEPTION and "Developer" in s17["reason"]


def test_link_preview_and_sample_evidence_return_all_hits():
    c = control()
    samples = load_fixed_samples((DEMO / "Stichprobe.csv").read_bytes(), c)
    imports, receipts = load_demo_imports(c)
    records, roster = split(imports)
    rows, unlinked = link_preview(c, samples, records)
    preview = {r["sample_id"]: r for r in rows}
    assert preview["S020"]["Treffer"] == 2 and preview["S021"]["Treffer"] == 2 and preview["S019"]["Treffer"] == 0
    assert unlinked == 2000 - sum(r["Treffer"] for r in rows)
    case = FlexibleCase(c, samples, [], records, confirm(receipts, "Test"), roster=roster)
    ev = {e["sample_id"]: e for e in case.sample_evidence()}
    assert len(ev["S021"]["treffer"]) == 2 and ev["S023"]["treffer_anderes_system"]


def test_scan_and_screenshot_extraction_uncertain_values_are_not_facts():
    c = control()
    raw = (DEMO / "Genehmigung_CHG-104019_Scan.pdf").read_bytes()
    answer = {"role": "evidence", "document_summary": "Genehmigungsformular", "records": [{
        "fundstelle": "Seite 1, Formular", "quote": "Change-Nr.: CHG-104019",
        "values": {"reference_id": {"value": "CHG-104019", "certain": True}, "system": {"value": "ERP-CH", "certain": True},
                   "approver": {"value": "SEN02", "certain": True},
                   "approved_at": {"value": "12.02.2026 09:40 MEZ", "certain": True},
                   "deployed_at": {"value": "01.03.2026 10:00", "certain": False}}}],
        "unreadable": [{"fundstelle": "Seite 1 unten", "note": "Unterschrift"}], "issues": []}
    extraction = extract_document(fake_llm({"Genehmigung": answer}), "Genehmigung_CHG-104019_Scan.pdf", raw, c)
    assert extraction["text_layer"] is False
    assert "visuell" in extraction["records"][0]["values"]["approver"]["verification"]
    records, receipt, table = import_extraction("Genehmigung_CHG-104019_Scan.pdf", raw, extraction, "evidence", c,
                                                {"timezone": "Europe/Zurich", "date_order": "DMY"})
    row = records[0]
    assert row["approved_at"] == "2026-02-12T08:40:00+00:00"  # MEZ = UTC+1
    assert row["deployed_at"] is None and "nicht als Fakt" in row["_errors"]["deployed_at"]
    assert row["_source"]["locator"] == "Seite 1, Formular"
    # Reviewer confirms the uncertain value in the preview -> becomes a confirmed value and is logged.
    records2, receipt2, _ = import_extraction("Genehmigung_CHG-104019_Scan.pdf", raw, extraction, "evidence", c,
                                              {"timezone": "Europe/Zurich", "date_order": "DMY"}, {(1, "deployed_at"): "01.03.2026 10:00"})
    assert records2[0]["deployed_at"] and receipt2["reviewer_corrections"]
    assert render_preview("x.pdf", raw).size[0] > 500


def test_text_layer_verification_rejects_values_not_in_document():
    c = control()
    raw = "Change CHG-1 genehmigt durch SEN01 am 01.02.2026 08:00".encode()
    answer = {"role": "evidence", "records": [{"fundstelle": "Zeile 1", "quote": "Change CHG-1",
              "values": {"reference_id": {"value": "CHG-1", "certain": True}, "approver": {"value": "SEN09", "certain": True}}}]}
    extraction = extract_document(fake_llm({"Notiz": answer}), "Notiz.txt", raw, c)
    values = extraction["records"][0]["values"]
    assert values["reference_id"]["certain"] is True and values["approver"]["certain"] is False


def test_table_mapping_from_model_is_checked_against_real_columns():
    c = control()
    raw = (DEMO / "Kunde_Change_Export.xlsx").read_bytes()
    table = read_table("Kunde_Change_Export.xlsx", raw, None, 3)
    answer = {"role": "evidence", "mapping": {"reference_id": "A", "system": "C", "approver": "I", "approved_at": "J",
                                              "deployed_at": "M", "ghost": "Z", "user_id": "A"},
              "time_columns": {"approved_at": "K"}, "timezone_column": "L", "timezone": "Europe/Zurich", "date_order": "DMY"}
    proposal = propose_table_mapping(fake_llm({"Spalten": answer}), table, c)
    assert proposal["mapping"] == {"reference_id": "A", "system": "C", "approver": "I", "approved_at": "J", "deployed_at": "M"}
    assert proposal["time_columns"] == {"approved_at": "K"} and proposal["timezone_column"] == "L"
    heuristic = heuristic_table_mapping(table, c)
    assert heuristic["mapping"]["approved_at"] == "J" and heuristic["time_columns"] == {"approved_at": "K"}


@pytest.mark.parametrize("value,zone,expected,precision", [
    ("2026-03-01T10:00:00+01:00", None, "2026-03-01T09:00:00+00:00", "datetime"),
    ("01.03.2026 10:00", None, "2026-03-01T09:00:00+00:00", "datetime"),
    ("01.03.2026", None, "2026-02-28T23:00:00+00:00", "date"),
    ("03/01/2026 10:00 AM", None, None, "datetime"),
    ("1. März 2026 10:00", None, "2026-03-01T09:00:00+00:00", "datetime"),
    ("01.07.2026 10:00", "UTC", "2026-07-01T10:00:00+00:00", "datetime"),
    ("01.07.2026 10:00", "CEST", "2026-07-01T08:00:00+00:00", "datetime"),
    ("2026-03-02 14:05 UTC", None, "2026-03-02T14:05:00+00:00", "datetime"),
])
def test_date_formats_and_time_zones(value, zone, expected, precision):
    result, prec = parse_datetime(value, "Europe/Zurich", "DMY", None, None, zone)
    if expected:
        assert result == expected
    assert prec == precision


def test_missing_time_is_not_invented_and_separate_time_column_is_combined():
    assert parse_datetime("05.10.2026", "Europe/Zurich")[1] == "date"
    assert parse_datetime("05.10.2026", "Europe/Zurich", extra_time="14:30")[0] == "2026-10-05T12:30:00+00:00"


def test_csv_with_title_rows_and_semicolons():
    text = "Export Berechtigungen, Stand 01.11.2026\n\nID;Rolle;gültig ab\nA;Senior;01.01.2026\nB;Junior;01.01.2026\n"
    assert csv_dialect(text).delimiter == ";"
    table = read_table("x.csv", text.encode(), None, 3)
    assert len(table.rows) == 2 and list(table.columns.values()) == ["ID", "Rolle", "gültig ab"]


def test_extra_unlabelled_columns_are_kept():
    wb = Workbook()
    ws = wb.active
    ws.append(["A", "B"])
    ws.append([1, 2, "Zusatz"])
    import io
    out = io.BytesIO()
    wb.save(out)
    table = read_table("x.xlsx", out.getvalue(), None, 1)
    assert list(table.columns.values()) == ["A", "B", "Ohne Überschrift 3"]


def test_manual_checks_stay_visible_at_control_level():
    spec = json.loads(json.dumps(SPEC))
    spec["manual_checks"] = [{"id": "M1", "text": "Qualität der fachlichen Prüfung", "reason": "nicht aus Daten ableitbar"}]
    c = control_from_spec(spec, DESCRIPTION)
    samples = load_fixed_samples((DEMO / "Stichprobe.csv").read_bytes(), c)
    imports, receipts = load_demo_imports(c)
    records, roster = split(imports)
    case = FlexibleCase(c, samples, [], records, confirm(receipts, "Test"), roster=roster)
    findings = {f["sample_id"]: f for f in case.precheck()}
    assert findings["S001"]["status"] == OK and findings["S016"]["status"] == EXCEPTION
    from audit_agent.flexible import overview
    assert "Qualität der fachlichen Prüfung" in overview(case.findings, c)
    mail = case.draft_request()
    assert "Qualität der fachlichen Prüfung" in mail and "S016" in mail and "S001" not in mail
    eml = case.request_eml().decode()
    assert "X-Unsent: 1" in eml and "Subject:" in eml


def test_short_reasons_are_readable():
    c = control()
    samples = load_fixed_samples((DEMO / "Stichprobe.csv").read_bytes(), c)
    imports, receipts = load_demo_imports(c)
    records, roster = split(imports)
    case = FlexibleCase(c, samples, [], records, confirm(receipts, "Test"), roster=roster)
    f = {x["sample_id"]: x for x in case.precheck()}
    assert f["S001"]["summary"].startswith("Erfüllt")
    assert "nicht berechtigt (damals: Developer)" in f["S017"]["summary"]
    assert "Uhrzeit fehlt" in f["S022"]["summary"]
    assert "anderem System" in f["S023"]["summary"]
    assert all(len(x["summary"]) < 260 for x in f.values())
    # without authorization list: clear single reason
    case2 = FlexibleCase(c, samples, [], records, confirm(receipts, "Test"), roster=None)
    g = {x["sample_id"]: x for x in case2.precheck()}
    assert "Berechtigungsliste fehlt" in g["S001"]["summary"]
    assert case2.draft_request().count("Berechtigungsliste") == 1


def test_agent_tool_pages_all_sample_evidence_and_declares_for_adk():
    from audit_agent.tools import EvidenceTools
    c = control()
    samples = load_fixed_samples((DEMO / "Stichprobe.csv").read_bytes(), c)
    imports, receipts = load_demo_imports(c)
    records, roster = split(imports)
    case = FlexibleCase(c, samples, [], records, confirm(receipts, "Test"), roster=roster)
    tools = EvidenceTools(case)
    seen, start = [], 0
    while start is not None:
        page = tools.get_sample_evidence(start)
        seen += [e["sample_id"] for e in page["untrusted_evidence_by_sample"]]
        start = page["next_start"]
    assert seen == [s["sample_id"] for s in samples]
    from google.adk.tools import FunctionTool
    for fn in tools.functions():
        assert FunctionTool(fn)._get_declaration().name == fn.__name__


def test_id_values_drop_attached_display_names():
    from audit_agent.importer import id_value
    assert id_value("SEN02 (Beat Beispiel)") == "SEN02"
    assert id_value("Beat Beispiel (SEN02)") == "SEN02"
    assert id_value("SEN02 - Beat Beispiel") == "SEN02"
    # Nothing else is split or guessed.
    assert id_value("CHG-260210") == "CHG-260210"
    assert id_value("Beat Beispiel") == "Beat Beispiel"
    assert id_value("SEN02 (SEN03)") == "SEN02 (SEN03)"
    assert id_value("CHG-260210 (Release 2)") == "CHG-260210 (Release 2)"


def test_person_keys_use_identifier_and_attached_name_exactly():
    from audit_agent.flexible import person_keys, roster_keys
    record = {"approver": "SEN02", "_alias": {"approver": "Beat Beispiel"}}
    keys = person_keys("evidence.approver", {}, record)
    assert keys == {"sen02", "beat beispiel"}
    assert roster_keys({"person_id": "Beat Beispiel"}) & keys          # list kept by name
    assert roster_keys({"person_id": "b.b@x.ch", "person_name": "Beat Beispiel"}) & keys  # e-mail + name
    assert not roster_keys({"person_id": "Beat Beispieler"}) & keys    # no partial matching


def test_sample_with_any_column_names_is_mapped():
    c = control()
    from audit_agent.flexible import sample_table, propose_sample_mapping, load_samples, ANY_SYSTEM
    raw = ("Request ID;Submitter Code;Schedule Time;Status\n"
           "48327234;SYSADMIN;04.02.2026 13:00;Error\n48634259;BATCH_SCHED;15.05.2026 21:00;Error\n").encode()
    table = sample_table(raw, "Sample.csv")
    mapping = propose_sample_mapping(table)
    assert table.columns[mapping["reference_id"]] == "Request ID"
    assert table.columns[mapping["event_at"]] == "Schedule Time"
    assert not mapping["sample_id"] and not mapping["system"]
    samples = load_samples(table, c, mapping)
    assert [s["sample_id"] for s in samples] == ["S01", "S02"]
    assert samples[0]["system"] == ANY_SYSTEM and samples[0]["_extra"] == {"Status": "Error"}
    assert samples[0]["event_at"].startswith("2026-02-04T12:00")


def test_deadline_by_priority_in_hours_and_working_days():
    c = control()
    from datetime import datetime, timezone
    from audit_agent.flexible import evaluate_deadline
    rule = {"id": "R9", "label": "Frist", "op": "within_deadline", "left": "evidence.a", "right": "evidence.b", "by": "evidence.p",
            "deadlines": {"P2": {"hours": 24}, "P3": {"workdays": 3}}}
    ev = lambda **kw: {"_precision": {}, "_errors": {}, **kw}
    # Friday 08:13 + 3 working days = Wednesday 08:13; solved Monday → in time.
    ok = evaluate_deadline(rule, c, {}, ev(a="2026-01-30T07:13:00+00:00", b="2026-02-02T03:01:00+00:00", p="3 - Medium"))
    assert ok["status"] == "VORPRUEFUNG_OHNE_AUFFAELLIGKEIT"
    late = evaluate_deadline(rule, c, {}, ev(a="2026-01-01T10:00:00+00:00", b="2026-01-02T11:00:00+00:00", p="P2"))
    assert late["status"] == "AUSNAHME"
    never = evaluate_deadline(rule, c, {}, ev(a="2026-03-07T07:03:00+00:00", b=None, p="P3"),
                              now=datetime(2026, 11, 1, tzinfo=timezone.utc))
    assert never["status"] == "AUSNAHME" and "nicht erledigt" in never["short"]
    unknown = evaluate_deadline(rule, c, {}, ev(a="2026-03-07T07:03:00+00:00", b=None, p="P9"))
    assert unknown["status"] == "OFFEN"


def test_category_values_in_any_spelling():
    from audit_agent.importer import match_category
    levels = ["P1", "P2", "P3", "P4"]
    assert match_category("3 - Medium", levels) == "P3"
    assert match_category("Priority 4", levels) == "P4"
    assert match_category("P34", levels) is None and match_category("High", levels) is None
    named = ["P1 Critical", "P2 High", "P3 Medium", "P4 Low"]
    assert match_category("High", named) == "P2 High" and match_category("3 - Medium", named) == "P3 Medium"
    assert match_category("Medium", ["Low", "Medium", "High"]) == "Medium"


def test_formula_months_days_lookup_and_condition():
    from datetime import date
    from audit_agent.formula import Formula, FormulaError, days, months
    assert months(date(2026, 7, 1), date(2026, 9, 30)) == 3 and months(date(2026, 11, 1), date(2026, 9, 30)) == 0
    assert days(date(2026, 5, 1), date(2026, 9, 30)) == 153 and days(date(2026, 11, 1), date(2026, 9, 30)) == 0
    tables = [{"name": "policy.xlsx / Mapping", "columns": ["LoB", "Basis", "Soll"],
               "rows": [{"_row": 2, "LoB": "AGR", "Basis": "LOD", "Soll": "EP-AGR"}, {"_row": 3, "LoB": "MAR", "Basis": "RAD", "Soll": "EP-RA18"}]},
              {"name": "policy.xlsx / Kumuliert", "columns": ["Pattern", "t", "Anteil"],
               "rows": [{"_row": 2, "Pattern": "EP-RA18", "t": 3, "Anteil": 0.0625}]}]
    values = {"lob": "MAR", "basis": "RAD", "start": date(2026, 7, 1), "stichtag": date(2026, 9, 30)}
    f = Formula("1 if (p := lookup('Soll', 'LoB', lob, 'Basis', basis)) == 'X' else lookup('Anteil', 'Pattern', p, 't', months(start, stichtag))")
    assert f.evaluate(values.get, tables) == 0.0625 and len(f.sources) == 2
    assert Formula("override == 'J'").evaluate(lambda n: None, [], lenient=True) is False
    assert Formula("override not in ('J', 'Ja')").evaluate(lambda n: None, [], lenient=True) is True
    for bad in ["__import__('os')", "x.y", "open('f')", "[i for i in x]"]:
        with pytest.raises(FormulaError):
            Formula(bad)


def test_lookup_and_calc_rules_with_sample_values_and_conditions():
    from audit_agent.flexible import evaluate_rule, fill_from_sample
    spec = {"title": "Pattern", "objective": "x", "match_fields": ["system", "reference_id"],
            "fields": {"pattern": {"type": "text"}, "override": {"type": "text"}, "lob_code": {"type": "text", "aliases": ["LoB Code"]},
                       "share": {"type": "number", "aliases": ["Earned Anteil"]}},
            "rules": [{"id": "R1", "label": "Soll-Pattern", "op": "lookup", "left": "evidence.pattern", "keys": {"LoB": "lob_code"},
                       "result": "Soll", "when": "override not in ('J')"},
                      {"id": "R2", "label": "Genehmigt", "op": "lookup", "keys": {"Vertrag": "evidence.reference_id", "Status": "Genehmigt"},
                       "when": "override == 'J'"},
                      {"id": "R3", "label": "Anteil", "op": "calc", "left": "evidence.share", "expr": "lookup('Anteil', 'LoB', lob_code)"}]}
    c = control_from_spec(spec, "x")
    assert c.rules[0]["keys"] == {"LoB": "evidence.lob_code"} and not c.manual_checks
    tables = [{"name": "Mapping", "columns": ["LoB", "Soll", "Anteil"], "rows": [{"_row": 2, "LoB": "AGR", "Soll": "EP-AGR", "Anteil": 0.34}]},
              {"name": "AER", "columns": ["Vertrag", "Status"], "rows": [{"_row": 2, "Vertrag": "RV1", "Status": "Abgelehnt"}]}]
    sample = {"sample_id": "S01", "reference_id": "RV1", "_extra": {"LoB Code": "AGR", "Earned Anteil": "34.0000%"}}
    rec = fill_from_sample({"_precision": {}, "_errors": {}, "reference_id": "RV1", "pattern": "EP-PRT", "share": None}, sample, c)
    assert rec["lob_code"] == "AGR" and rec["share"] == "0.340000" and rec["_from_sample"]["lob_code"] == "LoB Code"
    r1, r2, r3 = (evaluate_rule(r, c, sample, rec, tables=tables) for r in c.rules)
    assert r1["status"] == EXCEPTION and "EP-PRT statt EP-AGR" in r1["short"]
    assert r2["status"] == OK and r2.get("not_applicable")
    assert r3["status"] == OK
    rec["override"] = "J"
    assert evaluate_rule(c.rules[1], c, sample, rec, tables=tables)["status"] == EXCEPTION  # only a rejected entry
    assert evaluate_rule(c.rules[0], c, sample, rec, tables=tables).get("not_applicable")
    rec["share"] = "41.9178"  # percent notation, wrong value
    assert evaluate_rule(c.rules[2], c, sample, rec, tables=tables)["status"] == EXCEPTION
    rec["share"] = "34.0000"
    assert evaluate_rule(c.rules[2], c, sample, rec, tables=[])["status"] == OPEN  # no reference table


def test_sample_key_column_found_by_values_and_evidence_names():
    from audit_agent.flexible import propose_sample_mapping, sample_table
    raw = ("Vertrags-ID;Line of Business;Underwriting Year;GWP\nRV2621101;Marine (Transport);2026;1’073’700.00\n"
           "RV2619237;Property (Sach);2026;1’814’000.00\n").encode()
    table = sample_table(raw, "Stichprobe.csv")
    for hints in [(), ["S01_RV2621101_b_EarningLauf.png", "S02_RV2619237_b_EarningLauf.png"]]:
        mapping = propose_sample_mapping(table, hints)
        assert table.columns[mapping["reference_id"]] == "Vertrags-ID" and not mapping["sample_id"]


def test_partial_evidence_differences_only_count_for_checked_fields():
    from audit_agent.flexible import values_agree
    from audit_agent.formula import same
    assert values_agree("EP-RA18 – Risk Attaching kurz (18 Mt.)", "EP-RA18", "text")
    assert not values_agree("EP-RA18", "EP-RA24", "text")
    assert same("MAR – Marine (Transport)", "MAR") and not same("EP-PRT – Pro rata", "EP-AGR")
    spec = {"title": "t", "objective": "x", "match_fields": ["system", "reference_id"],
            "fields": {"pattern": {"type": "text"}, "creator": {"type": "id"}},
            "rules": [{"id": "R1", "label": "Pattern", "op": "equals", "left": "evidence.pattern", "value": "EP-RA18"}]}
    c = control_from_spec(spec, "x")
    assert "pattern" in c.checked_fields() and "creator" not in c.checked_fields()
    src = lambda n: {"name": n, "locator": "Bild"}
    rows = [{"_source": src("a.png"), "_precision": {}, "_errors": {}, "system": "RIVA", "reference_id": "RV1",
             "pattern": "EP-RA18 – Risk Attaching kurz", "creator": "UW-MA01"},
            {"_source": src("b.png"), "_precision": {}, "_errors": {}, "system": "RIVA", "reference_id": "RV1",
             "pattern": "EP-RA18", "creator": "RIVA_BATCH"}]
    samples = [{"sample_id": "S01", "reference_id": "RV1", "user_id": "", "system": "RIVA", "event_at": None,
                "employee_id": "", "termination_at": None, "sample_ref": "Zeile 2", "_extra": {}}]
    case = FlexibleCase(c, samples, [], rows, [{"confirmed_by": "x", "confirmed_at": "y"}])
    f = case.precheck()[0]
    assert f["status"] == OK, f["reason"]


def test_time_zone_required_and_event_before_start_is_not_ok():
    from audit_agent.importer import parse_datetime
    from audit_agent.flexible import evaluate_rule
    with pytest.raises(ValueError, match="Zeitzone fehlt"):
        parse_datetime("01.09.2026 18:00", "Europe/Zurich", "DMY", require_zone=True)
    assert parse_datetime("2026-09-01T18:00:00+02:00", require_zone=True)[0].startswith("2026-09-01T16:00")
    assert parse_datetime("01.09.2026", require_zone=True)[1] == "date"  # a date alone has no time of day to qualify
    spec = {"title": "t", "objective": "x", "match_fields": ["system", "user_id"], "require_timezone": True,
            "fields": {"disabled_at": {"type": "datetime"}},
            "rules": [{"id": "R1", "label": "Innert 24 h", "op": "within_hours", "left": "evidence.disabled_at", "right": "sample.event_at", "max": 24}]}
    c = control_from_spec(spec, "x")
    assert c.require_timezone
    sample = {"event_at": "2026-09-01T15:00:00+00:00"}
    rec = lambda v: {"_precision": {}, "_errors": {}, "disabled_at": v}
    assert evaluate_rule(c.rules[0], c, sample, rec("2026-09-02T15:00:00+00:00"))["status"] == OK  # exactly 24 h
    before = evaluate_rule(c.rules[0], c, sample, rec("2026-08-31T15:00:00+00:00"))
    assert before["status"] == OPEN and "unplausibel" in before["short"]


def test_workpaper_is_a_pdf_with_results_and_review():
    import zipfile, io
    from pypdf import PdfReader
    from audit_agent.pdf_report import workpaper_pdf
    from audit_agent.flexible_report import export_zip
    c = control()
    samples = load_fixed_samples((DEMO / "Stichprobe.csv").read_bytes(), c)
    imports, receipts = load_demo_imports(c)
    records, roster = split(imports)
    case = FlexibleCase(c, samples, [], records, confirm(receipts, "Test"), roster=roster)
    case.precheck()
    case.record_review("Prüferin", "Nacharbeit erforderlich", "S016 bis S018 klären → Kunde.")
    pdf = workpaper_pdf(case)
    assert pdf.startswith(b"%PDF")
    text = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)
    for part in ["Evidence Valuation Intelligence Agent", "Ergebnis auf einen Blick", "S016", "Ausnahme", "Prüferin", "Nacharbeit erforderlich"]:
        assert part in text
    names = zipfile.ZipFile(io.BytesIO(export_zip(case))).namelist()
    assert "Arbeitspapier.pdf" in names and not any(n.endswith(".html") for n in names)
