"""
UC60 - Society DG diesel and water tankers (housing society). Code is needed: log book, meters, gate entries and bills are
matched day by day.

diesel_excess         DG units (meter) / dg_kwh_per_litre = litres expected vs litres consumed (log book), by month; the excess
                      is valued at the average rate on the diesel bills in Tally (litres and rate read from the bill narration)
tanker_no_gate_entry  water tanker slips billed with no gate entry; slips repeating another slip's vehicle, date and time
Data: registers dg_logbook, gate_register, tanker_slips; Tally (diesel bills).
"""
import re, collections
import pandas as pd
from usecases import _lib as X
from usecases import _society as Y
from common import inr

ID = "UC60"
WHY = "diesel / tanker overcharge"
LABEL = "Diesel and water"


def detect(D, F, ctx):
    S = Y.base(D, ctx); U = ctx.thresholds(ID)
    lg = Y.need_or(ctx, F, ID, "DG log book (date, DG units, diesel consumed / received)", "dg_logbook")
    if lg is not None:
        cd, cu, cc, cr = Y.c(lg, "date"), Y.c(lg, "dg_units", "units", "kwh"), Y.c(lg, "diesel_consumed", "consumed"), Y.c(lg, "diesel_received", "received")
        norm = float(U.get("dg_kwh_per_litre", 3.4))
        M = collections.defaultdict(lambda: [0.0, 0.0, 0.0])
        for _, r in lg.iterrows():
            m = Y.mkey(r[cd])
            if not m: continue
            M[m][0] += Y.n(r[cu]); M[m][1] += Y.n(r[cc]); M[m][2] += Y.n(r[cr]) if cr else 0.0
        # diesel price from the bills in Tally
        rx = U.get("diesel_ledger_regex", r"(?i)diesel|hsd")
        dl = [l for l in D["lp"] if re.search(rx, l)]
        L = D["L_live"]; v = D["live"].set_index("voucher_key")
        lit = amt = 0.0; nb = 0
        for k, g in L[L["ledger"].isin(dl) & (L["a"] < 0)].groupby("voucher_key"):
            nar = str(v.at[k, "NARRATION"]) if k in v.index else ""
            m = re.search(r"([\d,]+(?:\.\d+)?)\s*(?:L|Ltr|Ltrs|Litre|Litres|liters?)\b", nar, re.I)
            if m: lit += Y.n(m.group(1)); amt += -g["a"].sum(); nb += 1
        price = amt / lit if lit else 0.0
        rows = []; exl = 0.0
        for m in sorted(M):
            kwh, used, rec = M[m]; exp = kwh / norm if norm else 0; e = max(0.0, used - exp); exl += e
            rows.append([m, inr(kwh), inr(used), inr(exp), inr(e), f"{kwh / used:.2f}" if used else ""])
        if exl > 0:
            worst = [r[0] for r in sorted(rows, key=lambda r: -Y.n(r[4]))[:3] if Y.n(r[4]) > 0]
            Y.add(F, ctx, ID, "diesel_excess", f"DG diesel: {inr(exl)} L used above the {norm} kWh/L norm ({', '.join(sorted(worst))} worst)" + (f" - ₹{inr(exl * price)}" if price else ""),
                  exl * price, exl * price, "Fuel drawn without matching generation - tank access and log book need control",
                  f"DG meter kWh / {norm} = litres expected; the log book gives litres consumed. Excess valued at the diesel bills' average ₹{price:.2f}/L ({nb} bills)."
                  if price else f"DG meter kWh / {norm} = litres expected; the log book gives litres consumed. Missing: litres on the diesel bills in Tally - excess not valued.",
                  "DG log book + Tally", "Lock the tank, two signatures on the log book, weekly dip check by the treasurer", "diesel", party="DG sets / diesel",
                  severity="high", risk="leakage", cols=["Month", "DG kWh", "Litres used", "Litres at norm", "Excess L", "kWh/L"], rows=rows)
        F.status[f"{ID}_kpi"] = {"logbook_received_l": round(sum(x[2] for x in M.values()), 1), "invoiced_l": round(lit, 1), "diesel_bills": nb}
    sl = Y.reg(ctx, "tanker_slips")
    if sl is not None:
        gt = Y.need_or(ctx, F, ID, "gate register (vehicle entries with challan / slip numbers)", "gate_register")
        if gt is not None:
            gs, gv = Y.c(gt, "challan", "slip"), Y.c(gt, "vehicle_type", "type")
            gate = set(gt[gs].astype(str).str.strip()) if gs else set()
            if gv and gs: gate = set(gt[gt[gv].astype(str).str.contains(r"(?i)water|tanker")][gs].astype(str).str.strip())
            ss, sd, sv, st, sr, si = (Y.c(sl, "slip_no", "slip"), Y.c(sl, "date"), Y.c(sl, "vehicle"), Y.c(sl, "delivery_time", "time"), Y.c(sl, "rate", "amount"), Y.c(sl, "invoice"))
            dup = collections.Counter(zip(sl[sd], sl[sv], sl[st])) if (sd and sv and st) else collections.Counter()
            ng = sl[~sl[ss].astype(str).str.strip().isin(gate)]
            if len(ng):
                tot = float(ng[sr].map(Y.n).sum()) if sr else 0.0
                vend = ""
                ct = Y.reg(ctx, "contracts_register")
                if ct is not None:
                    cv, csv_ = Y.c(ct, "vendor"), Y.c(ct, "service")
                    vend = next((str(r[cv]) for _, r in ct.iterrows() if re.search(r"(?i)water|tanker", str(r[csv_]) if csv_ else "")), "")
                nd = sum(1 for k, n in dup.items() if n > 1)
                Y.add(F, ctx, ID, "tanker_no_gate_entry", f"{len(ng)} water tanker slips billed with no gate entry - ₹{inr(tot)}", tot, tot, "Tankers billed that did not enter the premises",
                      f"{len(sl)} slips billed; {len(gate)} tanker gate entries. {nd} pair(s) of slips carry the same vehicle, date and time.", "Tanker slips + gate register",
                      "Deduct the unsupported slips from the supplier's bill", "water", party=vend or "Water supplier", vouchers=", ".join(sorted(set(ng[si].astype(str))))[:120] if si else "",
                      severity="medium", risk="leakage", cols=["Slip", "Date", "Vehicle", "Time", "Repeats another slip"],
                      rows=[[r[ss], r[sd] if sd else "", r[sv] if sv else "", r[st] if st else "", "Yes" if dup[(r[sd], r[sv], r[st])] > 1 else ""] for _, r in ng.iterrows()])
    return ""


SPECS = {
    "diesel_excess": dict(type="consumption_review", label="Diesel consumption review", to="estate_manager", cc=["treasurer"], ask="Check the log book against the DG meter, lock the tank and start a weekly dip check.",
                          responses=["Controls in place", "Explained - reason recorded"], days=7),
    "tanker_no_gate_entry": dict(type="vendor_recovery", label="Recover tanker charges", to="party", cc=["treasurer"], ask="These tanker slips have no gate entry. Please explain or issue a credit note.",
                                 responses=["Credit note received", "Explained - entries found"], days=7),
}


def prepare(f, x):
    return Y.prep(f, x, SPECS.get(x["sub"](f, "subtype"), SPECS["diesel_excess"]), LABEL)
