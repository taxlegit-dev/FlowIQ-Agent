"""cfo_mis.py - the CFO MIS pack (Excel; the PDF is a print of it).

Designed from the CFO's reading order:
  CFO Summary       one page: headline tiles, control scorecard with the decision needed per area, cash opportunity,
                    the five biggest open items, and (daily / weekly) what moved since the last report
  Receivables       UC1   ageing, top overdue customers, collections plan, DSO trend (monthly)
  Credit Risk       UC2 + UC3   customers over limit, large balances with no limit, new billing to 60+ day overdue accounts
  Payment Controls  UC4   suspected duplicates by pattern, recovery, the cases
  Payables          UC5   DPO bridge, early payments, vendors paid early, DPO trend (monthly)
  Financials        P&L (last three months + year to date), balance sheet, cash flow (indirect), ratios - weekly / monthly
  Other Controls    plug-in use cases UC6 onwards, one section each
  Basis             Tally figures (blue), targets and thresholds you can change (yellow), every calculation, definitions

Dynamic by design - nothing is hard-wired to a company:
  * a page, table, tile or scorecard row appears only when THIS company's Tally data supports it; an area that is not
    applicable (company rules) or has no data is left out and listed under "Not included" with the reason;
  * labels (use-case names, owners, targets, thresholds, severity bands) come from the company's rules;
Daily = CFO Summary + Basis (a one-page flash). Weekly = + detail pages. Monthly = + trend charts.
Usage: python scripts/cfo_mis.py <company_id> [daily|weekly|monthly] [out.xlsx]
"""
import os, re, sys, json
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, read_csv, read_json, fnum, inr, TODAY, company_alias, rules
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.formatting.rule import FormulaRule
from openpyxl.worksheet.properties import PageSetupProperties

# =================================================================================== style
NAVY, INK, GREY, MUTE = "14213D", "1F2328", "5B6577", "8A93A3"
BLUE, GREEN = "0000FF", "008000"
RED_T, AMB_T, GRN_T = "B42318", "B25E00", "1E7B3C"
def F(size=10, bold=False, color=INK, italic=False, u=None): return Font(name="Arial", size=size, bold=bold, color=color, italic=italic, underline=u)
FILL = lambda c: PatternFill("solid", fgColor=c)
FILL_HDR, FILL_TILE, FILL_IN, FILL_TOT = FILL(NAVY), FILL("F3F5F9"), FILL("FFFF99"), FILL("F3F5F9")
HAIR = Side(style="thin", color="D9DEE7"); NAVYL = Side(style="medium", color=NAVY); WHITE = Side(style="thick", color="FFFFFF")
SEV = {"critical": ("Critical", RED_T, "FDE8E7"), "high": ("High", "C4320A", "FFF0E5"), "medium": ("Medium", "8A6A00", "FFF6D6"),
       "low": ("Low", "2F6FDE", "E8F0FD"), "clear": ("Clear", GRN_T, "E7F5EC")}
SEV_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}
FMT_INR = '[>=10000000]##\\,##\\,##\\,##0;[>=100000]##\\,##\\,##0;##,##0'
FMT_D, FMT_P, FMT_N = '#,##0;(#,##0);"-"', '0%', '#,##0;(#,##0);"-"'
ROLE = {"accounts_receivable": "AR / collections head", "credit_controller": "Credit controller", "finance_head": "Finance head / CFO",
        "accounts_payable": "AP head", "internal_audit": "Internal audit", "procurement": "Procurement", "sales_head": "Sales head",
        "finance_manager": "Finance manager", "tax_team": "Tax team"}
SHEET = {"UC1": "Receivables", "UC2": "Credit Risk", "UC3": "Credit Risk", "UC4": "Payment Controls", "UC5": "Payables"}   # plug-in use cases: "Other Controls"
CORE = ("UC1", "UC2", "UC3", "UC4", "UC5")   # the use cases with their own MIS pages


def registered_plugins():
    """Plug-in use cases registered in scripts/usecases/ (the same list the engine runs), in ID order."""
    try:
        import usecases
        return sorted(usecases.discover(), key=lambda u: int(u[2:]) if u[2:].isdigit() else 999)
    except Exception:
        return []


# =================================================================================== data
def _lp_sets(D):
    lp = D["lp"]; return ({n for n, g in lp.items() if g == "Sundry Debtors"}, {n for n, g in lp.items() if g == "Sundry Creditors"})

def _annual(L, mask, asof, sign):
    """Trailing-12-month value of lines in `mask` up to as-of (annualised when the books hold less than 12 months, min 90 days)."""
    x = L[mask & (L["d"] <= asof) & (L["d"] > asof - pd.Timedelta(days=365))]
    first = L["d"].min()
    days = max(90, min(365, (asof - max(first, asof - pd.Timedelta(days=365))).days or 1))
    return float(sign * x["a"].sum()) * 365.0 / days, days

def _findings(cid):
    """Open findings with their Action Hub status."""
    F_ = __import__("finding_review").kept(cid, read_csv(cdir(cid, "findings", "findings_latest.csv")))   # only findings Claude reviewed and kept
    acts = {a.get("finding_id"): a for a in read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])}
    prep = read_json(cdir(cid, "actions", "prepared_actions.json"), {}).get("prepared", {})
    if F_.empty: return F_, 0
    if "is_demo" in F_: F_ = F_[F_["is_demo"].astype(str) != "True"]
    F_ = F_[~F_["status"].astype(str).isin(["Closed", "Resolved", "Not a problem"])].copy()
    F_all = F_.copy()
    if "counted_in_outcomes" in F_: F_ = F_[F_["counted_in_outcomes"].astype(str) != "False"].copy()   # counted once, in its main area (as on the dashboard)
    F_ = F_[F_["finding_id"].isin(set(prep)) | F_["finding_id"].isin(set(acts))].copy()   # an alert folded into another area's action is counted there
    raw = {i: (acts.get(i) or {}).get("status") for i in F_["finding_id"]}
    F_ = F_[F_["finding_id"].map(lambda i: raw[i] != "Closed")].copy()
    F_["act"] = F_["finding_id"].map(lambda i: {None: "Not started", "Ready": "Ready for approval", "Failed": "Failed - retry",
                                                 "Waiting for Tally confirmation": "Sent - waiting for the result"}.get(raw[i], raw[i]))
    F_["amt"] = F_["amount_at_stake"].map(fnum); F_["rank"] = F_["severity"].map(SEV_RANK).fillna(0)
    st_all = {i: (acts.get(i) or {}).get("status") for i in F_all["finding_id"]}
    pending = sum(1 for i in F_all["finding_id"] if i in prep and st_all[i] in (None, "Ready", "Failed"))   # as in the Action Hub's "Needs your approval"
    return F_, pending

def compute(cid, period):
    from run_usecases import load
    D = load(cid); R = rules(cid); U = R["use_cases"]; na = set((R.get("applicability") or {}).keys())
    asof = pd.Timestamp(D["asof"]); L = D["L_live"].copy()
    deb, cred = _lp_sets(D)
    tb = D["trial_balance"]; close = tb.set_index("ledger")["closing"].map(fnum) if not tb.empty else pd.Series(dtype=float)
    led = D["ledgers"].set_index("NAME")
    M = {"cid": cid, "company": company_alias(cid), "period": period, "asof": asof, "R": R, "na": na,
         "names": {**{k: U[k].get("name", k) for k in U}, **__import__("generate_mis").uc_names(cid)[0]},   # the same area names as the dashboard
         "owners": {k: ROLE.get(U[k].get("owner_role"), str(U[k].get("owner_role", "")).replace("_", " ").capitalize()) for k in U}}
    gl = R.get("global", {})
    _num = lambda v: float(v) if str(v if v is not None else "").strip().replace(".", "", 1).isdigit() else None
    cust_days = _num(gl.get("fallback_credit_days_customers"))   # the user's own rules-sheet value only (blank = not set)
    # Targets come only from the company's own rules. Missing = "not set": no built-in 60-day default, no cost of funds.
    M["targets"] = {"dso": _num((R.get("cfo_mis") or {}).get("target_dso")) or cust_days,
                    "block": float(U["UC2"]["thresholds"].get("critical_pct", 120)) / 100.0, "credit_days": cust_days,
                    "supplier_days": _num(gl.get("fallback_credit_days_suppliers"))}
    M["bands"] = (R.get("severity_model") or {}).get("bands", {})
    Fo, M["pending"] = _findings(cid); M["F"] = Fo

    def act_for(uc, party):
        if Fo.empty: return "No open finding"
        x = Fo[(Fo["use_case"] == uc) & (Fo["party"] == party)]
        return x.sort_values("rank", ascending=False)["act"].iloc[0] if len(x) else "No open finding"

    # ---------- receivables (UC1)
    rec_bal = {n: -fnum(close.get(n, 0)) for n in deb}
    rec_total = sum(v for v in rec_bal.values() if v > 0)
    billed_mask = L["ledger"].isin(deb) & (L["a"] < 0) & ~L["BASETYPE"].isin(["Receipt", "Contra"])
    billed, bdays = _annual(L, billed_mask, asof, -1)
    M["rec"] = None
    if "UC1" not in na and rec_total > 0 and billed > 0:
        import positions; br = positions.bills_frame(cid)        # open bills after On Account credit - the same as UC1 and the Overview
        br["o"] = br["outstanding"].map(fnum) if not br.empty else 0; br["d"] = pd.to_numeric(br["overdue_days"], errors="coerce") if not br.empty else 0
        pos = br[br["o"] > 0] if not br.empty else br
        b = {"Not yet due": pos[pos["d"] <= 0]["o"].sum(), "No due date in Tally": pos[pos["d"].isna()]["o"].sum() if not pos.empty else 0, "1-30 days overdue": pos[(pos["d"] > 0) & (pos["d"] <= 30)]["o"].sum(),
             "31-60 days overdue": pos[(pos["d"] > 30) & (pos["d"] <= 60)]["o"].sum(), "61-90 days overdue": pos[(pos["d"] > 60) & (pos["d"] <= 90)]["o"].sum(),
             "90+ days overdue": pos[pos["d"] > 90]["o"].sum()}
        pooled = [p for p in (U["UC1"]["thresholds"].get("pooled_ledgers") or []) if rec_bal.get(p, 0) > 0]
        pooled_amt = sum(rec_bal[p] for p in pooled)
        unalloc = rec_total - sum(b.values()) - pooled_amt
        rows = [(k, v) for k, v in b.items() if v > 0.5]
        if pooled_amt > 0.5: rows.append(("Not bill-wise in Tally (pooled dues)", pooled_amt))
        if abs(unalloc) > 0.5: rows.append(("Receipts / advances not matched to bills" if unalloc < 0 else "Balances not matched to bills", unalloc))
        pct = list(U["UC1"]["thresholds"].get("recovery_pct_by_bucket") or [100, 100, 100, 100, 100])   # no assumed recovery: the full overdue unless the owner sets a %
        r90 = pos[pos["d"] > 90]; r90v = r90["o"].sum()
        rec90 = ((r90[r90["d"] <= 180]["o"].sum() * pct[3] + r90[r90["d"] > 180]["o"].sum() * pct[4]) / r90v / 100.0) if r90v else 0
        levers = []
        if b["90+ days overdue"] > 0.5: levers.append(("Collect 90+ days overdue", b["90+ days overdue"], round(rec90, 3)))
        if b["61-90 days overdue"] > 0.5: levers.append(("Collect 61-90 days overdue", b["61-90 days overdue"], pct[2] / 100.0))
        if b["31-60 days overdue"] > 0.5: levers.append(("Collect 31-60 days overdue", b["31-60 days overdue"], pct[1] / 100.0))
        reps = read_csv(cdir(cid, "evidence", "replies.csv"))
        if not reps.empty and "type" in reps and "source" in reps:
            disp = reps[(reps["type"] == "dispute")]
            if len(disp): levers.append(("Resolve disputed invoices", float(disp.get("promised_amount", pd.Series(dtype=float)).map(fnum).sum()), 1.0))
        top = []
        if not pos.empty:
            g = pos.assign(o60=pos["o"].where(pos["d"] > 60, 0)).groupby("party").agg(o=("o", "sum"), o60=("o60", "sum"), dmax=("d", "max"))
            g = g[g["dmax"] > 0].sort_values(["o60", "o"], ascending=False)
            top = [(p, float(r.o), float(r.o60), int(r.dmax), act_for("UC1", p)) for p, r in g.iterrows()]
        trend = []
        mv = L[L["ledger"].isin(deb)]
        months = pd.date_range(end=asof.to_period("M").to_timestamp("M"), periods=12, freq="ME")
        for me in [m for m in months if m < asof] + [asof]:
            if me < L["d"].min() + pd.Timedelta(days=89): continue
            bal = rec_total + float(mv[(mv["d"] > me) & (mv["d"] <= asof)]["a"].sum())
            bl, _ = _annual(L, billed_mask, me, -1)
            if bl > 0: trend.append((me.strftime("%b-%y"), round(bal / bl * 365, 1)))
        M["rec"] = {"rows": rows, "nb": sum(1 for k, _ in rows if k.endswith("overdue") or k == "Not yet due"), "total": rec_total,
                    "billwise": sum(b.values()), "o60": b["61-90 days overdue"] + b["90+ days overdue"], "billed": billed, "bdays": bdays,
                    "levers": levers, "top": top, "trend": trend, "pooled": pooled}

    # ---------- credit limits (UC2)
    M["credit"] = None
    if "UC2" not in na and rec_total > 0:
        T2 = U["UC2"]["thresholds"]; lims = {n: abs(fnum(led["CREDITLIMIT"].get(n))) if n in led.index and "CREDITLIMIT" in led else 0 for n in deb}
        breach = sorted([(n, lims[n], rec_bal[n]) for n in deb if lims[n] > 0 and rec_bal.get(n, 0) >= lims[n] * T2.get("warn_pct", 80) / 100.0],
                        key=lambda x: -(x[2] - x[1]))
        nolim = sorted([(n, rec_bal[n]) for n in deb if lims[n] == 0 and rec_bal.get(n, 0) > T2.get("flag_no_limit_above", 500000)], key=lambda x: -x[1])
        if breach or nolim:
            M["credit"] = {"breach": breach, "nolim": nolim, "with_limit": sum(1 for n in deb if lims[n] > 0), "flag": T2.get("flag_no_limit_above", 500000),
                           "warn": T2.get("warn_pct", 80)}

    # ---------- overdue + new dispatch (UC3)
    M["dispatch"] = None
    if "UC3" not in na and M["rec"]:
        import positions; T3 = U["UC3"]["thresholds"]; br = positions.bills_frame(cid)
        if not br.empty:
            br["o"] = br["outstanding"].map(fnum); br["d"] = br["overdue_days"].map(fnum)
            od = br[(br["o"] > 0) & (br["d"] > T3.get("medium_overdue_days", 60))].groupby("party")["o"].sum()
            sv = L[L["ledger"].isin(deb) & L["BASETYPE"].isin(["Sales", "Delivery Note"]) & (L["a"] < 0) & (L["d"] > asof - pd.Timedelta(days=30)) & (L["d"] <= asof)]
            g = sv.groupby("ledger").agg(v=("a", lambda s: -s.sum()), n=("voucher_key", "nunique"))
            rows = sorted([(p, float(od[p]), float(g.loc[p, "v"]), int(g.loc[p, "n"])) for p in g.index if p in od.index], key=lambda x: -x[2])
            if rows: M["dispatch"] = {"rows": rows, "overdue_all": float(od.sum()), "days": int(T3.get("medium_overdue_days", 60))}

    # ---------- duplicates (UC4)
    M["dups"] = None
    Fall = __import__("finding_review").kept(cid, read_csv(cdir(cid, "findings", "findings_latest.csv")))
    if "UC4" not in na and not Fo.empty:
        f4 = Fo[Fo["use_case"] == "UC4"]
        if len(f4):
            def kind(r):
                rid = str(r.get("rule_id_triggered", "")).lower(); t = str(r.get("title", "")).lower()
                if "utr" in rid or "utr" in t or "cheque" in t: return "Same UTR / cheque used twice"
                if "payment" in rid or "payment" in t: return "Same payment made twice"
                if "receipt" in rid or "receipt" in t: return "Same receipt booked twice"
                if "ref" in rid or "invoice" in rid or "invoice" in t: return "Same invoice booked twice"
                return "Same party, amount and date window"
            f4 = f4.assign(k=f4.apply(kind, axis=1)).sort_values("amt", ascending=False)
            pat = f4.groupby("k").agg(n=("finding_id", "count"), v=("amt", "sum")).sort_values("v", ascending=False)
            acts = read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])
            recd = sum(fnum(a.get("realised")) for a in acts if a.get("use_case") == "UC4" and a.get("status") == "Closed")
            paid = float(f4[f4["k"].isin(["Same payment made twice", "Same UTR / cheque used twice"])]["amt"].sum())
            cases = [(r["party"], r["k"], str(r.get("voucher_refs", "")), float(r["amt"]), str(r["severity"]), r["act"]) for _, r in f4.iterrows()]
            M["dups"] = {"patterns": [(k, int(r.n), float(r.v)) for k, r in pat.iterrows()], "paid_twice": paid, "recovered": recd, "cases": cases}

    # ---------- payables, DPO, early payment (UC5)
    pay_bal = {n: fnum(close.get(n, 0)) for n in cred}
    pay_total = sum(v for v in pay_bal.values() if v > 0)
    purch_mask = L["ledger"].isin(cred) & (L["a"] > 0) & ~L["BASETYPE"].isin(["Payment", "Contra"])
    purch, pdays = _annual(L, purch_mask, asof, 1)
    M["pay"] = None
    if "UC5" not in na and pay_total > 0 and purch > 0:
        T5 = U["UC5"]["thresholds"]; excl = T5.get("early_exclude_parties_regex") or ""
        cp = led["BILLCREDITPERIOD"] if "BILLCREDITPERIOD" in led else pd.Series(dtype=str)
        terms_known = sum(1 for n in cred if re.match(r"^\s*\d+", str(cp.get(n, "") or "")))
        B = D.get("bill_allocations"); early = []
        if B is not None and not B.empty:
            B = B.copy(); B["amt"] = B["amount"].map(fnum); B["dt"] = pd.to_datetime(B["txn_date"], errors="coerce")
            bills = B[(B["ledger"].isin(cred)) & (B["bill_type"] == "New Ref")].groupby(["ledger", "bill_name"])["dt"].min()
            pays = B[(B["ledger"].isin(cred)) & (B["BASETYPE"] == "Payment") & (B["bill_type"] == "Agst Ref") &
                     (B["dt"] > asof - pd.Timedelta(days=90)) & (B["dt"] <= asof)]
            for _, p in pays.iterrows():
                if excl and re.search(excl, str(p["ledger"]), re.I): continue
                bd = bills.get((p["ledger"], p["bill_name"]))
                if bd is None or pd.isna(bd): continue
                m = re.match(r"^\s*(\d+)", str(cp.get(p["ledger"], "") or ""))
                if m: days = int(m.group(1))
                elif M["targets"].get("supplier_days") is not None: days = int(M["targets"]["supplier_days"])   # user's own value
                else: continue   # no credit terms in Tally: Missing, not counted as paid early
                e = (bd + pd.Timedelta(days=days) - p["dt"]).days
                if e > 0: early.append((p["ledger"], e, abs(p["amt"])))
        bk = [("1-5 days early", 1, 5), ("6-10 days early", 6, 10), ("11-20 days early", 11, 20), ("More than 20 days early", 21, 10**6)]
        buckets = [(lbl, sum(1 for _, e, _v in early if lo <= e <= hi), sum(v for _, e, v in early if lo <= e <= hi)) for lbl, lo, hi in bk]
        vend = {}
        for n, e, v in early:
            x = vend.setdefault(n, [0, 0.0, 0.0]); x[0] += 1; x[1] += v; x[2] += e * v
        vendors = sorted([(n, c, v, w / v if v else 0) for n, (c, v, w) in vend.items()], key=lambda x: -x[2])
        trend = []
        mv = L[L["ledger"].isin(cred)]
        months = pd.date_range(end=asof.to_period("M").to_timestamp("M"), periods=12, freq="ME")
        for me in [m for m in months if m < asof] + [asof]:
            if me < L["d"].min() + pd.Timedelta(days=89): continue
            bal = pay_total - float(mv[(mv["d"] > me) & (mv["d"] <= asof)]["a"].sum())
            pu, _ = _annual(L, purch_mask, me, 1)
            if pu > 0: trend.append((me.strftime("%b-%y"), round(bal / pu * 365, 1)))
        tv = sum(v for _, _, v in early)
        M["pay"] = {"total": pay_total, "purch": purch, "pdays": pdays, "buckets": [b for b in buckets if b[1]], "vendors": vendors,
                    "early_n": len(early), "early_v": tv, "early_avg": (sum(e * v for _, e, v in early) / tv) if tv else 0,
                    "terms_note": (f"Weighted vendor terms from Tally ({terms_known} vendors have credit days)" if terms_known >= max(3, len(cred) * 0.3)
                                   else "Missing: vendor credit days are not set in Tally for most vendors; their payments are not checked for early payment"), "trend": trend}

    scale = max(rec_total, pay_total, billed / 12.0, purch / 12.0)
    M["unit"], M["U"], M["fmt"], M["tfmt"] = (("₹ Cr", 1e7, '#,##0.00;(#,##0.00);"-"', "#,##0.00") if scale >= 5e7 else ("₹ L", 1e5, '#,##0.00;(#,##0.00);"-"', "#,##0.00"))
    return M


# =================================================================================== sheet helpers
def q(name): return "'" + name + "'" if re.search(r"[^A-Za-z0-9_]", name) else name

class Pg:
    """One printed page: title block, sections, tiles and tables in a fixed visual grammar."""
    def __init__(self, wb, name, title, sub, widths, ws=None):
        self.ws = ws or wb.create_sheet(name); self.name = name; ws = self.ws
        ws.sheet_view.showGridLines = False
        for col, w in widths.items(): ws.column_dimensions[col].width = w
        self.last = max(widths, key=lambda c: ord(c[-1]))
        ws["B2"] = title; ws["B2"].font = F(16, True, NAVY)
        ws["B3"] = sub; ws["B3"].font = F(9, color=GREY)
        for c in range(2, ord(self.last) - 63): ws.cell(4, c).border = Border(bottom=NAVYL)
        ws.row_dimensions[1].height = 8; ws.row_dimensions[4].height = 6
        self.r = 6

    def ncol(self): return ord(self.last) - 64
    def section(self, text, note=None):
        ws = self.ws; self.r += 1
        ws.cell(self.r, 2, text).font = F(11, True, NAVY)
        if note: ws.cell(self.r + 1, 2, note).font = F(8.5, color=GREY, italic=True); self.r += 1
        self.r += 1

    def header(self, labels, start=2, merge=None, align=None):
        ws = self.ws; c = start; align = align or ("l" + "r" * (len(labels) - 1))
        for j, l in enumerate(labels):
            span = (merge or {}).get(l, 1)
            x = ws.cell(self.r, c, l); x.font = F(9, True, "FFFFFF"); x.fill = FILL_HDR
            x.alignment = Alignment(wrap_text=True, vertical="center", horizontal={"l": "left", "r": "right", "c": "center"}[align[j]], indent=1 if align[j] == "l" and j else 0)
            for k in range(1, span): ws.cell(self.r, c + k).fill = FILL_HDR
            if span > 1: ws.merge_cells(start_row=self.r, start_column=c, end_row=self.r, end_column=c + span - 1); x.alignment = Alignment(wrap_text=True, vertical="center", horizontal="left")
            c += span
        ws.row_dimensions[self.r].height = 28; self.r += 1

    def cell(self, r, c, v, kind="txt", fmt=None, span=1, total=False, align=None, fill=None, color=None, bold=False):
        ws = self.ws; x = ws.cell(r, c, v)
        col = {"txt": INK, "in": BLUE, "link": GREEN, "f": INK}[kind] if not color else color
        x.font = F(10, bold or total, col)
        if fmt: x.number_format = fmt
        bd = Border(bottom=HAIR, top=Side(style="thin", color=NAVY) if total else None)
        for k in range(span):
            y = ws.cell(r, c + k); y.border = bd
            if total: y.fill = FILL_TOT
            if fill: y.fill = FILL(fill)
        if span > 1: ws.merge_cells(start_row=r, start_column=c, end_row=r, end_column=c + span - 1)
        if align: x.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True)
        elif kind == "txt" and isinstance(v, str): x.alignment = Alignment(vertical="center", wrap_text=True, indent=1 if c > 2 else 0)
        else: x.alignment = Alignment(vertical="center")
        return x

    def tiles(self, items, start=3, label=None, sublabel=None):
        """items: (label, value_formula, number_format, sub_formula, [(cf_formula, colour), ...])"""
        ws = self.ws; r = self.r
        if label: ws.cell(r, 2, label).font = F(10, True, NAVY)
        if sublabel: ws.cell(r + 1, 2, sublabel).font = F(9, color=GREY); ws.cell(r + 1, 2).alignment = Alignment(wrap_text=True, vertical="top")
        for i, (lbl, val, fmt, sub, cfs) in enumerate(items):
            c = start + i
            for k in range(3):
                y = ws.cell(r + k, c); y.fill = FILL_TILE; y.border = Border(left=WHITE, right=WHITE)
            a = ws.cell(r, c, lbl); a.font = F(8.5, color=GREY); a.alignment = Alignment(wrap_text=True, vertical="bottom", indent=1)
            b = ws.cell(r + 1, c, val); b.font = F(17, True, NAVY); b.number_format = fmt or "General"; b.alignment = Alignment(horizontal="left", vertical="center", indent=1)
            s = ws.cell(r + 2, c, sub); s.font = F(8.5, color=GREY); s.alignment = Alignment(wrap_text=True, vertical="top", indent=1)
            for fml, colr in (cfs or []):
                ws.conditional_formatting.add(s.coordinate, FormulaRule(formula=[fml], font=Font(name="Arial", size=8.5, color=colr, bold=True), stopIfTrue=True))
        ws.row_dimensions[r].height = 26; ws.row_dimensions[r + 1].height = 30; ws.row_dimensions[r + 2].height = 28
        self.r = r + 4

    def note(self, text):
        ws = self.ws; x = ws.cell(self.r, 2, text); x.font = F(8.5, color=GREY, italic=True)
        ws.merge_cells(start_row=self.r, start_column=2, end_row=self.r, end_column=self.ncol())
        x.alignment = Alignment(wrap_text=True, vertical="top"); ws.row_dimensions[self.r].height = 12 * (1 + len(text) // 150); self.r += 1

    def finish(self, company, one_page=False):
        ws = self.ws
        ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 1 if one_page else 0
        ws.page_margins.left = ws.page_margins.right = 0.4; ws.page_margins.top = 0.45; ws.page_margins.bottom = 0.55
        ws.oddFooter.left.text = f"{company.replace('&', '&&')} · CFO MIS"; ws.oddFooter.left.size = 8
        ws.oddFooter.right.text = "&A · page &P of &N"; ws.oddFooter.right.size = 8
        ws.print_options.horizontalCentered = True


def money(v, M): return f"₹{v / M['U']:,.2f} {M['unit'][2:]}" if M["unit"] == "₹ Cr" else f"₹{v / M['U']:,.1f} {M['unit'][2:]}"


# =================================================================================== build
def build(cid, period="monthly", path=None, G=None):
    M = compute(cid, period); unit, UN, FM, TF = M["unit"], M["U"], M["fmt"], M["tfmt"]
    full = period == "monthly"; detail = period in ("weekly", "monthly")
    asof = M["asof"].strftime("%d-%b-%Y")
    cov = (G or {}).get("cover") or {}
    sub = f"CFO MIS · {period.capitalize()}{' · ' + cov['label'] if cov else ''} · books as on {asof} · prepared {TODAY:%d-%b-%Y}{' (made late)' if cov.get('late') else ''} from TallyPrime (read-only) · amounts in {unit}"
    wb = Workbook(); S = wb.active; S.title = "CFO Summary"
    BS = Pg(wb, "Basis", "Basis, targets and calculations", sub, {"A": 2, "B": 50, "C": 16, "D": 78})
    ref, omitted = {}, []
    Fo = M["F"]; names, owners = M["names"], M["owners"]

    # ------------------------------------------------------------------ Basis (single source for every number)
    def inp(key, label, val, fmt, note, editable=False, kind="in"):
        r = BS.r; BS.cell(r, 2, label); BS.cell(r, 3, val, kind, fmt, fill="FFFF99" if editable else None); BS.cell(r, 4, note, color=GREY)
        ref[key] = f"Basis!$C${r}"; BS.r += 1
    BS.section("1. Figures taken from Tally", f"Books as on {asof}. Blue = figure from Tally, recalculated at every sync.")
    BS.header(["Item", unit, "Source"], align="lrl")
    inp("days", "Days in year", 365, FMT_N, "Convention.", kind="txt")
    if M["rec"]:
        X = M["rec"]
        inp("ar", "Receivables (customer debit balances)", round(X["total"] / UN, 4), FM, "Closing balances of Sundry Debtors with a debit balance.")
        inp("ar_bw", "Receivables tracked bill-wise", round(X["billwise"] / UN, 4), FM, "Sum of open customer bills in Tally (used for ageing shares).")
        inp("o60", "Receivables overdue more than 60 days", round(X["o60"] / UN, 4), FM, "Open bills past due date by 60+ days (due date = bill credit period in Tally" + (f", else {M['targets']['credit_days']:.0f} days from your rules sheet" if M['targets']['credit_days'] is not None else "; bills without terms are Missing and not counted") + ").")
        inp("billed", "Annual billing to customers", round(X["billed"] / UN, 4), FM, "Debits to customers excluding receipts, last 12 months" + (f" (annualised from {X['bdays']} days of books)" if X["bdays"] < 365 else "") + ".")
    if M["pay"]:
        X = M["pay"]
        inp("ap", "Payables (supplier credit balances)", round(X["total"] / UN, 4), FM, "Closing balances of Sundry Creditors with a credit balance.")
        inp("purch", "Annual billing by suppliers", round(X["purch"] / UN, 4), FM, "Credits to suppliers excluding payments, last 12 months" + (f" (annualised from {X['pdays']} days of books)" if X["pdays"] < 365 else "") + ".")
    BS.r += 1
    BS.section("2. Targets and thresholds (change the yellow cells; every page follows)")
    BS.header(["Item", "Value", "Source"], align="lrl")
    if M["rec"]:
        if M["targets"]["dso"] is not None:   # only the company's own target; none = no target comparison (never a default)
            inp("tdso", "Target DSO (days)", M["targets"]["dso"], FMT_D, "Your rule (rules sheet).", True)
            inp("dso_red", "DSO shown red above target ×", 1.25, '0.00"x"', "MIS default; amber between target and this multiple.", True)
        inp("o60_amb", "Overdue 60+ share shown amber from", 0.10, FMT_P, "MIS default (share of bill-wise receivables).", True)
        inp("o60_red", "Overdue 60+ share shown red from", 0.25, FMT_P, "MIS default.", True)
    if M["credit"] and M["credit"]["breach"]:
        inp("block", "Hold new orders above utilisation", M["targets"]["block"], FMT_P, "Company rule (UC2 critical level).", True)
    BS.r += 1
    BS.section("3. Calculations")
    BS.header(["Metric", "Value", "Formula"], align="lrl")
    def calc(key, label, fml, fmt, note):
        r = BS.r; BS.cell(r, 2, label); BS.cell(r, 3, fml, "f", fmt); BS.cell(r, 4, note, color=GREY); ref[key] = f"Basis!$C${r}"; BS.r += 1
    if M["rec"]:
        calc("dso", "DSO (days)", f"=IF({ref['billed']}=0,0,{ref['ar']}/{ref['billed']}*{ref['days']})", FMT_D, "Receivables ÷ annual billing × 365.")
        calc("dso_day", f"Cash tied up per day of DSO ({unit})", f"={ref['billed']}/{ref['days']}", FM, "Annual billing ÷ 365.")
        if "tdso" in ref:
            calc("dso_gap", "DSO above target (days)", f"={ref['dso']}-{ref['tdso']}", FMT_D, "DSO − target.")
            calc("dso_rel", f"Cash released if DSO reached target ({unit})", f"=MAX(0,{ref['dso_gap']})*{ref['dso_day']}", FM, "Days above target × cash per day.")
        calc("o60_sh", "Share of bill-wise receivables overdue 60+ days", f"=IF({ref['ar_bw']}<=0,0,{ref['o60']}/{ref['ar_bw']})", '0.0%', "Overdue 60+ ÷ bill-wise receivables.")
    if M["pay"]:
        calc("dpo", "DPO (days)", f"=IF({ref['purch']}=0,0,{ref['ap']}/{ref['purch']}*{ref['days']})", FMT_D, "Payables ÷ annual supplier billing × 365.")
        # No terms-aligned DPO, cash retained, cost of funds or interest saved: early payment is reported as a fact only.

    # ------------------------------------------------------------------ status rules shared by tiles
    def dso_cf(): return [(f"{ref['dso']}>{ref['tdso']}*{ref['dso_red']}", RED_T), (f"{ref['dso']}>{ref['tdso']}", AMB_T), ("TRUE", GRN_T)] if "tdso" in ref else None
    def o60_cf(): return [(f"{ref['o60_sh']}>={ref['o60_red']}", RED_T), (f"{ref['o60_sh']}>={ref['o60_amb']}", AMB_T), ("TRUE", GRN_T)]
    def dpo_cf(): return None   # no terms target: DPO is shown as a fact, not rated
    o60_sub = lambda: f'=TEXT({ref["o60_sh"]},"0%")&" of bill-wise receivables overdue 60+ days"'
    dso_sub = lambda: (f'=IF({ref["dso_gap"]}>0,TEXT({ref["dso_gap"]},"#,##0")&" days above the "&TEXT({ref["tdso"]},"0")&"-day target","Within the "&TEXT({ref["tdso"]},"0")&"-day target")'
                       if "tdso" in ref else '="Target not set - add it in the rules sheet"')
    dpo_sub = lambda: '="Payables ÷ annual supplier billing × 365"'
    def open_txt(ucs):
        x = Fo[Fo["use_case"].isin(ucs)] if not Fo.empty else Fo
        return f"Open items in the Action Hub: {len(x)} · {money(float(x['amt'].sum()), M)} at stake" if len(x) else "No open items in the Action Hub for this area."
    pages = {}

    # ------------------------------------------------------------------ Receivables (UC1)
    if M["rec"] and detail:
        X = M["rec"]; P = Pg(wb, "Receivables", f"UC1 · {names['UC1']}", sub, {"A": 2, "B": 40, "C": 17, "D": 17, "E": 17, "F": 17, "G": 24})
        plan_row = None
        P.tiles([("Receivables", f"={ref['ar']}", FM, o60_sub(), o60_cf()),
                 ("DSO", f"={ref['dso']}", '#,##0" days"', dso_sub(), dso_cf()),
                 ("Overdue 60+ days", f"={ref['o60']}", FM, f'="Each DSO day ties up ₹"&TEXT({ref["dso_day"]},"{TF}")&" {unit[2:]}"', None),
                 ("Cash release plan", None, FM, '="Expected recovery on overdue bills"', None)],
                label="Position", sublabel=open_txt(["UC1"]))
        tile_plan = (P.r - 3, 6)
        P.section("Ageing of receivables"); P.header(["Bucket", f"Balance ({unit})", "% of bill-wise"]); r0 = P.r; nb = X["nb"]
        for i, (k, v) in enumerate(X["rows"]): P.cell(r0 + i, 2, k); P.cell(r0 + i, 3, round(v / UN, 4), "in", FM)
        rt = r0 + len(X["rows"]); P.cell(rt, 2, "Total receivables", total=True); P.cell(rt, 3, f"=SUM(C{r0}:C{rt-1})", "f", FM, total=True)
        for i in range(len(X["rows"]) + 1):
            P.cell(r0 + i, 4, f"=IF(SUM($C${r0}:$C${r0+nb-1})=0,0,C{r0+i}/SUM($C${r0}:$C${r0+nb-1}))" if i < nb else None, "f", FMT_P, total=(i == len(X["rows"])))
        ageing_rows = (r0, r0 + nb - 1); P.r = rt + 1
        if nb < len(X["rows"]): P.note("Shares are of bill-wise receivables; rows below the age buckets are balances Tally does not hold against bills.")
        if X["top"]:
            P.section("Customers with the largest overdue", "Top 10 by amount overdue more than 60 days; action status from the Action Hub.")
            P.header(["Customer", f"Outstanding ({unit})", f"Overdue 60+ ({unit})", "Oldest overdue (days)", "Share of 60+ overdue", "Action status"], align="lrrrrl"); s0 = P.r
            for i, (p, o, o60, dmax, act) in enumerate(X["top"][:10]):
                x = s0 + i; P.cell(x, 2, p); P.cell(x, 3, round(o / UN, 4), "in", FM); P.cell(x, 4, round(o60 / UN, 4), "in", FM); P.cell(x, 5, dmax, "in", FMT_N)
                P.cell(x, 6, f"=IF({ref['o60']}=0,0,D{x}/{ref['o60']})", "link", '0.0%'); P.cell(x, 7, act)
            x = s0 + min(10, len(X["top"]))
            if len(X["top"]) > 10:
                rest = X["top"][10:]; P.cell(x, 2, f"Other {len(rest)} customers"); P.cell(x, 3, round(sum(t[1] for t in rest) / UN, 4), "in", FM)
                P.cell(x, 4, round(sum(t[2] for t in rest) / UN, 4), "in", FM); P.cell(x, 5, None); P.cell(x, 6, f"=IF({ref['o60']}=0,0,D{x}/{ref['o60']})", "link", '0.0%'); P.cell(x, 7, None); x += 1
            P.cell(x, 2, "Total overdue customers", total=True)
            for c, col in ((3, "C"), (4, "D")): P.cell(x, c, f"=SUM({col}{s0}:{col}{x-1})", "f", FM, total=True)
            P.cell(x, 5, None, total=True); P.cell(x, 6, f"=IF({ref['o60']}=0,0,D{x}/{ref['o60']})", "link", '0.0%', total=True); P.cell(x, 7, None, total=True)
            P.r = x + 1
        if X["levers"]:
            P.section("Collections plan: where the cash comes from")
            P.header(["Lever", f"Balance ({unit})", "Expected recovery", f"Cash release ({unit})"]); s0 = P.r
            for i, (k, v, p) in enumerate(X["levers"]):
                x = s0 + i; P.cell(x, 2, k); P.cell(x, 3, round(v / UN, 4), "in", FM); P.cell(x, 4, p, "in", FMT_P, fill="FFFF99"); P.cell(x, 5, f"=C{x}*D{x}", "f", FM)
            x = s0 + len(X["levers"]); P.cell(x, 2, "Total cash release", total=True); P.cell(x, 3, f"=SUM(C{s0}:C{x-1})", "f", FM, total=True)
            P.cell(x, 4, f"=IF(C{x}=0,0,E{x}/C{x})", "f", FMT_P, total=True); P.cell(x, 5, f"=SUM(E{s0}:E{x-1})", "f", FM, total=True)
            plan_row = x; ref["plan"] = f"Receivables!$E${x}"; P.r = x + 1
            P.note("Expected recovery = 100% of the overdue (a fact) unless you set your own recovery % by ageing band on the rules sheet (UC1 recovery_pct_by_bucket). Yellow cells can be changed.")
        P.ws.cell(*tile_plan).value = f"=E{plan_row}" if plan_row else 0
        if not plan_row: P.ws.cell(tile_plan[0] + 1, tile_plan[1]).value = '="No overdue beyond 30 days"'
        pages["UC1"] = P

    # ------------------------------------------------------------------ Credit Risk (UC2 + UC3)
    if (M["credit"] or M["dispatch"]) and detail:
        C, X = M["credit"], M["dispatch"]
        P = Pg(wb, "Credit Risk", "Credit risk · " + " and ".join(k for k in ("UC2", "UC3") if (k == "UC2" and C) or (k == "UC3" and X)), sub,
               {"A": 2, "B": 40, "C": 16, "D": 16, "E": 14, "F": 16, "G": 20, "H": 18})
        t, slots = [], {}
        if C and C["breach"]: t += [("Customers over limit", None, FMT_N, f'="of {C["with_limit"]} with a limit in Tally"', None), ("Exposure above limit", None, FM, '="Total amount over sanctioned limits"', None)]
        if C and C["nolim"]: t.append(("Large balances with no limit", None, FM, f'="{len(C["nolim"])} customers above ₹{C["flag"]/1e5:,.0f} L"', None))
        if X: t.append((f"Billed to {X['days']}+ day overdue accounts", None, FM, f'="Last 30 days · {len(X["rows"])} accounts"', None))
        P.tiles(t, label="Position", sublabel=open_txt(["UC2", "UC3"])); tr = P.r - 3
        col = 3; breach_rng = None; let = iter("ABC")
        if C and C["breach"]:
            P.section(f"{next(let)}. Customers at or over their credit limit  ·  {names['UC2']}", f"Customers at {C['warn']}%+ of their Tally credit limit, largest excess first (top 10).")
            P.header(["Customer", f"Credit limit ({unit})", f"Exposure ({unit})", "Utilisation", f"Over limit by ({unit})", "Recommended", "Action status"], align="lrrrrll"); s0 = P.r
            rows = C["breach"]
            for i, (n, lim, ex) in enumerate(rows[:10]):
                x = s0 + i; P.cell(x, 2, n); P.cell(x, 3, round(lim / UN, 4), "in", FM); P.cell(x, 4, round(ex / UN, 4), "in", FM)
                P.cell(x, 5, f"=IF(C{x}=0,0,D{x}/C{x})", "f", FMT_P); P.cell(x, 6, f"=MAX(0,D{x}-C{x})", "f", FM)
                P.cell(x, 7, f'=IF(E{x}>{ref["block"]},"Hold new orders",IF(E{x}>=1,"Approve or collect","Watch"))', "link"); P.cell(x, 8, _act(Fo, "UC2", n))
            x = s0 + min(10, len(rows))
            if len(rows) > 10:
                rest = rows[10:]; P.cell(x, 2, f"Other {len(rest)} customers"); P.cell(x, 3, round(sum(r[1] for r in rest) / UN, 4), "in", FM); P.cell(x, 4, round(sum(r[2] for r in rest) / UN, 4), "in", FM)
                P.cell(x, 5, f"=IF(C{x}=0,0,D{x}/C{x})", "f", FMT_P); P.cell(x, 6, round(sum(max(0, r[2] - r[1]) for r in rest) / UN, 4), "in", FM); P.cell(x, 7, None); P.cell(x, 8, None); x += 1
            P.cell(x, 2, "Total", total=True); P.cell(x, 3, f"=SUM(C{s0}:C{x-1})", "f", FM, total=True); P.cell(x, 4, f"=SUM(D{s0}:D{x-1})", "f", FM, total=True)
            P.cell(x, 5, f"=IF(C{x}=0,0,D{x}/C{x})", "f", FMT_P, total=True); P.cell(x, 6, f"=SUM(F{s0}:F{x-1})", "f", FM, total=True); P.cell(x, 7, None, total=True); P.cell(x, 8, None, total=True)
            over = sum(1 for _, lim, ex in rows if ex >= lim)
            P.ws.cell(tr, col).value = over
            P.ws.cell(tr, col + 1).value = f"=F{x}"; col += 2
            ref["excess"] = f"{q('Credit Risk')}!$F${x}"; breach_rng = (s0, x - 1); P.r = x + 1
            P.note("Recommended: hold new orders above the block threshold on the Basis page; approve or collect when over 100%; watch when near the limit.")
        if C and C["nolim"]:
            rows = C["nolim"]
            P.section(f"{next(let)}. Large balances with no credit limit in Tally  ·  {names['UC2']}", f"Balance above ₹{C['flag']/1e5:,.0f} L and no limit set; largest first (top 10).")
            P.header(["Customer", f"Balance ({unit})", "Share of receivables", "Action status"], align="lrrl"); s0 = P.r
            for i, (n, v) in enumerate(rows[:10]):
                x = s0 + i; P.cell(x, 2, n); P.cell(x, 3, round(v / UN, 4), "in", FM); P.cell(x, 4, f"=IF({ref['ar']}=0,0,C{x}/{ref['ar']})", "link", '0.0%'); P.cell(x, 5, _act(Fo, "UC2", n))
            x = s0 + min(10, len(rows))
            if len(rows) > 10:
                rest = rows[10:]; P.cell(x, 2, f"Other {len(rest)} customers"); P.cell(x, 3, round(sum(r[1] for r in rest) / UN, 4), "in", FM)
                P.cell(x, 4, f"=IF({ref['ar']}=0,0,C{x}/{ref['ar']})", "link", '0.0%'); P.cell(x, 5, None); x += 1
            P.cell(x, 2, "Total", total=True); P.cell(x, 3, f"=SUM(C{s0}:C{x-1})", "f", FM, total=True); P.cell(x, 4, f"=IF({ref['ar']}=0,0,C{x}/{ref['ar']})", "link", '0.0%', total=True); P.cell(x, 5, None, total=True)
            P.ws.cell(tr, col).value = f"=C{x}"; col += 1; ref["nolim"] = f"{q('Credit Risk')}!$C${x}"; P.r = x + 1
        if X:
            rows = X["rows"]
            P.section(f"{next(let)}. New billing to accounts {X['days']}+ days overdue  ·  {names['UC3']}", "Sales or delivery notes in the last 30 days to customers who already have bills overdue beyond the threshold (top 10).")
            hd = ["Customer", f"Overdue {X['days']}+ ({unit})", f"Billed, last 30 days ({unit})", "Invoices", "Billed ÷ overdue"] + (["Also over limit?"] if breach_rng else []) + ["Action status"]
            P.header(hd, align="lrrrr" + "l" * (len(hd) - 5)); s0 = P.r
            for i, (p, od, v, n) in enumerate(rows[:10]):
                x = s0 + i; P.cell(x, 2, p); P.cell(x, 3, round(od / UN, 4), "in", FM); P.cell(x, 4, round(v / UN, 4), "in", FM); P.cell(x, 5, n, "in", FMT_N)
                P.cell(x, 6, f"=IF(C{x}=0,0,D{x}/C{x})", "f", FMT_P); c = 7
                if breach_rng: P.cell(x, 7, f'=IF(COUNTIF($B${breach_rng[0]}:$B${breach_rng[1]},B{x})>0,"Yes","No")', "f"); c = 8
                P.cell(x, c, _act(Fo, "UC3", p))
            x = s0 + min(10, len(rows))
            if len(rows) > 10:
                rest = rows[10:]; P.cell(x, 2, f"Other {len(rest)} customers"); P.cell(x, 3, round(sum(r[1] for r in rest) / UN, 4), "in", FM); P.cell(x, 4, round(sum(r[2] for r in rest) / UN, 4), "in", FM)
                P.cell(x, 5, sum(r[3] for r in rest), "in", FMT_N); P.cell(x, 6, f"=IF(C{x}=0,0,D{x}/C{x})", "f", FMT_P)
                for c in range(7, len(hd) + 2): P.cell(x, c, None)
                x += 1
            P.cell(x, 2, "Total", total=True); P.cell(x, 3, f"=SUM(C{s0}:C{x-1})", "f", FM, total=True); P.cell(x, 4, f"=SUM(D{s0}:D{x-1})", "f", FM, total=True)
            P.cell(x, 5, f"=SUM(E{s0}:E{x-1})", "f", FMT_N, total=True); P.cell(x, 6, f"=IF(C{x}=0,0,D{x}/C{x})", "f", FMT_P, total=True)
            for c in range(7, len(hd) + 2): P.cell(x, c, None, total=True)
            P.ws.cell(tr, col).value = f"=D{x}"; ref["disp"] = f"{q('Credit Risk')}!$D${x}"; P.r = x + 1
            P.note(f"All customers {X['days']}+ days overdue owe {money(X['overdue_all'], M)}. Release further dispatches to these accounts only against a payment plan.")
        if C: pages["UC2"] = P
        if X: pages["UC3"] = P

    # ------------------------------------------------------------------ Payment Controls (UC4)
    if M["dups"] and detail:
        X = M["dups"]; P = Pg(wb, "Payment Controls", f"UC4 · {names['UC4']}", sub, {"A": 2, "B": 40, "C": 30, "D": 22, "E": 15, "F": 12, "G": 22})
        P.tiles([("Suspected cases", None, FMT_N, '="Flagged by the rules, not yet cleared"', None), ("Suspected value", None, FM, '="Across all patterns"', None)] +
                ([("Paid twice", None, FM, '="Payments / UTRs that repeat"', None), ("Still to recover", None, FM, '="Paid twice less recovered"', None)] if X["paid_twice"] > 0 else []),
                label="Position", sublabel=open_txt(["UC4"])); tr = P.r - 3
        P.section("By detection pattern"); P.header(["Pattern", "Cases", f"Value ({unit})", "Share of value"]); s0 = P.r
        for i, (k, n, v) in enumerate(X["patterns"]): P.cell(s0 + i, 2, k); P.cell(s0 + i, 3, n, "in", FMT_N); P.cell(s0 + i, 4, round(v / UN, 4), "in", FM)
        e = s0 + len(X["patterns"]); P.cell(e, 2, "Total suspected", total=True); P.cell(e, 3, f"=SUM(C{s0}:C{e-1})", "f", FMT_N, total=True); P.cell(e, 4, f"=SUM(D{s0}:D{e-1})", "f", FM, total=True)
        for i in range(len(X["patterns"]) + 1): P.cell(s0 + i, 5, f"=IF($D${e}=0,0,D{s0+i}/$D${e})", "f", FMT_P, total=(i == len(X["patterns"])))
        P.ws.cell(tr, 3).value = f"=C{e}"; P.ws.cell(tr, 4).value = f"=D{e}"; ref["dup_v"] = f"{q('Payment Controls')}!$D${e}"; P.r = e + 1
        if X["paid_twice"] > 0:
            P.section("Recovery"); P.header(["Item", unit]); s0 = P.r
            P.cell(s0, 2, "Paid twice"); P.cell(s0, 3, round(X["paid_twice"] / UN, 4), "in", FM)
            P.cell(s0 + 1, 2, "Recovered so far (closed in the Action Hub)"); P.cell(s0 + 1, 3, round(X["recovered"] / UN, 4), "in", FM)
            P.cell(s0 + 2, 2, "Still to recover", total=True); P.cell(s0 + 2, 3, f"=MAX(0,C{s0}-C{s0+1})", "f", FM, total=True)
            P.ws.cell(tr, 5).value = f"=C{s0}"; P.ws.cell(tr, 6).value = f"=C{s0+2}"; ref["dup_open"] = f"{q('Payment Controls')}!$C${s0+2}"; P.r = s0 + 3
        P.section("Cases to review", "Largest first (top 10). Each is confirmed against the vendor / customer statement in the Action Hub before anything is reversed.")
        P.header(["Party", "Pattern", "Vouchers", "Value (₹)", "Severity", "Action status"], align="lllrcl"); s0 = P.r
        for i, (p, k, refs, v, sev, act) in enumerate(X["cases"][:10]):
            x = s0 + i; P.cell(x, 2, p); P.cell(x, 3, k); P.cell(x, 4, refs[:40]); P.cell(x, 5, round(v), "in", FMT_INR)
            lab, tc, fc = SEV.get(sev, (sev, INK, "FFFFFF")); P.cell(x, 6, lab, color=tc, fill=fc, align="center", bold=True); P.cell(x, 7, act)
        P.r = s0 + min(10, len(X["cases"]))
        if len(X["cases"]) > 10: P.note(f"{len(X['cases']) - 10} smaller cases are in the Action Hub.")
        pages["UC4"] = P

    # ------------------------------------------------------------------ Payables (UC5)
    if M["pay"] and detail:
        X = M["pay"]; P = Pg(wb, "Payables", f"UC5 · {names['UC5']}", sub, {"A": 2, "B": 44, "C": 16, "D": 16, "E": 16, "F": 16, "G": 18})
        P.tiles([("Payables", f"={ref['ap']}", FM, f'="Annual supplier billing ₹"&TEXT({ref["purch"]},"{TF}")&" {unit[2:]}"', None),
                 ("DPO", f"={ref['dpo']}", '#,##0" days"', dpo_sub(), dpo_cf()),
                 ("Paid early, last 90 days", round(X["early_v"] / UN, 4), FM, f'="{X["early_n"]} invoices, on average {X["early_avg"]:.0f} days before the due date"', None),
                 ],
                label="Position", sublabel=open_txt(["UC5"]))
        P.section("DPO bridge"); P.header(["Step", "Value", "How it is worked out"], merge={"How it is worked out": 3}, align="lrl"); s0 = P.r
        steps = [("Payables", "ap", FM, "Supplier credit balances in Tally"), ("Annual supplier billing", "purch", FM, "Last 12 months"),
                 ("DPO (days)", "dpo", FMT_D, "Payables ÷ annual billing × 365. " + X["terms_note"])]
        for i, (l, k, fm, n) in enumerate(steps):
            last = i == len(steps) - 1; P.cell(s0 + i, 2, l, total=last); P.cell(s0 + i, 3, f"={ref[k]}", "link", fm, total=last); P.cell(s0 + i, 4, n, color=GREY, span=3, total=last)
        P.r = s0 + len(steps) + 1
        if X["buckets"]:
            P.section("Invoices paid before the due date (last 90 days)", "Utilities, government bodies and payroll contractors are excluded (company rule). Fact only: due date from Tally credit terms; bills without terms are Missing and not counted. No discount or rupee benefit is calculated.")
            P.header(["Paid", "Invoices", f"Value ({unit})", "Share of value"]); s0 = P.r
            for i, (l, n, v) in enumerate(X["buckets"]): P.cell(s0 + i, 2, l); P.cell(s0 + i, 3, n, "in", FMT_N); P.cell(s0 + i, 4, round(v / UN, 4), "in", FM)
            e = s0 + len(X["buckets"]); P.cell(e, 2, "Total paid early", total=True); P.cell(e, 3, f"=SUM(C{s0}:C{e-1})", "f", FMT_N, total=True); P.cell(e, 4, f"=SUM(D{s0}:D{e-1})", "f", FM, total=True)
            for i in range(len(X["buckets"]) + 1): P.cell(s0 + i, 5, f"=IF($D${e}=0,0,D{s0+i}/$D${e})", "f", FMT_P, total=(i == len(X["buckets"])))
            bucket_rows = (s0, e - 1); P.r = e + 1
        else: bucket_rows = None
        if X["vendors"]:
            P.section("Vendors paid earliest", "Largest value paid early first (top 10).")
            P.header(["Vendor", "Invoices", f"Value paid early ({unit})", "Average days early", "Action status"], align="lrrrl"); s0 = P.r
            for i, (n, c, v, d) in enumerate(X["vendors"][:10]):
                x = s0 + i; P.cell(x, 2, n); P.cell(x, 3, c, "in", FMT_N); P.cell(x, 4, round(v / UN, 4), "in", FM); P.cell(x, 5, round(d, 1), "in", '0.0'); P.cell(x, 6, _act(Fo, "UC5", n))
            P.r = s0 + min(10, len(X["vendors"]))
            if len(X["vendors"]) > 10: P.note(f"{len(X['vendors']) - 10} more vendors were paid early.")
        pages["UC5"] = P

    # ------------------------------------------------------------------ trends (monthly) - data on Basis, charts on the pages
    if full:
        tr_rec = M["rec"]["trend"] if M["rec"] and "UC1" in pages else []
        tr_pay = M["pay"]["trend"] if M["pay"] and "UC5" in pages else []
        if len(tr_rec) >= 3 or len(tr_pay) >= 3:
            BS.r += 1; BS.section("4. Monthly trend (rebuilt from Tally vouchers; used by the charts)")
            for key, tr, tgt, page, ttl in (("rec", tr_rec, "tdso", "UC1", "DSO vs target (days)" if "tdso" in ref else "DSO (days)"), ("pay", tr_pay, None, "UC5", "DPO (days)")):
                if len(tr) < 3: continue
                has_t = tgt is not None and tgt in ref   # a target line only when the company set its own target
                BS.header([ttl, "DSO" if key == "rec" else "DPO"] + (["Target"] if has_t else []), align="lrl" if has_t else "lr"); h = BS.r - 1
                t0 = h + 1
                for i, (m_, v) in enumerate(tr):
                    BS.cell(t0 + i, 2, m_); BS.cell(t0 + i, 3, v, "in", '0.0')
                    if has_t: BS.cell(t0 + i, 4, f"={ref[tgt]}", "f", '0'); BS.ws.cell(t0 + i, 4).alignment = Alignment(horizontal="left", indent=1)
                BS.r = t0 + len(tr) + 1
                ch = LineChart(); ch.title = ttl; ch.height, ch.width = 7.0, 15.5; ch.y_axis.scaling.min = 0; ch.legend.position = "b"
                ch.add_data(Reference(BS.ws, min_col=3, max_col=4 if has_t else 3, min_row=h, max_row=t0 + len(tr) - 1), titles_from_data=True)
                ch.set_categories(Reference(BS.ws, min_col=2, min_row=t0, max_row=t0 + len(tr) - 1))
                ch.y_axis.majorGridlines = None; ch.y_axis.delete = False; ch.x_axis.delete = False
                P = pages[page]; P.section("Trend"); P.ws.add_chart(ch, f"B{P.r}")
                if key == "rec":
                    bc = BarChart(); bc.title = f"Ageing ({unit})"; bc.height, bc.width = 7.0, 12.5; bc.legend = None; bc.y_axis.majorGridlines = None
                    a0, a1 = ageing_rows; bc.add_data(Reference(P.ws, min_col=3, min_row=a0 - 1, max_row=a1), titles_from_data=True)
                    bc.set_categories(Reference(P.ws, min_col=2, min_row=a0, max_row=a1)); bc.y_axis.scaling.min = 0
                    bc.y_axis.delete = False; bc.x_axis.delete = False; P.ws.add_chart(bc, f"E{P.r}")
                elif bucket_rows:
                    bc = BarChart(); bc.title = f"Paid early ({unit})"; bc.height, bc.width = 7.0, 12.0; bc.legend = None; bc.y_axis.majorGridlines = None; bc.y_axis.scaling.min = 0
                    bc.add_data(Reference(P.ws, min_col=4, min_row=bucket_rows[0] - 1, max_row=bucket_rows[1]), titles_from_data=True)
                    bc.set_categories(Reference(P.ws, min_col=2, min_row=bucket_rows[0], max_row=bucket_rows[1])); bc.y_axis.delete = False; bc.x_axis.delete = False
                    P.ws.add_chart(bc, f"E{P.r}")
                P.r += 15

    # ------------------------------------------------------------------ Other Controls (plug-in use cases UC6 onwards)
    plug = [uc for uc in registered_plugins() if uc in names and uc not in M["na"] and M["R"]["use_cases"][uc].get("enabled", True)]
    open_plug = [uc for uc in plug if not Fo.empty and (Fo["use_case"] == uc).any()]
    if open_plug and detail:
        P = Pg(wb, "Other Controls", "Purchase, GST and invoicing controls", sub, {"A": 2, "B": 44, "C": 26, "D": 18, "E": 12, "F": 22})
        for uc in open_plug:
            x = Fo[Fo["use_case"] == uc].sort_values("amt", ascending=False)
            P.section(f"{uc} · {names[uc]}", f"{len(x)} open item(s), {money(float(x['amt'].sum()), M)} at stake. Owner: {owners.get(uc, '')}. Largest first (top 10).")
            P.header(["Item", "Vouchers", "At stake (₹)", "Severity", "Action status"], align="llrcl"); s0 = P.r
            for i, f in enumerate(x.head(10).itertuples()):
                r = s0 + i; P.cell(r, 2, _clean_title(f.title)); P.cell(r, 3, str(f.voucher_refs)[:40]); P.cell(r, 4, round(f.amt), "in", FMT_INR)
                lab, tc, fc = SEV.get(f.severity, (f.severity, INK, "FFFFFF")); P.cell(r, 5, lab, color=tc, fill=fc, align="center", bold=True); P.cell(r, 6, f.act)
            P.r = s0 + min(10, len(x)) + 1
            if len(x) > 10: P.note(f"{len(x) - 10} smaller items are in the Action Hub.")
            pages[uc] = P

    # ------------------------------------------------------------------ Financials (P&L, balance sheet, cash flow, ratios) - weekly / monthly
    if detail and ((rules(cid).get("mis") or {}).get("financials")):   # switched on per company (company rules > mis > financials: true)
        try:
            import mis_financials
            from run_usecases import load as _load
            FX = mis_financials.compute(_load(cid))
            if FX: pages["_financials"] = mis_financials.add_page(wb, Pg, sub, M, FX, FMT_P)
            else: omitted.append(("Financial statements", "no trial balance in the stored Tally data"))
        except Exception as e:
            omitted.append(("Financial statements", f"could not be built from the Tally data ({type(e).__name__}: {e})"[:160]))

    # ------------------------------------------------------------------ what is left out, and why
    reason = lambda uc, nodata: "not applicable for this entity (company rules)" if uc in M["na"] else nodata
    if not M["rec"]: omitted.append(("Receivables (UC1)", reason("UC1", "no customer balances or billing in Tally")))
    if not M["credit"]: omitted.append(("Credit limits (UC2)", reason("UC2", "no customer near or over a credit limit and no large balance without a limit")))
    if not M["dispatch"]: omitted.append(("New billing to overdue accounts (UC3)", reason("UC3", f"no new billing to accounts overdue beyond the threshold")))
    if not M["dups"]: omitted.append(("Duplicates (UC4)", reason("UC4", "no open suspected duplicates")))
    if not M["pay"]: omitted.append(("Payables (UC5)", reason("UC5", "no supplier balances or billing in Tally")))
    ust = (read_json(cdir(cid, "findings", "uc_status.json"), {}) or {}).get("use_cases", {})
    for uc in plug:
        if Fo.empty or not (Fo["use_case"] == uc).any():
            st = ust.get(uc) or {}; why = st.get("note") or (st.get("missing_data") or {}).get("detail") or "no open items"
            omitted.append((f"{names[uc]} ({uc})", str(why)[:160]))

    # ------------------------------------------------------------------ CFO Summary
    SP = Pg(wb, "CFO Summary", f"{M['company']}", sub, {"A": 2, "B": 42, "C": 16, "D": 16, "E": 16, "F": 16, "G": 16, "H": 16, "I": 22}, ws=S)
    # control scorecard data
    score = []
    for uc in list(CORE) + plug:
        if uc in M["na"] or uc not in names: continue
        has = {"UC1": M["rec"], "UC2": M["credit"], "UC3": M["dispatch"], "UC4": M["dups"], "UC5": M["pay"]}.get(uc)
        x = Fo[Fo["use_case"] == uc] if not Fo.empty else Fo
        if not has and not len(x): continue
        sev = max(x["severity"], key=lambda s: SEV_RANK.get(s, 0)) if len(x) else "clear"
        score.append((uc, len(x), float(x["amt"].sum()) if len(x) else 0.0, sev, _decision(uc, M, x)))
    # tiles
    t = []
    if M["rec"]: t += [("Receivables", f"={ref['ar']}", FM, o60_sub(), o60_cf()), ("DSO", f"={ref['dso']}", '#,##0" days"', dso_sub(), dso_cf())]
    if M["pay"]: t.append(("DPO", f"={ref['dpo']}", '#,##0" days"', dpo_sub(), dpo_cf()))
    pv = M["pay"]; dpo_py = (pv["total"] / pv["purch"] * 365) if pv else 0
    cash_vals = {"plan": sum(v * p for _, v, p in M["rec"]["levers"]) if M["rec"] and "plan" in ref else 0,
                 "dpo": 0,   # no rupee benefit is claimed for payment timing
                 "dup": max(0.0, M["dups"]["paid_twice"] - M["dups"]["recovered"]) if M["dups"] and "dup_open" in ref else 0}
    cash_tile = detail and any(v > 0.5 for v in cash_vals.values())
    if cash_tile: t.append(("Cash opportunity", None, FM, '="Collections, payment timing and recoveries"', None))
    t.append(("Open items", None, FMT_N, None, None))
    drafts = sum(1 for x in (read_json(cdir(cid, "comms", "comm_log.json"), {}) or {}).get("actions", {}).values() if x.get("state") == "draft_ready")
    t.append(("Awaiting your approval", M["pending"] + drafts, FMT_N, f'="{M["pending"]} new action{"" if M["pending"] == 1 else "s"} · {drafts} follow-up{"" if drafts == 1 else "s"} in the Action Hub"', None))
    SP.tiles(t, label="Headline position", sublabel=f"Books as on {asof}")
    SP.ws.cell(SP.r - 2, 2, "Red = off target · amber = watch · green = on target").font = F(8.5, color=MUTE, italic=True)
    trow = SP.r - 3; tcol = {lbl: 3 + i for i, (lbl, *_rest) in enumerate(t)}

    # since last report (daily / weekly)
    if period in ("daily", "weekly") and G:
        ch = G["ch"]
        new = list(ch.get("new", [])); wor = list(ch.get("worsened", [])); imp = list(ch.get("improved", []))
        clo = list(ch.get("closed", [])) + list(ch.get("resolved_in_tally", []))
        SP.section("Since yesterday" if period == "daily" else "This week")
        SP.header(["Movement", "Items", "Value (₹)", "Largest item"], merge={"Largest item": 5}, align="lrrl")
        def big(lst, key="amount", fn=lambda f: f"{f.get('uc','')} · {f.get('title') or f.get('party','')}"):
            return fn(max(lst, key=lambda f: fnum(f.get(key)))) if lst else "-"
        mv = [("New exceptions", len(new), sum(fnum(f.get("amount")) for f in new), big(new)),
              ("Resolved or closed", len(clo), sum(fnum(c.get("realised") or c.get("amount")) for c in clo), big(clo, "amount", lambda c: f"{c.get('uc', c.get('use_case',''))} · {c.get('party','')} {c.get('reason','')}".strip())),
              ("Got worse", len(wor), sum(fnum(f.get("amount")) - fnum(f.get("before")) for f in wor), big(wor, "amount", lambda f: f"{f['uc']} · {f['party']} " + (f"({f['days_before']} → {f['days']} days)" if f.get('days_before') != f.get('days') else f"(₹{inr(fnum(f.get('before')))} → ₹{inr(fnum(f.get('amount')))})"))),
              ("Improved", len(imp), sum(fnum(f.get("before")) - fnum(f.get("amount")) for f in imp), big(imp, "before", lambda f: f"{f['uc']} · {f['party']}"))]
        for k, n, v, d in mv:
            r = SP.r; SP.cell(r, 2, k); SP.cell(r, 3, n, "in", FMT_N); SP.cell(r, 4, round(v), "in", FMT_INR); SP.cell(r, 5, d, span=5); SP.r += 1
        SP.r += 0

    # scorecard
    SP.section("Control scorecard", "One row per check that applies to this company; severity = the highest open item (bands on the Basis page).")
    SP.header(["Area", "Open items", f"At stake ({unit})", "Severity", "Decision needed", "Owner"], merge={"Decision needed": 3}, align="lrrcll")
    s0 = SP.r
    for uc, n, v, sev, dec in score:
        r = SP.r; nm = f"{uc} · {names[uc]}"
        x = SP.cell(r, 2, nm)
        if uc in pages: x.hyperlink = f"#{q(pages[uc].name)}!A1"; x.font = F(10, False, NAVY, u="single")
        SP.cell(r, 3, n, "in", FMT_N); SP.cell(r, 4, round(v / UN, 4), "in", FM)
        lab, tc, fc = SEV.get(sev, (sev, INK, "FFFFFF")); SP.cell(r, 5, lab, color=tc, fill=fc, align="center", bold=True)
        SP.cell(r, 6, dec, span=3); SP.cell(r, 9, owners.get(uc, ""))
        SP.ws.row_dimensions[r].height = 15 * max(2, 1 + len(dec) // 52); SP.r += 1
    e = SP.r
    SP.cell(e, 2, "Total", total=True); SP.cell(e, 3, f"=SUM(C{s0}:C{e-1})", "f", FMT_N, total=True); SP.cell(e, 4, f"=SUM(D{s0}:D{e-1})", "f", FM, total=True)
    SP.cell(e, 5, None, total=True); SP.cell(e, 6, None, total=True, span=3); SP.cell(e, 9, None, total=True); SP.r += 1
    SP.ws.cell(trow, tcol["Open items"]).value = f"=C{e}"
    SP.ws.cell(trow + 1, tcol["Open items"]).value = f'="₹"&TEXT(D{e},"{TF}")&" {unit[2:]} at stake"'
    if not score: SP.note("No check applies to this company yet.")

    # cash opportunity (weekly / monthly)
    if cash_tile:
        SP.section("Cash opportunity", "What the open actions can release; each line links to the page that works it out.")
        SP.header(["Source", unit, "How it is worked out"], merge={"How it is worked out": 6}, align="lrl"); c0 = SP.r
        lines = []
        if cash_vals["plan"] > 0.5: lines.append(("Collect overdue receivables", f"={ref['plan']}", "Collections plan on the Receivables page: overdue by ageing band × expected recovery."))
        if cash_vals["dup"] > 0.5: lines.append(("Recover duplicate payments", f"={ref['dup_open']}", "Paid twice less recovered (Payment Controls page)."))
        for l, fml, how in lines: r = SP.r; SP.cell(r, 2, l); SP.cell(r, 3, fml, "link", FM); SP.cell(r, 4, how, color=GREY, span=6); SP.r += 1
        e2 = SP.r; SP.cell(e2, 2, "Total cash opportunity", total=True); SP.cell(e2, 3, f"=SUM(C{c0}:C{e2-1})", "f", FM, total=True); SP.cell(e2, 4, None, total=True, span=6); SP.r += 1
        SP.ws.cell(trow, tcol["Cash opportunity"]).value = f"=C{e2}"

    # top open items
    if not Fo.empty:
        top = Fo.sort_values(["rank", "amt"], ascending=False).head(5)
        SP.section("Five largest open items", "Highest severity first, then amount. Approve or act on these in the Action Hub.")
        SP.header(["Issue", "At stake (₹)", "Severity", "Owner", "Action status"], merge={"Issue": 4}, align="lrcll")
        for _, f in top.iterrows():
            r = SP.r; SP.cell(r, 2, f"{f['use_case']} · {_clean_title(f['title'])}", span=4); SP.cell(r, 6, round(f["amt"]), "in", FMT_INR)
            lab, tc, fc = SEV.get(f["severity"], (f["severity"], INK, "FFFFFF")); SP.cell(r, 7, lab, color=tc, fill=fc, align="center", bold=True)
            SP.cell(r, 8, owners.get(f["use_case"], ""), span=1); SP.cell(r, 9, f["act"]); SP.ws.row_dimensions[r].height = 28; SP.r += 1
    SP.r += 1
    if omitted: SP.note("Not included: " + "; ".join(f"{a} - {b}" for a, b in omitted) + ".")
    SP.note("Figures come straight from Tally; targets, thresholds and every calculation are on the Basis page.")

    # ------------------------------------------------------------------ Basis: what is left out + definitions
    BS.r += 1; BS.section("Not included in this report")
    if omitted:
        for a, b in omitted: BS.cell(BS.r, 2, a); BS.cell(BS.r, 3, None); BS.cell(BS.r, 4, b.capitalize() + "."); BS.r += 1
    else: BS.cell(BS.r, 2, "Every area applies and has data."); BS.r += 1
    if period == "daily": BS.note("Daily report = the one-page CFO Summary. The detail pages come with the weekly and monthly reports.")
    BS.r += 1; BS.section("Definitions")
    bands = M["bands"]
    defs = [("DSO", "Days sales outstanding: how many days of billing are still unpaid."),
            ("DPO", "Days payables outstanding: how many days of supplier billing are still unpaid. Below terms = paying early."),
            ("Severity", "Highest of the amount band and the risk-type floor: " + ", ".join(f"{k} ≥ ₹{inr(v)}" for k, v in bands.items() if v) + "."),
            ("Open item", "A finding raised from the Tally data that is not closed in the Action Hub."),
            ("Colour code", "Blue = figure from Tally, black = formula, green = link to another page, yellow = assumption you can change. Headline tiles are shown in navy.")]
    for a, b in defs: BS.cell(BS.r, 2, a, bold=True); BS.cell(BS.r, 3, b, span=2); BS.ws.row_dimensions[BS.r].height = 28; BS.r += 1

    # ------------------------------------------------------------------ finish
    wb.move_sheet("Basis", offset=len(wb.sheetnames) - 1 - wb.sheetnames.index("Basis"))
    if "Financials" in wb.sheetnames: wb.move_sheet("Financials", offset=1 - wb.sheetnames.index("Financials"))
    for P in [SP, BS] + list({id(p): p for p in pages.values()}.values()): P.finish(M["company"], one_page=(P is SP))
    wb.active = 0
    wb.calculation.fullCalcOnLoad = True
    path = path or cdir(cid, "reports", period, f"CFO_MIS_{period}_{TODAY.isoformat()}.xlsx")
    os.makedirs(os.path.dirname(path), exist_ok=True); wb.save(path)
    recalc(path)
    return path, wb.sheetnames, [f"{a} ({b})" for a, b in omitted]


def _act(Fo, uc, party):
    if Fo is None or Fo.empty: return "No open item"
    x = Fo[(Fo["use_case"] == uc) & (Fo["party"] == party)]
    return x.sort_values("rank", ascending=False)["act"].iloc[0] if len(x) else "No open item"

def _clean_title(t):
    return re.sub(r"\s+", " ", str(t)).strip()[:110]

def _decision(uc, M, x):
    """The decision text, with '1 items' style wording corrected."""
    t = _decision_raw(uc, M, x)
    return re.sub(r"\b1 (open items|accounts|suspected duplicates|invoices|supplier bills|suppliers|customers|items)\b", lambda m_: "1 " + m_.group(1)[:-1], t)

def _decision_raw(uc, M, x):
    """The decision the CFO is asked to take for this area, worded from this company's numbers."""
    m = lambda v: money(v, M)
    if uc == "UC1" and M["rec"]:
        X = M["rec"]; dso = X["total"] / X["billed"] * 365 if X["billed"] else 0; t = M["targets"]["dso"]
        if t is None:
            return (f"Keep collections on {m(X['o60'])} overdue 60+ days; DSO {dso:.0f} days (no DSO target set - add one in the rules sheet)." if X["o60"] > 0.5
                    else f"No decision: DSO {dso:.0f} days, nothing overdue 60+ days (no DSO target set).")
        if X["o60"] > 0.5 and dso > t: return f"Approve a collection drive on {m(X['o60'])} overdue 60+ days to bring DSO from {dso:.0f} to the {t:.0f}-day target."
        if X["o60"] > 0.5: return f"Keep collections on {m(X['o60'])} overdue 60+ days; DSO {dso:.0f} days is within target."
        return f"No decision: DSO {dso:.0f} days, nothing overdue 60+ days."
    if uc == "UC2" and M["credit"]:
        C = M["credit"]; p = []
        if len(x): p.append(f"hold or approve {x['party'].nunique()} customer{'s' if x['party'].nunique() != 1 else ''} over their credit limit ({m(float(x['amt'].sum()))} above the limits, open orders included)")
        if C["nolim"]: p.append(f"set limits in Tally for {len(C['nolim'])} customers holding {m(sum(v for _, v in C['nolim']))} with no limit")
        return (p[0][0].upper() + p[0][1:] + ("; " + "; ".join(p[1:]) if len(p) > 1 else "") + ".") if p else "No decision: customers are within their limits."
    if uc == "UC3" and M["dispatch"]:
        X = M["dispatch"]; v = sum(r[2] for r in X["rows"])
        if len(x): return f"Decide on dispatch holds for {x['party'].nunique()} customer{'s' if x['party'].nunique() != 1 else ''} still being supplied while overdue ({m(float(x['amt'].sum()))}); release only against a payment plan."
        return f"Watch: {m(v)} billed in 30 days to {len(X['rows'])} accounts already {X['days']}+ days overdue; no open hold decision."
    if uc == "UC4" and M["dups"]:
        X = M["dups"]; n = sum(p[1] for p in X["patterns"]); v = sum(p[2] for p in X["patterns"])
        return f"Confirm {n} suspected duplicates ({m(v)}) against statements; recover or reverse confirmed ones within 30 days."
    if uc == "UC5" and M["pay"]:
        X = M["pay"]; dpo = X["total"] / X["purch"] * 365 if X["purch"] else 0
        lead = (f"{len(x)} open item{'s' if len(x) != 1 else ''} ({m(float(x['amt'].sum()))}): " + "; ".join(sorted(set(str(t).split(':')[0] for t in x['party'])))[:80] + ". ") if len(x) else ""
        if X["early_n"]: return lead + f"{X['early_n']} invoices ({m(X['early_v'])}) were paid before the due date in 90 days (DPO {dpo:.0f} days). Paid early: consider asking those suppliers for a discount."
        return lead + f"No payments before the due date in 90 days (DPO {dpo:.0f} days)."
    if len(x) and uc in PLUG_DECISION: return PLUG_DECISION[uc].format(n=len(x), v=m(float(x["amt"].sum())), p=x["party"].nunique())
    return f"Review {len(x)} open items in the Action Hub." if len(x) else "No decision needed."

PLUG_DECISION = {"UC6": "Approve follow-ups to {p} suppliers for {v} GST credit not matching GSTR-2B; keep that GST on hold in payments until it reflects.",
                 "UC7": "Hold {n} supplier bills ({v} above the PO / goods received) and approve the debit-note requests.",
                 "UC8": "Have {n} invoices ({v}) corrected before they are sent or chased - customers reject them as they stand."}


def recalc(path):
    """Fill formula results with LibreOffice when it is installed (Excel recalculates on open anyway)."""
    rc = os.path.join(os.path.dirname(__file__), "xlsx_recalc", "recalc.py")
    if not os.path.exists(rc): return None
    import subprocess
    try:
        out = subprocess.run([sys.executable, rc, path, "60"], capture_output=True, text=True, timeout=120, cwd=os.path.dirname(rc))
        return json.loads(out.stdout or "{}")
    except Exception as e:
        return {"error": str(e)}

def to_pdf(xlsx_path, pdf_path):
    """Print the workbook to PDF with LibreOffice (same layout as the Excel). Returns True on success."""
    import subprocess, tempfile, shutil
    out = tempfile.mkdtemp()
    try:
        subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", out, xlsx_path], capture_output=True, timeout=120)
        src = os.path.join(out, os.path.splitext(os.path.basename(xlsx_path))[0] + ".pdf")
        if not os.path.exists(src): return False
        shutil.move(src, pdf_path); return True
    except Exception:
        return False
    finally:
        shutil.rmtree(out, ignore_errors=True)

if __name__ == "__main__":
    cid = sys.argv[1]; per = sys.argv[2] if len(sys.argv) > 2 else "monthly"; out = sys.argv[3] if len(sys.argv) > 3 else None
    G = None
    if per in ("daily", "weekly"):
        import generate_mis; G = generate_mis.gather(cid, per)
    p, sheets, om = build(cid, per, out, G); print(p); print("sheets:", sheets); print("left out:", om)
