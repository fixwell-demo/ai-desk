"""Renders the sample documents of the extraction page: `python scripts/make_sample_documents.py`.

Everything on them is invented. The "scanned" look is CSS only: a little rotation, off-white
paper and a soft shadow. The bytes differ between machines and runs (fonts, PDF timestamps);
size, type and page count do not.
"""

from pathlib import Path
from typing import Literal

from playwright.sync_api import Browser, sync_playwright

OUTPUT = Path(__file__).resolve().parents[1] / "src" / "ai_desk" / "data" / "documents"

STYLE = """
* { box-sizing: border-box; }
body { margin: 0; background: #d9d6cf; color: #26231f;
  font: 15px/1.45 "Courier Prime", "Courier New", Courier, monospace; }
.paper { background: #fbf8f0; box-shadow: 0 2px 14px rgba(0, 0, 0, 0.28); }
h1 { margin: 0 0 4px; font-size: 24px; letter-spacing: 1px; }
h2 { margin: 22px 0 6px; font-size: 16px; }
p { margin: 0 0 4px; }
table { width: 100%; border-collapse: collapse; margin-top: 18px; }
th { text-align: left; border-bottom: 2px solid #26231f; padding: 4px 6px 4px 0; }
td { padding: 5px 6px 5px 0; border-bottom: 1px dashed #8d877b; vertical-align: top; }
.num { text-align: right; white-space: nowrap; }
.totals { width: 55%; margin-left: 45%; }
.totals td { border: 0; }
.strong td { font-weight: bold; border-top: 2px solid #26231f; }
.head { display: flex; justify-content: space-between; gap: 24px; }
.muted { color: #575248; }
"""


def page(body: str, extra: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>{STYLE}{extra}</style></head><body>{body}</body></html>"
    )


def table(headings: list[str], rows: list[list[str]]) -> str:
    head = "".join(
        f"<th{'' if index == 0 else ' class=num'}>{heading}</th>"
        for index, heading in enumerate(headings)
    )
    body = "".join(
        "<tr>"
        + "".join(
            f"<td{'' if index == 0 else ' class=num'}>{cell}</td>" for index, cell in enumerate(row)
        )
        + "</tr>"
        for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def totals(rows: list[tuple[str, str]]) -> str:
    cells = "".join(
        f"<tr{' class=strong' if label.startswith('TOTAL') else ''}>"
        f"<td>{label}</td><td class=num>{value}</td></tr>"
        for label, value in rows
    )
    return f"<table class=totals>{cells}</table>"


SHEET = """
body { padding: 28px; }
.paper { padding: 48px 46px; min-height: 940px; transform: rotate(-0.6deg); }
"""

SUBCONTRACTOR_INVOICE = (
    "<div class=paper><div class=head><div><h1>KESTREL QUAY PLUMBING</h1>"
    "<p>8 Slipway Road, Northbay</p><p>accounts@example.com</p><p>555-0164</p></div>"
    "<div><h2 style='margin-top:0'>INVOICE</h2><p>No. KQP-0417</p>"
    "<p>Date: 2026-12-02</p><p>Due: 2026-12-16</p></div></div>"
    "<h2>Bill to</h2><p>Fixwell Home Services</p><p>1 Foundry Street, Northbay</p>"
    "<p>Job reference: FX-J-0382</p>"
    + table(
        ["Description", "Qty", "Unit price", "Amount"],
        [
            ["Call-out, Lantern Court", "1", "45.00", "45.00"],
            ["Labour, pipe replacement (hours)", "3.5", "40.00", "140.00"],
            ["Copper pipe 22 mm (m)", "4", "8.50", "34.00"],
            ["Compression fittings", "6", "3.20", "19.20"],
            ["Isolation valve", "2", "11.90", "23.80"],
        ],
    )
    + totals([("Subtotal", "262.00"), ("Tax 20%", "52.40"), ("TOTAL USD", "314.40")])
    + "<h2>Notes</h2><p>Payment within 14 days by bank transfer.</p></div>"
)

RECEIPT = (
    "<div class=paper><div class=center><h1>TANNER'S YARD<br>HARDWARE</h1>"
    "<p>22 Tanner's Yard, Northbay</p><p>Tel 555-0187</p></div>"
    "<p style='margin-top:16px'>RECEIPT 008812</p><p>2026-12-09 &nbsp; 10:42</p>"
    + table(
        ["Item", "Qty", "Each", "USD"],
        [
            ["Sealant tube", "2", "4.50", "9.00"],
            ["Pipe tape", "1", "1.20", "1.20"],
            ["Tap washers", "1", "2.80", "2.80"],
            ["Masonry screws", "2", "3.50", "7.00"],
        ],
    )
    + totals([("Subtotal", "20.00"), ("Tax 20%", "4.00"), ("TOTAL USD", "24.00")])
    + "<div class=center style='margin-top:24px'><p>Paid by card</p>"
    "<p>Thank you, come again</p></div></div>"
)
RECEIPT_STYLE = """
body { padding: 30px 34px; }
.paper { padding: 28px 22px 40px; transform: rotate(1.4deg); font-size: 14px; }
.center { text-align: center; }
h1 { font-size: 20px; }
.totals { width: 100%; margin-left: 0; }
"""

JOB_SHEET = (
    "<div class=paper><h1>FIXWELL HOME SERVICES</h1><p>Job sheet FX-JS-0391</p>"
    "<h2>Job</h2><p>Job reference: FX-J-0391</p><p>Date of visit: 2026-12-11</p>"
    "<p>Trade: plumbing</p><p>Technician: R. Calloway</p>"
    "<h2>Customer</h2><p>Odile Harrant</p><p>3 Lantern Court, Northbay</p>"
    "<p>odile.harrant@example.com</p><p>555-0122</p>"
    "<h2>Reported fault</h2><p>Water under the kitchen sink. Supply valve closed by the "
    "customer before arrival.</p>"
    "<h2>Work done</h2><p>Replaced a split section of supply pipe and both isolation valves. "
    "Pressure tested for 20 minutes, no leaks found.</p>"
    "<p class=muted style='margin-top:40px'>Page 1 of 2</p></div>"
    "<div class='paper second'><h1>Parts used</h1><p>Job reference: FX-J-0391</p>"
    + table(
        ["Part", "Qty"],
        [
            ["Copper pipe 15 mm (m)", "2"],
            ["Isolation valve 15 mm", "2"],
            ["Compression couplers", "4"],
            ["Pipe clips", "6"],
        ],
    )
    + "<h2>Remarks</h2><p>Cupboard base is damp; check again at the next visit.</p>"
    "<p style='margin-top:40px'>Customer signature: ______________</p>"
    "<p class=muted style='margin-top:40px'>Page 2 of 2</p></div>"
)
# On paper the page is the sheet: the shadow and the desk behind it would be rasterised.
JOB_SHEET_STYLE = """
body { background: #fbf8f0; font-size: 13px; }
.paper { box-shadow: none; padding: 12mm 14mm; transform: rotate(-0.4deg); }
.second { break-before: page; transform: rotate(0.5deg); }
"""

WRONG_TOTAL_INVOICE = (
    "<div class=paper><div class=head><div><h1>GULLWING CLEANING<br>COOPERATIVE</h1>"
    "<p>5 Ferry Steps, Northbay</p><p>office@example.com</p><p>555-0149</p></div>"
    "<div><h2 style='margin-top:0'>INVOICE</h2><p>No. GW-1187</p>"
    "<p>Date: 2026-12-14</p><p>Due: 2026-12-28</p></div></div>"
    "<h2>Bill to</h2><p>Fixwell Home Services</p><p>1 Foundry Street, Northbay</p>"
    + table(
        ["Description", "Qty", "Unit price", "Amount"],
        [
            ["Move-out clean, two-bedroom flat", "2", "60.00", "120.00"],
            ["Oven deep clean", "1", "35.00", "35.00"],
            ["Window panels", "3", "10.00", "30.00"],
        ],
    )
    + totals([("Subtotal", "185.00"), ("Tax 20%", "37.00"), ("TOTAL USD", "232.00")])
    + "<h2>Notes</h2><p>Please quote the invoice number when paying.</p></div>"
)


def picture(
    browser: Browser,
    name: str,
    html: str,
    width: int,
    kind: Literal["png", "jpeg"],
) -> None:
    context = browser.new_context(viewport={"width": width, "height": 600})
    sheet = context.new_page()
    sheet.set_content(html)
    sheet.screenshot(
        path=OUTPUT / name, full_page=True, type=kind, quality=82 if kind == "jpeg" else None
    )
    context.close()


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        picture(
            browser,
            "subcontractor-invoice.png",
            page(SUBCONTRACTOR_INVOICE, SHEET),
            800,
            "png",
        )
        picture(browser, "till-receipt.jpg", page(RECEIPT, RECEIPT_STYLE), 420, "jpeg")
        picture(browser, "invoice-wrong-total.png", page(WRONG_TOTAL_INVOICE, SHEET), 800, "png")
        sheet = browser.new_page()
        sheet.set_content(page(JOB_SHEET, JOB_SHEET_STYLE))
        sheet.pdf(path=OUTPUT / "job-sheet.pdf", format="A5", print_background=True)
        browser.close()


if __name__ == "__main__":
    main()
