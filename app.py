"""ITGC Evidence Agent 3.0: control in free text, AI-proposed criteria, human confirmation."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from audit_agent.agent import run_adk
from audit_agent.connection import describe_api_error
from audit_agent.core import EXCEPTION, IMAGE_SUFFIXES, MAX_FILES, OK, OPEN, OUTSIDE, ingest, stamp
from audit_agent.flexible import (OPS, OP_LABELS, ROLES, SAMPLE_TYPES, TYPES, FlexibleCase, control_from_spec,
                                  link_preview, load_fixed_samples, rule_text)
from audit_agent.flexible_report import export_zip
from audit_agent.importer import TABLE_SUFFIXES, name_key, read_table, sheet_names, suggest_header_row, text_value
from audit_agent.interpret import (DOCUMENT_SUFFIXES, GeminiJSON, document_text, extract_document,
                                   heuristic_table_mapping, pdf_page_count, propose_control, propose_table_mapping,
                                   render_preview, schema_for)
from audit_agent.pipeline import confirm, import_extraction, import_table, mapping_from_proposal, split

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
EXAMPLE = ("Programmänderungen müssen vor der Produktivsetzung durch einen zum jeweiligen Zeitpunkt "
           "berechtigten Senior-Mitarbeitenden geprüft und genehmigt worden sein.")
FILE_TYPES = sorted({*TABLE_SUFFIXES, *[s.lstrip(".") for s in DOCUMENT_SUFFIXES]})
ZONES = ["Europe/Zurich", "UTC", "Europe/Berlin", "Europe/London", "America/New_York", "Asia/Singapore"]
STATUS_LABELS = {OK: "Kriterien erfüllt", EXCEPTION: "Ausnahme", OPEN: "Offen", OUTSIDE: "Ausserhalb Scope"}

st.set_page_config(page_title="ITGC Evidence Agent 3.0", page_icon="🔎", layout="wide")
ss = st.session_state
ss.setdefault("analysis", {})
ss.setdefault("spec_version", 0)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def server_key() -> str:
    key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not key:
        try:
            key = str(st.secrets.get("GOOGLE_API_KEY", "")).strip()
        except Exception:
            key = ""
    return key


@st.cache_data(show_spinner=False, max_entries=64)
def cached_table(name, raw, sheet, header, encoding):
    return read_table(name, raw, sheet, header, encoding)


@st.cache_data(show_spinner=False, max_entries=64)
def cached_sheets(raw):
    return sheet_names(raw)


@st.cache_data(show_spinner=False, max_entries=64)
def cached_header(name, raw, fields_json, sheet, encoding):
    return suggest_header_row(name, raw, json.loads(fields_json), sheet, encoding)


@st.cache_data(show_spinner=False, max_entries=32)
def cached_preview(name, raw, page):
    return render_preview(name, raw, page)


@st.cache_data(show_spinner=False, max_entries=32)
def cached_pages(raw):
    return pdf_page_count(raw)


def suffix(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def clean(value):
    if value is None:
        return ""
    if isinstance(value, float) and pd.isna(value):
        return ""
    return value


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Einstellungen")
    key_from_server = server_key()
    if key_from_server:
        api_key = key_from_server
        st.caption("Gemini-API-Schlüssel ist auf dem Server hinterlegt.")
    else:
        api_key = st.text_input("Gemini-API-Schlüssel", type="password", key="api_key",
                                help="Wird nur für diese Sitzung verwendet und nie exportiert.")
    model = os.getenv("GEMINI_MODEL", "gemini-flash-latest").strip() or "gemini-flash-latest"
    st.caption(f"Modell: {model}")
    st.divider()
    st.markdown("**Ablauf**\n1. Kontrolle beschreiben\n2. Kriterien bestätigen\n3. Dateien hochladen\n"
                "4. Erkennung und Zuordnung prüfen\n5. Verknüpfung bestätigen und Prüfung starten")
    st.caption("Nur synthetische Lehrdaten verwenden. Beim KI-Einsatz werden Inhalte an Gemini gesendet.")
    if st.button("Neue Prüfung (alles zurücksetzen)"):
        for k in list(ss.keys()):
            if k != "api_key":
                del ss[k]
        st.rerun()

llm = GeminiJSON(api_key, model) if api_key.strip() else None

st.title("ITGC Evidence Agent 3.0")
st.caption("DIP · Gruppe 2 · Lehrprototyp mit synthetischen Daten · Die KI schlägt vor, der Code prüft, das Audit-Team entscheidet.")

# ------------------------------------------------------------------ 1. control
st.subheader("1 · Kontrolle beschreiben")
description = st.text_area("Kontrollbeschreibung und Prüfanforderungen (natürliche Sprache)", key="description",
                           height=110, placeholder=EXAMPLE)
c1, c2 = st.columns([1, 3])
with c1:
    propose_clicked = st.button("Prüfkriterien vorschlagen", type="primary", disabled=not (description.strip() and llm))
with c2:
    if not llm:
        st.caption("Für den Vorschlag den Gemini-API-Schlüssel in der Seitenleiste erfassen.")
if propose_clicked:
    with st.spinner("KI leitet Prüfkriterien aus der Beschreibung ab …"):
        try:
            ss["spec"] = propose_control(llm, description)
            ss["spec_for"] = sha(description.strip().encode())
            ss["spec_version"] += 1
        except Exception as exc:
            st.error("Vorschlag nicht möglich: " + (describe_api_error(exc) if not isinstance(exc, ValueError) else str(exc)))

spec = ss.get("spec")
if not spec:
    st.info("Beschreibe die Kontrolle und lass dir Prüfkriterien vorschlagen. Es wird keine JSON-Datei benötigt.")
    st.stop()
if ss.get("spec_for") != sha(description.strip().encode()):
    st.warning("Die Beschreibung wurde nach dem Vorschlag geändert. Kriterien neu vorschlagen lassen.")

v = ss["spec_version"]
st.markdown(f"**Abgeleiteter Prüfprozess:** {spec.get('process') or 'nicht erkannt'}  \n**Titel:** {spec.get('title', '')}  \n"
            f"**Prüfziel:** {spec.get('objective', '')}")
if spec.get("assumptions"):
    st.markdown("**Annahmen der KI (bitte prüfen):**\n" + "\n".join(f"- {a}" for a in spec["assumptions"]))

field_names = [f for f in spec.get("fields", {})]
refs = [""] + [f"evidence.{f}" for f in ["user_id", "system", "reference_id", *[f for f in field_names if f not in {"user_id", "system", "reference_id"}]]] + [f"sample.{f}" for f in SAMPLE_TYPES]

st.markdown("**Vorgeschlagene Prüfkriterien** – aktivieren, korrigieren oder ergänzen")
rule_rows = []
for r in spec.get("rules", []):
    value = r.get("value", "")
    rule_rows.append({"aktiv": r.get("active", True), "id": r.get("id", ""), "Prüfkriterium": r.get("label", ""),
                      "op": r.get("op", ""), "Feld": r.get("left", ""), "Vergleichsfeld": r.get("right", ""),
                      "Konstante": json.dumps(value, ensure_ascii=False) if value != "" else "",
                      "Zeitpunkt": r.get("at", ""), "Rollen": ", ".join(r.get("roles", [])),
                      "Max. Stunden": r.get("max"), "Herleitung": r.get("source_text", "")})
rules_df = st.data_editor(
    pd.DataFrame(rule_rows, columns=["aktiv", "id", "Prüfkriterium", "op", "Feld", "Vergleichsfeld", "Konstante", "Zeitpunkt", "Rollen", "Max. Stunden", "Herleitung"]),
    key=f"rules_{v}", num_rows="dynamic", hide_index=True, width="stretch",
    column_config={
        "aktiv": st.column_config.CheckboxColumn(default=True),
        "op": st.column_config.SelectboxColumn("Operator", options=sorted(OPS), help="; ".join(f"{k}: {v}" for k, v in OP_LABELS.items())),
        "Feld": st.column_config.SelectboxColumn(options=refs), "Vergleichsfeld": st.column_config.SelectboxColumn(options=refs),
        "Zeitpunkt": st.column_config.SelectboxColumn(options=refs, help="Nur für authorized_at"),
        "Konstante": st.column_config.TextColumn(help="JSON-Wert, z.B. true, \"disabled\" oder [\"A\",\"B\"]"),
        "Rollen": st.column_config.TextColumn(help="Nur für authorized_at; kommagetrennte Rollenbegriffe"),
        "Herleitung": st.column_config.TextColumn(disabled=True)})

with st.expander("Internes Prüfschema (Zielfelder für Kundennachweise) und Zuordnungsschlüssel"):
    field_rows = [{"Feld": k, "Bezeichnung": f.get("label", k), "Typ": f.get("type", "text"),
                   "Mögliche Spaltennamen": ", ".join(f.get("aliases", [])), "Erlaubte Werte (enum)": ", ".join(f.get("values", []))}
                  for k, f in spec.get("fields", {}).items()]
    fields_df = st.data_editor(pd.DataFrame(field_rows, columns=["Feld", "Bezeichnung", "Typ", "Mögliche Spaltennamen", "Erlaubte Werte (enum)"]),
                               key=f"fields_{v}", num_rows="dynamic", hide_index=True, width="stretch",
                               column_config={"Typ": st.column_config.SelectboxColumn(options=sorted(TYPES))})
    st.caption("user_id, system und reference_id sind immer vorhanden. Zusätzliche Kundenspalten werden ignoriert.")
    k1, k2, k3 = st.columns(3)
    match_default = [m for m in spec.get("match_fields", ["system", "reference_id"]) if m in {"system", "user_id", "reference_id"}] or ["system", "reference_id"]
    match_fields = k1.multiselect("Verknüpfung Stichprobe ↔ Nachweis über", ["system", "reference_id", "user_id"], default=match_default, key=f"match_{v}")
    zone_default = spec.get("timezone") if spec.get("timezone") in ZONES else "Europe/Zurich"
    control_zone = k2.selectbox("Zeitzone der Kontrolle", ZONES, index=ZONES.index(zone_default), key=f"zone_{v}")
    control_system = k3.text_input("System eingrenzen (optional)", value=spec.get("system", ""), key=f"system_{v}")
    p1, p2 = st.columns(2)
    period_start = p1.text_input("Prüfperiode von (optional, ISO mit Offset)", value=spec.get("period_start", ""), key=f"ps_{v}")
    period_end = p2.text_input("Prüfperiode bis (optional)", value=spec.get("period_end", ""), key=f"pe_{v}")

st.markdown("**Nicht automatisch prüfbare oder unklare Anforderungen** (bleiben als offene Prüfpunkte sichtbar)")
manual_rows = [{"aktiv": True, "id": m.get("id", ""), "Anforderung": m.get("text", ""), "Grund": m.get("reason", "")}
               for m in spec.get("manual_checks", []) if isinstance(m, dict)]
manual_df = st.data_editor(pd.DataFrame(manual_rows, columns=["aktiv", "id", "Anforderung", "Grund"]), key=f"manual_{v}",
                           num_rows="dynamic", hide_index=True, width="stretch",
                           column_config={"aktiv": st.column_config.CheckboxColumn(default=True)})

with st.expander("Vorschlag in Worten korrigieren"):
    feedback = st.text_area("Was soll die KI anders interpretieren?", key=f"feedback_{v}",
                            placeholder="z.B. Massgebend ist das Datum im Feld 'Approval', nicht das Erfassungsdatum.")
    if st.button("Vorschlag überarbeiten", disabled=not (feedback.strip() and llm)):
        with st.spinner("KI überarbeitet den Vorschlag …"):
            try:
                ss["spec"] = propose_control(llm, description, feedback, spec)
                ss["spec_for"] = sha(description.strip().encode())
                ss["spec_version"] += 1
                st.rerun()
            except Exception as exc:
                st.error("Überarbeitung nicht möglich: " + (describe_api_error(exc) if not isinstance(exc, ValueError) else str(exc)))


def edited_spec():
    rules = []
    for row in rules_df.to_dict("records"):
        row = {k: clean(val) for k, val in row.items()}
        if not row.get("Prüfkriterium") and not row.get("op"):
            continue
        rule = {"active": bool(row.get("aktiv", True)), "id": str(row.get("id") or ""), "label": str(row.get("Prüfkriterium") or row.get("op")),
                "op": row.get("op"), "left": row.get("Feld")}
        if row.get("Vergleichsfeld"):
            rule["right"] = row["Vergleichsfeld"]
        elif str(row.get("Konstante", "")).strip():
            text = str(row["Konstante"]).strip()
            try:
                rule["value"] = json.loads(text)
            except json.JSONDecodeError:
                rule["value"] = [x.strip() for x in text.split(",")] if rule["op"] in {"in", "not_in"} else text
        if row.get("Zeitpunkt"):
            rule["at"] = row["Zeitpunkt"]
        if str(row.get("Rollen", "")).strip():
            rule["roles"] = [x.strip() for x in str(row["Rollen"]).split(",") if x.strip()]
        if row.get("Max. Stunden") not in ("", None):
            rule["max"] = float(row["Max. Stunden"])
        if row.get("Herleitung"):
            rule["source_text"] = row["Herleitung"]
        original = next((r for r in spec.get("rules", []) if r.get("id") == rule["id"]), {})
        for keep in ["min", "missing", "granularity", "on_failure", "defer_failure_until"]:
            if keep in original:
                rule[keep] = original[keep]
        rules.append(rule)
    fields = {}
    for row in fields_df.to_dict("records"):
        row = {k: clean(val) for k, val in row.items()}
        if not str(row.get("Feld", "")).strip():
            continue
        fields[str(row["Feld"]).strip()] = {"type": row.get("Typ") or "text", "label": row.get("Bezeichnung") or row["Feld"],
                                             "aliases": [x.strip() for x in str(row.get("Mögliche Spaltennamen", "")).split(",") if x.strip()],
                                             "values": [x.strip() for x in str(row.get("Erlaubte Werte (enum)", "")).split(",") if x.strip()]}
    manual, deactivated = [], []
    for row in manual_df.to_dict("records"):
        row = {k: clean(val) for k, val in row.items()}
        if not str(row.get("Anforderung", "")).strip():
            continue
        item = {"id": row.get("id") or "", "text": row["Anforderung"], "reason": row.get("Grund") or "Manuell zu prüfen"}
        (manual if row.get("aktiv", True) else deactivated).append(item)
    assumptions = list(spec.get("assumptions", [])) + [f"Prüfpunkt «{m['text']}» vom Audit-Team als nicht anwendbar deaktiviert." for m in deactivated]
    assumptions += [f"Regel «{r['label']}» vom Audit-Team deaktiviert." for r in rules if not r["active"]]
    return {**spec, "rules": rules, "fields": fields, "manual_checks": manual, "assumptions": assumptions,
            "match_fields": match_fields, "timezone": control_zone, "system": control_system.strip(),
            "period_start": period_start.strip(), "period_end": period_end.strip()}


try:
    control = control_from_spec(edited_spec(), description.strip())
except (ValueError, TypeError, KeyError) as exc:
    st.error("Prüfkriterien unvollständig: " + str(exc))
    st.stop()

st.markdown("**So wird die Kontrolle geprüft:**")
lines = [f"- **{r['id']}** · {r['label']} → _{rule_text(r)}_ (automatisch im Code)" for r in control.rules]
lines += [f"- **{m['id']}** · {m['text']} → ⚠ manuell / offen: {m['reason']}" for m in control.manual_checks]
st.markdown("\n".join(lines))
st.caption("Verknüpfung über " + " + ".join(control.match_fields) + " (exakt, ohne Ähnlichkeitsabgleich). "
           + ("Für die Berechtigungsprüfung wird eine Rollen-/Berechtigungsliste mit Gültigkeiten benötigt." if control.uses_roster() else ""))
criteria_ok = st.checkbox("Ich habe die Interpretation geprüft und bestätige die Prüfkriterien.", key="criteria_ok_" + control.digest()[:16])

# ------------------------------------------------------------------ 2. uploads
st.subheader("2 · Stichprobe und Nachweise hochladen")
u1, u2 = st.columns(2)
with u1:
    sample_upload = st.file_uploader("Interne Stichprobe (CSV oder Excel, festes Format)", type=["csv", "xlsx"], key="samples")
    st.caption("Spalten: sample_id, user_id, system, event_at, reference_id · event_at mit UTC-Offset.")
with u2:
    customer_uploads = st.file_uploader("Kundennachweise (Excel, CSV, PDF, Screenshots, Textdokumente)", type=FILE_TYPES,
                                        accept_multiple_files=True, key="customers")
context_uploads = st.file_uploader("Zusätzliche Kontextnachweise (optional, z.B. Richtlinien)", type=FILE_TYPES,
                                   accept_multiple_files=True, key="contexts")

if not criteria_ok:
    st.info("Bitte zuerst die Prüfkriterien bestätigen.")
    st.stop()
if not sample_upload or not customer_uploads:
    st.info("Bitte Stichprobe und mindestens einen Kundennachweis hochladen.")
    st.stop()
customer_files = [(f.name, f.getvalue()) for f in customer_uploads]
context_files = [(f.name, f.getvalue()) for f in (context_uploads or [])]
if len(customer_files) + len(context_files) > MAX_FILES:
    st.error(f"Maximal {MAX_FILES} Kunden- und Kontextdateien pro Lauf.")
    st.stop()
try:
    sample_raw = sample_upload.getvalue()
    samples = load_fixed_samples(sample_raw, control, sample_upload.name)
except (ValueError, TypeError, KeyError) as exc:
    st.error("Stichprobe prüfen: " + str(exc))
    st.stop()
with st.expander(f"Interne Stichprobe · {len(samples)} Positionen (UTC)"):
    st.dataframe([{k: s[k] for k in ["sample_id", "user_id", "system", "event_at", "reference_id"]} for s in samples], hide_index=True, width="stretch")

# ------------------------------------------------------------------ 3. recognition & mapping
st.subheader("3 · Nachweise erkennen und dem Prüfschema zuordnen")
documents_to_read = [(n, r) for n, r in customer_files if "." + suffix(n) in DOCUMENT_SUFFIXES]
tables = [(n, r) for n, r in customer_files if suffix(n) in TABLE_SUFFIXES]
akey = lambda name, raw: sha(raw) + "|" + control.digest()[:16] + "|" + name
pending = [(n, r) for n, r in customer_files if akey(n, r) not in ss["analysis"]]
a1, a2 = st.columns([1, 3])
with a1:
    analyse = st.button("Nachweise mit KI analysieren", type="primary", disabled=not (llm and pending))
with a2:
    st.caption(f"{len(tables)} Tabellen werden vollständig per Code eingelesen; die KI erhält nur Spaltenköpfe und Beispielwerte. "
               f"{len(documents_to_read)} PDF/Bild/Textdokumente werden von der KI gelesen; jede Angabe erscheint mit Fundstelle.")
if analyse:
    bar = st.progress(0.0, "Analyse läuft …")
    for i, (name, raw) in enumerate(pending, 1):
        bar.progress((i - 1) / len(pending), f"{name} …")
        try:
            if suffix(name) in TABLE_SUFFIXES:
                sheet = cached_sheets(raw)[0] if suffix(name) in {"xlsx", "xlsm"} else None
                all_fields = {**control.fields, **schema_for("roster", control)}
                header = cached_header(name, raw, json.dumps(all_fields), sheet, "utf-8-sig")
                table = cached_table(name, raw, sheet, header, "utf-8-sig")
                ss["analysis"][akey(name, raw)] = {"kind": "table", "proposal": propose_table_mapping(llm, table, control), "header": header}
            else:
                ss["analysis"][akey(name, raw)] = {"kind": "document", "extraction": extract_document(llm, name, raw, control)}
        except Exception as exc:
            ss["analysis"][akey(name, raw)] = {"error": describe_api_error(exc) if not isinstance(exc, ValueError) else str(exc)}
    bar.progress(1.0, "Analyse abgeschlossen")
    st.rerun()

imports, receipts, documents, ready, blockers = [], [], [], True, []


def table_section(name, raw):
    global ready
    base = "t_" + sha(raw)[:12] + "_" + control.digest()[:8]
    analysis = ss["analysis"].get(akey(name, raw), {})
    # New proposals must reach widgets that were already rendered with the fallback proposal.
    base += "_ki" if analysis.get("proposal") else "_h"
    if analysis.get("error"):
        st.warning("KI-Analyse fehlgeschlagen: " + analysis["error"] + " Vorschlag aus Spaltennamen wird verwendet.")
    s1, s2, s3 = st.columns(3)
    sheet = s1.selectbox("Excel-Blatt", cached_sheets(raw), key=base + "_sheet") if suffix(name) in {"xlsx", "xlsm"} else None
    encoding = s3.selectbox("Zeichencodierung", ["utf-8-sig", "cp1252"], key=base + "_enc") if suffix(name) == "csv" else "utf-8-sig"
    all_fields = {**control.fields, **schema_for("roster", control)}
    default_header = analysis.get("header") or cached_header(name, raw, json.dumps(all_fields), sheet, encoding)
    header = s2.number_input("Überschriftenzeile", 1, 50, int(default_header), key=f"{base}_header_{sheet}")
    table = cached_table(name, raw, sheet, int(header), encoding)
    st.caption(f"**{len(table.rows):,} Datenzeilen × {len(table.columns)} Spalten vollständig eingelesen** (Titelzeilen oberhalb der Überschrift ignoriert).".replace(",", "'"))
    with st.expander("Originaldaten anzeigen (alle Zeilen)"):
        st.dataframe(table.preview(), hide_index=True, width="stretch", height=300)
    proposal = analysis.get("proposal") if analysis.get("header") == int(header) else None
    proposal = proposal or heuristic_table_mapping(table, control)
    st.caption(("🤖 KI-Vorschlag: " if proposal.get("source") == "ki" else "Vorschlag aus Spaltennamen: ") + (proposal.get("notes") or ""))
    roles = list(ROLES)
    role = st.radio("Inhalt der Datei", roles, index=roles.index(proposal["role"]), format_func=ROLES.get, horizontal=True, key=f"{base}_role_{header}")
    documents.append(table.document())
    if role == "context":
        if not st.checkbox("Als Kontext übernommen (keine Regelprüfung).", key=f"{base}_ctx"):
            ready = False
        return
    schema = schema_for(role, control)
    default_map = mapping_from_proposal(proposal if proposal["role"] == role else heuristic_table_mapping(table, control), schema, table)
    columns = list(table.columns)
    label = lambda c: "– nicht zugeordnet –" if not c else "Konstanter Wert" if c == "__const__" else f"{c} · {table.columns[c]}"
    mapping, cols = {}, st.columns(2)
    sample_systems = sorted({s["system"] for s in samples})
    for i, (field, spec_f) in enumerate(schema.items()):
        with cols[i % 2]:
            choices = [""] + (["__const__"] if field == "system" else []) + columns
            default = default_map.get(field, {}).get("column", "")
            if field == "system" and not default and len(sample_systems) == 1:
                default = "__const__"
            sel = st.selectbox(f"{spec_f.get('label', field)} ({field})", choices, index=choices.index(default) if default in choices else 0,
                               format_func=label, key=f"{base}_{role}_{header}_{field}")
            if sel == "__const__":
                mapping[field] = {"constant": st.text_input("Alle Zeilen betreffen System", value=sample_systems[0] if sample_systems else "", key=f"{base}_const_{field}")}
            elif sel:
                mapping[field] = {"column": sel}
                if spec_f["type"] == "datetime":
                    tdef = default_map.get(field, {}).get("time_column", "")
                    tchoices = [""] + columns
                    tsel = st.selectbox(f"↳ separate Uhrzeit für {field}", tchoices, index=tchoices.index(tdef) if tdef in tchoices else 0,
                                        format_func=lambda c: "keine separate Uhrzeitspalte" if not c else f"{c} · {table.columns[c]}",
                                        key=f"{base}_{role}_{header}_{field}_time")
                    if tsel:
                        mapping[field]["time_column"] = tsel
    o1, o2, o3, o4 = st.columns(4)
    zone_guess = proposal.get("timezone") if proposal.get("timezone") in ZONES else control.timezone
    zone = o1.selectbox("Zeitzone für Werte ohne Angabe", ZONES, index=ZONES.index(zone_guess), key=f"{base}_zone")
    tzchoices = [""] + columns
    tzdef = proposal.get("timezone_column", "")
    tz_col = o2.selectbox("Zeitzonenspalte (optional)", tzchoices, index=tzchoices.index(tzdef) if tzdef in tzchoices else 0,
                          format_func=lambda c: "keine" if not c else f"{c} · {table.columns[c]}", key=f"{base}_tzcol_{header}")
    order = ["DMY", "MDY"]
    date_order = o3.selectbox("Datumsreihenfolge bei 01/02/2026", order, index=order.index(proposal.get("date_order") or "DMY"),
                              format_func=lambda x: "Tag/Monat/Jahr" if x == "DMY" else "Monat/Tag/Jahr", key=f"{base}_order")
    decimal = o4.selectbox("Dezimaltrennzeichen", [".", ","], key=f"{base}_dec")
    options = {"timezone": zone, "timezone_column": tz_col, "date_order": date_order, "decimal_separator": decimal, "value_maps": {}}
    for field, spec_f in schema.items():
        sel = mapping.get(field, {}).get("column")
        if sel and spec_f["type"] in {"enum", "boolean"}:
            values = sorted({text_value(r.get(sel)) for r in table.rows if text_value(r.get(sel))})
            if len(values) > 50:
                st.error(f"Mehr als 50 unterschiedliche Werte in {field}. Zuordnung prüfen.")
                ready = False
                continue
            allowed = ["true", "false"] if spec_f["type"] == "boolean" else spec_f["values"]
            hints = {"ja": "true", "yes": "true", "1": "true", "x": "true", "nein": "false", "no": "false", "0": "false"}
            options["value_maps"][field] = {}
            vcols = st.columns(4)
            for j, value in enumerate(values):
                proposed = value if value in allowed else hints.get(value.casefold(), "")
                targets = [""] + allowed
                options["value_maps"][field][value] = vcols[j % 4].selectbox(
                    f"{field}: «{value}»", targets, index=targets.index(proposed) if proposed in targets else 0,
                    format_func=lambda x: "unklar" if not x else x, key=f"{base}_val_{field}_{sha(value.encode())[:8]}")
    records, receipt = import_table(table, role, mapping, options, control)
    issues = receipt["conversion_issues"]
    st.markdown(f"**Vereinheitlichte Werte** (Zeitstempel in UTC) · {len(records):,} Zeilen".replace(",", "'") + (f" · ⚠ {issues} Zeilen mit Konvertierungsproblemen" if issues else ""))
    st.dataframe([{"Fundstelle": r["_source"]["locator"], **{k: val for k, val in r.items() if not k.startswith("_")},
                   "nur Datum (keine Uhrzeit)": ", ".join(k for k, p in r["_precision"].items() if p == "date"),
                   "Probleme": "; ".join(f"{k}: {e}" for k, e in r["_errors"].items())} for r in records],
                 hide_index=True, width="stretch", height=260)
    if role == "evidence":
        missing = [k for k in control.match_fields if k not in mapping]
        if missing:
            st.error("Verknüpfungsschlüssel nicht zugeordnet: " + ", ".join(missing))
            ready = False
    if role == "roster" and not {"person_id", "role", "valid_from"} <= set(mapping):
        st.error("Für die Berechtigungsliste Person, Rolle und Gültig-ab zuordnen.")
        ready = False
    token = sha(json.dumps(receipt, sort_keys=True, default=str).encode())[:16]
    if st.checkbox("Zuordnung, Zeitzone, Datum/Uhrzeit und vereinheitlichte Werte geprüft.", key=f"{base}_ok_{token}"):
        imports.append((role, records))
        receipts.append(receipt)
    else:
        ready = False


def document_section(name, raw):
    global ready
    base = "d_" + sha(raw)[:12] + "_" + control.digest()[:8]
    analysis = ss["analysis"].get(akey(name, raw))
    doc = ingest(name, raw)
    documents.append(doc)
    # View: original on top, recognised data in columns below.
    if "." + suffix(name) in IMAGE_SUFFIXES or suffix(name) == "pdf":
        pages = cached_pages(raw) if suffix(name) == "pdf" else 1
        page = st.number_input("Seite", 1, pages, 1, key=base + "_page") if pages > 1 else 1
        st.image(cached_preview(name, raw, int(page)), caption=f"Original: {name}" + (f" · Seite {page}/{pages}" if pages > 1 else ""), width=760)
    else:
        lines = document_text(name, raw)
        st.text("\n".join(f"{loc:>9} │ {line}" for loc, line in lines[:80]) + ("\n…" if len(lines) > 80 else ""))
    if not analysis:
        st.info("Noch nicht analysiert. Oben «Nachweise mit KI analysieren» klicken.")
        ready = False
        return
    if analysis.get("error"):
        st.error("Erkennung fehlgeschlagen: " + analysis["error"])
        ready = False
        return
    ex = analysis["extraction"]
    if ex.get("summary"):
        st.caption("🤖 " + ex["summary"])
    roles = list(ROLES)
    role = st.radio("Inhalt der Datei", roles, index=roles.index(ex["role"]), format_func=ROLES.get, horizontal=True, key=base + "_role")
    for issue in ex.get("issues", []):
        st.warning("Hinweis der KI: " + issue)
    if ex.get("unreadable"):
        st.warning("Unleserlich/mehrdeutig (nicht übernommen): " + "; ".join(f"{u.get('fundstelle', '?')}: {u.get('note', '')}" for u in ex["unreadable"]))
    if role == "context":
        if not st.checkbox("Als Kontext übernommen (keine Regelprüfung).", key=base + "_ctx"):
            ready = False
        return
    schema = schema_for(role, control)
    display = []
    for i, rec in enumerate(ex["records"], 1):
        vals = rec["values"]
        display.append({"#": i, "Fundstelle": rec["fundstelle"], **{f: vals.get(f, {}).get("value", "") for f in schema},
                        "unsicher": ", ".join(f for f, it in vals.items() if f in schema and not it.get("certain")),
                        "unsichere bestätigt": False, "Prüfung": "; ".join(sorted({it.get("verification", "") for it in vals.values()})),
                        "Zitat": rec.get("quote", "")})
    st.markdown(f"**Abgeleitete Daten** · {len(display)} Datensätze erkannt. Mit dem Original oben vergleichen; Korrekturen direkt in der Tabelle.")
    if not display:
        st.warning("Keine Datensätze erkannt. Datei als Kontext übernehmen oder Nachweis nachfordern.")
        ready = False
        return
    edited = st.data_editor(pd.DataFrame(display), key=base + "_ed", hide_index=True, width="stretch",
                            disabled=["#", "Fundstelle", "unsicher", "Prüfung", "Zitat"],
                            column_config={"unsichere bestätigt": st.column_config.CheckboxColumn(help="Unsichere Werte dieser Zeile visuell geprüft und bestätigt")})
    edits = {}
    for orig, new in zip(display, edited.to_dict("records")):
        i = orig["#"]
        for f in schema:
            new_val = text_value(clean(new.get(f)))
            if new_val != text_value(orig[f]):
                edits[(i, f)] = new_val
            elif new.get("unsichere bestätigt") and f in orig["unsicher"].split(", ") and new_val:
                edits[(i, f)] = new_val
    o1, o2 = st.columns(2)
    zone = o1.selectbox("Zeitzone für Werte ohne Angabe", ZONES, index=ZONES.index(control.timezone) if control.timezone in ZONES else 0, key=base + "_zone")
    date_order = o2.selectbox("Datumsreihenfolge bei 01/02/2026", ["DMY", "MDY"], key=base + "_order",
                              format_func=lambda x: "Tag/Monat/Jahr" if x == "DMY" else "Monat/Tag/Jahr")
    records, receipt, _ = import_extraction(name, raw, ex, role, control, {"timezone": zone, "date_order": date_order}, edits)
    st.dataframe([{"Fundstelle": r["_source"]["locator"], **{k: val for k, val in r.items() if not k.startswith("_")},
                   "Probleme / nicht übernommen": "; ".join(f"{k}: {e}" for k, e in r["_errors"].items())} for r in records],
                 hide_index=True, width="stretch")
    token = sha(json.dumps(receipt, sort_keys=True, default=str).encode())[:16]
    if st.checkbox("Erkannte Daten mit dem Original verglichen; unsichere Werte bleiben offen, sofern nicht bestätigt.", key=f"{base}_ok_{token}"):
        imports.append((role, records))
        receipts.append(receipt)
    else:
        ready = False


for name, raw in customer_files:
    status = "🤖" if akey(name, raw) in ss["analysis"] else "·"
    with st.expander(f"{status} {name}", expanded=True):
        try:
            if suffix(name) in TABLE_SUFFIXES:
                table_section(name, raw)
            else:
                document_section(name, raw)
        except Exception as exc:
            ready = False
            st.error(f"Datei prüfen: {type(exc).__name__}: {exc}")

input_errors = []
for name, raw in context_files:
    try:
        documents.append(ingest(name, raw))
    except Exception as exc:
        input_errors.append(f"{name}: {type(exc).__name__}: {exc}")
for err in input_errors:
    st.error("Kontextdatei nicht lesbar: " + err)

if not ready:
    st.info("Für den Prüfstart alle Nachweise bestätigen. Änderungen an Datei, Kriterien oder Zuordnung erfordern eine neue Bestätigung.")
    st.stop()

# ------------------------------------------------------------------ 4. linking & start
st.subheader("4 · Zusammenhang Stichprobe ↔ Nachweis bestätigen und Prüfung starten")
records, roster = split(imports)
preview, unlinked = link_preview(control, samples, records)
counts = Counter("ok" if p["Treffer"] == 1 and p["Hinweis"] == "Genau ein Treffer" else "none" if not p["Treffer"] else "check" for p in preview)
m1, m2, m3, m4 = st.columns(4)
m1.metric("Eindeutig verknüpft", counts["ok"])
m2.metric("Mehrere / zu klären", counts["check"])
m3.metric("Ohne Nachweis", counts["none"])
m4.metric("Nachweiszeilen ohne Sample", f"{unlinked:,}".replace(",", "'"))
st.dataframe(preview, hide_index=True, width="stretch")
st.caption(f"{len(records):,} vereinheitlichte Nachweiszeilen vollständig berücksichtigt".replace(",", "'") +
           (f" · Berechtigungsliste: {len(roster)} Zeilen" if roster is not None else "") +
           ". Fehlende, mehrdeutige oder widersprüchliche Treffer bleiben in der Prüfung offen.")
if control.uses_roster() and roster is None:
    st.warning("Keine Berechtigungsliste zugeordnet: Berechtigungskriterien bleiben offen.")
reviewer = st.text_input("Name der prüfenden Person", key="reviewer")
fingerprint = sha(json.dumps({"c": control.digest(), "s": sha(sample_raw), "r": receipts}, sort_keys=True, default=str).encode())[:16]
confirmed = st.checkbox("Ich bestätige die Interpretation der Kontrolle sowie die Zuordnung und Verknüpfung der Nachweise.", key="final_ok_" + fingerprint)
start = st.button("Prüfung starten", type="primary", disabled=not (confirmed and reviewer.strip() and llm),
                  help="Die bestätigten Daten werden an Gemini gesendet. Je nach API-Tarif können Kosten entstehen.")
if start:
    try:
        case = FlexibleCase(control, samples, documents, records, confirm(receipts, reviewer), input_errors, roster=roster)
    except (ValueError, TypeError) as exc:
        st.error(str(exc))
        st.stop()
    with st.spinner("Agent prüft Nachweise je Stichprobe und bereitet das Review vor …"):
        try:
            result = asyncio.run(run_adk(case, model, api_key))
        except Exception as exc:
            case.mode, case.model = "google_adk", model
            case.agent_error = "KI konnte nicht starten: " + describe_api_error(exc)
            case.finish()
            result = case
    ss["result"] = result
    ss["result_key"] = fingerprint

case = ss.get("result")
if not case or ss.get("result_key") != fingerprint:
    st.stop()

# ------------------------------------------------------------------ 5. results
st.subheader("5 · Ergebnis und Review")
if case.agent_error:
    st.warning(case.agent_error + " Die regelbasierten Ergebnisse sind davon nicht betroffen und separat zu beurteilen.")
else:
    st.success("Prüflauf abgeschlossen. Einzelkriterien, Fundstellen und Briefing fachlich prüfen.")
counts = Counter(f["status"] for f in case.findings)
for col, status in zip(st.columns(4), [OK, EXCEPTION, OPEN, OUTSIDE]):
    col.metric(STATUS_LABELS[status], counts[status])
st.caption(f"Automatische Bearbeitung: {case.analysis_seconds:.1f} s; menschliche Bestätigungen und Review nicht enthalten.")
tabs = st.tabs(["Ergebnisse je Stichprobe", "Einzelkriterien", "Fundstellen und Zuordnung", "Nachforderung", "Review und Export", "Ablaufprotokoll"])
with tabs[0]:
    st.dataframe([{"sample_id": f["sample_id"], "reference_id": f["reference_id"], "user_id": f["user_id"], "system": f["system"],
                   "Status": STATUS_LABELS.get(f["status"], f["status"]), "Verknüpfung": f.get("link", ""), "Begründung": f["reason"],
                   "Fundstellen": "; ".join(s["name"] + " / " + s["locator"] for s in f["sources"][:5])} for f in case.findings],
                 hide_index=True, width="stretch")
    st.markdown("**Review-Briefing der KI (ungeprüft)**")
    st.text(case.narrative or "–")
with tabs[1]:
    st.dataframe([{"sample_id": f["sample_id"], "Kriterium": r["rule_id"], "Beschreibung": r["label"], "Status": STATUS_LABELS.get(r["status"], r["status"]),
                   "Wert": text_value(r["left"]), "Vergleich": text_value(r["right"]), "Begründung": r["reason"]}
                  for f in case.findings for r in f["rule_results"]], hide_index=True, width="stretch")
    st.caption("Keine offene Regel wird als erfüllt ausgegeben. Manuelle Prüfpunkte bleiben offen, bis das Audit-Team sie beurteilt.")
with tabs[2]:
    st.dataframe(case.mappings, hide_index=True, width="stretch")
    for d in case.documents.values():
        with st.expander(f"{d.name} · {d.document_id} · {len(d.segments):,} Fundstellen".replace(",", "'")):
            for issue in d.issues:
                st.caption("⚠ " + issue)
            st.dataframe([{"Fundstelle": k, "Inhalt": val} for k, val in d.segments.items()], hide_index=True, width="stretch", height=240)
with tabs[3]:
    st.text(case.request)
with tabs[4]:
    st.caption("Demonstrationsreview ohne authentifizierte Rollen. Ergebnisse vor Sitzungsende herunterladen.")
    with st.form("review"):
        name = st.text_input("Reviewer", key="reviewer_name")
        decision = st.selectbox("Dokumentationsentscheidung", ["Nacharbeit erforderlich", "Dokumentation zur Weiterbearbeitung akzeptiert"], key="review_decision")
        comment = st.text_area("Fachliche Begründung und nächste Schritte", key="reviewer_comment")
        checked = st.checkbox("Ich habe Kriterien, Zuordnungen, Fundstellen und offene Punkte fachlich durchgesehen.", key="final_review_checked")
        submit = st.form_submit_button("Review dokumentieren")
    if submit:
        try:
            if not checked:
                raise ValueError("Fachliche Durchsicht bestätigen.")
            case.record_review(name, decision, comment)
            st.success("Review dokumentiert.")
        except ValueError as exc:
            st.error(str(exc))
    st.download_button("Arbeitspapier, Importprotokoll und Ergebnisse herunterladen (ZIP)", export_zip(case),
                       file_name=f"ITGC_{case.run_id[:8]}.zip", mime="application/zip")
with tabs[5]:
    st.dataframe(case.events, hide_index=True, width="stretch")
