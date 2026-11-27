"""Shared building blocks: evidence ingestion (documents with locators), status constants and the
audit case with its event log and review. The per-sample checks live in flexible.py.

Model output cannot change the results produced by the rule engine.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_BYTES = 20 * 1024 * 1024
MAX_FILES = 100
MAX_SEGMENTS = 20000
MAX_TEXT = 2_000_000
MAX_ROWS = 100_000
MAX_COLUMNS = 100
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
TEXT_SUFFIXES = {".txt", ".md", ".docx"}
OK = "VORPRUEFUNG_OHNE_AUFFAELLIGKEIT"
OPEN = "OFFEN"
EXCEPTION = "AUSNAHME"
OUTSIDE = "AUSSERHALB_PERIODE"


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def parse_time(value: str) -> datetime:
    """Accept ISO 8601 timestamps only, with an explicit UTC offset."""
    dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Zeitstempel braucht Zeitzone, z.B. 2026-09-01T17:00:00+02:00")
    return dt.astimezone(timezone.utc)


def csv_rows(raw: bytes) -> list[tuple[int, dict[str, str]]]:
    """Normalize CSV while retaining logical record references (not physical lines)."""
    if len(raw) > MAX_BYTES:
        raise ValueError("CSV-Datei zu gross.")
    text = raw.decode("utf-8-sig")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = reader.fieldnames or []
    normalized = [x.strip() for x in headers]
    if not normalized or len(normalized) != len(set(normalized)):
        raise ValueError("CSV-Spalten fehlen oder sind doppelt vorhanden.")
    result = []
    for index, row in enumerate(reader, 1):
        if index > MAX_ROWS:
            raise ValueError(f"Maximal {MAX_ROWS} Datensätze je Datei.")
        if None in row or any(v is None for v in row.values()):
            raise ValueError(f"CSV-Datensatz {index}: Spaltenanzahl stimmt nicht.")
        result.append((index, {k.strip(): v.strip() for k, v in row.items()}))
    return result


@dataclass
class Document:
    document_id: str
    name: str
    sha256: str
    kind: str
    segments: dict[str, str]
    rows: list[tuple[int, dict[str, str]]]
    issues: list[str]

    def public(self) -> dict:
        return {"document_id": self.document_id, "name": self.name,
                "sha256": self.sha256, "kind": self.kind,
                "locators": list(self.segments), "issues": self.issues}


def ingest(name: str, raw: bytes) -> Document:
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{name}: maximal {MAX_BYTES // (1024 * 1024)} MiB je Datei.")
    safe_name = name.replace("\\", "/").split("/")[-1]
    digest = hashlib.sha256(raw).hexdigest()
    doc = Document("E-" + digest[:12], safe_name, digest, "CONTEXT", {}, [], [])
    suffix = Path(safe_name).suffix.lower()
    if suffix == ".csv":
        doc.rows = csv_rows(raw)
        doc.kind = "CONTEXT_CSV"
        if not doc.rows:
            doc.issues.append("Leere CSV. Kein Prüfungsnachweis.")
        for i, row in doc.rows:
            doc.segments[f"Datensatz {i}"] = json.dumps(row, ensure_ascii=False)
    elif suffix in TEXT_SUFFIXES:
        for i, line in enumerate(text_lines(safe_name, raw), 1):
            if line.strip():
                doc.segments[f"Zeile {i}"] = line
    elif suffix == ".pdf":
        for i, txt in enumerate(pdf_pages(raw), 1):
            if txt.strip():
                doc.segments[f"Seite {i}"] = txt
            else:
                doc.issues.append(f"Seite {i}: kein Textlayer (Scan). Inhalt nur über KI-Bilderkennung mit visueller Prüfung.")
    elif suffix in IMAGE_SUFFIXES:
        doc.kind = "BILD"
        doc.issues.append("Bild ohne Textlayer. Inhalt nur über KI-Bilderkennung mit visueller Prüfung.")
    elif suffix == ".xlsx":
        # Zip expansion is checked before openpyxl reads the workbook.
        import zipfile
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(x.file_size for x in archive.infolist()) > 25 * 1024 * 1024:
                raise ValueError("XLSX entpackt zu gross.")
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            for sheet in wb:
                if sheet.max_row and sheet.max_row > MAX_ROWS:
                    raise ValueError("XLSX: zu viele Zeilen.")
                for i, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    if i > MAX_ROWS or len(row) > MAX_COLUMNS:
                        raise ValueError(f"XLSX: maximal {MAX_ROWS} Zeilen und {MAX_COLUMNS} Spalten je Blatt.")
                    cells = ["" if v is None else str(v) for v in row]
                    if any(cells):
                        doc.segments[f"{sheet.title}!Zeile {i}"] = " | ".join(cells)
        finally:
            wb.close()
        doc.issues.append("Excel dient als Kontext. Für Regelprüfungen als Kundennachweis hochladen und zuordnen.")
    else:
        raise ValueError(f"Dateityp {suffix} nicht unterstützt.")
    if len(doc.segments) > MAX_SEGMENTS or sum(len(x) for x in doc.segments.values()) > MAX_TEXT:
        raise ValueError(f"{safe_name}: Inhalt zu gross. Datei aufteilen; es wird nichts still abgeschnitten.")
    if not doc.segments and doc.kind != "BILD":
        doc.issues.append("Kein lesbarer Inhalt. Manuelle Nachforderung erforderlich.")
    return doc


def text_lines(name: str, raw: bytes) -> list[str]:
    """Plain text, Markdown or Word (.docx) as lines; no macros or external links are executed."""
    if name.lower().endswith(".docx"):
        import re
        import zipfile
        from xml.etree import ElementTree
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(x.file_size for x in archive.infolist()) > 8 * MAX_BYTES:
                raise ValueError("DOCX entpackt zu gross.")
            xml = archive.read("word/document.xml")
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        root = ElementTree.fromstring(xml)
        lines = []
        for block in root.iter():
            if block.tag in {ns + "p"}:
                text = "".join(node.text or "" for node in block.iter(ns + "t"))
                lines.append(re.sub(r"\s+", " ", text))
        return lines
    try:
        return raw.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        return raw.decode("cp1252").splitlines()


def pdf_pages(raw: bytes) -> list[str]:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        raise ValueError("Verschlüsseltes PDF wird nicht unterstützt.")
    if len(reader.pages) > 200:
        raise ValueError("PDF: maximal 200 Seiten.")
    return [page.extract_text() or "" for page in reader.pages]


class AuditCase:
    """A run owns immutable input snapshots, findings, mappings, trace and human review."""

    def __init__(self, control, samples: list[dict], documents: list[Document], input_errors=None):
        if len(documents) > MAX_FILES:
            raise ValueError(f"Maximal {MAX_FILES} Evidenzdateien.")
        # No global character cap: tables are processed in full by code; the agent pages explicitly.
        self.control, self.samples = control, samples
        self.documents = {d.document_id: d for d in documents}
        self.input_errors = input_errors or []
        self.run_id = str(uuid.uuid4())
        self.created_at = stamp()
        self.events: list[dict] = []
        self.mappings: list[dict] = []
        self.findings: list[dict] | None = None
        self.request = ""
        self.narrative = ""
        self.model = "none"
        self.mode = "offline"
        self.agent_completed = False
        self.agent_error = ""
        self.review: dict | None = None
        self.started = datetime.now(timezone.utc)
        self.analysis_seconds = 0.0
        self.log("Evidenzen übernommen", "complete", "workflow", {"files": len(self.documents)})

    def log(self, activity: str, lifecycle: str, resource: str, details: Any = None):
        self.events.append({"case_id": self.run_id, "objective_id": self.control.control_id,
                            "activity": activity, "timestamp": stamp(), "lifecycle": lifecycle,
                            "resource": resource, "details": json.dumps(details or {}, ensure_ascii=False)})

    def dataset_digest(self) -> str:
        snapshot = {"control": asdict(self.control), "samples": self.samples,
                    "evidence": sorted(d.sha256 for d in self.documents.values()),
                    "input_errors": self.input_errors}
        return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()

    def precheck(self) -> list[dict]:
        raise NotImplementedError("Die Prüfung je Stichprobe implementiert FlexibleCase.")

    def draft_request(self) -> str:
        raise NotImplementedError("Die Nachforderung implementiert FlexibleCase.")

    def finish(self):
        # Mandatory workflow gates also run if the model omits them.
        if self.findings is None:
            self.precheck()
        if not self.request:
            self.draft_request()
        self.analysis_seconds = round((datetime.now(timezone.utc) - self.started).total_seconds(), 3)
        self.log("An menschlichen Reviewer übergeben", "complete", "workflow")

    def record_review(self, name: str, decision: str, comment: str):
        if not name.strip() or not comment.strip():
            raise ValueError("Reviewer und fachliche Begründung sind erforderlich.")
        if decision not in {"Dokumentation zur Weiterbearbeitung akzeptiert", "Nacharbeit erforderlich"}:
            raise ValueError("Ungültige Reviewentscheidung.")
        if self.findings is None:
            raise ValueError("Vorprüfung fehlt.")
        self.review = {"reviewer": name.strip(), "decision": decision,
                       "comment": comment.strip(), "at": stamp(), "dataset_digest": self.dataset_digest()}
        self.log("Menschliches Review dokumentieren", "complete", "human", self.review)


def csv_bytes(rows: list[dict], fields: list[str]) -> bytes:
    """Neutralize spreadsheet formulas in all exported text cells."""
    def safe(value):
        value = str(value if value is not None else "")
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: safe(row.get(k, "")) for k in fields})
    return out.getvalue().encode("utf-8-sig")
