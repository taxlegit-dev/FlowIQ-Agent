"""FlowIQ financials export.
Rebuilds, for every company folder, the P&L (revenue to profit before tax), the funding and asset heads of the
balance sheet, a monthly P&L and the expense breakdown, from companies/<company>/data (ledger masters + voucher lines).
Read-only. Generic: it walks Tally's own group tree, so it works for any company that FlowIQ mirrors.
Usage: python gen_financials.py <companies_dir> <output.json>
"""
import pandas as pd, glob, os, sys, json, re, datetime

PL = {"Sales Accounts": "revenue", "Direct Incomes": "direct_income", "Purchase Accounts": "purchases",
      "Direct Expenses": "direct_exp", "Indirect Expenses": "indirect", "Indirect Incomes": "other_income"}


def classify(name, primary):
    n = str(name).lower()
    if primary != "Indirect Expenses":
        return PL.get(primary)
    if re.search(r"depreciat|amortis|amortiz", n):
        return "depreciation"
    if re.search(r"interest|finance cost|loan processing", n):
        return "interest"
    return "opex"


def read_all(pattern):
    files = glob.glob(pattern)
    return pd.concat([pd.read_csv(f, dtype=str) for f in files]) if files else None


def company(d):
    L = pd.read_csv(f"{d}/masters/ledgers.csv", dtype=str); L = L[L.is_active.astype(str) != "False"]
    G = pd.read_csv(f"{d}/masters/groups.csv", dtype=str); G = G[G.is_active.astype(str) != "False"]
    parent = dict(zip(G.NAME, G.PARENT.fillna("")))

    def chain(g):
        c = [g]
        while parent.get(c[-1], "") and len(c) < 25:
            c.append(parent[c[-1]])
        return c

    V = read_all(f"{d}/transactions/*/*/vouchers.csv"); VL = read_all(f"{d}/transactions/*/*/voucher_lines.csv")
    if V is None or VL is None:
        return None
    V = V[(V.is_active.astype(str) != "False") & (V.is_cancelled.astype(str) != "True") & (V.is_optional.astype(str) != "True")].drop_duplicates("voucher_key")
    VL = VL[(VL.is_active.astype(str) != "False") & VL.voucher_key.isin(V.voucher_key)].drop_duplicates("line_key")
    VL["amt"] = pd.to_numeric(VL.amount, errors="coerce").fillna(0)          # Tally sign: debit negative, credit positive
    obcol = "BOOKS_OPENINGBALANCE" if "BOOKS_OPENINGBALANCE" in L.columns else "OPENINGBALANCE"
    ob = pd.to_numeric(L.set_index("NAME")[obcol], errors="coerce").fillna(0)
    led = pd.DataFrame({"open": ob}).join(VL.groupby("ledger").amt.sum().rename("mov"), how="outer").fillna(0)
    led["close"] = led.open + led.mov
    grp = dict(zip(L.NAME, L.PARENT))
    led["group"] = [grp.get(n, "") or "" for n in led.index]
    ch = {n: (chain(g) if g else []) for n, g in led.group.items()}
    led["primary"] = [ch[n][-1] if ch[n] else "" for n in led.index]
    led["cls"] = [classify(n, p) for n, p in zip(led.index, led.primary)]
    has = lambda name: [name in ch[n] for n in led.index]
    sub = lambda name, col="close": float(-led[has(name)][col].sum())      # assets positive, liabilities negative

    P = {k: float(led[led.cls == k].mov.sum()) for k in ["revenue", "direct_income", "purchases", "direct_exp", "depreciation", "interest", "opex", "other_income"]}
    rev = P["revenue"] + P["direct_income"]; direct = -(P["purchases"] + P["direct_exp"]); gp = rev - direct
    opex, dep, intr, oth = -P["opex"], -P["depreciation"], -P["interest"], P["other_income"]
    ebitda = gp + oth - opex
    pl = {"revenue": rev, "purchases": -P["purchases"], "direct_expenses": -P["direct_exp"], "direct_costs": direct,
          "gross_profit_before_stock": gp, "operating_expenses": opex, "other_income": oth, "ebitda": ebitda,
          "depreciation": dep, "ebit": ebitda - dep, "interest": intr, "pbt_before_stock": ebitda - dep - intr}
    stock = any(has("Stock-in-Hand"))
    bs = {"cash_bank": sub("Bank Accounts") + sub("Cash-in-Hand"), "cash_bank_open": sub("Bank Accounts", "open") + sub("Cash-in-Hand", "open"),
          "bank_od": -sub("Bank OD A/c"), "secured_loans": -sub("Secured Loans"), "unsecured_loans": -sub("Unsecured Loans"),
          "loans_total": -sub("Loans (Liability)"), "loans_total_open": -sub("Loans (Liability)", "open"),
          "fixed_assets_net": sub("Fixed Assets"), "fixed_assets_net_open": sub("Fixed Assets", "open"),
          "capital": -sub("Capital Account"), "receivables": sub("Sundry Debtors"), "payables": -sub("Sundry Creditors"),
          "stock": sub("Stock-in-Hand") if stock else None}

    VL["cls"] = VL.ledger.map(led.cls); VL["period"] = VL.txn_date.str[:7]
    m = VL[VL.cls.notna()].pivot_table(index="period", columns="cls", values="amt", aggfunc="sum").fillna(0)
    monthly = []
    for per, r in m.sort_index().iterrows():
        g = lambda k: float(r.get(k, 0))
        mrev = g("revenue") + g("direct_income"); mdir = -(g("purchases") + g("direct_exp")); mgp = mrev - mdir
        meb = mgp + g("other_income") + g("opex")
        monthly.append({"period": per, "revenue": mrev, "direct_costs": mdir, "gross_profit_before_stock": mgp,
                        "operating_expenses": -g("opex"), "other_income": g("other_income"), "ebitda": meb,
                        "depreciation": -g("depreciation"), "interest": -g("interest"),
                        "pbt_before_stock": meb + g("depreciation") + g("interest")})
    exp = led[led.cls.isin(["opex", "depreciation", "interest", "direct_exp"])]
    expenses = [{"ledger": n, "group": r.group, "class": r.cls, "amount": float(-r.mov)}
                for n, r in exp.sort_values("mov").iterrows() if abs(r.mov) > 0.5]
    return {"pl": pl, "bs": bs, "monthly": monthly, "expenses": expenses,
            "checks": {"vouchers": int(len(V)), "from": str(V.txn_date.min()), "to": str(V.txn_date.max()), "ledgers": int(len(led)),
                       "unmapped_ledgers": int((led.group == "").sum()), "opening_difference": float(led.open.sum()),
                       "closing_difference": float(led.close.sum()), "has_stock_ledgers": stock}}


def main(root, dest):
    out = {"generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
           "source": "companies/<company>/data (Tally mirror: ledger masters + voucher lines)", "companies": {}}
    for co in sorted(os.listdir(root)):
        d = os.path.join(root, co, "data")
        if not os.path.isdir(os.path.join(d, "masters")):
            continue
        try:
            r = company(d)
            if r:
                out["companies"][co] = r
        except Exception as e:                       # one broken company never stops the others
            out["companies"][co] = {"error": str(e)[:300]}
    with open(dest, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    return out


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "companies", sys.argv[2] if len(sys.argv) > 2 else "financials.json")
