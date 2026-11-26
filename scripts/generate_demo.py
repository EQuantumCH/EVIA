"""Synthetic demo package for the free-text control (change management).

Creates data/demo/ with:
- Stichprobe.csv                       internal sample, fixed format (25 positions)
- Kunde_Change_Export.xlsx             2'000 rows x 16 columns, title rows, own column names,
                                       separate date/time columns, time-zone column
- Berechtigungsliste_Senior.csv        role list with validity periods (semicolon, dd.mm.yyyy)
- Genehmigung_CHG-104019_Scan.pdf      scanned approval form (image only, no text layer)
- Screenshot_Changetool_CHG-104023.png screenshot of an internal tool
- Change_Policy_Auszug.txt             context document
All names and values are fictitious. No network access.
"""
from __future__ import annotations

import csv
import random
from datetime import datetime, timedelta, date, time
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Font
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "data" / "demo"
ZRH = ZoneInfo("Europe/Zurich")
DESCRIPTION = ("Programmänderungen müssen vor der Produktivsetzung durch einen zum jeweiligen Zeitpunkt "
               "berechtigten Senior-Mitarbeitenden geprüft und genehmigt worden sein.")
DEVS = [f"DEV{i:02d}" for i in range(1, 31)]
SENIORS = ["SEN01", "SEN02", "SEN03", "SEN04", "SEN05"]


def font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def main(seed=7):
    rnd = random.Random(seed)
    OUT.mkdir(parents=True, exist_ok=True)
    headers = ["Change-Nr.", "Kurzbeschreibung", "Applikation", "Antragsteller", "Entwickler", "Priorität",
               "Status", "Kategorie", "Genehmigt durch", "Genehmigungsdatum", "Genehmigungszeit", "Zeitzone",
               "Produktivsetzung", "Deployment durch", "Testergebnis", "Bemerkung"]
    rows = []
    base = datetime(2026, 1, 5, 8, 0)
    for i in range(2000):
        chg = f"CHG-{100000 + i}"
        deploy = base + timedelta(hours=rnd.randint(0, 24 * 300))
        approve = deploy - timedelta(hours=rnd.randint(2, 96), minutes=rnd.randint(0, 59))
        rows.append({
            "Change-Nr.": chg, "Kurzbeschreibung": f"Anpassung Modul {rnd.choice(['FI', 'CO', 'MM', 'SD', 'HR'])} #{i}",
            "Applikation": "ERP-CH" if i % 9 else "CRM-CH", "Antragsteller": rnd.choice(DEVS), "Entwickler": rnd.choice(DEVS),
            "Priorität": rnd.choice(["Niedrig", "Mittel", "Hoch"]), "Status": "Abgeschlossen", "Kategorie": rnd.choice(["Standard", "Normal", "Notfall"]),
            "Genehmigt durch": rnd.choice(SENIORS[:3]), "Genehmigungsdatum": approve.date(), "Genehmigungszeit": approve.time().replace(second=0),
            "Zeitzone": rnd.choice(["Europe/Zurich", "CEST" if approve.replace(tzinfo=ZRH).dst() else "CET"]),
            "Produktivsetzung": deploy.strftime("%d.%m.%Y %H:%M"), "Deployment durch": rnd.choice(["OPS01", "OPS02"]),
            "Testergebnis": rnd.choice(["bestanden", "ok", "passed"]), "Bemerkung": ""})
    # Sample positions: index -> scenario
    picks = [37, 112, 205, 288, 351, 402, 517, 640, 733, 815, 906, 999, 1077, 1150, 1233,  # S001-S015 regular
             1301, 1388, 1450, 19, 1512, 1604, 1688, 1777, 23, 1890]                         # S016-S025 special
    samples = []
    for n, idx in enumerate(picks, 1):
        r = rows[idx]
        r["Applikation"] = "ERP-CH"
        samples.append({"n": n, "row": r})

    def set_times(r, approve, deploy, tz="Europe/Zurich"):
        r["Genehmigungsdatum"], r["Genehmigungszeit"], r["Zeitzone"] = approve.date(), approve.time(), tz
        r["Produktivsetzung"] = deploy.strftime("%d.%m.%Y %H:%M")

    special = {s["n"]: s["row"] for s in samples}
    # S016: approval after deployment -> exception
    set_times(special[16], datetime(2026, 9, 14, 16, 30), datetime(2026, 9, 14, 9, 15))
    # S017: SEN04 only senior from 01.10.2026; approval in September -> exception
    special[17]["Genehmigt durch"] = "SEN04"
    set_times(special[17], datetime(2026, 9, 21, 10, 0), datetime(2026, 9, 22, 18, 0))
    # S018: SEN05 senior role ended 30.06.2026; approval in August -> exception
    special[18]["Genehmigt durch"] = "SEN05"
    set_times(special[18], datetime(2026, 8, 3, 11, 20), datetime(2026, 8, 4, 7, 0))
    # S019: not in export, only in the scanned approval form (PDF)
    s19 = rows.pop(19)
    s19["Change-Nr."] = "CHG-104019"
    special[19] = s19
    # S020: identical duplicate row -> two sources, no contradiction
    rows.append(dict(special[20]))
    # S021: contradictory duplicate (different approval time)
    dup = dict(special[21])
    dup["Genehmigungszeit"] = time(23, 55)
    rows.append(dup)
    # S022: approval date without time on the deployment day -> open, no time invented
    special[22]["Genehmigungszeit"] = None
    d22 = datetime(2026, 10, 7, 15, 0)
    special[22]["Genehmigungsdatum"], special[22]["Produktivsetzung"] = d22.date(), d22.strftime("%d.%m.%Y %H:%M")
    # S023: same change number exported only for another system -> open
    special[23]["Applikation"] = "CRM-CH"
    # S024: not in export, only in a screenshot of the change tool
    s24 = rows.pop(rows.index(special[24]))
    s24["Change-Nr."] = "CHG-104023"
    special[24] = s24
    # S025: approver missing
    special[25]["Genehmigt durch"] = None

    # samples.csv (fixed internal format)
    with (OUT / "Stichprobe.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["sample_id", "user_id", "system", "event_at", "reference_id"])
        for n in range(1, 26):
            r = special[n]
            deploy = datetime.strptime(r["Produktivsetzung"], "%d.%m.%Y %H:%M").replace(tzinfo=ZRH)
            w.writerow([f"S{n:03d}", r["Entwickler"], "ERP-CH", deploy.isoformat(), r["Change-Nr."]])

    # Excel export with title rows
    wb = Workbook()
    ws = wb.active
    ws.title = "Changes"
    ws.append(["Change-Export Changetool – synthetische Lehrdaten"])
    ws.append([f"Exportiert am 24.11.2026 07:45, {len(rows)} Datensätze"])
    ws.append(headers)
    for c in ws[3]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([r[h] for h in headers])
        ws.cell(ws.max_row, 10).number_format = "DD.MM.YYYY"
        ws.cell(ws.max_row, 11).number_format = "HH:MM"
    wb.save(OUT / "Kunde_Change_Export.xlsx")

    # Authorization list (different column names, ; separator, dd.mm.yyyy)
    with (OUT / "Berechtigungsliste_Senior.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Mitarbeiter-ID", "Name", "Funktion", "gültig ab", "gültig bis", "Abteilung"])
        w.writerow(["SEN01", "A. Muster", "Senior Developer", "01.01.2024", "", "IT Applikationen"])
        w.writerow(["SEN02", "B. Beispiel", "Senior Engineer", "15.03.2025", "", "IT Applikationen"])
        w.writerow(["SEN03", "C. Test", "Senior Developer", "01.01.2026", "31.12.2026", "IT Betrieb"])
        w.writerow(["SEN04", "D. Probe", "Developer", "01.01.2025", "30.09.2026", "IT Applikationen"])
        w.writerow(["SEN04", "D. Probe", "Senior Developer", "01.10.2026", "", "IT Applikationen"])
        w.writerow(["SEN05", "E. Fiktiv", "Senior Developer", "01.01.2023", "30.06.2026", "IT Applikationen"])
        w.writerow(["SEN05", "E. Fiktiv", "Teamleiter Support", "01.07.2026", "", "IT Support"])

    # Scanned approval form (image-only PDF)
    img = Image.new("RGB", (1240, 1150), "white")
    d = ImageDraw.Draw(img)
    d.text((90, 90), "Change-Genehmigungsformular", fill="black", font=font(48))
    d.text((90, 160), "Synthetisches Lehrbeispiel - eingescannt", fill="gray", font=font(26))
    y = 280
    for label, value in [("Change-Nr.:", "CHG-104019"), ("Applikation:", "ERP-CH"), ("Entwickler:", s19["Entwickler"]),
                         ("Geprueft und genehmigt durch:", "SEN02"), ("Datum / Zeit der Genehmigung:", "12.02.2026 09:40 MEZ"),
                         ("Geplante Produktivsetzung:", s19["Produktivsetzung"]), ("Unterschrift:", "~ SEN02 ~")]:
        d.text((90, y), label, fill="black", font=font(32))
        d.text((640, y), value, fill="black", font=font(32))
        d.line((630, y + 44, 1150, y + 44), fill="gray", width=2)
        y += 110
    d.rectangle((80, 260, 1160, y), outline="black", width=3)
    img = img.rotate(0.6, expand=False, fillcolor="white")
    img.save(OUT / "Genehmigung_CHG-104019_Scan.pdf", "PDF", resolution=150)

    # Screenshot of a fictitious change tool
    img = Image.new("RGB", (1400, 820), (246, 248, 250))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 1400, 70), fill=(31, 60, 92))
    d.text((30, 18), "Changetool  >  CHG-104023", fill="white", font=font(30))
    fields = [("Number", "CHG-104023"), ("Configuration item", "ERP-CH"), ("Assigned developer", s24["Entwickler"]),
              ("State", "Closed - Implemented"), ("Approved by", "SEN01"), ("Approval time", "2026-03-02 14:05 UTC"),
              ("Implemented on", datetime.strptime(s24["Produktivsetzung"], "%d.%m.%Y %H:%M").strftime("%Y-%m-%d %H:%M") + (" CEST" if datetime.strptime(s24["Produktivsetzung"], "%d.%m.%Y %H:%M").replace(tzinfo=ZRH).dst() else " CET")),
              ("Implemented by", "OPS02")]
    y = 110
    for label, value in fields:
        d.text((40, y), label, fill=(90, 100, 110), font=font(26))
        d.rectangle((420, y - 8, 1300, y + 40), outline=(200, 205, 210), fill="white")
        d.text((435, y), value, fill=(20, 20, 20), font=font(26))
        y += 80
    img.save(OUT / "Screenshot_Changetool_CHG-104023.png")

    (OUT / "Change_Policy_Auszug.txt").write_text(
        "Change-Policy (Auszug, synthetisch)\n"
        "1. Jede Programmänderung an ERP-CH benötigt vor der Produktivsetzung eine Genehmigung.\n"
        "2. Genehmigen dürfen nur Mitarbeitende mit Senior-Funktion gemäss Berechtigungsliste.\n"
        "3. Massgebend ist die Funktion zum Zeitpunkt der Genehmigung.\n", encoding="utf-8")
    (OUT / "Kontrollbeschreibung.txt").write_text(DESCRIPTION + "\n", encoding="utf-8")
    print("Demo-Dateien erstellt in", OUT)


if __name__ == "__main__":
    main()
