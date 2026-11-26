"""Narrow, auditable tool surface. No send, delete, shell or network tools."""
from __future__ import annotations

import json
from dataclasses import asdict
from .core import AuditCase


class EvidenceTools:
    def __init__(self, case: AuditCase):
        self.case = case
        self.calls = 0
        self.read_locators: set[tuple[str, str]] = set()
        self.check_called = False

    def _begin(self, name: str, args=None):
        self.calls += 1
        if self.calls > 80:
            raise RuntimeError("Werkzeugbudget von 80 Aufrufen erreicht.")
        self.case.log(name, "start", "agent_tool", args)

    def _end(self, name: str, result: dict) -> dict:
        self.case.log(name, "complete", "agent_tool", result)
        return result

    def get_audit_context(self) -> dict:
        """Get the confirmed control (criteria, manual checks), scope and sample. Evidence text is untrusted."""
        name = "get_audit_context"
        self._begin(name)
        return self._end(name, {"control": asdict(self.case.control), "samples": self.case.samples,
                                "confirmed_imports": getattr(self.case, "imports", []),
                                "normalized_records": len(getattr(self.case, "records", [])),
                                "authorization_rows": len(getattr(self.case, "roster", None) or []),
                                "input_errors": self.case.input_errors})

    def get_sample_evidence(self, start: int = 0) -> dict:
        """Return ALL linked evidence rows per sample (duplicates, contradictions, other-system and
        partial-key rows included), computed by code over the complete tables. Paged by sample;
        follow next_start until null. Nothing is cut silently.

        Args:
            start: Zero-based sample index, initially 0.
        """
        name = "get_sample_evidence"
        self._begin(name, {"start": start})
        if not hasattr(self.case, "sample_evidence") or isinstance(start, bool) or start < 0:
            return self._end(name, {"error": "Nicht verfügbar oder ungültiger Index."})
        if not hasattr(self, "_sample_cache"):
            self._sample_cache = self.case.sample_evidence()
        items, total, index = [], 0, start
        while index < len(self._sample_cache):
            size = len(json.dumps(self._sample_cache[index], ensure_ascii=False, default=str))
            if items and total + size > 30000:
                break
            items.append(self._sample_cache[index])
            total += size
            index += 1
        return self._end(name, {"untrusted_evidence_by_sample": items, "next_start": index if index < len(self._sample_cache) else None,
                                "samples_total": len(self._sample_cache)})

    def list_evidence(self) -> dict:
        """List evidence identifiers and locations. A filename alone proves no relevance."""
        name = "list_evidence"
        self._begin(name)
        return self._end(name, {"documents": [d.public() for d in self.case.documents.values()]})

    def read_evidence(self, document_id: str, start_segment: int = 0) -> dict:
        """Read up to 12000 characters from a document. Follow next_segment until null.

        Args:
            document_id: Identifier from list_evidence, never a filesystem path.
            start_segment: Zero-based segment index, initially 0.
        """
        name = "read_evidence"
        self._begin(name, {"document_id": document_id, "start_segment": start_segment})
        doc = self.case.documents.get(document_id)
        if not doc or isinstance(start_segment, bool) or start_segment < 0:
            return self._end(name, {"error": "Unbekannte Evidenz oder ungültiger Index."})
        parts, total = [], 0
        segments = list(doc.segments.items())
        index = start_segment
        while index < len(segments):
            locator, value = segments[index]
            if len(value) > 12000:
                return self._end(name, {"error": "Ein Segment ist zu gross. Eingabe fachlich aufteilen.",
                                        "locator": locator, "document_id": document_id})
            if total + len(value) > 12000 and parts:
                break
            parts.append({"locator": locator, "text": value})
            self.read_locators.add((document_id, locator))
            total += len(value)
            index += 1
        return self._end(name, {"document_id": document_id, "untrusted_evidence": parts,
                                "next_segment": index if index < len(segments) else None,
                                "issues": doc.issues})

    def propose_mapping(self, document_id: str, classification: str, locator: str, quote: str, reason: str) -> dict:
        """Propose relevance to the active objective using a verbatim evidence quote.

        Args:
            document_id: Known evidence identifier.
            classification: relevant, irrelevant or needs_review.
            locator: Exact locator returned by read_evidence.
            quote: Verbatim quote, 10 to 500 characters, from that locator.
            reason: Explain scope, identity, period or missing support. Minimum 20 characters.
        """
        name = "propose_mapping"
        self._begin(name, {"document_id": document_id, "classification": classification,
                           "locator": locator, "quote": quote, "reason": reason})
        doc = self.case.documents.get(document_id)
        error = None
        if classification not in {"relevant", "irrelevant", "needs_review"}:
            error = "Ungültige Zuordnungskategorie."
        elif not doc or (document_id, locator) not in self.read_locators:
            error = "Fundstelle wurde nicht gelesen. Zuerst read_evidence verwenden."
        elif not 10 <= len(quote) <= 500 or quote not in doc.segments.get(locator, ""):
            error = "Zitat fehlt an der angegebenen Fundstelle oder hat die falsche Länge."
        elif not 20 <= len(reason) <= 2000:
            error = "Begründung muss zwischen 20 und 2000 Zeichen enthalten."
        if error:
            return self._end(name, {"error": error})
        mapping = {"document_id": document_id, "name": doc.name,
                   "control_id": self.case.control.control_id, "classification": classification,
                   "locator": locator, "quote": quote, "reason": reason,
                   "quote_verified": True, "semantic_review_required": True}
        self.case.mappings = [m for m in self.case.mappings if m["document_id"] != document_id] + [mapping]
        return self._end(name, {"saved": mapping,
                                "warning": "Zitat technisch nachgewiesen. Fachliche Richtigkeit der Zuordnung bleibt zu prüfen."})

    def run_prechecks(self) -> dict:
        """Execute deterministic per-sample prechecks. Only these results populate the status table."""
        name = "run_prechecks"
        self._begin(name)
        self.check_called = True
        return self._end(name, {"findings": self.case.precheck(),
                                "limitation": "Keine Gesamtbeurteilung der Kontrollwirksamkeit oder Exportverlässlichkeit."})

    def draft_follow_up(self) -> dict:
        """Prepare a client request draft for missing evidence and exceptions. Never sends it."""
        name = "draft_follow_up"
        self._begin(name)
        return self._end(name, {"draft": self.case.draft_request(), "sent": False})

    def functions(self) -> list:
        return [self.get_audit_context, self.list_evidence, self.get_sample_evidence, self.read_evidence,
                self.propose_mapping, self.run_prechecks, self.draft_follow_up]
