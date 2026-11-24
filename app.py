"""ITGC Evidence Agent 2.0: reviewed imports and configurable data rules."""
from __future__ import annotations
import asyncio
import hashlib
import json
import os
from collections import Counter
from dataclasses import asdict
from pathlib import Path
import streamlit as st
from dotenv import load_dotenv
from audit_agent.core import ingest, stamp, OK, OPEN, EXCEPTION, OUTSIDE
from audit_agent.agent import run_adk, run_offline
from audit_agent.connection import describe_api_error, probe_connection
from audit_agent.flexible import FlexibleCase, FlexibleControl, load_fixed_samples
from audit_agent.flexible_report import export_zip
from audit_agent.importer import read_table, sheet_names, suggest_columns, suggest_header_row, normalize_table, text_value, name_key

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
EXAMPLES = {"Austritte": "leavers", "Eintritte": "joiners", "System Changes": "changes", "Genehmigungsprozess": "approvals", "Konfiguration": "configuration"}
st.set_page_config(page_title="ITGC Evidence Agent 2.0", page_icon="🔎", layout="wide")
st.title("ITGC Evidence Agent 2.0")
st.caption("DIP · Gruppe 2 · Lehrprototyp mit synthetischen Daten · 24.11.2026")
st.info("Kundenexporte zuordnen, Normalisierung bestätigen und konfigurierte Datenregeln prüfen. Die abschliessende Beurteilung liegt beim Audit-Team.")
with st.sidebar:
    st.header("Prüflauf")
    source = st.radio("Datenquelle", ["Synthetische Beispiele", "Eigene synthetische Testdaten"], key="source")
    example_name = st.selectbox("Regelvorlage", list(EXAMPLES), key="example")
    mode = st.radio("Ausführung", ["Regelbasierte Vorprüfung", "KI-Agent mit Google ADK"], key="mode")
    model = st.text_input("Gemini-Modell-ID", os.getenv("GEMINI_MODEL", "gemini-flash-latest"), key="model")
    server_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if server_key:
        api_key = server_key
        st.caption("Gemini-Zugang auf dem App-Server hinterlegt.")
    else:
        api_key = st.text_input("Gemini-API-Schlüssel", type="password", key="api_key")
    consent = st.checkbox("Nur synthetische Daten; Übertragung an Gemini ist erlaubt.", key="consent") if mode.startswith("KI") else False
    if mode.startswith("KI") and st.button("KI-Verbindung testen", key="probe_connection", disabled=not (api_key.strip() and model.strip())):
        with st.spinner("Einfachen Textaufruf testen …"):
            probe = probe_connection(model, api_key)
        (st.success if probe["ok"] else st.error)(probe["message"])
    st.caption("Verbindungstest und Agentenlauf verbrauchen API-Kontingent. Je nach Tarif können Kosten entstehen. Schlüssel werden nicht in Ergebnisdateien exportiert.")
folder = ROOT / "data" / "v2" / EXAMPLES[example_name]
try:
    control_raw = (folder / "control.json").read_bytes()
    if source.startswith("Eigene"):
        replacement = st.file_uploader("Eigene control.json (optional; sonst Regelvorlage)", type=["json"], key="control")
        if replacement:
            control_raw = replacement.getvalue()
    control = FlexibleControl.load(control_raw)
    if json.loads(control_raw).get("schema_version") != 2:
        st.warning("Alte Kontroll-JSON wurde in explizite v2-Regeln übersetzt. Die gezeigten Regeln prüfen; der historische Ablauf ist über legacy_app.py verfügbar.")
    with st.expander("1 · Kontrolle und ausführbare Regeln", expanded=False):
        st.write(control.title)
        st.dataframe([{**r, "value": json.dumps(r["value"], ensure_ascii=False) if "value" in r else ""} for r in control.rules], hide_index=True, width="stretch")
        st.json(asdict(control))
        st.download_button("Regelvorlage herunterladen", json.dumps(asdict(control), ensure_ascii=False, indent=2), file_name="control.json", mime="application/json")
        st.caption("Eine andere Beschreibung erfindet keine neue Prüfregel. Unbekannte Operatoren und Felder werden abgelehnt.")
    if source.startswith("Synthetische"):
        sample_raw = (folder / "samples.csv").read_bytes()
        customer_files = [("Kundenexport.xlsx", (folder / "Kundenexport.xlsx").read_bytes())]
        context_files = []
    else:
        st.subheader("2 · Feste interne Stichprobe und Kundenexporte")
        st.caption("Interner Standard: sample_id, user_id, system, event_at, reference_id. event_at enthält Datum, Uhrzeit und UTC-Offset.")
        sample_upload = st.file_uploader("samples.csv aus dem internen Sampling-System", type=["csv"], key="samples")
        customer_uploads = st.file_uploader("Kundenexporte (Excel oder CSV)", type=["xlsx", "csv"], accept_multiple_files=True, key="customers")
        context_uploads = st.file_uploader("Zusätzliche Kontextnachweise (optional)", type=["pdf", "txt", "md"], accept_multiple_files=True, key="contexts")
        if not sample_upload or not customer_uploads:
            st.warning("Bitte Stichprobe und mindestens einen Kundenexport hochladen.")
            st.stop()
        sample_raw = sample_upload.getvalue()
        customer_files = [(f.name, f.getvalue()) for f in customer_uploads]
        context_files = [(f.name, f.getvalue()) for f in context_uploads]
    if len(customer_files) + len(context_files) > 20:
        raise ValueError("Maximal 20 Kunden- und Kontextdateien pro Lauf.")
    samples = load_fixed_samples(sample_raw, control)
    with st.expander("2 · Interne Stichprobe (UTC-Vorschau, nur lesbar)", expanded=False):
        st.dataframe([{k: s[k] for k in ["sample_id", "user_id", "system", "event_at", "reference_id"]} for s in samples], hide_index=True, width="stretch")
        if any(s["_legacy"] for s in samples):
            st.warning("Altes Drei-Spalten-Sample erkannt. Für Vorgangskontrollen den neuen festen Fünf-Spalten-Standard verwenden.")
        st.download_button("Beispiel-Sample herunterladen", sample_raw, file_name="samples.csv", mime="text/csv")
        if source.startswith("Synthetische"):
            st.download_button("Beispiel-Kundenexport herunterladen", customer_files[0][1], file_name="Kundenexport.xlsx")
except (ValueError, TypeError, KeyError, OSError) as exc:
    st.error("Eingaben oder Projektdateien prüfen: " + str(exc))
    st.stop()
st.subheader("3 · Spaltenvorschläge und Normalisierung bestätigen")
st.caption("Vorschläge aus Spaltennamen und Datentypen sind noch keine bestätigte Zuordnung. Farben werden nicht als Status interpretiert.")
reviewer = st.text_input("Name für die Importbestätigung", key="import_reviewer")
st.caption("Zuordnungsschlüssel: " + ", ".join(control.match_fields) + (" · Gross-/Kleinschreibung beachten." if control.id_case_sensitive else " · Rand-Leerzeichen entfernt; Gross-/Kleinschreibung beim ID-Abgleich ignoriert."))
st.caption("Kein unscharfer ID-Abgleich. Fehlende oder mehrdeutige Treffer bleiben offen. Mehrere Vorgänge desselben Users benötigen eine reference_id.")
all_documents, all_records, receipts, input_errors = [], [], [], []
ready = True
for file_index, (filename, raw) in enumerate(customer_files):
    file_id = hashlib.sha256(raw + filename.encode()).hexdigest()[:14]
    base = f"imp_{file_index}_{file_id}"
    with st.expander(f"{filename} · Zuordnung und Vorschau", expanded=True):
        try:
            sheet = st.selectbox("Excel-Blatt", sheet_names(raw), key=base+"_sheet") if filename.lower().endswith(".xlsx") else "CSV"
            suggested_header = suggest_header_row(filename, raw, control.fields, sheet)
            header = st.number_input("Überschriftenzeile", min_value=1, max_value=50, value=suggested_header, step=1, key=base+"_header_"+sheet)
            encoding = st.selectbox("CSV-Zeichencodierung", ["utf-8-sig", "cp1252"], key=base+"_encoding") if filename.lower().endswith(".csv") else "utf-8-sig"
            table = read_table(filename, raw, sheet, int(header), encoding)
            st.dataframe(table.preview(), hide_index=True, width="stretch")
            suggestion = suggest_columns(table, control.fields)
            st.dataframe([{"Zielfeld": field, "Vorschlag": " · ".join(f"{s['column']}: {s['header']} ({s['score']})" for s in ranked if s["score"] >= 50) or "Manuell auswählen",
                           "Begründung": ranked[0]["reason"] if ranked else ""} for field, ranked in suggestion.items()], hide_index=True, width="stretch")
            zone = st.selectbox("Zeitzone für Kundenwerte ohne UTC-Offset", list(dict.fromkeys([control.timezone, "Europe/Zurich", "UTC", "Europe/Berlin", "America/New_York"])), key=base+"_zone")
            date_order = st.selectbox("Reihenfolge bei Datumswerten mit Schrägstrich", ["DMY", "MDY"], format_func=lambda x: "Tag / Monat / Jahr" if x == "DMY" else "Monat / Tag / Jahr", key=base+"_order")
            decimal = st.selectbox("Dezimaltrennzeichen für Zahlen", [".", ","], key=base+"_decimal")
            options = {"timezone": zone, "date_order": date_order, "decimal_separator": decimal, "value_maps": {}}
            mapping = {}
            for field, spec in control.fields.items():
                choices = [""] + (["__system__"] if field == "system" else []) + list(table.columns)
                best = suggestion[field][0] if suggestion[field] else None
                default = best["column"] if best and best["score"] >= 65 else "__system__" if field == "system" else ""
                def label(v):
                    return "Nicht zugeordnet" if not v else f"Konstantes Kontrollsystem: {control.system}" if v == "__system__" else f"{v} · {table.columns[v]}"
                selected = st.selectbox(f"{spec.get('label', field)} → {field}", choices, index=choices.index(default), format_func=label, key=base+"_map_"+sheet+str(header)+"_"+field)
                selection = {"constant": control.system} if selected == "__system__" else {"column": selected} if selected else {}
                if selected and spec["type"] == "datetime" and selected != "__system__":
                    time_aliases = {name_key(x) for x in spec.get("time_aliases", [])}
                    proposed_time = next((col for col, title in table.columns.items() if name_key(title) in time_aliases and col != selected), "")
                    time_choices = [""] + list(table.columns)
                    selection["time_column"] = st.selectbox(f"Separate Uhrzeit für {field} (optional)", time_choices, index=time_choices.index(proposed_time),
                        format_func=lambda v: "Keine zusätzliche Zeitspalte" if not v else f"{v} · {table.columns[v]}", key=base+"_time_"+field+sheet+str(header))
                mapping[field] = selection
                if selected and selected != "__system__" and spec["type"] in {"enum", "boolean"}:
                    values = sorted({text_value(r.get(selected)) for r in table.rows if text_value(r.get(selected))})
                    if len(values) > 30:
                        raise ValueError(f"Mehr als 30 unterschiedliche Statuswerte in {field}. Feldzuordnung prüfen.")
                    allowed = ["true", "false"] if spec["type"] == "boolean" else spec["values"]
                    options["value_maps"][field] = {}
                    hints = {"ja": "true", "yes": "true", "1": "true", "nein": "false", "no": "false", "0": "false", "gesperrt": "disabled", "inaktiv": "disabled", "deaktiviert": "disabled", "aktiv": "active", "erfolgreich": "success"}
                    for value in values:
                        proposed = value if value in allowed else hints.get(value.casefold(), value.casefold())
                        targets = [""]+allowed
                        target = st.selectbox(f"{field}: Kundenwert «{value}» bedeutet", targets, index=targets.index(proposed) if proposed in targets else 0,
                            format_func=lambda v: "Unklar / nicht zugeordnet" if not v else v, key=base+"_value_"+field+hashlib.sha256(value.encode()).hexdigest()[:10]+sheet+str(header))
                        options["value_maps"][field][value] = target
            missing_keys = [k for k in control.match_fields if not mapping.get(k)]
            records, receipt = normalize_table(table, control.fields, mapping, options)
            st.markdown("**Normalisierte Werte – Zeitstempel in UTC**")
            st.dataframe([{**{k: v for k, v in row.items() if not k.startswith("_")}, "Fundstelle": row["_source"]["locator"],
                           "Datumsgenauigkeit": json.dumps(row["_precision"], ensure_ascii=False), "Konvertierungsprobleme": json.dumps(row["_errors"], ensure_ascii=False)} for row in records], hide_index=True, width="stretch")
            if receipt["conversion_issues"]:
                st.warning(f"{receipt['conversion_issues']} Quellzeilen haben Konvertierungsprobleme. Diese bleiben sichtbar; keine Uhrzeiten werden ergänzt.")
            if missing_keys:
                st.error("Zuordnungsschlüssel noch nicht zugeordnet: " + ", ".join(missing_keys))
            token = hashlib.sha256(json.dumps({"receipt": receipt, "control": asdict(control), "samples": hashlib.sha256(sample_raw).hexdigest(), "reviewer": reviewer}, sort_keys=True).encode()).hexdigest()
            reviewed = st.checkbox("Ich habe Spalten, Statusübersetzungen, Zeitzone, Datum/Uhrzeit und die Vorschau geprüft.", key="review_import_"+token)
            if st.button("Zuordnung bestätigen", key=base+"_confirm", disabled=not reviewer.strip() or bool(missing_keys) or not reviewed):
                st.session_state["confirmed_"+token] = {**receipt, "confirmed_by": reviewer.strip(), "confirmed_at": stamp()}
            saved = st.session_state.get("confirmed_"+token)
            if saved:
                st.success("Importzuordnung für diesen Dateistand bestätigt.")
                receipts.append(saved)
                all_records.extend(records)
                all_documents.append(table.document())
            else:
                ready = False
        except Exception as exc:
            ready = False
            st.error(f"Import prüfen: {type(exc).__name__}: {exc}")
if not ready:
    st.info("Vor dem Prüflauf alle Importzuordnungen bestätigen. Änderungen an Datei, Sample, Kontrolle oder Importoptionen benötigen eine neue Bestätigung.")
    st.stop()
for filename, raw in context_files:
    try:
        all_documents.append(ingest(filename, raw))
    except Exception as exc:
        input_errors.append(f"{filename}: {type(exc).__name__}")
try:
    candidate = FlexibleCase(control, samples, all_documents, all_records, receipts, input_errors)
except (ValueError, TypeError) as exc:
    st.error(str(exc))
    st.stop()
run_key = candidate.dataset_digest()+"|"+mode+"|"+model
if st.session_state.get("run_key") != run_key:
    for k in ["result", "reviewer_name", "reviewer_comment", "review_decision"]:
        st.session_state.pop(k, None)
    st.session_state["run_key"] = run_key
st.subheader("4 · Konfigurierte Regeln prüfen")
if st.button("Agentenlauf starten" if mode.startswith("KI") else "Vorprüfung starten", type="primary", key="run", disabled=mode.startswith("KI") and (not api_key.strip() or not consent)):
    with st.spinner("Bestätigte Daten prüfen und Review vorbereiten …"):
        if mode.startswith("KI"):
            try:
                result = asyncio.run(run_adk(candidate, model, api_key))
            except Exception as exc:
                candidate.mode, candidate.model = "google_adk", model
                candidate.agent_error = "KI konnte nicht starten: " + describe_api_error(exc)
                candidate.finish()
                result = candidate
        else:
            result = run_offline(candidate)
        st.session_state["result"] = result
case = st.session_state.get("result")
if not case:
    st.stop()
if case.agent_error:
    st.warning(case.agent_error + " Regelbasierte Ergebnisse separat beurteilen.")
elif case.mode == "google_adk" and case.agent_completed:
    st.success("Agentenlauf abgeschlossen. Einzelregeln, Zuordnungen und Briefing fachlich prüfen.")
else:
    st.info("Regelbasierte Vorprüfung abgeschlossen; keine KI-Zuordnung ausgeführt.")
counts = Counter(f["status"] for f in case.findings)
for col, title, status in zip(st.columns(4), ["Vorprüfung unauffällig", "Ausnahmen", "Offene Punkte", "Ausserhalb Scope"], [OK, EXCEPTION, OPEN, OUTSIDE]):
    col.metric(title, counts[status])
st.caption(f"Automatische Bearbeitung: {case.analysis_seconds:.3f} s; Importbestätigung, menschliches Review und Kundenwartezeit sind nicht enthalten.")
tabs = st.tabs(["Prüfergebnisse", "Einzelregeln", "Evidenzen und Zuordnung", "Nachforderung", "Review und Export", "Ablaufprotokoll"])
with tabs[0]:
    st.dataframe([{k: f[k] for k in ["sample_id", "user_id", "system", "reference_id", "status", "reason"]} for f in case.findings], hide_index=True, width="stretch")
    st.text(case.narrative)
with tabs[1]:
    st.dataframe([{"sample_id": f["sample_id"], **r, "left": text_value(r["left"]), "right": text_value(r["right"])} for f in case.findings for r in f["rule_results"]], hide_index=True, width="stretch")
    st.caption("Eine festgestellte Ausnahme kann neben noch offenen Einzelregeln bestehen. Keine offene Regel wird als bestanden ausgegeben.")
with tabs[2]:
    st.dataframe(case.mappings, hide_index=True, width="stretch")
    for d in case.documents.values():
        with st.expander(d.name+" · "+d.document_id):
            for location, value in d.segments.items():
                st.caption(location)
                st.text(value)
with tabs[3]:
    st.text(case.request)
with tabs[4]:
    st.caption("Demonstrationsreview ohne authentifizierte Rollen. Ergebnisse vor Sitzungsende herunterladen.")
    with st.form("review"):
        name = st.text_input("Reviewer", key="reviewer_name")
        decision = st.selectbox("Dokumentationsentscheidung", ["Nacharbeit erforderlich", "Dokumentation zur Weiterbearbeitung akzeptiert"], key="review_decision")
        comment = st.text_area("Fachliche Begründung und nächste Schritte", key="reviewer_comment")
        checked = st.checkbox("Ich habe Regeln, Importe, Treffer, Fundstellen und offene Punkte fachlich durchgesehen.", key="final_review_checked")
        submit = st.form_submit_button("Review dokumentieren")
    if submit:
        try:
            if not checked:
                raise ValueError("Fachliche Durchsicht bestätigen.")
            case.record_review(name, decision, comment)
            st.success("Review dokumentiert.")
        except ValueError as exc:
            st.error(str(exc))
    st.download_button("Arbeitspapier, Importprotokoll und Ergebnisse herunterladen", export_zip(case), file_name=f"ITGC_{case.run_id[:8]}.zip", mime="application/zip")
with tabs[5]:
    st.dataframe(case.events, hide_index=True, width="stretch")
