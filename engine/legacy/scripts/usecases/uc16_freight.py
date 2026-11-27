"""
UC16 - Freight and landed-cost check (P2P-09). Code is needed: each freight bill is priced against the rate card and tied to a receipt.

Freight bills = debits to ledgers matching freight_ledger_regex. Route and weight are read from the bill narration
('LR 4512 Rajkot-Manesar 5,700 kg') or from the company's LR register (evidence type freight_lr_register).
  (a) overcharge: amount above max(weight x rate, minimum) for the route on the rate card (evidence type freight_rate_card) + tolerance;
  (b) no consignment: the bill's LR names no receipt note in Tally (narration / LR register) and no receipt note was entered
      within grn_window_days of the LR date - goods not received or bill not ours.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC16"
WHY = "freight overcharge"


def detect(D, F, ctx):
    from common import inr
    RC = X.register(ctx.cid, "freight_rate_card")
    if RC is None: return X.missing_reg(ctx, ID, "freight rate card (transporter, route, rate per kg, minimum)", "freight_rate_card")
    U = ctx.thresholds(ID); tol = float(U.get("rate_tolerance_pct", 2)) / 100; gw = int(U.get("grn_window_days", 7))
    rx = U.get("freight_ledger_regex") or r"freight|cartage|transport"
    cr, crt, cm, ct = X.col(RC, "route"), X.col(RC, "rate_per_kg", "rate"), X.col(RC, "minimum", "min"), X.col(RC, "transporter", "vendor")
    card = {(str(r[ct]).strip().lower() if ct else "", str(r[cr]).strip().lower()): (X.num(r[crt]), X.num(r[cm]) if cm else 0.0) for _, r in RC.iterrows()}
    LR = X.register(ctx.cid, "freight_lr_register"); lrmap = {}
    if LR is not None:
        cl, cw, cro, cg = X.col(LR, "lr"), X.col(LR, "weight"), X.col(LR, "route"), X.col(LR, "grn", "receipt_note")
        for _, r in LR.iterrows():
            lrmap[re.sub(r"\D", "", str(r[cl]))] = {"w": X.num(r[cw]) if cw else 0, "route": str(r[cro]) if cro else "", "grn": str(r[cg]).strip() if cg else ""}
    L = X.lines(D, "Journal", "Purchase", "Payment")
    fr = L[L["ledger"].str.contains(rx, case=False, regex=True) & ~L["ledger"].str.contains("outward", case=False) & (L["a"] < 0)]
    narr = D["vouchers"].set_index("voucher_key")["NARRATION"].fillna("").astype(str); vno = D["vouchers"].set_index("voucher_key")["VOUCHERNUMBER"]
    grns = X.vlive(D, "Receipt Note"); gnos = set(grns["VOUCHERNUMBER"].astype(str))
    for r in fr.itertuples():
        n = narr.get(r.voucher_key, ""); amt = -r.a; party = str(r.PARTYLEDGERNAME or "")
        lr = (re.search(r"\bLR\s*(?:no\.?)?\s*(\d+)", n, re.I) or [None, ""])[1]
        info = lrmap.get(lr, {})
        w = X.num((re.search(r"([\d,]+(?:\.\d+)?)\s*kg", n, re.I) or [None, "0"])[1]) or info.get("w", 0)
        route = (re.search(r"([A-Za-z]+\s*-\s*[A-Za-z]+)", n) or [None, ""])[1] or info.get("route", "")
        key = next((k for k in card if k[1] == route.strip().lower() and (not k[0] or k[0] in party.lower())), None)
        if key and w:
            rate, mn = card[key]; exp = max(w * rate, mn)
            if amt > exp * (1 + tol):
                F.add(ID, f"{party}: LR {lr} {route} charged ₹{inr(amt)} vs ₹{inr(exp)} per the rate card", amt - exp, amt - exp, "UC16.overcharge",
                      "Freight charged above the agreed rate", f"{w:,.0f} kg at ₹{rate}/kg (minimum ₹{inr(mn)}) = ₹{inr(exp)}; charged ₹{inr(amt)} (₹{amt / w:.2f}/kg)",
                      "Real-Tally + rate card", "Freight query to the transporter; deduct the excess from the next payment", f"UC16|over|{r.voucher_key}",
                      party=party, vouchers=str(vno.get(r.voucher_key)), risk="leakage",
                      extra=f"subtype=over;keys={r.voucher_key};rows=" + X.enc_rows([[f"LR {lr}", route, f"{w:,.0f}", f"{amt / w:.2f}", f"{rate:.2f}", inr(amt), inr(exp), inr(amt - exp)]]))
        g_ref = (re.search(r"(\S*GRN\S*)", n) or [None, ""])[1] or info.get("grn", "")
        near = grns[(grns["d"] - r.d).abs().dt.days <= gw]
        linked = bool(g_ref and g_ref in gnos)
        no_rcpt = (not linked) and (bool(info) or near.empty)     # the LR register says which receipt the LR belongs to; without it, any receipt nearby counts
        if no_rcpt:
            F.add(ID, f"{party}: freight bill for LR {lr or '?'} ({route or 'route not stated'}) with no goods receipt", amt, 0.0, "UC16.no_receipt",
                  "Freight charged for a consignment that does not appear in the receipts", f"No receipt note named on the bill / LR register and none within {gw} days of {r.d.date()}",
                  "Real-Tally" + (" + LR register" if info else ""), "Ask the transporter for the LR and consignee copy; hold payment", f"UC16|norcpt|{r.voucher_key}",
                  party=party, vouchers=str(vno.get(r.voucher_key)), risk="leakage",
                  extra=f"subtype=noreceipt;keys={r.voucher_key};rows=" + X.enc_rows([[f"LR {lr}", route, f"{w:,.0f}", "", "", inr(amt), "-", inr(amt)]]))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; p = f.party
    A = X.action(x, "freight_query", "Freight query to transporter", [x["party_rcpt"](x["C"], p)], X.who(x, "accounts_payable"),
                 ["LR", "Route", "Weight kg", "Charged ₹/kg", "Card ₹/kg", "Billed ₹", "As per card ₹", "Difference ₹"], rows,
                 f"{co}: freight bill query - {f.voucher_refs}",
                 f"Dear {p},\n\n{f.title}.\n{{TABLE}}\n\nPlease revise the bill to the agreed rate card (or send the LR and consignee copy for the consignment). The difference is held from the next payment.\n"
                 f"Reply: {{RESPOND}}\n\nAccounts, {co}", ["Revised bill / credit note sent", "LR copy sent", "Disputed"], "Query sent; amount on hold", 10,
                 "Closes when a credit note / revised bill is booked in Tally", "A credit note or revised bill appears in Tally, or the decision is recorded")
    return A, X.checks(f), "Freight bill does not match the rate card / receipts"
