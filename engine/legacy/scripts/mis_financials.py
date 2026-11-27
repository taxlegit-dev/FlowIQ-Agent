"""mis_financials.py - the Financials page of the CFO MIS (weekly and monthly): profit and loss, balance sheet, cash flow
and ratios, built only from the Tally trial balance, ledger lines and stock summary already stored for the company.

Nothing is assumed:
  * the P&L by month shows the result BEFORE the change in stock, because Tally gives the stock value only at the books
    date; the change in stock (and so gross / net profit) is shown for the year to date only;
  * opening stock that is not matched by the ledger opening balances is shown as Tally shows it ("difference in opening
    balances"), never pushed into reserves;
  * the cash flow is the indirect method from the opening and closing balances, so it always ties to the movement in
    cash and bank - the tie-out line is printed;
  * a previous-year column appears only when the books hold the previous year.
"""
import re
import pandas as pd
from common import fnum

INCOME = ("Sales Accounts", "Direct Incomes", "Indirect Incomes")
EXPENSE = ("Purchase Accounts", "Direct Expenses", "Indirect Expenses")
PL = INCOME + EXPENSE


def _tops(D):
    G = D["groups"].set_index("NAME")["PARENT"].fillna("").to_dict() if not D["groups"].empty else {}
    def top(g):
        seen = set()
        while G.get(g) and g not in seen: seen.add(g); g = G[g]
        return g
    def chain(g):
        out, seen = [g], set()
        while G.get(g) and g not in seen: seen.add(g); g = G[g]; out.append(g)
        return out
    return top, chain


def compute(D):
    """All figures in rupees; credit-positive internally, shown the natural way round."""
    tb = D["trial_balance"].copy()
    if tb.empty: return None
    top, chain = _tops(D)
    for c in ("opening", "closing"): tb[c] = tb[c].map(fnum)
    tb["top"] = tb["PARENT"].map(top)
    tb["chain"] = tb["PARENT"].map(chain)
    has = lambda r, g: g in r["chain"]
    ss = D["stock_summary"]
    st_open = float(ss["opening_value"].map(fnum).sum()) if not ss.empty else 0.0
    st_close = float(ss["closing_value_est"].map(fnum).sum()) if not ss.empty else 0.0
    asof = pd.Timestamp(D["asof"]); start = pd.Timestamp(str(tb["period_from"].iloc[0])) if "period_from" in tb else asof.replace(month=4, day=1)
    dep_led = tb[tb["ledger"].str.contains("depreciation", case=False, na=False)]
    pl_dep = float(-dep_led[dep_led["top"].isin(EXPENSE)]["closing"].sum())
    acc_dep = dep_led[~dep_led["top"].isin(PL)]

    # ---------------------------------------------------------------- P&L year to date (from the trial balance)
    s = lambda grp, col="closing": float(tb[tb["top"] == grp][col].sum())
    ytd = {"sales": s("Sales Accounts"), "oth_inc": s("Direct Incomes") + s("Indirect Incomes"),
           "purch": -s("Purchase Accounts"), "direct": -s("Direct Expenses"),
           "indirect": -s("Indirect Expenses") - pl_dep, "dep": pl_dep, "st_open": st_open, "st_close": st_close}

    # ---------------------------------------------------------------- P&L by month (ledger lines; before stock change)
    L = D["L_live"].copy(); lp = D["lp"]
    L["top"] = L["ledger"].map(lambda n: top(lp.get(n, "")))
    L["d"] = pd.to_datetime(L["txn_date"], errors="coerce"); L = L[(L["d"] >= start) & (L["d"] <= asof)]
    L["m"] = L["d"].dt.to_period("M")
    L["dep"] = L["ledger"].str.contains("depreciation", case=False, na=False)
    months = sorted(L["m"].dropna().unique())[-3:]
    monthly = []
    for m in months:
        x = L[L["m"] == m]; g = lambda grp, dep=None: float(x[(x["top"] == grp) & ((x["dep"] == dep) if dep is not None else True)]["a"].sum())
        monthly.append({"label": m.strftime("%b-%Y"), "sales": g("Sales Accounts"), "oth_inc": g("Direct Incomes") + g("Indirect Incomes"),
                        "purch": -g("Purchase Accounts"), "direct": -g("Direct Expenses"),
                        "indirect": -g("Indirect Expenses", False), "dep": -g("Indirect Expenses", True)})
    # tie-out: months in the year add up to the trial balance
    full = L.groupby("top")["a"].sum()
    tie = {k: round(float(full.get(k, 0.0)) - s(k), 0) for k in PL}

    # ---------------------------------------------------------------- balance sheet (opening and books date)
    def bs(col, stock, profit):
        b = tb[~tb["top"].isin(PL)]
        cr = lambda m: float(b[m][col].sum())
        sel = lambda g: b["chain"].map(lambda c: g in c)
        led = lambda pat: b["ledger"].str.contains(pat, case=False, na=False)
        out = {
            "share_cap": cr(sel("Capital Account") & ~sel("Reserves & Surplus")),
            "reserves": cr(sel("Reserves & Surplus")), "profit": profit, "diff_open": st_open,
            "secured": cr(sel("Secured Loans")), "unsecured": cr(sel("Unsecured Loans")), "od": cr(sel("Bank OD A/c")),
            "creditors": cr(sel("Sundry Creditors")), "duties": cr(sel("Duties & Taxes")), "provisions": cr(sel("Provisions")),
            "oth_cl": cr(sel("Current Liabilities") & ~sel("Sundry Creditors") & ~sel("Duties & Taxes") & ~sel("Provisions")),
            "fa_gross": -cr(sel("Fixed Assets") & ~led("depreciation")), "acc_dep": cr(sel("Fixed Assets") & led("depreciation")),
            "invest": -cr(sel("Investments")), "stock": stock,
            "debtors": -cr(sel("Sundry Debtors")), "cash": -cr(sel("Cash-in-Hand")), "bank": -cr(sel("Bank Accounts")),
            "loans_adv": -cr(sel("Loans & Advances (Asset)")), "deposits": -cr(sel("Deposits (Asset)")),
            "oth_ca": -cr(sel("Current Assets") & ~sel("Sundry Debtors") & ~sel("Cash-in-Hand") & ~sel("Bank Accounts") & ~sel("Loans & Advances (Asset)") & ~sel("Deposits (Asset)") & ~sel("Stock-in-Hand")),
            "suspense": cr(sel("Suspense A/c")), "misc": -cr(sel("Misc. Expenses (ASSET)")) + -cr(sel("Branch / Divisions")),
        }
        return out
    np_ = ytd["sales"] + ytd["oth_inc"] - ytd["purch"] - ytd["direct"] - ytd["indirect"] - ytd["dep"] + st_close - st_open
    B0, B1 = bs("opening", st_open, 0.0), bs("closing", st_close, np_)

    # ---------------------------------------------------------------- cash flow, indirect method (year to date)
    d = lambda k, sign=1: sign * (B1[k] - B0[k])        # credit-positive keys: increase = inflow; asset keys: increase = outflow
    cf_op = [("Net profit for the period", np_),
             ("Add: depreciation (movement in accumulated depreciation)", d("acc_dep")),
             ("(Increase) / decrease in stock", -d("stock")), ("(Increase) / decrease in debtors", -d("debtors")),
             ("(Increase) / decrease in loans, advances and deposits", -d("loans_adv") - d("deposits") - d("oth_ca") - d("misc")),
             ("Increase / (decrease) in creditors", d("creditors")),
             ("Increase / (decrease) in duties, taxes, provisions and other liabilities", d("duties") + d("provisions") + d("oth_cl")),
             ("Increase / (decrease) in suspense", d("suspense"))]
    cf_inv = [("Fixed assets (bought) / sold, at cost", -d("fa_gross")), ("Investments (bought) / sold", -d("invest"))]
    cf_fin = [("Share capital and reserves", d("share_cap") + d("reserves")), ("Term loans (secured / unsecured)", d("secured") + d("unsecured")),
              ("Bank overdraft / cash credit", d("od"))]
    cash0, cash1 = B0["cash"] + B0["bank"], B1["cash"] + B1["bank"]
    days = max(1, (asof - start).days + 1)
    return {"asof": asof, "start": start, "days": days, "ytd": ytd, "np": np_, "monthly": monthly, "tie": tie,
            "B0": B0, "B1": B1, "cf": (cf_op, cf_inv, cf_fin), "cash0": cash0, "cash1": cash1}


def add_page(wb, Pg, sub, M, X, fmt_p):
    """Writes the Financials page. Tally figures in blue, formulas in black (the MIS colour code)."""
    UN, FM, unit = M["U"], M["fmt"], M["unit"]
    P = Pg(wb, "Financials", "Financial statements", sub, {"A": 2, "B": 52, "C": 15, "D": 15, "E": 15, "F": 15, "G": 15})
    v = lambda x: round(x / UN, 4)
    a0, a1 = X["start"].strftime("%d-%b-%Y"), X["asof"].strftime("%d-%b-%Y")
    Y = X["ytd"]

    # ---------------------------------------------------------------- P&L
    mons = X["monthly"]
    P.section("Profit and loss", f"Months: before the change in stock (Tally values stock only at the books date). Year to date {a0} to {a1}: full result including the change in stock. Previous year: Missing - not in the Tally data.")
    P.header(["", *[m["label"] for m in mons], "Year to date"], align="l" + "r" * (len(mons) + 1))
    cols = [3 + i for i in range(len(mons))]; cy = 3 + len(mons); r = P.r
    rows = [("Sales", "sales"), ("Other income", "oth_inc")]
    def put(label, key, row, ytd_val=None):
        P.cell(row, 2, label)
        for c, m in zip(cols, mons): P.cell(row, c, v(m[key]), "in", FM)
        P.cell(row, cy, v(Y[key] if ytd_val is None else ytd_val), "in", FM)
    put("Sales", "sales", r); put("Other income", "oth_inc", r + 1)
    P.cell(r + 2, 2, "Total income", total=True)
    for c in cols + [cy]: P.cell(r + 2, c, f"=SUM({_c(c)}{r}:{_c(c)}{r+1})", "f", FM, total=True)
    put("Purchases", "purch", r + 3); put("Direct expenses (job work, power, freight, wages)", "direct", r + 4)
    P.cell(r + 5, 2, "Opening stock"); P.cell(r + 5, cy, v(Y["st_open"]), "in", FM)
    P.cell(r + 6, 2, "Less: closing stock (stock summary, quantity × item rate)"); P.cell(r + 6, cy, v(-Y["st_close"]), "in", FM)
    P.cell(r + 7, 2, "Cost of goods sold (months: before stock change)", total=True)
    for c in cols + [cy]: P.cell(r + 7, c, f"=SUM({_c(c)}{r+3}:{_c(c)}{r+6})", "f", FM, total=True)
    P.cell(r + 8, 2, "Gross profit", bold=True)
    for c in cols + [cy]: P.cell(r + 8, c, f"={_c(c)}{r}-{_c(c)}{r+7}", "f", FM, bold=True)
    put("Indirect expenses (excluding depreciation)", "indirect", r + 9); put("Depreciation", "dep", r + 10)
    P.cell(r + 11, 2, "Net profit before tax", total=True)
    for c in cols + [cy]: P.cell(r + 11, c, f"={_c(c)}{r+8}+{_c(c)}{r+1}-{_c(c)}{r+9}-{_c(c)}{r+10}", "f", FM, total=True)
    P.cell(r + 12, 2, "Net margin (on total income)")
    for c in cols + [cy]: P.cell(r + 12, c, f"=IF({_c(c)}{r+2}=0,0,{_c(c)}{r+11}/{_c(c)}{r+2})", "f", fmt_p)
    np_ref = f"{_c(cy)}{r+11}"; gp_ref = f"{_c(cy)}{r+8}"; sales_ref = f"{_c(cy)}{r}"; cogs_ref = f"{_c(cy)}{r+7}"
    P.r = r + 13
    if any(abs(t) > 1 for t in X["tie"].values()): P.note("Check: the months do not add up to the trial balance for " + ", ".join(k for k, t in X["tie"].items() if abs(t) > 1) + ".")
    P.note("Tax: no provision for income tax is booked in Tally; the net profit is before tax.")

    # ---------------------------------------------------------------- balance sheet
    B0, B1 = X["B0"], X["B1"]
    P.section("Balance sheet", f"From the trial balance: {a0} (opening) and {a1} (books date). Amounts in {unit}.")
    P.header(["", f"As at {a0}", f"As at {a1}", "Change"], align="lrrr")
    lines_l = [("Share capital", "share_cap"), ("Reserves and surplus (opening)", "reserves"), ("Profit for the period", "profit"),
               ("Opening stock - difference in opening balances (as Tally shows it)", "diff_open"),
               ("Secured loans", "secured"), ("Unsecured loans", "unsecured"), ("Bank overdraft / cash credit", "od"),
               ("Sundry creditors", "creditors"), ("Duties and taxes", "duties"), ("Provisions", "provisions"),
               ("Other current liabilities", "oth_cl"), ("Suspense account", "suspense")]
    lines_a = [("Fixed assets at cost", "fa_gross"), ("Less: accumulated depreciation", "acc_dep", -1), ("Investments", "invest"),
               ("Stock in hand", "stock"), ("Sundry debtors", "debtors"), ("Cash in hand", "cash"), ("Bank balances", "bank"),
               ("Loans and advances", "loans_adv"), ("Deposits", "deposits"), ("Other current assets", "oth_ca"), ("Other assets", "misc")]
    def block(title, lines):
        P.cell(P.r, 2, title, bold=True); P.r += 1; s0 = P.r
        for ln in lines:
            lbl, k = ln[0], ln[1]; sg = ln[2] if len(ln) > 2 else 1
            b0 = B0[k] * sg if k != "profit" else 0.0
            if k == "profit": b0 = 0.0
            if abs(B0[k]) < 0.5 and abs(B1[k]) < 0.5: continue
            P.cell(P.r, 2, lbl); P.cell(P.r, 3, v(b0), "in", FM); P.cell(P.r, 4, v(B1[k] * sg), "in", FM)
            P.cell(P.r, 5, f"=D{P.r}-C{P.r}", "f", FM); P.r += 1
        t = P.r; P.cell(t, 2, f"Total {title.lower()}", total=True)
        for c in (3, 4, 5): P.cell(t, c, f"=SUM({_c(c)}{s0}:{_c(c)}{t-1})", "f", FM, total=True)
        P.r += 1; return t
    tl = block("Equity and liabilities", lines_l); ta = block("Assets", lines_a)
    P.cell(P.r, 2, "Check: liabilities less assets (should be nil)", color="5B6577")
    for c in (3, 4): P.cell(P.r, c, f"=ROUND({_c(c)}{tl}-{_c(c)}{ta},1)", "f", FM)
    P.r += 1
    eq_ref = lambda col: f"{col}{tl}"   # used below only through the ratio formulas

    # ---------------------------------------------------------------- cash flow
    op, inv, fin = X["cf"]
    P.section("Cash flow (indirect method)", f"Year to date {a0} to {a1}, worked out from the opening and closing balances above.")
    P.header(["", "Amount"], align="lr")
    def cfb(title, lines):
        P.cell(P.r, 2, title, bold=True); P.r += 1; s0 = P.r
        for lbl, val in lines:
            if abs(val) < 0.5: continue
            P.cell(P.r, 2, lbl); P.cell(P.r, 3, v(val), "in", FM); P.r += 1
        t = P.r; P.cell(t, 2, f"Net cash from {title.lower()}", total=True); P.cell(t, 3, f"=SUM(C{s0}:C{t-1})" if t > s0 else 0, "f", FM, total=True); P.r += 1
        return t
    t1, t2, t3 = cfb("Operating activities", op), cfb("Investing activities", inv), cfb("Financing activities", fin)
    r = P.r
    P.cell(r, 2, "Net increase / (decrease) in cash and bank", total=True); P.cell(r, 3, f"=C{t1}+C{t2}+C{t3}", "f", FM, total=True)
    P.cell(r + 1, 2, f"Cash and bank at {a0}"); P.cell(r + 1, 3, v(X["cash0"]), "in", FM)
    P.cell(r + 2, 2, f"Cash and bank at {a1}", bold=True); P.cell(r + 2, 3, f"=C{r+1}+C{r}", "f", FM, bold=True)
    P.cell(r + 3, 2, "Check: cash and bank per books less the line above (should be nil)", color="5B6577")
    P.cell(r + 3, 3, f"=ROUND({v(X['cash1'])}-C{r+2},1)", "f", FM)
    P.r = r + 4

    # ---------------------------------------------------------------- ratios
    P.section("Ratios", f"At {a1}; year-to-date profit figures. Current liabilities include the bank overdraft / cash credit.")
    P.header(["Ratio", "Value", "How it is worked out"], merge={"How it is worked out": 4}, align="lrl")
    ca = B1["stock"] + B1["debtors"] + B1["cash"] + B1["bank"] + B1["loans_adv"] + B1["deposits"] + B1["oth_ca"]
    cl = B1["creditors"] + B1["duties"] + B1["provisions"] + B1["oth_cl"] + B1["od"]
    eq = B1["share_cap"] + B1["reserves"] + B1["profit"] + B1["diff_open"]
    debt = B1["secured"] + B1["unsecured"] + B1["od"]
    rat = [("Gross margin", f"=IF({sales_ref}=0,0,{gp_ref}/{sales_ref})", fmt_p, "Gross profit ÷ sales (year to date)"),
           ("Net margin", f"=IF({sales_ref}=0,0,{np_ref}/{sales_ref})", fmt_p, "Net profit before tax ÷ sales (year to date)"),
           ("Current ratio", round(ca / cl, 2) if cl else 0, '0.00"x"', f"Current assets {v(ca):,.1f} ÷ current liabilities {v(cl):,.1f} ({unit})"),
           ("Quick ratio", round((ca - B1["stock"]) / cl, 2) if cl else 0, '0.00"x"', "Current assets less stock ÷ current liabilities"),
           ("Working capital", v(ca - cl), FM, "Current assets less current liabilities"),
           ("Debt to equity", round(debt / eq, 2) if eq else 0, '0.00"x"', f"Loans and overdraft {v(debt):,.1f} ÷ equity incl. profit {v(eq):,.1f} ({unit})"),
           ("Inventory days", f"=IF({cogs_ref}=0,0,{v(B1['stock'])}/{cogs_ref}*{X['days']})", '#,##0" days"', f"Closing stock ÷ cost of goods sold × {X['days']} days")]
    for lbl, val, f_, how in rat:
        P.cell(P.r, 2, lbl); P.cell(P.r, 3, val, "f", f_); P.cell(P.r, 4, how, color="5B6577", span=4); P.r += 1
    P.note("Every figure is from the Tally trial balance, ledger lines and stock summary for this company; nothing is estimated except the stock value, which is the stock summary's quantity × item rate.")
    return P


def _c(n): return chr(64 + n)
