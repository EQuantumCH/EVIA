"""EVIA – Evidence Valuation Intelligence Agent: control in free text, AI-proposed criteria, human confirmation."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from audit_agent.agent import run_adk
from audit_agent.connection import describe_api_error
from audit_agent.core import EXCEPTION, IMAGE_SUFFIXES, MAX_FILES, OK, OPEN, OUTSIDE, ingest
from audit_agent.flexible import (OPS, OP_LABELS, ROLES, SAMPLE_TYPES, TYPES, FlexibleCase, control_from_spec,
                                  ANY_SYSTEM, SAMPLE_FIELDS, Linker, link_preview, link_summary, load_samples, pick_example,
                                  propose_sample_mapping, sample_table,
                                  evaluate_authorization, local_time, overview, person_keys, population_note,
                                  fill_from_sample, roster_keys, rule_text, values_agree)
from audit_agent.flexible_report import export_zip
from audit_agent.pdf_report import workpaper_pdf
from audit_agent.importer import (TABLE_SUFFIXES, identity, lookup_tables, read_table, sheet_names, suggest_header_row,
                                  text_value)
from audit_agent.interpret import (DOCUMENT_SUFFIXES, GeminiJSON, document_text, extract_document,
                                   heuristic_table_mapping, pdf_page_count, propose_control, propose_table_mapping,
                                   render_preview, schema_for)
from audit_agent.pipeline import confirm, import_extraction, import_table, mapping_from_proposal, population, split

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
EXAMPLE = ("Programmänderungen müssen vor der Produktivsetzung durch einen zum jeweiligen Zeitpunkt "
           "berechtigten Senior-Mitarbeitenden geprüft und genehmigt worden sein.")
FILE_TYPES = sorted({*TABLE_SUFFIXES, *[s.lstrip(".") for s in DOCUMENT_SUFFIXES]})
ZONES = ["Europe/Zurich", "UTC", "Europe/Berlin", "Europe/London", "America/New_York", "Asia/Singapore"]
STATUS_LABELS = {OK: "Kriterien erfüllt", EXCEPTION: "Ausnahme", OPEN: "Offen", OUTSIDE: "Ausserhalb Scope"}
STATUS_ICONS = {OK: "🟢", EXCEPTION: "🔴", OPEN: "🟡", OUTSIDE: "⚪"}
STEPS = ["Kontrolle beschreiben", "Stichprobe und Nachweise hochladen", "Nachweise erkennen und zuordnen",
         "Verknüpfung prüfen und starten", "Ergebnis und Review"]
CSS = """
<style>
.block-container {padding-top: 3.6rem; max-width: 1400px;}
h1, h2, h3 {letter-spacing: -0.01em;}
.evia-hero {display: flex; gap: 1.1rem; align-items: center; padding: 1.3rem 1.5rem; margin-bottom: 1.2rem;
  border-radius: 14px; background: linear-gradient(120deg, #0F2A4A 0%, #1E5BB8 100%); color: #fff;}
.evia-logo {flex: 0 0 auto; width: 58px; height: 58px; border-radius: 14px; box-shadow: 0 0 0 2px rgba(255,255,255,.25);}
.evia-hero h1 {color: #fff; font-size: 1.75rem; margin: 0; padding: 0; line-height: 1.25;}
.evia-hero p {margin: .35rem 0 0; color: rgba(255,255,255,.85); font-size: .95rem; max-width: 900px;}
.evia-step {display: flex; align-items: center; gap: .7rem; margin: 2.2rem 0 .6rem; padding-bottom: .5rem;
  border-bottom: 1px solid rgba(30,91,184,.18);}
.evia-step .num {flex: 0 0 auto; width: 32px; height: 32px; border-radius: 50%; background: #1E5BB8; color: #fff;
  display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: .95rem;}
.evia-step .title {font-size: 1.3rem; font-weight: 650; color: inherit;}
.evia-flow {list-style: none; padding: 0; margin: .3rem 0 1rem;}
.evia-flow li {display: flex; align-items: center; gap: .55rem; padding: .3rem 0; font-size: .9rem; opacity: .55;}
.evia-flow li .dot {width: 22px; height: 22px; border-radius: 50%; border: 2px solid #1E5BB8; display: flex;
  align-items: center; justify-content: center; font-size: .72rem; font-weight: 700; color: #1E5BB8;}
.evia-flow li.done, .evia-flow li.now {opacity: 1;}
.evia-flow li.done .dot {background: #1E5BB8; color: #fff;}
.evia-flow li.now {font-weight: 650;}
.evia-flow li.now .dot {box-shadow: 0 0 0 4px rgba(30,91,184,.18);}
[data-testid="stMetric"] {background: rgba(30,91,184,.04);}
</style>
"""

st.set_page_config(page_title="EVIA · Evidence Valuation Intelligence Agent", page_icon=str(ROOT / "assets" / "icon.png"), layout="wide")
ss = st.session_state
ss.setdefault("analysis", {})
ss.setdefault("spec_version", 0)
st.markdown(CSS, unsafe_allow_html=True)


def confirm_gate(key, text, button_label, hint=""):
    """Deutlich sichtbare Bestätigung: oranger Kasten mit Button, danach grüner Haken."""
    if ss.get(key):
        c1, c2 = st.columns([6, 1], vertical_alignment="center")
        c1.success("✅ **Bestätigt:** " + text)
        if c2.button("Zurücknehmen", key=key + "_undo"):
            ss[key] = False
            st.rerun()
        return True
    with st.container(border=True):
        st.warning("**Bestätigung erforderlich**  \n" + text + (f"  \n_{hint}_" if hint else ""))
        if st.button("✔ " + button_label, type="primary", key=key + "_btn"):
            ss[key] = True
            st.rerun()
    return False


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


@st.cache_data(show_spinner=False, max_entries=64)
def cached_lookup_tables(name, raw):
    return lookup_tables(name, raw)


def table_text(t, limit=80):
    """Reference table as text for the language model (header plus the first rows)."""
    rows = [" | ".join(t["columns"])] + [" | ".join(text_value(r.get(c)) for c in t["columns"]) for r in t["rows"][:limit]]
    more = f"\n… {len(t['rows']) - limit} weitere Zeilen" if len(t["rows"]) > limit else ""
    return f"Tabelle «{t['name']}» ({len(t['rows'])} Zeilen):\n" + "\n".join(rows) + more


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
    st.markdown("**Ablauf**")
    flow_box = st.empty()
    if st.button("Neue Prüfung (alles zurücksetzen)"):
        for k in list(ss.keys()):
            if k != "api_key":
                del ss[k]
        st.rerun()

llm = GeminiJSON(api_key, model) if api_key.strip() else None


def step(n):
    """Step heading in the page and progress in the sidebar (earlier steps done, this one current)."""
    st.markdown(f'<div class="evia-step"><span class="num">{n}</span><span class="title">{STEPS[n - 1]}</span></div>',
                unsafe_allow_html=True)
    items = "".join(f'<li class="{"done" if i < n else "now" if i == n else ""}"><span class="dot">{"✓" if i < n else i}</span>{t}</li>'
                    for i, t in enumerate(STEPS, 1))
    flow_box.markdown(f'<ul class="evia-flow">{items}</ul>', unsafe_allow_html=True)


LOGO = base64.b64encode((ROOT / "assets" / "icon.png").read_bytes()).decode()
st.markdown(f'<div class="evia-hero"><img class="evia-logo" src="data:image/png;base64,{LOGO}" alt="EVIA"><div><h1>EVIA – Evidence Valuation Intelligence Agent</h1>'
            "<p>Der Agent übersetzt eine Kontrollbeschreibung in Prüfkriterien, liest Kundennachweise jedes Formats, "
            "verknüpft sie mit der Stichprobe und zeigt je Position kurz, was erfüllt, offen oder eine Ausnahme ist.</p></div></div>",
            unsafe_allow_html=True)

# ------------------------------------------------------------------ 1. control
step(1)
description = st.text_area("Kontrollbeschreibung und Prüfanforderungen (natürliche Sprache)", key="description",
                           height=110, placeholder=EXAMPLE)
reference_uploads = st.file_uploader("Richtlinie, Standard oder Referenztabelle zur Kontrolle (optional, z.B. Fristen je Priorität, "
                                     "Mapping-Matrix, Berechnungstabellen)",
                                     type=["pdf", "txt", "md", "docx", "xlsx", "csv"], accept_multiple_files=True, key="reference_docs")
reference = ""
ref_tables = []
for ref_file in reference_uploads or []:
    try:
        if suffix(ref_file.name) in TABLE_SUFFIXES:
            tables_ = cached_lookup_tables(ref_file.name, ref_file.getvalue())
            ref_tables += tables_
            lines = [table_text(t) for t in tables_]
        else:
            lines = [t for _, t in document_text(ref_file.name, ref_file.getvalue())]
    except Exception:
        lines = []
    if lines:
        reference += f"\n--- {ref_file.name} ---\n" + "\n".join(lines)
    else:
        st.warning(f"{ref_file.name}: kein lesbarer Text (Scan?). Inhalt bitte in die Beschreibung übernehmen.")
propose_clicked = st.button("Prüfkriterien vorschlagen", type="primary", disabled=not (description.strip() and llm))
if propose_clicked:
    with st.spinner("KI leitet Prüfkriterien aus der Beschreibung ab …"):
        try:
            ss["spec"] = propose_control(llm, description, reference=reference)
            ss["spec_for"] = sha(description.strip().encode())
            ss["spec_version"] += 1
        except Exception as exc:
            st.error("Vorschlag nicht möglich: " + (describe_api_error(exc) if not isinstance(exc, ValueError) else str(exc)))

spec = ss.get("spec")
if not spec:
    st.info("Beschreibe die Kontrolle und lass dir Prüfkriterien vorschlagen.")
    st.stop()
if ss.get("spec_for") != sha(description.strip().encode()):
    st.warning("Die Beschreibung wurde nach dem Vorschlag geändert. Kriterien neu vorschlagen lassen.")

v = ss["spec_version"]
st.markdown(f"**Abgeleiteter Prüfprozess:** {spec.get('process') or 'nicht erkannt'}  \n**Titel:** {spec.get('title', '')}  \n"
            f"**Prüfziel:** {spec.get('objective', '')}")
if spec.get("assumptions"):
    st.markdown("**Annahmen der KI (bitte prüfen):**\n" + "\n".join(f"- {a}" for a in spec["assumptions"]))
    assumptions_key = "assumptions_ok_" + sha(json.dumps(spec["assumptions"], ensure_ascii=False).encode())[:16]
    if not confirm_gate(assumptions_key, "Ich habe die Annahmen der KI geprüft und sie stimmen.", "Annahmen bestätigen",
                        hint="Falls eine Annahme nicht stimmt: unten «Vorschlag in Worten korrigieren»."):
        with st.expander("Vorschlag in Worten korrigieren"):
            fb = st.text_area("Was soll die KI anders interpretieren?", key=f"feedback_a_{ss['spec_version']}")
            if st.button("Vorschlag überarbeiten", key="rework_assumptions", disabled=not (fb.strip() and llm)):
                with st.spinner("KI überarbeitet den Vorschlag …"):
                    try:
                        ss["spec"] = propose_control(llm, description, fb, spec, reference=reference)
                        ss["spec_version"] += 1
                        st.rerun()
                    except Exception as exc:
                        st.error("Überarbeitung nicht möglich: " + (describe_api_error(exc) if not isinstance(exc, ValueError) else str(exc)))
        st.stop()

field_names = [f for f in spec.get("fields", {})]
refs = [""] + [f"evidence.{f}" for f in ["user_id", "system", "reference_id", *[f for f in field_names if f not in {"user_id", "system", "reference_id"}]]] + [f"sample.{f}" for f in SAMPLE_TYPES]

UNITS = {"hours": "h", "days": "T", "workdays": "AT"}


def format_deadlines(deadlines):
    if not isinstance(deadlines, dict):
        return ""
    return "; ".join(f"{k}: {n:g} {UNITS.get(u, u)}" for k, d in deadlines.items() if isinstance(d, dict) for u, n in d.items())


def parse_deadlines(text):
    """«P1: 4 h; P3: 3 AT» → {"P1": {"hours": 4}, "P3": {"workdays": 3}}. Unreadable entries are kept as invalid values."""
    result = {}
    for part in str(text).split(";"):
        m = re.match(r"\s*([^:]+?)\s*:\s*([\d.,]+)\s*(h|std|stunden|t|tage|kt|at|arbeitstage)?\s*$", part, re.I)
        if not m:
            if part.strip():
                result[part.strip()] = {"unklar": part.strip()}
            continue
        unit = {"h": "hours", "std": "hours", "stunden": "hours", "t": "days", "tage": "days", "kt": "days",
                "at": "workdays", "arbeitstage": "workdays"}.get((m.group(3) or "h").lower())
        result[m.group(1)] = {unit: float(m.group(2).replace(",", "."))}
    return result


st.markdown("**Vorgeschlagene Prüfkriterien** – aktivieren, korrigieren oder ergänzen")
rule_rows = []
for r in spec.get("rules", []):
    value = r.get("value", "")
    rule_rows.append({"aktiv": r.get("active", True), "id": r.get("id", ""), "Prüfkriterium": r.get("label", ""),
                      "op": r.get("op", ""), "Feld": r.get("left", ""), "Vergleichsfeld": r.get("right", ""),
                      "Konstante": json.dumps(value, ensure_ascii=False) if value != "" else "",
                      "Zeitpunkt": r.get("at", ""), "Rollen": ", ".join(r.get("roles", [])),
                      "Max. Stunden": r.get("max"), "Kategorie": r.get("by", ""),
                      "Fristen": format_deadlines(r.get("deadlines")), "Bedingung": r.get("when", ""),
                      "Formel / Nachschlagen": r.get("expr", "") if r.get("op") == "calc" else json.dumps(
                          {k: r[k] for k in ["keys", "result"] if k in r}, ensure_ascii=False) if r.get("op") == "lookup" else "",
                      "Herleitung": r.get("source_text", "")})
rules_df = st.data_editor(
    pd.DataFrame(rule_rows, columns=["aktiv", "id", "Prüfkriterium", "op", "Feld", "Vergleichsfeld", "Konstante", "Zeitpunkt", "Rollen", "Max. Stunden", "Kategorie", "Fristen", "Bedingung", "Formel / Nachschlagen", "Herleitung"]),
    key=f"rules_{v}", num_rows="dynamic", hide_index=True, width="stretch",
    column_config={
        "aktiv": st.column_config.CheckboxColumn(default=True),
        "op": st.column_config.SelectboxColumn("Operator", options=sorted(OPS), help="; ".join(f"{k}: {v}" for k, v in OP_LABELS.items())),
        "Feld": st.column_config.SelectboxColumn(options=refs), "Vergleichsfeld": st.column_config.SelectboxColumn(options=refs),
        "Zeitpunkt": st.column_config.SelectboxColumn(options=refs, help="Nur für authorized_at"),
        "Konstante": st.column_config.TextColumn(help="JSON-Wert, z.B. true, \"disabled\" oder [\"A\",\"B\"]"),
        "Rollen": st.column_config.TextColumn(help="Nur für authorized_at; kommagetrennte Rollenbegriffe"),
        "Kategorie": st.column_config.SelectboxColumn(options=refs, help="Nur für within_deadline: Feld mit der Kategorie, z.B. Priorität"),
        "Fristen": st.column_config.TextColumn(help="Nur für within_deadline, z.B. P1: 4 h; P2: 24 h; P3: 3 AT; P4: 5 AT (h = Stunden, T = Kalendertage, AT = Arbeitstage)"),
        "Bedingung": st.column_config.TextColumn(help="Optional: Regel gilt nur, wenn die Bedingung zutrifft, z.B. override == 'J'"),
        "Formel / Nachschlagen": st.column_config.TextColumn(help="calc: Formel, z.B. days(inception, stichtag) / days(inception, expiry); "
                                                                   "lookup: {\"keys\": {\"Spalte\": \"evidence.feld\"}, \"result\": \"Spalte\"}"),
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
    require_tz = st.checkbox("Zeitangaben müssen eine Zeitzone enthalten (sonst offen statt angenommen)",
                             value=spec.get("require_timezone") is True, key=f"reqtz_{v}")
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
                ss["spec"] = propose_control(llm, description, feedback, spec, reference=reference)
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
        if row.get("Kategorie"):
            rule["by"] = row["Kategorie"]
        if str(row.get("Fristen", "")).strip():
            rule["deadlines"] = parse_deadlines(row["Fristen"])
        if str(row.get("Bedingung", "")).strip():
            rule["when"] = str(row["Bedingung"]).strip()
        formula_text = str(row.get("Formel / Nachschlagen", "")).strip()
        if formula_text and rule["op"] == "calc":
            rule["expr"] = formula_text
        elif formula_text and rule["op"] == "lookup":
            try:
                rule.update({k: v for k, v in json.loads(formula_text).items() if k in {"keys", "result"}})
            except (json.JSONDecodeError, AttributeError):
                rule["keys"] = formula_text  # stays visible as a manual check with the reason
        if row.get("Herleitung"):
            rule["source_text"] = row["Herleitung"]
        original = next((r for r in spec.get("rules", []) if r.get("id") == rule["id"]), {})
        for keep in ["min", "missing", "granularity", "on_failure", "defer_failure_until", "table", "tolerance"]:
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
            "match_fields": match_fields, "timezone": control_zone, "require_timezone": require_tz, "system": control_system.strip(),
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
criteria_ok = confirm_gate("criteria_ok_" + control.digest()[:16], "Ich habe die Interpretation geprüft und die Prüfkriterien stimmen.", "Prüfkriterien bestätigen")

# ------------------------------------------------------------------ 2. uploads
step(2)
u1, u2 = st.columns(2)
with u1:
    sample_upload = st.file_uploader("Interne Stichprobe (CSV oder Excel)", type=["csv", "xlsx"], key="samples")
with u2:
    customer_uploads = st.file_uploader("Kundennachweise (Excel, CSV, PDF, Screenshots, Text)",
                                        type=FILE_TYPES, accept_multiple_files=True, key="customers")
context_uploads = st.file_uploader("Weitere Unterlagen (z.B. Population, Berechtigungsliste, Richtlinien)", type=FILE_TYPES,
                                   accept_multiple_files=True, key="contexts")

if not criteria_ok:
    st.info("Bitte zuerst die Prüfkriterien bestätigen.")
    st.stop()
if not sample_upload or not customer_uploads:
    st.info("Bitte Stichprobe und mindestens einen Kundennachweis hochladen.")
    st.stop()
customer_files = [(f.name, f.getvalue()) for f in customer_uploads]
# Both upload fields are treated alike: tables (e.g. population, authorization list) are recognised like
# customer evidence; the role of each file is detected automatically. Other documents serve as context.
context_files = [(f.name, f.getvalue()) for f in (context_uploads or [])]
customer_files += [(n, r) for n, r in context_files if suffix(n) in TABLE_SUFFIXES and (n, r) not in customer_files]
context_files = [(n, r) for n, r in context_files if suffix(n) not in TABLE_SUFFIXES]
for n_, r_ in customer_files:
    if suffix(n_) in TABLE_SUFFIXES:
        try:
            ref_tables += cached_lookup_tables(n_, r_)
        except Exception:
            pass  # errors of evidence tables are shown with the table itself
if len(customer_files) + len(context_files) > MAX_FILES:
    st.error(f"Maximal {MAX_FILES} Dateien pro Lauf.")
    st.stop()
try:
    sample_raw = sample_upload.getvalue()
    stable = sample_table(sample_raw, sample_upload.name)
except (ValueError, TypeError, KeyError) as exc:
    st.error("Stichprobe nicht lesbar: " + str(exc))
    st.stop()
hint_names = [n for n, _ in customer_files] + [n for n, _ in context_files]
sproposal = propose_sample_mapping(stable, hint_names)
skey = sha(sample_raw + json.dumps(sproposal).encode())[:10]
needed = [k for k in control.match_fields if k != "system"]
with st.expander("Stichprobe: Spaltenzuordnung (automatisch erkannt, bei Bedarf anpassen)",
                 expanded=any(not sproposal.get(k) for k in needed)):
    options = [""] + list(stable.columns)
    show = lambda c: f"{stable.columns[c]}" if c else "– keine Spalte –"
    smap = {}
    for col_, (field, fspec) in zip(st.columns(len(SAMPLE_FIELDS)), SAMPLE_FIELDS.items()):
        hint = {"sample_id": "leer = S01, S02 … nach Reihenfolge", "system": "leer = System nicht abgleichen",
                "user_id": "optional", "event_at": "optional"}.get(field, "Zuordnungsschlüssel")
        smap[field] = col_.selectbox(fspec["label"], options, index=options.index(sproposal.get(field) or ""),
                                     format_func=show, key=f"smap_{field}_{skey}", help=hint)
    system_constant = ""
    if not smap["system"]:
        system_constant = st.text_input("System für alle Positionen (optional; leer = Nachweise nur über "
                                        + ", ".join(SAMPLE_FIELDS[k]["label"] for k in needed) + " zuordnen)",
                                        key=f"ssystem_{skey}")
try:
    samples = load_samples(stable, control, smap, system_constant)
except (ValueError, TypeError, KeyError) as exc:
    st.error("Stichprobe prüfen: " + str(exc))
    st.stop()
sample_raw = sample_raw + json.dumps([smap, system_constant]).encode()
with st.expander(f"Interne Stichprobe · {len(samples)} Positionen"):
    st.dataframe([{"Sample": s_["sample_id"], "Vorgangs-ID": s_["reference_id"], "Benutzer": s_["user_id"],
                   "System": "– (nicht abgeglichen)" if s_["system"] == ANY_SYSTEM else s_["system"],
                   "Zeitpunkt": local_time(s_["event_at"], control.timezone) if s_["event_at"] else "", **s_["_extra"]}
                  for s_ in samples], hide_index=True, width="stretch")

# ------------------------------------------------------------------ 3. recognition & mapping
step(3)
documents_to_read = [(n, r) for n, r in customer_files if "." + suffix(n) in DOCUMENT_SUFFIXES]
tables = [(n, r) for n, r in customer_files if suffix(n) in TABLE_SUFFIXES]
akey = lambda name, raw: sha(raw) + "|" + control.digest()[:16] + "|" + name
pending = [(n, r) for n, r in customer_files if akey(n, r) not in ss["analysis"]]
analyse = st.button("Nachweise mit KI analysieren", type="primary", disabled=not (llm and pending))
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
        st.caption("Wird als Kontext übernommen (keine Regelprüfung).")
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
    if role in {"evidence", "population"}:
        missing = [k for k in control.match_fields if k not in mapping]
        if missing:
            st.error("Verknüpfungsschlüssel nicht zugeordnet: " + ", ".join(missing))
            ready = False
    if role == "roster" and not {"person_id", "role", "valid_from"} <= set(mapping):
        st.error("Für die Berechtigungsliste Person, Rolle und Gültig-ab zuordnen.")
        ready = False
    imports.append((role, records))
    receipts.append(receipt)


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
        st.caption("Wird als Kontext übernommen (keine Regelprüfung).")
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
    imports.append((role, records))
    receipts.append(receipt)


def auto_table(name, raw):
    """Same defaults as the detail view, without widgets: processed in the background."""
    global ready
    analysis = ss["analysis"].get(akey(name, raw), {})
    sheet = cached_sheets(raw)[0] if suffix(name) in {"xlsx", "xlsm"} else None
    all_fields = {**control.fields, **schema_for("roster", control)}
    header = int(analysis.get("header") or cached_header(name, raw, json.dumps(all_fields), sheet, "utf-8-sig"))
    table = cached_table(name, raw, sheet, header, "utf-8-sig")
    proposal = (analysis.get("proposal") if analysis.get("header") == header else None) or heuristic_table_mapping(table, control)
    documents.append(table.document())
    role = proposal["role"]
    if role == "context":
        return
    schema = schema_for(role, control)
    mapping = mapping_from_proposal(proposal, schema, table)
    systems = sorted({s["system"] for s in samples})
    if "system" in schema and "system" not in mapping and len(systems) == 1:
        mapping["system"] = {"constant": systems[0]}
    zone = proposal.get("timezone") if proposal.get("timezone") in ZONES else control.timezone
    options = {"timezone": zone, "timezone_column": proposal.get("timezone_column", ""), "date_order": proposal.get("date_order") or "DMY",
               "decimal_separator": ".", "value_maps": {}}
    for field, spec_f in schema.items():
        col = mapping.get(field, {}).get("column")
        if col and spec_f["type"] in {"enum", "boolean"}:
            allowed = ["true", "false"] if spec_f["type"] == "boolean" else spec_f["values"]
            hints = {"ja": "true", "yes": "true", "1": "true", "x": "true", "nein": "false", "no": "false", "0": "false"}
            options["value_maps"][field] = {v: (v if v in allowed else hints.get(v.casefold(), "")) for v in
                                            {text_value(r.get(col)) for r in table.rows if text_value(r.get(col))}}
    records, receipt = import_table(table, role, mapping, options, control)
    if role in {"evidence", "population"} and any(k not in mapping for k in control.match_fields):
        problems.append(f"{name}: Verknüpfungsschlüssel nicht erkannt ({', '.join(k for k in control.match_fields if k not in mapping)}).")
        ready = False
    if role == "roster" and not {"person_id", "role", "valid_from"} <= set(mapping):
        problems.append(f"{name}: Person, Rolle oder Gültig-ab der Berechtigungsliste nicht erkannt.")
        ready = False
    imports.append((role, records))
    receipts.append(receipt)


def auto_document(name, raw):
    global ready
    analysis = ss["analysis"].get(akey(name, raw))
    documents.append(ingest(name, raw))
    if not analysis:
        ready = False
        return
    if analysis.get("error"):
        problems.append(f"{name}: Erkennung fehlgeschlagen ({analysis['error']}).")
        ready = False
        return
    ex = analysis["extraction"]
    if ex["role"] == "context" or not ex["records"]:
        if not ex["records"] and ex["role"] != "context":
            problems.append(f"{name}: keine Datensätze erkannt, wird nur als Kontext verwendet.")
        return
    records, receipt, _ = import_extraction(name, raw, ex, ex["role"], control, {"timezone": control.timezone, "date_order": "DMY"})
    imports.append((ex["role"], records))
    receipts.append(receipt)


problems = []
example_box = st.container()
details = st.toggle(f"Alle {len(customer_files)} Dateien einzeln anzeigen", key="details_view")
for name, raw in customer_files:
    try:
        if details:
            status = "🤖" if akey(name, raw) in ss["analysis"] else "·"
            with st.expander(f"{status} {name}", expanded=False):
                if suffix(name) in TABLE_SUFFIXES:
                    table_section(name, raw)
                else:
                    document_section(name, raw)
        elif suffix(name) in TABLE_SUFFIXES:
            auto_table(name, raw)
        else:
            auto_document(name, raw)
    except Exception as exc:
        ready = False
        problems.append(f"{name}: {type(exc).__name__}: {exc}")
for problem in problems:
    st.warning(problem)

input_errors = []
for name, raw in context_files:
    try:
        documents.append(ingest(name, raw))
    except Exception as exc:
        input_errors.append(f"{name}: {type(exc).__name__}: {exc}")
for err in input_errors:
    st.error("Kontextdatei nicht lesbar: " + err)

if not ready:
    with example_box:
        with st.container(border=True):
            n_tab, n_doc = len(tables), len(documents_to_read)
            st.markdown(f"**{len(customer_files)} Nachweise hochgeladen** · {n_tab} Tabellen, {n_doc} PDF/Bild/Textdokumente")
            if pending:
                st.info("Noch nicht analysiert. «Nachweise mit KI analysieren» klicken: alle Dateien werden im Hintergrund "
                        "verarbeitet, danach erscheint hier ein Beispiel zur einmaligen Bestätigung.")
            else:
                st.warning("Einzelne Dateien konnten nicht verarbeitet werden (Hinweise unten). Datei ersetzen oder in der Detailansicht anpassen.")
    st.stop()

records, roster = split(imports)
pop_records = population(imports)
files_by_name = dict(customer_files)
context_names = [n for n, _ in context_files] + [r["file"] for r in receipts if r.get("role") == "context"]


def kv(rows):
    rows = [[k, local_time(v, control.timezone) + " (Ortszeit)" if isinstance(v, str) and len(v) >= 20 and v[4] == "-" and v[10] == "T" else v] for k, v in rows]
    st.dataframe(pd.DataFrame(rows, columns=["Feld", "Wert"]), hide_index=True, width="stretch")


def merge_rows(rows, control):
    """All evidence rows of one sample combined for display (e.g. job screenshot + ticket screenshot)."""
    if not rows:
        return None
    merged = {"_source": rows[0]["_source"], "_sources": [r["_source"] for r in rows], "_errors": {}, "_precision": {},
              "_alias": {}, "_conflicts": []}
    checked = control.checked_fields()
    for r in rows:
        for k, v in r.items():
            if k.startswith("_"):
                continue
            if v is not None and merged.get(k) is not None:
                kind = control.fields.get(k, {}).get("type", "text")
                if not values_agree(merged[k], v, kind, control.id_case_sensitive) and k in checked:
                    merged["_conflicts"].append(k)
                continue  # same meaning or not used by any criterion: keep the first value
            if v is not None or k not in merged:
                merged[k] = v if v is not None else merged.get(k)
                if k in r.get("_precision", {}):
                    merged["_precision"][k] = r["_precision"][k]
        merged["_errors"].update(r.get("_errors", {}))
        merged["_alias"].update(r.get("_alias") or {})
    return merged


with example_box.container(border=True):
    st.markdown("#### Beispiel zur Bestätigung: Stichprobe ↔ Nachweis ↔ Weitere Unterlagen")
    st.caption("Die Logik dieses einen Beispiels (Zuordnung, Erkennung, Verknüpfung) wird identisch auf alle "
               f"{len(samples)} Stichprobenpositionen angewendet. Bestätigung genügt einmal.")
    proposed = pick_example(control, samples, records, pop_records)
    ids = [s["sample_id"] for s in samples]
    example_id = st.selectbox("Beispiel", ids, index=ids.index(proposed) if proposed in ids else 0,
                              help="Vom Agenten vorgeschlagen; ein anderes Sample kann gewählt werden.", key="example_" + control.digest()[:8])
    sample = next(s for s in samples if s["sample_id"] == example_id)
    ev_link = Linker(control, records).link(sample)
    pop_link = Linker(control, pop_records).link(sample) if pop_records is not None else None
    ev_row = merge_rows(ev_link["matches"], control)
    pop_row = pop_link["matches"][0] if pop_link and len(pop_link["matches"]) == 1 else None
    x1, x2, x3 = st.columns(3)
    with x1:
        st.markdown("**① Stichprobe (intern)**")
        st.caption(sample["sample_ref"])
        kv([[SAMPLE_FIELDS[k]["label"], sample[k]] for k in ["sample_id", "reference_id", "user_id", "system", "event_at"]
            if sample.get(k) and sample[k] != ANY_SYSTEM] + [[k, v] for k, v in sample.get("_extra", {}).items()])
    with x2:
        st.markdown("**② Nachweis (Kunde)**")
        if ev_row:
            st.caption("; ".join(src["name"] + " / " + src["locator"] for src in ev_row["_sources"]))
            if ev_row["_conflicts"]:
                st.warning("Widersprüchliche Angaben in: " + ", ".join(ev_row["_conflicts"]))
            alias = ev_row.get("_alias") or {}
            kv([[k, (text_value(v) + (f" ({alias[k]})" if k in alias else "")) if v is not None else ("⚠ " + ev_row["_errors"][k] if k in ev_row["_errors"] else "")]
                for k, v in ev_row.items() if not k.startswith("_") and (v is not None or k in ev_row["_errors"])])
            filled = fill_from_sample({k: v for k, v in ev_row.items() if not k.startswith("_") or k in {"_errors", "_precision"}}, sample, control)
            if filled.get("_from_sample"):
                st.caption("Nicht im Nachweis, aus der Stichprobe übernommen: " + ", ".join(
                    f"{f} = {text_value(filled[f])} (Spalte «{c}»)" for f, c in filled["_from_sample"].items()))
        else:
            st.warning(link_summary(ev_link) + ". Bitte ein anderes Beispiel wählen.")
    with x3:
        st.markdown("**③ Weitere Unterlagen**")
        shown = False
        for rule in [r for r in control.rules if r["op"] == "authorized_at"]:
            shown = True
            if roster is None:
                if rule.get("when"):
                    st.caption(f"Berechtigungsliste: nur nötig, wenn {rule['when']}.")
                else:
                    st.warning("Berechtigungsliste: nicht hochgeladen.")
                continue
            if not ev_row:
                continue
            check = evaluate_authorization(rule, control, sample, ev_row, roster)
            person = text_value(check.get("left"))
            keys_ = person_keys(rule["left"], sample, ev_row, control.id_case_sensitive)
            rows_ = [r for r in roster if roster_keys(r, control.id_case_sensitive) & keys_]
            if rows_:
                st.caption(f"Berechtigungsliste · {person} · {rows_[0]['_source']['name']}")
                st.dataframe(pd.DataFrame([{"Rolle": text_value(r.get("role")),
                                            "gültig ab": local_time(r["valid_from"], control.timezone)[:10] if r.get("valid_from") else "",
                                            "gültig bis": local_time(r["valid_to"], control.timezone)[:10] if r.get("valid_to") else "offen"}
                                           for r in rows_]), hide_index=True, width="stretch")
                at = local_time(check["right"], control.timezone)[:16] if check.get("right") else "–"
                if check["status"] == OK:
                    st.success(f"Am {at} berechtigt ({rule['label']}).")
                elif check["status"] == EXCEPTION:
                    st.error(check.get("short") or f"Am {at} nicht berechtigt.")
                else:
                    st.warning(check.get("reason") or "Berechtigung unklar.")
            else:
                st.warning(f"Berechtigungsliste: {person or 'Person'} nicht gefunden.")
        if pop_records is not None:
            shown = True
            if pop_row:
                st.caption("Population · " + pop_row["_source"]["name"] + " / " + pop_row["_source"]["locator"])
                kv([[k, text_value(v)] for k, v in pop_row.items() if not k.startswith("_") and text_value(v)])
            else:
                st.warning("Population: " + population_note(pop_link))
        if context_names:
            shown = True
            st.caption("Als Kontext berücksichtigt: " + ", ".join(context_names))
        used_tables = [r for r in control.rules if r["op"] in {"lookup", "calc"}]
        if used_tables and ref_tables:
            shown = True
            st.caption("Referenztabellen für Soll-Werte und Nachrechnung: " + ", ".join(dict.fromkeys(t["name"].split(" / ")[0] for t in ref_tables)))
        if not shown:
            st.info("Keine weiteren Unterlagen hochgeladen.")
    keyrows = []
    for k in [k for k in control.match_fields if not (k == "system" and sample.get("system") == ANY_SYSTEM)]:
        a = text_value(sample.get(k))
        b = text_value(pop_row.get(k)) if pop_row else ""
        c_ = text_value(ev_row.get(k)) if ev_row else ""
        same = lambda u, w: identity(u, control.id_case_sensitive) == identity(w, control.id_case_sensitive)
        keyrow = {"Schlüssel": k, "① Stichprobe": a, "② Nachweis": c_ or "–"}
        if pop_records is not None:
            keyrow["③ Population"] = b or "–"
        keyrow["Übereinstimmung"] = "✓" if c_ and same(a, c_) and (pop_records is None or (b and same(a, b))) else "✗"
        keyrows.append(keyrow)
    st.markdown("**Verknüpfung über die Schlüssel**")
    st.dataframe(keyrows, hide_index=True, width="stretch")
    originals = [src["name"] for src in (ev_row or {}).get("_sources", [])
                 if src["name"] in files_by_name and ("." + suffix(src["name"]) in IMAGE_SUFFIXES or suffix(src["name"]) == "pdf")]
    for name_ in list(dict.fromkeys(originals))[:3]:
        st.image(cached_preview(name_, files_by_name[name_], 1), caption=f"Original des Nachweises: {name_}", width=760)
    example_ok = bool(ev_row) and confirm_gate(
        "example_ok_" + sha(json.dumps([control.digest(), sha(sample_raw), receipts], sort_keys=True, default=str).encode())[:16],
        f"Am Beispiel {example_id} geprüft: Stichprobe, Nachweis und weitere Unterlagen sind korrekt verknüpft und die erkannten Werte stimmen "
        "mit dem Original überein. Gleiche Logik für alle Nachweise übernehmen.",
        "Beispiel bestätigen")

# ------------------------------------------------------------------ 4. linking & start
step(4)
preview, unlinked = link_preview(control, samples, records, pop_records)
counts = Counter("ok" if p["Hinweis"] == "Genau ein Treffer" or p["Hinweis"].endswith("verschiedenen Dateien (zusammengeführt)") else "none" if not p["Treffer"] else "check" for p in preview)
m1, m2, m3, m4 = st.columns(4)
m1.metric("Eindeutig verknüpft", counts["ok"], border=True)
m2.metric("Mehrere / zu klären", counts["check"], border=True)
m3.metric("Ohne Nachweis", counts["none"], border=True)
m4.metric("Nachweiszeilen ohne Sample", f"{unlinked:,}".replace(",", "'"), border=True)
st.dataframe(preview, hide_index=True, width="stretch")
st.caption(f"{len(records):,} vereinheitlichte Nachweiszeilen vollständig berücksichtigt".replace(",", "'") +
           (f" · Berechtigungsliste: {len(roster)} Zeilen" if roster is not None else "") +
           ". Fehlende, mehrdeutige oder widersprüchliche Treffer bleiben in der Prüfung offen.")
auth_rules = [r for r in control.rules if r["op"] == "authorized_at"]
if auth_rules and roster is None:
    conditional = all(r.get("when") for r in auth_rules)
    (st.warning if conditional else st.error)(
        "Keine Berechtigungsliste hochgeladen bzw. zugeordnet: Das Kriterium «zum Zeitpunkt berechtigt» bleibt "
        + ("bei den Positionen offen, für die es gilt (" + "; ".join(r["when"] for r in auth_rules) + ")" if conditional else "bei allen Samples offen")
        + ". Liste mit Person, Rolle, gültig ab/bis unter «Weitere Unterlagen» hochladen. Ist sie schon hochgeladen, in Schritt 3 "
        "«Alle Dateien einzeln anzeigen» öffnen und bei der Datei die Rolle «Berechtigungsliste» wählen.")
needed_cols = sorted({c for r in control.rules if r["op"] == "lookup" for c in [*r["keys"], r.get("result", "")] if c})
if needed_cols and not ref_tables:
    st.warning("Für die Soll-Werte (Nachschlagen) ist keine Referenztabelle hochgeladen. Tabelle (z.B. Richtlinie als Excel) in Schritt 1 "
               "oder unter «Weitere Unterlagen» hochladen; sonst bleiben diese Kriterien offen.")
reviewer = st.text_input("Name der prüfenden Person", key="reviewer")
fingerprint = sha(json.dumps({"c": control.digest(), "s": sha(sample_raw), "r": receipts}, sort_keys=True, default=str).encode())[:16]
if not example_ok:
    st.info("Bitte oben das Beispiel bestätigen.")
start = st.button("Prüfung starten", type="primary", disabled=not (example_ok and reviewer.strip() and llm),
                  help="Die bestätigten Daten werden an Gemini gesendet. Je nach API-Tarif können Kosten entstehen.")
if start:
    try:
        confirmed = [{**r, "confirmation": f"Am Beispiel {example_id} bestätigt (Stichprobe/Population/Nachweis)"} for r in receipts]
        case = FlexibleCase(control, samples, documents, records, confirm(confirmed, reviewer), input_errors,
                            roster=roster, population=pop_records, tables=ref_tables)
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
step(5)
if case.agent_error:
    st.warning(case.agent_error + " Die regelbasierten Ergebnisse sind davon nicht betroffen und separat zu beurteilen.")
else:
    st.success("Prüflauf abgeschlossen. Begründungen und Nachforderung fachlich prüfen.")
counts = Counter(f["status"] for f in case.findings)
for col, status in zip(st.columns(4), [OK, EXCEPTION, OPEN, OUTSIDE]):
    col.metric(f"{STATUS_ICONS[status]} {STATUS_LABELS[status]}", counts[status], border=True)
st.caption(f"Automatische Bearbeitung: {case.analysis_seconds:.1f} s; menschliche Bestätigungen und Review nicht enthalten.")
tabs = st.tabs(["Ergebnisse je Stichprobe", "Nachforderung (E-Mail)", "Review und Export", "Ablaufprotokoll"])
with tabs[0]:
    st.markdown("**Zusammenfassung**")
    st.markdown(overview(case.findings, control))
    st.dataframe([{"Sample": f["sample_id"], "Vorgang": f["reference_id"] or f["user_id"], "Status": f'{STATUS_ICONS.get(f["status"], "")} {STATUS_LABELS.get(f["status"], f["status"])}',
                   "Begründung": f.get("summary", f["reason"]),
                   "Nachweis": "; ".join(dict.fromkeys(s["name"] for s in f["sources"]))} for f in case.findings],
                 hide_index=True, width="stretch",
                 column_config={"Begründung": st.column_config.TextColumn(width="large")})
    with st.expander("Ergänzende Einschätzung der KI (ungeprüft)"):
        st.markdown(case.narrative or "–")
with tabs[1]:
    st.caption("Entwurf, wird nicht automatisch versandt. Text anpassen, dann als Outlook-Entwurf öffnen.")
    to = st.text_input("Empfänger (optional)", key="mail_to")
    subject = st.text_input("Betreff", value=getattr(case, "request_subject", "Rückfragen Prüfnachweise"), key="mail_subject")
    body = st.text_area("Text", value=case.request, height=420, key="mail_body_" + case.run_id[:8])
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["Subject"], msg["To"], msg["X-Unsent"] = subject, to, "1"
    msg.set_content(body)
    m1, m2 = st.columns(2)
    m1.download_button("In Outlook öffnen (.eml herunterladen)", bytes(msg), file_name="Nachforderung.eml", mime="message/rfc822",
                       help="Datei doppelklicken: Outlook öffnet einen neuen, bearbeitbaren Entwurf.")
    from urllib.parse import quote
    mailto = f"mailto:{quote(to)}?subject={quote(subject)}&body={quote(body)}"
    if len(mailto) < 1900:
        m2.link_button("Im Standard-Mailprogramm öffnen", mailto)
with tabs[2]:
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
    d1, d2 = st.columns(2)
    d1.download_button("Arbeitspapier herunterladen (PDF)", workpaper_pdf(case), type="primary", width="stretch",
                       file_name=f"EVIA_Arbeitspapier_{case.run_id[:8]}.pdf", mime="application/pdf")
    d2.download_button("Rohdaten für die Ablage (ZIP)", export_zip(case), width="stretch",
                       file_name=f"EVIA_{case.run_id[:8]}.zip", mime="application/zip",
                       help="PDF plus Importprotokoll, Einzelregeln, normalisierte Nachweise und Ablaufprotokoll als CSV/JSON.")
with tabs[3]:
    st.dataframe(case.events, hide_index=True, width="stretch")
