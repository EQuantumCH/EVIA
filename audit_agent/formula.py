"""Small, safe formula language for recalculation and conditions in rules.

No eval: the expression is parsed with ast and only a whitelist of nodes and functions
is executed. Variables are fields of the merged evidence record (or columns of the sample).

Supported: numbers, texts, + - * / ** %, comparisons, and/or/not, «a if cond else b», in / not in,
functions min, max, abs, round, months(start, end), days(start, end), year(d), month(d), day(d) and
lookup("result column", "key column", value, ["key column", value, ...]) on uploaded reference tables.
"""
from __future__ import annotations

import ast
import operator
from datetime import date, datetime
from decimal import Decimal

import re

from .importer import name_key, text_value

MAX_LENGTH = 1500


class FormulaError(ValueError):
    pass


class NoEntry(FormulaError):
    pass


class Missing(FormulaError):
    def __init__(self, name):
        super().__init__(f"Wert «{name}» fehlt")
        self.name = name


def months(start, end):
    """Elapsed months, start month counted: 01.07.2026 → 30.09.2026 = 3. Start after end = 0."""
    start, end = as_date(start), as_date(end)
    if start > end:
        return 0
    return (end.year - start.year) * 12 + end.month - start.month + 1


def days(start, end):
    """Days from start to end, both counted: 01.05.2026 → 30.09.2026 = 153. Start after end = 0."""
    start, end = as_date(start), as_date(end)
    return max(0, (end - start).days + 1)


def as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise FormulaError(f"«{text_value(value)}» ist kein Datum")


def as_number(value):
    if isinstance(value, bool):
        raise FormulaError("Wahrheitswert statt Zahl")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, Decimal):
        return float(value)
    try:
        return float(Decimal(text_value(value).replace("’", "").replace("'", "")))
    except Exception:
        raise FormulaError(f"«{text_value(value)}» ist keine Zahl") from None


def same(a, b):
    """Equality for table keys and conditions: numbers numerically, texts without case/space differences."""
    if a is None or b is None:
        return a is None and b is None
    try:
        if not isinstance(a, (date, datetime)) and not isinstance(b, (date, datetime)):
            return as_number(a) == as_number(b)
    except FormulaError:
        pass
    if isinstance(a, (date, datetime)) or isinstance(b, (date, datetime)):
        try:
            return as_date(a) == as_date(b)
        except FormulaError:
            return False
    return same_text(a, b)


def same_text(a, b):
    """Texts without case/space differences; a code with an attached description counts as the code:
    «EP-RA18 – Risk Attaching kurz (18 Mt.)» = «EP-RA18», «MAR – Marine (Transport)» = «MAR»."""
    norm = lambda v: " ".join(text_value(v).split()).casefold()
    if norm(a) == norm(b):
        return True
    (ca, da), (cb, db) = code_part(a), code_part(b)
    return bool(da or db) and norm(ca) == norm(cb)


_CODE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.:/#-]{0,30})\s*(?:\s[–—-]\s+(.+)|\((.+)\))$")


def code_part(value):
    """(code, description) for «CODE – Beschreibung» or «CODE (Beschreibung)»; otherwise (text, None)."""
    text = " ".join(text_value(value).split())
    m = _CODE.match(text)
    if m and re.search(r"[A-Za-z]", m.group(1)):
        return m.group(1), (m.group(2) or m.group(3)).strip()
    return text, None


def find_column(table, name):
    """(column, exact): same name ignoring case/punctuation, else a unique column containing the name (or vice versa)."""
    key = name_key(name)
    exact = [c for c in table["columns"] if name_key(c) == key]
    if exact:
        return exact[0], True
    loose = [c for c in table["columns"] if len(key) >= 3 and len(name_key(c)) >= 3 and (key in name_key(c) or name_key(c) in key)]
    return (loose[0], False) if len(loose) == 1 else (None, False)


def table_lookup(tables, result, pairs, table_hint=""):
    """Value of column result in the single row where all key columns equal the values.

    The table is the one that has all named columns (a hint narrows the choice). Returns (value, source)."""
    names = [result] + [k for k, _ in pairs] if result else [k for k, _ in pairs]
    candidates = []
    for t in tables or []:
        found = [find_column(t, n) for n in names]
        if all(c for c, _ in found):
            exact = sum(e for _, e in found)
            hint = 1 if table_hint and name_key(table_hint) in name_key(t["name"]) else 0
            candidates.append(((exact, hint), t, [c for c, _ in found]))
    if not candidates:
        raise FormulaError("Referenztabelle mit den Spalten " + ", ".join(f"«{n}»" for n in names) + " nicht hochgeladen")
    candidates.sort(key=lambda c: c[0], reverse=True)
    _, table, cols = candidates[0]
    key_cols = cols[1:] if result else cols
    rows = [r for r in table["rows"] if all(same(r.get(c), v) for c, (_, v) in zip(key_cols, pairs))]
    where = ", ".join(f"{k} = {text_value(v)}" for k, v in pairs)
    if not rows:
        raise NoEntry(f"kein Eintrag in {table['name']} für {where}")
    if result:
        values = {text_value(r.get(cols[0])) for r in rows}
        if len(values) > 1:
            raise FormulaError(f"mehrere Einträge in {table['name']} für {where}")
        return rows[0].get(cols[0]), {"name": table["name"], "locator": f"Zeile {rows[0]['_row']}"}
    return True, {"name": table["name"], "locator": f"Zeile {rows[0]['_row']}"}


_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod}
_CMP = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)


class Formula:
    def __init__(self, text):
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_LENGTH:
            raise FormulaError("Formel fehlt oder ist zu lang.")
        try:
            self.tree = ast.parse(text.strip(), mode="eval")
        except SyntaxError as exc:
            raise FormulaError(f"Formel nicht lesbar: {exc.msg}") from None
        self.text = text.strip()
        self.check(self.tree.body)

    def names(self):
        return sorted({n.id for n in ast.walk(self.tree) if isinstance(n, ast.Name)} - FUNCTIONS.keys())

    def check(self, node):
        allowed = (ast.Constant, ast.Name, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call,
                   ast.Tuple, ast.List, ast.Load, ast.Store, ast.NamedExpr, ast.And, ast.Or, ast.Not, ast.USub, ast.UAdd, *_BIN, *_CMP)
        for n in ast.walk(node):
            if not isinstance(n, allowed):
                raise FormulaError(f"Nicht erlaubter Ausdruck: {type(n).__name__}")
            if isinstance(n, ast.Call) and (not isinstance(n.func, ast.Name) or n.func.id not in FUNCTIONS or n.keywords):
                raise FormulaError("Nur Funktionen " + ", ".join(sorted(FUNCTIONS)) + " erlaubt.")
            if isinstance(n, ast.Constant) and not isinstance(n.value, (int, float, str, bool, type(None))):
                raise FormulaError("Nur Zahlen und Texte als Konstanten.")

    def evaluate(self, variables, tables=(), lenient=False):
        """variables: name → value or callable(name) for unknown names. lenient: missing values are None."""
        self.sources = []
        self.variables, self.tables, self.lenient = variables, tables, lenient
        self.local = {}
        return self._eval(self.tree.body)

    def _var(self, name):
        value = self.local[name] if name in self.local else self.variables(name)
        if value is None and not self.lenient:
            raise Missing(name)
        return value

    def _eval(self, n):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            return self._var(n.id)
        if isinstance(n, ast.NamedExpr):  # (name := value) for intermediate results
            self.local[n.target.id] = self._eval(n.value)
            return self.local[n.target.id]
        if isinstance(n, (ast.Tuple, ast.List)):
            return [self._eval(e) for e in n.elts]
        if isinstance(n, ast.UnaryOp):
            v = self._eval(n.operand)
            return not v if isinstance(n.op, ast.Not) else -as_number(v) if isinstance(n.op, ast.USub) else as_number(v)
        if isinstance(n, ast.BoolOp):
            values = (self._eval(e) for e in n.values)
            return all(values) if isinstance(n.op, ast.And) else any(values)
        if isinstance(n, ast.IfExp):
            return self._eval(n.body) if self._eval(n.test) else self._eval(n.orelse)
        if isinstance(n, ast.BinOp):
            a, b = self._eval(n.left), self._eval(n.right)
            try:
                return _BIN[type(n.op)](as_number(a), as_number(b))
            except ZeroDivisionError:
                raise FormulaError("Division durch null") from None
        if isinstance(n, ast.Compare):
            left = self._eval(n.left)
            for op, comp in zip(n.ops, n.comparators):
                right = self._eval(comp)
                if isinstance(op, (ast.In, ast.NotIn)):
                    items = right if isinstance(right, list) else [right]
                    hit = left is not None and any(same(left, x) for x in items)
                    ok = hit if isinstance(op, ast.In) else not hit
                elif isinstance(op, (ast.Eq, ast.NotEq)):
                    ok = same(left, right) if isinstance(op, ast.Eq) else not same(left, right)
                else:
                    if left is None or right is None:
                        raise FormulaError("Vergleich mit fehlendem Wert")
                    if isinstance(left, (date, datetime)) or isinstance(right, (date, datetime)):
                        a, b = as_date(left), as_date(right)
                    else:
                        a, b = as_number(left), as_number(right)
                    ok = {ast.Lt: a < b, ast.LtE: a <= b, ast.Gt: a > b, ast.GtE: a >= b}[type(op)]
                if not ok:
                    return False
                left = right
            return True
        if isinstance(n, ast.Call):
            name = n.func.id
            args = [self._eval(a) for a in n.args]
            if name == "lookup":
                if len(args) < 3 or len(args) % 2 == 0:
                    raise FormulaError('lookup("Ergebnisspalte", "Schlüsselspalte", Wert, …) erwartet')
                pairs = [(text_value(args[i]), args[i + 1]) for i in range(1, len(args), 2)]
                value, source = table_lookup(self.tables, text_value(args[0]), pairs)
                self.sources.append(source)
                return value
            return FUNCTIONS[name](*args)
        raise FormulaError(f"Nicht erlaubter Ausdruck: {type(n).__name__}")


FUNCTIONS = {
    "min": lambda *a: min(as_number(x) for x in a), "max": lambda *a: max(as_number(x) for x in a),
    "abs": lambda a: abs(as_number(a)), "round": lambda a, d=0: round(as_number(a), int(as_number(d))),
    "months": months, "days": days, "year": lambda d: as_date(d).year, "month": lambda d: as_date(d).month,
    "day": lambda d: as_date(d).day, "lookup": None,
}
