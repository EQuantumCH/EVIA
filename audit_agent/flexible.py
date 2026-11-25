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

from .core import AuditCase, csv_rows, parse_time, OK, OPEN, EXCEPTION, OUTSIDE
from .importer import identity, read_table, text_value

SAMPLE_COLUMNS = ["sample_id", "user_id", "system", "event_at", "reference_id"]
SAMPLE_TYPES = {"sample_id": "id", "user_id": "id", "system": "id", "event_at": "datetime", "reference_id": "id"}
TYPES = {"id", "text", "datetime", "number", "boolean", "enum"}
OPS = {"exists", "equals", "not_equals", "in", "not_in", "before", "on_or_before", "after", "on_or_after",
       "within_hours", "gte", "lte", "gt", "lt", "authorized_at"}
OP_LABELS = {
    "exists": "Wert vorhanden", "equals": "gleich", "not_equals": "ungleich", "in": "in Liste", "not_in": "nicht in Liste",
    "before": "vor", "on_or_before": "vor oder gleich", "after": "nach", "on_or_after": "nach oder gleich",
    "within_hours": "innerhalb Stunden", "gte": "≥", "lte": "≤", "gt": ">", "lt": "<",
    "authorized_at": "zum Zeitpunkt berechtigt (Berechtigungsliste)",
}
RULE_KEYS = {"id", "label", "op", "left", "right", "value", "min", "max", "missing", "granularity", "on_failure",
             "defer_failure_until", "at", "roles", "source_text"}
BASE_FIELDS = {
    "user_id": {"type": "id", "label": "Benutzer-ID", "aliases": ["employee_id", "User ID", "Benutzer", "Benutzerkennung", "Login", "BNAME", "Account", "Antragsteller", "UserID", "Username"]},
    "system": {"type": "id", "label": "System", "aliases": ["Applikation", "Application", "Zielsystem", "Mandant", "System Name"]},
    "reference_id": {"type": "id", "label": "Vorgangs-ID", "aliases": ["Ticket", "Change ID", "Request ID", "Vorgang", "Referenz", "Change Nummer", "Change-Nr", "Ticket-Nr", "Ticket ID", "CR", "RFC"]},
}
# Fixed internal schema for authorization lists (who held which role when).
ROSTER_FIELDS = {
    "person_id": {"type": "id", "label": "Person / Benutzer-ID", "aliases": ["user_id", "Benutzer", "Benutzer-ID", "Mitarbeiter", "Mitarbeiter-ID", "Personalnummer", "Login", "User", "Genehmiger", "Name"]},
    "role": {"type": "text", "label": "Rolle / Funktion", "aliases": ["Rolle", "Role", "Funktion", "Stufe", "Level", "Berechtigung", "Position", "Grade"]},
    "valid_from": {"type": "datetime", "label": "Gültig ab", "aliases": ["gültig ab", "valid from", "von", "Beginn", "Start", "Eintritt in Rolle"]},
    "valid_to": {"type": "datetime", "label": "Gültig bis", "aliases": ["gültig bis", "valid to", "bis", "Ende", "End", "Austritt aus Rolle"]},
    "system": {"type": "id", "label": "System (optional)", "aliases": ["Applikation", "Application", "Zielsystem"]},
}
ROLES = {"evidence": "Vorgangsnachweis (zu Stichprobe)", "roster": "Berechtigungs-/Rollenliste", "context": "Nur Kontext (keine Regelprüfung)"}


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
        left_type = self.ref_type(r.get("left"))
        if r["op"] == "authorized_at":
            if left_type != "id" or self.ref_type(r.get("at")) != "datetime":
                raise ValueError("authorized_at: left muss eine Personen-ID, at ein Zeitpunkt sein.")
            if not isinstance(r.get("roles", []), list) or not all(isinstance(x, str) and x.strip() for x in r.get("roles", [])):
                raise ValueError("authorized_at: roles als Liste von Rollenbegriffen angeben.")
            if "right" in r or "value" in r:
                raise ValueError("authorized_at verwendet at und roles, nicht right/value.")
        elif r["op"] != "exists":
            if ("right" in r) == ("value" in r):
                raise ValueError(f"Regel {r['id']}: entweder Vergleichsfeld oder Konstante angeben.")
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
        if r["op"] in {"before", "on_or_before", "after", "on_or_after", "within_hours"}:
            if left_type != "datetime" or ("right" in r and self.ref_type(r["right"]) != "datetime"):
                raise ValueError("Zeitvergleich benötigt Datumsfelder.")

    def ref_type(self, ref):
        if not isinstance(ref, str) or "." not in ref:
            raise ValueError("Feldreferenzen als evidence.feld oder sample.feld angeben.")
        scope, field = ref.split(".", 1)
        if scope == "sample" and field in SAMPLE_TYPES:
            return SAMPLE_TYPES[field]
        if scope == "evidence" and field in self.fields:
            return self.fields[field]["type"]
        raise ValueError(f"Unbekannte Feldreferenz: {ref}")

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
        id_case_sensitive=bool(spec.get("id_case_sensitive", False)), description=description[:5000],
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


def rule_text(rule, control=None):
    """Readable German description of a rule for the confirmation step."""
    label = lambda ref: ref.replace("evidence.", "Nachweis: ").replace("sample.", "Stichprobe: ") if isinstance(ref, str) else ref
    op = rule["op"]
    if op == "authorized_at":
        roles = ", ".join(rule.get("roles", [])) or "beliebige Rolle"
        return f"{label(rule['left'])} war am {label(rule['at'])} laut Berechtigungsliste gültig berechtigt (Rolle enthält: {roles})"
    if op == "exists":
        return f"{label(rule['left'])} ist vorhanden"
    other = label(rule["right"]) if "right" in rule else json.dumps(rule.get("value"), ensure_ascii=False)
    text = f"{label(rule['left'])} {OP_LABELS[op]} {other}"
    if op == "within_hours":
        text += f" (max. {rule['max']} h" + (f", min. {rule['min']} h" if "min" in rule else "") + ")"
    return text


def load_fixed_samples(raw, control, name="samples.csv"):
    """Fixed internal sample format (CSV or Excel, first row = header)."""
    if name.lower().endswith((".xlsx", ".xlsm")):
        table = read_table(name, raw, None, 1)
        headers = {col: text_value(h).strip() for col, h in table.columns.items()}
        rows = [(i, {headers[c]: text_value(r.get(c)) for c in headers}) for i, r in enumerate(table.rows, 1)]
    else:
        rows = csv_rows(raw)
    samples, seen = [], set()
    for index, row in rows:
        if set(SAMPLE_COLUMNS) <= row.keys():
            values = {k: row[k] for k in SAMPLE_COLUMNS}
            legacy = False
        elif {"employee_id", "system", "termination_at"} <= row.keys():
            values = {"sample_id": f"ALT-{index:04d}", "user_id": row["employee_id"], "system": row["system"],
                      "event_at": row["termination_at"], "reference_id": ""}
            legacy = True
        else:
            raise ValueError("Stichprobe benötigt die fünf festen Spalten: " + ", ".join(SAMPLE_COLUMNS))
        if not values["sample_id"] or values["sample_id"] in seen:
            raise ValueError("sample_id fehlt oder ist doppelt vorhanden.")
        seen.add(values["sample_id"])
        if not values["event_at"] or any(not values[k] for k in control.match_fields):
            raise ValueError(f"Sample {values['sample_id']}: Ereigniszeit oder Zuordnungsschlüssel ({', '.join(control.match_fields)}) fehlt.")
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
    key = identity(person, control.id_case_sensitive)
    rows = [r for r in roster if identity(r.get("person_id"), control.id_case_sensitive) == key]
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
    return result


def evaluate_rule(rule, control, sample, record, roster=None):
    if rule["op"] == "authorized_at":
        return evaluate_authorization(rule, control, sample, record, roster)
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


class Linker:
    """Exact key linking of evidence rows to samples. No names, similarity or guesses."""

    def __init__(self, control, records):
        self.c = control
        self.norm = lambda x: identity(x, control.id_case_sensitive)
        self.keys = control.match_fields
        self.full, self.partial = {}, []
        self.by_nonsystem = {}
        for row in records:
            values = tuple(self.norm(row.get(k)) for k in self.keys)
            if all(values):
                self.full.setdefault(values, []).append(row)
                rest = tuple(v for k, v in zip(self.keys, values) if k != "system")
                self.by_nonsystem.setdefault(rest, []).append(row)
            elif any(values):
                self.partial.append((values, row))
        self.used = set()

    def link(self, sample):
        values = tuple(self.norm(sample.get(k)) for k in self.keys)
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
        notes.append(f"{len(link['matches'])} Treffer (Duplikate/Teilnachweise werden zusammengeführt und auf Widersprüche geprüft)")
    if link["other_system"]:
        notes.append(f"{len(link['other_system'])} Treffer nur in anderem System")
    if link["partial"]:
        notes.append(f"{len(link['partial'])} mögliche Treffer ohne vollständigen Schlüssel")
    return "; ".join(notes) or "Genau ein Treffer"


def link_preview(control, samples, records):
    linker = Linker(control, records)
    rows = []
    for s in samples:
        link = linker.link(s)
        rows.append({"sample_id": s["sample_id"], "user_id": s["user_id"], "system": s["system"],
                     "reference_id": s["reference_id"], "Treffer": len(link["matches"]),
                     "Fundstellen": "; ".join(f"{r['_source']['name']} / {r['_source']['locator']}" for r in link["matches"][:6]) + (" …" if len(link["matches"]) > 6 else ""),
                     "Hinweis": link_summary(link)})
    return rows, len(linker.unlinked(records))


class FlexibleCase(AuditCase):
    flexible = True

    def __init__(self, control, samples, documents, records, receipts, input_errors=None, roster=None):
        if not receipts or any(not r.get("confirmed_by") or not r.get("confirmed_at") for r in receipts):
            raise ValueError("Jeder Kundenimport benötigt eine dokumentierte menschliche Bestätigung.")
        super().__init__(control, samples, documents, input_errors)
        self.records, self.imports = records, receipts
        self.roster = roster
        self.log("Interpretation und Importzuordnungen bestätigt", "complete", "human",
                 {"control_digest": control.digest(), "imports": receipts})

    def dataset_digest(self):
        data = {"base": super().dataset_digest(), "records": self.records, "roster": self.roster, "imports": self.imports}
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
        findings = []
        for sample in self.samples:
            f = {"sample_id": sample["sample_id"], "user_id": sample["user_id"], "employee_id": sample["user_id"],
                 "system": sample["system"], "reference_id": sample["reference_id"], "event_at": sample["event_at"],
                 "termination_at": sample["event_at"], "sample_ref": sample["sample_ref"], "status": OPEN,
                 "reason": "", "sources": [], "rule_results": [], "elapsed_hours": None, "link": ""}
            in_system = not c.system or norm(sample["system"]) == norm(c.system)
            in_period = not c.period_start or parse_time(c.period_start) <= parse_time(sample["event_at"]) <= parse_time(c.period_end)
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
                merged = {"_precision": {}, "_errors": {}}
                conflicts = []
                for row in matches:
                    f["sources"].append(row["_source"])
                    for field, value in row.items():
                        if field.startswith("_") or field not in c.fields:
                            continue
                        if field in merged and merged[field] is not None and value is not None:
                            equal = norm(merged[field]) == norm(value) if c.fields[field]["type"] in {"id", "text"} else merged[field] == value
                            if not equal or merged["_precision"].get(field) != row["_precision"].get(field):
                                conflicts.append(field)
                        if value is not None or field not in merged:
                            merged[field] = value
                            if field in row["_precision"]:
                                merged["_precision"][field] = row["_precision"][field]
                    merged["_errors"].update(row["_errors"])
                prefix = f"{len(matches)} Fundstellen, identische Werte. " if len(matches) > 1 and not conflicts else ""
                if conflicts:
                    f["reason"] = "Widersprüchliche Nachweise in: " + ", ".join(sorted(set(conflicts))) + ". Fundstellen: " + "; ".join(s["name"] + " / " + s["locator"] for s in f["sources"][:6]) + ". Historie klären."
                elif link["partial"]:
                    f["reason"] = f"Zusätzlich {len(link['partial'])} Zeilen ohne vollständigen Schlüssel, die zu diesem Sample gehören könnten. Zuordnung klären."
                    f["sources"] += [r["_source"] for r in link["partial"]]
                elif c.fields.get("as_of", {}).get("type") == "datetime" and merged.get("as_of") and parse_time(merged["as_of"]) > datetime.now(timezone.utc):
                    f["reason"] = "Exportstichtag liegt in der Zukunft."
                else:
                    results = [evaluate_rule(rule, c, sample, merged, self.roster) for rule in c.rules]
                    for r in results:
                        f["sources"] += r.pop("sources", [])
                    results += [{"rule_id": m["id"], "label": m["text"], "status": OPEN, "left": None, "right": None,
                                 "reason": "Manueller Prüfpunkt: " + m["reason"]} for m in c.manual_checks]
                    f["rule_results"] = results
                    states = {r["status"] for r in results}
                    f["status"] = EXCEPTION if EXCEPTION in states else OPEN if OPEN in states else OK
                    f["reason"] = prefix + "; ".join(r["label"] + ": " + r["reason"] for r in results)
                    f["elapsed_hours"] = next((r["elapsed_hours"] for r in results if "elapsed_hours" in r), None)
            findings.append(f)
        self.findings = findings
        self.log("Prüfkriterien angewendet", "complete", "rule_engine",
                 {"positions": len(findings), "records": len(self.records), "roster_rows": len(self.roster or []),
                  "unlinked_records": len(linker.unlinked(self.records))})
        return findings

    def draft_request(self):
        if self.findings is None:
            self.precheck()
        lines = [f"ENTWURF zur fachlichen Freigabe – {self.control.title}", "Guten Tag", "",
                 "Bitte folgende Sachverhalte und Nachweise zur angegebenen Kontrolle ergänzen:"]
        for f in self.findings:
            if f["status"] in {OPEN, EXCEPTION}:
                lines.append(f"- Sample {f['sample_id']} / {f['user_id']} / {f['reference_id']} / {f['system']}: {f['reason']}")
        if not any(f["status"] in {OPEN, EXCEPTION} for f in self.findings):
            lines.append("Keine positionsbezogene Nachforderung aus den bestätigten Prüfkriterien.")
        lines.append("Herkunft, Vollständigkeit und Verlässlichkeit der Originalexporte sind separat zu beurteilen. Dieser Entwurf wurde nicht versandt.")
        self.request = "\n".join(lines)
        self.log("Nachforderung entwerfen", "complete", "workflow")
        return self.request
