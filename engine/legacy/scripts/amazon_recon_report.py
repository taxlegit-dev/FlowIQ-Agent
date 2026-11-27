"""amazon_recon_report.py - the Tally x Amazon reconciliation working paper (Excel), written by UC9 at every run.
Sheets: Summary (by rule, claims vs corrections), Exceptions (one row per difference, with the action), Timing items (explained,
no action), FBA stock (Tally FBA godown vs Amazon ending balance, SKU by SKU, explained / unexplained). Branded FlowIQ."""
import datetime as dt
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

RULES = {"R01": "Order completeness", "R02": "Invoice accuracy", "R03": "GST classification", "R04": "Cut-off", "R05": "Refunds vs credit notes",
         "R06": "Settlement vs Tally journal", "R07": "Unsettled / short-paid orders", "R08": "Settlement vs bank", "R09": "Fee audit (rate card)",
         "R10": "TCS (s.52) and GSTR-8", "R11": "TDS vs 26AS", "R12": "ITC on Amazon fee invoices", "R13": "FBA inventory", "R14": "Open receivable bills"}
ACT = {"amazon_claim": "Claim from Amazon", "books_correction": "Correct in Tally", "gst_correction": "GST correction", "investigate": "Investigate"}
HEAD, SEC, INK, MUT = "1E3A5F", "E8EEF5", "1F2937", "6B7280"
INR = '[$₹-4009]#,##,##0.00;-[$₹-4009]#,##,##0.00;"-"'


def _ws(wb, name, widths):
    ws = wb.create_sheet(name); ws.sheet_view.showGridLines = False
    for i, w in enumerate(widths, 1): ws.column_dimensions[get_column_letter(i)].width = w
    return ws


def _c(ws, r, c, v, bold=False, color=INK, fill=None, fmt=None, wrap=True, size=10):
    x = ws.cell(r, c, v); x.font = Font(name="Arial", size=size, bold=bold, color=color)
    x.alignment = Alignment(vertical="top", wrap_text=wrap)
    if fill: x.fill = PatternFill("solid", fgColor=fill)
    if fmt: x.number_format = fmt
    return x


def _table(ws, r, head, rows, money=()):
    for i, h in enumerate(head, 1): _c(ws, r, i, h, bold=True, color="FFFFFF", fill=HEAD)
    r += 1; first = r
    for row in rows:
        for i, v in enumerate(row, 1):
            x = _c(ws, r, i, v, fmt=INR if (i - 1) in money else None)
            x.border = Border(bottom=Side(style="thin", color="D1D5DB"))
        r += 1
    return first, r - 1, r + 1


def write(R, path, cid=""):
    from common import company_alias
    wb = Workbook(); wb.remove(wb.active); X = R.ex; s = R.summary
    ws = _ws(wb, "Summary", [34, 12, 18, 12, 18, 12, 18])
    _c(ws, 1, 1, f"{company_alias(cid) if cid else ''} - Tally x Amazon reconciliation", bold=True, size=14, wrap=False)
    _c(ws, 2, 1, f"Books up to {R.asof}; prepared by FlowIQ on {dt.date.today():%d-%b-%Y}", color=MUT, wrap=False)
    r = 4
    for k, v in (("Amazon orders shipped", s.get("amazon_orders_shipped")), ("Amazon sales value", s.get("amazon_sales_value")),
                 ("Amazon refunds", s.get("amazon_refunds")), ("Settlements reconciled", s.get("settlements")),
                 ("Fee lines recomputed from the rate card", s.get("fee_lines_checked")), ("Open receivable bills", s.get("open_receivable_bills")),
                 ("  of which timing (open settlement)", s.get("open_bills_timing")), ("Exceptions", len(X)), ("Timing items (no action)", len(R.timing))):
        _c(ws, r, 1, k); _c(ws, r, 2, v, fmt=INR if k == "Amazon sales value" else None); r += 1
    r += 1
    _c(ws, r, 1, "Exceptions by check", bold=True, fill=SEC); r += 1
    rows = []
    for rule in RULES:
        xs = [e for e in X if e["rule"] == rule]
        cl = [e for e in xs if e["action_type"] == "amazon_claim"]; co = [e for e in xs if e["action_type"] != "amazon_claim"]
        rows.append([f"{rule} {RULES[rule]}", len(xs), sum(e["amount"] for e in xs), len(cl), sum(e["amount"] for e in cl), len(co), sum(e["amount"] for e in co)])
    f, l, r = _table(ws, r, ["Check", "Exceptions", "Value", "Claims", "Claim value", "Corrections", "Correction value"], rows, money=(2, 4, 6))
    _c(ws, l + 1, 1, "Total", bold=True)
    for col in "BCDEFG":
        x = ws[f"{col}{l + 1}"]; x.value = f"=SUM({col}{f}:{col}{l})"; x.font = Font(name="Arial", bold=True); x.number_format = INR if col in "CEG" else "0"
    ws2 = _ws(wb, "Exceptions", [7, 34, 24, 14, 48, 48, 44, 44, 18, 14])
    _table(ws2, 1, ["Rule", "Check", "Key (order / settlement / SKU)", "Amount", "In Tally", "In Amazon", "Likely cause", "Recommended action", "Action", "SKU"],
           [[e["rule"], e["check"], e["key"], e["amount"], e["tally"], e["amazon"], e["cause"], e["action"], ACT.get(e["action_type"], e["action_type"]), e.get("sku", "")]
            for e in sorted(X, key=lambda e: (e["rule"], -e["amount"]))], money=(3,))
    ws3 = _ws(wb, "Timing items", [7, 30, 14, 70])
    _table(ws3, 1, ["Rule", "Key", "Amount", "Why it is timing (no action)"], [[t["rule"], t["key"], t["amount"], t["what"]] for t in R.timing], money=(2,))
    fs = s.get("fba_stock") or []
    if fs:
        ws4 = _ws(wb, "FBA stock", [16, 34, 12, 12, 12, 12, 12])
        _table(ws4, 1, ["SKU", "Tally item", "Tally FBA", "Amazon FBA", "Difference", "Explained", "Unexplained"],
               [[x["sku"], x["item"], float(x["tally"]), float(x["amazon"]), float(x["diff"]), float(x["explained"]), float(x["unexplained"])] for x in fs])
    for w in wb.worksheets:
        w.page_setup.orientation = "landscape"; w.page_setup.fitToWidth = 1; w.page_setup.fitToHeight = 0; w.sheet_properties.pageSetUpPr.fitToPage = True
    wb.calculation.fullCalcOnLoad = True; wb.properties.creator = "FlowIQ"
    wb.save(path)
    return path
