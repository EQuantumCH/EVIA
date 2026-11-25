"""Evidence ingestion and deterministic ITGC prechecks.

The 24-hour rule is a fictional client policy, not an auditing standard.
Model output cannot change the results produced here.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MAX_BYTES = 20 * 1024 * 1024
MAX_FILES = 30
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
IAM_FIELDS = {"employee_id", "system", "status", "disabled_at", "as_of"}
SAMPLE_FIELDS = {"employee_id", "system", "termination_at"}


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def parse_time(value: str) -> datetime:
    """Accept ISO 8601 timestamps only, with an explicit UTC offset."""
    dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Zeitstempel braucht Zeitzone, z.B. 2026-09-01T17:00:00+02:00")
    return dt.astimezone(timezone.utc)


@dataclass
class Control:
    control_id: str
    title: str
    system: str
    period_start: str
    period_end: str
    max_hours: float
    objective: str

    @classmethod
    def load(cls, raw: bytes) -> "Control":
        if len(raw) > MAX_BYTES:
            raise ValueError("Kontrolldatei zu gross.")
        obj = cls(**json.loads(raw))
        if not all(isinstance(v, str) and v.strip() for k, v in asdict(obj).items() if k != "max_hours"):
            raise ValueError("Kontrollfelder müssen ausgefüllte Texte sein.")
        if parse_time(obj.period_start) >= parse_time(obj.period_end):
            raise ValueError("Ungültige Prüfperiode.")
        if isinstance(obj.max_hours, bool) or not isinstance(obj.max_hours, (int, float)) or not math.isfinite(obj.max_hours) or not 0 < obj.max_hours <= 720:
            raise ValueError("max_hours muss zwischen 0 und 720 Stunden liegen.")
        return obj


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


def load_samples(raw: bytes) -> list[dict[str, str]]:
    result, seen = [], set()
    for index, row in csv_rows(raw):
        if not SAMPLE_FIELDS <= row.keys() or any(not row[k] for k in SAMPLE_FIELDS):
            raise ValueError(f"Stichprobe, Datensatz {index}: Pflichtfelder fehlen.")
        parse_time(row["termination_at"])
        key = (row["employee_id"], row["system"])
        if key in seen:
            raise ValueError(f"Doppelte Stichprobenposition {key}.")
        seen.add(key)
        result.append({**row, "sample_ref": f"Stichprobe / Datensatz {index}"})
    if not result:
        raise ValueError("Die Stichprobe ist leer.")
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
        fields = set(doc.rows[0][1]) if doc.rows else set()
        doc.kind = "IAM_CSV" if IAM_FIELDS <= fields else "CONTEXT_CSV"
        if doc.kind == "IAM_CSV" and any(not row["employee_id"] or not row["system"] for _, row in doc.rows):
            raise ValueError("IAM-CSV enthält Datensätze ohne Person oder System. Identität zuerst klären.")
        if not doc.rows:
            doc.issues.append("Leere CSV. Kein Prüfungsnachweis.")
        elif doc.kind != "IAM_CSV":
            doc.issues.append("Kein normalisiertes IAM-Schema. Nur Kontext, keine Fristprüfung.")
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

    def __init__(self, control: Control, samples: list[dict], documents: list[Document], input_errors=None):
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
        self.log("Fristen und Evidenzlücken prüfen", "start", "rule_engine")
        findings = []
        c = self.control
        for sample in self.samples:
            emp, system = sample["employee_id"], sample["system"]
            termination = parse_time(sample["termination_at"])
            deadline = termination + timedelta(hours=c.max_hours)
            base = {"employee_id": emp, "system": system, "termination_at": sample["termination_at"],
                    "sample_ref": sample["sample_ref"], "deadline_utc": deadline.isoformat(),
                    "status": OPEN, "reason": "", "sources": [], "elapsed_hours": None}
            if system != c.system:
                base.update(status=OUTSIDE, reason="Stichprobe betrifft ein anderes System als die Kontrolle.")
            elif not parse_time(c.period_start) <= termination <= parse_time(c.period_end):
                base.update(status=OUTSIDE, reason="Austritt liegt ausserhalb der festgelegten Prüfperiode.")
            else:
                records, invalid, other_system = [], [], []
                for doc in self.documents.values():
                    if doc.kind != "IAM_CSV":
                        continue
                    for index, row in doc.rows:
                        if row["employee_id"] != emp:
                            continue
                        ref = {"document_id": doc.document_id, "name": doc.name,
                               "locator": f"Datensatz {index}", "sha256": doc.sha256}
                        if row["system"] != system:
                            other_system.append(ref)
                            continue
                        base["sources"].append(ref)
                        try:
                            if row["status"] not in {"disabled", "active"}:
                                raise ValueError("status muss disabled oder active sein")
                            observed = parse_time(row["as_of"])
                            disabled = parse_time(row["disabled_at"]) if row["disabled_at"] else None
                            if row["status"] == "disabled" and disabled is None:
                                raise ValueError("Deaktivierungszeit fehlt")
                            if row["status"] == "active" and disabled is not None:
                                raise ValueError("active und disabled_at widersprechen sich")
                            if disabled and disabled > observed:
                                raise ValueError("Deaktivierung liegt nach dem Exportstichtag")
                            if observed > datetime.now(timezone.utc) + timedelta(minutes=5):
                                raise ValueError("Exportstichtag liegt in der Zukunft")
                            records.append((row["status"], disabled, observed))
                        except (ValueError, TypeError) as exc:
                            invalid.append(str(exc))
                if self.input_errors:
                    base["reason"] = "Nicht alle hochgeladenen Dateien konnten gelesen werden. Eingabefehler zuerst klären."
                elif invalid:
                    base["reason"] = "Ungültige oder unvollständige Evidenz: " + "; ".join(sorted(set(invalid)))
                elif not records:
                    base["reason"] = "Kein normalisierter IAM-Nachweis für Person und System vorhanden."
                    if other_system:
                        base["reason"] += " Es gibt Treffer ausschliesslich in anderen Systemen."
                        base["sources"] = other_system
                else:
                    # Different observations are not reconciled automatically.
                    # Repeated identical observations are allowed and remain visible as sources.
                    unique = {(state, disabled) for state, disabled, observed in records}
                    if len(unique) > 1:
                        base["reason"] = "Widersprüchliche Zeitpunkte oder Status. Ursache und Historie manuell klären."
                    else:
                        state, disabled = next(iter(unique))
                        as_of = max(r[2] for r in records)
                        if state == "active":
                            if as_of >= deadline:
                                base.update(status=EXCEPTION, reason="Konto am oder nach dem Fristende noch aktiv laut Export.")
                            else:
                                base["reason"] = "Exportstichtag liegt vor Fristende. Späteren Nachweis nachfordern."
                        elif disabled < termination:
                            base["reason"] = "Deaktivierung vor Austritt. Plausibilität und mögliche Reaktivierung klären."
                        else:
                            elapsed = (disabled - termination).total_seconds() / 3600
                            base.update(elapsed_hours=round(elapsed, 4))
                            if disabled <= deadline:
                                base.update(status=OK, reason=f"Dokumentierter Zeitpunkt liegt innerhalb der {c.max_hours:g}-Stunden-Demoregel.")
                            else:
                                base.update(status=EXCEPTION, reason=f"Dokumentierter Zeitpunkt überschreitet die {c.max_hours:g}-Stunden-Demoregel.")
                            if len(records) > 1:
                                base["reason"] += " Identische Mehrfachtreffer erkannt."
            findings.append(base)
        self.findings = findings
        self.log("Fristen und Evidenzlücken prüfen", "complete", "rule_engine", {"positions": len(findings)})
        return findings

    def draft_request(self) -> str:
        if self.findings is None:
            self.precheck()
        lines = [f"ENTWURF zur fachlichen Freigabe - {self.control.control_id}",
                 "Guten Tag", "", "Für die nachfolgenden Stichprobenpositionen benötigen wir Ergänzungen:"]
        for f in self.findings:
            if f["status"] in {OPEN, EXCEPTION}:
                lines.append(f"- {f['employee_id']} / {f['system']}: {f['reason']} "
                             "Bitte den Systemnachweis mit Person-/Konto-Zuordnung, System, "
                             "Deaktivierungszeitpunkt inklusive Zeitzone und Exportstichtag bereitstellen "
                             "bzw. die dokumentierte Abweichung erläutern.")
        if not any(f["status"] in {OPEN, EXCEPTION} for f in self.findings):
            lines.append("Keine positionsbezogene Nachforderung aus diesen Vorprüfungen.")
        lines += ["", "Zusätzlich sind Herkunft, Vollständigkeit und Verlässlichkeit der verwendeten Exporte fachlich zu beurteilen.",
                  "Vielen Dank. Dieser Entwurf wurde nicht versandt."]
        self.request = "\n".join(lines)
        self.log("Nachforderung entwerfen", "complete", "workflow")
        return self.request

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


def load_demo(root: Path) -> AuditCase:
    control = Control.load((root / "control.json").read_bytes())
    samples = load_samples((root / "samples.csv").read_bytes())
    documents = [ingest(p.name, p.read_bytes()) for p in sorted((root / "evidence").iterdir()) if p.is_file()]
    return AuditCase(control, samples, documents)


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
