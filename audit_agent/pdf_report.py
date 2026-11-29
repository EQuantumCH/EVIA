"""Workpaper as a clean PDF: result at a glance, control, criteria, samples, open points, review."""
from __future__ import annotations

import io
from collections import Counter
from datetime import datetime
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)
from xml.sax.saxutils import escape

from .core import EXCEPTION, OK, OPEN, OUTSIDE

NAME = "EVIA – Evidence Valuation Intelligence Agent"
LOGO = Path(__file__).resolve().parent.parent / "assets" / "icon.png"
NAVY, BLUE, LIGHT, LINE, MUTED = (colors.HexColor(c) for c in ("#0F2A4A", "#1E5BB8", "#F3F6FB", "#D5DCE6", "#5B6B82"))
STATUS = {  # label, text colour, background
    OK: ("Erfüllt", "#17663A", "#E3F4EA"),
    EXCEPTION: ("Ausnahme", "#A3221B", "#FBE5E3"),
    OPEN: ("Offen", "#8A5A00", "#FFF2D6"),
    OUTSIDE: ("Ausserhalb Scope", "#4A5568", "#ECEFF3"),
}
LIMITS = [
    "Die KI hat Prüfkriterien und Zuordnungen vorgeschlagen; das Audit-Team hat sie bestätigt. Den Status je "
    "Stichprobe bestimmt ausschliesslich der regelbasierte Code.",
    "Aus PDF und Screenshots gelesene Werte wurden im Beispiel bestätigt, aber nicht technisch verifiziert.",
    "Fehlende, mehrdeutige oder widersprüchliche Nachweise sind als offen ausgewiesen, nie als erfüllt.",
    "Vollständigkeit und Herkunft der Originaldateien sind separat zu prüfen. Kein Prüfungsurteil.",
]

# Standard PDF fonts cover Latin-1/cp1252; replace the few characters outside it.
_REPLACE = {"→": "->", "←": "<-", "≥": ">=", "≤": "<=", "≠": "!=", "✓": "OK", "✗": "x", "…": "...", " ": " ",
            " ": " ", " ": " "}


def clean(value, limit=None):
    text = "" if value is None else str(value)
    for a, b in _REPLACE.items():
        text = text.replace(a, b)
    text = text.encode("cp1252", "replace").decode("cp1252").replace("�", "?")
    text = " ".join(text.split())
    if limit and len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


def _styles():
    base = dict(fontName="Helvetica", fontSize=8.6, leading=11.2, textColor=NAVY, alignment=TA_LEFT)
    s = {
        "body": ParagraphStyle("body", **base),
        "small": ParagraphStyle("small", **{**base, "fontSize": 7.6, "leading": 9.6, "textColor": MUTED}),
        "cell": ParagraphStyle("cell", **{**base, "fontSize": 7.8, "leading": 9.8}),
        "head": ParagraphStyle("head", **{**base, "fontName": "Helvetica-Bold", "fontSize": 7.8, "leading": 9.8,
                                           "textColor": colors.white}),
        "h1": ParagraphStyle("h1", **{**base, "fontName": "Helvetica-Bold", "fontSize": 16, "leading": 19}),
        "h2": ParagraphStyle("h2", **{**base, "fontName": "Helvetica-Bold", "fontSize": 11, "leading": 14,
                                       "textColor": BLUE, "spaceBefore": 9, "spaceAfter": 4}),
        "h3": ParagraphStyle("h3", **{**base, "fontName": "Helvetica-Bold", "fontSize": 8.8, "leading": 11.5,
                                       "spaceBefore": 4, "spaceAfter": 1}),
    }
    return s


def _p(text, style, limit=None):
    return Paragraph(escape(clean(text, limit)), style)


def _pill(status, style):
    label, fg, _ = STATUS.get(status, (status, "#16213A", "#FFFFFF"))
    return Paragraph(f'<font color="{fg}"><b>{escape(label)}</b></font>', style)


def _table(header, rows, widths, s, status_col=None, statuses=()):
    data = [[_p(h, s["head"]) for h in header]] + rows
    t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
    style = [("BACKGROUND", (0, 0), (-1, 0), NAVY), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("LINEBELOW", (0, 1), (-1, -1), 0.4, LINE), ("TOPPADDING", (0, 0), (-1, -1), 3.2),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2), ("LEFTPADDING", (0, 0), (-1, -1), 4),
             ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    for i, st in enumerate(statuses, start=1):
        if status_col is not None and st in STATUS:
            style.append(("BACKGROUND", (status_col, i), (status_col, i), colors.HexColor(STATUS[st][2])))
        elif i % 2 == 0:
            style.append(("BACKGROUND", (0, i), (-1, i), LIGHT))
    t.setStyle(TableStyle(style))
    return t


def _counts(findings, width):
    counts = Counter(f["status"] for f in findings)
    cells, style = [], [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (-1, -1), "CENTER")]
    for i, status in enumerate([OK, EXCEPTION, OPEN, OUTSIDE]):
        label, fg, bg = STATUS[status]
        cells.append(Paragraph(f'<para alignment="center"><font size="20" color="{fg}"><b>{counts[status]}</b></font>'
                               f'<br/><font size="8.5" color="{fg}">{escape(label)}</font></para>',
                               ParagraphStyle("c", fontName="Helvetica", leading=22)))
        style += [("BACKGROUND", (i, 0), (i, 0), colors.HexColor(bg)),
                  ("BOX", (i, 0), (i, 0), 0.6, colors.HexColor(fg))]
    gap = 4 * mm
    t = Table([cells], colWidths=[(width - 3 * gap) / 4] * 4, rowHeights=[17 * mm])
    style += [("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2)]
    t.setStyle(TableStyle(style))
    t.hAlign = "LEFT"
    return t


def _short(f):
    text = f.get("summary") or f.get("reason") or ""
    text = text.split(":", 1)[1].strip() if ":" in text[:40] else text
    return text[:1].upper() + text[1:]


def _sources(f):
    return ", ".join(dict.fromkeys(str(s["name"]).split(" / ")[0] for s in f.get("sources") or []))


def _date(iso):
    try:
        return datetime.fromisoformat(str(iso)).strftime("%d.%m.%Y %H:%M") + " UTC"
    except ValueError:
        return clean(iso)


def workpaper_pdf(case) -> bytes:
    s = _styles()
    page = landscape(A4)
    margin = 14 * mm
    width = page[0] - 2 * margin - 12  # frame padding
    c = case.control
    findings = case.findings or []
    story = []

    # Header
    title = [_p(NAME, s["h1"]), Spacer(1, 2),
             _p(f"Arbeitspapier Vorprüfung · {c.title or 'Kontrolle'}", ParagraphStyle("t", parent=s["body"], fontSize=10.5,
                                                                                       leading=13, textColor=BLUE)),
             Spacer(1, 2),
             _p(f"Erstellt {_date(case.created_at)} · Lauf {case.run_id[:8]} · Modell {case.model if case.model and case.model != 'none' else '–'} · "
                f"Datenfingerabdruck {case.dataset_digest()[:16]}", s["small"])]
    logo = Image(str(LOGO), width=15 * mm, height=15 * mm) if LOGO.exists() else ""
    head = Table([[logo, title]], colWidths=[19 * mm, width - 19 * mm])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("LINEBELOW", (0, 0), (-1, 0), 1.2, BLUE), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [head, Spacer(1, 6)]

    # 1. Result at a glance
    story += [_p("1  Ergebnis auf einen Blick", s["h2"]), _counts(findings, width), Spacer(1, 4)]
    if case.review:
        r = case.review
        story.append(_p(f"Review: {r['decision']} ({r['reviewer']}, {_date(r['at'])})", s["body"]))
    else:
        story.append(_p("Review: noch nicht dokumentiert.", s["body"]))
    if case.agent_error:
        story.append(_p(f"Hinweis zur KI: {case.agent_error}", s["small"], 400))

    # 2. Control and criteria
    story.append(_p("2  Kontrolle und Prüfkriterien", s["h2"]))
    story.append(_p(c.description, s["body"], 1400))
    if c.process:
        story += [Spacer(1, 3), _p(f"Prüfprozess: {c.process}", s["small"], 600)]
    rows = [[_p(r["id"], s["cell"]), _p(r["label"], s["cell"], 300), _p("automatisch", s["cell"])] for r in c.rules]
    rows += [[_p(m["id"], s["cell"]), _p(m["text"], s["cell"], 300), _p(f"manuell: {m['reason']}", s["cell"], 200)]
             for m in c.manual_checks]
    if rows:
        story += [Spacer(1, 5), _table(["ID", "Kriterium", "Ausführung"], rows, [18 * mm, width - 78 * mm, 60 * mm], s,
                                       statuses=[None] * len(rows))]
    if c.assumptions:
        story += [_p("Annahmen", s["h3"])] + [_p(f"• {a}", s["body"], 400) for a in c.assumptions]

    # 3. Samples
    story.append(_p("3  Ergebnisse je Stichprobe", s["h2"]))
    rows = [[_p(f["sample_id"], s["cell"]), _p(f.get("reference_id") or f.get("user_id"), s["cell"], 60),
             _pill(f["status"], s["cell"]), _p(_short(f), s["cell"], 520), _p(_sources(f), s["cell"], 220)]
            for f in findings]
    if rows:
        story.append(_table(["Sample", "Vorgang", "Status", "Begründung", "Nachweis"], rows,
                            [16 * mm, 28 * mm, 24 * mm, width - 143 * mm, 75 * mm], s, status_col=2,
                            statuses=[f["status"] for f in findings]))
    else:
        story.append(_p("Keine Stichproben ausgewertet.", s["body"]))

    # 4. Exceptions and open points in detail
    issues = [f for f in findings if f["status"] in (EXCEPTION, OPEN)]
    if issues:
        story.append(_p("4  Ausnahmen und offene Punkte im Detail", s["h2"]))
        for f in issues:
            bad = [r for r in f.get("rule_results") or [] if r.get("status") != OK and not r.get("not_applicable")]
            block = [_p(f"{f['sample_id']} · {f.get('reference_id') or f.get('user_id') or ''} · {STATUS[f['status']][0]}", s["h3"])]
            if bad:
                rows = [[_p(r.get("label") or r.get("rule_id"), s["cell"], 160), _pill(r["status"], s["cell"]),
                         _p(r.get("reason"), s["cell"], 420)] for r in bad]
                block.append(_table(["Kriterium", "Status", "Feststellung"], rows,
                                    [70 * mm, 25 * mm, width - 95 * mm], s, status_col=1,
                                    statuses=[r["status"] for r in bad]))
            else:
                block.append(_p(f.get("reason"), s["body"], 500))
            story += [KeepTogether(block), Spacer(1, 3)]

    # 5. Review and limits
    story.append(_p(("5" if issues else "4") + "  Review und Aussagegrenzen", s["h2"]))
    if case.review:
        r = case.review
        rows = [[_p("Reviewer", s["cell"]), _p(r["reviewer"], s["cell"])],
                [_p("Entscheidung", s["cell"]), _p(r["decision"], s["cell"])],
                [_p("Begründung", s["cell"]), _p(r["comment"], s["cell"], 1500)],
                [_p("Zeitpunkt", s["cell"]), _p(_date(r["at"]), s["cell"])]]
        t = Table(rows, colWidths=[35 * mm, width - 35 * mm])
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("BACKGROUND", (0, 0), (0, -1), LIGHT)]))
        story.append(t)
    else:
        story.append(_p("Noch kein Review dokumentiert. Im Schritt «Review und Export» erfassen und neu herunterladen.",
                        s["body"]))
    story += [Spacer(1, 5)] + [_p(f"• {x}", s["small"]) for x in LIMITS]

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(margin + 6, 8 * mm, clean("EVIA · Lehrprototyp mit synthetischen Daten · kein Prüfungsurteil"))
        canvas.drawRightString(page[0] - margin - 6, 8 * mm, f"Seite {doc.page}")
        canvas.restoreState()

    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=page, leftMargin=margin, rightMargin=margin, topMargin=12 * mm,
                            bottomMargin=14 * mm, title=f"EVIA Arbeitspapier {case.run_id[:8]}", author="EVIA")
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
