"""actionable_report.py - the Actionable Report (weekly / monthly) for CEO / CFO, built only from FlowIQ's own data.

What it answers for the period: what we found, what we did (actions approved and sent), what came back (replies, decisions,
receipts and corrections seen in Tally), follow-ups and promises, what got resolved and closed, what is still waiting, and the
money impact (identified / actioned / realised, DSO, DPO, overdue receivables and payables at start vs end).

Generic by design: use-case names come from the company's rules (UC1-UC5 + any plug-in use case), action names from
action_engine.TYPE_LABEL (unknown types get a readable fallback), so a new use case or action type needs no change here.

Sources (per company):  state/snapshots/*.json, sync/sync_log.csv, sync/changes_log.csv, actions/actions.json,
actions/db_export.json (Action Hub decisions), actions/prepared_actions.json, evidence/replies.csv, review/review_log.csv,
data/balances/<date>/bills_receivable.csv + bills_payable.csv, findings/findings_latest.csv.

Periods: weekly = the 7 days ending on the latest synced day; monthly = the 30 days ending on it, with one actions sheet per week.
Usage: python scripts/actionable_report.py <company_id> [weekly|monthly] [out.xlsx]
"""
import datetime as dt, glob, json, os, re, sys
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, read_csv, read_json, fnum, inr, now, company_alias

BRAND = "FlowIQ"
INK, MUTED, HEAD_BG, SEC_BG, LINE = "1F2937", "6B7280", "1E3A5F", "E8EEF5", "D1D5DB"
GOOD, BAD = "047857", "B91C1C"
FMT_INR = '[$₹-4009]#,##,##0;-[$₹-4009]#,##,##0;"-"'


def brand(v):
    """Reports never name the underlying assistant: every 'Claude' / 'Claude Cowork' reads FlowIQ."""
    return re.sub(r"Claude(\s+Cowork)?", BRAND, v) if isinstance(v, str) else v


def rs(x): return "₹" + inr(fnum(x))
def D(s):
    try: return dt.date.fromisoformat(str(s)[:10])
    except Exception: return None
def fd(s):
    d = D(s); return d.strftime("%d-%b-%Y") if d else (str(s) if s not in (None, "nan") else "")
def inside(s, a, b):
    d = D(s); return bool(d and a <= d <= b)


def type_label(t):
    try:
        from action_engine import TYPE_LABEL
    except Exception:
        TYPE_LABEL = {}
    return TYPE_LABEL.get(t) or str(t or "Action").replace("_", " ").capitalize()


def uc_label(cid):
    try:
        from generate_mis import uc_names
        names = uc_names(cid)[0]
    except Exception:
        names = {}
    return lambda uc: f"{uc} {names[uc]}" if uc in names else str(uc or "")


# ------------------------------------------------------------------ data
class Data:
    def __init__(self, cid):
        self.cid = cid
        self.snaps = sorted((read_json(p) for p in glob.glob(os.path.join(cdir(cid, "state", "snapshots"), "*.json"))), key=lambda s: s.get("at", ""))
        if not self.snaps: raise RuntimeError("no synced data yet - run the pipeline first")
        self.acts = read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])
        self.A = {a["finding_id"]: a for a in self.acts}
        self.resp = read_json(cdir(cid, "actions", "db_export.json"), {}).get("responses", []) or []
        self.prep = read_json(cdir(cid, "actions", "prepared_actions.json"), {}).get("prepared", {}) or {}
        self.replies = read_csv(cdir(cid, "evidence", "replies.csv"))
        self.review = read_csv(cdir(cid, "review", "review_log.csv"))
        self.sync = read_csv(cdir(cid, "sync", "sync_log.csv"))
        ch = read_csv(cdir(cid, "sync", "changes_log.csv"))
        self.vch = ch[ch["table"] == "vouchers"].copy() if not ch.empty and "table" in ch else pd.DataFrame()
        self.masters = ch[ch["table"] != "vouchers"].copy() if not ch.empty and "table" in ch else pd.DataFrame()
        self.F = read_csv(cdir(cid, "findings", "findings_latest.csv"))
        self.fin = {}                                        # every finding ever seen: id -> uc, party, title, amount
        for s in self.snaps:
            for f in s.get("findings", []): self.fin[f["id"]] = f
        if not self.F.empty:
            for f in self.F.to_dict("records"):
                self.fin.setdefault(f["finding_id"], {"id": f["finding_id"], "uc": f.get("use_case"), "party": f.get("party", ""), "title": f.get("title", ""), "amount": fnum(f.get("amount_at_stake"))})
        self.bal = sorted(glob.glob(os.path.join(cdir(cid, "data", "balances"), "*")))
        self.end = max(D(s.get("at")) for s in self.snaps)

    def finding(self, fid):
        f = self.fin.get(fid, {}); a = self.A.get(fid, {})
        return {"uc": a.get("use_case") or f.get("uc", ""), "party": a.get("party") or f.get("party", ""), "title": f.get("title", ""), "amount": fnum(a.get("amount") or f.get("amount"))}

    def snap_at(self, day, before=False):
        """Latest snapshot on (or strictly before) a day; None if there is none."""
        ok = [s for s in self.snaps if (D(s["at"]) < day if before else D(s["at"]) <= day)]
        return ok[-1] if ok else None

    def bills(self, day, kind):
        dirs = [p for p in self.bal if D(os.path.basename(p)) and D(os.path.basename(p)) <= day]
        if not dirs: return pd.DataFrame(), None
        b = read_csv(os.path.join(dirs[-1], f"bills_{kind}.csv"))
        if not b.empty:
            b["o"] = b["outstanding"].map(fnum); b["d"] = b["overdue_days"].map(fnum)
        return b, os.path.basename(dirs[-1])

    def receipts(self, a, b, parties=None):
        """New receipts / credit notes seen in Tally in the window (from the sync change log)."""
        v = self.vch
        if v.empty: return []
        v = v[(v["change"] == "new") & v["base_type"].isin(["Receipt", "Credit Note"])]
        v = v[v["detected_at"].map(lambda x: inside(x, a, b))]
        if parties is not None: v = v[v["party"].isin(parties)]
        return v.to_dict("records")


# ------------------------------------------------------------------ sheet writer
class Sheet:
    def __init__(self, wb, name, widths):
        self.ws = wb.create_sheet(name[:31]); self.r = 1
        for i, w in enumerate(widths, 1): self.ws.column_dimensions[get_column_letter(i)].width = w
        self.ws.sheet_view.showGridLines = False; self.ncol = len(widths)

    def cell(self, r, c, v, **st):
        x = self.ws.cell(r, c, brand(v))
        x.font = Font(name="Arial", size=st.get("size", 10), bold=st.get("bold", False), color=st.get("color", INK), italic=st.get("italic", False))
        x.alignment = Alignment(vertical="top", wrap_text=st.get("wrap", True), horizontal=st.get("h"))
        if st.get("fill"): x.fill = PatternFill("solid", fgColor=st["fill"])
        if st.get("fmt"): x.number_format = st["fmt"]
        if st.get("border"): x.border = Border(bottom=Side(style="thin", color=LINE))
        return x

    def title(self, text, sub=""):
        self.cell(self.r, 1, text, size=14, bold=True, wrap=False); self.r += 1
        if sub: self.cell(self.r, 1, sub, color=MUTED, italic=True, wrap=False); self.r += 1
        self.r += 1

    def section(self, text, note=""):
        for c in range(1, self.ncol + 1): self.cell(self.r, c, None, fill=SEC_BG)
        self.cell(self.r, 1, text, bold=True, size=11, fill=SEC_BG, wrap=False); self.r += 1
        if note: self.cell(self.r, 1, note, color=MUTED, italic=True, wrap=False); self.r += 1

    def table(self, head, rows, money=(), empty="Nothing in this period."):
        for c, h in enumerate(head, 1): self.cell(self.r, c, h, bold=True, color="FFFFFF", fill=HEAD_BG)
        self.r += 1; first = self.r
        if not rows:
            self.cell(self.r, 1, empty, color=MUTED, italic=True, wrap=False); self.r += 2; return first, first
        for row in rows:
            for c, v in enumerate(row, 1):
                self.cell(self.r, c, v, fmt=FMT_INR if (c - 1) in money else None, border=True, h="right" if (c - 1) in money else None)
            self.r += 1
        last = self.r - 1; self.r += 1
        return first, last

    def total(self, label, col_letters, first, last):
        self.r -= 1
        self.cell(self.r, 1, label, bold=True)
        for L in col_letters:
            c = self.ws[f"{L}{self.r}"]; c.value = f"=SUM({L}{first}:{L}{last})"
            c.font = Font(name="Arial", size=10, bold=True, color=INK); c.number_format = FMT_INR
        self.r += 2


# ------------------------------------------------------------------ report pieces
def kpis(X, a, b):
    s0 = X.snap_at(a, before=True); s1 = X.snap_at(b)
    first = s0 is None
    s0 = s0 or X.snap_at(a) or X.snaps[0]
    t0, t1 = (s0.get("outcomes") or {}).get("total", {}), (s1.get("outcomes") or {}).get("total", {})
    r0, d0 = X.bills(D(s0["at"]), "receivable"); r1, d1 = X.bills(b, "receivable")
    p0, _ = X.bills(D(s0["at"]), "payable"); p1, _ = X.bills(b, "payable")
    od = lambda df: float(df.loc[df["d"] > 0, "o"].sum()) if not df.empty else None
    tot = lambda df: float(df["o"].sum()) if not df.empty else None
    openf = lambda s: [f for f in s.get("findings", []) if f.get("status") != "Closed"]
    # the position figures come from the same daily history as the dashboard, the Impact report and the Action report
    import glob as _g
    days_ = sorted((json.load(open(p_)) for p_ in _g.glob(cdir(X.cid, "history", "daily", "*.json"))), key=lambda d_: d_["date"])
    def day_at(t, before=False):
        c_ = [d_ for d_ in days_ if (d_["date"] < t.isoformat() if before else d_["date"] <= t.isoformat())]
        return c_[-1] if c_ else (days_[0] if days_ else None)
    h0, h1 = day_at(D(s0["at"]) if not first else a, before=not first), day_at(b)
    if h0 and h1:
        gv = lambda h, *k: (lambda v: fnum(v) if v is not None else None)(__import__("functools").reduce(lambda o, x: (o or {}).get(x), k, h))
        rows = [("Money identified by FlowIQ (cumulative)", fnum(t0.get("identified")), fnum(t1.get("identified")), True),
                ("Money actioned (cumulative)", fnum(t0.get("actioned")), fnum(t1.get("actioned")), True),
                ("Achieved to date (part payments included)", gv(h0, "actions", "realised"), gv(h1, "actions", "realised"), True),
                ("Open issues (count)", gv(h0, "findings", "open"), gv(h1, "findings", "open"), False),
                ("Open issues (value at stake)", gv(h0, "findings", "at_stake"), gv(h1, "findings", "at_stake"), True),
                ("Receivables (ledger balance)", gv(h0, "position", "receivables"), gv(h1, "position", "receivables"), True),
                ("Receivables overdue (bill-wise)", gv(h0, "receivables", "overdue"), gv(h1, "receivables", "overdue"), True),
                ("Payables (ledger balance)", gv(h0, "position", "payables"), gv(h1, "position", "payables"), True),
                ("Payables overdue (bill-wise)", gv(h0, "payables", "overdue"), gv(h1, "payables", "overdue"), True),
                ("DSO (days)", gv(h0, "position", "dso"), gv(h1, "position", "dso"), False), ("DPO (days)", gv(h0, "position", "dpo"), gv(h1, "position", "dpo"), False)]
        return s0, s1, first, rows, (r0, r1)
    rows = [("Money identified by FlowIQ (cumulative)", fnum(t0.get("identified")), fnum(t1.get("identified")), True),
            ("Money actioned (cumulative)", fnum(t0.get("actioned")), fnum(t1.get("actioned")), True),
            ("Money realised (cumulative)", fnum(t0.get("realised")), fnum(t1.get("realised")), True),
            ("Open issues (count)", len(openf(s0)), len(openf(s1)), False),
            ("Open issues (value at stake)", sum(fnum(f["amount"]) for f in openf(s0)), sum(fnum(f["amount"]) for f in openf(s1)), True),
            ("Receivables outstanding", tot(r0), tot(r1), True), ("Receivables overdue", od(r0), od(r1), True),
            ("Payables outstanding", tot(p0), tot(p1), True), ("Payables overdue", od(p0), od(p1), True),
            ("DSO (days)", s0.get("dso"), s1.get("dso"), False), ("DPO (days)", s0.get("dpo"), s1.get("dpo"), False)]
    return s0, s1, first, rows, (r0, r1)


def recovery(r0, r1):
    """Bill-wise: how much of the receivables overdue at the start has been settled by the end (receipts or credit notes)."""
    if r0 is None or r0.empty: return []
    r0 = r0[(r0["d"] > 0) & (r0["o"] > 0)]
    o0 = r0.groupby("party").agg(o=("o", "sum"), n=("bill_ref", "count"))
    k1 = {} if r1 is None or r1.empty else {(p, str(br)): o for p, br, o in zip(r1["party"], r1["bill_ref"], r1["o"])}
    out = []
    for p, g in r0.groupby("party"):
        settled = sum(max(0.0, o - k1.get((p, str(br)), 0.0)) for br, o in zip(g["bill_ref"], g["o"]))
        out.append((p, int(o0.loc[p, "n"]), float(o0.loc[p, "o"]), settled))
    out.sort(key=lambda x: -x[2])
    return out


def week_actions(X, a, b, U):
    """The six sections of an actions report for the window a..b (dates, inclusive)."""
    acts = X.acts
    taken = [x for x in acts if inside(x.get("executed_at"), a, b)]
    parties = {x.get("party") for x in acts if D(x.get("executed_at")) and D(x.get("executed_at")) <= b}
    puc = {}
    for x in sorted(acts, key=lambda x: x.get("use_case", "")): puc.setdefault(x.get("party"), x.get("use_case"))
    res = []
    for r in X.resp:
        if inside(r.get("at"), a, b):
            f = X.finding(r.get("finding_id"))
            res.append((fd(r["at"]), U(f["uc"]), f["party"], "Decision recorded in the Action Hub", f"{r.get('choice', '')}: {r.get('note', '')}", str(r.get("by", "")).replace(" (Action Hub)", ""), None))
    if not X.replies.empty:
        for r in X.replies.to_dict("records"):
            if inside(r.get("date"), a, b) and r.get("party") in parties:
                res.append((fd(r["date"]), U(puc.get(r["party"])), r["party"], "Reply from the party: " + str(r.get("type", "")).replace("_", " "), r.get("summary", ""), r.get("source", ""), fnum(r.get("promised_amount")) or None))
    for v in X.receipts(a, b, parties):
        res.append((fd(v.get("detected_at")), U(puc.get(v.get("party"))), v.get("party", ""), f"{v.get('base_type')} seen in Tally", f"{v.get('voucher_type', '')} {v.get('voucher_no', '')} dated {fd(v.get('txn_date'))}", "Tally sync", fnum(v.get("amount"))))
    res.sort(key=lambda x: (dt.datetime.strptime(x[0], "%d-%b-%Y") if x[0] else dt.datetime.min, x[2]))
    fu = []
    for x in acts:
        for f_ in x.get("followups", []) or []:
            if inside(f_.get("date"), a, b): fu.append((fd(f_["date"]), U(x.get("use_case")), x.get("party", ""), type_label(x.get("type")), f_.get("how", ""), f_.get("note", ""), promise_check(X, x, b)))
        pr = x.get("promise") or {}
        if pr.get("date") and inside(pr["date"], a, b) and not any(inside(f_.get("date"), a, b) for f_ in x.get("followups", []) or []):
            fu.append((fd(pr["date"]), U(x.get("use_case")), x.get("party", ""), type_label(x.get("type")), "Promise due", f"Promised {rs(pr.get('amount'))} by {fd(pr['date'])}", promise_check(X, x, b)))
    closed = [x for x in acts if x.get("status") == "Closed" and inside(x.get("closed_on"), a, b)]
    heard = {r.get("finding_id") for r in X.resp if D(r.get("at")) and D(r.get("at")) <= b}
    hparty = {r.get("party") for r in (X.replies.to_dict("records") if not X.replies.empty else []) if D(r.get("date")) and D(r.get("date")) <= b}
    hparty |= {v.get("party") for v in X.receipts(dt.date(1900, 1, 1), b)}
    silent = [x for x in acts if D(x.get("executed_at")) and D(x.get("executed_at")) <= b and not (x.get("status") == "Closed" and D(x.get("closed_on")) and D(x.get("closed_on")) <= b)
              and x["finding_id"] not in heard and x.get("party") not in hparty and fnum(x.get("realised_so_far")) == 0]
    return taken, res, fu, closed, silent


def promise_check(X, x, upto):
    pr = x.get("promise") or {}
    if not pr.get("date"): return ""
    pd_ = D(pr["date"])
    if pd_ and pd_ > upto: return f"Promise of {rs(pr.get('amount'))} due {fd(pr['date'])}"
    got = sum(fnum(v.get("amount")) for v in X.receipts(pd_ - dt.timedelta(days=3), upto, {x.get("party")})) if pd_ else 0
    if got >= fnum(pr.get("amount")) * 0.99 and not x.get("broken_promise"): return f"Promise kept: {rs(got)} received"
    if x.get("broken_promise") or got < fnum(pr.get("amount")) * 0.99:
        return f"Promise not met: {rs(got)} of {rs(pr.get('amount'))} received by {fd(upto)}"
    return ""


def pending_now(X, U):
    """Reviewed-and-kept issues with no action yet (waiting for approval) and those needing information. Current position."""
    try:
        import finding_review; K = finding_review.kept(X.cid, X.F)
    except Exception:
        K = X.F
    if K is None or K.empty: return [], []
    wait, info = [], []
    for f in K.to_dict("records"):
        fid = f["finding_id"]; a = X.A.get(fid, {}); p = X.prep.get(fid, {})
        if a.get("status") not in (None, "Ready", "Failed"): continue
        row = (U(f.get("use_case")), f.get("party", ""), f.get("title", ""), fnum(f.get("amount_at_stake")), (p.get("line") or ""))
        (info if (p.get("action") or {}).get("needs_info") else wait).append(row)
    wait.sort(key=lambda r: -r[3]); info.sort(key=lambda r: -r[3])
    return wait, info


def actions_sheet(wb, X, U, name, a, b):
    S = Sheet(wb, name, [14, 24, 30, 26, 46, 18, 16])
    S.title(f"{name} - {X.company}", f"{fd(a)} to {fd(b)}  ·  prepared by {BRAND} on {fd(dt.date.today())}")
    rv = X.review[X.review["at"].map(lambda x: inside(x, a, b))] if not X.review.empty else X.review
    S.section("Review summary", f"Every new issue is reviewed by {BRAND} before it can reach the Action Hub.")
    if rv.empty:
        S.cell(S.r, 1, "No new issues were reviewed in this period.", color=MUTED, italic=True, wrap=False); S.r += 2
    else:
        g = rv.groupby(["use_case", "decision"]).agg(n=("finding_id", "count"), amt=("amount", lambda s: sum(fnum(x) for x in s))).reset_index()
        rows = [(U(r.use_case), "Kept (sent for action)" if r.decision == "keep" else "Dropped (not a real issue)", int(r.n), r.amt) for r in g.itertuples()]
        f, l = S.table(["Use case", "Decision", "Issues", "Value"], rows, money=(3,)); S.total("Total", ["D"], f, l)
    taken, res, fu, closed, silent = week_actions(X, a, b, U)
    S.section("1. Actions taken", "Approved in the Action Hub and sent / assigned in this period.")
    rows = [(fd(x.get("executed_at")), U(x.get("use_case")), x.get("party", ""), type_label(x.get("type")), x.get("subject") or X.finding(x["finding_id"])["title"],
             x.get("channel", ""), fnum(x.get("amount"))) for x in sorted(taken, key=lambda x: x.get("executed_at", ""))]
    f, l = S.table(["Date", "Use case", "Party", "Action", "What was done", "Channel", "Amount"], rows, money=(6,))
    if rows: S.total("Total actioned", ["G"], f, l)
    S.section("2. Results received", "Replies, decisions and the receipts / credit notes that arrived in Tally for parties we acted on.")
    f, l = S.table(["Date", "Use case", "Party", "Result", "Details", "Source", "Amount"], res, money=(6,))
    S.section("3. Follow-ups", "Follow-ups made, and promises to pay checked against the receipts in Tally.")
    S.table(["Date", "Use case", "Party", "Action", "How", "Note", "Promise check"], fu)
    S.section("4. Issues resolved and closed", "Closed only when Tally shows the result (receipt, credit / debit note, cancelled entry, corrected master).")
    rows = [(fd(x.get("closed_on")), U(x.get("use_case")), x.get("party", ""), type_label(x.get("type")), x.get("closed_reason", ""), (x.get("proof") or "")[:300], fnum(x.get("realised")))
            for x in sorted(closed, key=lambda x: x.get("closed_on", ""))]
    f, l = S.table(["Closed on", "Use case", "Party", "Action", "Why closed", "Proof in Tally", "Realised"], rows, money=(6,))
    if rows: S.total("Total realised", ["G"], f, l)
    S.section("5. Actions without results yet", f"Sent on or before {fd(b)}, with no reply, decision or Tally result so far - next follow-up needed.")
    rows = [(fd(x.get("executed_at")), U(x.get("use_case")), x.get("party", ""), type_label(x.get("type")), x.get("channel", ""),
             fd(x.get("followup_on")) if x.get("followup_on") else "", fnum(x.get("amount"))) for x in sorted(silent, key=lambda x: -fnum(x.get("amount")))]
    f, l = S.table(["Sent on", "Use case", "Party", "Action", "Channel", "Follow up on", "Amount"], rows, money=(6,))
    if rows: S.total("Total waiting", ["G"], f, l)
    return S


def summary_sheet(wb, X, U, a, b, period):
    S = Sheet(wb, "Summary", [44, 20, 20, 20, 16])
    S.title(f"{X.company} - Actionable report ({period}, {fd(a)} to {fd(b)})", f"Built by {BRAND} from the Tally data synced up to {fd(b)} and the Action Hub.  Generated {now().replace('T', ' ')}.")
    s0, s1, first, rows, (r0, r1) = kpis(X, a, b)
    S.section("Headline numbers - start vs end of the period",
              ("No sync before this period: the start column is the first sync, " + fd(s0["at"]) + "." if first else f"Start = position on {fd(s0['at'])}, end = {fd(s1['at'])}."))
    S.cell(S.r, 1, "Measure", bold=True, color="FFFFFF", fill=HEAD_BG); S.cell(S.r, 2, f"Start ({fd(s0['at'])})", bold=True, color="FFFFFF", fill=HEAD_BG)
    S.cell(S.r, 3, f"End ({fd(s1['at'])})", bold=True, color="FFFFFF", fill=HEAD_BG); S.cell(S.r, 4, "Change", bold=True, color="FFFFFF", fill=HEAD_BG); S.r += 1
    for label, v0, v1, money in rows:
        S.cell(S.r, 1, label, border=True)
        fmt = FMT_INR if money else "0.0"
        S.cell(S.r, 2, v0 if v0 is not None else "n/a", fmt=fmt, border=True, h="right"); S.cell(S.r, 3, v1 if v1 is not None else "n/a", fmt=fmt, border=True, h="right")
        c = S.cell(S.r, 4, f'=IF(AND(ISNUMBER(B{S.r}),ISNUMBER(C{S.r})),C{S.r}-B{S.r},"n/a")', fmt=fmt if money else '+0.0;-0.0;0', border=True, h="right")
        S.r += 1
    S.r += 1
    # what the period delivered
    taken, res, fu, closed, silent = week_actions(X, a, b, U)
    S.section("What this period delivered")
    rows = [("Actions taken", len(taken), sum(fnum(x.get("amount")) for x in taken)),
            ("Results received (replies, decisions, receipts)", len(res), sum(fnum(r[6]) for r in res if r[6])),
            ("Follow-ups and promise checks", len(fu), None),
            ("Issues resolved and closed", len(closed), sum(fnum(x.get("realised")) for x in closed)),
            ("Actions still without a result", len(silent), sum(fnum(x.get("amount")) for x in silent))]
    S.table(["Item", "Count", "Value"], rows, money=(2,))
    # receivables recovery
    rec = recovery(r0, r1)
    S.section("Recovery of receivables that were overdue at the start", "Bill-wise: settled = reduction in each start-overdue bill by the end (receipts or credit notes).")
    f, l = S.table(["Customer", "Overdue bills", "Overdue at start", "Settled by end", "Settled %"], [(p, n, o, s_, None) for p, n, o, s_ in rec[:25]], money=(2, 3))
    if rec:
        for r_ in range(f, l + 1): S.cell(r_, 5, f"=IF(C{r_}=0,0,D{r_}/C{r_})", fmt="0%", border=True, h="right")
        S.total(f"Total (top {min(25, len(rec))} customers)", ["C", "D"], f, l)
    # by use case
    from generate_mis import changes_between
    ch = changes_between(X.cid, X.snap_at(a, before=True), s1)
    bu0, bu1 = ((s0.get("outcomes") or {}).get("by_use_case", {}) if not first else {}), (s1.get("outcomes") or {}).get("by_use_case", {})
    ucs = sorted(set(bu1) | {f["uc"] for f in ch["new"]} | {X.finding(c["id"])["uc"] for c in ch["closed"]}, key=lambda u: (len(u), u))
    S.section("By use case", "New = found in this period; Closed = resolved in this period; money columns are cumulative at the end and the change in the period.")
    rows = []
    for u in ucs:
        e, s_ = bu1.get(u, {}), bu0.get(u, {})
        rows.append((U(u), sum(1 for f in ch["new"] if f["uc"] == u), sum(1 for c in ch["closed"] if X.finding(c["id"])["uc"] == u),
                     fnum(e.get("identified")), fnum(e.get("actioned")), fnum(e.get("realised")), fnum(e.get("realised")) - fnum(s_.get("realised"))))
    S.ws.column_dimensions["F"].width = 18; S.ws.column_dimensions["G"].width = 18
    S.ncol = 7
    f, l = S.table(["Use case", "New", "Closed", "Identified", "Actioned", "Realised", "Realised in period"], rows, money=(3, 4, 5, 6))
    if rows: S.total("Total", ["D", "E", "F", "G"], f, l)
    # pending
    wait, info = pending_now(X, U)
    S.section("Waiting for your decision (current position)", "Reviewed issues ready in the Action Hub, not approved yet.")
    f, l = S.table(["Use case", "Party", "Issue", "Value", "Suggested action"], wait[:30], money=(3,), empty="Nothing is waiting for approval.")
    if wait: S.total(f"Total ({len(wait)} issues)" + (" - top 30 shown" if len(wait) > 30 else ""), ["D"], f, l)
    S.section("Needs information before it can be actioned")
    f, l = S.table(["Use case", "Party", "Issue", "Value", "What is missing"], info[:30], money=(3,), empty="Nothing is waiting for information.")
    return S


def tracker_sheet(wb, X, U, b):
    S = Sheet(wb, "Use-case tracker", [18, 28, 50, 16, 26, 22, 14, 16])
    S.title("Use-case tracker - every issue and where it stands", f"Position at {fd(b)}.")
    rows = []
    last = X.snap_at(b) or X.snaps[-1]
    for f in last.get("findings", []):
        a = X.A.get(f["id"], {})
        rows.append((U(f.get("uc")), f.get("party", ""), f.get("title", ""), fnum(f.get("amount")), type_label(a.get("type")) if a else "Not actioned yet",
                     {"Waiting for Tally confirmation": "Sent - waiting for the result"}.get(a.get("status"), a.get("status")) or f.get("status", ""), fd(a.get("executed_at")) if a.get("executed_at") else "", fnum(a.get("realised") or a.get("realised_so_far"))))
    rows.sort(key=lambda r: (r[0], -r[3]))
    f_, l = S.table(["Use case", "Party", "Issue", "At stake", "Action", "Status", "Actioned on", "Realised"], rows, money=(3, 7))
    if rows: S.total("Total", ["D", "H"], f_, l)


def tally_sheet(wb, X, a, b):
    S = Sheet(wb, "Tally changes", [14, 14, 22, 26, 22, 30, 16, 36])
    S.title("Changes found in Tally", f"New, edited, cancelled and deleted vouchers detected by the sync between {fd(a)} and {fd(b)}.")
    v = X.vch
    if not v.empty: v = v[v["detected_at"].map(lambda x: inside(x, a, b))]
    rows = [] if v.empty else [(fd(r.get("detected_at")), str(r.get("change", "")).replace("_", " "), r.get("voucher_type", ""), r.get("voucher_no", ""), fd(r.get("txn_date")),
                                r.get("party", ""), fnum(r.get("amount")), str(r.get("changed_fields", "") if str(r.get("changed_fields", "")) != "nan" else "")[:200]) for r in v.to_dict("records")]
    summ = [] if v.empty else [(k[0], k[1].replace("_", " "), n) for k, n in v.groupby(["base_type", "change"]).size().items()]
    S.section("Summary")
    S.table(["Voucher class", "Change", "Count"], summ)
    m = X.masters
    if not m.empty: m = m[m["detected_at"].map(lambda x: inside(x, a, b))]
    S.cell(S.r, 1, f"Master changes (ledgers, groups, items) in the period: {0 if m.empty else len(m)}", color=MUTED, italic=True, wrap=False); S.r += 2
    S.section("Detail (corrections back-dated before the period are flagged by their voucher date)")
    S.table(["Seen on", "Change", "Voucher type", "Voucher no", "Voucher date", "Party", "Amount", "Fields changed"], rows[:2000], money=(6,))


def sync_sheet(wb, X, a, b):
    S = Sheet(wb, "Sync log", [22, 14, 20, 12, 10, 10, 10, 16])
    S.title("Sync log", f"Every Tally sync in the period ({fd(a)} to {fd(b)}).")
    s = X.sync
    if not s.empty: s = s[s["started_at"].map(lambda x: inside(x, a, b))]
    rows = [] if s.empty else [(str(r.get("started_at", "")).replace("T", " "), r.get("run_type", ""), r.get("status", ""), int(fnum(r.get("new"))), int(fnum(r.get("modified"))),
                                int(fnum(r.get("cancelled"))), int(fnum(r.get("masters_changed"))), r.get("reconciliation_status", "")) for r in s.to_dict("records")]
    S.table(["Started", "Type", "Status", "New", "Edited", "Cancelled", "Masters", "Reconciliation"], rows)


def review_sheet(wb, X, a, b):
    S = Sheet(wb, f"{BRAND} Review Log", [18, 16, 14, 10, 50, 16, 60])
    S.title(f"{BRAND} Review Log", "Every issue reviewed in the period, with the decision and the reason.")
    r = X.review
    if not r.empty: r = r[r["at"].map(lambda x: inside(x, a, b))]
    rows = [] if r.empty else [(str(x.get("at", "")).replace("T", " "), brand(str(x.get("by", BRAND))), x.get("finding_id", ""), x.get("use_case", ""), x.get("title", ""),
                                fnum(x.get("amount")), ("Kept: " if x.get("decision") == "keep" else "Dropped: ") + str(x.get("reason", ""))) for x in r.to_dict("records")]
    S.table(["Reviewed at", "Reviewed by", "Issue", "Use case", "Issue title", "Value", "Decision and reason"], rows, money=(5,))


def window(X, period):
    b = X.end
    a = b - dt.timedelta(days=6 if period == "weekly" else 29)
    return a, b


def build(cid, period="weekly", path=None):
    """Writes the workbook and returns (path, covers-label). Raises if the company has no synced data yet."""
    X = Data(cid); X.company = company_alias(cid); U = uc_label(cid)
    a, b = window(X, period)
    path = path or cdir(cid, "reports", "download", f"actionable_{period}.xlsx")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    wb = Workbook(); wb.remove(wb.active)
    summary_sheet(wb, X, U, a, b, period)
    if period == "weekly":
        actions_sheet(wb, X, U, "Actions report", a, b)
    else:
        s, k = a, 1
        while s <= b:
            e = min(b, s + dt.timedelta(days=6))
            actions_sheet(wb, X, U, f"Week {k} actions report", s, e); s, k = e + dt.timedelta(days=1), k + 1
    tracker_sheet(wb, X, U, b); tally_sheet(wb, X, a, b); sync_sheet(wb, X, a, b); review_sheet(wb, X, a, b)
    for ws in wb.worksheets:
        ws.page_setup.orientation = "landscape"; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.freeze_panes = None
    wb.calculation.fullCalcOnLoad = True
    wb.properties.creator = BRAND; wb.properties.title = f"{X.company} actionable report ({period})"
    wb.save(path)
    try:
        from cfo_mis import recalc; recalc(path)
    except Exception:
        pass
    return path, f"{fd(a)} to {fd(b)}"


if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    print(build(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "weekly", sys.argv[3] if len(sys.argv) > 3 else None))
