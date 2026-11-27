"""
UC26 - Month-end close tracker (R2R-01). Code is needed: the checklist status is combined with what the books and the other use
cases show. Runs after the other use cases (RUN_LAST).

Checklist (evidence type close_checklist: task, owner, due, status, blocker). For tasks the data can test, the status is taken from
the books / findings instead of the sheet: bank reconciliation (open UC27 items), accruals / prepaids (UC33), depreciation (UC34),
suspense (UC36), statutory deposits (UC17 / UC39), receipt notes not billed (UC7 / UC33), stock count (UC31).
One finding per close period with every task, its owner and its real status.
"""
import re
import pandas as pd
from usecases import _lib as X

ID = "UC26"
WHY = "month-end close open"
RUN_LAST = True
DERIVE = [(r"bank reconcil", ["UC27"]), (r"grn|not.billed|goods received", ["UC7.grn_unbilled", "UC33.grn_accrual"]), (r"provision|accru|rent|power", ["UC33.recurring_missing"]),
          (r"depreciation", ["UC34.depreciation_short"]), (r"prepaid", ["UC33.prepaid"]), (r"suspense", ["UC36"]), (r"physical|stock count", ["UC31"]),
          (r"gst|tds", ["UC17", "UC38", "UC6.rcm", "UC6.blocked"]), (r"pf|esi|payroll|salary", ["UC39"])]


def detect(D, F, ctx):
    from common import inr
    C = X.register(ctx.cid, "close_checklist")
    if C is None: return X.missing_reg(ctx, ID, "month-end close checklist (task, owner, due date, status)", "close_checklist")
    ct, co, cd, cs, cb = X.col(C, "task"), X.col(C, "owner"), X.col(C, "due"), X.col(C, "status"), X.col(C, "blocker")
    open_by = {}
    for r in F.rows:
        open_by.setdefault(r["use_case"], []).append(r); open_by.setdefault(str(r["rule_id_triggered"]).split("+")[0], []).append(r)
    rows, n_open = [], 0
    for _, r in C.iterrows():
        task = str(r[ct]); st = str(r[cs]).strip(); bl = str(r[cb]) if cb else ""; src = "checklist"
        for rx, keys in DERIVE:
            if re.search(rx, task, re.I):
                hits = [f for k in keys for f in open_by.get(k, [])]
                if hits:
                    st = "Open - " + f"{len(hits)} item(s) in the Action Hub ({', '.join(sorted({h['use_case'] for h in hits}))})"; src = "books / FlowIQ"
                elif st.lower() != "done":
                    st = st + " (no open item found in the books)"; src = "books / FlowIQ"
                break
        done = st.lower().startswith("done")
        n_open += 0 if done else 1
        rows.append([task, str(r[co]) if co else "", str(r[cd]) if cd else "", st, bl, src])
    if not n_open: return "0 findings: every close task is done"
    due = [pd.to_datetime(x[2], errors="coerce") for x in rows]
    F.add(ID, f"Month-end close {D['asof'].strftime('%b %Y')}: {n_open} of {len(rows)} task(s) open", 0.0, 0.0, "UC26.close_open", "Close tasks not finished by their due dates",
          "; ".join(f"{x[0]}: {x[3]}" for x in rows if not x[3].lower().startswith("done"))[:600], "Close checklist + Tally",
          "Close board: chase each owner; finance head signs off when all tasks are done", f"UC26|{D['asof'].strftime('%Y-%m')}", party="Month-end close",
          risk="control_violation", severity="medium", floor=0, extra="subtype=close;rows=" + X.enc_rows(rows))
    return ""


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]
    A = X.action(x, "close_reminder", "Close board reminder", X.who(x, "finance_head"), X.who(x, "accountant"), ["Task", "Owner", "Due", "Status", "Blocker", "Status from"], rows,
                 f"Month-end close status - {co}", f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease follow up with each owner; items marked 'in the Action Hub' have a prepared action.\n"
                 f"Record the decision: {{RESPOND}}\n\nFinance, {co}", ["Close completed", "Close extended"], "Board sent to the finance head", 1,
                 "Needs a person to finish (owners complete the tasks)", "Every task shows Done")
    return A, X.checks(f), "Month-end close not complete"
