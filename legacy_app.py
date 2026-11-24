"""Start: python -m streamlit run app.py"""
from __future__ import annotations

import asyncio
import os
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv
from audit_agent.core import AuditCase, Control, load_samples, ingest, load_demo, OK, OPEN, EXCEPTION, OUTSIDE, MAX_FILES
from audit_agent.agent import run_adk, run_offline
from audit_agent.connection import describe_api_error, probe_connection
from audit_agent.report import export_zip

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")
st.set_page_config(page_title="ITGC Evidence Agent", page_icon="🔎", layout="wide")
st.title("ITGC Evidence Agent")
st.caption("DIP · Gruppe 2 · Lehrprototyp mit synthetischen Daten")
st.info("Evidenzen vorstrukturieren, Fristen prüfen und offene Punkte dokumentieren. Die abschliessende Beurteilung liegt beim Audit-Team.")

with st.sidebar:
    st.header("Prüflauf")
    source = st.radio("Datenquelle", ["Synthetische Demo", "Eigene synthetische Testdaten"])
    mode = st.radio("Ausführung", ["Regelbasierte Vorprüfung", "KI-Agent mit Google ADK"])
    model = st.text_input("Gemini-Modell-ID", os.getenv("GEMINI_MODEL", "gemini-flash-latest"),
                          help="Verfügbare Modell-ID aus eurem Google-AI-Studio-Projekt. Für die Präsentation nach Möglichkeit einen festen Modellstand verwenden.")
    server_api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if server_api_key:
        api_key = server_api_key
        st.caption("Gemini-Zugang ist auf dem App-Server hinterlegt.")
    else:
        api_key = st.text_input("Gemini-API-Schlüssel", type="password")
    consent = st.checkbox("Ich verwende nur synthetische Daten und erlaube deren Übertragung an die Gemini-API.") if mode.startswith("KI") else False
    st.caption("API-Schlüssel werden an die Gemini-API übermittelt und nicht in Ergebnisdateien exportiert. Keine echten Mandatsdaten verwenden.")
    st.caption("Cloud-Fassung 23.11.2026 · mit Verbindungsdiagnose")
    if mode.startswith("KI"):
        st.caption("Verbindungstest: sendet nur 'Antworte nur mit OK.', keine Evidenzen. Verbraucht API-Kontingent; je nach Tarif können Kosten entstehen.")
        if st.button("KI-Verbindung testen", key="probe_connection", disabled=not (api_key.strip() and model.strip())):
            with st.spinner("Einfachen Gemini-Aufruf testen …"):
                probe = probe_connection(model, api_key)
            st.code(probe["model"], language=None)
            if probe["ok"]:
                st.success(probe["message"])
            else:
                st.error(probe["message"])

try:
    if source == "Synthetische Demo":
        candidate = load_demo(ROOT / "data" / "demo")
    else:
        st.subheader("Testdaten hochladen")
        st.caption("Kontrolle als JSON, Stichprobe als CSV, Evidenzen als CSV/TXT/MD/PDF/XLSX. Vorlagen stehen im Ordner data/demo. Maximale Dateigrösse: 5 MiB, maximal 20 Dateien.")
        config_file = st.file_uploader("control.json", type=["json"], key="control")
        sample_file = st.file_uploader("samples.csv", type=["csv"], key="samples")
        evidence_files = st.file_uploader("Evidenzdateien", type=["csv", "txt", "md", "pdf", "xlsx"], accept_multiple_files=True)
        if not config_file or not sample_file or not evidence_files:
            st.warning("Bitte Kontrolle, Stichprobe und mindestens eine Evidenzdatei hochladen.")
            st.stop()
        if len(evidence_files) > MAX_FILES:
            raise ValueError("Maximal 20 Evidenzdateien pro Lauf.")
        docs, errors = [], []
        for f in evidence_files:
            try:
                docs.append(ingest(f.name, f.getvalue()))
            except Exception as exc:
                errors.append(f"{f.name}: {type(exc).__name__}: {str(exc)[:200]}")
        candidate = AuditCase(Control.load(config_file.getvalue()), load_samples(sample_file.getvalue()), docs, errors)
    digest = candidate.dataset_digest()
except Exception as exc:
    st.error(f"Eingaben prüfen: {exc}")
    st.stop()

# Results and reviewer state are valid only for the exact dataset, mode and model.
run_key = digest + "|" + mode + "|" + model
if st.session_state.get("run_key") != run_key:
    for key in ["result", "reviewer_name", "reviewer_comment", "review_decision"]:
        st.session_state.pop(key, None)
    st.session_state["run_key"] = run_key

with st.expander("Objective, Stichprobe und Dateiinventar", expanded=False):
    st.json(asdict(candidate.control))
    st.dataframe(candidate.samples, hide_index=True, width="stretch")
    st.dataframe([{"Evidenz": d.document_id, "Datei": d.name, "Typ": d.kind,
                   "Lesehinweise": "; ".join(d.issues)} for d in candidate.documents.values()], hide_index=True, width="stretch")
    for error in candidate.input_errors:
        st.error(error)

blocked = mode.startswith("KI") and (not api_key.strip() or not consent)
if st.button("Vorprüfung starten" if mode.startswith("Regel") else "Agentenlauf starten", type="primary", disabled=blocked):
    with st.spinner("Evidenzen bearbeiten und Review vorbereiten …"):
        if mode.startswith("KI"):
            try:
                result = asyncio.run(run_adk(candidate, model, api_key))
            except Exception as exc:
                # Explicit failure, never quietly present a rule run as AI.
                candidate.mode, candidate.model = "google_adk", model
                candidate.agent_error = "KI konnte nicht starten: " + describe_api_error(exc) + " Es liegen nur regelbasierte Ergebnisse vor."
                candidate.finish()
                result = candidate
        else:
            result = run_offline(candidate)
        st.session_state["result"] = result

case = st.session_state.get("result")
if case is None:
    st.caption("Demo: 11 vorgegebene Stichprobenpositionen, darunter verspätete Deaktivierung, fehlende Evidenz und widersprüchliche Exporte.")
    st.stop()

if case.agent_error:
    st.warning(case.agent_error + " Die Vorprüfung bleibt verfügbar. KI-Zuordnung fachlich nacharbeiten.")
elif case.mode == "google_adk" and case.agent_completed:
    st.success("Agentenlauf abgeschlossen. Zuordnungen und Briefing stehen zur fachlichen Durchsicht bereit.")
else:
    st.warning("Regelbasierte Vorprüfung ohne KI. Die semantische Zuordnung bleibt offen.")

counts = Counter(f["status"] for f in case.findings)
columns = st.columns(4)
for col, label, status in zip(columns, ["Vorprüfung unauffällig", "Ausnahmen", "Offene Punkte", "Ausserhalb Scope"], [OK, EXCEPTION, OPEN, OUTSIDE]):
    col.metric(label, counts[status])
st.caption(f"Automatische Bearbeitung: {case.analysis_seconds:.3f} s. Menschliches Review und Kundenwartezeit sind darin nicht enthalten.")
tabs = st.tabs(["Vorprüfung", "Evidenzen und Zuordnung", "Nachforderung", "Review und Export", "Ablaufprotokoll"])
with tabs[0]:
    st.dataframe([{"Person": f["employee_id"], "System": f["system"], "Status": f["status"],
                   "Begründung": f["reason"], "Stunden": f["elapsed_hours"],
                   "Fundstellen": "; ".join(s["name"] + " / " + s["locator"] for s in f["sources"])} for f in case.findings],
                 hide_index=True, width="stretch")
    st.markdown("**Review-Briefing**")
    st.caption("KI-Text fachlich prüfen. Die Ergebnistabelle stammt aus den festgelegten Regeln.")
    st.text(case.narrative)
with tabs[1]:
    if case.mappings:
        st.dataframe(case.mappings, hide_index=True, width="stretch")
    else:
        st.info("Keine KI-Zuordnungen vorhanden. Im KI-Modus erzeugt der Agent Vorschläge mit überprüften Textfundstellen.")
    for d in case.documents.values():
        with st.expander(d.name + " · " + d.document_id):
            for location, text in d.segments.items():
                st.caption(location)
                st.text(text)
            for issue in d.issues:
                st.warning(issue)
with tabs[2]:
    st.caption("Entwurf für die fachliche Durchsicht. Die Anwendung versendet keine Nachrichten.")
    st.text(case.request)
    st.download_button("Entwurf herunterladen", case.request, file_name="Nachforderung_ENTWURF.txt", mime="text/plain")
with tabs[3]:
    st.caption("Das Review dokumentiert die weitere Bearbeitung. Es ersetzt kein abschliessendes Prüfungsurteil. Rollen sind in dieser lokalen Demo nicht authentifiziert.")
    with st.form("review"):
        reviewer = st.text_input("Reviewer", key="reviewer_name")
        decision = st.selectbox("Dokumentationsentscheidung", ["Nacharbeit erforderlich", "Dokumentation zur Weiterbearbeitung akzeptiert"], key="review_decision")
        comment = st.text_area("Fachliche Begründung und nächste Schritte", key="reviewer_comment")
        reviewed = st.checkbox("Ich habe Fundstellen, Zuordnungen, offene Punkte und Grenzen der Vorprüfung durchgesehen.")
        submitted = st.form_submit_button("Review dokumentieren")
    if submitted:
        try:
            if not reviewed:
                raise ValueError("Bitte die fachliche Durchsicht bestätigen.")
            case.record_review(reviewer, decision, comment)
            st.success("Review dokumentiert. Offene Punkte und Ausnahmen bleiben im Arbeitspapier sichtbar.")
        except ValueError as exc:
            st.error(str(exc))
    if case.review:
        st.json(case.review)
    st.download_button("Arbeitspapier und Protokoll herunterladen", export_zip(case),
                       file_name=f"ITGC_{case.run_id[:8]}.zip", mime="application/zip")
    st.caption("Export enthält HTML-Arbeitspapier, JSON-Ergebnisse, Fristenübersicht, Nachforderungsentwurf und CSV-Event-Log. Vor einem Browserneustart herunterladen.")
with tabs[4]:
    st.dataframe(case.events, hide_index=True, width="stretch")
    st.caption("case_id, activity und timestamp ermöglichen spätere Prozessanalysen. Dieses Protokoll allein ist noch keine Process-Mining-Auswertung.")
