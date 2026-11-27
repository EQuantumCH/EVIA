"""Glue between proposals (model or heuristic), user confirmation and the rule engine.

Used by the Streamlit app and by the tests, so both run the same code path.
"""
from __future__ import annotations

from .core import stamp
from .flexible import ROSTER_FIELDS
from .importer import normalize_table
from .interpret import extraction_table, schema_for


def mapping_from_proposal(proposal: dict, schema: dict, table) -> dict:
    mapping = {}
    for field in schema:
        col = proposal.get("mapping", {}).get(field)
        if col in table.columns:
            mapping[field] = {"column": col}
            tcol = proposal.get("time_columns", {}).get(field)
            if tcol in table.columns and schema[field]["type"] == "datetime":
                mapping[field]["time_column"] = tcol
    return mapping


def import_table(table, role, mapping, options, control):
    schema = schema_for(role, control)
    options = {**options, "require_zone": getattr(control, "require_timezone", False)}
    records, receipt = normalize_table(table, schema, mapping, options)
    receipt.update(role=role, kind=table.kind)
    return records, receipt


def import_extraction(name, raw, extraction, role, control, options, edits=None):
    schema = schema_for(role, control)
    table = extraction_table(name, raw, extraction, schema, edits)
    mapping = {f: {"column": f} for f in schema}
    options = {**options, "require_zone": getattr(control, "require_timezone", False)}
    records, receipt = normalize_table(table, schema, mapping, options)
    receipt.update(role=role, kind=table.kind, recognised_records=len(extraction["records"]),
                   unreadable=extraction.get("unreadable", []), model_issues=extraction.get("issues", []),
                   reviewer_corrections=[{"record": r, "field": f, "value": v} for (r, f), v in (edits or {}).items()])
    return records, receipt, table


def confirm(receipts, reviewer):
    at = stamp()
    return [{**r, "confirmed_by": reviewer.strip(), "confirmed_at": at} for r in receipts]


def split(imports):
    """imports: list of (role, records). Returns evidence records and roster (None if no list)."""
    evidence = [r for role, recs in imports if role == "evidence" for r in recs]
    roster_parts = [recs for role, recs in imports if role == "roster"]
    roster = [r for recs in roster_parts for r in recs] if roster_parts else None
    return evidence, roster


def population(imports):
    parts = [recs for role, recs in imports if role == "population"]
    return [r for recs in parts for r in recs] if parts else None


__all__ = ["mapping_from_proposal", "import_table", "import_extraction", "confirm", "split", "ROSTER_FIELDS"]
