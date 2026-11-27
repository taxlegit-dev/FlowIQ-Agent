"""impact_report_xlsx.py - the Impact Report as an Excel workbook (one per company), for the CFO.

Sheet 1 "Overview": a one-page executive summary for the period chosen in the workbook itself (This month / Last week /
Custom dates in cell C5 - every figure, table and chart recalculates). Then one sheet per use case (its figures for the
same period, top results, every action with its follow-up status, and the activity log). The data sheets at the end hold
the daily history and logs the formulas read; nothing on the Overview is typed in.

Figures are the same as the dashboard's Impact report and the PDF Action report:
  achieved   = realised amounts confirmed in Tally, by the date they were recorded (part payments and closures)
  collected  = payments seen in Tally after a follow-up
  positions  = the end-of-day position from history/daily/<date>.json

Usage: python scripts/impact_report_xlsx.py <company_id> [--out file.xlsx]   (also used by report_center.py)
"""
import datetime as dt, glob, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, read_json, fnum, company_alias, now

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L
from openpyxl.worksheet.datavalidation import DataValidation

FONT = "Arial"
INK, MUT, BRAND, GOOD, BAD, LINE, SOFT, INPUT = "1F2937", "6B7280", "0F5E5A", "047857", "B91C1C", "D9DEE3", "EEF5F4", "FFF4C2"
RS = '"₹"#,##0;-"₹"#,##0;"-"'
RSD = '+"₹"#,##0;-"₹"#,##0;"no change"'
NUM = '#,##0;-#,##0;"-"'
DMY = "d mmm yyyy"
thin = Side(style="thin", color=LINE)


def f(size=10, bold=False, color=INK, italic=False): return Font(name=FONT, size=size, bold=bold, color=color, italic=italic)
def fill(c): return PatternFill("solid", start_color=c, end_color=c)
def D(s):
    try: return dt.date.fromisoformat(str(s)[:10])
    except Exception: return None


def plain_names(cid):
    try:
        from cfo_action_report import area_names, type_label, zero_note, NOCASH
        return area_names(cid), type_label, zero_note, NOCASH
    except Exception:
        return {}, (lambda t: str(t).replace("_", " ").capitalize()), (lambda a: "Resolved - no money recovered"), set()


def build(cid, path=None):
    AREA, TLABEL, ZNOTE, NOCASH = plain_names(cid)
    from common import rules as _r
    CONF = "confirmed in Tally or Amazon" if any(((_r(cid).get("use_cases") or {}).get(u) or {}).get("enabled") for u in ("UC47", "UC48", "UC49", "UC50", "UC51", "UC52", "UC54")) else "confirmed in Tally"
    days = [read_json(p) for p in sorted(glob.glob(os.path.join(cdir(cid, "history", "daily"), "*.json")))]
    days = [d for d in days if d and D(d.get("date"))]
    if not days: raise RuntimeError("no daily history yet - the report needs at least one completed day")
    acts = read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])
    comm = read_json(cdir(cid, "comms", "comm_log.json"), {"actions": {}}).get("actions", {})
    name = company_alias(cid) or cid
    last = D(days[-1]["date"])

    # ---------------- logs (one row per dated fact)
    results = []          # achieved increments: date, use case, party, action, amount, kind, finding
    for a in acts:
        prev = 0.0
        for x in a.get("realised_log") or []:
            amt = fnum(x.get("amount")) - prev
            if amt and D(x.get("at")): results.append([D(x["at"]), a.get("use_case", ""), a.get("party", ""), TLABEL(a.get("type")), round(amt, 2), "Part received", a.get("finding_id")])
            prev = fnum(x.get("amount"))
        if a.get("status") == "Closed" and D(a.get("closed_on")):
            amt = fnum(a.get("realised")) - prev
            results.append([D(a["closed_on"]), a.get("use_case", ""), a.get("party", ""), TLABEL(a.get("type")), round(amt, 2), "Closed", a.get("finding_id")])
    results.sort(key=lambda r: (r[0], r[2]))
    KIND = {"approval": "Approved", "email": "Email sent", "whatsapp": "WhatsApp sent", "escalation": "Escalated", "reply": "Reply",
            "tally": "Payment seen in Tally", "closed": "Closed"}
    events = []
    for d in days:
        for e in (d.get("today") or {}).get("events") or []:
            k = e.get("kind")
            if k == "reply" and e.get("label") == "Decision recorded": k = "decision"
            txt = e.get("label") or ""
            if e.get("text"): txt = (txt + ": " if txt else "") + str(e["text"]).replace("[FlowIQ Automation] ", "")
            events.append([D(d["date"]), e.get("use_case", ""), e.get("party", ""), {"decision": "Decision recorded"}.get(k, KIND.get(k, k)), fnum(e.get("amount")) if k == "tally" else 0, txt[:180]])
    ucs = []
    for d in days:
        for u in ((d.get("findings") or {}).get("by_use_case") or {}): ucs.append(u)
    for a in acts: ucs.append(a.get("use_case"))
    ucs = sorted({u for u in ucs if u}, key=lambda u: int(u[2:]) if u[2:].isdigit() else 999)
    active = [u for u in ucs if any(a.get("use_case") == u for a in acts) or any(((d["findings"].get("by_use_case") or {}).get(u) or {}).get("open") for d in days)]
    parties = sorted({e[2] for e in events if e[3] == "Payment seen in Tally" and e[2]} | {r[2] for r in results if r[2]})

    wb = Workbook(); ov = wb.active; ov.title = "Overview"
    # ---------------- data sheets (built first so formulas can point at fixed ranges)
    def data_sheet(title, head, rows, widths):
        ws = wb.create_sheet(title)
        ws.append(head)
        for r in rows: ws.append(r)
        for i, w in enumerate(widths, 1): ws.column_dimensions[L(i)].width = w
        for c in ws[1]: c.font = f(10, True, "FFFFFF"); c.fill = fill(BRAND); c.alignment = Alignment(vertical="center", wrap_text=True)
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.font = f(10)
                if isinstance(c.value, dt.date): c.number_format = DMY
        ws.freeze_panes = "A2"; ws.auto_filter.ref = ws.dimensions; ws.sheet_properties.tabColor = "9CA3AF"
        return ws, len(rows) + 1
    P = [[D(d["date"]), fnum(d["position"].get("receivables")) or fnum(d["receivables"]["total"]), fnum(d["receivables"]["overdue"]), fnum(d["receivables"].get("over_60")), fnum(d["receivables"].get("over_90")),
          fnum(d["position"].get("payables")) or fnum((d.get("payables") or {}).get("total")), fnum((d.get("payables") or {}).get("overdue")), fnum(d["position"].get("dso")), fnum(d["position"].get("cash_bank")),
          fnum(d["findings"]["open"]), fnum(d["findings"]["at_stake"]), fnum(d["actions"]["realised"]), fnum(d["actions"]["closed"]), fnum(d["actions"]["waiting"]),
          fnum((d.get("followups") or {}).get("drafts_waiting")) + fnum((d.get("followups") or {}).get("awaiting_first_approval"))] for d in days]
    dP, nP = data_sheet("Data - Daily position", ["Date", "Receivables", "Overdue receivables", "Overdue > 60 days", "Overdue > 90 days", "Payables", "Payables overdue",
                       "DSO (days)", "Cash and bank", "Open issues", "Money at stake", "Achieved to date", "Actions closed", "In follow-up", "Waiting for approval"], P, [12] + [16] * 14)
    for row in dP.iter_rows(min_row=2, min_col=2, max_col=15):
        for c in row: c.number_format = NUM if c.column in (8, 10, 13, 14, 15) else RS
    UCD = []
    for d in days:
        bu = d["findings"].get("by_use_case") or {}
        UCD.append([D(d["date"])] + [x for u in ucs for x in (fnum((bu.get(u) or {}).get("open")), fnum((bu.get(u) or {}).get("at_stake")), fnum((bu.get(u) or {}).get("expected")))])
    dU, _ = data_sheet("Data - Use cases by day", ["Date"] + [f"{u} {k}" for u in ucs for k in ("open", "at stake", "expected")], UCD, [12] + [11] * (3 * len(ucs)))
    ucol = {u: 2 + 3 * i for i, u in enumerate(ucs)}          # first column (open) of each use case
    dR, nR = data_sheet("Data - Results", ["Date", "Use case", "Party", "Action", "Achieved (Rs)", "Kind", "Finding", "In period", "Rank value",
                                           "Action total in period", "Action's last result"],
                        [r + [None, None, None, None] for r in results], [12, 9, 30, 30, 15, 13, 14, 9, 12, 15, 12])
    nR = max(nR, 2)
    dE, nE = data_sheet("Data - Activity", ["Date", "Use case", "Party", "What happened", "Payment (Rs)", "Details"], events, [12, 9, 30, 22, 14, 90])
    nE = max(nE, 2)
    for row in dR.iter_rows(min_row=2, min_col=5, max_col=5):
        for c in row: c.number_format = RS
    for row in dE.iter_rows(min_row=2, min_col=5, max_col=5):
        for c in row: c.number_format = RS
    R = lambda col: f"'Data - Results'!${col}$2:${col}${nR}"
    E = lambda col: f"'Data - Activity'!${col}$2:${col}${nE}"
    PD = lambda col: f"'Data - Daily position'!${col}$2:${col}${nP}"
    UD = lambda col: f"'Data - Use cases by day'!${col}$2:${col}${nP}"
    for i in range(2, nR + 1):                                 # helper: in period (0/1) and a unique rank value for top lists
        dR[f"H{i}"] = f"=IF(AND(A{i}>Overview!$C$8,A{i}<=Overview!$E$8),1,0)"
        # one rank value per action (its first row in the period) = everything it achieved in the period, part payments included
        dR[f"J{i}"] = f"=SUMIFS($E$2:$E${nR},$G$2:$G${nR},G{i},$H$2:$H${nR},1)"; dR[f"J{i}"].number_format = RS
        dR[f"K{i}"] = f"=_xlfn.MAXIFS($A$2:$A${nR},$G$2:$G${nR},G{i},$H$2:$H${nR},1)"; dR[f"K{i}"].number_format = DMY
        dR[f"I{i}"] = f"=IF(AND(H{i}=1,J{i}>0,COUNTIFS($G$2:G{i},G{i},$H$2:H{i},1)=1),J{i}+ROW()/1000000,0)"

    # ---------------- OVERVIEW
    ws = ov; ws.sheet_view.showGridLines = False; ws.sheet_properties.tabColor = BRAND
    for col, w in zip("ABCDEFGHIJKLM", [2, 36, 20, 16, 16, 3, 30, 16, 16, 16, 3, 2, 2]): ws.column_dimensions[col].width = w
    ws["B2"] = f"{name} - Finance Impact Report"; ws["B2"].font = f(18, True, BRAND)
    ws["B3"] = f"What FlowIQ achieved, {CONF}. Books up to {last.strftime('%d %b %Y')}; prepared {D(now()).strftime('%d %b %Y') if D(now()) else ''}."
    ws["B3"].font = f(10, color=MUT)
    ws["B5"] = "Period"; ws["B5"].font = f(10, True)
    ws["C5"] = "This month"; ws["C5"].fill = fill(INPUT); ws["C5"].font = f(11, True); ws["C5"].border = Border(thin, thin, thin, thin)
    dv = DataValidation(type="list", formula1='"This month,Last week,Custom"', allow_blank=False); ws.add_data_validation(dv); dv.add("C5")
    ws["D5"] = "Custom from"; ws["D5"].font = f(9, color=MUT); ws["D5"].alignment = Alignment(horizontal="right")
    ws["E5"] = D(days[0]["date"]); ws["G5"] = last
    ws["F5"] = "to"; ws["F5"].font = f(9, color=MUT)
    for c in ("E5", "G5"): ws[c].fill = fill(INPUT); ws[c].number_format = DMY; ws[c].font = f(10, True); ws[c].border = Border(thin, thin, thin, thin)
    ws["H5"] = "Change the yellow cells: pick This month, Last week or Custom (then type the dates). Everything below updates."
    ws["H5"].font = f(9, italic=True, color=MUT); ws["H5"].alignment = Alignment(wrap_text=True, vertical="top"); ws.merge_cells("H5:J6")
    first, lastc = f"MIN({PD('A')})", f"MAX({PD('A')})"
    ws["B8"] = "Showing"; ws["B8"].font = f(10, True)
    ws["C8"] = f'=IF($C$5="Custom",MAX($E$5,{first}),IF($C$5="Last week",MAX({lastc}-7,{first}),MAX(DATE(YEAR({lastc}),MONTH({lastc}),1),{first})))'
    ws["D8"] = "to"; ws["D8"].alignment = Alignment(horizontal="center"); ws["D8"].font = f(10, color=MUT)
    ws["E8"] = f'=IF($C$5="Custom",MIN(MAX($G$5,$C$8),{lastc}),{lastc})'
    for c in ("C8", "E8"): ws[c].number_format = DMY; ws[c].font = f(11, True, BRAND)
    ws["G8"] = '="Before = position at the end of "&TEXT($C$8,"d mmm")&"; after = end of "&TEXT($E$8,"d mmm")&"."'
    ws["G8"].font = f(9, italic=True, color=MUT); ws.merge_cells("G8:J8")
    # row index of the start / end position in the daily table (dates ascending)
    ws["M8"] = f"=MATCH($C$8,{PD('A')},1)"; ws["M9"] = f"=MATCH($E$8,{PD('A')},1)"
    for c in ("M8", "M9"): ws[c].font = f(8, color="FFFFFF")
    at = lambda col, row: f"INDEX({PD(col)},$M${row})"
    S0, S1 = lambda col: at(col, 8), lambda col: at(col, 9)
    inP = f'{R("A")},">"&$C$8,{R("A")},"<="&$E$8'
    inE = f'{E("A")},">"&$C$8,{E("A")},"<="&$E$8'
    big = lambda x: f'=IF(ABS({x})>=10000000,"₹"&TEXT({x}/10000000,"0.00")&" Cr",IF(ABS({x})>=100000,"₹"&TEXT({x}/100000,"0.00")&" L","₹"&TEXT({x},"#,##0")))'

    # KPI tiles (row 11-14), two rows of five
    def tile(col, row, label, value, sub, good=None):
        ws.merge_cells(start_row=row, start_column=col, end_row=row, end_column=col + 1)
        ws.merge_cells(start_row=row + 1, start_column=col, end_row=row + 1, end_column=col + 1)
        ws.merge_cells(start_row=row + 2, start_column=col, end_row=row + 2, end_column=col + 1)
        a, b, c = ws.cell(row, col), ws.cell(row + 1, col), ws.cell(row + 2, col)
        a.value, b.value, c.value = label, value, sub
        a.font = f(9, True, MUT); b.font = f(18, True, good or INK); c.font = f(9, color=MUT)
        b.alignment = Alignment(horizontal="left", vertical="center")
        for r in range(row, row + 3):
            for cc in (col, col + 1):
                ws.cell(r, cc).fill = fill(SOFT)
            ws.cell(r, col + 1).border = Border(right=Side(style="thick", color="FFFFFF"))
            ws.cell(r, col).border = Border(left=Side(style="thick", color="FFFFFF"))
        ws.row_dimensions[row + 1].height = 28
    ws["B10"] = "At a glance"; ws["B10"].font = f(12, True, BRAND)
    ach = f"SUMIFS({R('E')},{inP})"
    tile(2, 11, "ACHIEVED - " + CONF.upper(), big(ach), f'=COUNTIFS({R("F")},"Closed",{inP})&" issues resolved"', GOOD)
    tile(4, 11, "COLLECTED AFTER FOLLOW-UP", big(f'SUMIFS({E("E")},{E("D")},"Payment seen in Tally",{inE})'), f'=COUNTIFS({E("D")},"Payment seen in Tally",{inE})&" customer payments seen in Tally"')
    tile(7, 11, "OVERDUE RECEIVABLES", big(S1("C")), f'=IF({S1("C")}<{S0("C")},"down ₹","up ₹")&IF(ABS({S1("C")}-{S0("C")})>=10000000,TEXT(ABS({S1("C")}-{S0("C")})/10000000,"0.00")&" Cr",IF(ABS({S1("C")}-{S0("C")})>=100000,TEXT(ABS({S1("C")}-{S0("C")})/100000,"0.00")&" L",TEXT(ABS({S1("C")}-{S0("C")}),"#,##0")))&" since "&TEXT($C$8,"d mmm")')
    tile(9, 11, "DAYS SALES OUTSTANDING", f'=TEXT({S1("H")},"0")&" days"', f'="was "&TEXT({S0("H")},"0")&" days on "&TEXT($C$8,"d mmm")')
    tile(2, 15, "STILL AT STAKE", big(S1("K")), f'={S1("J")}&" open issues (was "&{S0("J")}&")"', BAD)
    tile(4, 15, "FOLLOW-UP MESSAGES SENT", f'=COUNTIFS({E("D")},"Email sent",{inE})+COUNTIFS({E("D")},"WhatsApp sent",{inE})+COUNTIFS({E("D")},"Escalated",{inE})',
         f'=COUNTIFS({E("D")},"Reply",{inE})&" replies · "&COUNTIFS({E("D")},"Escalated",{inE})&" escalated"')
    tile(7, 15, "ACTIONS APPROVED", f'=COUNTIFS({E("D")},"Approved",{inE})', f'=COUNTIFS({E("D")},"Decision recorded",{inE})&" decisions recorded by your team"')
    tile(9, 15, "STATUS AT THE END", f'={S1("N")}&" in follow-up"', f'={S1("O")}&" waiting for approval · "&{S1("M")}&" closed to date"')
    for r in (12, 16): ws.row_dimensions[r].height = 30

    # Before / after table (rows 20-28)
    ws["B19"] = "Before and after"; ws["B19"].font = f(12, True, BRAND)
    hdr = ["", "Before", "After", "Change"]
    for i, h in enumerate(hdr): c = ws.cell(20, 2 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND); c.alignment = Alignment(horizontal="right" if i else "left")
    ws["C20"] = '="Before · "&TEXT($C$8,"d mmm")'; ws["D20"] = '="After · "&TEXT($E$8,"d mmm")'
    rows = [("Receivables", "B", RS), ("Overdue receivables", "C", RS), ("Overdue more than 60 days", "D", RS), ("Payables overdue", "G", RS),
            ("Cash and bank", "I", RS), ("Days sales outstanding", "H", '0" days"'), ("Open issues", "J", NUM), ("Money at stake in open issues", "K", RS)]
    for i, (lab, col, fmt) in enumerate(rows):
        r = 21 + i; ws.cell(r, 2, lab).font = f(10)
        ws.cell(r, 3, "=" + S0(col)); ws.cell(r, 4, "=" + S1(col)); ws.cell(r, 5, f"=D{r}-C{r}")
        for cc in (3, 4): ws.cell(r, cc).number_format = fmt; ws.cell(r, cc).font = f(10)
        ws.cell(r, 5).number_format = RSD if fmt == RS else ('+0" days";-0" days";"no change"' if "days" in fmt else '+0;-0;"no change"'); ws.cell(r, 5).font = f(10, True)
        for cc in range(2, 6): ws.cell(r, cc).border = Border(bottom=thin)
    # Chart data: overdue by age (start vs end)
    ws["G19"] = "Overdue customer bills by age"; ws["G19"].font = f(12, True, BRAND)
    # overdue by age as in-cell bars: before (red) and after (green) for each age band
    for i, h in enumerate(["Age", "Before / after", "", "Amount"]):
        c = ws.cell(20, 7 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND)
    bands = [("1-60 days", f"{S0('C')}-{S0('D')}", f"{S1('C')}-{S1('D')}"), ("61-90 days", f"{S0('D')}-{S0('E')}", f"{S1('D')}-{S1('E')}"), ("Over 90 days", S0("E"), S1("E"))]
    mxa = "MAX(" + ",".join(f"$J${21 + k}" for k in range(6)) + ")"
    for k, (lab, b0, b1) in enumerate(bands):
        for j, (when, expr, colr) in enumerate((("before", b0, BAD), ("after", b1, GOOD))):
            r = 21 + 2 * k + j
            ws.cell(r, 7, lab if j == 0 else "").font = f(10)
            ws.cell(r, 10, f"={expr}").number_format = RS; ws.cell(r, 10).font = f(9, color=colr)
            ws.cell(r, 8, f'=IF({mxa}>0,REPT("█",ROUND(J{r}/{mxa}*28,0)),"")&"  {when}"').font = Font(name=FONT, size=9, color=colr)
            ws.merge_cells(start_row=r, start_column=8, end_row=r, end_column=9)
            if j == 1:
                for cc in range(7, 11): ws.cell(r, cc).border = Border(bottom=Side(style="hair", color=LINE))

    # Use cases (rows 31+): achieved, resolved, open and at stake before -> after
    r0 = 31
    ws.cell(r0, 2, "By use case").font = f(12, True, BRAND)
    H = ["Use case", "Achieved", "Resolved", "Open: before → after", "", "Money at stake before", "After", "Change"]
    for i, h in enumerate(H):
        c = ws.cell(r0 + 1, 2 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND); c.alignment = Alignment(horizontal="left" if i == 0 else "right", wrap_text=True)
    ws.row_dimensions[r0 + 1].height = 26
    for i, u in enumerate(ucs):
        r = r0 + 2 + i; oc = L(ucol[u]); sc = L(ucol[u] + 1)
        ws.cell(r, 2, f"{AREA.get(u, u)}").font = f(10)
        ws.cell(r, 3, f'=SUMIFS({R("E")},{R("B")},"{u}",{inP})').number_format = RS
        ws.cell(r, 4, f'=COUNTIFS({R("B")},"{u}",{R("F")},"Closed",{inP})').number_format = NUM
        ws.cell(r, 5, f'=INDEX({UD(oc)},$M$8)&" → "&INDEX({UD(oc)},$M$9)'); ws.cell(r, 5).alignment = Alignment(horizontal="right")
        ws.cell(r, 7, f"=INDEX({UD(sc)},$M$8)").number_format = RS
        ws.cell(r, 8, f"=INDEX({UD(sc)},$M$9)").number_format = RS
        ws.cell(r, 9, f"=H{r}-G{r}").number_format = RSD
        ws.cell(r, 13, f"=C{r}+ROW()/1000000").font = f(8, color="FFFFFF")       # rank helper
        for cc in range(2, 10): ws.cell(r, cc).border = Border(bottom=thin); ws.cell(r, cc).font = f(10, ws.cell(r, cc).font.b)
    rl = r0 + 1 + len(ucs)
    tr = rl + 1
    ws.cell(tr, 2, "Total").font = f(10, True)
    for cc, fm in ((3, RS), (4, NUM), (7, RS), (8, RS), (9, RSD)):
        ws.cell(tr, cc, f"=SUM({L(cc)}{r0 + 2}:{L(cc)}{rl})").number_format = fm; ws.cell(tr, cc).font = f(10, True); ws.cell(tr, cc).border = Border(top=thin)
    # achieved by use case as in-cell bars (shows in every viewer, follows the period)
    top_at = tr + 2
    ws.cell(top_at, 2, "Achieved by use case").font = f(12, True, BRAND)
    for i, u in enumerate(ucs):
        r = top_at + 1 + i; src = r0 + 2 + i
        ws.cell(r, 2, f"=B{src}").font = f(10)
        ws.cell(r, 3, f"=C{src}").number_format = RS; ws.cell(r, 3).font = f(10, True, GOOD)
        ws.cell(r, 4, f'=IF(MAX($C${r0 + 2}:$C${rl})>0,REPT("█",ROUND(C{src}/MAX($C${r0 + 2}:$C${rl})*40,0)),"")')
        ws.cell(r, 4).font = Font(name=FONT, size=9, color=GOOD); ws.merge_cells(start_row=r, start_column=4, end_row=r, end_column=9)
        for cc in range(2, 10): ws.cell(r, cc).border = Border(bottom=Side(style="hair", color=LINE))
    rows_chart = len(ucs) + 1

    # Top lists: highest impact actions, highest recoveries, top use cases
    t0 = top_at + rows_chart + 1
    ws.cell(t0, 2, "Highest impact actions").font = f(12, True, BRAND)
    ws.cell(t0, 7, "Highest recoveries from customers").font = f(12, True, BRAND)
    for i, h in enumerate(["Party", "Use case · action", "Date", "Achieved"]):
        c = ws.cell(t0 + 1, 2 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND)
    for i, h in enumerate(["Party", "Payments", "Last on", "Collected"]):
        c = ws.cell(t0 + 1, 7 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND)
    # helper: party totals in the period (hidden columns O:R on this sheet)
    ws.cell(1, 15, "party"); ws.cell(1, 16, "collected"); ws.cell(1, 17, "rank"); ws.cell(1, 18, "count")
    for i, p in enumerate(parties):
        r = 2 + i
        ws.cell(r, 15, p)
        ws.cell(r, 16, f'=SUMIFS({E("E")},{E("C")},O{r},{E("D")},"Payment seen in Tally",{inE})')
        ws.cell(r, 17, f"=IF(P{r}>0,P{r}+ROW()/1000000,0)")
        ws.cell(r, 18, f'=COUNTIFS({E("C")},O{r},{E("D")},"Payment seen in Tally",{inE})')
    np_ = max(2, 1 + len(parties))
    for col in "OPQR": ws.column_dimensions[col].hidden = True
    ws.column_dimensions["M"].hidden = True
    for k in range(1, 6):
        r = t0 + 1 + k
        v = f"LARGE('Data - Results'!$I$2:$I${nR},{k})"
        row = f"MATCH({v},'Data - Results'!$I$2:$I${nR},0)"
        ws.cell(r, 2, f'=IFERROR(IF({v}>0,INDEX({R("C")},{row}),""),"")')
        ws.cell(r, 3, f'=IFERROR(IF({v}>0,INDEX({R("B")},{row})&" · "&INDEX({R("D")},{row}),""),"")')
        ws.cell(r, 4, f'=IFERROR(IF({v}>0,INDEX({R("K")},{row}),""),"")').number_format = "d mmm"
        ws.cell(r, 5, f'=IFERROR(IF({v}>0,INDEX({R("J")},{row}),""),"")').number_format = RS
        pv = f"LARGE($Q$2:$Q${np_},{k})"
        prow = f"MATCH({pv},$Q$2:$Q${np_},0)"
        ws.cell(r, 7, f'=IFERROR(IF({pv}>0,INDEX($O$2:$O${np_},{prow}),""),"")')
        ws.cell(r, 8, f'=IFERROR(IF({pv}>0,INDEX($R$2:$R${np_},{prow}),""),"")').number_format = NUM
        ws.cell(r, 9, f'=IFERROR(IF({pv}>0,MAXIFS({E("A")},{E("C")},INDEX($O$2:$O${np_},{prow}),{E("D")},"Payment seen in Tally",{E("A")},"<="&$E$8),""),"")'.replace("MAXIFS(", "_xlfn.MAXIFS(")).number_format = "d mmm"
        ws.cell(r, 10, f'=IFERROR(IF({pv}>0,INDEX($P$2:$P${np_},{prow}),""),"")').number_format = RS
        for cc in (2, 3, 4, 5, 7, 8, 9, 10): ws.cell(r, cc).font = f(10); ws.cell(r, cc).border = Border(bottom=thin)
        ws.cell(r, 5).font = f(10, True, GOOD); ws.cell(r, 10).font = f(10, True)
    u0 = t0 + 8
    ws.cell(u0, 2, "Top use cases by achievement").font = f(12, True, BRAND)
    for i, h in enumerate(["Use case", "Achieved", "Resolved", "Open now"]):
        c = ws.cell(u0 + 1, 2 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND)
    for k in range(1, 4):
        r = u0 + 1 + k
        v = f"LARGE($M${r0 + 2}:$M${rl},{k})"; row = f"MATCH({v},$M${r0 + 2}:$M${rl},0)"
        ws.cell(r, 2, f'=IFERROR(IF({v}>=0.01,INDEX($B${r0 + 2}:$B${rl},{row}),""),"")')
        ws.cell(r, 3, f'=IFERROR(IF({v}>=0.01,INDEX($C${r0 + 2}:$C${rl},{row}),""),"")').number_format = RS
        ws.cell(r, 4, f'=IFERROR(IF({v}>=0.01,INDEX($D${r0 + 2}:$D${rl},{row}),""),"")').number_format = NUM
        ws.cell(r, 5, f'=IFERROR(IF({v}>=0.01,INDEX($E${r0 + 2}:$E${rl},{row}),""),"")'); ws.cell(r, 5).alignment = Alignment(horizontal="right")
        for cc in range(2, 6): ws.cell(r, cc).font = f(10); ws.cell(r, cc).border = Border(bottom=thin)
    n0 = u0 + 6
    ws.cell(n0, 2, "How to read this report").font = f(10, True)
    notes = ["Achieved = money confirmed in Tally after FlowIQ acted (payments, credit notes, duplicates stopped), counted on the date Tally showed it; part payments count as they arrive.",
             "Money at stake adds up the open issues; one customer can be in more than one issue (for example overdue and over the credit limit).",
             "Collected after follow-up = customer payments seen in Tally after a reminder. Areas that guard against risk show money less at risk, not money achieved.",
             "Each use case has its own sheet with its actions, follow-ups and results for the same period. The 'Data' sheets hold the daily history these figures come from."]
    from common import dataset_note as _dn
    if _dn(cid): notes.append(_dn(cid))
    try:
        from common import rules as _rules
        if any(((_rules(cid).get("use_cases") or {}).get(u) or {}).get("enabled") for u in ("UC47", "UC48", "UC49", "UC50", "UC51", "UC52", "UC54")):
            notes.insert(1, "Amazon credits (refunds, reimbursements, ad credits) are counted as achieved when the next Amazon download shows them; they reach Tally with the settlement entries.")
    except Exception:
        pass
    for i, t in enumerate(notes):
        c = ws.cell(n0 + 1 + i, 2, t); c.font = f(9, color=MUT, italic=(t == _dn(cid) and bool(t))); ws.merge_cells(start_row=n0 + 1 + i, start_column=2, end_row=n0 + 1 + i, end_column=10)
    ws.freeze_panes = "A9"
    ws.print_area = f"B2:J{n0 + 4}"; ws.page_setup.orientation = "portrait"; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    # ---------------- one sheet per use case
    order = [wb.index(ov)]
    for u in active:
        full = "".join(ch for ch in f"{u} {AREA.get(u, '')}" if ch not in '/\\?*[]:')
        title = full if len(full) <= 31 else full[:31].rsplit(" ", 1)[0].rstrip(" -,(")
        s = wb.create_sheet(title, index=len(order)); order.append(1)
        s.sheet_view.showGridLines = False; s.sheet_properties.tabColor = "7FBDB6"
        for col, w in zip("ABCDEFGHIJKL", [2, 28, 24, 13, 15, 16, 16, 30, 12, 15, 34, 2]): s.column_dimensions[col].width = w
        s["B2"] = f"{AREA.get(u, u)}"; s["B2"].font = f(16, True, BRAND)
        s["B3"] = '="Period: "&TEXT(Overview!$C$8,"d mmm yyyy")&" to "&TEXT(Overview!$E$8,"d mmm yyyy")&"  (change it on the Overview sheet)"'; s["B3"].font = f(10, color=MUT)
        s["L1"] = "=Overview!$M$8"; s["L2"] = "=Overview!$M$9"
        for c in ("L1", "L2"): s[c].font = f(8, color="FFFFFF")
        s.column_dimensions["L"].hidden = True
        oc, sc, ec = L(ucol[u]), L(ucol[u] + 1), L(ucol[u] + 2)
        uP = f'{R("B")},"{u}",{R("A")},">"&Overview!$C$8,{R("A")},"<="&Overview!$E$8'
        uE = f'{E("B")},"{u}",{E("A")},">"&Overview!$C$8,{E("A")},"<="&Overview!$E$8'
        uacts = [a for a in acts if a.get("use_case") == u]
        nocash = uacts and all(a.get("type") in NOCASH for a in uacts)
        heads = [("OPEN ISSUES", f'=INDEX({UD(oc)},$L$1)&" → "&INDEX({UD(oc)},$L$2)', '="at "&TEXT(Overview!$C$8,"d mmm")&" → "&TEXT(Overview!$E$8,"d mmm")'),
                 ("MONEY AT STAKE", big(f"INDEX({UD(sc)},$L$2)"), f'="was "&IF(INDEX({UD(sc)},$L$1)>=100000,"₹"&TEXT(INDEX({UD(sc)},$L$1)/100000,"0.00")&" L","₹"&TEXT(INDEX({UD(sc)},$L$1),"#,##0"))'),
                 ("LESS AT RISK" if nocash else "ACHIEVED", big(f"MAX(0,INDEX({UD(sc)},$L$1)-INDEX({UD(sc)},$L$2))") if nocash else big(f"SUMIFS({R('E')},{uP})"),
                  "no money target - risk control" if nocash else f'=COUNTIFS({R("F")},"Closed",{uP})&" resolved in the period"'),
                 ("FOLLOW-UP", f'=COUNTIFS({E("D")},"Email sent",{uE})+COUNTIFS({E("D")},"WhatsApp sent",{uE})&" messages"', f'=COUNTIFS({E("D")},"Reply",{uE})&" replies · "&COUNTIFS({E("D")},"Escalated",{uE})&" escalated"')]
        for i, (lab, val, sub) in enumerate(heads):
            col = 2 + i * 2 if i < 2 else 2 + i * 2
            col = [2, 4, 6, 8][i]
            s.merge_cells(start_row=5, start_column=col, end_row=5, end_column=col + 1); s.merge_cells(start_row=6, start_column=col, end_row=6, end_column=col + 1); s.merge_cells(start_row=7, start_column=col, end_row=7, end_column=col + 1)
            s.cell(5, col, lab).font = f(9, True, MUT); s.cell(6, col, val).font = f(16, True, GOOD if lab == "ACHIEVED" else INK); s.cell(7, col, sub).font = f(9, color=MUT)
            s.cell(6, col).alignment = Alignment(horizontal="left", vertical="center")
            for r in (5, 6, 7):
                for cc in (col, col + 1): s.cell(r, cc).fill = fill(SOFT)
                s.cell(r, col + 1).border = Border(right=Side(style="thick", color="FFFFFF"))
        s.row_dimensions[6].height = 26
        # top results for this use case in the period
        s["B9"] = "Highest impact actions in this period"; s["B9"].font = f(12, True, BRAND)
        for i, h in enumerate(["Party", "Action", "Date", "Achieved"]):
            c = s.cell(10, 2 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND)
        for k in range(1, 6):
            r = 10 + k
            v = f"_xlfn.AGGREGATE(14,6,'Data - Results'!$I$2:$I${nR}/({R('B')}=\"{u}\"),{k})"
            row = f"MATCH({v},'Data - Results'!$I$2:$I${nR},0)"
            s.cell(r, 2, f'=IFERROR(IF({v}>0,INDEX({R("C")},{row}),""),"")')
            s.cell(r, 3, f'=IFERROR(IF({v}>0,INDEX({R("D")},{row}),""),"")')
            s.cell(r, 4, f'=IFERROR(IF({v}>0,INDEX({R("K")},{row}),""),"")').number_format = "d mmm"
            s.cell(r, 5, f'=IFERROR(IF({v}>0,INDEX({R("J")},{row}),""),"")').number_format = RS
            for cc in range(2, 6): s.cell(r, cc).font = f(10); s.cell(r, cc).border = Border(bottom=thin)
        s.cell(16, 2, '=IF(B11="","Nothing achieved in this period for this use case.","")').font = f(9, italic=True, color=MUT)
        # how FlowIQ follows up (from the Rulesheet)
        s["G9"] = "How FlowIQ follows up (Rulesheet)"; s["G9"].font = f(12, True, BRAND)
        txt = flow_text(cid, uacts)
        for i, t in enumerate(txt[:7]):
            c = s.cell(10 + i, 7, t); c.font = f(9, color=INK if i == 0 else MUT); c.alignment = Alignment(wrap_text=True, vertical="top")
            s.merge_cells(start_row=10 + i, start_column=7, end_row=10 + i, end_column=11); s.row_dimensions[10 + i].height = 24
        # every action
        a0 = 19
        s.cell(a0 - 1, 2, f"Actions ({len(uacts)}) - filter any column").font = f(12, True, BRAND)
        AH = ["Party", "Action", "First sent", "At stake when sent", "Status now", "Achieved to date", "How it was resolved / where it stands", "Reminders", "Last reply", "Next step"]
        for i, h in enumerate(AH):
            c = s.cell(a0, 2 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND); c.alignment = Alignment(wrap_text=True, vertical="center")
        s.row_dimensions[a0].height = 28
        uacts.sort(key=lambda a: (a.get("status") == "Closed", -fnum(a.get("realised") or a.get("realised_so_far")), -fnum(a.get("amount"))))
        for i, a in enumerate(uacts):
            r = a0 + 1 + i; c_ = comm.get(a.get("finding_id")) or {}
            closed = a.get("status") == "Closed"; got = fnum(a.get("realised") if closed else a.get("realised_so_far"))
            where = (a.get("closed_reason") or "") if closed else (c_.get("state_label") or a.get("status") or "")
            if closed and not got: where = ZNOTE(a) + (" - " + a.get("closed_reason") if a.get("closed_reason") else "")
            vals = [a.get("party", ""), TLABEL(a.get("type")), D(a.get("executed_at")), fnum(a.get("amount")), "Closed" if closed else "In follow-up",
                    got, where[:160], (f"{int(fnum(c_.get('reminders_sent')))} of {int(fnum(c_.get('max_reminders')))}" if c_.get("max_reminders") else "-"),
                    ((c_.get("last_reply") or {}).get("label") or "-"), ("-" if closed else (c_.get("next_action") or ""))[:120]]
            for j, v in enumerate(vals):
                cell = s.cell(r, 2 + j, v); cell.font = f(9); cell.alignment = Alignment(vertical="top", wrap_text=j in (6, 9)); cell.border = Border(bottom=thin)
            s.cell(r, 4).number_format = "d mmm"; s.cell(r, 5).number_format = RS; s.cell(r, 7).number_format = RS
            s.cell(r, 6).font = f(9, True, GOOD if closed else BRAND)
        end = a0 + max(1, len(uacts))
        s.auto_filter.ref = f"B{a0}:K{end}"
        # follow-up activity for this use case
        h0 = end + 3
        uev = [e for e in events if e[1] == u and e[3] != "Approved"]
        s.cell(h0 - 1, 2, f"Follow-up activity ({len(uev)}) - every message, reply and payment").font = f(12, True, BRAND)
        for i, h in enumerate(["Date", "Party", "What happened", "Payment", "Details"]):
            c = s.cell(h0, 2 + i, h); c.font = f(9, True, "FFFFFF"); c.fill = fill(BRAND)
        for i, e in enumerate(uev):
            r = h0 + 1 + i
            for j, v in enumerate([e[0], e[2], e[3], e[4] or None, e[5]]):
                cell = s.cell(r, 2 + j, v); cell.font = f(9); cell.border = Border(bottom=thin)
            s.cell(r, 2).number_format = "d mmm"; s.cell(r, 5).number_format = RS
            s.merge_cells(start_row=r, start_column=6, end_row=r, end_column=11)
        if _dn(cid): s.cell(h0 + len(uev) + 2, 2, _dn(cid)).font = f(8, italic=True, color=MUT)
        s.freeze_panes = "A4"
    # move data sheets to the end
    data = [w for w in wb.worksheets if w.title.startswith("Data - ")]
    for w in data: wb.move_sheet(w, offset=len(wb.worksheets) - wb.index(w) - 1)
    wb.active = 0
    wb.calculation.fullCalcOnLoad = True
    path = path or cdir(cid, "reports", "download", "impact_report.xlsx")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    wb.save(path)
    return path, f"{D(days[0]['date']).strftime('%d %b %Y')} to {last.strftime('%d %b %Y')} (period chosen in the workbook)"


def flow_text(cid, uacts):
    """The Rulesheet follow-up steps for the action types of one use case, as short lines (no messages, no parties)."""
    try:
        from common import load_yaml
        FU = (load_yaml("rules.yaml") or {}).get("followup") or {}
    except Exception:
        FU = {}
    G = FU.get("groups") or {}
    types = {a.get("type") for a in uacts if a.get("type")}
    if not types: return ["No actions in this use case yet."]
    role = lambda r: str(r or "").replace("_", " ")
    out = []
    for gk, g in G.items():
        if not types & set(g.get("applies_to") or []): continue
        gaps = [g.get("first_reminder_after_days")] + list(g.get("next_gaps_days") or [])
        gaps = [x for x in gaps if x not in (None, "")]
        if not gaps:
            out.append(f"{g.get('name', gk)}: sent for information; no reminders."); continue
        tones = g.get("tone_by_reminder") or []
        steps = "; ".join(f"reminder {i + 1} after {x} days ({tones[i] if i < len(tones) else 'reminder'})" for i, x in enumerate(gaps))
        out.append(f"{g.get('name', gk)}: first message approved by you; {steps}; escalation to the {role(g.get('escalate_to'))} {g.get('escalate_after_days')} days after the last reminder.")
        if gk in ("customer_payment", "supplier_request"):
            out.append(f"Reply or payment stops the reminders: part payment - reminders continue for the balance; promise - wait until that date + {FU.get('promise_grace_days', 1)} day; "
                       f"'already paid' - wait {FU.get('paid_reply_wait_days', 3)} days for Tally; dispute - comes to you.")
    return out or ["Follows the general rules in Settings → Follow-up rules."]


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
    if out in args: args.remove(out)
    print(build(args[0], out))
