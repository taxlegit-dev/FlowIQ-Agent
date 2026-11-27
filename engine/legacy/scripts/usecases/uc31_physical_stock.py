"""
UC31 - Physical vs book stock (R2R-07). Code is needed: book stock is rebuilt per item and godown on the count date.

Count sheet (evidence type physical_count): item, godown, physical quantity (book quantity on the sheet is ignored - the book side is
always taken from Tally). Book quantity per item and godown on the as-of date from the stock movements; difference valued at the
book rate. One finding per count sheet (shortages and excesses listed); the adjustment is posted only after approval.
"""
import pandas as pd
from usecases import _lib as X

ID = "UC31"
WHY = "physical stock differs from books"


def detect(D, F, ctx):
    from common import inr
    P = X.register(ctx.cid, "physical_count")
    if P is None: return X.missing_reg(ctx, ID, "physical stock count sheet (item, godown, physical qty)", "physical_count")
    ci, cg, cp = X.col(P, "item"), X.col(P, "godown", "location"), X.col(P, "physical_qty", "physical", "counted")
    if not (ci and cp): return "Missing: the count sheet needs item and physical quantity columns"
    book = X.godown_stock(D, D["asof"], cid=ctx.cid); rate = X.item_rate(D)
    rows, short, exc = [], 0.0, 0.0
    for _, r in P.iterrows():
        it, g = str(r[ci]).strip(), str(r[cg]).strip() if cg else ""
        bq = book.get((it, g), 0.0) if cg else sum(v for (i, _), v in book.items() if i == it)
        pq = X.num(r[cp]); d = pq - bq
        if abs(d) < 0.001: continue
        v = d * rate.get(it, 0)
        if v < 0: short += -v
        else: exc += v
        rows.append([it, g, f"{bq:,.3f}".rstrip("0").rstrip("."), f"{pq:,.3f}".rstrip("0").rstrip("."), f"{d:+,.3f}".rstrip("0").rstrip("."), f"{rate.get(it, 0):,.2f}", inr(v)])
    if not rows: return "0 findings: physical count agrees with the books"
    F.add(ID, f"Physical count {D['asof'].date()}: shortages ₹{inr(short)}, excess ₹{inr(exc)} on {len(rows)} item(s)", short + exc, short, "UC31.count_difference",
          "Physical stock differs from book stock", "; ".join(f"{x[0]} {x[4]}" for x in rows[:6]), "Real-Tally + count sheet",
          "Investigate each difference; post the physical-stock adjustment after approval", f"UC31|{D['asof'].date()}", party="Stores", risk="leakage", floor=0,
          extra="subtype=count;rows=" + X.enc_rows(rows))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "physical_stock_adjustment", "Physical-stock adjustment (for approval)", X.who(x, "warehouse", "accountant"), X.who(x, "finance_head"),
                 ["Item", "Godown", "Book qty", "Physical qty", "Difference", "Rate ₹", "Value ₹"], rows, f"Stock count differences {f.title.split(':')[0][-10:]}",
                 f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease investigate each difference (unrecorded receipts / issues, wrong godown). After the finance head approves, the accountant posts "
                 f"the physical-stock adjustment in Tally.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}", ["Adjustment approved", "Recount needed"], "Task sent to stores and accounts", 5,
                 "Needs a person to finish (investigation, then entry in Tally)", "A physical-stock voucher for these items appears in Tally")
    return A, X.checks(f), "Physical stock differs from the books"
