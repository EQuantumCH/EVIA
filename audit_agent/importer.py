"""Reviewed table imports with explicit types, provenance and no fuzzy identity joins.

Version 3: complete tables (no character limit), title rows, extra columns,
separate date/time columns and per-row time zones. Nothing is truncated silently:
every limit raises a visible error.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
import zipfile
from collections import Counter
from dataclasses import dataclass, field as dc_field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from .core import Document, MAX_BYTES, MAX_ROWS, MAX_COLUMNS

TABLE_SUFFIXES = {"xlsx", "xlsm", "csv"}


def text_value(value):
    if value is None:
        return ""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def name_key(value):
    plain = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", plain.casefold())


def identity(value, case_sensitive=False):
    # Only whitespace and explicitly selected case policy; no guessing, domain removal or fuzzy matching.
    result = text_value(value)
    return result if case_sensitive else result.casefold()


_ID_TOKEN = r"[A-Za-z0-9][A-Za-z0-9_.:/\\@-]*"
_ID_FIRST = re.compile(rf"^({_ID_TOKEN})\s*(?:\((?P<a>[^()]+)\)|\[(?P<b>[^\[\]]+)\]|\s[-–|,]\s*(?P<c>.+)|,\s*(?P<d>.+))$")
_ID_LAST = re.compile(rf"^(?P<name>[^()\[\]]+?)\s*[\(\[]\s*({_ID_TOKEN})\s*[\)\]]$")


def id_value(value):
    return split_id(value)[0]


def split_id(value):
    """Identifier and attached display name, e.g. «SEN02 (Beat Beispiel)» → («SEN02», «Beat Beispiel»).

    Only the two explicit patterns «ID (Name)» and «Name (ID)» (also with [ ], « - » or «, ») are split, and
    only when the ID part contains a digit and the name part contains none. Everything else stays unchanged;
    there is no fuzzy or name-based matching.
    """
    text = text_value(value)
    match = _ID_FIRST.match(text)
    if match:
        token = match.group(1)
        name = next(g for g in (match.group("a"), match.group("b"), match.group("c"), match.group("d")) if g is not None)
        if _id_pair(token, name):
            return token, name.strip()
    match = _ID_LAST.match(text)
    if match:
        token, name = match.group(2), match.group("name")
        if _id_pair(token, name):
            return token, name.strip()
    return text, None


def _id_pair(token, name):
    return bool((re.search(r"\d", token) or "@" in token) and not re.search(r"\d", name)
                and len(re.findall(r"[^\W\d_]", name)) >= 2)


_LEVEL = re.compile(r"^\s*(?:p|prio|priority|priorität|prioritaet|stufe|level|sev|severity)?\s*[-:.]?\s*(\d+)(?![\d.,:/])", re.I)


def match_category(value, categories):
    """Category for a value written differently, e.g. «3 - Medium», «Priority 3» or «Medium» → «P3»/«P3 Medium».

    Exact (case-insensitive) first; then the same leading level number; then a shared word that occurs in
    exactly one category. Returns None if nothing or more than one category fits; nothing is guessed.
    """
    text = text_value(value).strip()
    if not text:
        return None
    exact = [c for c in categories if text_value(c).strip().casefold() == text.casefold()]
    if len(exact) == 1:
        return exact[0]
    level = _LEVEL.match(text)
    if level:
        same = [c for c in categories if (m := _LEVEL.match(text_value(c))) and int(m.group(1)) == int(level.group(1))]
        if len(same) == 1:
            return same[0]
        if same:
            return None
    words = {w for w in re.findall(r"[^\W\d_]{3,}", text.casefold()) if w not in {"prio", "priority", "priorität", "stufe", "level"}}
    hits = [c for c in categories if words & set(re.findall(r"[^\W\d_]{3,}", text_value(c).casefold()))]
    return hits[0] if len(hits) == 1 else None


def _workbook(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError(f"Excel: maximal {MAX_BYTES // (1024 * 1024)} MiB je Datei.")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 8 * MAX_BYTES:
            raise ValueError("Excel: entpackter Inhalt zu gross.")
    from openpyxl import load_workbook
    return load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)


def sheet_names(raw):
    wb = _workbook(raw)
    try:
        return wb.sheetnames
    finally:
        wb.close()


def decode_csv(raw, encoding="utf-8-sig"):
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError:
        if encoding != "cp1252":
            return raw.decode("cp1252")
        raise


def csv_dialect(decoded):
    """Choose the delimiter that is most consistent over the first lines.

    csv.Sniffer fails on files with title rows; counting is more robust.
    """
    lines = [line for line in decoded.splitlines()[:60] if line.strip()]
    best, best_score = ",", -1
    for delimiter in [";", ",", "\t", "|"]:
        counts = [line.count(delimiter) for line in lines]
        nonzero = [c for c in counts if c]
        if not nonzero:
            continue
        mode, freq = Counter(nonzero).most_common(1)[0]
        score = freq * 100 + mode
        if score > best_score:
            best, best_score = delimiter, score

    class Dialect(csv.excel):
        delimiter = best
    return Dialect


@dataclass
class RawTable:
    name: str
    sha256: str
    sheet: str
    header_row: int
    columns: dict
    rows: list
    epoch: datetime | None = None
    kind: str = "BESTAETIGTE_TABELLE"
    meta: dict = dc_field(default_factory=dict)

    @property
    def document_id(self):
        suffix = hashlib.sha256(self.sheet.encode()).hexdigest()[:6]
        return "E-" + self.sha256[:12] + "-" + suffix

    def locator(self, row):
        return row.get("_locator") or f"{self.sheet}!Zeile {row['_row']}"

    def preview(self, limit=None):
        rows = self.rows if limit is None else self.rows[:limit]
        return [{"Fundstelle": self.locator(row), **{f"{k} · {v}": text_value(row.get(k)) for k, v in self.columns.items()}}
                for row in rows]

    def document(self):
        """Full table as segments. The agent pages through it explicitly; no character cap."""
        segments = {}
        for row in self.rows:
            segments[self.locator(row)] = json.dumps({f"{k} · {v}": text_value(row.get(k)) for k, v in self.columns.items()}, ensure_ascii=False)
        return Document(self.document_id, self.name, self.sha256, self.kind, segments, [], [])


def raw_rows(name, raw, sheet=None, encoding="utf-8-sig", max_rows=None):
    """Return (sheet, list of value lists, epoch) for CSV/XLSX."""
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{name}: maximal {MAX_BYTES // (1024 * 1024)} MiB je Datei.")
    suffix = name.rsplit(".", 1)[-1].lower()
    if suffix in {"xlsx", "xlsm"}:
        wb = _workbook(raw)
        try:
            ws = wb[sheet or wb.sheetnames[0]]
            if max_rows is None and ((ws.max_row or 0) > MAX_ROWS + 100 or (ws.max_column or 0) > MAX_COLUMNS):
                raise ValueError(f"Excel: maximal {MAX_ROWS:,} Datenzeilen und {MAX_COLUMNS} Spalten je Blatt; Datei aufteilen.".replace(",", "'"))
            epoch = wb.epoch
            materialized = []
            for cells in ws.iter_rows(max_row=max_rows):
                values = []
                for cell in cells:
                    v = getattr(cell, "value", None)
                    fmt = re.sub(r'"[^"]*"', '', getattr(cell, "number_format", None) or '').lower()
                    if isinstance(v, datetime) and not any(x in fmt for x in ["h", "s"]):
                        v = v.date()  # A date-only cell does not prove an exact midnight timestamp.
                    elif isinstance(v, (int, float)) and not isinstance(v, bool) and re.fullmatch(r"0{2,20}", fmt) and int(v) == v:
                        v = f"{int(v):0{len(fmt)}d}"  # Preserve explicitly formatted leading zeroes in IDs.
                    values.append(v)
                while values and values[-1] in (None, ""):
                    values.pop()
                materialized.append(values)
            return ws.title, materialized, epoch
        finally:
            wb.close()
    if suffix == "csv":
        decoded = decode_csv(raw, encoding)
        rows = list(csv.reader(io.StringIO(decoded), csv_dialect(decoded)))
        return "CSV", rows[:max_rows] if max_rows else rows, None
    raise ValueError("Strukturierter Import unterstützt CSV und XLSX.")


def read_table(name, raw, sheet=None, header_row=1, encoding="utf-8-sig"):
    if not 1 <= int(header_row) <= 50:
        raise ValueError("Überschriftenzeile zwischen 1 und 50 wählen.")
    sheet, materialized, epoch = raw_rows(name, raw, sheet, encoding)
    if len(materialized) < header_row:
        raise ValueError("Die gewählte Überschriftenzeile existiert nicht.")
    from openpyxl.utils import get_column_letter
    header = materialized[header_row - 1]
    if not any(text_value(v) for v in header):
        raise ValueError("Die gewählte Überschriftenzeile ist leer.")
    body = materialized[header_row:]
    width = max([len(header)] + [len(v) for v in body])
    if width > MAX_COLUMNS:
        raise ValueError(f"Mehr als {MAX_COLUMNS} Spalten.")
    # Extra data cells without a heading stay visible as their own columns.
    columns = {get_column_letter(i + 1): (text_value(header[i]) if i < len(header) else "") or f"Ohne Überschrift {i+1}" for i in range(width)}
    rows = []
    for number, values in enumerate(body, header_row + 1):
        if not any(text_value(v) for v in values):
            continue
        if len(rows) >= MAX_ROWS:
            raise ValueError(f"Mehr als {MAX_ROWS} nichtleere Datenzeilen; Datei aufteilen. Es wird nichts abgeschnitten.")
        rows.append({"_row": number, **{key: values[i] if i < len(values) else None for i, key in enumerate(columns)}})
    if not rows:
        raise ValueError("Keine Daten unterhalb der Überschriften.")
    return RawTable(name, hashlib.sha256(raw).hexdigest(), sheet, header_row, columns, rows, epoch)


def _aliases(field, spec):
    return {name_key(x) for x in [field, spec.get("label", field), *spec.get("aliases", [])] if name_key(x)}


def suggest_columns(table, fields):
    """Rank headers and value profiles. Suggestions are not accepted mappings."""
    result = {}
    for field, spec in fields.items():
        aliases = _aliases(field, spec)
        ranked = []
        for col, header in table.columns.items():
            key = name_key(header)
            score, reason = 0, "Keine eindeutige Namenszuordnung"
            if key in aliases:
                score, reason = 100, "Spaltenname entspricht einem bekannten Alias"
            elif key and any(len(a) >= 4 and (a in key or key in a) for a in aliases):
                score, reason = 65, "Teilweise Übereinstimmung des Spaltennamens"
            values = [r[col] for r in table.rows[:25] if text_value(r.get(col))]
            if spec["type"] == "datetime" and values and score:
                count = sum(isinstance(v, (date, datetime)) or bool(re.search(r"\d{1,4}[-./]\d{1,2}[-./]\d{1,4}", text_value(v))) for v in values)
                if count / len(values) > 0.7:
                    score += 15
                    reason += "; Datumswerte erkannt"
            ranked.append({"column": col, "header": header, "score": score, "reason": reason})
        result[field] = sorted(ranked, key=lambda r: (-r["score"], r["column"]))[:3]
    return result


def suggest_header_row(name, raw, fields, sheet=None, encoding="utf-8-sig"):
    """Choose a likely header among the first 15 rows; the UI still lets users correct it."""
    aliases = set().union(*[_aliases(f, s) for f, s in fields.items()]) if fields else set()
    _, rows, _ = raw_rows(name, raw, sheet, encoding, max_rows=15)
    ranked = []
    for i, row in enumerate(rows, 1):
        cells = [text_value(v) for v in row if text_value(v)]
        hits = sum(name_key(v) in aliases for v in cells)
        texty = sum(not re.fullmatch(r"[\d.,:/\- +T]+", v) for v in cells)
        ranked.append((hits, min(texty, 30) if len(cells) >= 2 else 0, -i))
    return -max(ranked)[2] if ranked else 1


ZONE_ABBREVIATIONS = {"utc": "+00:00", "gmt": "+00:00", "z": "+00:00", "cet": "+01:00", "mez": "+01:00",
                      "cest": "+02:00", "mesz": "+02:00", "est": "-05:00", "edt": "-04:00",
                      "pst": "-08:00", "pdt": "-07:00"}


def parse_zone(value):
    """Return a tzinfo from IANA names, abbreviations or UTC offsets; None if empty."""
    text = text_value(value)
    if not text:
        return None
    if text.casefold() in ZONE_ABBREVIATIONS:
        text = ZONE_ABBREVIATIONS[text.casefold()]
    m = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", text, re.I)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0))
        if delta > timedelta(hours=14):
            raise ValueError("UTC-Offset ausserhalb des gültigen Bereichs.")
        return timezone(sign * delta)
    try:
        return ZoneInfo(text)
    except Exception:
        raise ValueError(f"Zeitzone «{text}» nicht erkannt.") from None


def _localize(dt, zone):
    zone = ZoneInfo(zone) if isinstance(zone, str) else zone
    if not isinstance(zone, ZoneInfo):
        return dt.replace(tzinfo=zone)
    candidates = {}
    for fold in [0, 1]:
        aware = dt.replace(tzinfo=zone, fold=fold)
        if aware.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == dt:
            candidates[aware.utcoffset()] = aware
    if len(candidates) != 1:
        raise ValueError("Mehrdeutige oder nicht existierende Lokalzeit beim Sommerzeitwechsel; UTC-Offset erforderlich.")
    return next(iter(candidates.values()))


MONTHS = {"jan": 1, "januar": 1, "january": 1, "feb": 2, "februar": 2, "february": 2, "mär": 3, "maer": 3, "mar": 3,
          "märz": 3, "maerz": 3, "march": 3, "apr": 4, "april": 4, "mai": 5, "may": 5, "jun": 6, "juni": 6, "june": 6,
          "jul": 7, "juli": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "okt": 10,
          "oct": 10, "oktober": 10, "october": 10, "nov": 11, "november": 11, "dez": 12, "dec": 12, "dezember": 12,
          "december": 12}


def _parse_text_datetime(text, date_order):
    """Return (naive or aware datetime, precision). Never invents a time of day."""
    cleaned = re.sub(r"\s+", " ", text.strip())
    cleaned = re.sub(r"\s*(Uhr|h)$", "", cleaned, flags=re.I)
    iso = cleaned.replace("Z", "+00:00") if re.match(r"\d{4}-\d{2}-\d{2}", cleaned) else None
    if iso:
        try:
            dt = datetime.fromisoformat(iso)
            return dt, ("datetime" if re.search(r"[T ]\d{1,2}:\d{2}", iso) else "date"), None
        except ValueError:
            pass
    # Trailing zone token such as "CET", "UTC+1" or "+02:00".
    zone = None
    m = re.search(r"\s((?:UTC|GMT)\s*[+-]\s*\d{1,2}(?::?\d{2})?|[+-]\d{2}:?\d{2}|[A-Za-z]{1,5}|[A-Za-z]+/[A-Za-z_]+)$", cleaned)
    if m and re.search(r"\d{1,2}:\d{2}", cleaned[:m.start()]):
        try:
            zone = parse_zone(m.group(1))
            cleaned = cleaned[:m.start()].strip()
        except ValueError:
            zone = None
    # Month names: "1. März 2026 14:00", "March 1, 2026"
    m = re.fullmatch(r"(\d{1,2})\.?\s*([A-Za-zäÄ]+)\.?\s*(\d{4})(?:,?\s+(\d{1,2}:\d{2}(?::\d{2})?))?", cleaned)
    m2 = re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})(?:,?\s+(\d{1,2}:\d{2}(?::\d{2})?))?", cleaned)
    if m and m.group(2).casefold() in MONTHS or m2 and m2.group(1).casefold() in MONTHS:
        if m and m.group(2).casefold() in MONTHS:
            d, mon, y, t = int(m.group(1)), MONTHS[m.group(2).casefold()], int(m.group(3)), m.group(4)
        else:
            d, mon, y, t = int(m2.group(2)), MONTHS[m2.group(1).casefold()], int(m2.group(3)), m2.group(4)
        dt = datetime(y, mon, d)
        if t:
            dt = datetime.combine(dt.date(), _parse_time_value(t))
        return dt, ("datetime" if t else "date"), zone
    formats = ["%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y/%m/%d", "%Y.%m.%d"]
    formats += ["%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"] if date_order == "DMY" else ["%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y"]
    tails = [(" %H:%M:%S", "datetime"), (" %H:%M", "datetime"), (" %I:%M:%S %p", "datetime"), (" %I:%M %p", "datetime"),
             ("T%H:%M:%S", "datetime"), ("T%H:%M", "datetime"), (", %H:%M", "datetime"), ("", "date")]
    for fmt in formats:
        for tail, precision in tails:
            try:
                return datetime.strptime(cleaned, fmt + tail), precision, zone
            except ValueError:
                continue
    raise ValueError("Datum/Zeit nicht erkannt. Formatwahl und getrennte Zeitspalte prüfen.")


def _parse_time_value(extra_time):
    if isinstance(extra_time, datetime):
        return extra_time.time()
    if isinstance(extra_time, time):
        return extra_time
    if isinstance(extra_time, (int, float)) and 0 <= extra_time < 1:
        total = round(extra_time * 86400)
        if total >= 86400:
            raise ValueError("Zeitwert ausserhalb eines Tages.")
        return time(total // 3600, total % 3600 // 60, total % 60)
    text = re.sub(r"\s*(Uhr|h)$", "", text_value(extra_time), flags=re.I)
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?(?:\s*([AaPp][Mm]))?", text)
    if not m:
        raise ValueError("Uhrzeit nicht erkannt.")
    hour, minute, second = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if m.group(4):
        hour = hour % 12 + (12 if m.group(4).lower() == "pm" else 0)
    return time(hour, minute, second)


def parse_datetime(value, zone_name="Europe/Zurich", date_order="DMY", extra_time=None, epoch=None, zone_value=None,
                   require_zone=False):
    """Return (UTC ISO string, precision). Precision 'date' means no time of day was documented.

    require_zone: a time of day without an explicit time zone (offset, zone token or zone column) is rejected
    instead of being read in the control time zone (for controls that demand time zones)."""
    if not text_value(value):
        return None, None
    precision, inline_zone = "datetime", None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt, precision = datetime.combine(value, time()), "date"
    elif isinstance(value, (int, float)) and not isinstance(value, bool) and epoch is not None:
        from openpyxl.utils.datetime import from_excel
        dt = from_excel(value, epoch)
        if not isinstance(dt, datetime):
            raise ValueError("Excel-Zeit ohne Datum; Datumsspalte zuordnen.")
        precision = "date" if float(value).is_integer() else "datetime"
    else:
        text = text_value(value)
        if text.startswith("="):
            raise ValueError("Formel nicht ausgewertet; verifizierten Werteexport bereitstellen.")
        dt, precision, inline_zone = _parse_text_datetime(text, date_order)
    if text_value(extra_time):
        t = _parse_time_value(extra_time)
        if precision == "datetime" and dt.time() != time() and dt.time() != t:
            raise ValueError("Datum enthält bereits eine abweichende Uhrzeit.")
        dt, precision = datetime.combine(dt.date(), t, tzinfo=dt.tzinfo), "datetime"
    if dt.tzinfo is None:
        if require_zone and precision == "datetime" and not inline_zone and not text_value(zone_value):
            raise ValueError("Zeitzone fehlt; die Kontrolle verlangt Zeitangaben mit Zeitzone.")
        zone = inline_zone or parse_zone(zone_value) or ZoneInfo(zone_name)
        dt = _localize(dt, zone)
    return dt.astimezone(timezone.utc).isoformat(), precision


def parse_number(value, decimal_separator="."):
    """«1’073’700.00» → "1073700.00", «6.2500%» → "0.062500" (percent as fraction). Returned as text (Decimal)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = Decimal(str(value))
    else:
        text = text_value(value).replace("'", "").replace("’", "").replace(" ", "").replace("\u00a0", "")
        percent = text.endswith("%")
        text = text.rstrip("%")
        for unit in ["CHF", "EUR", "USD"]:
            text = text.replace(unit, "")
        if decimal_separator == ",":
            text = text.replace(".", "").replace(",", ".")
        elif "," in text:
            raise ValueError("Komma im Zahlenwert; Dezimaltrennzeichen bestätigen.")
        number = Decimal(text)
        if percent:
            number = number.scaleb(-2)
    if not number.is_finite():
        raise ValueError("Nicht endlicher Zahlenwert.")
    return str(number)


def convert_value(value, spec, zone="Europe/Zurich"):
    """Single value → internal type (used where a value comes from another source, e.g. a sample column).

    Returns (value, precision) and raises ValueError if the value cannot be converted unambiguously."""
    if not text_value(value):
        return None, None
    kind = spec.get("type", "text")
    if kind == "datetime":
        return parse_datetime(value, zone, "DMY")
    if kind == "number":
        return parse_number(value), None
    if kind == "boolean":
        word = text_value(value).casefold()
        if word in {"true", "ja", "j", "yes", "y", "1", "x"}:
            return True, None
        if word in {"false", "nein", "n", "no", "0", "-"}:
            return False, None
        raise ValueError(f"Wert «{value}» nicht als ja/nein lesbar.")
    if kind == "enum":
        hit = value if value in spec.get("values", []) else match_category(value, spec.get("values", []))
        if hit is None:
            raise ValueError(f"Wert «{value}» keiner erlaubten Kategorie zugeordnet.")
        return hit, None
    if kind == "id":
        return split_id(value)[0], None
    return text_value(value), None


def lookup_tables(name, raw):
    """Reference tables (policy matrices, registers) for lookup/calc rules: every sheet, header row detected
    as the first row with at least two filled cells. Cached values of formulas are used (data_only)."""
    suffix = name.rsplit(".", 1)[-1].lower()
    sheets = []
    if suffix in {"xlsx", "xlsm"}:
        _workbook(raw)  # size checks
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        try:
            for ws in wb.worksheets:
                sheets.append((ws.title, [list(r) for r in ws.iter_rows(max_row=MAX_ROWS, values_only=True)]))
        finally:
            wb.close()
    elif suffix == "csv":
        sheets.append(("CSV", raw_rows(name, raw)[1]))
    else:
        return []
    out = []
    for sheet, rows in sheets:
        start = next((i for i, r in enumerate(rows[:30]) if sum(1 for v in r if text_value(v)) >= 2), None)
        if start is None:
            continue
        header = [text_value(v) for v in rows[start]]
        body = []
        for number, r in enumerate(rows[start + 1:], start + 2):
            if not any(text_value(v) for v in r):
                continue
            body.append({"_row": number, **{h: r[i] if i < len(r) else None for i, h in enumerate(header) if h}})
        if body:
            out.append({"name": f"{name} / {sheet}", "columns": [h for h in header if h], "rows": body})
    return out


def normalize_table(table, fields, mapping, options):
    """Return data plus all conversion issues; missing values are never fabricated."""
    zone = options.get("timezone", "Europe/Zurich")
    ZoneInfo(zone)
    if options.get("date_order", "DMY") not in {"DMY", "MDY"}:
        raise ValueError("Datumsreihenfolge muss DMY oder MDY sein.")
    zone_column = options.get("timezone_column") or ""
    if zone_column and zone_column not in table.columns:
        raise ValueError("Unbekannte Zeitzonenspalte.")
    for field, selection in mapping.items():
        if field not in fields:
            raise ValueError(f"Unbekanntes Zielfeld: {field}")
        for k in ["column", "time_column"]:
            if selection.get(k) and selection[k] not in table.columns:
                raise ValueError(f"Unbekannte Quellspalte für {field}.")
    normalized = []
    for source in table.rows:
        row = {"_precision": {}, "_errors": {}, "_source": {
            "document_id": table.document_id, "name": table.name,
            "locator": table.locator(source), "sha256": table.sha256, "kind": table.kind,
        }}
        for extra in ["_quote", "_verification"]:
            if source.get(extra):
                row["_source"][extra[1:]] = source[extra]
        for field, selection in mapping.items():
            col = selection.get("column")
            if not col and "constant" not in selection:
                continue
            value = source.get(col) if col else selection["constant"]
            spec = fields[field]
            try:
                if text_value(value).startswith("="):
                    raise ValueError("Formel in zugeordnetem Feld; verifizierten Werteexport verwenden.")
                if not text_value(value):
                    row[field] = None
                elif spec["type"] == "datetime":
                    row[field], row["_precision"][field] = parse_datetime(
                        value, zone, options.get("date_order", "DMY"), source.get(selection.get("time_column")),
                        table.epoch, source.get(zone_column) if zone_column else None, options.get("require_zone", False))
                elif spec["type"] == "number":
                    row[field] = parse_number(value, options.get("decimal_separator", "."))
                elif spec["type"] in {"enum", "boolean"}:
                    raw = text_value(value)
                    value_map = options.get("value_maps", {}).get(field, {})
                    translated = value_map.get(raw, raw)
                    if spec["type"] == "boolean":
                        allowed = {"true": True, "false": False}
                        if text_value(translated).casefold() not in allowed:
                            raise ValueError(f"Wert «{raw}» nicht als true/false bestätigt.")
                        row[field] = allowed[text_value(translated).casefold()]
                    else:
                        if translated not in spec["values"]:
                            matched = match_category(translated, spec["values"])
                            if matched is None:
                                raise ValueError(f"Statuswert «{raw}» nicht einer erlaubten Kategorie zugeordnet.")
                            translated = matched
                        row[field] = translated
                elif spec["type"] == "id":
                    row[field], alias = split_id(value)
                    if alias:
                        # The display name is kept as a second key (e.g. for lists kept by name).
                        row.setdefault("_alias", {})[field] = alias
                else:
                    row[field] = text_value(value)
            except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
                row[field] = None
                row["_errors"][field] = str(exc)
        for field, note in (source.get("_uncertain") or {}).items():
            # Unreadable or ambiguous recognitions are never treated as established facts.
            if field in mapping:
                row[field] = None
                row["_errors"][field] = note
        normalized.append(row)
    receipt = {"file": table.name, "sha256": table.sha256, "sheet": table.sheet,
               "header_row": table.header_row, "mapping": mapping, "options": options,
               "rows": len(normalized), "conversion_issues": sum(bool(r["_errors"]) for r in normalized),
               "confirmation": "Zuordnung und Normalisierung vor Prüfung vom Benutzer bestätigt"}
    return normalized, receipt
