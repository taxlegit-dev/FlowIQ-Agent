"""cfo_action_report.py - the Action Report for the CFO (PDF), built only from FlowIQ's own records.

Page 1 is the executive summary: key figures, two charts, the largest results, what is still outstanding and the
follow-ups waiting for approval - side by side for every company in the report. Then, for each company: position at the
start and end of the period, a week-by-week history, what was resolved, the complete follow-up history (every email,
WhatsApp message, reply and escalation, with date and time), and what is still open.

Written in plain business English: no internal codes or abbreviations; areas and actions use their full names.

Sources (per company): history/daily/<date>.json (position at the end of each day), comms/comm_log.json (follow-up
history), actions/actions.json (actions and results), findings/findings_latest.csv (open items).

Usage:  python scripts/cfo_action_report.py [weekly|monthly|YYYY-MM-DD:YYYY-MM-DD] [all|<company_id> ...] [--out file.pdf]
        build(cids, period, path) is also used by report_center.py (one company per download).
"""
import datetime as dt, glob, io, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, read_csv, read_json, fnum, inr, now, company_ids, company_alias, ROOT, rules

FOOT = ""   # per company: common.dataset_note(cid)
INK, MUT, LINE, BRAND, GOOD, BAD = "#1F2937", "#6B7280", "#D9DEE3", "#0F5E5A", "#047857", "#B91C1C"
COLORS = ["#0F5E5A", "#C2410C", "#4F46E5", "#A16207"]


# ----------------------------------------------------------------------------- small helpers
def D(s):
    try: return dt.date.fromisoformat(str(s)[:10])
    except Exception: return None
def fd(s, year=False):
    d = D(s); return (d.strftime("%d %b %Y") if year else d.strftime("%d %b")).lstrip("0") if d else ""
def ft(s):
    s = str(s or ""); d = D(s)
    if not d: return ""
    return fd(s) + (", " + s[11:16] if len(s) >= 16 and s[13:14] == ":" and s[11:16] != "00:00" else "")
def money(x):
    x = fnum(x); a = abs(x); sg = "-" if x < 0 else ""
    if a >= 1e7: return f"{sg}₹{a/1e7:,.2f} crore"
    if a >= 1e5: return f"{sg}₹{a/1e5:,.2f} lakh"
    return f"{sg}₹{inr(a)}"
def short(x):
    x = fnum(x); a = abs(x); sg = "-" if x < 0 else ""
    return f"{sg}₹{a/1e7:,.2f} Cr" if a >= 1e7 else f"{sg}₹{a/1e5:,.1f} L" if a >= 1e5 else f"{sg}₹{inr(a)}"
def g(s, *path):
    for p in path: s = (s or {}).get(p) if isinstance(s, dict) else None
    return s


PLAIN_AREA = {"UC1": "Late-paying customers", "UC2": "Over credit limit", "UC3": "Selling to late payers", "UC4": "Duplicate entries", "UC5": "Supplier payment timing", "UC6": "GST credit at risk", "UC7": "Bills not matching orders", "UC8": "Sales invoice errors", "UC9": "Amazon marketplace reconciliation", "UC11": "Material reorder from the bill of materials", "UC17": "Tax deducted at source compliance", "UC29": "Work-in-progress valuation", "UC30": "Inventory valuation", "UC33": "Month-end accruals, provisions and prepaid expenses", "UC38": "GST sales reconciliation"}
PLAIN_TYPE = {"cash_limit_review": "Cash payment limit review (income tax)", "grn_check": "Goods-received check (internal)",
              "gst_books_correction": "GST correction in the books", "debit_note_request": "Debit-note request and bill on hold",
              "refund_request": "Refund or credit-note request", "amazon_claim": "Amazon claim (Seller Support case)"}


NOCASH = {"penalty_flag", "late_payment_note", "grn_process_note", "early_payment_note", "credit_alert", "allocation_request", "dues_review", "grn_check", "dispatch_hold"}

AMZ_OPS = {"UC47", "UC48", "UC49", "UC50", "UC51", "UC52", "UC54"}   # Amazon marketplace operations


def zero_note(a):
    """Why a closed action shows no money achieved - same wording as the dashboard."""
    r = str(a.get("closed_reason") or "")
    if r.startswith("Replaced by the latest review"): return "Replaced by a newer review"
    if r.startswith("Tally corrected - still open"): return "Books corrected; claim still open"
    if a.get("type") in NOCASH: return "Process fixed - no money involved"
    if a.get("use_case") in AMZ_OPS:
        if "decision recorded" in r.lower(): return "Decision recorded - the effect shows in later months"
        return {"reorder_proposal": "Stock-out avoided - no money recovered", "gst_registration_review": "Compliance risk removed - no money involved",
                "accrual_journal": "Books corrected - no money recovered"}.get(a.get("type"), "Resolved - no money recovered")
    if any(k in str(a.get("type") or "") for k in ("gst_books_correction", "inventory_provision", "physical_stock", "production_variance", "margin_review")):
        return "Books corrected - no money recovered"
    return "Resolved - no money recovered"


def type_label(t):
    if t in PLAIN_TYPE: return PLAIN_TYPE[t]
    try:
        from action_engine import TYPE_LABEL
    except Exception:
        TYPE_LABEL = {}
    return TYPE_LABEL.get(t) or str(t or "Action").replace("_", " ").capitalize()


def area_names(cid):
    try:
        from generate_mis import uc_names
        return {**uc_names(cid)[0], **PLAIN_AREA}
    except Exception:
        return {}


# ----------------------------------------------------------------------------- data for one company
def load(cid, a, b):
    days = [read_json(p) for p in sorted(glob.glob(os.path.join(cdir(cid, "history", "daily"), "*.json")))]
    days = [x for x in days if x and D(x.get("date")) and D(x["date"]) <= b]
    if not days: return None
    start = ([x for x in days if D(x["date"]) <= a] or days)[-1]
    if D(start["date"]) > a: a = D(start["date"])
    end = days[-1]
    inside = [x for x in days if a < D(x["date"]) <= b]
    acts = read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])
    comm = read_json(cdir(cid, "comms", "comm_log.json"), {"actions": {}}).get("actions", {})
    fl = read_csv(cdir(cid, "findings", "findings_latest.csv"))
    return {"cid": cid, "name": company_alias(cid) or cid, "a": a, "b": D(end["date"]), "start": start, "end": end, "days": days,
            "inside": inside, "acts": acts, "comm": comm, "findings": fl, "areas": area_names(cid)}


def counts(days):
    k = {"approval": 0, "email": 0, "whatsapp": 0, "reply": 0, "decision": 0, "escalation": 0, "closed": 0, "tally": 0,
         "tally_amt": 0.0, "new": 0, "cancelled": 0, "changed": 0}
    for x in days:
        t = x.get("today") or {}
        for v in t.get("tally") or []:
            c = v.get("change"); k["new" if c == "new" else "cancelled" if c == "cancelled" else "changed"] += 1
        for e in t.get("events") or []:
            kd = e.get("kind")
            if kd == "reply" and e.get("label") == "Decision recorded": k["decision"] += 1
            elif kd in k: k[kd] += 1
            if kd == "tally": k["tally_amt"] += fnum(e.get("amount"))
    return k


POS = [("Receivables (ledger balance)", ("position", "receivables"), "m", -1), ("Overdue receivables", ("receivables", "overdue"), "m", -1),
       ("Receivables overdue more than 60 days", ("receivables", "over_60"), "m", -1), ("Payables (ledger balance)", ("position", "payables"), "m", 0),
       ("Payables overdue", ("payables", "overdue"), "m", -1), ("Cash and bank", ("position", "cash_bank"), "m", 1),
       ("Days sales outstanding (DSO)", ("position", "dso"), "d", -1), ("Open issues", ("findings", "open"), "n", -1),
       ("Money at stake in open issues", ("findings", "at_stake"), "m", -1),
       ("ACH (cumulative)", ("actions", "realised"), "m", 1), ("Actions closed (cumulative)", ("actions", "closed"), "n", 1)]


def fmtv(v, k):
    if v is None: return "-"
    return money(v) if k == "m" else f"{fnum(v):.1f} days" if k == "d" else f"{int(round(fnum(v))):,}"


def achieved_in(C, x):
    """(amount achieved by one action in the period, date of its last result): part payments by the day Tally showed them,
    plus the closing amount - the same increments as the Impact report's results."""
    tot, last, prev = 0.0, None, 0.0
    for r in x.get("realised_log") or []:
        amt = fnum(r.get("amount")) - prev; prev = fnum(r.get("amount")); d = D(r.get("at"))
        if amt and d and C["a"] < d <= C["b"]: tot += amt; last = d
    if x.get("status") == "Closed" and D(x.get("closed_on")) and C["a"] < D(x["closed_on"]) <= C["b"]:
        amt = fnum(x.get("realised")) - prev
        if amt: tot += amt; last = D(x["closed_on"])
    return round(tot, 2), last


def closed_in(C):
    out = []
    for x in C["acts"]:
        if x.get("status") == "Closed" and D(x.get("closed_on")) and C["a"] < D(x["closed_on"]) <= C["b"]:
            out.append(x)
    return sorted(out, key=lambda x: (-fnum(x.get("realised")), str(x.get("closed_on"))))


def open_items(C):
    f = C["findings"]
    if f is None or not len(f): return []
    closed = {x.get("finding_id") for x in C["acts"] if x.get("status") == "Closed"}
    rows = [r for _, r in f.iterrows() if r.get("finding_id") not in closed and str(r.get("counted_in_outcomes")) != "False"]
    return sorted(rows, key=lambda r: -fnum(r.get("amount_at_stake")))


def drafts(C):
    return [(fid, c) for fid, c in C["comm"].items() if c.get("draft")]


def weeks(C):
    out, s = [], C["a"] + dt.timedelta(days=1)
    while s <= C["b"]:
        e = min(s + dt.timedelta(days=6), C["b"]); out.append((s, e)); s = e + dt.timedelta(days=1)
    return out


def at(C, d):
    return ([x for x in C["days"] if D(x["date"]) <= d] or C["days"][:1])[-1]


# ----------------------------------------------------------------------------- charts (PNG in memory)
def charts(cos):
    import matplotlib; matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter
    out = []
    for title, path in (("Overdue receivables at the end of each day", ("receivables", "overdue")),
                        (ACH_LABEL[0] + " (cumulative)", ("actions", "realised"))):
        fig, ax = plt.subplots(figsize=(4.6, 2.35), dpi=200)
        for i, C in enumerate(cos):
            pts = [(D(x["date"]), fnum(g(x, *path)) / 1e5) for x in C["days"] if C["a"] <= D(x["date"]) <= C["b"]]
            if pts: ax.plot([p[0] for p in pts], [p[1] for p in pts], color=COLORS[i % 4], lw=1.8, label=C["name"])
        ax.set_title(title, fontsize=8.5, color=INK, loc="left")
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"₹{v:,.0f} L"))
        ax.tick_params(labelsize=6.5, colors=MUT)
        for s in ("top", "right"): ax.spines[s].set_visible(False)
        for s in ("left", "bottom"): ax.spines[s].set_color(LINE)
        ax.grid(axis="y", color="#EEF1F3", lw=0.6)
        import matplotlib.dates as mdates
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
        if len(cos) > 1: ax.legend(fontsize=6, frameon=False, loc="best")
        fig.tight_layout(); buf = io.BytesIO(); fig.savefig(buf, format="png"); plt.close(fig); buf.seek(0); out.append(buf)
    return out


# ----------------------------------------------------------------------------- PDF
def fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for d in ("/usr/share/fonts/truetype/dejavu", "C:/Windows/Fonts"):
        for reg, bd in (("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"), ("Nirmala.ttf", "NirmalaB.ttf")):
            if os.path.exists(os.path.join(d, reg)) and os.path.exists(os.path.join(d, bd)):
                pdfmetrics.registerFont(TTFont("R", os.path.join(d, reg))); pdfmetrics.registerFont(TTFont("R-B", os.path.join(d, bd)))
                return "R", "R-B"
    return "Helvetica", "Helvetica-Bold"


ACH_LABEL = ["Achieved - confirmed in Tally"]


def build(cids, period="monthly", path=None):
    ACH_LABEL[0] = "Achieved - confirmed in Tally or Amazon" if any((((rules(c).get("use_cases") or {}).get(u) or {}).get("enabled")) for c in (cids if isinstance(cids, (list, tuple)) else [cids]) for u in AMZ_OPS) else "Achieved - confirmed in Tally"
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer, Table, TableStyle, Image,
                                    PageBreak, KeepTogether, CondPageBreak)
    from xml.sax.saxutils import escape as X

    F, B = fonts()
    rupee = F != "Helvetica"
    def T(s): s = str(s if s is not None else ""); return X(s if rupee else s.replace("₹", "Rs "))
    # ---- period
    ends = []
    for c in cids:
        fs = sorted(glob.glob(os.path.join(cdir(c, "history", "daily"), "*.json")))
        if fs: ends.append(D(os.path.basename(fs[-1])[:10]))
    if not ends: raise RuntimeError("no daily history yet - the report needs at least one completed day")
    b = max(ends)
    if ":" in str(period):
        a0, b0 = str(period).split(":"); a, b = D(a0), min(D(b0), b)
    elif period == "weekly": a = b - dt.timedelta(days=7)
    else: a = b.replace(day=1)
    cos = [C for C in (load(c, a, b) for c in cids) if C]
    if not cos: raise RuntimeError("no daily history in this period")
    a = min(C["a"] for C in cos)
    label = f"{fd(a, True)} to {fd(b, True)}"

    st = lambda n, **k: ParagraphStyle(n, fontName=k.pop("font", F), textColor=colors.HexColor(k.pop("color", INK)), **k)
    H0 = st("h0", font=B, fontSize=17, leading=21); SUB = st("sub", fontSize=8.5, leading=11, color=MUT)
    H1 = st("h1", font=B, fontSize=13, leading=16, spaceBefore=4, spaceAfter=4, color=BRAND)
    H2 = st("h2", font=B, fontSize=10, leading=13, spaceBefore=8, spaceAfter=3)
    P = st("p", fontSize=8.4, leading=11); PS = st("ps", fontSize=7.4, leading=9.4); PSM = st("psm", fontSize=7.2, leading=9.2, color=MUT)
    KV = st("kv", font=B, fontSize=11.5, leading=14, color=BRAND); KL = st("kl", fontSize=7.2, leading=9, color=MUT)

    def table(rows, widths, head=True, num=(), zebra=True, small=False):
        cell = PS if small else P
        data = [[c if not isinstance(c, str) else Paragraph(T(c), cell) for c in r] for r in rows]
        if head: data[0] = [Paragraph(f"<font name='{B}'>{T(c)}</font>", PS) if isinstance(c, str) else c for c in rows[0]]
        t = Table(data, colWidths=widths, repeatRows=1 if head else 0)
        s = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.HexColor(LINE)),
             ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)]
        if head: s += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E7F0EF")), ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor(BRAND))]
        t.setStyle(TableStyle(s)); return t

    def numcell(v, good=None, delta=False, kind="m"):
        txt = (("+" if fnum(v) > 0 else "") if delta else "") + fmtv(v, kind)
        col = INK if not delta or not good or not fnum(v) else (GOOD if fnum(v) * good > 0 else BAD)
        return Paragraph(f"<para alignment='right'><font color='{col}'>{T(txt)}</font></para>", P)

    def tiles(items):
        cells = [[Paragraph(T(v), KV), Paragraph(T(l), KL)] for l, v in items]
        t = Table([[Table([[c[0]], [c[1]]], colWidths=[None]) for c in cells]], colWidths=[180 * mm / len(items)] * len(items))
        t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor(LINE)), ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor(LINE)),
                               ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F7FAF9")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        return t

    S = []
    names = ", ".join(C["name"] for C in cos)
    S += [Paragraph("Finance Action Report", H0), Paragraph(T(f"{names} · {label} · prepared {fd(now(), True)}"), SUB), Spacer(1, 6)]

    # ---------------- page 1: executive summary
    tot = lambda f: sum(fnum(f(C)) for C in cos)
    dl = lambda C, *p: fnum(g(C["end"], *p)) - fnum(g(C["start"], *p))
    ach, rec_d, od_d = tot(lambda C: dl(C, "actions", "realised")), tot(lambda C: dl(C, "receivables", "total")), tot(lambda C: dl(C, "receivables", "overdue"))
    K = {C["cid"]: counts(C["inside"]) for C in cos}
    closed_n = tot(lambda C: dl(C, "actions", "closed")); msgs = tot(lambda C: dl(C, "followups", "messages_sent"))
    replies = sum(K[c]["reply"] for c in K); stake = tot(lambda C: g(C["end"], "findings", "at_stake"))
    nd = sum(len(drafts(C)) for C in cos)
    S.append(Paragraph("Executive summary", H1))
    # the same five figures, two top-5 lists and follow-up line as the dashboard's Impact report
    cash = sum(K[c]["tally_amt"] for c in K); pays = sum(K[c]["tally"] for c in K)
    od0 = tot(lambda C: g(C["start"], "receivables", "overdue")); od1 = tot(lambda C: g(C["end"], "receivables", "overdue"))
    dsos = [(C["name"], fnum(g(C["start"], "position", "dso")), fnum(g(C["end"], "position", "dso"))) for C in cos if g(C["end"], "position", "dso") is not None]
    if len(dsos) == 1: dso_v, dso_s = f"{dsos[0][2]:.0f} days", f"was {dsos[0][1]:.0f} days on {fd(a)}"
    elif dsos: dso_v, dso_s = f"{min(x[2] for x in dsos):.0f} to {max(x[2] for x in dsos):.0f} days", "; ".join(f"{n.split()[0]} {e:.0f} (was {s0:.0f})" for n, s0, e in dsos)
    else: dso_v, dso_s = "-", ""
    open_n = tot(lambda C: g(C["end"], "findings", "open"))
    def tile2(items):
        cells = [Table([[Paragraph(T(l), KL)], [Paragraph(T(v), KV)], [Paragraph(T(sb), KL)]], colWidths=[None]) for l, v, sb in items]
        t = Table([cells], colWidths=[180 * mm / len(items)] * len(items))
        t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor(LINE)), ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor(LINE)),
                               ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F7FAF9")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        return t
    chg = od1 - od0
    S.append(tile2([(ACH_LABEL[0], money(ach), f"{int(closed_n):,} issues resolved"),
                    ("Collected after follow-up", money(cash), f"{pays} customer payments seen in Tally" if pays else "no customer payments in this period"),
                    ("Overdue receivables", money(od1), (f"{'down' if chg < 0 else 'up'} {money(abs(chg))} since {fd(a)}" if chg else "no change")),
                    ("Days sales outstanding", dso_v, dso_s),
                    ("Still at stake", money(stake), f"{int(open_n):,} open issues")]))
    # follow-up effectiveness (customers and suppliers), as on the dashboard
    ext = [c for C in cos for c in C["comm"].values() if fnum(c.get("messages_sent")) > 0 and any(w in str(c.get("group", "")) for w in ("customer", "supplier"))]
    rep_n = sum(1 for c in ext if c.get("replied")); esc_n = sum(1 for c in ext if c.get("escalated") and not ((c.get("draft") or {}).get("kind") == "escalation"))
    dd = []
    for c in ext:
        t_ = next((e for e in c.get("events") or [] if e.get("kind") == "tally"), None)
        if t_ and D(c.get("first_sent")) and D(t_.get("at")): dd.append((D(t_["at"]) - D(c["first_sent"])).days)
    eff = f"{int(msgs):,} follow-up messages sent" + (f" · {round(rep_n / len(ext) * 100)}% of customers and suppliers replied" if ext else "")
    if dd: eff += f" · paid on average {sum(dd) / len(dd):.0f} days after the first message"
    esc_n = sum(K[c].get("escalation", 0) for c in K)   # escalations sent in the period, as in "Between these dates"
    eff += f" · {esc_n} escalation{'s' if esc_n != 1 else ''} to your team" + (f" · {nd} follow-up{'s' if nd != 1 else ''} waiting for your approval" if nd else "")
    S.append(Spacer(1, 4)); S.append(Paragraph(T(eff), PSM)); S.append(Spacer(1, 4))
    # highest impact actions and highest recoveries, side by side
    multi = len(cos) > 1
    top = sorted([(C, x, *achieved_in(C, x)) for C in cos for x in C["acts"]], key=lambda t: -t[2])
    top = [t for t in top if t[2] > 0][:5]
    rec = {}
    for C in cos:
        for d_ in C["inside"]:
            for e in (d_.get("today") or {}).get("events") or []:
                if e.get("kind") == "tally" and fnum(e.get("amount")):
                    r = rec.setdefault((C["name"], e.get("party") or ""), {"amt": 0.0, "n": 0, "fid": e.get("finding_id"), "C": C}); r["amt"] += fnum(e["amount"]); r["n"] += 1
    rtop = sorted(rec.items(), key=lambda t: -t[1]["amt"])[:5]
    def rem(C, fid):
        c = C["comm"].get(fid) or {}; n = int(fnum(c.get("reminders_sent")))
        return f"after {n} reminder{'s' if n != 1 else ''}" if n else "after the first message"
    L = [["Highest impact actions", ""]] + ([[Paragraph(T(f"{i+1}. {x.get('party','')}") + f"<br/><font color='{MUT}' size='6.6'>" + T((C['name'] + ' · ' if multi else '') + type_label(x.get('type')) + ' · ' + (str(x.get('closed_reason', '')) if x.get('status') == 'Closed' else 'part payment received, still open') + ' · ' + fd(last)) + "</font>", PS),
               numcell(amt)] for i, (C, x, amt, last) in enumerate(top)] or [["Nothing achieved in this period.", ""]])
    Rr = [["Highest recoveries from customers", ""]] + ([[Paragraph(T(f"{i+1}. {k[1]}") + f"<br/><font color='{MUT}' size='6.6'>" + T((k[0] + ' · ' if multi else '') + f"{v['n']} payment{'s' if v['n'] != 1 else ''} · {rem(v['C'], v['fid'])}") + "</font>", PS),
               numcell(v["amt"])] for i, (k, v) in enumerate(rtop)] or [["No payments seen in Tally in this period.", ""]])
    S.append(Table([[table(L, [62 * mm, 24 * mm], small=True), table(Rr, [62 * mm, 24 * mm], small=True)]], colWidths=[90 * mm, 90 * mm],
                   style=[("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    S.append(Spacer(1, 6))
    if multi:
        hdr = ["", *[C["name"] for C in cos]]
        arr = lambda p1, p2, k="m": (lambda C: f"{fmtv(g(C['start'], p1, p2), k)} → {fmtv(g(C['end'], p1, p2), k)}")
        def row(lbl, f, kind="m"):
            return [lbl] + [Paragraph(f"<para alignment='right'>{T(v if isinstance(v, str) else fmtv(v, kind))}</para>", PS) for v in (f(C) for C in cos)]
        rows = [hdr, row(ACH_LABEL[0], lambda C: dl(C, "actions", "realised")),
                row("Collected after follow-up", lambda C: K[C["cid"]]["tally_amt"]),
                row("Overdue receivables (start → end)", arr("receivables", "overdue")),
                row("Days sales outstanding (start → end)", arr("position", "dso", "d")),
                row("Still at stake", lambda C: g(C["end"], "findings", "at_stake")),
                row("Waiting for your approval", lambda C: len(drafts(C)), "n")]
        w0 = 52 * mm; wc = (180 * mm - w0) / (len(hdr) - 1)
        S.append(Paragraph("By company", H2)); S.append(table(rows, [w0] + [wc] * (len(hdr) - 1), small=True)); S.append(Spacer(1, 5))
    c1, c2 = charts(cos)
    S.append(Table([[Image(c1, 88 * mm, 43 * mm), Image(c2, 88 * mm, 43 * mm)]], colWidths=[90 * mm, 90 * mm]))
    S.append(PageBreak())

    # ---------------- per company detail
    for C in cos:
        k = K[C["cid"]]; areas = C["areas"]
        S.append(Paragraph(T(C["name"]), H1))
        S.append(Paragraph(T(f"{label}. Positions are taken from Tally at the end of each day."), SUB))
        S.append(Paragraph("Position at the start and end of the period", H2))
        rows = [["", fd(C["a"], True), fd(C["b"], True), "Change"]]
        for lbl, p, kind, good in POS:
            lbl = lbl.replace("ACH", ACH_LABEL[0])
            v0, v1 = g(C["start"], *p), g(C["end"], *p)
            rows.append([lbl, numcell(v0, kind=kind), numcell(v1, kind=kind), numcell(fnum(v1) - fnum(v0), good, True, kind)])
        S.append(table(rows, [70 * mm, 36 * mm, 36 * mm, 38 * mm]))
        S.append(Paragraph(T(f"Between these dates: {k['new']} new Tally entries and {k['cancelled']} cancelled; {k['approval']} actions approved; "
                             f"{k['email']} emails and {k['whatsapp']} WhatsApp messages sent; {k['escalation']} escalations to your team; "
                             f"{k['reply']} replies received and {k['decision']} decisions recorded by your team; "
                             f"{k['tally']} payments seen in Tally ({money(k['tally_amt'])}); {k['closed']} issues resolved."), P))

        S.append(Paragraph("Week by week", H2))
        rows = [["Week", "Tally entries (new / cancelled)", "Actions approved", "Messages sent", "Replies", "Resolved", "Achieved in the week", "Overdue receivables at week end"]]
        for s, e in weeks(C):
            ds = [x for x in C["inside"] if s <= D(x["date"]) <= e]; kk = counts(ds)
            ach_w = fnum(g(at(C, e), "actions", "realised")) - fnum(g(at(C, s - dt.timedelta(days=1)), "actions", "realised"))
            rows.append([f"{fd(s)} - {fd(e)}", f"{kk['new']} / {kk['cancelled']}", str(kk["approval"]), str(kk["email"] + kk["whatsapp"] + kk["escalation"]),
                         str(kk["reply"]), str(kk["closed"]), numcell(ach_w), numcell(g(at(C, e), "receivables", "overdue"))])
        S.append(table(rows, [24 * mm, 26 * mm, 20 * mm, 20 * mm, 16 * mm, 18 * mm, 27 * mm, 29 * mm], small=True))

        cl = closed_in(C)
        S.append(Paragraph(f"Resolved in this period ({len(cl)})", H2))
        if cl:
            S.append(table([["Closed on", "Party · area", "What FlowIQ did", "How it was resolved", "Achieved"]] +
                           [[fd(x.get("closed_on")), f"{x.get('party','')} · {areas.get(x.get('use_case'), '')}", f"{type_label(x.get('type'))}, sent {fd(x.get('executed_at'))}",
                             (x.get("closed_reason") or "") + (f" ({x.get('proof')})" if x.get("proof") and x.get("proof") != x.get("closed_reason") else ""),
                             numcell(x.get("realised")) if fnum(x.get("realised")) else Paragraph(f"<para alignment='right'>{T(zero_note(x))}</para>", PSM)] for x in cl],
                           [16 * mm, 44 * mm, 36 * mm, 60 * mm, 24 * mm], small=True))
        else: S.append(Paragraph("Nothing was resolved in this period.", P))

        # follow-up summary + complete history
        cm = sorted(C["comm"].items(), key=lambda t: str(t[1].get("first_sent")))
        if cm:
            S.append(CondPageBreak(60 * mm))
            S.append(Paragraph(f"Follow-up history ({len(cm)} actions)", H2))
            S.append(table([["Party", "Type", "First sent", "Sent", "Reminders", "Last reply", "Status now"]] +
                           [[c.get("party") or next((x.get("party") for x in C["acts"] if x.get("finding_id") == fid), ""), c.get("group_name", ""), ft(c.get("first_sent")),
                             str(c.get("messages_sent", 0)), f"{c.get('reminders_sent', 0)} of {c.get('max_reminders', 0)}",
                             (f"{(c.get('last_reply') or {}).get('label','')} ({fd((c.get('last_reply') or {}).get('at'))})" if c.get("last_reply") else "No reply"),
                             c.get("state_label", "")] for fid, c in cm],
                           [36 * mm, 30 * mm, 20 * mm, 10 * mm, 18 * mm, 30 * mm, 36 * mm], small=True))
            S.append(CondPageBreak(40 * mm)); S.append(Paragraph("Every message and reply", H2))
            S.append(Paragraph("Approvals are not listed separately: every message below was approved in the Action Hub before it was sent.", PSM))
            KIND = {"approval": "Approved", "email": "Email sent", "whatsapp": "WhatsApp sent", "reply": "Reply received", "escalation": "Escalated to your team",
                    "tally": "Payment seen in Tally", "closed": "Resolved", "decision": "Decision recorded"}
            ev = []
            for fid, c in cm:
                party = next((x.get("party") for x in C["acts"] if x.get("finding_id") == fid), "")
                for e in c.get("events") or []:
                    if e.get("kind") == "approval": continue
                    if not (D(e.get("at")) and C["a"] <= D(e["at"]) <= C["b"]): continue
                    step = e.get("step"); stp = ("First message" if step == 0 else f"Reminder {step}") if isinstance(step, int) else ""
                    kd = e.get("kind")
                    if kd == "email":
                        to_ = list(dict.fromkeys(e.get("to") or [])); cc_ = [x for x in dict.fromkeys(e.get("cc") or []) if x not in to_]
                        tone = e.get("tone") or ""; subj = str(e.get("subject") or "").replace("[FlowIQ Automation] ", "")
                        det = (f"{stp} - {tone}" if tone and tone != stp else stp) + f". \"{subj}\" to {', '.join(to_)}" + (f", copy to {', '.join(cc_)}" if cc_ else "")
                    elif kd == "whatsapp": det = f"{stp} to {', '.join(e.get('to') or [])}" + (f" ({e.get('status')})" if e.get("status") else "")
                    elif kd == "reply": det = f"{e.get('label','')}: {e.get('text','')}" + (f" (from {e.get('from')}, by {e.get('channel')})" if e.get("from") else "")
                    else: det = e.get("text", "")
                    ev.append((str(e.get("at")), party, KIND.get(kd, kd), det))
            ev.sort()
            S.append(table([["Date and time", "Party", "What happened", "Details"]] + [[ft(t), p, k_, d_] for t, p, k_, d_ in ev],
                           [22 * mm, 34 * mm, 26 * mm, 98 * mm], small=True))

        dr = drafts(C); op = open_items(C)
        S.append(CondPageBreak(50 * mm))
        S.append(Paragraph("Still outstanding", H2))
        if dr:
            S.append(Paragraph(f"{len(dr)} follow-up{'s are' if len(dr) != 1 else ' is'} drafted and waiting for your approval in the Action Hub:", P))
            S.append(table([["Party", "Next message", "Channel", "Why now"]] +
                           [[next((x.get("party") for x in C["acts"] if x.get("finding_id") == fid), "") or ", ".join(r.get("name", "") for r in c["draft"].get("to") or []),
                             c["draft"].get("tone", ""), "Email and WhatsApp" if c["draft"].get("channel") == "email+whatsapp" else "Email", c.get("state_label", "")] for fid, c in dr],
                           [44 * mm, 40 * mm, 30 * mm, 66 * mm], small=True))
        if op:
            S.append(Paragraph(f"Largest open issues ({len(op)} open, {money(sum(fnum(r.get('amount_at_stake')) for r in op))} at stake):", P))
            S.append(table([["Area", "Issue", "At stake", "Open since"]] +
                           [[areas.get(r.get("use_case"), ""), str(r.get("title", "")), numcell(r.get("amount_at_stake")), fd(r.get("first_seen"))] for r in op[:15]],
                           [36 * mm, 96 * mm, 26 * mm, 22 * mm], small=True))
        S.append(PageBreak())
    if isinstance(S[-1], PageBreak): S.pop()
    _note = " · ".join(sorted({x for x in (__import__("common").dataset_note(c) for c in (cids if isinstance(cids, (list, tuple)) else [cids])) if x}))
    if _note: S += [Spacer(1, 10), Paragraph(_note, PSM)]

    path = path or os.path.join(ROOT, "reports", f"FlowIQ_Action_Report_{a.isoformat()}_{b.isoformat()}.pdf")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    def deco(cv, doc):
        cv.saveState(); cv.setFont(F, 7); cv.setFillColor(colors.HexColor(MUT))
        cv.drawString(15 * mm, 9 * mm, f"Finance Action Report · {label}")
        cv.drawRightString(195 * mm, 9 * mm, f"Page {doc.page}"); cv.restoreState()
    doc = BaseDocTemplate(path, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=13 * mm, bottomMargin=15 * mm,
                          title="Finance Action Report", author="FlowIQ")
    doc.addPageTemplates([PageTemplate("p", [Frame(15 * mm, 15 * mm, 180 * mm, 269 * mm, id="f")], onPage=deco)])
    doc.build(S)
    return path, label


if __name__ == "__main__":
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
    if out in args: args.remove(out)
    per = args[0] if args and (args[0] in ("weekly", "monthly") or ":" in args[0]) else "monthly"
    rest = args[1:] if args and (args[0] in ("weekly", "monthly") or ":" in args[0]) else args
    cids = company_ids() if not rest or rest == ["all"] else rest
    p, l = build(cids, per, out); print("written", p, "covers", l)
