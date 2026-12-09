"""
UC59 - Society electricity: losses, meters, tariff, DISCOM bills (housing society). Code is needed: meter readings, DISCOM bills
and Tally are matched month by month.

grid_loss_above_norm    main incomer kWh vs (flat meters + common-area meters); units above grid_loss_norm_pct valued at the
                        month's DISCOM cost per kWh (bill total less late-payment surcharge / incomer kWh)
meter_bypass            occupied flat (gate / daily-help activity) with under near_zero_kwh in near_zero_months of the last 3
                        months; estimate = similar occupied flats' use - recorded, at the grid tariff
tariff_below_cost       resale grid tariff below the average DISCOM cost per kWh: gap x units sold to flats
late_payment_surcharge  DISCOM bill paid after its due date (surcharge on the next bill)
accrual_missing         DISCOM bill for a month up to the reporting date that is not in Tally
Data: registers meter_incomer, meter_consumption, common_meters, discom_bills, meter_tariff, flat_activity, residents_register,
meter_events; Tally.
"""
import re, collections
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC59"
WHY = "electricity loss / cost"
LABEL = "Electricity"


def _bymonth(df, *names):
    cm = Y.c(df, "billing_month", "month"); cv = Y.c(df, *names)
    if not (cm and cv): return {}
    out = collections.defaultdict(float)
    for m, v in zip(df[cm], df[cv]): out[Y.mkey(m)] += Y.n(v)
    return dict(out)


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID); asof = S["asof"]; am = asof.strftime("%Y-%m")
    inc = Y.need_or(ctx, F, ID, "main incomer and DG meter readings by month", "meter_incomer")
    disc = Y.need_or(ctx, F, ID, "DISCOM bills (bill no, month, due date, paid on, surcharge, total)", "discom_bills")
    cons = Y.reg(ctx, "meter_consumption"); com = Y.reg(ctx, "common_meters")
    cost = {}
    if disc is not None:
        cb, cmn, cbd, cdd, cpo, clp, ctt = (Y.c(disc, "bill_no", "bill"), Y.c(disc, "billing_month", "month"), Y.c(disc, "bill_date"), Y.c(disc, "due_date"),
                                            Y.c(disc, "paid_on", "payment_date"), Y.c(disc, "late_payment", "lps", "surcharge"), Y.c(disc, "total", "amount"))
        DB = pd.DataFrame({"no": disc[cb].astype(str), "m": disc[cmn].map(Y.mkey), "bd": disc[cbd].map(Y.todate), "due": disc[cdd].map(Y.todate),
                           "paid": disc[cpo].map(Y.todate) if cpo else pd.NaT, "lps": disc[clp].map(Y.n) if clp else 0.0, "tot": disc[ctt].map(Y.n)}).sort_values("bd")
        cost = {r.m: r.tot - r.lps for r in DB.itertuples()}
        rows = list(DB.itertuples())
        for i, r in enumerate(rows):
            if pd.isna(r.paid) or pd.isna(r.due) or r.paid <= r.due: continue
            nx = rows[i + 1] if i + 1 < len(rows) else None; lps = nx.lps if nx is not None and nx.lps else r.lps
            if lps <= 0: continue
            Y.add(F, ctx, ID, "late_payment_surcharge", f"Electricity bill {r.m} paid {(r.paid - r.due).days} days late - ₹{inr(lps)} surcharge", lps, lps, "Bill paid after its due date",
                  f"Bill {r.no} due {r.due.date()}, paid {r.paid.date()}; surcharge charged" + (f" on the next bill {nx.no}" if nx is not None and nx.lps else "") + ".",
                  "DISCOM bills", "Set a due-date reminder; pay DISCOM bills from the maintenance account before the due date", r.no,
                  party="Electricity distribution company", vouchers=r.no, severity="medium", risk="leakage",
                  cols=["Bill", "Month", "Due", "Paid", "Surcharge ₹"], rows=[[r.no, r.m, str(r.due.date()), str(r.paid.date()), inr(lps)]])
        txt = " ".join(D["live"]["REFERENCE"].astype(str) + " " + D["live"]["NARRATION"].astype(str))
        f0m = S["fy0"].strftime("%Y-%m")                       # bills of earlier years belong to the closed books
        for r in rows:
            if r.m and f0m <= r.m <= am and r.no not in txt:
                Y.add(F, ctx, ID, "accrual_missing", f"Electricity for {r.m} ₹{inr(r.tot)} not in the books at {asof:%d-%b-%Y} (bill {r.no})", r.tot, 0.0,
                      "Bill received after the period end; no provision made", f"DISCOM bill {r.no} for {r.m}" + (f" dated {r.bd.date()}" if pd.notna(r.bd) else "") +
                      " is not in Tally; the month's expenses are understated.", "DISCOM bills + Tally", "Pass a provision journal for the month", r.no,
                      party="Electricity distribution company", vouchers=r.no, severity="medium", risk="control_violation",
                      cols=["Bill", "Month", "Bill date", "Amount ₹"], rows=[[r.no, r.m, str(r.bd.date()) if pd.notna(r.bd) else "", inr(r.tot)]])
    flats_eb = _bymonth(cons, "eb_units", "grid_units", "units") if cons is not None else {}
    com_eb = _bymonth(com, "eb_units", "grid_units", "units") if com is not None else {}
    if inc is not None and cost:
        grid = _bymonth(inc, "grid_main_incomer_kwh", "grid_main_incomer", "grid", "incomer")
        if not flats_eb: flats_eb = _bymonth(inc, "flats_eb", "flat_eb")
        if not com_eb: com_eb = _bymonth(inc, "common_eb")
        if not flats_eb: Y.need(ctx, F, ID, "prepaid / sub-meter consumption by flat and month", "meter_consumption")
        norm = float(U.get("grid_loss_norm_pct", 3)) / 100; rows = []; exu = exr = 0.0; first = ""
        for m in sorted(grid):
            g = grid[m]
            if not g or m not in cost or m not in flats_eb: continue
            acc = flats_eb[m] + com_eb.get(m, 0.0); loss = (g - acc) / g; per = cost[m] / g
            e = max(0.0, g * (loss - norm)); exu += e; exr += e * per
            if e > 0 and not first: first = m
            rows.append([m, inr(g), inr(acc), f"{loss * 100:.2f}%", inr(e), inr(e * per)])
        if exr > 0:
            ev = Y.reg(ctx, "meter_events"); nt = 0
            if ev is not None:
                fe, ee = Y.c(ev, "flat"), Y.c(ev, "event")
                nt = ev[ev[ee].astype(str).str.contains(r"(?i)tamper|bypass|cover|magnet")][fe].nunique() if fe and ee else 0
            Y.add(F, ctx, ID, "grid_loss_above_norm", f"Electricity units unaccounted above the {norm * 100:.0f}% norm since {first}: {inr(exu)} kWh worth ₹{inr(exr)}", exr, exr,
                  "Meter bypass in flats or an unmetered connection", f"Main incomer vs flat and common-area meters; excess over the technical-loss norm valued at the month's DISCOM cost per kWh."
                  + (f" Meter event log: {nt} meters with tamper / bypass events." if nt else ""), "Prepaid meters + DISCOM bills", "Investigate the loss: inspect meters with tamper events and common-area tapping",
                  "grid", party="Grid supply", severity="high", risk="leakage", cols=["Month", "Grid in kWh", "Metered kWh", "Loss", "Excess kWh", "Excess ₹"], rows=rows)
    # meters near zero in occupied flats
    if cons is not None:
        cm, cf, cu = Y.c(cons, "billing_month", "month"), Y.c(cons, "flat"), Y.c(cons, "eb_units", "grid_units", "units")
        C = collections.defaultdict(dict)
        for m, f_, u in zip(cons[cm], cons[cf], cons[cu]): C[Y.fk(f_)][Y.mkey(m)] = C[Y.fk(f_)].get(Y.mkey(m), 0.0) + Y.n(u)
        months = sorted({m for d_ in C.values() for m in d_ if m <= am})[-3:]
        act = Y.reg(ctx, "flat_activity"); res = Y.reg(ctx, "residents_register")
        if act is None: Y.need(ctx, F, ID, "flat activity (gate entries, daily help) by month", "flat_activity")
        else:
            af, am_, ao, ag, ah = Y.c(act, "flat"), Y.c(act, "month"), Y.c(act, "occupancy"), Y.c(act, "gate_entries", "visitor"), Y.c(act, "daily_help")
            A = collections.defaultdict(lambda: [0.0, ""])
            for _, r in act.iterrows():
                if Y.mkey(r[am_]) in months:
                    k = Y.fk(r[af]); A[k][0] += (Y.n(r[ag]) if ag else 0) + (Y.n(r[ah]) if ah else 0); A[k][1] = str(r[ao]) if ao else A[k][1]
            typ = {}
            if res is not None:
                rf, rt, ro = Y.c(res, "flat"), Y.c(res, "flat_type", "type"), Y.c(res, "occupancy")
                typ = {Y.fk(a): str(b) for a, b in zip(res[rf], res[rt])} if rt else {}
                for a, b in (zip(res[rf], res[ro]) if ro else []):
                    if not A[Y.fk(a)][1]: A[Y.fk(a)][1] = str(b)
            ev = Y.reg(ctx, "meter_events"); tamp = collections.defaultdict(list)
            if ev is not None:
                fe, ee = Y.c(ev, "flat"), Y.c(ev, "event")
                for a, b in zip(ev[fe], ev[ee]):
                    if re.search(r"(?i)tamper|bypass|cover|magnet", str(b)): tamp[Y.fk(a)].append(str(b))
            occ = lambda k: not re.match(r"(?i)vacant|locked|unsold", A[k][1] or "")
            tar = Y.reg(ctx, "meter_tariff"); rate = 0.0
            if tar is not None:
                tf, te = Y.c(tar, "effective_from", "from", "date"), Y.c(tar, "eb_rate", "grid_rate", "rate")
                t = tar.assign(_d=tar[tf].map(Y.todate)).sort_values("_d")
                t = t[t["_d"] <= asof] if tf else t
                rate = Y.n(t[te].iloc[-1]) if te and len(t) else 0.0
            nz, nmin, minact = float(U.get("near_zero_kwh", 20)), int(U.get("near_zero_months", 2)), float(U.get("min_activity_entries", 10))
            peers = collections.defaultdict(list)
            for k, d_ in C.items():
                if occ(k):
                    for m in months:
                        if d_.get(m, 0) >= nz: peers[(typ.get(k, ""), m)].append(d_[m])
            for k, d_ in C.items():
                low = [m for m in months if d_.get(m, 1e9) < nz]
                if len(low) < nmin or not occ(k) or A[k][0] < minact: continue
                est = sum((sum(peers[(typ.get(k, ""), m)]) / len(peers[(typ.get(k, ""), m)]) if peers[(typ.get(k, ""), m)] else 0) - d_.get(m, 0) for m in low)
                led = S["by_flat"].get(k, ""); f0 = S["flat"].get(led, k)
                Y.add(F, ctx, ID, "meter_bypass", f"{f0}: {', '.join(f'{d_[m]:.0f}' for m in low)} kWh in {', '.join(low)} while occupied - meter bypass suspected", est * rate, est * rate,
                      "Meter bypassed or tampered", f"Activity in the last 3 months: {A[k][0]:.0f} gate / daily-help entries ({A[k][1] or 'occupied'}). Similar flats used ≈{est / max(1, len(low)):.0f} kWh a month more. "
                      f"Meter events: {', '.join(sorted(set(tamp[k]))) or 'none'}. Estimate {est:,.0f} kWh at ₹{rate:.2f}.", "Prepaid meters + flat activity",
                      "Inspect the meter and seal; bill the estimated units if a bypass is found", k, party=led, flat=f0, severity="high", risk="leakage",
                      cols=["Month", "kWh recorded"], rows=[[m, f"{d_.get(m, 0):.0f}"] for m in months])
            # tariff below cost
            if rate and cost and flats_eb:
                ms = [m for m in cost if m in flats_eb and m in _bymonth(inc, "grid_main_incomer_kwh", "grid_main_incomer", "grid", "incomer")] if inc is not None else []
                gr = _bymonth(inc, "grid_main_incomer_kwh", "grid_main_incomer", "grid", "incomer") if inc is not None else {}
                tc, tg, sold = sum(cost[m] for m in ms), sum(gr[m] for m in ms), sum(flats_eb[m] for m in ms)
                if tg and tc / tg > rate:
                    gap = (tc / tg - rate) * sold
                    Y.add(F, ctx, ID, "tariff_below_cost", f"Grid tariff to residents ₹{rate:.2f}/kWh vs DISCOM cost ₹{tc / tg:.2f}/kWh - ₹{inr(gap)} under-recovered ({ms[0]} to {ms[-1]})",
                          gap, 0.0, "Resale tariff not revised with the DISCOM cost", f"DISCOM cost ₹{inr(tc)} for {inr(tg)} kWh at the incomer; {inr(sold)} kWh sold to flats at ₹{rate:.2f}. "
                          "A tariff change needs a committee / general-body decision within the permitted resale tariff.", "Prepaid meters + DISCOM bills",
                          "Committee to review the resale tariff", "tariff", party="Electricity tariff", severity="medium", risk="leakage")
    return ""


SPECS = {
    "grid_loss_above_norm": dict(type="loss_investigation", label="Electricity loss investigation", to="estate_manager", cc=["treasurer"], ask="Inspect meters with tamper events and check common-area tapping; report back.",
                                 responses=["Cause found and fixed", "Within norm after correction"], days=7),
    "meter_bypass": dict(type="meter_inspection", label="Meter inspection", to="estate_manager", cc=["treasurer"], ask="Inspect and seal the meter; bill the estimated units if a bypass is found.",
                         responses=["Bypass found - billed", "Meter in order"], days=3),
    "tariff_below_cost": dict(type="tariff_review", label="Tariff review", to="managing_committee", cc=["treasurer"], ask="Review the resale tariff against the DISCOM cost.", responses=["Tariff revised", "Kept - reason recorded"], days=30),
    "late_payment_surcharge": dict(type="process_fix", label="DISCOM due-date control", to="treasurer", cc=["accountant"], ask="Set a due-date reminder so DISCOM bills are paid before the due date.",
                                   responses=["Reminder set", "Accepted as is"], days=30),
    "accrual_missing": dict(type="journal", label="Accrue electricity", to="accountant", cc=["treasurer"], ask="Pass a provision for the month's electricity bill.", responses=["Provision passed", "Already booked - reference given"], days=5),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["grid_loss_above_norm"]), LABEL)
