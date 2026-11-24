"""Reviewed table imports with explicit types, provenance and no fuzzy identity joins."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from .core import Document, MAX_BYTES, MAX_ROWS


def text_value(value):
    if value is None:
        return ""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value).strip()


def name_key(value):
    plain = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", plain.casefold())


def identity(value, case_sensitive=False):
    # Only whitespace and explicitly selected case policy; no guessing, domain removal or fuzzy matching.
    result = text_value(value)
    return result if case_sensitive else result.casefold()


def _workbook(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Excel: maximal 5 MiB.")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 25 * 1024 * 1024:
            raise ValueError("Excel: entpackter Inhalt zu gross.")
    from openpyxl import load_workbook
    return load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)


def sheet_names(raw):
    wb = _workbook(raw)
    try:
        return wb.sheetnames
    finally:
        wb.close()


@dataclass
class RawTable:
    name: str
    sha256: str
    sheet: str
    header_row: int
    columns: dict
    rows: list
    epoch: datetime | None = None

    @property
    def document_id(self):
        suffix = hashlib.sha256(self.sheet.encode()).hexdigest()[:6]
        return "E-" + self.sha256[:12] + "-" + suffix

    def preview(self, limit=12):
        return [{"Quellzeile": row["_row"], **{f"{k} · {v}": text_value(row.get(k)) for k, v in self.columns.items()}}
                for row in self.rows[:limit]]

    def document(self):
        segments = {}
        for row in self.rows:
            locator = f"{self.sheet}!Zeile {row['_row']}"
            segments[locator] = json.dumps({f"{k} · {v}": text_value(row.get(k)) for k, v in self.columns.items()}, ensure_ascii=False)
        if sum(len(v) for v in segments.values()) > 80000:
            raise ValueError("Tabellentext zu gross. Maximal 80000 Zeichen je Tabelle; Datei fachlich aufteilen.")
        return Document(self.document_id, self.name, self.sha256, "BESTAETIGTE_TABELLE", segments, [], [])


def read_table(name, raw, sheet=None, header_row=1, encoding="utf-8-sig"):
    if len(raw) > MAX_BYTES or not 1 <= int(header_row) <= 50:
        raise ValueError("Maximal 5 MiB; Überschriftenzeile zwischen 1 und 50 wählen.")
    suffix = name.rsplit(".", 1)[-1].lower()
    rows, epoch = [], None
    if suffix == "xlsx":
        wb = _workbook(raw)
        try:
            ws = wb[sheet or wb.sheetnames[0]]
            if (ws.max_row or 0) > MAX_ROWS + 50 or (ws.max_column or 0) > 50:
                raise ValueError("Excel: maximal 1000 Datenzeilen und 50 Spalten; Datei aufteilen.")
            epoch = wb.epoch
            materialized = []
            for cells in ws.iter_rows():
                values = []
                for cell in cells:
                    v = cell.value
                    fmt = re.sub(r'"[^"]*"', '', cell.number_format or '').lower()
                    if isinstance(v, datetime) and not any(x in fmt for x in ["h", "s"]):
                        v = v.date()  # A date-only cell does not prove an exact midnight timestamp.
                    elif isinstance(v, (int, float)) and not isinstance(v, bool) and re.fullmatch(r"0{2,20}", fmt) and int(v) == v:
                        v = f"{int(v):0{len(fmt)}d}"  # Preserve explicitly formatted leading zeroes in IDs.
                    values.append(v)
                materialized.append(values)
            sheet = ws.title
        finally:
            wb.close()
    elif suffix == "csv":
        decoded = raw.decode(encoding)
        try:
            dialect = csv.Sniffer().sniff(decoded[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        materialized = list(csv.reader(io.StringIO(decoded), dialect))
        sheet = "CSV"
    else:
        raise ValueError("Strukturierter Kundenimport unterstützt CSV und XLSX.")
    if len(materialized) < header_row:
        raise ValueError("Die gewählte Überschriftenzeile existiert nicht.")
    from openpyxl.utils import get_column_letter
    header = materialized[header_row - 1]
    if not header or len(header) > 50:
        raise ValueError("Keine Überschriften oder mehr als 50 Spalten.")
    columns = {get_column_letter(i + 1): text_value(v) or f"Ohne Überschrift {i+1}" for i, v in enumerate(header)}
    for number, values in enumerate(materialized[header_row:], header_row + 1):
        if not any(text_value(v) for v in values):
            continue
        if len(values) > len(header) and any(text_value(v) for v in values[len(header):]):
            raise ValueError(f"Zeile {number}: mehr Daten als Überschriften.")
        if len(rows) >= MAX_ROWS:
            raise ValueError("Maximal 1000 nichtleere Datenzeilen pro Tabelle.")
        rows.append({"_row": number, **{key: values[i] if i < len(values) else None for i, key in enumerate(columns)}})
    if not rows:
        raise ValueError("Keine Daten unterhalb der Überschriften.")
    return RawTable(name, hashlib.sha256(raw).hexdigest(), sheet, header_row, columns, rows, epoch)


def suggest_columns(table, fields):
    """Rank headers and value profiles. Suggestions are not accepted mappings."""
    result = {}
    for field, spec in fields.items():
        aliases = {name_key(x) for x in [field, spec.get("label", field), *spec.get("aliases", [])]}
        ranked = []
        for col, header in table.columns.items():
            key = name_key(header)
            score, reason = 0, "Keine eindeutige Namenszuordnung"
            if key in aliases:
                score, reason = 100, "Spaltenname entspricht einem bekannten Alias"
            elif any(len(a) >= 4 and (a in key or key in a) for a in aliases if key):
                score, reason = 65, "Teilweise Übereinstimmung des Spaltennamens"
            values = [r[col] for r in table.rows[:25] if text_value(r.get(col))]
            if spec["type"] == "datetime" and values:
                count = sum(isinstance(v, (date, datetime)) or bool(re.search(r"\d{1,4}[-./]\d{1,2}[-./]\d{1,4}", text_value(v))) for v in values)
                if count / len(values) > 0.7:
                    score += 15
                    reason += "; Datumswerte erkannt"
            ranked.append({"column": col, "header": header, "score": score, "reason": reason})
        result[field] = sorted(ranked, key=lambda r: (-r["score"], r["column"]))[:3]
    return result


def suggest_header_row(name, raw, fields, sheet=None):
    """Choose a likely header among the first ten rows; the UI still lets users correct it."""
    aliases = {name_key(v) for field, spec in fields.items() for v in [field, spec.get("label", field), *spec.get("aliases", [])]}
    if name.lower().endswith(".xlsx"):
        wb = _workbook(raw)
        try:
            rows = list(wb[sheet or wb.sheetnames[0]].iter_rows(max_row=10, max_col=50, values_only=True))
        finally:
            wb.close()
    else:
        try:
            decoded = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            decoded = raw.decode("cp1252")
        try:
            dialect = csv.Sniffer().sniff(decoded[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(decoded), dialect))[:10]
    ranked = [(sum(name_key(v) in aliases for v in row if text_value(v)), -i) for i, row in enumerate(rows, 1)]
    return -max(ranked)[1] if ranked else 1


def _localize(dt, zone_name):
    zone = ZoneInfo(zone_name)
    candidates = {}
    for fold in [0, 1]:
        aware = dt.replace(tzinfo=zone, fold=fold)
        if aware.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == dt:
            candidates[aware.utcoffset()] = aware
    if len(candidates) != 1:
        raise ValueError("Mehrdeutige oder nicht existierende Lokalzeit beim Sommerzeitwechsel; UTC-Offset erforderlich.")
    return next(iter(candidates.values()))


def parse_datetime(value, zone_name="Europe/Zurich", date_order="DMY", extra_time=None, epoch=None):
    if not text_value(value):
        return None, None
    precision = "datetime"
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
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if not re.search(r"[T ]\d{1,2}:\d{2}", text):
                precision = "date"
        except ValueError:
            dt = None
            formats = ["%d.%m.%Y", "%d.%m.%y"]
            formats += ["%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"] if date_order == "DMY" else ["%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y"]
            for fmt in formats:
                for tail in [" %H:%M:%S", " %H:%M", ""]:
                    try:
                        dt = datetime.strptime(text, fmt + tail)
                        precision = "datetime" if tail else "date"
                        break
                    except ValueError:
                        continue
                if dt is not None:
                    break
            if dt is None:
                raise ValueError("Datum/Zeit nicht erkannt. Formatwahl und getrennte Zeitspalte prüfen.")
    if text_value(extra_time):
        if isinstance(extra_time, datetime):
            t = extra_time.timetz()
        elif isinstance(extra_time, time):
            t = extra_time
        elif isinstance(extra_time, (int, float)) and 0 <= extra_time < 1:
            total = round(extra_time * 86400)
            if total >= 86400:
                raise ValueError("Zeitwert ausserhalb eines Tages.")
            t = time(total // 3600, total % 3600 // 60, total % 60)
        else:
            t = time.fromisoformat(text_value(extra_time))
        dt, precision = datetime.combine(dt.date(), t), "datetime"
    aware = _localize(dt, zone_name) if dt.tzinfo is None else dt
    return aware.astimezone(timezone.utc).isoformat(), precision


def normalize_table(table, fields, mapping, options):
    """Return data plus all conversion issues; missing values are never fabricated."""
    zone = options.get("timezone", "Europe/Zurich")
    ZoneInfo(zone)
    if options.get("date_order", "DMY") not in {"DMY", "MDY"}:
        raise ValueError("Datumsreihenfolge muss DMY oder MDY sein.")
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
            "locator": f"{table.sheet}!Zeile {source['_row']}", "sha256": table.sha256,
        }}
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
                        value, zone, options.get("date_order", "DMY"), source.get(selection.get("time_column")), table.epoch)
                elif spec["type"] == "number":
                    value = text_value(value).replace("'", "").replace("’", "").replace(" ", "")
                    if options.get("decimal_separator", ".") == ",":
                        value = value.replace(".", "").replace(",", ".")
                    elif "," in value:
                        raise ValueError("Komma im Zahlenwert; Dezimaltrennzeichen bestätigen.")
                    number = Decimal(value)
                    if not number.is_finite():
                        raise ValueError("Nicht endlicher Zahlenwert.")
                    row[field] = str(number)
                elif spec["type"] in {"enum", "boolean"}:
                    raw = text_value(value)
                    value_map = options.get("value_maps", {}).get(field, {})
                    translated = value_map.get(raw, raw)
                    if spec["type"] == "boolean":
                        allowed = {"true": True, "false": False}
                        if text_value(translated).casefold() not in allowed:
                            raise ValueError("Wert nicht als true/false bestätigt.")
                        row[field] = allowed[text_value(translated).casefold()]
                    else:
                        if translated not in spec["values"]:
                            raise ValueError("Statuswert nicht einer erlaubten Kategorie zugeordnet.")
                        row[field] = translated
                else:
                    row[field] = text_value(value)
            except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
                row[field] = None
                row["_errors"][field] = str(exc)
        normalized.append(row)
    receipt = {"file": table.name, "sha256": table.sha256, "sheet": table.sheet,
               "header_row": table.header_row, "mapping": mapping, "options": options,
               "rows": len(normalized), "conversion_issues": sum(bool(r["_errors"]) for r in normalized),
               "confirmation": "Zuordnung und Normalisierung vor Prüfung vom Benutzer bestätigt"}
    return normalized, receipt
