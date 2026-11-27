"""Per-sample controls derived from a confirmed control description.

The control (fields, executable rules, manual checks) is proposed by the language
model from free text and confirmed by the user. Only rules with the supported
operators below are executed, deterministically in Python. Everything else stays
visible as a manual check. No eval, inferred joins or invented timestamps.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field as dc_field
from datetime import datetime, timezone, timedelta, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from .core import AuditCase, parse_time, OK, OPEN, EXCEPTION, OUTSIDE
from .formula import Formula, FormulaError, Missing, NoEntry, as_number, same, same_text, table_lookup
from .importer import (_aliases, convert_value, identity, match_category, name_key, parse_datetime, parse_number, read_table,
                       suggest_columns, suggest_header_row, text_value)

SAMPLE_COLUMNS = ["sample_id", "user_id", "system", "event_at", "reference_id"]
SAMPLE_TYPES = {"sample_id": "id", "user_id": "id", "system": "id", "event_at": "datetime", "reference_id": "id"}
TYPES = {"id", "text", "datetime", "number", "boolean", "enum"}
OPS = {"exists", "equals", "not_equals", "in", "not_in", "before", "on_or_before", "after", "on_or_after",
       "within_hours", "gte", "lte", "gt", "lt", "authorized_at", "within_deadline", "lookup", "calc"}
OP_LABELS = {
    "exists": "Wert vorhanden", "equals": "gleich", "not_equals": "ungleich", "in": "in Liste", "not_in": "nicht in Liste",
    "before": "vor", "on_or_before": "vor oder gleich", "after": "nach", "on_or_after": "nach oder gleich",
    "within_hours": "innerhalb Stunden", "gte": "≥", "lte": "≤", "gt": ">", "lt": "<",
    "authorized_at": "zum Zeitpunkt berechtigt (Berechtigungsliste)",
    "within_deadline": "innerhalb Frist je Kategorie (Stunden oder Arbeitstage)",
    "lookup": "Soll-Wert aus Referenztabelle (z.B. Richtlinie, Mapping, Register)",
    "calc": "nachgerechnet gemäss Formel",
}
RULE_KEYS = {"id", "label", "op", "left", "right", "value", "min", "max", "missing", "granularity", "on_failure",
             "defer_failure_until", "at", "roles", "source_text", "by", "deadlines", "when", "keys", "result", "table",
             "expr", "tolerance"}
ANY_SYSTEM = "*"
# Internal sample fields; customer column names are mapped onto them (aliases are only suggestions).
SAMPLE_FIELDS = {
    "sample_id": {"type": "id", "label": "Sample-Nr.", "aliases": ["Sample", "Sample ID", "Sample-Nr", "Stichprobe", "Stichproben-Nr", "Nr", "Lfd Nr", "Position", "#"]},
    "reference_id": {"type": "id", "label": "Vorgangs-ID", "aliases": ["Request ID", "Request", "Ticket", "Ticket-Nr", "Change", "Change ID", "Change-Nr", "Change Nummer", "Vorgang", "Vorgangs-ID", "Referenz", "Reference", "Transaction ID", "Job ID", "Auftrag", "Beleg", "Incident", "CR", "RFC"]},
    "user_id": {"type": "id", "label": "Benutzer / Person", "aliases": ["User", "User ID", "Benutzer", "Benutzer-ID", "Submitter", "Submitter Code", "Requested By", "Requestor", "Mitarbeiter", "Mitarbeiter-ID", "Employee", "Employee ID", "Entwickler", "Developer", "Owner", "Login", "Account"]},
    "system": {"type": "id", "label": "System", "aliases": ["System", "Applikation", "Application", "Zielsystem", "Instanz", "Instance", "Mandant", "Plattform"]},
    "event_at": {"type": "datetime", "label": "Ereigniszeitpunkt", "aliases": ["Datum", "Zeitpunkt", "Date", "Event", "Event Date", "Schedule Time", "Requested Start", "Ausführung", "Import", "Produktivsetzung", "Deployment", "Go-Live", "Austritt", "Eintritt", "Termination", "Created", "Erstellt"]},
}
BASE_FIELDS = {
    "user_id": {"type": "id", "label": "Benutzer-ID", "aliases": ["employee_id", "User ID", "Benutzer", "Benutzerkennung", "Login", "BNAME", "Account", "Antragsteller", "UserID", "Username"]},
    "system": {"type": "id", "label": "System", "aliases": ["Applikation", "Application", "Zielsystem", "Mandant", "System Name"]},
    "reference_id": {"type": "id", "label": "Vorgangs-ID", "aliases": ["Ticket", "Change ID", "Request ID", "Vorgang", "Referenz", "Change Nummer", "Change-Nr", "Ticket-Nr", "Ticket ID", "CR", "RFC"]},
}
# Fixed internal schema for authorization lists (who held which role when).
ROSTER_FIELDS = {
    "person_id": {"type": "id", "label": "Person / Benutzer-ID", "aliases": ["user_id", "Benutzer", "Benutzer-ID", "Mitarbeiter", "Mitarbeiter-ID", "Personalnummer", "Login", "User", "Genehmiger", "Name"]},
    "role": {"type": "text", "label": "Rolle / Funktion", "aliases": ["Rolle", "Role", "Funktion", "Stufe", "Level", "Berechtigung", "Position", "Grade", "Stelle", "Jobtitel", "Job Title", "Titel"]},
    "valid_from": {"type": "datetime", "label": "Gültig ab", "aliases": ["gültig ab", "valid from", "von", "Beginn", "Start", "Eintritt in Rolle"]},
    "valid_to": {"type": "datetime", "label": "Gültig bis", "aliases": ["gültig bis", "valid to", "bis", "Ende", "End", "Austritt aus Rolle"]},
    "system": {"type": "id", "label": "System (optional)", "aliases": ["Applikation", "Application", "Zielsystem"]},
    "person_name": {"type": "text", "label": "Name oder E-Mail (optional, zweite Kennung)",
                    "aliases": ["Name", "Vollständiger Name", "Mitarbeitername", "Display Name", "E-Mail", "Email", "Mail"]},
}
ROLES = {"evidence": "Vorgangsnachweis (zu Stichprobe)", "population": "Population / Grundgesamtheit",
         "roster": "Berechtigungs-/Rollenliste", "context": "Nur Kontext (keine Regelprüfung)"}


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
    require_timezone: bool = False
    description: str = ""
    process: str = ""
    manual_checks: list = dc_field(default_factory=list)
    assumptions: list = dc_field(default_factory=list)

    @classmethod
    def load(cls, raw):
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("Kontrolldatei zu gross.")
        d = json.loads(raw)
        if d.get("schema_version") != 2:
            raise ValueError("Kontrolldatei benötigt schema_version: 2.")
        d = dict(d)
        d.setdefault("timezone", "Europe/Zurich")
        d.setdefault("id_case_sensitive", False)
        if not isinstance(d.get("fields"), dict):
            raise ValueError("fields muss ein Objekt mit Felddefinitionen sein.")
        d["fields"] = {**BASE_FIELDS, **d["fields"]}
        d = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        control = cls(**d)
        control.validate()
        return control

    # ---------- validation ----------
    def validate(self):
        self.validate_header()
        if not isinstance(self.rules, list) or len(self.rules) > 40:
            raise ValueError("Kontrolle benötigt höchstens 40 Regeln.")
        if not self.rules and not self.manual_checks:
            raise ValueError("Mindestens ein Prüfkriterium (Regel oder manueller Prüfpunkt) ist erforderlich.")
        ids = set()
        for r in self.rules:
            self.validate_rule(r)
            if r["id"] in ids:
                raise ValueError(f"Regel-ID {r['id']} ist doppelt.")
            ids.add(r["id"])

    def validate_header(self):
        if not all(isinstance(getattr(self, k), str) and getattr(self, k).strip() for k in ["control_id", "title", "objective", "timezone"]):
            raise ValueError("Kontroll-ID, Titel, Objective und Zeitzone ausfüllen.")
        if not isinstance(self.system, str) or not isinstance(self.period_start, str) or not isinstance(self.period_end, str):
            raise ValueError("System und Periode als Text angeben (leer = nicht eingeschränkt).")
        if bool(self.period_start) != bool(self.period_end):
            raise ValueError("Prüfperiode: Beginn und Ende angeben oder beide leer lassen.")
        if self.period_start and parse_time(self.period_start) >= parse_time(self.period_end):
            raise ValueError("Prüfperiode ist ungültig.")
        ZoneInfo(self.timezone)
        if type(self.id_case_sensitive) is not bool:
            raise ValueError("id_case_sensitive muss true oder false sein.")
        if not isinstance(self.match_fields, list) or len(set(self.match_fields)) != len(self.match_fields) or "system" not in self.match_fields:
            raise ValueError("match_fields muss eindeutige Schlüssel einschliesslich system enthalten.")
        if not set(self.match_fields) <= {"user_id", "system", "reference_id"} or not ({"user_id", "reference_id"} & set(self.match_fields)):
            raise ValueError("Zuordnung: system plus user_id und/oder reference_id wählen.")
        if not 1 <= len(self.fields) <= 40:
            raise ValueError("Zwischen 1 und 40 Zielfeldern erforderlich.")
        for field, spec in self.fields.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,49}", field) or not isinstance(spec, dict) or spec.get("type") not in TYPES:
                raise ValueError(f"Ungültige Felddefinition: {field}")
            if field in BASE_FIELDS and spec["type"] != "id":
                raise ValueError(f"Schlüsselfeld {field} benötigt type: id.")
            if not isinstance(spec.get("aliases", []), list) or not all(isinstance(v, str) for v in spec.get("aliases", [])):
                raise ValueError(f"aliases für {field} muss eine Textliste sein.")
            if spec["type"] == "enum" and (not isinstance(spec.get("values"), list) or not spec["values"] or not all(isinstance(x, str) for x in spec["values"])):
                raise ValueError(f"Erlaubte Textwerte für {field} definieren.")

    def validate_rule(self, r):
        if not isinstance(r, dict) or set(r) - RULE_KEYS:
            raise ValueError("Unbekannte Regelparameter: " + ", ".join(sorted(set(r) - RULE_KEYS)) if isinstance(r, dict) else "Regel ist kein Objekt.")
        if not isinstance(r.get("id"), str) or not r["id"].strip() or not isinstance(r.get("label"), str) or not r["label"].strip():
            raise ValueError("Jede Regel braucht eine ID und eine Beschreibung.")
        if r.get("op") not in OPS:
            raise ValueError(f"Nicht unterstützter Prüfoperator: {r.get('op')}")
        if "when" in r:
            Formula(r["when"])
        if r["op"] == "lookup":
            keys = r.get("keys")
            if not isinstance(keys, dict) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
                raise ValueError("lookup: keys als {\"Spalte der Referenztabelle\": \"evidence.feld\"} angeben.")
            for v in keys.values():
                if isinstance(v, str) and v.split(".", 1)[0] in {"evidence", "sample"}:
                    self.ref_type(v)
                elif not isinstance(v, (str, int, float, bool)):
                    raise ValueError("lookup: Schlüsselwerte als Feldreferenz oder einfache Konstante angeben.")
            if "result" in r and (not isinstance(r["result"], str) or not r["result"].strip()):
                raise ValueError("lookup: result ist der Spaltenname des Soll-Werts.")
            if "result" in r:
                self.ref_type(r.get("left"))
            if "right" in r or "value" in r:
                raise ValueError("lookup verwendet keys und result, nicht right/value.")
            return self._validate_common(r)
        if r["op"] == "calc":
            self.ref_type(r.get("left"))
            Formula(r.get("expr"))
            if "tolerance" in r and (type(r["tolerance"]) not in {int, float} or not 0 <= r["tolerance"] < 1e12):
                raise ValueError("calc: tolerance als Zahl ≥ 0 angeben.")
            if "right" in r or "value" in r:
                raise ValueError("calc verwendet expr, nicht right/value.")
            return self._validate_common(r)
        left_type = self.ref_type(r.get("left"))
        if r["op"] == "authorized_at":
            if left_type != "id" or self.ref_type(r.get("at")) != "datetime":
                raise ValueError("authorized_at: left muss eine Personen-ID, at ein Zeitpunkt sein.")
            if not isinstance(r.get("roles", []), list) or not all(isinstance(x, str) and x.strip() for x in r.get("roles", [])):
                raise ValueError("authorized_at: roles als Liste von Rollenbegriffen angeben.")
            if "right" in r or "value" in r:
                raise ValueError("authorized_at verwendet at und roles, nicht right/value.")
        elif r["op"] == "within_deadline":
            if left_type != "datetime" or self.ref_type(r.get("right")) != "datetime":
                raise ValueError("within_deadline: left (Start) und right (Erledigung) müssen Zeitpunkte sein.")
            self.ref_type(r.get("by"))
            deadlines = r.get("deadlines")
            if not isinstance(deadlines, dict) or not deadlines:
                raise ValueError("within_deadline: deadlines je Kategorie angeben, z.B. {\"P1\": {\"hours\": 4}}.")
            for key, d in deadlines.items():
                if not isinstance(key, str) or not key.strip() or not isinstance(d, dict) or len(d) != 1 or \
                        next(iter(d)) not in {"hours", "days", "workdays"} or type(next(iter(d.values()))) not in {int, float} or \
                        not 0 < next(iter(d.values())) <= 100000:
                    raise ValueError(f"within_deadline: Frist für {key} als hours, days oder workdays angeben.")
            if "value" in r:
                raise ValueError("within_deadline verwendet right, by und deadlines, nicht value.")
        elif r["op"] != "exists":
            if ("right" in r) == ("value" in r):
                raise ValueError(f"Regel {r['id']}: entweder Vergleichsfeld oder Konstante angeben.")
            if "right" in r:
                self.ref_type(r["right"])
            elif not isinstance(r["value"], (str, int, float, bool, list)) or isinstance(r["value"], float) and not math.isfinite(r["value"]):
                raise ValueError("Regelkonstanten müssen einfache Werte sein.")
        self._validate_common(r)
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
        if r["op"] in {"before", "on_or_before", "after", "on_or_after", "within_hours"}:
            if left_type != "datetime" or ("right" in r and self.ref_type(r["right"]) != "datetime"):
                raise ValueError("Zeitvergleich benötigt Datumsfelder.")

    def _validate_common(self, r):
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

    def ref_type(self, ref):
        if not isinstance(ref, str) or "." not in ref:
            raise ValueError("Feldreferenzen als evidence.feld oder sample.feld angeben.")
        scope, field = ref.split(".", 1)
        if scope == "sample" and field in SAMPLE_TYPES:
            return SAMPLE_TYPES[field]
        if scope == "evidence" and field in self.fields:
            return self.fields[field]["type"]
        raise ValueError(f"Unbekannte Feldreferenz: {ref}")

    def checked_fields(self):
        """Evidence fields a rule or the linking actually uses. Only for these, differing values across partial
        evidence are a contradiction (e.g. creator in the master data vs. batch user in the run log is not)."""
        used = {f for f in self.match_fields}
        for r in self.rules:
            refs = [r.get(k) for k in ["left", "right", "at", "by"]] + list((r.get("keys") or {}).values())
            if isinstance(r.get("defer_failure_until"), dict):
                refs += [r["defer_failure_until"].get("event"), r["defer_failure_until"].get("observed")]
            used |= {x.split(".", 1)[1] for x in refs if isinstance(x, str) and x.startswith("evidence.")}
            for key in ["expr", "when"]:
                if r.get(key):
                    try:
                        used |= set(Formula(r[key]).names())
                    except FormulaError:
                        pass
        return used & set(self.fields)

    def uses_roster(self):
        return any(r["op"] == "authorized_at" for r in self.rules)

    def digest(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _clean_field_name(name):
    name = re.sub(r"[^a-z0-9_]", "_", str(name).strip().casefold())
    name = re.sub(r"_+", "_", name).strip("_")
    if not name or not name[0].isalpha():
        name = "f_" + name
    return name[:50]


def control_from_spec(spec: dict, description: str = "") -> FlexibleControl:
    """Build a control from a (model-proposed, user-edited) spec.

    Rules that cannot be executed are not dropped: they move to manual_checks with
    the technical reason, so they remain visible in the review and in the export.
    """
    spec = copy.deepcopy(spec or {})
    fields = {}
    for name, fs in (spec.get("fields") or {}).items():
        if not isinstance(fs, dict):
            continue
        clean = _clean_field_name(name)
        ftype = fs.get("type") if fs.get("type") in TYPES else "text"
        entry = {"type": "id" if clean in BASE_FIELDS else ftype, "label": str(fs.get("label") or clean)[:80],
                 "aliases": [str(a)[:80] for a in (fs.get("aliases") or []) if str(a).strip()][:30]}
        if ftype == "enum":
            entry["values"] = [str(v) for v in (fs.get("values") or []) if str(v).strip()] or ["ja", "nein"]
        fields[clean] = entry
    merged = {k: {**v, "aliases": list(dict.fromkeys(v["aliases"] + fields.get(k, {}).get("aliases", [])))} for k, v in BASE_FIELDS.items()}
    for k, v in fields.items():
        if k not in merged:
            merged[k] = v
    match = [m for m in (spec.get("match_fields") or []) if m in {"user_id", "system", "reference_id"}]
    if "system" not in match:
        match.append("system")
    if not {"user_id", "reference_id"} & set(match):
        match.insert(0, "reference_id")
    period_start, period_end = str(spec.get("period_start") or ""), str(spec.get("period_end") or "")
    manual = []
    for m in spec.get("manual_checks") or []:
        if isinstance(m, dict) and str(m.get("text", "")).strip():
            manual.append({"id": str(m.get("id") or f"M{len(manual)+1}")[:20], "text": str(m["text"])[:500],
                           "reason": str(m.get("reason") or "Nicht automatisiert prüfbar")[:500]})
        elif isinstance(m, str) and m.strip():
            manual.append({"id": f"M{len(manual)+1}", "text": m[:500], "reason": "Nicht automatisiert prüfbar"})
    try:
        for value in [period_start, period_end]:
            if value:
                parse_time(value)
    except ValueError:
        manual.append({"id": f"M{len(manual)+1}", "text": f"Prüfperiode {period_start} – {period_end}",
                       "reason": "Periode ohne eindeutige Zeitzone; nicht automatisch angewendet."})
        period_start = period_end = ""
    control = FlexibleControl(
        schema_version=2, control_id=str(spec.get("control_id") or "KTRL-01")[:40],
        title=str(spec.get("title") or "Kontrolle aus Beschreibung")[:200], system=str(spec.get("system") or "")[:80],
        period_start=period_start, period_end=period_end,
        objective=str(spec.get("objective") or description or "Kontrolle gemäss Beschreibung")[:2000],
        timezone=str(spec.get("timezone") or "Europe/Zurich"), match_fields=match, fields=merged, rules=[],
        id_case_sensitive=bool(spec.get("id_case_sensitive", False)), require_timezone=spec.get("require_timezone") is True,
        description=description[:5000],
        process=str(spec.get("process") or "")[:120], manual_checks=manual,
        assumptions=[str(a)[:500] for a in (spec.get("assumptions") or []) if str(a).strip()][:20])
    try:
        ZoneInfo(control.timezone)
    except Exception:
        control.timezone = "Europe/Zurich"
    control.validate_header()
    seen = set()
    for raw in spec.get("rules") or []:
        rule = {k: v for k, v in (raw or {}).items() if v is not None and v != "" and k != "active"} if isinstance(raw, dict) else raw
        if isinstance(raw, dict) and raw.get("active") is False:
            continue
        try:
            if isinstance(rule, dict):
                for key in ["left", "right", "at"]:
                    if isinstance(rule.get(key), str) and rule[key] and "." not in rule[key]:
                        rule[key] = "evidence." + _clean_field_name(rule[key])
                    elif isinstance(rule.get(key), str) and rule[key].startswith("evidence."):
                        rule[key] = "evidence." + _clean_field_name(rule[key].split(".", 1)[1])
                if isinstance(rule.get("keys"), dict):
                    rule["keys"] = {k: ("evidence." + _clean_field_name(v) if isinstance(v, str) and _clean_field_name(v) in control.fields
                                        and "." not in v else v) for k, v in rule["keys"].items()}
                rule["id"] = str(rule.get("id") or f"R{len(control.rules)+1}")
                while rule["id"] in seen:
                    rule["id"] += "_"
            control.validate_rule(rule)
            seen.add(rule["id"])
            control.rules.append(rule)
        except (ValueError, TypeError, KeyError) as exc:
            label = rule.get("label") if isinstance(rule, dict) else str(rule)
            control.manual_checks.append({"id": (rule.get("id") if isinstance(rule, dict) else None) or f"M{len(control.manual_checks)+1}",
                                          "text": str(label or "Unbekannte Regel")[:500],
                                          "reason": "Technisch nicht ausführbar: " + str(exc)})
    control.validate()
    return control


def label_ref(ref):
    return ref.replace("evidence.", "Nachweis: ").replace("sample.", "Stichprobe: ") if isinstance(ref, str) else ref


def rule_text(rule, control=None):
    """Readable German description of a rule for the confirmation step."""
    label = lambda ref: ref.replace("evidence.", "Nachweis: ").replace("sample.", "Stichprobe: ") if isinstance(ref, str) else ref
    op = rule["op"]
    cond = f" – nur wenn {rule['when']}" if rule.get("when") else ""
    return _rule_text(rule, label, op) + cond


def _rule_text(rule, label, op):
    if op == "lookup":
        keys = ", ".join(f"{k} = {label(v)}" for k, v in rule["keys"].items())
        if rule.get("result"):
            return f"{label(rule['left'])} entspricht «{rule['result']}» aus der Referenztabelle für {keys}"
        return f"Eintrag in der Referenztabelle vorhanden mit {keys}"
    if op == "calc":
        tol = f", Toleranz {rule['tolerance']:g}" if "tolerance" in rule else ""
        return f"{label(rule['left'])} = nachgerechnet {rule['expr']}{tol}"
    if op == "authorized_at":
        roles = ", ".join(rule.get("roles", [])) or "beliebige Rolle"
        return f"{label(rule['left'])} war am {label(rule['at'])} laut Berechtigungsliste gültig berechtigt (Rolle enthält: {roles})"
    if op == "exists":
        return f"{label(rule['left'])} ist vorhanden" + (" (fehlt = Ausnahme)" if rule.get("missing") == "fail" else "")
    if op == "within_deadline":
        parts = ", ".join(f"{k}: {deadline_text(d)}" for k, d in rule.get("deadlines", {}).items())
        return f"{label(rule['right'])} innerhalb der Frist ab {label(rule['left'])}, je nach {label(rule['by'])} ({parts})"
    other = label(rule["right"]) if "right" in rule else json.dumps(rule.get("value"), ensure_ascii=False)
    text = f"{label(rule['left'])} {OP_LABELS[op]} {other}"
    if op == "within_hours":
        text += f" (max. {rule['max']} h" + (f", min. {rule['min']} h" if "min" in rule else "") + ")"
    return text


def sample_table(raw, name="samples.csv"):
    """Read the internal sample with any column names; the header row is detected automatically."""
    header = suggest_header_row(name, raw, SAMPLE_FIELDS)
    return read_table(name, raw, None, header)


_ID_LIKE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/#-]*")


def id_column_profile(table, column, hints=()):
    """How much a column looks like a unique key: share of ID-like values (letters/digits without spaces, at
    least one digit), uniqueness, and how many values occur in the names of the uploaded evidence files."""
    values = [text_value(r.get(column)) for r in table.rows]
    values = [v for v in values if v]
    if not values:
        return {"id_like": 0.0, "unique": False, "hits": 0}
    id_like = sum(1 for v in values if _ID_LIKE.fullmatch(v) and re.search(r"\d", v) and re.search(r"[A-Za-z]", v)
                  and not parse_number_safe(v)) / len(values)
    names = [identity(h) for h in hints]
    hits = sum(1 for v in values if len(v) >= 4 and any(identity(v) in n for n in names))
    return {"id_like": id_like, "unique": len(set(values)) == len(values), "hits": hits}


def parse_number_safe(text):
    try:
        parse_number(text)
        return True
    except (ValueError, TypeError, ArithmeticError):
        return False


def propose_sample_mapping(table, hints=()):
    """Proposal internal field → column letter ("" = no column). The user confirms or corrects it.

    First by column names (aliases). The key for linking (Vorgangs-ID) is additionally checked against the
    values: a column with unique ID-like values that also occur in the evidence file names (hints) is preferred,
    so e.g. «Vertrags-ID» is found even without a known column name and a category column is never the key.
    """
    ranked = suggest_columns(table, SAMPLE_FIELDS)
    candidates = sorted(((r["score"], f, r["column"]) for f, rs in ranked.items() for r in rs if r["score"] >= 65), reverse=True)
    mapping, used = {f: "" for f in SAMPLE_FIELDS}, set()
    for score, field, col in candidates:
        if not mapping[field] and col not in used:
            mapping[field], used = col, used | {col}
    profiles = {c: id_column_profile(table, c, hints) for c in table.columns}
    keys = [c for c, p in profiles.items() if p["unique"] and p["id_like"] >= 0.9]
    best = max(keys, key=lambda c: (profiles[c]["hits"], profiles[c]["id_like"]), default="")
    ref = mapping["reference_id"]
    if best and best != ref and best != mapping["user_id"]:
        current = profiles.get(ref) if ref else None
        # No key column by name, or the evidence names clearly point to another column.
        if not ref and not mapping["user_id"] or current and profiles[best]["hits"] > max(current["hits"], 0) * 2 and profiles[best]["hits"] >= 1:
            if mapping["sample_id"] == best:
                mapping["sample_id"] = ""
            mapping["reference_id"] = best
    return mapping


def load_samples(table, control, mapping, system_constant=""):
    """Samples from any table. mapping: internal field → column letter or "".

    Without a sample number the rows are numbered S01, S02, … in file order. Without a system column the
    given constant is used; if that is empty too, the system is not used for linking (ANY_SYSTEM).
    Unmapped columns stay visible as additional sample information.
    """
    unknown = [c for c in mapping.values() if c and c not in table.columns]
    if unknown:
        raise ValueError("Unbekannte Spalte in der Zuordnung: " + ", ".join(unknown))
    keys = [k for k in control.match_fields if k != "system"]
    missing = [SAMPLE_FIELDS[k]["label"] for k in keys if not mapping.get(k)]
    if missing:
        raise ValueError("Stichprobe: Spalte für " + ", ".join(missing) + " zuordnen (Zuordnungsschlüssel der Kontrolle).")
    used = {c for c in mapping.values() if c}
    samples, seen = [], set()
    width = max(2, len(str(len(table.rows))))
    for index, row in enumerate(table.rows, 1):
        values = {}
        for field in SAMPLE_FIELDS:
            col = mapping.get(field)
            values[field] = text_value(row.get(col)) if col else ""
        if not values["sample_id"]:
            if mapping.get("sample_id"):
                raise ValueError(f"Zeile {row['_row']}: Sample-Nr. fehlt.")
            values["sample_id"] = f"S{index:0{width}d}"
        if values["sample_id"] in seen:
            raise ValueError(f"Sample-Nr. {values['sample_id']} ist doppelt vorhanden.")
        seen.add(values["sample_id"])
        if not values["system"]:
            values["system"] = text_value(system_constant) or ANY_SYSTEM
        if any(not values[k] for k in keys):
            raise ValueError(f"Sample {values['sample_id']}: Zuordnungsschlüssel ({', '.join(keys)}) fehlt.")
        raw_event = row.get(mapping["event_at"]) if mapping.get("event_at") else None
        values["event_at"] = parse_datetime(raw_event, control.timezone, "DMY")[0] if text_value(raw_event) else None
        values.update(employee_id=values["user_id"], termination_at=values["event_at"],
                      sample_ref=f"Interne Stichprobe / Zeile {row['_row']}", _legacy=False,
                      _extra={table.columns[c]: text_value(row.get(c)) for c in table.columns if c not in used and text_value(row.get(c))})
        samples.append(values)
    if not samples:
        raise ValueError("Die Stichprobe ist leer.")
    return samples


def load_fixed_samples(raw, control, name="samples.csv"):
    """Compatibility: sample file with the internal column names."""
    table = sample_table(raw, name)
    return load_samples(table, control, propose_sample_mapping(table))


def _resolve(ref, sample, record):
    scope, field = ref.split(".", 1)
    if scope == "sample":
        value = sample.get(field)
        return value, "datetime" if field == "event_at" else None, None, field in sample
    return record.get(field), record.get("_precision", {}).get(field), record.get("_errors", {}).get(field), field in record


def person_keys(ref, sample, record, case_sensitive=False):
    """All exact keys of a person reference: the identifier and an attached display name, if any."""
    scope, field = ref.split(".", 1)
    source = sample if scope == "sample" else record
    values = [source.get(field), (source.get("_alias") or {}).get(field)]
    return {identity(v, case_sensitive) for v in values if text_value(v)}


def roster_keys(row, case_sensitive=False):
    values = [row.get("person_id"), (row.get("_alias") or {}).get("person_id"), row.get("person_name")]
    return {identity(v, case_sensitive) for v in values if text_value(v)}


def _bound(value, precision, zone, end):
    """Validity bounds: a date-only bound covers the whole local day."""
    dt = parse_time(value)
    if precision == "date":
        local = dt.astimezone(zone).date()
        dt = datetime.combine(local, time.max if end else time.min, tzinfo=zone).astimezone(timezone.utc)
    return dt


def evaluate_authorization(rule, control, sample, record, roster):
    result = {"rule_id": rule["id"], "label": rule["label"], "status": OPEN, "reason": "", "left": None, "right": None, "sources": []}
    person, _, perr, _ = _resolve(rule["left"], sample, record)
    at, atp, aerr, _ = _resolve(rule["at"], sample, record)
    result["left"], result["right"] = person, at
    if perr or aerr:
        result["reason"] = "Konvertierung unklar: " + (perr or aerr)
        return result
    if not text_value(person) or not text_value(at):
        result["reason"] = "Person oder Zeitpunkt fehlt im Nachweis."
        return result
    if roster is None:
        result["reason"] = "Keine bestätigte Berechtigungsliste vorhanden. Rollenliste mit Gültigkeiten nachfordern."
        return result
    zone = ZoneInfo(control.timezone)
    at_dt = parse_time(at)
    # Exact match on the identifier or the full name/e-mail; no partial or similarity matching.
    keys = person_keys(rule["left"], sample, record, control.id_case_sensitive)
    rows = [r for r in roster if roster_keys(r, control.id_case_sensitive) & keys]
    persons = {identity(r.get("person_id") or r.get("person_name"), control.id_case_sensitive) for r in rows}
    if len(persons) > 1:
        result["reason"] = "Mehrere Personen der Berechtigungsliste passen (" + ", ".join(sorted(persons)) + "). Eindeutige Kennung klären."
        return result
    if not rows:
        result["status"] = EXCEPTION if rule.get("missing") == "fail" else OPEN
        result["reason"] = "Person nicht in der bestätigten Berechtigungsliste. Vollständigkeit der Liste und Berechtigung klären."
        return result
    terms = [t.casefold() for t in rule.get("roles", [])]
    valid, unclear, other = [], [], []
    for r in rows:
        if text_value(r.get("system")) and identity(r["system"], control.id_case_sensitive) != identity(sample.get("system"), control.id_case_sensitive):
            continue
        role = text_value(r.get("role"))
        if r["_errors"].get("role") or terms and not role:
            unclear.append(r)
            continue
        if terms and not any(t in role.casefold() for t in terms):
            other.append(r)
            continue
        if r["_errors"].get("valid_from") or r["_errors"].get("valid_to") or not r.get("valid_from"):
            unclear.append(r)
            continue
        start = _bound(r["valid_from"], r["_precision"].get("valid_from"), zone, False)
        end = _bound(r["valid_to"], r["_precision"].get("valid_to"), zone, True) if r.get("valid_to") else None
        if atp == "date":
            day = at_dt.astimezone(zone).date()
            lo, hi = datetime.combine(day, time.min, tzinfo=zone), datetime.combine(day, time.max, tzinfo=zone)
            inside_all = start <= lo and (end is None or hi <= end)
            inside_any = start <= hi and (end is None or lo <= end)
            if inside_all:
                valid.append(r)
            elif inside_any:
                unclear.append(r)  # Same-day boundary without time of day: not decidable.
            else:
                other.append(r)
        elif start <= at_dt and (end is None or at_dt <= end):
            valid.append(r)
        else:
            other.append(r)
    used = valid or unclear or other
    result["sources"] = [r["_source"] for r in used]
    describe = lambda r: f"{text_value(r.get('role')) or '?'} ({(r.get('valid_from') or '?')[:10]} – {(r.get('valid_to') or 'offen')[:10]}; {r['_source']['name']} / {r['_source']['locator']})"
    if valid:
        result["status"] = OK
        result["reason"] = "Berechtigt gemäss " + "; ".join(describe(r) for r in valid[:3])
    elif unclear:
        result["reason"] = "Berechtigung nicht eindeutig (fehlende/unklare Gültigkeit oder Rolle): " + "; ".join(describe(r) for r in unclear[:3])
    else:
        result["status"] = EXCEPTION
        result["reason"] = "Zum Zeitpunkt keine gültige Berechtigung mit geforderter Rolle: " + "; ".join(describe(r) for r in other[:3])
        held = [r for r in other if r.get("valid_from") and _bound(r["valid_from"], r["_precision"].get("valid_from"), zone, False) <= at_dt
                and (not r.get("valid_to") or at_dt <= _bound(r["valid_to"], r["_precision"].get("valid_to"), zone, True))]
        role_then = text_value(held[0].get("role")) if held else "keine gültige Rolle"
        result["short"] = f"{person} am {local_time(at, control.timezone)[:10]} nicht berechtigt (damals: {role_then})"
    return result


def deadline_text(d):
    unit, n = next(iter(d.items()))
    n = int(n) if float(n).is_integer() else n
    return {"hours": f"{n} Stunden", "days": f"{n} Kalendertage", "workdays": f"{n} Arbeitstage"}[unit]


def add_deadline(start, d, zone):
    """Due time: calendar hours/days, or working days (Mon–Fri, same local time; holidays not deducted)."""
    unit, n = next(iter(d.items()))
    if unit == "hours":
        return start + timedelta(hours=n)
    if unit == "days":
        return start + timedelta(days=n)
    local = start.astimezone(zone)
    day, left = local, int(math.ceil(n))
    while left:
        day += timedelta(days=1)
        if day.weekday() < 5:
            left -= 1
    return day.astimezone(timezone.utc)


def _category(value, deadlines):
    """Deadline key for a category value («3 - Medium», «P3», «Medium» → «P3»); see match_category."""
    return match_category(value, list(deadlines))


def evaluate_deadline(rule, control, sample, record, now=None):
    result = {"rule_id": rule["id"], "label": rule["label"], "status": OPEN, "reason": "", "left": None, "right": None}
    zone = ZoneInfo(control.timezone)
    start, sp, serr, sknown = _resolve(rule["left"], sample, record)
    end, ep, eerr, _ = _resolve(rule["right"], sample, record)
    cat, _, cerr, _ = _resolve(rule["by"], sample, record)
    result["left"], result["right"] = start, end
    if serr or eerr or cerr:
        result["reason"] = "Konvertierung unklar: " + (serr or eerr or cerr)
        return result
    if not text_value(start):
        result["status"] = EXCEPTION if sknown and rule.get("missing") == "fail" else OPEN
        result["reason"] = "Benötigter Wert fehlt oder wurde nicht zugeordnet."
        return result
    key = _category(cat, rule["deadlines"])
    if not key:
        result["reason"] = f"Frist für «{text_value(cat) or 'ohne Kategorie'}» nicht definiert. Kategorie klären."
        result["short"] = f"{rule['label']}: Kategorie «{text_value(cat) or 'fehlt'}» ohne definierte Frist"
        return result
    d = rule["deadlines"][key]
    due = add_deadline(parse_time(start), d, zone)
    result["due"] = due.isoformat()
    when = lambda v: local_time(v if isinstance(v, str) else v.isoformat(), control.timezone)
    if text_value(end):
        if ep == "date":
            done = datetime.combine(parse_time(end).astimezone(zone).date(), time.max, tzinfo=zone).astimezone(timezone.utc)
        else:
            done = parse_time(end)
        if done <= due:
            result["status"], result["reason"] = OK, "Definierte Regel erfüllt."
        elif ep == "date" and parse_time(end).astimezone(zone).date() == due.astimezone(zone).date():
            result["reason"] = "Nur Datum vorhanden; am Fälligkeitstag erledigt, Uhrzeit fehlt."
        else:
            result["status"] = EXCEPTION
            result["reason"] = "Frist überschritten."
            result["short"] = f"{rule['label']}: {key} ({deadline_text(d)}) fällig {when(due)}, erledigt {when(end)}"
        return result
    now = now or datetime.now(timezone.utc)
    if due < now:
        result["status"] = EXCEPTION
        result["reason"] = "Nicht erledigt und Frist abgelaufen."
        result["short"] = f"{rule['label']}: nicht erledigt, {key}-Frist ({deadline_text(d)}) am {when(due)} abgelaufen"
    else:
        result["reason"] = "Noch nicht erledigt; Frist läuft noch."
    return result


def values_agree(a, b, kind, case_sensitive=False):
    """Two partial evidence values mean the same: equal, or the same code with/without description."""
    if kind in {"id", "text", "enum"}:
        return identity(a, case_sensitive) == identity(b, case_sensitive) or same_text(a, b)
    return a == b


def fill_from_sample(record, sample, control):
    """Fields the evidence does not show are taken from the internal sample if a column clearly carries them
    (same name, label or alias), e.g. line of business or reporting date. Evidence values always take precedence;
    taken values are listed in record["_from_sample"]."""
    extras = sample.get("_extra") or {}
    if not extras:
        return record
    by_key = {}
    for column, value in extras.items():
        by_key.setdefault(name_key(column), (column, value))
    for field, spec in control.fields.items():
        if field in BASE_FIELDS or record.get(field) not in (None, "") or field in record.get("_errors", {}):
            continue
        hit = next((by_key[k] for k in sorted(_aliases(field, spec)) if k in by_key), None)
        if not hit:
            continue
        try:
            value, precision = convert_value(hit[1], spec, control.timezone)
        except (ValueError, TypeError, ArithmeticError):
            continue
        if value is None:
            continue
        record[field] = value
        if precision:
            record.setdefault("_precision", {})[field] = precision
        record.setdefault("_from_sample", {})[field] = hit[0]
    return record


def _guess(text, zone):
    """Value of a sample column without a declared type: number, date or text."""
    try:
        return float(parse_number(text))
    except (ValueError, TypeError, ArithmeticError):
        pass
    try:
        value, _ = parse_datetime(text, zone, "DMY")
        return parse_time(value).astimezone(ZoneInfo(zone))
    except (ValueError, TypeError):
        return text_value(text)


def formula_variables(control, sample, record):
    """Name → value for formulas: evidence fields, sample fields, then sample columns (by name)."""
    zone = ZoneInfo(control.timezone)
    extras = {name_key(k): v for k, v in (sample.get("_extra") or {}).items()}

    def typed(value, kind):
        if value is None or value == "":
            return None
        if kind == "datetime":
            return parse_time(value).astimezone(zone)
        if kind == "number":
            return float(Decimal(str(value)))
        return value

    def get(name):
        if not name.startswith("_") and name in record:
            if name in record.get("_errors", {}):
                raise FormulaError(f"Wert «{name}» unsicher: {record['_errors'][name]}")
            return typed(record.get(name), control.fields.get(name, {}).get("type"))
        if name in SAMPLE_TYPES and sample.get(name):
            return typed(sample.get(name), SAMPLE_TYPES[name])
        if name_key(name) in extras:
            return _guess(extras[name_key(name)], control.timezone)
        return None
    return get


def rule_applies(rule, control, sample, record, tables=None):
    """True/False for the rule's condition («when»); None if it cannot be decided (rule is then applied)."""
    if not rule.get("when"):
        return True
    try:
        return bool(Formula(rule["when"]).evaluate(formula_variables(control, sample, record), tables or [], lenient=True))
    except FormulaError:
        return None


def _key_values(rule, sample, record):
    pairs = []
    for column, ref in rule["keys"].items():
        if isinstance(ref, str) and ref.split(".", 1)[0] in {"evidence", "sample"}:
            value, _, error, _ = _resolve(ref, sample, record)
            if error:
                raise FormulaError(f"{ref.split('.', 1)[1]} unsicher: {error}")
            if value in (None, ""):
                raise Missing(ref.split(".", 1)[1])
            pairs.append((column, value))
        else:
            pairs.append((column, ref))
    return pairs


def evaluate_lookup(rule, control, sample, record, tables):
    result = {"rule_id": rule["id"], "label": rule["label"], "status": OPEN, "reason": "", "left": None, "right": None, "sources": []}
    try:
        pairs = _key_values(rule, sample, record)
        expected, source = table_lookup(tables, rule.get("result", ""), pairs, rule.get("table", ""))
    except Missing as exc:
        result["reason"] = f"Benötigter Wert fehlt oder wurde nicht zugeordnet ({exc.name})."
        return result
    except NoEntry as exc:
        if not rule.get("result") and rule.get("on_failure") != "open":
            result["status"] = EXCEPTION
            result["short"] = f"{rule['label']}: {exc}"
        result["reason"] = str(exc)[0].upper() + str(exc)[1:] + "."
        return result
    except FormulaError as exc:
        result["reason"] = str(exc)[0].upper() + str(exc)[1:] + "."
        result["short"] = f"{rule['label']}: {exc}"
        return result
    result["sources"] = [source]
    where = f"{source['name']} / {source['locator']}"
    if not rule.get("result"):
        result["status"], result["reason"] = OK, f"Eintrag vorhanden ({where})."
        return result
    left, _, error, known = _resolve(rule["left"], sample, record)
    result["left"], result["right"] = left, text_value(expected)
    if error:
        result["reason"] = "Konvertierung unklar: " + error
        return result
    if left in (None, ""):
        result["status"] = EXCEPTION if known and rule.get("missing") == "fail" else OPEN
        result["reason"] = "Benötigter Wert fehlt oder wurde nicht zugeordnet."
        return result
    if same(left, expected):
        result["status"], result["reason"] = OK, f"Entspricht Soll-Wert {text_value(expected)} ({where})."
    else:
        result["status"] = OPEN if rule.get("on_failure") == "open" else EXCEPTION
        result["reason"] = f"Ist {text_value(left)}, Soll {text_value(expected)} gemäss {where}."
        result["short"] = f"{rule['label']}: {text_value(left)} statt {text_value(expected)} (Soll gemäss {source['name']})"
    return result


def _half_unit(value):
    text = text_value(value)
    if "e" in text.casefold():
        return 0.0
    decimals = len(text.split(".", 1)[1]) if "." in text else 0
    return 0.5 * 10 ** -decimals


def _fmt_number(x):
    return f"{x:,.6f}".rstrip("0").rstrip(".").replace(",", "’")


def evaluate_calc(rule, control, sample, record, tables):
    result = {"rule_id": rule["id"], "label": rule["label"], "status": OPEN, "reason": "", "left": None, "right": None, "sources": []}
    formula = Formula(rule["expr"])
    try:
        expected = as_number(formula.evaluate(formula_variables(control, sample, record), tables or []))
    except Missing as exc:
        result["reason"] = f"Benötigter Wert fehlt oder wurde nicht zugeordnet ({exc.name})."
        return result
    except FormulaError as exc:
        result["reason"] = f"Nachrechnung nicht möglich: {exc}."
        result["short"] = f"{rule['label']}: Nachrechnung nicht möglich ({exc})"
        return result
    result["sources"] = list(getattr(formula, "sources", []))
    left, _, error, known = _resolve(rule["left"], sample, record)
    result["left"], result["right"] = left, _fmt_number(expected)
    if error:
        result["reason"] = "Konvertierung unklar: " + error
        return result
    if left in (None, ""):
        result["status"] = EXCEPTION if known and rule.get("missing") == "fail" else OPEN
        result["reason"] = "Benötigter Wert fehlt oder wurde nicht zugeordnet."
        return result
    try:
        actual = as_number(left)
    except FormulaError as exc:
        result["reason"] = f"Vergleich nicht möglich: {exc}."
        return result
    # Tolerance: configured value, at least half a unit of the shown decimals (rounded figures are not a deviation).
    tol = max(float(rule.get("tolerance", 0)), _half_unit(left)) + 1e-12
    ok = abs(actual - expected) <= tol or abs(actual - expected * 100) <= tol  # also accepts percent notation (6.25 = 0.0625)
    if ok:
        result["status"], result["reason"] = OK, f"Nachgerechnet {_fmt_number(expected)}, ausgewiesen {text_value(left)}."
    else:
        result["status"] = OPEN if rule.get("on_failure") == "open" else EXCEPTION
        result["reason"] = f"Nachgerechnet {_fmt_number(expected)}, ausgewiesen {text_value(left)}."
        result["short"] = f"{rule['label']}: ausgewiesen {text_value(left)}, nachgerechnet {_fmt_number(expected)}"
    return result


def evaluate_rule(rule, control, sample, record, roster=None, tables=None):
    applies = rule_applies(rule, control, sample, record, tables)
    if applies is False:
        return {"rule_id": rule["id"], "label": rule["label"], "status": OK, "left": None, "right": None,
                "not_applicable": True, "reason": f"Nicht anwendbar (Bedingung «{rule['when']}» trifft nicht zu)."}
    result = _evaluate_rule(rule, control, sample, record, roster, tables)
    if applies is None:
        result["reason"] += f" Bedingung «{rule['when']}» nicht entscheidbar; Regel angewendet."
    return result


def _evaluate_rule(rule, control, sample, record, roster=None, tables=None):
    if rule["op"] == "lookup":
        return evaluate_lookup(rule, control, sample, record, tables or [])
    if rule["op"] == "calc":
        return evaluate_calc(rule, control, sample, record, tables or [])
    if rule["op"] == "authorized_at":
        return evaluate_authorization(rule, control, sample, record, roster)
    if rule["op"] == "within_deadline":
        return evaluate_deadline(rule, control, sample, record)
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
            if "right" in rule and lt != rt and {lt, rt} != {"id", "text"}:
                result["reason"] = "Die zu vergleichenden Felder haben unterschiedliche Datentypen."
                return result
            temporal = op in {"before", "on_or_before", "after", "on_or_after", "within_hours"}
            if temporal:
                if (lp == "date" or rp == "date") and rule.get("granularity", "datetime") != "date":
                    result["reason"] = "Nur Datum vorhanden; Uhrzeit fehlt für die Zeitprüfung. Keine Uhrzeit ergänzt."
                    return result
                left, right = parse_time(left), parse_time(right)
                if rule.get("granularity") == "date":
                    zone = ZoneInfo(control.timezone)
                    left, right = left.astimezone(zone).date(), right.astimezone(zone).date()
                if op == "within_hours":
                    hours = (left - right).total_seconds() / 3600
                    result["elapsed_hours"] = round(hours, 6)
                    if hours < 0 and "min" not in rule:
                        # Before the starting point: not "within the deadline" but implausible; clarify, never OK.
                        result["reason"] = f"{label_ref(rule['left'])} liegt {abs(hours):.1f} h vor {label_ref(rule['right'])}. Plausibilität klären."
                        result["short"] = f"{rule['label']}: Zeitpunkt liegt {abs(hours):.1f} h vor dem Ausgangszeitpunkt (unplausibel, klären)"
                        return result
                    passed = ("min" not in rule or hours >= rule["min"]) and hours <= rule["max"]
                else:
                    passed = {"before": lambda: left < right, "on_or_before": lambda: left <= right,
                              "after": lambda: left > right, "on_or_after": lambda: left >= right}[op]()
            else:
                if lt == "datetime" and (lp == "date" or rp == "date") and rule.get("granularity", "datetime") != "date":
                    result["reason"] = "Nur Datum vorhanden; Uhrzeit fehlt für den konfigurierten Vergleich."
                    return result
                def typed(value):
                    if lt in {"id", "text"}:
                        return identity(value, control.id_case_sensitive)
                    if lt == "number":
                        number = Decimal(str(value))
                        if not number.is_finite():
                            raise ValueError("Nicht endlicher Vergleichswert.")
                        return number
                    if lt == "boolean":
                        if type(value) is not bool:
                            raise ValueError("Boolesche Regelkonstante muss true oder false sein.")
                        return value
                    if lt == "datetime":
                        dt = parse_time(value)
                        return dt.astimezone(ZoneInfo(control.timezone)).date() if rule.get("granularity") == "date" else dt
                    return value
                left = typed(left)
                right = [typed(v) for v in right] if op in {"in", "not_in"} else typed(right)
                if op in {"equals", "not_equals"} and "right" in rule and {lt, rt} <= {"id", "text"}:
                    # Identifier or attached display name: a shared exact key counts as the same person.
                    shared = bool(person_keys(rule["left"], sample, record, control.id_case_sensitive)
                                  & person_keys(rule["right"], sample, record, control.id_case_sensitive))
                    left, right = shared, True
                    if op == "not_equals":
                        left, right = not shared, True
                    op_eff = "equals"
                else:
                    op_eff = op
                operations = {"equals": lambda: left == right, "not_equals": lambda: left != right,
                              "in": lambda: left in right, "not_in": lambda: left not in right,
                              "gte": lambda: left >= right, "lte": lambda: left <= right,
                              "gt": lambda: left > right, "lt": lambda: left < right}
                if op in {"gte", "lte", "gt", "lt"} and lt != "number":
                    raise ValueError("Grössenvergleich benötigt Zahlenfelder.")
                passed = operations[op_eff]()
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


class Linker:
    """Exact key linking of evidence rows to samples. No names, similarity or guesses."""

    def __init__(self, control, records):
        self.c = control
        self.norm = lambda x: identity(x, control.id_case_sensitive)
        self.keys = control.match_fields
        self.full, self.partial = {}, []
        self.by_nonsystem, self.rest_index = {}, {}
        for row in records:
            values = tuple(self.norm(row.get(k)) for k in self.keys)
            if all(values):
                self.full.setdefault(values, []).append(row)
                rest = tuple(v for k, v in zip(self.keys, values) if k != "system")
                self.by_nonsystem.setdefault(rest, []).append(row)
            elif any(values):
                self.partial.append((values, row))
            rest_values = tuple(v for k, v in zip(self.keys, values) if k != "system")
            if rest_values and all(rest_values):
                self.rest_index.setdefault(rest_values, []).append(row)
        self.used = set()

    def link(self, sample):
        values = tuple(self.norm(sample.get(k)) for k in self.keys)
        if "system" in self.keys and sample.get("system") == ANY_SYSTEM:
            # No system in the sample: link on the remaining keys only (system is not compared).
            rest = tuple(v for k, v in zip(self.keys, values) if k != "system")
            matches = [r for r in self.rest_index.get(rest, [])]
            for r in matches:
                self.used.add(id(r))
            return {"matches": matches, "other_system": [], "partial": []}
        matches = self.full.get(values, [])
        rest = tuple(v for k, v in zip(self.keys, values) if k != "system")
        matched = {id(r) for r in matches}
        other_system = [r for r in self.by_nonsystem.get(rest, []) if id(r) not in matched] if len(self.keys) > 1 else []
        partial = [row for vals, row in self.partial if all(not v or v == s for v, s in zip(vals, values))]
        for r in matches:
            self.used.add(id(r))
        return {"matches": matches, "other_system": other_system, "partial": partial}

    def unlinked(self, records):
        return [r for r in records if id(r) not in self.used]


def link_summary(link):
    notes = []
    if not link["matches"]:
        notes.append("Kein Nachweis mit exakt passendem Schlüssel")
    elif len(link["matches"]) > 1:
        files = {r["_source"]["name"] for r in link["matches"]}
        if len(files) == len(link["matches"]):
            notes.append(f"{len(files)} Teilnachweise aus verschiedenen Dateien (zusammengeführt)")
        else:
            notes.append(f"{len(link['matches'])} Treffer (Duplikate/Teilnachweise werden zusammengeführt und auf Widersprüche geprüft)")
    if link["other_system"]:
        notes.append(f"{len(link['other_system'])} Treffer nur in anderem System")
    if link["partial"]:
        notes.append(f"{len(link['partial'])} mögliche Treffer ohne vollständigen Schlüssel")
    return "; ".join(notes) or "Genau ein Treffer"


def link_preview(control, samples, records, population=None):
    linker = Linker(control, records)
    pop = Linker(control, population) if population is not None else None
    rows = []
    for s in samples:
        link = linker.link(s)
        rows.append({"sample_id": s["sample_id"], "user_id": s["user_id"], "system": s["system"],
                     "reference_id": s["reference_id"],
                     **({"In Population": population_note(pop.link(s))} if pop else {}),
                     "Treffer": len(link["matches"]),
                     "Fundstellen": "; ".join(f"{r['_source']['name']} / {r['_source']['locator']}" for r in link["matches"][:6]) + (" …" if len(link["matches"]) > 6 else ""),
                     "Hinweis": link_summary(link)})
    return rows, len(linker.unlinked(records))


def population_note(link):
    n = len(link["matches"])
    if n == 1:
        r = link["matches"][0]
        return "ja · " + r["_source"]["name"] + " / " + r["_source"]["locator"]
    if n > 1:
        return f"mehrdeutig ({n} Zeilen)"
    if link["other_system"]:
        return "nur in anderem System"
    return "nicht gefunden"


def pick_example(control, samples, records, population=None):
    """Representative sample for the one-time confirmation: unique evidence hit, preferably from a
    PDF/screenshot (hardest to read) and present in the population."""
    linker = Linker(control, records)
    pop = Linker(control, population) if population is not None else None
    best, best_score = None, -1
    for s in samples:
        link = linker.link(s)
        rows = link["matches"]
        if not rows or len({r["_source"]["name"] for r in rows}) != len(rows):
            continue
        score = 1 + (2 if any(r["_source"].get("kind") == "KI_ERKENNUNG" for r in rows) else 0) + \
            (1 if not any(r["_errors"] for r in rows) else 0) + (1 if len(rows) > 1 else 0)
        if pop and len(pop.link(s)["matches"]) == 1:
            score += 2
        if score > best_score:
            best, best_score = s["sample_id"], score
    return best or (samples[0]["sample_id"] if samples else None)


class FlexibleCase(AuditCase):
    flexible = True

    def __init__(self, control, samples, documents, records, receipts, input_errors=None, roster=None, population=None, tables=None):
        if not receipts or any(not r.get("confirmed_by") or not r.get("confirmed_at") for r in receipts):
            raise ValueError("Jeder Kundenimport benötigt eine dokumentierte menschliche Bestätigung.")
        super().__init__(control, samples, documents, input_errors)
        self.records, self.imports = records, receipts
        self.roster = roster
        self.population = population
        self.tables = tables or []
        self.log("Interpretation und Importzuordnungen bestätigt", "complete", "human",
                 {"control_digest": control.digest(), "imports": receipts})

    def dataset_digest(self):
        data = {"base": super().dataset_digest(), "records": self.records, "roster": self.roster, "tables": self.tables,
                "population": self.population, "imports": self.imports}
        return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()

    def sample_evidence(self):
        """All linked rows per sample, incl. duplicates, other-system and partial-key rows."""
        linker = Linker(self.control, self.records)
        out = []
        strip = lambda r: {**{k: v for k, v in r.items() if not k.startswith("_")}, "fundstelle": r["_source"]["name"] + " / " + r["_source"]["locator"],
                           **({"konvertierungsprobleme": r["_errors"]} if r["_errors"] else {}),
                           **({"nur_datum": [k for k, v in r["_precision"].items() if v == "date"]} if any(v == "date" for v in r["_precision"].values()) else {})}
        for s in self.samples:
            link = linker.link(s)
            out.append({"sample_id": s["sample_id"], "user_id": s["user_id"], "system": s["system"], "reference_id": s["reference_id"],
                        "event_at": s["event_at"], "verknuepfung": link_summary(link),
                        "treffer": [strip(r) for r in link["matches"]],
                        "treffer_anderes_system": [strip(r) for r in link["other_system"]],
                        "unvollstaendiger_schluessel": [strip(r) for r in link["partial"]]})
        return out

    def precheck(self):
        self.log("Prüfkriterien anwenden", "start", "rule_engine")
        c = self.control
        norm = lambda x: identity(x, c.id_case_sensitive)
        linker = Linker(c, self.records)
        pop = Linker(c, self.population) if self.population is not None else None
        findings = []
        for sample in self.samples:
            f = {"sample_id": sample["sample_id"], "user_id": sample["user_id"], "employee_id": sample["user_id"],
                 "system": sample["system"], "reference_id": sample["reference_id"], "event_at": sample["event_at"],
                 "termination_at": sample["event_at"], "sample_ref": sample["sample_ref"], "status": OPEN,
                 "reason": "", "sources": [], "rule_results": [], "elapsed_hours": None, "link": ""}
            in_system = not c.system or sample["system"] == ANY_SYSTEM or norm(sample["system"]) == norm(c.system)
            in_period = not c.period_start or not sample["event_at"] or parse_time(c.period_start) <= parse_time(sample["event_at"]) <= parse_time(c.period_end)
            link = linker.link(sample)
            f["link"] = link_summary(link)
            if not in_system or not in_period:
                f.update(status=OUTSIDE, reason="System oder Ereigniszeit ausserhalb der definierten Kontrolle.")
            elif self.input_errors:
                f["reason"] = "Nicht alle hochgeladenen Dateien konnten gelesen werden. Keine positive Beurteilung vor Klärung."
            elif not link["matches"]:
                f["reason"] = "Kein Nachweis zum bestätigten Zuordnungsschlüssel (" + ", ".join(c.match_fields) + "). Kein unscharfer ID-Abgleich."
                if link["other_system"]:
                    f["reason"] += " Treffer nur in anderem System: " + "; ".join(r["_source"]["name"] + " / " + r["_source"]["locator"] + " (" + text_value(r.get("system")) + ")" for r in link["other_system"][:5])
                    f["sources"] = [r["_source"] for r in link["other_system"]]
                if link["partial"]:
                    f["reason"] += f" {len(link['partial'])} mögliche Treffer ohne vollständigen Schlüssel."
                    f["sources"] += [r["_source"] for r in link["partial"]]
            else:
                matches = link["matches"]
                merged = {"_precision": {}, "_errors": {}, "_alias": {}}
                conflicts = []
                checked = c.checked_fields()
                for row in matches:
                    f["sources"].append(row["_source"])
                    for field, value in row.items():
                        if field.startswith("_") or field not in c.fields:
                            continue
                        if field in merged and merged[field] is not None and value is not None:
                            if not values_agree(merged[field], value, c.fields[field]["type"], c.id_case_sensitive) or \
                                    merged["_precision"].get(field) != row["_precision"].get(field):
                                if field in checked:
                                    conflicts.append(field)
                                continue  # keep the first value; differences in unchecked fields do not matter
                            if len(text_value(value)) < len(text_value(merged[field])):
                                merged[field] = value  # «EP-RA18» rather than «EP-RA18 – Risk Attaching kurz»
                            continue
                        if value is not None or field not in merged:
                            merged[field] = value
                            if field in row["_precision"]:
                                merged["_precision"][field] = row["_precision"][field]
                    merged["_errors"].update(row["_errors"])
                    merged["_alias"].update(row.get("_alias") or {})
                prefix = f"{len(matches)} Fundstellen, identische Werte. " if len(matches) > 1 and not conflicts else ""
                if conflicts:
                    f["reason"] = "Widersprüchliche Nachweise in: " + ", ".join(sorted(set(conflicts))) + ". Fundstellen: " + "; ".join(s["name"] + " / " + s["locator"] for s in f["sources"][:6]) + ". Historie klären."
                elif link["partial"]:
                    f["reason"] = f"Zusätzlich {len(link['partial'])} Zeilen ohne vollständigen Schlüssel, die zu diesem Sample gehören könnten. Zuordnung klären."
                    f["sources"] += [r["_source"] for r in link["partial"]]
                elif c.fields.get("as_of", {}).get("type") == "datetime" and merged.get("as_of") and parse_time(merged["as_of"]) > datetime.now(timezone.utc):
                    f["reason"] = "Exportstichtag liegt in der Zukunft."
                else:
                    fill_from_sample(merged, sample, c)
                    results = [evaluate_rule(rule, c, sample, merged, self.roster, self.tables) for rule in c.rules]
                    if pop:
                        plink = pop.link(sample)
                        note = population_note(plink)
                        results.insert(0, {"rule_id": "POP", "label": "Sample in Population enthalten", "left": sample["reference_id"] or sample["user_id"],
                                           "right": None, "status": OK if note.startswith("ja") else OPEN,
                                           "reason": "Population: " + note + ("" if note.startswith("ja") else ". Vollständigkeit/Herkunft der Stichprobe klären.")})
                    for r in results:
                        f["sources"] += r.pop("sources", [])
                    f["rule_results"] = results
                    states = {r["status"] for r in results}
                    f["status"] = EXCEPTION if EXCEPTION in states else OPEN if OPEN in states else OK
                    f["reason"] = prefix + "; ".join(r["label"] + ": " + r["reason"] for r in results)
                    f["elapsed_hours"] = next((r["elapsed_hours"] for r in results if "elapsed_hours" in r), None)
            f["summary"] = summarize_finding(f, c)
            findings.append(f)
        self.findings = findings
        self.log("Prüfkriterien angewendet", "complete", "rule_engine",
                 {"positions": len(findings), "records": len(self.records), "roster_rows": len(self.roster or []),
                  "unlinked_records": len(linker.unlinked(self.records))})
        return findings

    def draft_request(self):
        """Short e-mail draft with concrete questions to the client (never sent by the tool)."""
        if self.findings is None:
            self.precheck()
        c = self.control
        general, per_sample = [], []
        if c.uses_roster() and self.roster is None and any("Keine bestätigte Berechtigungsliste" in r.get("reason", "")
                                                          for f in self.findings for r in f.get("rule_results") or []):
            general.append("Bitte die Berechtigungsliste mit Rolle sowie «gültig ab / gültig bis» je Person für den Prüfzeitraum zustellen.")
        for m in c.manual_checks:
            general.append(f"{m['text']}: Bitte Nachweis bzw. kurze Erläuterung zustellen.")
        for f in self.findings:
            if f["status"] not in {OPEN, EXCEPTION}:
                continue
            ref = f.get("reference_id") or f.get("user_id")
            questions = []
            results = f.get("rule_results") or []
            if not results:
                reason = f["reason"]
                if reason.startswith("Kein Nachweis"):
                    questions.append("Bitte den Nachweis (z.B. Systemauszug oder Screenshot) zustellen" + (
                        "; vorhanden ist nur ein Eintrag in einem anderen System." if "anderem System" in reason else "."))
                elif reason.startswith("Widersprüchliche"):
                    questions.append("Die Unterlagen enthalten widersprüchliche Angaben. Welche Angabe ist korrekt? Bitte mit Systemhistorie belegen.")
                else:
                    questions.append("Bitte die Zuordnung des Nachweises zu diesem Vorgang klären.")
            missing_labels = [r["label"] for r in results if r["status"] == OPEN and short_rule(r, c).endswith(": Angabe fehlt im Nachweis")]
            if missing_labels:
                questions.append("Bitte Nachweis zustellen zu: " + ", ".join(missing_labels) + ".")
            for r in results:
                if r["status"] == OPEN and r["label"] in missing_labels:
                    continue
                if r["status"] == EXCEPTION:
                    questions.append(f"Feststellung: {short_rule(r, c)}. Bitte um Stellungnahme und allfällige weitere Nachweise.")
                elif r["status"] == OPEN and "Berechtigungsliste fehlt" not in short_rule(r, c):
                    phrase = short_rule(r, c)
                    if "nur Datum" in phrase:
                        questions.append(f"{r['label']}: Nur Datum vorhanden. Bitte die Uhrzeit inkl. Zeitzone belegen.")
                    elif "ohne Zeitzone" in phrase:
                        questions.append(f"{r['label']}: Zeitangabe ohne Zeitzone. Bitte den Zeitpunkt mit Zeitzone belegen.")
                    elif "fehlt" in phrase or "unsicher" in phrase:
                        questions.append(f"{r['label']}: Angabe fehlt oder ist nicht eindeutig lesbar. Bitte Nachweis zustellen.")
                    elif r["rule_id"] == "POP":
                        questions.append("Vorgang ist in der gelieferten Population nicht eindeutig enthalten. Bitte Vollständigkeit bestätigen.")
                    else:
                        questions.append(f"{phrase}. Bitte erläutern.")
            if questions:
                per_sample.append((f"{f['sample_id']} · {ref}", list(dict.fromkeys(questions))))
        subject = f"Rückfragen Prüfnachweise – {c.title}"
        lines = ["Guten Tag", "", f"Im Rahmen unserer Prüfung «{c.title}» haben wir die zugestellten Nachweise gesichtet. "
                 "Für den Abschluss bitten wir um folgende Ergänzungen:", ""]
        n = 0
        if general:
            lines.append("Allgemein")
            for q in general:
                n += 1
                lines.append(f"{n}. {q}")
            lines.append("")
        for head, questions in per_sample:
            lines.append(head)
            for q in questions:
                n += 1
                lines.append(f"{n}. {q}")
            lines.append("")
        if not n:
            lines.append("Aus unserer Sicht sind aktuell keine Ergänzungen nötig.")
            lines.append("")
        lines += ["Vielen Dank für die Rückmeldung bis [Datum].", "", "Freundliche Grüsse", "[Name]"]
        self.request_subject = subject
        self.request = "\n".join(lines)
        self.log("Nachforderung entwerfen", "complete", "workflow", {"questions": n})
        return self.request

    def request_eml(self, to: str = "") -> bytes:
        """Unsent Outlook draft (.eml with X-Unsent: 1): opens in Outlook as a new, editable message."""
        from email.message import EmailMessage
        if not self.request:
            self.draft_request()
        msg = EmailMessage()
        msg["Subject"] = getattr(self, "request_subject", "Rückfragen Prüfnachweise")
        msg["To"] = to
        msg["X-Unsent"] = "1"
        msg.set_content(self.request)
        return bytes(msg)


# ---------------------------------------------------------------- short, readable reasons

def local_time(value, zone_name="Europe/Zurich"):
    """ISO timestamp -> '08.01.2026 09:42' in the control time zone (for people, not for checks)."""
    try:
        dt = parse_time(value).astimezone(ZoneInfo(zone_name))
        return dt.strftime("%d.%m.%Y %H:%M")
    except (ValueError, TypeError):
        return text_value(value)


def short_rule(r, control):
    """One short phrase why a single criterion is not met (or met)."""
    label, reason, status = r["label"], r.get("reason", ""), r["status"]
    if status == OK:
        return label
    if r.get("short"):
        return r["short"]
    fmt = lambda v: local_time(v, control.timezone) if isinstance(v, str) and re.match(r"\d{4}-\d{2}-\d{2}T", v) else text_value(v)
    if reason.startswith("Manueller Prüfpunkt"):
        return f"{label}: manuell zu prüfen"
    if "Keine bestätigte Berechtigungsliste" in reason:
        return f"{label}: Berechtigungsliste fehlt"
    if "Person nicht in der bestätigten Berechtigungsliste" in reason:
        return f"{label}: {text_value(r.get('left'))} nicht in Berechtigungsliste"
    if "Berechtigung nicht eindeutig" in reason:
        return f"{label}: Berechtigung nicht eindeutig"
    if status == EXCEPTION and ("Benötigter Wert fehlt" in reason or "Vergleichswert fehlt" in reason):
        return f"{label}: fehlt im Nachweis"
    if "Person oder Zeitpunkt fehlt" in reason or "Benötigter Wert fehlt" in reason or "Vergleichswert fehlt" in reason:
        return f"{label}: Angabe fehlt im Nachweis"
    if "Nur Datum vorhanden" in reason:
        return f"{label}: nur Datum, Uhrzeit fehlt"
    if reason.startswith("Konvertierung unklar") and "Zeitzone fehlt" in reason:
        return f"{label}: Zeitangabe ohne Zeitzone"
    if reason.startswith("Konvertierung unklar"):
        return f"{label}: Angabe unsicher/unleserlich"
    left, right = r.get("left"), r.get("right")
    if left not in (None, "") and right not in (None, ""):
        op = next((x["op"] for x in control.rules if x["id"] == r["rule_id"]), "")
        if op in {"before", "on_or_before"}:
            return f"{label} nicht erfüllt: {fmt(left)} liegt nach {fmt(right)}"
        if op in {"after", "on_or_after"}:
            return f"{label} nicht erfüllt: {fmt(left)} liegt vor {fmt(right)}"
        if op == "not_equals":
            return f"{label} verletzt: beide {fmt(left)}"
        if op == "equals":
            return f"{label} nicht erfüllt: {fmt(left)} statt {fmt(right)}"
        if op == "within_hours":
            return f"{label} nicht erfüllt: {r.get('elapsed_hours', '?')} h"
        return f"{label} nicht erfüllt ({fmt(left)} / {fmt(right)})"
    return f"{label} nicht erfüllt"


def _group_missing(phrases):
    """'A: Angabe fehlt im Nachweis', 'B: Angabe fehlt im Nachweis' -> 'Angaben fehlen im Nachweis (A, B)'."""
    marker = ": Angabe fehlt im Nachweis"
    missing = [p[:-len(marker)] for p in phrases if p.endswith(marker)]
    rest = [p for p in phrases if not p.endswith(marker)]
    if len(missing) > 1:
        rest.insert(0, "Angaben fehlen im Nachweis (" + ", ".join(missing) + ")")
    elif missing:
        rest.insert(0, missing[0] + marker)
    return rest


def summarize_finding(f, control):
    """Short German explanation of the status of one sample."""
    status = f["status"]
    if status == OUTSIDE:
        if control.system and identity(f["system"]) != identity(control.system):
            return f"Ausserhalb Scope: System {f['system']} statt {control.system}."
        return "Ausserhalb Scope: Ereignis liegt ausserhalb der Prüfperiode."
    results = f.get("rule_results") or []
    if not results:
        reason = f["reason"]
        if reason.startswith("Kein Nachweis"):
            text = "Offen: kein Nachweis zu " + (f.get("reference_id") or f.get("user_id")) + " gefunden"
            if "anderem System" in reason:
                text += " (nur in anderem System vorhanden)"
            return text + " – nachfordern."
        if reason.startswith("Widersprüchliche"):
            fields = reason.split(":", 1)[1].split(".", 1)[0].strip()
            return f"Offen: widersprüchliche Nachweise ({fields}) – Historie klären."
        if reason.startswith("Zusätzlich"):
            return "Offen: Zuordnung mehrdeutig (Zeilen ohne vollständigen Schlüssel)."
        if reason.startswith("Nicht alle"):
            return "Offen: nicht alle Dateien lesbar."
        return "Offen: " + reason.split(".")[0] + "."
    exc = [short_rule(r, control) for r in results if r["status"] == EXCEPTION]
    opn = _group_missing([short_rule(r, control) for r in results if r["status"] == OPEN])
    if status == EXCEPTION:
        return "Ausnahme: " + "; ".join(exc) + "." + (" Zusätzlich offen: " + "; ".join(opn) + "." if opn else "")
    if status == OPEN:
        return "Offen: " + "; ".join(opn) + " – nachfordern bzw. klären."
    return f"Erfüllt: alle {len(results)} Kriterien."


def overview(findings, control):
    """Deterministic short summary grouped by status (shown above the AI briefing)."""
    from collections import Counter
    counts = Counter(f["status"] for f in findings)
    lines = [f"{counts[OK]} erfüllt · {counts[EXCEPTION]} Ausnahmen · {counts[OPEN]} offen · {counts[OUTSIDE]} ausserhalb Scope"]
    for status, title in [(EXCEPTION, "Ausnahmen"), (OPEN, "Offen"), (OUTSIDE, "Ausserhalb Scope")]:
        items = [f for f in findings if f["status"] == status]
        if items:
            lines.append(f"\n**{title}**")
            lines += [f"- **{f['sample_id']}** ({f.get('reference_id') or f.get('user_id')}): {f['summary'].split(':', 1)[1].strip()}" for f in items]
    ok = [f["sample_id"] for f in findings if f["status"] == OK]
    if ok:
        lines.append("\n**Erfüllt:** " + ", ".join(ok))
    if control.manual_checks:
        lines.append("\n**Manuell auf Kontrollebene zu prüfen** (nicht automatisiert, nicht im Sample-Status enthalten)")
        lines += [f"- {m['text']}: {m['reason']}" for m in control.manual_checks]
    return "\n".join(lines)
