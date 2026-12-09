"""
UC63 - Society funds and fixed deposits (housing society). Code is needed: fund collections are traced month by month to the fund
bank account, and FDs from maturity to reinvestment.

sf_not_transferred   sinking-fund part of the bills (credit on the contribution ledger) by month vs contra transfers into the
                     sinking-fund bank ledger for that month, due by sf_transfer_day of the next month
capex_in_repairs     a repair bill of capex_min_rs or more for a replacement / overhaul, approved by a resolution that says it is
                     to be met from the sinking fund, booked to a repairs (revenue) ledger
fd_idle              FD matured and the next FD for the same fund started later: idle days x the new FD's rate
fd_interest_accrual  FDs running at the reporting date: interest accrued this year with no accrual entry on an FD-interest ledger
Data: Tally; registers fd_register, mc_minutes.
"""
import re, collections
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC63"
WHY = "fund not segregated / idle"
LABEL = "Funds"


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID); asof = S["asof"]; fy0 = S["fy0"]
    L = D["L_live"]; v = D["live"].drop_duplicates("voucher_key").set_index("voucher_key"); vno = S["vno"]
    banks = [l for l, g in D["lp"].items() if g == "Bank Accounts"]
    # sinking fund transfers
    contrib = [l for l in D["lp"] if re.search(U.get("sf_contribution_regex", r"(?i)sinking fund (contribution|collection)"), l)]
    sfb = [b for b in banks if re.search(r"(?i)sinking", b)]
    if contrib and sfb:
        col = L[L["ledger"].isin(contrib)].copy(); col["m"] = col["d"].dt.strftime("%Y-%m")
        by_m = col.groupby("m")["a"].sum().to_dict()                          # credit + = collected
        tr = collections.defaultdict(float)
        for r in L[L["ledger"].isin(sfb) & (L["a"] < 0) & (L["BASETYPE"] == "Contra")].itertuples():
            nar = str(v.at[r.voucher_key, "NARRATION"]) if r.voucher_key in v.index else ""
            mm = re.search(r"(?i)\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[-\s']+(20\d\d)", nar)
            k = Y.mkey(f"{mm.group(1)}-{mm.group(2)}") if mm else (r.d - pd.offsets.MonthBegin(1)).strftime("%Y-%m")
            tr[k] += -r.a
        day = int(U.get("sf_transfer_day", 15)); short = []
        for m in sorted(by_m):
            due = (pd.Timestamp(m + "-01") + pd.offsets.MonthBegin(1)).replace(day=day)
            if due < asof and by_m[m] - tr[m] > 1: short.append((m, by_m[m], tr[m], by_m[m] - tr[m]))
        if short:
            a = round(sum(x[3] for x in short), 2)
            Y.add(F, ctx, ID, "sf_not_transferred", f"Sinking fund ₹{inr(a)} collected {short[0][0]} to {short[-1][0]} not moved to the sinking-fund account", a, a,
                  "Fund collected in the maintenance account and used for running expenses", f"Bye-laws: transfer by the {day}th of the next month. Collections on {', '.join(contrib)} vs transfers into {sfb[0]}.",
                  "Tally", "Transfer the shortfall to the sinking-fund account now; set a monthly standing instruction", "sf", party="Sinking fund", severity="high",
                  risk="control_violation", cols=["Month", "Collected ₹", "Transferred ₹", "Short ₹"], rows=[[m, inr(c_), inr(t), inr(s)] for m, c_, t, s in short])
    elif contrib and not sfb:
        F.status[f"{ID}_review"] = "Missing: no bank ledger named for the sinking fund - transfers not checked"
    # capital replacement booked to repairs
    R = Y.resolutions(ctx); mn = float(U.get("capex_min_rs", 100000)); rpat = S["C"]["resolution_pattern"]
    rep = [l for l in D["lp"] if re.search(r"(?i)repair", l) and D["lp"][l] in ("Indirect Expenses", "Direct Expenses")]
    for r in L[L["ledger"].isin(rep) & (L["a"] <= -mn)].itertuples():
        nar = str(v.at[r.voucher_key, "NARRATION"]) if r.voucher_key in v.index else ""
        if not re.search(r"(?i)replac|overhaul|\bnew\b|rope", nar): continue
        refs = re.findall(rpat, nar); res = [x for x in (R or []) if x["no"] in refs]
        sf = any(re.search(r"(?i)sinking", x["text"]) for x in res)
        if not sf: continue
        Y.add(F, ctx, ID, "capex_in_repairs", f"₹{inr(-r.a)} {nar.split(' as per')[0][:70]} booked to {r.ledger} - to be met from the sinking fund", -r.a, 0.0,
              "Approved from the sinking fund, booked as a running expense", f"Resolution {res[0]['no']} approved it from the sinking fund; the bill went to a revenue head and was paid from the maintenance account.",
              "Tally + resolutions", f"Reclassify to the sinking fund and transfer ₹{inr(-r.a)} from the sinking-fund account", r.voucher_key, party=str(r.PARTYLEDGERNAME or ""),
              vouchers=vno.get(r.voucher_key, ""), severity="medium", risk="control_violation")
    # FDs
    fd = Y.reg(ctx, "fd_register")
    if fd is None: Y.need(ctx, F, ID, "fixed deposit register (FD no, fund, principal, rate, start, maturity, status)", "fd_register")
    else:
        cn, ch, cp, crt, cs, cm, cst = (Y.c(fd, "fd_no", "fd"), Y.c(fd, "held_for", "fund", "purpose"), Y.c(fd, "principal", "amount"), Y.c(fd, "rate"),
                                        Y.c(fd, "start", "date_of_deposit"), Y.c(fd, "maturity"), Y.c(fd, "status"))
        T = pd.DataFrame({"no": fd[cn], "fund": fd[ch] if ch else "", "p": fd[cp].map(Y.n), "rate": fd[crt].map(Y.n), "s": fd[cs].map(Y.todate), "m": fd[cm].map(Y.todate),
                          "st": fd[cst].astype(str) if cst else ""})
        for r in T.itertuples():
            if pd.isna(r.m) or r.m > asof: continue
            nxt = T[(T["fund"] == r.fund) & (T["s"] > r.m)].sort_values("s")
            if nxt.empty: continue
            n_ = nxt.iloc[0]; days = (n_["s"] - r.m).days
            if days <= 7: continue
            loss = r.p * n_["rate"] / 100 * days / 365
            Y.add(F, ctx, ID, "fd_idle", f"{r.fund} FD {r.no} ₹{inr(r.p)} matured {r.m:%d-%b-%Y}, reinvested only on {n_['s']:%d-%b-%Y} - {days} days idle, ₹{inr(loss)} interest lost",
                  loss, 0.0, "No maturity instruction", f"Lost interest = principal x {n_['rate']}% x {days}/365 (a current account earns nil).", "FD register",
                  "Give auto-renewal instructions or diarise maturities", str(r.no), party=str(r.fund), severity="medium", risk="leakage")
        run = T[(T["s"] <= asof) & (T["m"] > asof)]
        fdi = [l for l in D["lp"] if re.search(r"(?i)interest.*(fixed deposit|fd)|(fd|fixed deposit).*interest|interest accrued", l)]
        acc_done = L[L["ledger"].isin(fdi) & (L["d"] >= fy0) & L["voucher_key"].map(lambda k: bool(re.search(r"(?i)accru", str(v.at[k, "NARRATION"]) if k in v.index else "")))]
        if len(run) and acc_done.empty:
            rows = []; tot = 0.0
            for r in run.itertuples():
                days = (asof - max(r.s, fy0 - pd.Timedelta(days=1))).days; a = r.p * r.rate / 100 * days / 365; tot += a
                rows.append([r.no, r.fund, inr(r.p), f"{r.rate}%", days, inr(a)])
            Y.add(F, ctx, ID, "fd_interest_accrual", f"Interest ₹{inr(tot)} accrued on {len(run)} running FDs this year not booked", tot, 0.0, "Interest booked only on maturity",
                  "Simple accrual at the FD rate from the later of the start date and the year start to the reporting date; no accrual entry on an FD-interest ledger this year.",
                  "FD register + Tally", "Pass the accrual journal (interest accrued on FDs / FD interest income of the fund)", "fd_accrual", party="Fixed deposits",
                  severity="low", risk="control_violation", cols=["FD", "Fund", "Principal ₹", "Rate", "Days", "Accrued ₹"], rows=rows)
    return ""


SPECS = {
    "sf_not_transferred": dict(type="fund_transfer", label="Transfer to sinking fund", to="treasurer", cc=["president"], ask="Transfer the shortfall to the sinking-fund account and set a monthly standing instruction.",
                               responses=["Transferred", "Committee decision recorded"], days=5, closure="A contra into the sinking-fund account for the amount is in Tally"),
    "capex_in_repairs": dict(type="reclass_journal", label="Meet from sinking fund", to="accountant", cc=["treasurer"], ask="Reclassify the bill to the sinking fund and transfer the amount from the sinking-fund account.",
                             responses=["Reclassified and transferred", "Kept as expense - reason recorded"], days=10),
    "fd_idle": dict(type="fd_policy", label="FD maturity instructions", to="treasurer", cc=["president"], ask="Give the bank auto-renewal instructions or diarise every maturity.", responses=["Instructions given", "Noted"], days=30),
    "fd_interest_accrual": dict(type="journal", label="Accrue FD interest", to="accountant", cc=["treasurer"], ask="Pass the FD interest accrual journal for the period.", responses=["Journal passed", "Not needed - reason recorded"], days=10),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["sf_not_transferred"]), LABEL)
