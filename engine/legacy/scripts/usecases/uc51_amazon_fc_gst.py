"""
UC51 - FBA stock in a state where the company has no GST registration (marketplace operations; switched on per company).

Code is needed: every unit in the inventory-by-fulfilment-centre report is mapped to the centre's state and checked against the
company's GST registrations / additional places of business.
Data (scripts/amazon_ops.py): Inventory by fulfilment centre, Amazon fulfilment centre list (code -> state), GST registrations
and places of business (company record), and the SKU master (landed cost, read only).
Stock held in a fulfilment centre is held at a place of business of the seller: a centre in a state where the company is not
registered (or has not added the centre as an additional place of business) means stock moved inter-state without a tax
invoice / delivery challan and e-way bill, and sales from that state without a registration. One finding per state, valued at
landed cost. Closes by itself when the next report shows no stock there (removal back) or the registration is added.
"""
import pandas as pd
import amazon_ops as AO

ID = "UC51"
WHY = "Amazon stock in an unregistered state"


def detect(D, F, ctx):
    from common import inr
    T = ctx.thresholds(ID); floor = float(T.get("min_finding_rs", 100))
    R = AO.load(ctx.cid, T, ["by_fc", "fc_list", "gst_reg"]); M = AO.sku_master(ctx.cid)
    if R["by_fc"] is None or R["fc_list"] is None or R["gst_reg"] is None or M is None:
        return AO.missing(F, ID, R["_missing"] + (["SKU master with landed cost"] if M is None else []))
    FC = R["fc_list"].set_index("FC Code"); G = R["gst_reg"]
    reg_states = set(G["State"].str.strip().str.lower()); covered = set(G["Covers"].astype(str).str.strip())
    I = R["by_fc"].copy(); I["q"] = I["Quantity"].map(AO.num).astype(float)
    I["state"] = I["Fulfilment Center"].map(lambda c: FC.loc[c, "State"] if c in FC.index else "")
    unknown = sorted(set(I.loc[I["state"] == "", "Fulfilment Center"]))
    if unknown: F.status[f"{ID}_review"] = "Fulfilment centres not in the centre list (state unknown, not checked): " + ", ".join(unknown)
    I["lc"] = I["Merchant SKU"].map(lambda s: AO.num(M.loc[s, "Landed cost"]) if s in M.index else 0.0); I["v"] = I["q"] * I["lc"]
    asof = AO.report_date(R["_file"]["by_fc"])
    bad = I[(I["state"] != "") & ~I["state"].str.lower().isin(reg_states) & (I["q"] > 0)]
    for st, g in bad.groupby("state"):
        v = round(g["v"].sum(), 2); fcs = ", ".join(sorted(g["Fulfilment Center"].unique()))
        lines = "; ".join(f"{r['Merchant SKU']} {r['q']:.0f} units at {r['Fulfilment Center']} (₹{inr(r['v'])}){' - ' + r['Disposition'] if r['Disposition'] not in ('SELLABLE', '') else ''}" for _, r in g.iterrows())
        F.add(ID, f"FBA stock in {st} ({fcs}) with no GST registration there", v, 0.0, "UC51.unregistered_state",
              f"Amazon placed stock in a fulfilment centre in {st}; the company is registered only in " + ", ".join(sorted(G["State"].unique())),
              f"Inventory by fulfilment centre {asof.date() if asof is not None else ''}: {lines}. Registrations: " + "; ".join(f"{r['GSTIN']} {r['State']} - {r['Place']} ({r['Covers']})" for _, r in G.iterrows()),
              "Amazon reports + GST registrations", f"Decide: register in {st} / add the centre as an additional place of business, or have the stock removed back to a registered centre and switch off inventory placement in other states",
              f"UC51|state|{st}", severity="high", risk="compliance", party="Amazon · Fulfilment centres", item=", ".join(g["Merchant SKU"]), vouchers=fcs, floor=floor,
              extra=AO.enc({"kind": "gst_state", "state": st, "fcs": fcs, "value": v, "rows": [[r["Merchant SKU"], r["Fulfilment Center"], f"{r['q']:.0f}", round(r["v"], 2), r["Disposition"]] for _, r in g.iterrows()]}))
    F.status[f"{ID}_kpi"] = {"as_of": str(asof.date()) if asof is not None else "", "centres": int(I["Fulfilment Center"].nunique()), "units": int(I["q"].sum()),
                             "units_outside_registered_states": int(bad["q"].sum())}
    return ""


def prepare(f, x):
    from usecases import _lib as X
    d = AO.dec(f); inr = x["inr"]; co = x["co"]
    rows = [[a, b, c, inr(v), e] for a, b, c, v, e in d.get("rows", [])]
    A = X.action(x, "gst_registration_review", "GST registration decision", X.who(x, "finance_head"), X.who(x, "accountant"),
                 ["SKU", "Centre", "Units", "Value ₹ (landed)", "Status"], rows, f"Decision needed - {f.title}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nStock at a fulfilment centre is stock at our place of business. Without a GST registration in {d.get('state', '')} "
                 f"this is an unbilled inter-state stock transfer, and sales shipped from there have no registration behind them.\n\nPlease decide:\n"
                 f"1. Register in {d.get('state', '')} (or add the centre as an additional place of business), or\n"
                 f"2. Create a removal order back to a registered centre and switch off inventory placement in other states (Seller Central > Settings > Fulfilment by Amazon).\n\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Removal back requested; placement switched off", "Registration in the state started"],
                 "Decision requested from the finance head", 2, "Closes by itself when the next report shows no stock in the state",
                 "No stock in the state in the next inventory report, or the registration is added")
    return A, X.checks(f), f.root_cause_hypothesis
