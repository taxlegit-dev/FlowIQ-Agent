"""
UC28 - Production cost and yield variance (R2R-03 standard vs actual + R2R-04 yield and scrap). Code is needed: every production
voucher is compared with the BOM line by line.

Production voucher = stock journal with a finished good (an item that has a BOM) coming in. Per voucher:
  usage variance  = (actual issue - BOM qty x quantity produced) x standard rate, per component;
  price variance  = (issue rate - standard rate) x actual issue (when Tally values the issue at a different rate);
  scrap           = scrap items coming in vs expected scrap per unit (BOM file).
Usage and yield are one finding per batch (a yield loss is part of the usage variance - counted once).
"""
import pandas as pd
from usecases import _lib as X

ID = "UC28"
WHY = "production variance"


def _bom(ctx):
    B = X.register(ctx.cid, "bom")
    if B is None: return None, {}
    fg, cp, q, sr = X.col(B, "finished_good", "finished", "product"), X.col(B, "component", "material"), X.col(B, "qty_per_unit", "qty"), X.col(B, "std_rate", "standard_rate", "rate")
    sc = X.col(B, "expected_scrap", "scrap")
    out, scrap = {}, {}
    for _, r in B.iterrows():
        out.setdefault(str(r[fg]).strip(), {})[str(r[cp]).strip()] = (X.num(r[q]), X.num(r[sr]) if sr else 0.0)
        if sc: scrap[str(r[fg]).strip()] = X.num(r[sc])
    return out, scrap


def detect(D, F, ctx):
    from common import inr
    BOM, SCR = _bom(ctx)
    if not BOM: return X.missing_reg(ctx, ID, "bill of materials with standard rates", "bom")
    U = ctx.thresholds(ID); ut = float(U.get("usage_tolerance_pct", 5)) / 100; stol = float(U.get("scrap_tolerance_pct", 20)) / 100
    SJ = X.items(D, "Stock Journal")
    if SJ.empty: return "0 findings: no production vouchers"
    rate = X.item_rate(D); n = 0
    for vk, g in SJ.groupby("voucher_key"):
        ins = g[g["is_inward"].astype(str) == "Yes"]; outs = g[g["is_inward"].astype(str) != "Yes"]
        fgs = [r for r in ins.itertuples() if r.item in BOM]
        if not fgs or outs.empty: continue
        if set(ins["godown"]) & set(outs["godown"]) == set() and len(ins) == len(outs): continue   # godown transfer, not production
        rows, uv, pv = [], 0.0, 0.0
        for fg in fgs:
            q = fg.actual_qty
            for comp, (per, sr) in BOM[fg.item].items():
                act = outs[outs["item"] == comp]["actual_qty"].sum(); std = per * q; srate = sr or rate.get(comp, 0)
                if std <= 0: continue
                irate = (outs[outs["item"] == comp]["amount"].abs().sum() / act) if act else srate
                u = (act - std) * srate; p = (irate - srate) * act
                if abs(act - std) > std * ut or abs(p) > 1:
                    rows.append([comp, f"{std:,.1f}", f"{act:,.1f}", f"{100 * (act / std - 1):+.1f}%", inr(u), inr(p)])
                uv += u if abs(act - std) > std * ut else 0.0; pv += p
        sq = ins[~ins["item"].isin(BOM)]["actual_qty"].sum(); exp = sum(SCR.get(fg.item, 0) * fg.actual_qty for fg in fgs)
        scrap_flag = exp > 0 and sq > exp * (1 + stol)
        if scrap_flag: rows.append(["Scrap", f"{exp:,.1f}", f"{sq:,.1f}", f"{100 * (sq / exp - 1):+.1f}%", "-", "-"])
        if uv <= 0 and pv <= 0 and not scrap_flag: continue
        r0 = g.iloc[0]; fgn = ", ".join(f"{fg.actual_qty:,.0f} {fg.item}" for fg in fgs)
        F.add(ID, f"Production {r0['VOUCHERNUMBER']} {r0['d'].date()} ({fgn}): material above BOM ₹{inr(max(uv, 0))}" + (f", price variance ₹{inr(pv)}" if pv > 1 else "") + (", scrap above norm" if scrap_flag else ""),
              max(uv, 0) + max(pv, 0), max(uv, 0), "UC28.variance", "Material used above the bill of materials / scrap above norm",
              f"Batch narration: {str(r0['NARRATION'])[:100]}; usage tolerance {ut * 100:.0f}%, scrap tolerance {stol * 100:.0f}%", "Real-Tally + BOM",
              "Production head to investigate yield / process loss", f"UC28|{vk}", item=fgs[0].item, vouchers=str(r0["VOUCHERNUMBER"]), risk="leakage",
              extra=f"subtype=batch;keys={vk};rows=" + X.enc_rows(rows))
        n += 1
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "production_variance_review", "Production variance review (internal)", X.who(x, "production_head"), X.who(x, "finance_head"),
                 ["Component", "BOM qty", "Actual qty", "Variance %", "Usage variance ₹", "Price variance ₹"], rows, f"Production variance: {f.voucher_refs}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease record the reason (material quality, machine, operator, BOM out of date) and the corrective step.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Reason recorded - corrective action", "BOM to be revised"], "Review sent to the production head", 7,
                 "Needs a person to finish (production head)", "The reason is recorded")
    return A, X.checks(f), "Production used more than the bill of materials"
