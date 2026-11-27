"""generate_mis.py - Daily / Weekly / Monthly MIS for every use case (UC1-UC5 pages + "Other Controls" for UC6 onwards) as PDF or Excel.

Contents: changes since the previous report (top 5 + totals), Identified / Actioned / Realised per use case, DSO and DPO,
top 10 overdue customers, pending approvals, closed items, items needing info, last sync status.
Due logic: daily after each processed sync day. Weekly: on the first run of each new week (any day), covering the previous
week Monday-Sunday. Monthly: on the first run of each new month (any day), covering the previous month. A report made after its
usual day says so ("made late"). Missed weeks / months are made one by one, oldest first (at most 8 weeks / 3 months back); a
week or month in which no sync was processed at all (PC off) gets no separate report - its changes are in the next one.
reports/mis_state.json keeps the last week / month covered. Writes reports/<period>/... and reports/outbox.json for delivery (email / Drive / link),
which the scheduled FlowIQ run sends according to Settings > MIS.
Usage: python scripts/generate_mis.py <company_id> [daily|weekly|monthly] [pdf|xlsx]
"""
import datetime as dt, glob, json, os, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, cdir, read_csv, read_json, write_json, fnum, inr, now, TODAY, company_alias, company_ids

UCN = {"UC1": "Late-paying customers", "UC2": "Over credit limit", "UC3": "Selling to late payers", "UC4": "Duplicate entries", "UC5": "Supplier payment timing", "UC6": "GST credit at risk", "UC7": "Bills not matching orders", "UC8": "Sales invoice errors"}

def lk(x): x = fnum(x); return f"₹{x/1e7:,.2f} Cr" if abs(x) >= 1e7 else f"₹{x/1e5:,.2f} L" if abs(x) >= 1e5 else f"₹{inr(x)}"

def changes_between(cid, a, b):
    """Finding + Tally changes between snapshot a (older) and b (newer)."""
    fa = {f["id"]: f for f in (a or {}).get("findings", [])}; fb = {f["id"]: f for f in b.get("findings", [])}
    new = [fb[k] for k in fb if k not in fa]
    closed = [c for c in b.get("closed", []) if c["id"] not in {x["id"] for x in (a or {}).get("closed", [])}]
    gone = [fa[k] for k in fa if k not in fb and k not in {c["id"] for c in closed}]
    bk = lambda d: sum(1 for e in (30, 60, 90, 180) if d > e)          # worsened = amount up, or crossed an ageing bucket
    worse = [dict(fb[k], before=fa[k]["amount"], days_before=fa[k]["days"]) for k in fb if k in fa and (fb[k]["amount"] > fa[k]["amount"] + 1 or bk(fb[k]["days"]) > bk(fa[k]["days"]))]
    better = [dict(fb[k], before=fa[k]["amount"]) for k in fb if k in fa and fb[k]["amount"] < fa[k]["amount"] - 1]
    ch = read_csv(cdir(cid, "sync", "changes_log.csv"))
    if not ch.empty and a:
        ch = ch[(ch["table"] == "vouchers") & (ch["detected_at"] > a.get("at", "")) & (ch["detected_at"] <= b.get("at", "9999"))]
    elif not ch.empty: ch = ch.iloc[0:0]
    oa, ob = (a or {}).get("outcomes", {}).get("total", {}), b.get("outcomes", {}).get("total", {})
    return {"from": (a or {}).get("at", ""), "to": b.get("at", ""), "new": new, "closed": closed, "resolved_in_tally": gone, "worsened": worse, "improved": better,
            "voucher_changes": ch.to_dict("records") if not ch.empty else [],
            "money": {k: {"before": fnum(oa.get(k)), "after": fnum(ob.get(k)), "diff": fnum(ob.get(k)) - fnum(oa.get(k))} for k in ("identified", "actioned", "realised")},
            "dso": {"before": (a or {}).get("dso"), "after": b.get("dso")}, "dpo": {"before": (a or {}).get("dpo"), "after": b.get("dpo")}}

def uc_names(cid):
    """Company-specific use-case names (only where the company's rules rename them) + not-applicable reasons."""
    from common import rules, load_yaml
    R, G0 = rules(cid), load_yaml("rules.yaml")
    names = {uc: (R["use_cases"][uc]["name"] if R["use_cases"][uc].get("name") != G0["use_cases"][uc].get("name") else n) for uc, n in UCN.items()}
    names.update({uc: u.get("name", uc) for uc, u in R["use_cases"].items() if uc not in UCN})   # plug-in use cases (UC6 onwards)
    return names, (R.get("applicability") or {})

def load_snaps(cid):
    snaps = [read_json(x) for x in sorted(glob.glob(os.path.join(cdir(cid, "state", "snapshots"), "*.json")))]
    snaps.sort(key=lambda s: s.get("at", "")); return snaps

def period_window(period, key):
    """(start, end, label) of a calendar week ('2026-W42') or month ('2026-09')."""
    if period == "weekly":
        y, w = key.split("-W"); start = dt.date.fromisocalendar(int(y), int(w), 1); end = start + dt.timedelta(days=6)
        return start, end, f"week {int(w)} ({start:%d %b} - {end:%d %b %Y})"
    y, m = map(int, key.split("-")); start = dt.date(y, m, 1); end = dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1)
    return start, end, f"{start:%B %Y}"

def gather(cid, period, key=None):
    snaps = load_snaps(cid)
    if not snaps: raise RuntimeError("no snapshot yet - run the pipeline first")
    cover = None
    if key and period in ("weekly", "monthly"):          # a calendar week / month: changes from its start to its end
        s0, e0, label = period_window(period, key)
        inside = [s for s in snaps if s.get("at", "")[:10] <= e0.isoformat()]
        b = inside[-1] if inside else snaps[-1]
        before = [s for s in snaps if s.get("at", "")[:10] < s0.isoformat()]
        a = before[-1] if before else None
        due = e0 + dt.timedelta(days=1 if period == "weekly" else 3)
        cover = {"key": key, "label": label, "start": s0.isoformat(), "end": e0.isoformat(), "late": TODAY > due, "made_on": TODAY.isoformat()}
    else:
        b = snaps[-1]; days = {"daily": 1, "weekly": 7, "monthly": 31}[period]
        cutoff = (pd.Timestamp(b["at"]) - pd.Timedelta(days=days)).isoformat()
        older = [s for s in snaps[:-1] if s.get("at", "") <= cutoff]
        if not older and snaps[:-1]: older = snaps[:-1] if period == "daily" else snaps[:1]   # weekly / monthly: from the first sync we have
        a = older[-1] if older else None
    ch = changes_between(cid, a, b)
    F = __import__("finding_review").kept(cid, read_csv(cdir(cid, "findings", "findings_latest.csv"))); P = read_json(cdir(cid, "actions", "prepared_actions.json"), {}).get("prepared", {})
    A = {x["finding_id"]: x for x in read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])}
    pend = [f for f in F.to_dict("records") if f["finding_id"] in P and A.get(f["finding_id"], {}).get("status") in (None, "Ready", "Failed") and not P[f["finding_id"]]["action"]["needs_info"]]
    info = [f for f in F.to_dict("records") if f["finding_id"] in P and P[f["finding_id"]]["action"]["needs_info"]]
    snapdir = sorted(glob.glob(os.path.join(cdir(cid, "data", "balances"), "*")))
    import positions; br = positions.bills_frame(cid) if snapdir else pd.DataFrame()   # the same overdue as UC1 and the Overview
    top = []
    if not br.empty:
        br["o"] = br["outstanding"].map(fnum); br["d"] = br["overdue_days"].map(fnum)
        t = br[br["d"] > 0].groupby("party").agg(o=("o", "sum"), d=("d", "max")).sort_values("o", ascending=False).head(10)
        top = [(p, r.o, int(r.d)) for p, r in t.iterrows()]
    sl = read_csv(cdir(cid, "sync", "sync_log.csv")); last = sl.iloc[-1].to_dict() if not sl.empty else {}
    ag = read_json(os.path.join(ROOT, "logs", "agent_state.json"), {})
    return {"cid": cid, "company": company_alias(cid), "period": period, "cover": cover, "generated": now(), "snap": b, "ch": ch, "pending": pend, "info": info, "top": top,
            "closed": [x for x in A.values() if x.get("status") == "Closed"], "last_sync": last, "agent": ag, "oc": b.get("outcomes", {})}

def top5(ch):
    """Priority: Tally events (receipts, back-dated edits, cancellations, deletions) and closures first, then finding moves; by amount within."""
    items = []
    start = str(ch.get("from", ""))[:10]
    for v in ch["voucher_changes"]:
        c = v.get("change"); amt = fnum(v.get("amount")); bt = v.get("base_type", "")
        if c == "new" and bt in ("Receipt", "Credit Note", "Debit Note"):
            items.append((0, amt, f"New {v.get('voucher_type','')} {v.get('voucher_no','')} {lk(amt)} from {v.get('party','')} (dated {v.get('txn_date','')})"))
        elif c == "modified":
            back = v.get("txn_date", "") and v.get("txn_date", "") < start
            items.append((0, amt, f"{'Back-dated edit' if back else 'Edited'}: {v.get('voucher_type','')} {v.get('voucher_no','')} dated {v.get('txn_date','')} - {v.get('party','')} ({str(v.get('changed_fields',''))[:80]})"))
        elif c in ("cancelled", "suspected_deleted"):
            items.append((0, amt, f"{c.replace('_',' ').capitalize()}: {v.get('voucher_type','')} {v.get('voucher_no','')} dated {v.get('txn_date','')} {v.get('party','')}"))
    for c in ch["closed"]: items.append((1, fnum(c.get("realised")), f"Closed: {c.get('party','')} - {c.get('reason','')} (realised {lk(c.get('realised'))})"))
    for f in ch["new"]: items.append((2, f["amount"], f"New {f['uc']}: {f['title']}"))
    for f in ch["worsened"]: items.append((3, f["amount"] - f["before"], f"Worsened {f['uc']}: {f['party']} {lk(f['before'])} -> {lk(f['amount'])}, {f['days_before']} -> {f['days']} days"))
    for f in ch["improved"]: items.append((3, f["before"] - f["amount"], f"Improved {f['uc']}: {f['party']} {lk(f['before'])} -> {lk(f['amount'])}"))
    items.sort(key=lambda x: (x[0], -x[1]))
    return [t for _, _, t in items[:5]]

def build_pdf(G, path):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    font, bold = "Helvetica", "Helvetica-Bold"
    core = os.environ.get("MIS_CORE_FONTS") == "1"   # email edition: no embedded fonts, small file (Rs instead of the rupee sign)
    if core:
        import reportlab.platypus as _rp
        def _cl(t):
            if not isinstance(t, str): return t
            t = t.replace("\u20b9", "Rs ").replace("\u2192", "->").replace("\u2013", "-").replace("\u2014", "-").replace("\u26a0", "!")
            return t.encode("cp1252", "replace").decode("cp1252")
        _P = _rp.Paragraph; Paragraph = lambda t, *a, **k: _P(_cl(t), *a, **k)
        _T = _rp.Table; Table = lambda rows, *a, **k: _T([[_cl(c) for c in r] for r in rows], *a, **k)
    for d in (() if core else ("/usr/share/fonts/truetype/dejavu", "C:/Windows/Fonts")):
        for reg, bd in (("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"), ("Nirmala.ttf", "NirmalaB.ttf")):
            if os.path.exists(os.path.join(d, reg)) and os.path.exists(os.path.join(d, bd)):
                pdfmetrics.registerFont(TTFont("MIS", os.path.join(d, reg))); pdfmetrics.registerFont(TTFont("MIS-B", os.path.join(d, bd))); font, bold = "MIS", "MIS-B"; break
        if font == "MIS": break
    st = getSampleStyleSheet()
    for k in ("Heading1", "Heading2", "BodyText"): st[k].fontName = bold if k.startswith("Heading") else font
    h1 = ParagraphStyle("h1", parent=st["Heading1"], fontSize=15, spaceAfter=4); h2 = ParagraphStyle("h2", parent=st["Heading2"], fontSize=11.5, spaceBefore=10, spaceAfter=4)
    body = ParagraphStyle("b", parent=st["BodyText"], fontSize=9, leading=12)
    def tbl(rows, widths=None):
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), font), ("FONTNAME", (0, 0), (-1, 0), bold), ("FONTSIZE", (0, 0), (-1, -1), 8.2), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DCEDEB")),
                               ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#C9CFC9")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return t
    ch = G["ch"]; S = []
    S.append(Paragraph(f"{G['company']} - {G['period'].capitalize()} finance MIS" + (f" - {G['cover']['label']}" if G.get('cover') else ""), h1))
    if G.get("cover") and G["cover"]["late"]: S.append(Paragraph(f"Made late on {G['cover']['made_on']} (no run on the usual day). Changes cover {G['cover']['label']}; balances and open items are as of today.", body))
    if font == "Helvetica":
        global lk
        _lk = lk; lk = lambda x: _lk(x).replace("₹", "Rs ")
    S.append(Paragraph(f"Generated {G['generated'].replace('T',' ')} · books as on {G['snap'].get('books_as_of','')} · source: TallyPrime (read-only).", body))
    S.append(Paragraph(f"Changes since {ch['from'].replace('T',' ')[:16] or 'first run'}", h2))
    tot = f"{len(ch['new'])} new findings · {len(ch['closed'])} closed · {len(ch['worsened'])} worsened · {len(ch['improved'])} improved · {len(ch['voucher_changes'])} Tally voucher changes · Realised {lk(ch['money']['realised']['diff'])}"
    S.append(Paragraph(tot, body))
    for t in top5(ch) or ["No changes in this period."]: S.append(Paragraph("• " + t.replace("&", "&amp;").replace("<", "&lt;"), body))
    S.append(Paragraph("Outcomes by use case", h2))
    rows = [["Use case", "Identified", "Actioned", "Realised"]]
    names, na = uc_names(G["cid"])
    for uc, n in names.items():
        if uc in na: rows.append([f"{uc} {n}", "Not applicable for this entity", "", ""]); continue
        v = G["oc"].get("by_use_case", {}).get(uc, {}); rows.append([f"{uc} {n}", lk(v.get("identified")), lk(v.get("actioned")), lk(v.get("realised"))])
    t = G["oc"].get("total", {}); rows.append(["Total", lk(t.get("identified")), lk(t.get("actioned")), lk(t.get("realised"))])
    S.append(tbl(rows, [190, 100, 100, 100]))
    S.append(Paragraph(f"DSO {G['snap'].get('dso')} days · DPO {G['snap'].get('dpo')} days (period to date)", body))
    S.append(Paragraph("Top 10 overdue customers", h2))
    S.append(tbl([["Customer", "Overdue (bill-wise)", "Oldest days"]] + [[p[:45], lk(o), d] for p, o, d in G["top"]], [260, 120, 90]))
    S.append(Paragraph(f"Pending approvals ({len(G['pending'])})", h2))
    S.append(tbl([["UC", "Finding", "₹ at stake"]] + [[f["use_case"], Paragraph(f["title"][:110], body), lk(f["amount_at_stake"])] for f in sorted(G["pending"], key=lambda x: -fnum(x["amount_at_stake"]))[:15]], [40, 360, 90]))
    S.append(Paragraph(f"Closed (Tally confirmed): {len(G['closed'])}", h2))
    if G["closed"]: S.append(tbl([["Party", "Reason", "Realised"]] + [[c.get("party", "")[:30], Paragraph(str(c.get("closed_reason", ""))[:120], body), lk(c.get("realised"))] for c in G["closed"][:15]], [140, 280, 70]))
    S.append(Paragraph(f"Needs info ({len(G['info'])})", h2))
    for f in G["info"][:10]: S.append(Paragraph("• " + f["title"][:120], body))
    ls, ag = G["last_sync"], G["agent"]
    S.append(Paragraph("Last sync", h2))
    S.append(Paragraph(f"Processed: {ls.get('run_type','')} {ls.get('finished_at','')} {ls.get('status','')} · new {ls.get('new','')} modified {ls.get('modified','')} cancelled {ls.get('cancelled','')} deleted? {ls.get('suspected_deleted','')}. "
                       f"Tally agent: {ag.get('status','not installed')} {ag.get('last_success_at','')} {ag.get('last_error','')}", body))
    SimpleDocTemplate(path, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36, title=f"{G['company']} MIS").build(S)

def build_xlsx(G, path):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook(); ws = wb.active; ws.title = "Summary"; ch = G["ch"]
    ws.append([f"{G['company']} - {G['period']} MIS" + (f" - {G['cover']['label']}" if G.get('cover') else ""), G["generated"] + (f" (made late; changes cover {G['cover']['label']})" if G.get('cover') and G['cover']['late'] else "")]); ws["A1"].font = Font(bold=True, size=13)
    ws.append(["Changes since", ch["from"]]); [ws.append(["", t]) for t in top5(ch)]
    ws.append([]); ws.append(["Use case", "Identified", "Actioned", "Realised"])
    names, na = uc_names(G["cid"])
    for uc, n in names.items():
        if uc in na: ws.append([f"{uc} {n}", "Not applicable for this entity"]); continue
        v = G["oc"].get("by_use_case", {}).get(uc, {}); ws.append([f"{uc} {n}", fnum(v.get("identified")), fnum(v.get("actioned")), fnum(v.get("realised"))])
    ws.append(["DSO", G["snap"].get("dso")]); ws.append(["DPO", G["snap"].get("dpo")])
    w2 = wb.create_sheet("Top overdue"); w2.append(["Customer", "Overdue", "Oldest days"]); [w2.append(list(x)) for x in G["top"]]
    w3 = wb.create_sheet("Pending approvals"); w3.append(["UC", "Finding", "Amount"]); [w3.append([f["use_case"], f["title"], fnum(f["amount_at_stake"])]) for f in G["pending"]]
    w4 = wb.create_sheet("Closed"); w4.append(["Party", "Reason", "Realised"]); [w4.append([c.get("party"), c.get("closed_reason"), fnum(c.get("realised"))]) for c in G["closed"]]
    w5 = wb.create_sheet("Tally changes"); w5.append(["Change", "Voucher type", "No.", "Dated", "Party", "Amount", "Fields"])
    [w5.append([v.get("change"), v.get("voucher_type"), v.get("voucher_no"), v.get("txn_date"), v.get("party"), fnum(v.get("amount")), v.get("changed_fields")]) for v in ch["voucher_changes"]]
    for s in wb.worksheets:
        for c in s[1]: c.font = Font(bold=True); c.fill = PatternFill("solid", fgColor="DCEDEB")
        s.column_dimensions["A"].width = 34; s.column_dimensions["B"].width = 60
    wb.save(path)

def generate(cid, period="daily", fmt="pdf", key=None, path=None, outbox=True):
    """path / outbox=False: build to a fixed file without queueing it for delivery (used by report_center for dashboard downloads)."""
    G = gather(cid, period, key)
    d = cdir(cid, "reports", period); stamp = TODAY.isoformat() if period == "daily" else (key or (TODAY.strftime("%G-W%V") if period == "weekly" else TODAY.strftime("%Y-%m")))
    path = path or os.path.join(d, f"MIS_{period}_{stamp}.{fmt}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if fmt == "pdf":
        done = False
        if os.environ.get("MIS_CORE_FONTS") != "1":          # the CFO workbook printed to PDF; the small text PDF only for email attachments
            try:
                import cfo_mis, tempfile
                tmp = os.path.join(tempfile.mkdtemp(), os.path.basename(path).replace(".pdf", ".xlsx"))
                cfo_mis.build(cid, period, tmp, G); done = cfo_mis.to_pdf(tmp, path)
            except Exception as e:
                print("CFO workbook PDF failed, using the text PDF:", e)
        if not done: build_pdf(G, path)
    else:                 # Excel = the CFO MIS workbook (reference layout, sections only where this company has the data)
        import cfo_mis; cfo_mis.build(cid, period, path, G)
    if fmt == "pdf":       # fall back to "Rs" if no font with the rupee glyph was available
        pass
    rel = os.path.relpath(path, ROOT).replace("\\", "/")
    if not outbox: return rel
    ob = read_json(cdir(cid, "reports", "outbox.json"), {"items": []})
    ob["items"].append({"file": rel, "period": period, "format": fmt, "created": now(), "delivered": False, "covers": (G.get("cover") or {}).get("label", ""),
                        "late": bool((G.get("cover") or {}).get("late")),
                        "summary": f"{G['company']} {period} MIS" + (f" ({G['cover']['label']}{', made late' if G['cover']['late'] else ''})" if G.get("cover") else "") + ": " + "; ".join(top5(G["ch"])[:3])})
    write_json(cdir(cid, "reports", "outbox.json"), ob)
    return rel

MAX_BACK = {"weekly": 8, "monthly": 3}

def prev_key(period, key):
    s, _, _ = period_window(period, key); p = s - dt.timedelta(days=1)
    return p.strftime("%G-W%V") if period == "weekly" else p.strftime("%Y-%m")

def due_keys(period, last_covered, today=None):
    """Completed weeks / months not reported yet, oldest first. Nothing reported before -> only the latest completed one."""
    today = today or TODAY
    latest = (today - dt.timedelta(days=today.weekday() + 7)).strftime("%G-W%V") if period == "weekly" else (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")
    if not last_covered: return [latest]
    keys, k = [], latest
    while k > last_covered and len(keys) < MAX_BACK[period]:
        keys.append(k); k = prev_key(period, k)
    return list(reversed(keys))

def covered_from_state(st, period):
    """Last week / month already reported. Older installs stored the week / month the report was MADE in (it covered the one before)."""
    if st.get(period + "_covered"): return st[period + "_covered"]
    old = st.get(period)
    return prev_key(period, old) if old else None

def run_due(cid):
    from action_engine import user_settings
    m = user_settings(cid)["mis"]; fmt = m.get("format", "pdf"); st = read_json(cdir(cid, "reports", "mis_state.json"), {}); out = []
    if "daily" in m["frequency"] and st.get("daily") != TODAY.isoformat(): out.append(generate(cid, "daily", fmt)); st["daily"] = TODAY.isoformat()
    snaps = load_snaps(cid)
    for period in ("weekly", "monthly"):
        if period not in m["frequency"]: continue
        for key in due_keys(period, covered_from_state(st, period)):
            s0, e0, label = period_window(period, key)
            if any(s0.isoformat() <= s.get("at", "")[:10] <= e0.isoformat() for s in snaps):
                out.append(generate(cid, period, fmt, key))
            else:
                out.append(f"{period} {label}: no sync was processed in that {period[:-2]} - its changes are in the next report")
            st[period + "_covered"] = key; st[period] = TODAY.strftime("%G-W%V") if period == "weekly" else TODAY.strftime("%Y-%m")
            write_json(cdir(cid, "reports", "mis_state.json"), st)
    write_json(cdir(cid, "reports", "mis_state.json"), st)
    return out

if __name__ == "__main__":
    # usage: python scripts/generate_mis.py <company_id|all> [daily|weekly|monthly] [pdf|xlsx|both]
    if len(sys.argv) < 2: sys.exit("give a company_id (or 'all'): " + ", ".join(company_ids()))
    per = sys.argv[2] if len(sys.argv) > 2 else "daily"; fmts = (sys.argv[3] if len(sys.argv) > 3 else "pdf")
    for c in (company_ids() if sys.argv[1] == "all" else [sys.argv[1]]):
        for fm in (["pdf", "xlsx"] if fmts == "both" else [fmts]):
            try: print(c, generate(c, per, fm))
            except Exception as e: print(c, "FAILED", e)
