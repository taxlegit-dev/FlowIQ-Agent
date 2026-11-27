"""
UC11 - BOM-driven material reorder (P2P-04). Code is needed: open orders have to be exploded through the BOM item by item.

Demand: open sales-order quantity (ordered - invoiced / delivered against that order) less finished stock = quantity to make.
Requirement per component = quantity to make x BOM qty per unit (BOM from the company's BOM file; Tally BOMs are used when stored).
Available = stock (excluding rejection / job-worker godowns) + open PO quantity. Short = requirement + reorder level - available.
One finding per short component with the suggested order quantity (at least the minimum order quantity). No PO is raised by FlowIQ.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC11"
WHY = "material short for open orders"


def _bom(ctx):
    B = X.register(ctx.cid, "bom")
    if B is None: return None
    fg, cp, q = X.col(B, "finished_good", "finished", "product", "fg"), X.col(B, "component", "material", "item"), X.col(B, "qty_per_unit", "qty", "quantity")
    if not (fg and cp and q): return None
    out = {}
    for _, r in B.iterrows(): out.setdefault(str(r[fg]).strip(), {})[str(r[cp]).strip()] = X.num(r[q])
    return out


def detect(D, F, ctx):
    from common import inr
    BOM = _bom(ctx)
    if not BOM: return X.missing_reg(ctx, ID, "bill of materials (finished good, component, qty per unit)", "bom")
    U = ctx.thresholds(ID)
    so = X.items(D, "Sales Order")
    if so.empty: return "0 findings: no sales orders in Tally - nothing to plan against"
    sold = X.items(D, "Sales", "Delivery Note")
    sold = sold[sold["order_no"] != ""]
    # quantity already supplied against each order: delivery notes, plus invoices that are not linked to a delivery note
    dn_nos = set(X.vlive(D, "Delivery Note")["VOUCHERNUMBER"].astype(str))
    sold = sold[(sold["BASETYPE"] == "Delivery Note") | ~sold["tracking_no"].isin(dn_nos)]
    done = sold.groupby(["order_no", "item"])["actual_qty"].sum().to_dict()
    so["pending"] = so.apply(lambda r: max(0.0, r["actual_qty"] - done.get((r["VOUCHERNUMBER"], r["item"]), 0.0)), axis=1)
    open_so = so[so["pending"] > 0].groupby("item")["pending"].sum()
    gs = X.godown_stock(D, cid=ctx.cid)
    excl = r"(?i)reject|job ?work|scrap"
    stock = {}
    for (it, g), q in gs.items():
        if not re.search(excl, str(g)): stock[it] = stock.get(it, 0.0) + q
    make = {fg: max(0.0, q - stock.get(fg, 0.0)) for fg, q in open_so.items() if fg in BOM}
    if not any(make.values()):
        F.status[f"{ID}_kpi"] = {"open_order_items": int(len(open_so)), "to_make": 0}
        return "0 findings: finished stock covers the open sales orders"
    req = {}
    for fg, q in make.items():
        for c, per in BOM[fg].items(): req[c] = req.get(c, 0.0) + per * q
    po = X.items(D, "Purchase Order"); grn = X.items(D, "Receipt Note")
    rec = grn[grn["order_no"] != ""].groupby(["order_no", "item"])["actual_qty"].sum().to_dict()
    po["open"] = po.apply(lambda r: max(0.0, r["actual_qty"] - rec.get((r["VOUCHERNUMBER"], r["item"]), 0.0)), axis=1)
    # a PO already past its due date is counted, but shown, so the planner sees it may not arrive
    po["due"] = pd.to_datetime(po.get("order_due", ""), errors="coerce")
    open_po = po[po["open"] > 0].groupby("item")["open"].sum().to_dict()
    late_po = po[(po["open"] > 0) & (po["due"] < D["asof"])].groupby("item")["open"].sum().to_dict()
    RL = X.register(ctx.cid, "reorder_levels"); rl = {}
    if RL is not None:
        ci, cr, cm, cl, cs = X.col(RL, "item"), X.col(RL, "reorder_level"), X.col(RL, "minimum_order", "moq"), X.col(RL, "lead_time"), X.col(RL, "preferred_supplier", "supplier")
        for _, r in RL.iterrows():
            rl[str(r[ci]).strip()] = {"rl": X.num(r[cr]) if cr else 0, "moq": X.num(r[cm]) if cm else 0, "lead": X.num(r[cl]) if cl else 0, "sup": str(r[cs]) if cs else ""}
    elif U.get("include_reorder_level", True):
        F.status[f"{ID}_review"] = "Missing: reorder levels (evidence type reorder_levels) - shortages are shown against open orders only"
    rate = X.item_rate(D); rows_all = []
    for c, need in sorted(req.items()):
        lv = rl.get(c, {}); avail = stock.get(c, 0.0) + open_po.get(c, 0.0)
        short = need + (lv.get("rl", 0) if U.get("include_reorder_level", True) else 0) - avail
        if short <= 0.5: continue
        order = max(short, lv.get("moq", 0)); val = order * rate.get(c, 0)
        rows = [c, f"{need:,.0f}", f"{stock.get(c, 0.0):,.0f}", f"{open_po.get(c, 0.0):,.0f}" + (f" ({late_po[c]:,.0f} overdue)" if late_po.get(c) else ""),
                f"{lv.get('rl', 0):,.0f}", f"{short:,.0f}", f"{order:,.0f}", lv.get("sup", ""), f"{lv.get('lead', 0):.0f}"]
        rows_all.append(rows)
        F.add(ID, f"{c}: short by {short:,.0f} for open orders - order {order:,.0f}" + (f" from {lv['sup']}" if lv.get("sup") else "") + (f" (lead time {lv['lead']:.0f} days)" if lv.get("lead") else ""),
              val, 0.0, "UC11.bom_short", "Component requirement for open sales orders exceeds stock + open POs",
              f"To make: " + ", ".join(f"{fg} {q:,.0f}" for fg, q in make.items() if q and c in BOM[fg]) + f"; requirement {need:,.0f}; stock {stock.get(c, 0):,.0f}; open PO {open_po.get(c, 0):,.0f}"
              + (f" (of which {late_po[c]:,.0f} already overdue)" if late_po.get(c) else "") + f"; reorder level {lv.get('rl', 0):,.0f}",
              "Real-Tally + BOM" + (" + reorder levels" if lv else ""), "Raise a PO after approval (draft reorder list)", f"UC11|{c}", item=c, party=lv.get("sup", ""),
              risk="working_capital", severity="high" if late_po.get(c) or need > avail else None, floor=0,
              extra="subtype=reorder;impact_basis=order value, not a loss;rows=" + X.enc_rows([rows]))
    F.status[f"{ID}_kpi"] = {"to_make": {k: round(v) for k, v in make.items() if v}, "short_items": len(rows_all)}
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "reorder_proposal", "Draft reorder (for purchase approval)", X.who(x, "purchase_head"), X.who(x, "production_head", "finance_head"),
                 ["Item", "Required", "Stock", "Open PO", "Reorder level", "Short", "Suggested order", "Supplier", "Lead days"], rows,
                 f"Reorder needed: {f.item}",
                 f"Hi,\n\nOpen sales orders need more {f.item} than we have or have ordered:\n{{TABLE}}\n\nPlease approve the order quantity and raise the PO (FlowIQ does not raise POs).\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["PO raised", "Not needed - plan changed"], "Draft sent to the purchase head", 2,
                 "Needs a person to finish (purchase raises the PO)", "A purchase order for this item appears in Tally, or the decision is recorded")
    return A, X.checks(f), "Material short for open orders"
