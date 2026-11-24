"""Declarative, per-sample controls. No eval, inferred joins or invented timestamps."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from .core import AuditCase, csv_rows, parse_time, OK, OPEN, EXCEPTION, OUTSIDE
from .importer import identity

SAMPLE_COLUMNS = ["sample_id", "user_id", "system", "event_at", "reference_id"]
SAMPLE_TYPES = {"sample_id": "id", "user_id": "id", "system": "id", "event_at": "datetime", "reference_id": "id"}
TYPES = {"id", "text", "datetime", "number", "boolean", "enum"}
OPS = {"exists", "equals", "not_equals", "in", "not_in", "before", "on_or_before", "after", "on_or_after", "within_hours", "gte", "lte", "gt", "lt"}
BASE_FIELDS = {
    "user_id": {"type": "id", "label": "Benutzer-ID", "aliases": ["employee_id", "User ID", "Benutzer", "Benutzerkennung", "Login", "BNAME", "Account", "Antragsteller"]},
    "system": {"type": "id", "label": "System", "aliases": ["Applikation", "Application", "Zielsystem", "Mandant"]},
    "reference_id": {"type": "id", "label": "Vorgangs-ID", "aliases": ["Ticket", "Change ID", "Request ID", "Vorgang", "Referenz", "Change Nummer"]},
}


@dataclass
class FlexibleControl:
    schema_version: int
    control_id: str
    title: str
    system: str
    period_start: str
    period_end: str
    objective: str
    timezone: str
    match_fields: list
    fields: dict
    rules: list
    id_case_sensitive: bool = False

    @classmethod
    def load(cls, raw):
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("Kontrolldatei zu gross.")
        d = json.loads(raw)
        if "schema_version" not in d and "max_hours" in d:
            d = migrate_legacy_control(d)
        if d.get("schema_version") != 2:
            raise ValueError("Kontrolldatei benötigt schema_version: 2.")
        d = dict(d)
        d.setdefault("timezone", "Europe/Zurich")
        d.setdefault("id_case_sensitive", False)
        if not isinstance(d.get("fields"), dict):
            raise ValueError("fields muss ein Objekt mit Felddefinitionen sein.")
        d["fields"] = {**BASE_FIELDS, **d["fields"]}
        control = cls(**d)
        control.validate()
        return control

    def validate(self):
        if not all(isinstance(getattr(self, k), str) and getattr(self, k).strip() for k in ["control_id", "title", "system", "objective", "period_start", "period_end", "timezone"]):
            raise ValueError("Kontroll-ID, Titel, System, Objective, Periode und Zeitzone ausfüllen.")
        if parse_time(self.period_start) >= parse_time(self.period_end):
            raise ValueError("Prüfperiode ist ungültig.")
        ZoneInfo(self.timezone)
        if type(self.id_case_sensitive) is not bool:
            raise ValueError("id_case_sensitive muss true oder false sein.")
        if not isinstance(self.match_fields, list) or len(set(self.match_fields)) != len(self.match_fields) or "system" not in self.match_fields:
            raise ValueError("match_fields muss eindeutige Schlüssel einschliesslich system enthalten.")
        if not set(self.match_fields) <= {"user_id", "system", "reference_id"} or not ({"user_id", "reference_id"} & set(self.match_fields)):
            raise ValueError("Zuordnung: system plus user_id und/oder reference_id wählen.")
        if not 1 <= len(self.fields) <= 30:
            raise ValueError("Zwischen 1 und 30 Zielfeldern erforderlich.")
        for field, spec in self.fields.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,49}", field) or not isinstance(spec, dict) or spec.get("type") not in TYPES:
                raise ValueError(f"Ungültige Felddefinition: {field}")
            if field in BASE_FIELDS and spec["type"] != "id":
                raise ValueError(f"Schlüsselfeld {field} benötigt type: id.")
            if not isinstance(spec.get("aliases", []), list) or not all(isinstance(v, str) for v in spec.get("aliases", [])):
                raise ValueError(f"aliases für {field} muss eine Textliste sein.")
            if spec["type"] == "enum" and (not isinstance(spec.get("values"), list) or not spec["values"] or not all(isinstance(x, str) for x in spec["values"])):
                raise ValueError(f"Erlaubte Textwerte für {field} definieren.")
        if not isinstance(self.rules, list) or not 1 <= len(self.rules) <= 30:
            raise ValueError("Kontrolle benötigt 1 bis 30 Regeln.")
        ids = set()
        for r in self.rules:
            if not isinstance(r, dict) or set(r) - {"id", "label", "op", "left", "right", "value", "min", "max", "missing", "granularity", "on_failure", "defer_failure_until"}:
                raise ValueError("Unbekannte Regelparameter; unterstützte Regeln verwenden.")
            if not isinstance(r.get("id"), str) or not r["id"].strip() or r["id"] in ids or not isinstance(r.get("label"), str) or not r["label"].strip():
                raise ValueError("Jede Regel braucht eine eindeutige ID und ein Label.")
            ids.add(r["id"])
            if r.get("op") not in OPS:
                raise ValueError(f"Nicht unterstützte Prüfregel: {r.get('op')}")
            self.ref_type(r.get("left"))
            if r["op"] != "exists":
                if ("right" in r) == ("value" in r):
                    raise ValueError(f"Regel {r['id']}: entweder right oder value angeben.")
                if "right" in r:
                    self.ref_type(r["right"])
                elif not isinstance(r["value"], (str, int, float, bool, list)) or isinstance(r["value"], float) and not math.isfinite(r["value"]):
                    raise ValueError("Regelkonstanten müssen einfache Werte sein.")
            if r.get("missing", "open") not in {"open", "fail"} or r.get("granularity", "datetime") not in {"date", "datetime"}:
                raise ValueError("Ungültige Missing-/Datumsregel.")
            if r.get("on_failure", "exception") not in {"open", "exception"}:
                raise ValueError("on_failure muss open oder exception sein.")
            if "defer_failure_until" in r:
                deferred = r["defer_failure_until"]
                if not isinstance(deferred, dict) or set(deferred) != {"event", "observed", "hours"}:
                    raise ValueError("defer_failure_until benötigt event, observed und hours.")
                if self.ref_type(deferred["event"]) != "datetime" or self.ref_type(deferred["observed"]) != "datetime" or type(deferred["hours"]) not in {int, float} or not math.isfinite(deferred["hours"]) or not 0 <= deferred["hours"] <= 1000000:
                    raise ValueError("Ungültige Frist für zurückgestellte Ausnahmen.")
            if r["op"] == "within_hours":
                for key in ["min", "max"]:
                    if key == "min" and key not in r:
                        continue
                    if type(r.get(key)) not in {int, float} or not math.isfinite(r[key]):
                        raise ValueError("within_hours braucht max und optional min als endliche Stundenwerte.")
                if r.get("min", r["max"]) > r["max"] or r.get("granularity", "datetime") != "datetime":
                    raise ValueError("Stundenintervall ist ungültig.")
            if r["op"] in {"in", "not_in"} and ("value" not in r or not isinstance(r["value"], list) or not all(isinstance(v, (str, int, float, bool)) for v in r["value"])):
                raise ValueError("in/not_in braucht eine Liste einfacher Konstanten.")

    def ref_type(self, ref):
        if not isinstance(ref, str) or "." not in ref:
            raise ValueError("Feldreferenzen als evidence.feld oder sample.feld angeben.")
        scope, field = ref.split(".", 1)
        if scope == "sample" and field in SAMPLE_TYPES:
            return SAMPLE_TYPES[field]
        if scope == "evidence" and field in self.fields:
            return self.fields[field]["type"]
        raise ValueError(f"Unbekannte Feldreferenz: {ref}")


def migrate_legacy_control(d):
    hours = d.get("max_hours")
    if type(hours) not in {int, float} or not math.isfinite(hours) or not 0 < hours <= 720:
        raise ValueError("Alte Kontrollfrist muss grösser 0 und höchstens 720 Stunden sein.")
    return {"schema_version": 2, **{k: d[k] for k in ["control_id", "title", "system", "period_start", "period_end", "objective"]},
            "timezone": "Europe/Zurich", "match_fields": ["user_id", "system"],
            "fields": {
                "status": {"type": "enum", "values": ["active", "disabled"], "aliases": ["Benutzerstatus", "Kontostatus"]},
                "disabled_at": {"type": "datetime", "aliases": ["Sperrdatum", "Deaktiviert am"]},
                "as_of": {"type": "datetime", "aliases": ["Exportdatum", "Stand"]}},
            "rules": [
                {"id": "STATUS", "label": "Konto deaktiviert", "op": "equals", "left": "evidence.status", "value": "disabled", "defer_failure_until": {"event": "sample.event_at", "observed": "evidence.as_of", "hours": hours}},
                {"id": "PLAUSIBILITAET", "label": "Deaktivierung nicht vor Austritt", "op": "on_or_after", "left": "evidence.disabled_at", "right": "sample.event_at", "on_failure": "open"},
                {"id": "FRIST", "label": "Deaktivierung innerhalb der Frist", "op": "within_hours", "left": "evidence.disabled_at", "right": "sample.event_at", "max": hours},
                {"id": "EXPORT", "label": "Export liegt nach der dokumentierten Deaktivierung", "op": "on_or_after", "left": "evidence.as_of", "right": "evidence.disabled_at", "on_failure": "open"}]}


def load_fixed_samples(raw, control):
    samples, seen = [], set()
    for index, row in csv_rows(raw):
        if set(SAMPLE_COLUMNS) <= row.keys():
            values = {k: row[k] for k in SAMPLE_COLUMNS}
            legacy = False
        elif {"employee_id", "system", "termination_at"} <= row.keys():
            values = {"sample_id": f"ALT-{index:04d}", "user_id": row["employee_id"], "system": row["system"],
                      "event_at": row["termination_at"], "reference_id": ""}
            legacy = True
        else:
            raise ValueError("Sample-Datei benötigt die fünf festen Spalten: " + ", ".join(SAMPLE_COLUMNS))
        if not values["sample_id"] or values["sample_id"] in seen:
            raise ValueError("sample_id fehlt oder ist doppelt vorhanden.")
        seen.add(values["sample_id"])
        if not values["event_at"] or any(not values[k] for k in control.match_fields):
            raise ValueError(f"Sample {values['sample_id']}: Ereigniszeit oder Zuordnungsschlüssel fehlt.")
        values["event_at"] = parse_time(values["event_at"]).isoformat()
        values.update(employee_id=values["user_id"], termination_at=values["event_at"],
                      sample_ref=f"Interne Stichprobe / Datensatz {index}", _legacy=legacy)
        samples.append(values)
    if not samples:
        raise ValueError("Die Stichprobe ist leer.")
    return samples


def _resolve(ref, sample, record):
    scope, field = ref.split(".", 1)
    if scope == "sample":
        value = sample.get(field)
        return value, "datetime" if field == "event_at" else None, None, field in sample
    return record.get(field), record.get("_precision", {}).get(field), record.get("_errors", {}).get(field), field in record


def evaluate_rule(rule, control, sample, record):
    result = {"rule_id": rule["id"], "label": rule["label"], "status": OPEN, "reason": "", "left": None, "right": None}
    left, lp, error, known = _resolve(rule["left"], sample, record)
    result["left"] = left
    if error:
        result["reason"] = "Konvertierung unklar: " + error
        return result
    empty = lambda v: v is None or v == ""
    if empty(left):
        result["status"] = EXCEPTION if known and rule.get("missing") == "fail" else OPEN
        result["reason"] = "Benötigter Wert fehlt oder wurde nicht zugeordnet."
        return result
    try:
        op = rule["op"]
        if op == "exists":
            passed = True
        else:
            if "right" in rule:
                right, rp, error, known = _resolve(rule["right"], sample, record)
                if error:
                    result["reason"] = "Konvertierung unklar: " + error
                    return result
                if empty(right):
                    result["status"] = EXCEPTION if known and rule.get("missing") == "fail" else OPEN
                    result["reason"] = "Vergleichswert fehlt oder wurde nicht zugeordnet."
                    return result
            else:
                right, rp = rule["value"], None
            result["right"] = right
            lt = control.ref_type(rule["left"])
            rt = control.ref_type(rule["right"]) if "right" in rule else lt
            if "right" in rule and lt != rt:
                result["reason"] = "Die zu vergleichenden Felder haben unterschiedliche Datentypen."
                return result
            temporal = op in {"before", "on_or_before", "after", "on_or_after", "within_hours"}
            if temporal:
                if lt != "datetime" or "right" in rule and rt != "datetime":
                    result["reason"] = "Zeitvergleich benötigt Datumsfelder."
                    return result
                if (lp == "date" or rp == "date") and rule.get("granularity", "datetime") != "date":
                    result["reason"] = "Nur Datum vorhanden; Uhrzeit fehlt für die konfigurierte Zeitprüfung."
                    return result
                left, right = parse_time(left), parse_time(right)
                if rule.get("granularity") == "date":
                    zone = ZoneInfo(control.timezone)
                    left, right = left.astimezone(zone).date(), right.astimezone(zone).date()
                if op == "within_hours":
                    hours = (left - right).total_seconds() / 3600
                    result["elapsed_hours"] = round(hours, 6)
                    passed = ("min" not in rule or hours >= rule["min"]) and hours <= rule["max"]
                else:
                    passed = {"before": lambda: left < right, "on_or_before": lambda: left <= right,
                              "after": lambda: left > right, "on_or_after": lambda: left >= right}[op]()
            else:
                if lt == "datetime" and (lp == "date" or rp == "date") and rule.get("granularity", "datetime") != "date":
                    result["reason"] = "Nur Datum vorhanden; Uhrzeit fehlt für den konfigurierten Vergleich."
                    return result
                def typed(value):
                    if lt == "id":
                        return identity(value, control.id_case_sensitive)
                    if lt == "number":
                        number = Decimal(str(value))
                        if not number.is_finite():
                            raise ValueError("Nicht endlicher Vergleichswert.")
                        return number
                    if lt == "boolean" and type(value) is not bool:
                        raise ValueError("Boolesche Regelkonstante muss true oder false sein.")
                    if lt == "datetime":
                        dt = parse_time(value)
                        return dt.astimezone(ZoneInfo(control.timezone)).date() if rule.get("granularity") == "date" else dt
                    return value
                left = typed(left)
                right = [typed(v) for v in right] if op in {"in", "not_in"} else typed(right)
                operations = {"equals": lambda: left == right, "not_equals": lambda: left != right,
                              "in": lambda: left in right, "not_in": lambda: left not in right,
                              "gte": lambda: left >= right, "lte": lambda: left <= right,
                              "gt": lambda: left > right, "lt": lambda: left < right}
                if op in {"gte", "lte", "gt", "lt"} and lt != "number":
                    raise ValueError("Grössenvergleich benötigt Zahlenfelder.")
                passed = operations[op]()
        if not passed and "defer_failure_until" in rule:
            gate = rule["defer_failure_until"]
            event, ep, ee, _ = _resolve(gate["event"], sample, record)
            observed, oprec, oe, _ = _resolve(gate["observed"], sample, record)
            if ee or oe or empty(event) or empty(observed) or ep == "date" or oprec == "date":
                result["reason"] = "Beobachtungszeitpunkt oder Fristbeginn fehlt/ist ungenau."
                return result
            if parse_time(observed) < parse_time(event) + timedelta(hours=gate["hours"]):
                result["reason"] = "Beobachtungszeitpunkt liegt vor Fristende. Späteren Nachweis nachfordern."
                return result
        result["status"] = OK if passed else OPEN if rule.get("on_failure") == "open" else EXCEPTION
        result["reason"] = "Definierte Regel erfüllt." if passed else "Regel nicht erfüllt; gemäss Konfiguration fachlich zu klären." if result["status"] == OPEN else "Definierte Regel nicht erfüllt."
    except (ValueError, TypeError, ArithmeticError, KeyError) as exc:
        result["reason"] = "Vergleich nicht möglich: " + str(exc)
    return result


class FlexibleCase(AuditCase):
    flexible = True

    def __init__(self, control, samples, documents, records, receipts, input_errors=None):
        if not receipts or any(not r.get("confirmed_by") or not r.get("confirmed_at") for r in receipts):
            raise ValueError("Jeder Kundenimport benötigt eine dokumentierte menschliche Bestätigung.")
        super().__init__(control, samples, documents, input_errors)
        self.records, self.imports = records, receipts
        self.log("Importzuordnungen bestätigt", "complete", "human", receipts)

    def dataset_digest(self):
        data = {"base": super().dataset_digest(), "records": self.records, "imports": self.imports}
        return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def precheck(self):
        self.log("Konfigurierte Regeln prüfen", "start", "rule_engine")
        c = self.control
        norm = lambda x: identity(x, c.id_case_sensitive)
        def key(row):
            return tuple(norm(row.get(k)) for k in c.match_fields)
        index, unkeyed = {}, []
        for row in self.records:
            if any(not norm(row.get(k)) for k in c.match_fields):
                unkeyed.append(row["_source"])
                continue
            index.setdefault(key(row), []).append(row)
        findings = []
        for sample in self.samples:
            f = {"sample_id": sample["sample_id"], "user_id": sample["user_id"], "employee_id": sample["user_id"],
                 "system": sample["system"], "reference_id": sample["reference_id"], "event_at": sample["event_at"],
                 "termination_at": sample["event_at"], "sample_ref": sample["sample_ref"], "status": OPEN,
                 "reason": "", "sources": [], "rule_results": [], "elapsed_hours": None}
            if norm(sample["system"]) != norm(c.system) or not parse_time(c.period_start) <= parse_time(sample["event_at"]) <= parse_time(c.period_end):
                f.update(status=OUTSIDE, reason="System oder Ereigniszeit ausserhalb der definierten Kontrolle.")
            elif self.input_errors or unkeyed:
                f["reason"] = "Import unvollständig: nicht lesbare Dateien oder nicht zuordenbare Quellzeilen. Keine positive Beurteilung vor Klärung."
                f["sources"] = unkeyed
            else:
                matches = index.get(key(sample), [])
                if not matches:
                    f["reason"] = "Kein eindeutiger Nachweis zum bestätigten Zuordnungsschlüssel gefunden. Kein unscharfer ID-Abgleich."
                else:
                    merged = {"_precision": {}, "_errors": {}}
                    conflicts = []
                    for row in matches:
                        f["sources"].append(row["_source"])
                        for field, value in row.items():
                            if field.startswith("_") or field not in c.fields:
                                continue
                            if field in merged and merged[field] is not None and value is not None:
                                equal = norm(merged[field]) == norm(value) if c.fields[field]["type"] == "id" else merged[field] == value
                                if not equal or merged["_precision"].get(field) != row["_precision"].get(field):
                                    conflicts.append(field)
                            if value is not None or field not in merged:
                                merged[field] = value
                                if field in row["_precision"]:
                                    merged["_precision"][field] = row["_precision"][field]
                        merged["_errors"].update(row["_errors"])
                    if conflicts:
                        f["reason"] = "Mehrdeutige oder widersprüchliche Nachweise in: " + ", ".join(sorted(set(conflicts))) + ". Vorgangs-ID ergänzen oder Historie klären."
                    elif c.fields.get("as_of", {}).get("type") == "datetime" and merged.get("as_of") and parse_time(merged["as_of"]) > datetime.now(timezone.utc):
                        f["reason"] = "Exportstichtag liegt in der Zukunft."
                    else:
                        results = [evaluate_rule(rule, c, sample, merged) for rule in c.rules]
                        f["rule_results"] = results
                        states = {r["status"] for r in results}
                        f["status"] = EXCEPTION if EXCEPTION in states else OPEN if OPEN in states else OK
                        f["reason"] = "; ".join(r["label"] + ": " + r["reason"] for r in results)
                        f["elapsed_hours"] = next((r["elapsed_hours"] for r in results if "elapsed_hours" in r), None)
            findings.append(f)
        self.findings = findings
        self.log("Konfigurierte Regeln geprüft", "complete", "rule_engine", {"positions": len(findings)})
        return findings

    def draft_request(self):
        if self.findings is None:
            self.precheck()
        lines = [f"ENTWURF zur fachlichen Freigabe – {self.control.control_id}", "Guten Tag", "",
                 "Bitte folgende Sachverhalte und Nachweise zur angegebenen Kontrolle ergänzen:"]
        for f in self.findings:
            if f["status"] in {OPEN, EXCEPTION}:
                lines.append(f"- Sample {f['sample_id']} / {f['user_id']} / {f['reference_id']} / {f['system']}: {f['reason']}")
        if not any(f["status"] in {OPEN, EXCEPTION} for f in self.findings):
            lines.append("Keine positionsbezogene Nachforderung aus den konfigurierten Regeln.")
        lines.append("Herkunft, Vollständigkeit und Verlässlichkeit der Originalexporte sind separat zu beurteilen. Dieser Entwurf wurde nicht versandt.")
        self.request = "\n".join(lines)
        self.log("Nachforderung entwerfen", "complete", "workflow")
        return self.request
