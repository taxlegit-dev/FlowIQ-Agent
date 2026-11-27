"""
UC13 - Supplier performance scorecard (P2P-06). Code is needed: every receipt note is scored against its PO due date and QC result.

Per supplier over the last `months` months:
  delivery  = share of receipt-note lines received by PO due date + on_time_grace_days (Tally: receipt-note date vs the PO line's due date);
  quality   = 100 - rejection % from the QC inward register (Missing when there is no register: quality left out, weights re-based);
  price     = 100 - (rate increase % on the supplier's items in the period x 5), floor 0.
Score = weighted average (rules sheet weights). Suppliers below min_score get a finding; the full scorecard is written to
findings/uc13/scorecard.csv for the MIS.
"""
import os
import pandas as pd
from usecases import _lib as X
from common import cdir, write_csv

ID = "UC13"
WHY = "supplier performance"


def detect(D, F, ctx):
    from common import inr
    U = ctx.thresholds(ID); grace = int(U.get("on_time_grace_days", 2)); mins = float(U.get("min_score", 60)); months = int(U.get("months", 6))
    w = {"delivery": float(U.get("w_delivery", 40)), "quality": float(U.get("w_quality", 40)), "price": float(U.get("w_price", 20))}
    G = X.items(D, "Receipt Note")
    if G.empty: return "Missing: no receipt notes in Tally - delivery performance cannot be measured"
    since = D["asof"] - pd.DateOffset(months=months); G = G[G["d"] >= since].copy()
    PO = X.items(D, "Purchase Order")
    due = {(r.VOUCHERNUMBER, r.item): pd.to_datetime(getattr(r, "order_due", "") or "", errors="coerce") for r in PO.itertuples()}
    G["due"] = G.apply(lambda r: pd.to_datetime(r.get("order_due", "") or "", errors="coerce") if str(r.get("order_due", "")) not in ("", "nan") else due.get((r["order_no"], r["item"]), pd.NaT), axis=1)
    G["late"] = (G["d"] - pd.to_datetime(G["due"])).dt.days
    Q = X.register(ctx.cid, "qc_register")
    rej = {}
    if Q is not None:
        cv, cr, cj = X.col(Q, "vendor", "supplier", "party"), X.col(Q, "qty_received", "received"), X.col(Q, "qty_rejected", "rejected")
        cd = X.col(Q, "date")
        Q["_d"] = pd.to_datetime(Q[cd], errors="coerce") if cd else pd.NaT
        Q = Q[Q["_d"] >= since] if cd else Q
        for v, g in Q.groupby(cv):
            recv = g[cr].map(X.num).sum(); rj = g[cj].map(X.num).sum()
            rej[str(v).strip()] = 100.0 * rj / recv if recv else 0.0
    P = X.items(D, "Purchase"); P = P[P["rate"] > 0]
    rows, out = [], []
    for sup, g in G.groupby("PARTYLEDGERNAME"):
        gl = g.dropna(subset=["late"])
        if gl.empty: continue
        ontime = 100.0 * (gl["late"] <= grace).mean(); avg_late = gl["late"].clip(lower=0).mean()
        pr = P[(P["PARTYLEDGERNAME"] == sup) & (P["d"] >= since)]
        inc = 0.0
        for it, h in pr.sort_values("d").groupby("item"):
            if len(h) >= 2 and h["rate"].iloc[0] > 0: inc = max(inc, 100.0 * (h["rate"].iloc[-1] / h["rate"].iloc[0] - 1))
        price = max(0.0, 100.0 - 5 * max(inc, 0.0))
        parts = {"delivery": ontime, "price": price}
        if sup in rej: parts["quality"] = max(0.0, 100.0 - 10 * rej[sup])     # 1% rejection = 10 points
        ww = sum(w[k] for k in parts); score = sum(parts[k] * w[k] for k in parts) / ww if ww else 0
        spend = float(pr["amount"].abs().sum())
        rows.append({"supplier": sup, "receipt_lines": len(gl), "on_time_pct": round(ontime, 1), "avg_days_late": round(avg_late, 1),
                     "rejection_pct": round(rej[sup], 2) if sup in rej else "", "price_increase_pct": round(inc, 1), "score": round(score, 1), "spend": round(spend, 2)})
        if score < mins:
            out.append((sup, score, ontime, avg_late, rej.get(sup), inc, spend, gl))
    write_csv(pd.DataFrame(rows).sort_values("score") if rows else pd.DataFrame(), cdir(ctx.cid, "findings", "uc13", "scorecard.csv"))
    for sup, score, ontime, avg_late, rj, inc, spend, gl in out:
        F.add(ID, f"{sup}: supplier score {score:.0f}/100 - on time {ontime:.0f}%, {avg_late:.1f} days late on average" + (f", rejection {rj:.1f}%" if rj is not None else ""),
              spend, 0.0, "UC13.low_score", "Supplier below the minimum performance score",
              f"{len(gl)} receipt lines in {months} months; price change {inc:.1f}%; purchases ₹{inr(spend)}" + ("" if rj is not None else "; quality not scored (no QC register)"),
              "Real-Tally" + (" + QC register" if rj is not None else ""), "Supplier review meeting; develop an alternate source", f"UC13|{sup}", party=sup,
              risk="working_capital", severity="medium", floor=0,
              extra="subtype=score;impact_basis=purchase value, not a loss;rows=" + X.enc_rows([["On-time deliveries", f"{ontime:.0f}%"], ["Average days late", f"{avg_late:.1f}"],
                    ["Rejection %", f"{rj:.1f}%" if rj is not None else "not measured"], ["Price change", f"{inc:.1f}%"], ["Score", f"{score:.0f}/100"]]))
    if Q is None: F.status[f"{ID}_review"] = "Missing: QC inward register (evidence type qc_register) - quality not scored"
    F.status[f"{ID}_kpi"] = {"suppliers_scored": len(rows), "below_min": len(out)}
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "supplier_review", "Supplier review (internal)", X.who(x, "purchase_head"), X.who(x, "production_head", "finance_head"), ["Measure", "Result"], rows,
                 f"Supplier review: {f.party}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease review with the supplier (delivery plan, quality) and decide whether to develop an alternate source.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Review meeting held", "Alternate source being developed", "No action"],
                 "Review request sent", 30, "Needs a person to finish (purchase head)", "The decision is recorded")
    return A, X.checks(f), "Supplier performance below the minimum"
