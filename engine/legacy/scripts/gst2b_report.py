"""Excel working paper for the GSTR-2B vs purchase register reconciliation (formulas, not hardcoded totals). Used by UC6;
the vendor-priority thresholds come from the rules sheet (UC6 priority_high_rs / priority_medium_rs)."""
import datetime as dt
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

CATEGORY = {
    "Matched": "Matched", "Matched (tolerance)": "Matched",
    "Probable match": "Review",
    "Value mismatch": "ITC at risk", "Tax head mismatch": "ITC at risk", "GSTIN mismatch": "ITC at risk",
    "Missing in 2B — vendor not filed": "ITC at risk", "Missing in 2B — invoice not uploaded": "ITC at risk",
    "Invalid GSTIN in books": "ITC at risk", "Matched — ITC not available": "ITC at risk",
    "In 2B only — not booked in Tally": "Not in books", "Credit note not booked": "Not in books",
    "In 2B only — ITC not available": "Not in books",
}
F = "Arial"
HDR = PatternFill("solid", fgColor="1F3864")
SUB = PatternFill("solid", fgColor="D9E1F2")
FILLS = {"Matched": "E2EFDA", "Review": "FFF2CC", "ITC at risk": "FCE4D6", "Not in books": "DDEBF7"}
thin = Side(style="thin", color="BFBFBF")
BOX = Border(left=thin, right=thin, top=thin, bottom=thin)
NUM = '#,##0.00;(#,##0.00);"-"'


def _hdr(ws, row, values, widths=None):
    for c, v in enumerate(values, 1):
        cell = ws.cell(row=row, column=c, value=v)
        cell.font = Font(name=F, bold=True, color="FFFFFF", size=10)
        cell.fill = HDR
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        cell.border = BOX
    if widths:
        for c, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(c)].width = w
    ws.row_dimensions[row].height = 32


def _d(v):
    return v if isinstance(v, (dt.date, dt.datetime)) else (None if v in ("", None) else v)


def write_report(path, R, B, G, order, company="", period="", tol=10.0, high=50000, medium=5000):
    wb = Workbook()
    S = wb.active
    S.title = "Summary"
    D = wb.create_sheet("Detail")
    V = wb.create_sheet("Vendor Summary")
    A = wb.create_sheet("Action List")
    BK = wb.create_sheet("Books Data")
    TB = wb.create_sheet("2B Data")

    # ---------------- Detail
    cols = ["Status", "Category", "Party", "GSTIN", "Doc", "Tally Voucher", "Books Inv No", "Books Inv Date",
            "Books Taxable", "Books IGST", "Books CGST", "Books SGST", "Books Cess", "Books ITC",
            "2B Inv No", "2B Inv Date", "2B Taxable", "2B IGST", "2B CGST", "2B SGST", "2B Cess", "2B ITC",
            "ITC Diff (Books − 2B)", "2B ITC Avail", "2B Section", "Supplier Period", "Note", "Action"]
    _hdr(D, 1, cols, [30, 13, 30, 18, 6, 12, 16, 12, 14, 12, 12, 12, 10, 14, 16, 12, 14, 12, 12, 12, 10, 14, 14, 8, 10, 10, 40, 50])
    n = len(R)
    for i, r in enumerate(R.itertuples(index=False), start=2):
        cat = CATEGORY.get(r.status, "Review")
        vals = [r.status, cat, r.party, r.gstin, r.doc_type, r.bk_voucher, r.bk_inv, _d(r.bk_date),
                r.bk_taxable, r.bk_igst, r.bk_cgst, r.bk_sgst, r.bk_cess,
                f'=(J{i}+K{i}+L{i}+M{i})*IF(E{i}="CN",-1,1)',
                r.g_inv, _d(r.g_date), r.g_taxable, r.g_igst, r.g_cgst, r.g_sgst, r.g_cess,
                f'=(R{i}+S{i}+T{i}+U{i})*IF(E{i}="CN",-1,1)', f"=N{i}-V{i}",
                r.g_itc, r.g_section, r.g_period, r.note, r.action]
        fill = PatternFill("solid", fgColor=FILLS[cat])
        for c, v in enumerate(vals, 1):
            cell = D.cell(row=i, column=c, value=v)
            cell.font = Font(name=F, size=9)
            cell.border = BOX
            if c in (8, 16):
                cell.number_format = "DD-MM-YYYY"
            elif 9 <= c <= 14 or 17 <= c <= 23:
                cell.number_format = NUM
            if c <= 2:
                cell.fill = fill
    last = max(n + 1, 2)
    D.freeze_panes = "D2"
    D.auto_filter.ref = f"A1:AB{last}"

    rng = lambda col: f"Detail!${col}$2:${col}${last}"

    # ---------------- Summary
    S.column_dimensions["A"].width = 40
    for c in "BCDE":
        S.column_dimensions[c].width = 18
    S["A1"] = "GSTR-2B vs Books — ITC Reconciliation"
    S["A1"].font = Font(name=F, bold=True, size=14, color="1F3864")
    S["A2"] = f"Company: {company or '—'}    Return period: {period or '—'}"
    S["A3"] = f"Generated: {dt.datetime.now():%d-%m-%Y %H:%M}    Matching tolerance: ₹{tol:,.0f} (input — see note)"
    for c in ("A2", "A3"):
        S[c].font = Font(name=F, size=10, color="595959")

    S["A5"] = "Key figures"; S["A5"].font = Font(name=F, bold=True, size=11)
    kf = [("ITC as per books (Tally)", f"=SUM({rng('N')})"),
          ("ITC as per GSTR-2B", f"=SUM({rng('V')})"),
          ("Net difference (Books − 2B)", "=B6-B7"),
          ("ITC at risk (booked, not supported by 2B)",
           f'=SUMIFS({rng("N")},{rng("B")},"ITC at risk")-SUMIFS({rng("V")},{rng("B")},"ITC at risk",{rng("A")},"<>Matched — ITC not available")'),
          ("ITC in 2B not booked in Tally", f'=SUMIFS({rng("V")},{rng("B")},"Not in books")'),
          ("Matched ITC (safe to claim)", f'=SUMIFS({rng("N")},{rng("B")},"Matched")')]
    for k, (lab, f) in enumerate(kf, start=6):
        S.cell(row=k, column=1, value=lab).font = Font(name=F, size=10, bold=(k in (9,)))
        c = S.cell(row=k, column=2, value=f)
        c.number_format = NUM; c.font = Font(name=F, size=10, bold=(k == 9), color=("C00000" if k == 9 else "000000"))
        c.border = BOX

    S["A13"] = "By status"; S["A13"].font = Font(name=F, bold=True, size=11)
    for c, v in enumerate(["Status", "Category", "Documents", "Books ITC", "2B ITC"], 1):
        cell = S.cell(row=14, column=c, value=v)
        cell.font = Font(name=F, bold=True, color="FFFFFF", size=10); cell.fill = HDR; cell.border = BOX
    r0 = 15
    for k, st in enumerate(order):
        rr = r0 + k
        cat = CATEGORY.get(st, "Review")
        vals = [st, cat, f'=COUNTIF({rng("A")},A{rr})', f'=SUMIF({rng("A")},A{rr},{rng("N")})',
                f'=SUMIF({rng("A")},A{rr},{rng("V")})']
        for c, v in enumerate(vals, 1):
            cell = S.cell(row=rr, column=c, value=v)
            cell.font = Font(name=F, size=10); cell.border = BOX
            if c >= 4: cell.number_format = NUM
            if c <= 2: cell.fill = PatternFill("solid", fgColor=FILLS[cat])
    tr = r0 + len(order)
    S.cell(row=tr, column=1, value="Total").font = Font(name=F, bold=True)
    for c, col in ((3, "C"), (4, "D"), (5, "E")):
        cell = S.cell(row=tr, column=c, value=f"=SUM({col}{r0}:{col}{tr-1})")
        cell.font = Font(name=F, bold=True); cell.border = BOX
        if c >= 4: cell.number_format = NUM
    chk = tr + 2
    S.cell(row=chk, column=1, value="Check: documents in Detail = documents in summary").font = Font(name=F, size=9, italic=True)
    S.cell(row=chk, column=2, value=f'=IF(C{tr}=COUNTA({rng("A")}),"OK","CHECK")').font = Font(name=F, size=9, bold=True)
    S.cell(row=chk + 1, column=1, value="Check: Books ITC in summary = Books Data sheet").font = Font(name=F, size=9, italic=True)
    S.cell(row=chk + 1, column=2, value=f"=IF(ABS(D{tr}-'Books Data'!M{len(B)+2})<1,\"OK\",\"CHECK\")").font = Font(name=F, size=9, bold=True)
    S.cell(row=chk + 3, column=1, value=(
        "Notes: Credit notes are shown as negative ITC. Tolerance is the max ₹ difference in tax treated as "
        "rounding (set when the run is started). 'ITC at risk' = ITC booked in Tally that the 2B does not "
        "support (missing invoice, vendor not filed, value/head/GSTIN mismatch, or 2B marks ITC unavailable). "
        "Review 'Probable match' rows before relying on them.")).font = Font(name=F, size=9, color="595959")
    S.merge_cells(start_row=chk + 3, start_column=1, end_row=chk + 6, end_column=5)
    S.cell(row=chk + 3, column=1).alignment = Alignment(wrap_text=True, vertical="top")

    # ---------------- Vendor summary
    _hdr(V, 1, ["Party", "GSTIN", "Documents", "Open issues", "Books ITC", "2B ITC", "Difference",
                "ITC at risk", "Not in books (2B)", "Priority"], [34, 18, 11, 11, 15, 15, 15, 15, 15, 10])
    vend = (R.groupby("gstin").agg(party=("party", "first")).reset_index()).sort_values("party")
    for i, r in enumerate(vend.itertuples(index=False), start=2):
        g = f"B{i}"
        vals = [r.party, r.gstin, f'=COUNTIF({rng("D")},{g})',
                f'=COUNTIFS({rng("D")},{g},{rng("B")},"<>Matched")',
                f'=SUMIF({rng("D")},{g},{rng("N")})', f'=SUMIF({rng("D")},{g},{rng("V")})', f"=E{i}-F{i}",
                f'=SUMIFS({rng("N")},{rng("D")},{g},{rng("B")},"ITC at risk")-SUMIFS({rng("V")},{rng("D")},{g},{rng("B")},"ITC at risk",{rng("A")},"<>Matched — ITC not available")',
                f'=SUMIFS({rng("V")},{rng("D")},{g},{rng("B")},"Not in books")',
                f'=IF(H{i}>={high:g},"High",IF(H{i}>={medium:g},"Medium",IF(D{i}>0,"Low","-")))']
        for c, v in enumerate(vals, 1):
            cell = V.cell(row=i, column=c, value=v)
            cell.font = Font(name=F, size=9); cell.border = BOX
            if 5 <= c <= 9: cell.number_format = NUM
    V.freeze_panes = "C2"
    V.auto_filter.ref = f"A1:J{len(vend)+1}"
    V.cell(row=len(vend) + 3, column=1, value=f"Priority thresholds (ITC at risk): High ≥ ₹{high:,.0f}; Medium ≥ ₹{medium:,.0f} - from the rules sheet (UC6).").font = Font(name=F, size=8, italic=True, color="595959")

    # ---------------- Action list (open items only)
    open_ = R[R["status"].map(lambda s: CATEGORY.get(s) != "Matched")]
    _hdr(A, 1, ["#", "Status", "Party", "GSTIN", "Invoice No", "Date", "ITC Books", "ITC 2B", "Difference",
                "Action", "Owner", "Follow-up status", "Remarks"], [5, 30, 30, 18, 16, 12, 13, 13, 13, 50, 14, 16, 30])
    dv = DataValidation(type="list", formula1='"Open,Mail sent,Vendor amended,Booked in Tally,Closed,Not claimable"', allow_blank=True)
    A.add_data_validation(dv)
    for i, r in enumerate(open_.itertuples(index=False), start=2):
        inv = r.bk_inv if r.bk_inv not in ("", None) else r.g_inv
        date = r.bk_date if r.bk_date else r.g_date
        vals = [i - 1, r.status, r.party, r.gstin, inv, _d(date), r.bk_tax, r.g_tax, f"=G{i}-H{i}",
                r.action, "", "Open", ""]
        for c, v in enumerate(vals, 1):
            cell = A.cell(row=i, column=c, value=v)
            cell.font = Font(name=F, size=9); cell.border = BOX
            if c == 6: cell.number_format = "DD-MM-YYYY"
            if 7 <= c <= 9: cell.number_format = NUM
            if c >= 11: cell.fill = PatternFill("solid", fgColor="FFFF00")
        dv.add(f"L{i}")
    A.freeze_panes = "C2"
    A.auto_filter.ref = f"A1:M{len(open_)+1}"

    # ---------------- raw data sheets
    def dump(ws, df, cols, title_cols, total_col=None):
        _hdr(ws, 1, title_cols, [16] * len(title_cols))
        for i, r in enumerate(df[cols].itertuples(index=False), start=2):
            for c, v in enumerate(r, 1):
                cell = ws.cell(row=i, column=c, value=_d(v) if not isinstance(v, float) else v)
                cell.font = Font(name=F, size=9)
                if isinstance(v, float): cell.number_format = NUM
                if isinstance(v, (dt.date, dt.datetime)): cell.number_format = "DD-MM-YYYY"
        ws.freeze_panes = "A2"

    bcols = ["rid", "voucher_no", "voucher_date", "party_name", "gstin", "invoice_no", "invoice_date", "doc_type",
             "taxable", "igst", "cgst", "sgst"]
    dump(BK, B, bcols, ["Row ID", "Voucher No", "Voucher Date", "Party", "GSTIN", "Supplier Inv No", "Inv Date",
                        "Doc", "Taxable", "IGST", "CGST", "SGST", "ITC (signed)", "Cess"])
    for i in range(2, len(B) + 2):
        BK.cell(row=i, column=14, value=float(B.iloc[i - 2]["cess"])).number_format = NUM
        BK.cell(row=i, column=13, value=f'=(J{i}+K{i}+L{i}+N{i})*IF(H{i}="CN",-1,1)').number_format = NUM
    tot = len(B) + 2
    BK.cell(row=tot, column=12, value="Total").font = Font(name=F, bold=True)
    BK.cell(row=tot, column=13, value=f"=SUM(M2:M{tot-1})").number_format = NUM

    gcols = ["rid", "section", "party_name", "gstin", "invoice_no", "invoice_date", "doc_type", "taxable", "igst",
             "cgst", "sgst", "cess", "itc_avail", "rcm", "pos", "supplier_period", "filing_date", "reason"]
    dump(TB, G, gcols, ["Row ID", "Section", "Party", "GSTIN", "Doc No", "Doc Date", "Doc", "Taxable", "IGST",
                        "CGST", "SGST", "Cess", "ITC Avail", "RCM", "POS", "Supplier Period", "Filed On", "Reason"])

    for ws in wb.worksheets:
        ws.sheet_view.showGridLines = ws.title not in ("Summary",)
    wb.save(path)
