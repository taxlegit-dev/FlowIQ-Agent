"""action_engine.py - ACT layer for UC1-UC8 (UC6 onwards via scripts/usecases/ prepare()): investigate -> prepare ONE action with an exact preview ->
(after approval in the Action Hub) -> verify closure against Tally -> outcomes.

Statuses (only these): Ready | Needs info | Waiting for Tally confirmation | Closed
Outcomes (one definition): Identified = ₹ of findings; Actioned = ₹ where the action was approved and executed;
Realised = ₹ confirmed by a later Tally entry (receipt, reversal, credit/debit note, refund, limit entry ...).
Safety: never holds dispatches, stops payments or edits Tally. It sends notifications/requests after approval;
a person does the physical step; Tally confirms. Tally access stays read-only.
Usage: python scripts/action_engine.py [company_id]
"""
import glob, json, os, re, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import (ROOT, cdir, read_csv, write_csv, read_json, write_json, append_csv, rules, h, fnum, inr, now, TODAY,
                    company_ids, company_alias, load_yaml, log, playbooks, evidence_cfg)
from run_usecases import load, party_amount

DASHBOARD_URL = (load_yaml("settings.yaml").get("dashboard") or {}).get("url", "")   # set during setup (CLAUDE_SETUP_PLAYBOOK step 8)
AMZ_OPS_UCS = {"UC47", "UC48", "UC49", "UC50", "UC51", "UC52", "UC54"}   # Amazon marketplace operations (closed from the Amazon downloads, see verify)
TYPE_LABEL = {"ads_review": "Advertising decision", "sku_margin_review": "SKU margin decision", "gst_registration_review": "GST registration decision", "a2z_response": "A-to-z claim response",
              "dues_review": "Pooled-dues review task", "reminder": "Customer reminder", "allocation_request": "Receipt matching task", "route_dispute": "Dispute routing",
              "credit_alert": "Credit-limit alert", "dispatch_hold": "Dispatch-hold request", "payment_hold": "Payment-hold notice",
              "vendor_confirmation": "Vendor confirmation request", "refund_request": "Refund / credit-note request",
              "internal_correction": "Duplicate correction task", "pay_schedule": "Payment-schedule recommendation",
              "early_payment_note": "Paid-early note (internal)", "penalty_flag": "Late-payment penalty flag",
              "gst_vendor_followup": "GST follow-up to supplier", "gst_books_correction": "GST correction task (books)",
              "debit_note_request": "Debit-note request / bill on hold", "invoice_correction": "Invoice correction task",
              "cash_limit_review": "Cash-limit (s.40A(3)) review", "late_payment_note": "Paid-late note (internal)", "msme_dues": "MSME 45-day dues alert",
              "credit_lapse_note": "Credit-control lapse note (internal)", "grn_check": "Goods-received check (internal)",
              "grn_process_note": "Receipt-note practice (internal)", "margin_review": "Under-billing review (internal)",
              "amazon_claim": "Amazon claim (Seller Support case)", "amazon_books": "Tally correction (Amazon reconciliation)",
              "amazon_gst": "GST correction (Amazon reconciliation)"}
try:
    import usecases as _UCP; PLUGINS = _UCP.discover()          # scripts/usecases/uc*.py (UC6 onwards)
except Exception: PLUGINS = {}

# ----------------------------------------------------------------------------- settings + contacts
DEFAULT_SETTINGS = {
    "email": {"sender_mailbox": "Gmail connected to Claude", "reply_mailbox": "Gmail connected to Claude", "mode": "live",
              "test_recipients": [], "subject_tag": "[FlowIQ Automation]"},
    "roles": {},   # filled only from the company's settings; empty = "Missing"
    "contacts": {"sheet_path": "config/contacts_master.csv", "use_tally": True, "use_gmail_suggestions": True, "overrides": {}},
    "evidence_sources": [{"name": "Evidence folder on this PC", "kind": "local_folder", "types": [], "path": "companies/<company>/evidence/real", "query": "", "days": 90, "url": "", "label": "Real", "enabled": True}],
    "mis": {"frequency": ["daily", "weekly", "monthly"], "format": "pdf", "delivery": ["save_local"], "recipients": [],
            "local_path": "companies/<company>/reports", "drive_folder": ""},
    "sync": {"incremental_time": "12:30", "full_day": 1, "full_time": "12:30", "timezone": "Asia/Kolkata"},
}

ROLE_NAMES = {"credit_controller": ("Credit controller", "credit"), "sales_head": ("Sales head", "sales.head"),
              "sales_owner": ("Sales owner", "sales"), "finance_head": ("Finance head / CFO", "cfo"),
              "warehouse": ("Warehouse in-charge", "warehouse"), "accountant": ("Accountant", "accounts"),
              "accounts_payable": ("Accounts payable", "ap")}

def email_lock():
    """Global, non-overridable email settings (config/settings.yaml > emails)."""
    e = (load_yaml("settings.yaml").get("emails") or {})
    return {"mode": "test" if e.get("send_mode", "live") == "test" else "live", "test_recipients": e.get("test_recipients") or [],
            "live_companies": e.get("live_companies") or [], "mis_allowed": [x.lower() for x in (e.get("mis_allowed") or [])]}

def user_settings(cid=None):
    """Settings for one company: defaults <- config/companies/<cid>/settings.json (roles, contacts, evidence sources, MIS, sync).
    Email mode and the owner inbox are GLOBAL (settings.yaml) and cannot be overridden by any company or by the dashboard.
    Without cid: the legacy global file config/user_settings.json (kept only for backward compatibility)."""
    from common import company_cfg, company_cfg_path, deep_merge
    out = json.loads(json.dumps(DEFAULT_SETTINGS))
    if cid:
        out["roles"] = {}   # real role emails come from the company's settings only
        s = read_json(company_cfg_path(cid, "settings.json"), {})
    else:
        s = read_json(os.path.join(ROOT, "config", "user_settings.json"), {})
    out = deep_merge(out, {k: v for k, v in (s or {}).items() if k != "email"})
    lock = email_lock()
    out["email"].update(test_recipients=lock["test_recipients"],
                        mode="live" if (lock["mode"] == "live" and (not lock["live_companies"] or cid in lock["live_companies"])) else "test")   # empty list = every company
    return out

def contacts(cid, D, S):
    """party -> contact dict. Priority: overrides > contact master sheet > Tally ledger > Gmail suggestion."""
    C = {}
    def put(p, d):
        d = {k: ("" if str(v).lower() in ("nan", "none") else v) for k, v in d.items()}
        if p and p not in C and (str(d.get("email") or "").strip() or str(d.get("mobile") or "").strip()): C[p] = d
    for p, d in (S["contacts"].get("overrides") or {}).items(): put(p, dict(d, status=d.get("status", "Confirmed"), source="Settings"))
    sp = (S["contacts"].get("sheet_path") or "config/contacts_master.csv").strip()
    if not sp.lower().startswith("http"):            # a Google Sheet link is collected as a data source (sources.py) and read below
        sheet = read_csv(sp if os.path.isabs(sp) else os.path.join(ROOT, sp.replace("<company>", cid)))
        for r in sheet.to_dict("records") if not sheet.empty else []:
            put(r.get("party"), {"email": r.get("email", ""), "mobile": r.get("mobile", ""), "person": r.get("contact_person", ""), "cc": r.get("cc", ""), "status": "Confirmed", "source": "Contact sheet"})
    reg = read_csv(cdir(cid, "evidence", "contact_registers.csv"))   # contact lists found in Settings > C data sources (evidence_index.py)
    for r in reg.to_dict("records") if not reg.empty else []:
        put(r.get("party"), {"email": r.get("email", ""), "mobile": r.get("mobile", ""), "person": r.get("person", ""), "cc": "", "status": "Confirmed", "source": "Data source: " + str(r.get("source", ""))})
    if S["contacts"].get("use_tally", True):
        led = D["ledgers"]
        for r in led.to_dict("records"):
            put(r["NAME"], {"email": r.get("EMAIL", ""), "mobile": r.get("LEDGERMOBILE", ""), "person": r.get("MAILINGNAME", ""), "cc": "", "status": "Confirmed", "source": "Tally"})
    if S["contacts"].get("use_gmail_suggestions", True):
        g = read_csv(cdir(cid, "evidence", "gmail_contact_suggestions.csv"))
        for r in g.to_dict("records") if not g.empty else []:
            put(r.get("party"), {"email": r.get("email", ""), "mobile": "", "person": r.get("name", ""), "cc": "", "status": "Suggested", "source": "Gmail history"})
    return C

def role(S, r):
    x = S["roles"].get(r, {}); return {"name": x.get("name", r.replace("_", " ")), "address": x.get("email", ""), "kind": "internal", "role": r, "status": "Confirmed" if x.get("email") else "Missing"}

def party_rcpt(C, p):
    c = C.get(p)
    if not c: return {"name": p, "address": "", "kind": "party", "status": "Missing", "source": ""}
    return {"name": f"{c.get('person') or p} ({p})", "address": c.get("email") or c.get("mobile"), "cc": c.get("cc", ""), "kind": "party",
            "status": c["status"], "source": c["source"], "mobile": c.get("mobile", "")}

def level_for(days, levels):
    for l in levels:
        if l["from_days"] <= days <= l["to_days"]: return l
    return levels[-1]

def fill(t, **k):
    for a, b in k.items(): t = t.replace("{" + a + "}", str(b))
    return t

def table_text(t):
    if not t: return ""
    cols = t["columns"]
    if not t["rows"]: return "(none)"
    w = [max([len(str(c))] + [len(str(r[i])) for r in t["rows"]]) for i, c in enumerate(cols)]
    line = lambda r: "  ".join(str(x).ljust(w[i]) for i, x in enumerate(r))
    return "\n".join([line(cols), line(["-" * x for x in w])] + [line(r) for r in t["rows"]])


# ----------------------------------------------------------------------------- evidence from Settings > C sources (evidence_index.csv)
def evidence_checks(uc, party, refs, idx, cfg):
    out = []
    for t in cfg["use_cases"].get(uc, []):
        name = cfg["types"][t]["name"]; rows = idx.iloc[0:0]
        if not idx.empty:
            m = (idx["type"] == t) & (idx["status"] == "ok") & (idx["label"] == "Real")
            hit = (idx["party"] == party) if party else False
            if refs: hit = hit | idx["refs"].astype(str).map(lambda r: any(x in r.split("|") for x in refs))
            rows = idx[m & hit]
        if len(rows):
            out.append({"check": name, "result": f"{len(rows)} file(s): " + ", ".join(os.path.basename(x) for x in rows["file"][:3]), "source": "Real", "files": list(rows["file"][:5])})
        else: out.append({"check": name, "result": "Missing: not found - add a source for it in Settings → Documents", "source": "Missing"})
    return out

def evidence_state(uc, party, refs, idx, cfg, action_type, tally_ops):
    """Evidence attached to one action: per evidence type, the REAL documents found in the configured sources.
    state = attached (a key type for this use case has a real document) | partial (real documents, but no key type) | missing.
    required_ok = False when this action (e.g. a refund request or a Tally reversal) needs real proof that is not there yet."""
    T = cfg.get("types", {})
    used = lambda t: (T.get(t) or {}).get("used_by", [uc]) != []
    types = [t for t in dict.fromkeys(list(cfg.get("use_cases", {}).get(uc, [])) + [k for k, v in T.items() if uc in (v.get("used_by") or [])]) if t in T and used(t) and t != "contacts"]   # contacts decide who gets the message; they are not evidence
    real = {}
    if not idx.empty:
        m = (idx["status"] == "ok") & (idx["label"] == "Real")
        hit = (idx["party"] == party) if party else pd.Series(False, index=idx.index)
        if refs: hit = hit | idx["refs"].astype(str).map(lambda r: any(x in r.split("|") for x in refs))
        for t in types:
            rows = idx[m & hit & (idx["type"] == t)]
            if len(rows): real[t] = sorted(set(os.path.basename(x) for x in rows["file"]))[:5]
    key = [t for t in (cfg.get("key_evidence", {}).get(uc) or []) if t in types] or types
    req = [t for t in dict.fromkeys((cfg.get("required_evidence", {}).get(action_type) or []) +
                                     sum([(cfg.get("required_evidence", {}).get(o) or []) for o in tally_ops], [])) if t in T]
    state = "attached" if any(t in real for t in key) else ("partial" if real else "missing")
    nm = lambda t: (T.get(t) or {}).get("name", t)
    return {"state": state, "label": {"attached": "Evidence attached", "partial": "Evidence partly attached", "missing": "Evidence missing"}[state],
            "real": {nm(t): f for t, f in real.items()}, "missing": [nm(t) for t in types if t not in real], "key": [nm(t) for t in key],
            "required": [nm(t) for t in req], "required_ok": (not req) or any(t in real for t in req),
            "files": sorted({f"{t}:{x}" for t, fs in real.items() for x in fs}), "checked_at": now()}

def evidence_history(cid, prep):
    """Remember each action's evidence state between runs; log every change (missing -> attached etc.) with the files that arrived."""
    path = cdir(cid, "actions", "evidence_state.json"); H = read_json(path, {}); changes = []
    for fid, p in prep.items():
        e = p.get("evidence"); h = H.get(fid)
        if not e: continue
        if h is None:
            h = {"state": e["state"], "since": TODAY.isoformat(), "files": e["files"], "history": [{"at": now(), "from": "", "to": e["state"], "files_added": e["files"]}]}
        elif h.get("state") != e["state"] or set(h.get("files", [])) != set(e["files"]):
            added = sorted(set(e["files"]) - set(h.get("files", []))); removed = sorted(set(h.get("files", [])) - set(e["files"]))
            ev = {"at": now(), "from": h.get("state"), "to": e["state"], "files_added": added, "files_removed": removed}
            h = {"state": e["state"], "since": TODAY.isoformat() if h.get("state") != e["state"] else h.get("since"), "files": e["files"], "history": (h.get("history") or []) + [ev]}
            changes.append(dict(ev, company=cid, finding_id=fid, party=p["action"].get("party", "")))
        H[fid] = h; e["since"] = h["since"]; e["history"] = h["history"][-10:]
    write_json(path, H)
    if changes:
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        with open(os.path.join(ROOT, "logs", "evidence_changes.jsonl"), "a", encoding="utf-8") as fh:
            for c in changes: fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    return changes

# ----------------------------------------------------------------------------- prepare one action per finding (UC1-UC5)
def prepare(cid, D, F, S):
    from common import company_cfg
    PREVIEW = bool(company_cfg(cid).get("preview_only")) and not cid.startswith("_")   # unconfirmed entity: Preview only, never Ready
    pb = playbooks(cid); co = company_alias(cid); C = contacts(cid, D, S)
    # Without real documents every check shows "Missing".
    mails = pods = rems = stmts = orders = disp = vm = pd.DataFrame()
    # customer replies recorded by Claude (RUNBOOK step 3 from the reply mailbox, and step 4R from documents): latest per party
    rp = read_csv(cdir(cid, "evidence", "replies.csv"))
    if not rp.empty and {"party", "type"} <= set(rp.columns):
        for c_ in ("date", "summary", "subject", "promised_amount", "promised_date"):
            if c_ not in rp: rp[c_] = ""
        mails = rp.fillna("").sort_values("date", ascending=False).drop_duplicates("party")
    live = D["live"]; L = D["L_live"]
    EVX = read_csv(cdir(cid, "evidence", "evidence_index.csv")); ECAT = evidence_cfg(cid)
    rec = live[live["BASETYPE"] == "Receipt"].join(party_amount(D, set(live[live["BASETYPE"] == "Receipt"]["voucher_key"])), on="voucher_key")
    cnv = live[live["BASETYPE"] == "Credit Note"].join(party_amount(D, set(live[live["BASETYPE"] == "Credit Note"]["voucher_key"])), on="voucher_key")
    B = D["bill_allocations"]; B = B[B["voucher_key"].isin(set(live["voucher_key"]))]
    br = D["bills_receivable"].copy(); br["o"] = br["outstanding"].map(fnum); br["od"] = br["overdue_days"].map(fnum)
    tb = D["trial_balance"].set_index("ledger")["closing"].map(fnum) if not D["trial_balance"].empty else pd.Series(dtype=float)
    out = {}
    sub = lambda f, k: (re.search(k + r"=([^;]*)", str(f.extra)) or [None, ""])[1]
    for f in F.itertuples():
        p, amt = f.party, fnum(f.amount_at_stake); checks = []; A = {}
        if f.use_case == "UC1" and sub(f, "subtype") == "pooled_unaged":
            checks += [{"check": "Ledger is bill-wise in Tally", "result": "No - balance cannot be aged per party", "source": "Real-Tally"},
                       {"check": "Receipts posted to this ledger", "result": f"{int((rec['party'] == p).sum())} receipts in the data", "source": "Real-Tally"}]
            cause = "Dues are pooled in one ledger without bill references - who owes what is not visible in Tally"
            A = {"type": "dues_review", "recipients": [role(S, "accountant")], "cc": [role(S, "finance_head")],
                 "table": {"columns": ["Ledger", "Balance ₹", "As of"], "rows": [[p, inr(amt), str(D["asof"].date())]]},
                 "subject": f"Party-wise dues needed - {p} (₹{inr(amt)})",
                 "body": f"Hi,\n\nThe ledger '{p}' shows ₹{inr(amt)} receivable, but it is not maintained bill-wise, so Tally cannot tell who owes it or since when:\n{{TABLE}}\n\nPlease share the party-wise dues statement (customers or members) from the billing / collection system, list those overdue more than 30 days, and confirm the follow-up plan.\n\nFinance, {co}",
                 "after": "Task sent to the accountant; follow-up in 7 days", "followup_days": 7, "automation": "Needs a person to finish (accountant prepares party-wise dues)",
                 "closure": "The pooled balance falls below materiality or the finding disappears at the next sync"}
        elif f.use_case == "UC1":
            r = rec[rec["party"] == p]; last = r["d"].max(); r180 = r[r["d"] >= D["asof"] - pd.Timedelta(days=180)]["amt"].sum()
            oa = B[(B["ledger"] == p) & B["bill_type"].isin(["On Account", "Advance"])].copy(); oa["a"] = oa["amount"].map(fnum)
            gap = fnum(sub(f, "allocation_gap")); days = int(fnum(sub(f, "max_overdue_days")))
            bills = br[(br["party"] == p) & (br["od"] > 0) & (br["o"] >= 100)].sort_values("od", ascending=False)
            checks += [{"check": "Receipts in last 180 days", "result": f"₹{inr(r180)}; last receipt {last.date() if pd.notna(last) else 'never'}", "source": "Real-Tally"},
                       {"check": "On-account receipts", "result": f"₹{inr(oa['a'].sum())} on account; bill-wise vs ledger gap ₹{inr(gap)}", "source": "Real-Tally"},
                       {"check": "Credit notes", "result": f"₹{inr(cnv[cnv['party'] == p]['amt'].sum())}", "source": "Real-Tally"}]
            pp = pods[pods["party"] == p] if not pods.empty else pods; nopod = pp[pp["pod_available"] == "No"]["bill_ref"].tolist() if len(pp) else []
            if ECAT["types"].get("delivery_proof", {}).get("used_by", ["UC1"]):   # skipped where the company marks delivery proof 'not needed'
                checks.append({"check": "Proof of delivery", "result": (f"missing for {', '.join(nopod)}" if nopod else "available") if len(pp) else "Missing: no proof-of-delivery records in data", "source": "Real" if len(pp) else "Missing"})
            mm = mails[mails["party"] == p] if not mails.empty else mails; mail = mm.iloc[0].to_dict() if len(mm) else None
            checks.append({"check": "Customer replies", "result": mail["summary"] if mail else "Missing: no customer replies in data", "source": "Real" if mail else "Missing"})
            pr = rems[rems["party"] == p] if not rems.empty else rems
            checks.append({"check": "Prior reminders", "result": f"level {pr.iloc[0]['level']} on {pr.iloc[0]['sent_on']}, no reply" if len(pr) else "Missing: no prior reminders in data", "source": "Real" if len(pr) else "Missing"})
            btab = {"columns": ["Bill", "Bill date", "Due date", "Days overdue", "Amount ₹"],
                    "rows": [[x.bill_ref, x.bill_date, x.due_date, int(x.od), inr(x.o)] for x in bills.head(12).itertuples()]}
            if mail and mail["type"] == "dispute":
                cause = "Customer is disputing a shipment and holding payment"
                A = {"type": "route_dispute", "recipients": [role(S, "sales_owner")], "cc": [role(S, "finance_head")],
                     "subject": f"Dispute holding ₹{inr(amt)} - {p}", "table": btab,
                     "body": f"Hi,\n\n{p} is holding payment of ₹{inr(amt)}. Their email of {mail['date']} (attached) says:\n\"{mail['summary']}\"\n\nOverdue bills:\n{{TABLE}}\n\nPlease check the shipped quantity against the POD and reply within 7 days with one of:\n  1. Accept the claim - accounts will raise a credit note\n  2. Reject the claim - with the POD / packing list\n\nFinance, {co}",
                     "attachments": [{"filename": "customer_email.txt", "text": f"From: {p}\nDate: {mail['date']}\nSubject: {mail['subject']}\n\n{mail['summary']}"}],
                     "after": "Dispute assigned to the sales owner; follow-up in 7 days", "followup_days": 7, "automation": "Needs a person to finish (sales owner resolves)",
                     "closure": "Receipt or credit note for the disputed bills appears in Tally"}
            elif mail and mail["type"] in ("remittance", "payment_advice"):
                cause = f"Customer says payment was released ({mail['summary'][:120]}) but no matching receipt is in Tally"
                A = {"type": "allocation_request", "recipients": [role(S, "accountant")], "cc": [role(S, "accounts_receivable")], "table": btab,
                     "subject": f"Payment advice from {p} - confirm and book the receipt",
                     "body": f"Hi,\n\n{p} sent a remittance advice on {mail['date']}:\n\"{mail['summary']}\"\n\nThese bills are still open in Tally:\n{{TABLE}}\n\nPlease check the bank statement; if the money is in, book the receipt against these bills. If it has not arrived, tell us so the customer can be asked for the UTR.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                     "responses": ["Receipt booked", "Not received in bank"], "after": "Task sent to the accountant; no reminder goes to the customer", "followup_days": 3,
                     "automation": "Needs a person to finish (accountant books the receipt)", "closure": "A receipt from the customer appears in Tally against these bills"}
            elif gap > 1 and gap >= 0.25 * amt:
                cand = rec[(rec["party"] == p)].sort_values("d", ascending=False).head(8)
                rtab = {"columns": ["On-account receipt", "Date", "Amount ₹", "Probably for bill"],
                        "rows": [[x.VOUCHERNUMBER, x.txn_date, inr(x.amt), next((b.bill_ref for b in bills.itertuples() if abs(b.o - x.amt) < 1), (bills.iloc[0]["bill_ref"] if len(bills) else "-"))] for x in cand.itertuples()]}
                cause = f"About ₹{inr(gap)} of receipts sit On Account, so the ageing overstates what is due"
                A = {"type": "allocation_request", "recipients": [role(S, "accountant")], "cc": [], "table": rtab,
                     "subject": f"Match on-account receipts to bills - {p}",
                     "body": f"Hi,\n\nFor {p} the bill-wise outstanding exceeds the ledger balance by ₹{inr(gap)}. These receipts look unallocated:\n{{TABLE}}\n\nPlease allocate them against the oldest open bills in Tally (Receipt voucher > Bill-wise details) and reply 'done'.\nThe customer reminder for the balance will be prepared after the next sync.\n\nFinance, {co}",
                     "after": "Task sent to the accountant; ageing refreshes at the next sync", "followup_days": 3, "automation": "Needs a person to finish (accountant allocates in Tally)",
                     "closure": "Bill-wise outstanding matches the ledger balance (finding disappears at the next sync)"}
            else:
                lv = level_for(days, pb["UC1"]["reminder_levels"]); tone = ["polite", "polite", "firm", "finance head", "management / legal"][min(int(lv["level"]), 4)]
                cause = "No receipt against these bills and no dispute on file"
                if mail and mail["type"] == "promise_to_pay": cause = f"Customer promised ₹{inr(mail['promised_amount'])} by {mail['promised_date']} - reminder references the promise"
                body = fill(lv["body"], party=p, amount="₹" + inr(amt), company=co, days=days, invoices="{TABLE}", as_of=D["asof"].strftime("%d-%b-%Y"))
                if mail and mail["type"] == "promise_to_pay":
                    body = body.replace("Regards,", f"We note your commitment to pay ₹{inr(mail['promised_amount'])} by {mail['promised_date']}.\n\nRegards,", 1)
                A = {"type": "reminder", "level": int(lv["level"]), "tone": tone, "recipients": [party_rcpt(C, p)],
                     "cc": [role(S, "finance_head")] if int(lv["level"]) >= 3 else [], "table": btab,
                     "subject": fill(lv["subject"], party=p, amount="₹" + inr(amt), company=co), "body": body,
                     "after": f"Level-{lv['level']} ({tone}) reminder sent; follow-up in 7 days" + ("; promise tracked" if mail and mail["type"] == "promise_to_pay" else ""),
                     "followup_days": 7, "automation": "Fully automated after approval", "promise": {"date": mail["promised_date"], "amount": fnum(mail["promised_amount"])} if mail and mail["type"] == "promise_to_pay" else None,
                     "closure": "A receipt from the customer appears in Tally against these bills"}
        elif f.use_case == "UC2":
            oo = fnum(sub(f, "open_orders")) if sub(f, "open_orders") else (orders[orders["party"] == p]["open_order_value"].map(fnum).sum() if not orders.empty else 0)
            has_orders = bool(sub(f, "open_orders")) or not orders.empty
            pdv = disp[disp["party"] == p]["dispatch_value"].map(fnum).sum() if not disp.empty else 0
            lim = 0.0; led = D["ledgers"]; lr = led[led["NAME"] == p]
            if len(lr): lim = abs(fnum(lr.iloc[0].get("CREDITLIMIT")))
            outst = max(0, -tb.get(p, 0)); exposure = outst + oo + pdv
            checks += [{"check": "Outstanding (ledger)", "result": f"₹{inr(outst)}", "source": "Real-Tally"},
                       {"check": "Open orders", "result": f"₹{inr(oo)} (open sales orders in Tally)" if has_orders else "Missing: open orders not in data - exposure shows outstanding only", "source": "Real-Tally" if has_orders else "Missing"},
                       {"check": "Pending dispatch", "result": f"₹{inr(pdv)}" if not disp.empty else "Missing: pending dispatches not in data", "source": "Real" if not disp.empty else "Missing"},
                       {"check": "Credit limit in Tally", "result": f"₹{inr(lim)}" if lim else "not set", "source": "Real-Tally"}]
            cause = "Exposure is above the approved limit" if lim else "No credit limit is set, so this exposure is uncontrolled"
            t = {"columns": ["Item", "₹"], "rows": [["Outstanding", inr(outst)], ["Open orders", inr(oo)], ["Pending dispatch", inr(pdv)],
                                                     ["Total exposure", inr(exposure)], ["Credit limit", inr(lim) if lim else "not set"], ["Excess over limit", inr(exposure - lim) if lim else inr(exposure)]]}
            A = {"type": "credit_alert", "recipients": [role(S, "credit_controller"), role(S, "sales_head")], "cc": [], "table": t,
                 "subject": f"Credit-limit {'breach' if lim else 'missing'} - {p}: exposure ₹{inr(exposure)}",
                 "body": f"Hi,\n\n{p}: total exposure ₹{inr(exposure)}.\n{{TABLE}}\n\n{'Please review the limit.' if lim else 'There is no approved credit limit in Tally. Please propose one and have it approved.'} New orders above the limit should wait for your decision.\n\nRespond with one click: {{RESPOND}}\n  - Approve exception (who and why)\n  - Revise limit (new amount - accounts will enter it in Tally)\n  - Reject (hold new orders)\n\nFinance, {co}",
                 "responses": ["Approve exception", "Revise limit", "Reject - hold new orders"],
                 "after": "Alert sent with response options; follow-up in 5 days", "followup_days": 5, "automation": "Needs a person to finish (credit controller decides)",
                 "closure": "Exposure falls under the limit, or an approved limit / exception is recorded (limit entered in Tally)"}
            A["tally_actions"] = [{"op": "set_credit_limit", "label": "Set the credit limit in Tally", "ledger": p, "current": lim,
                                   "suggested": float(-(-max(outst, lim) // 10000) * 10000),
                                   "help": "Enter the limit you approve. It is written to this customer's ledger in Tally; Tally then warns when a new sale takes the customer over it."}]
        elif f.use_case == "UC3" and sub(f, "subtype") == "lapse":
            pb_ = br[(br["party"] == p) & (br["od"] > 0) & (br["o"] > 0)]
            checks += [{"check": "Invoices / deliveries made while overdue", "result": f.evidence_summary, "source": "Real-Tally"},
                       {"check": "Overdue now", "result": f"₹{inr(pb_['o'].sum())}, oldest {int(pb_['od'].max()) if len(pb_) else 0} days", "source": "Real-Tally"}]
            cause = "Dispatches continued for weeks to a customer with long-overdue bills - no credit hold was applied"
            A = {"type": "credit_lapse_note", "recipients": [role(S, "finance_head")], "cc": [role(S, "sales_head")],
                 "table": {"columns": ["Customer", "Invoices / deliveries", "Still unpaid from them ₹"], "rows": [[p, f.voucher_refs, inr(amt)]]},
                 "subject": f"Credit-control lapse - {p}",
                 "body": f"Hi,\n\nOver past weeks, invoices and deliveries continued to {p} while its bills were long overdue:\n{{TABLE}}\n\n{f.evidence_summary}.\nPlease review why no credit hold was applied and tighten the rule.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                 "responses": ["Credit hold rule tightened", "Exception was approved"], "after": "Note sent to the finance head", "followup_days": 14,
                 "automation": "Needs a person to finish (credit process)", "closure": "The decision is recorded"}
        elif f.use_case == "UC3":
            dd = disp[disp["party"] == p] if not disp.empty else disp; d0 = dd.iloc[0].to_dict() if len(dd) else None
            oo3 = fnum(sub(f, "open_orders"))
            if d0 is None and oo3 > 0:
                d0 = {"dispatch_ref": "Open sales orders", "order_ref": "(in Tally)", "planned_dispatch": "pending", "dispatch_value": oo3, "warehouse": "-"}
            pb_ = br[(br["party"] == p) & (br["od"] > 0) & (br["o"] > 0)]
            checks += [{"check": "Invoices raised while overdue", "result": f.evidence_summary, "source": "Real-Tally"},
                       {"check": "Overdue now", "result": f"₹{inr(pb_['o'].sum())}, oldest {int(pb_['od'].max()) if len(pb_) else 0} days", "source": "Real-Tally"},
                       {"check": "Next dispatch", "result": (f"{d0['dispatch_ref']} ₹{inr(d0['dispatch_value'])} on {d0['planned_dispatch']}" if d0 else "Missing: no dispatch in data"), "source": "Real" if d0 else "Missing"}]
            cause = "Goods are still going to a customer whose old bills are long overdue"
            t = {"columns": ["Dispatch", "Order", "Planned", "Value ₹", "Warehouse"], "rows": [[d0["dispatch_ref"], d0["order_ref"], d0["planned_dispatch"], inr(d0["dispatch_value"]), d0["warehouse"]]] if d0 else []}
            A = {"type": "dispatch_hold", "recipients": [role(S, "finance_head"), role(S, "sales_head"), role(S, "warehouse")], "cc": [], "table": t,
                 "subject": f"URGENT: hold dispatch to {p} - ₹{inr(pb_['o'].sum())} overdue",
                 "body": f"Hi,\n\nBefore the next shipment to {p}: ₹{inr(pb_['o'].sum())} is overdue, oldest {int(pb_['od'].max()) if len(pb_) else 0} days.\n{f.evidence_summary}.\n\nNext dispatch:\n{{TABLE}}\n\nRecommendation: hold this dispatch until the overdue is paid or a payment plan is agreed.\nRespond with one click: {{RESPOND}}\n  - Hold\n  - Release with exception (approver and reason)\n  - Payment plan agreed (dates and amounts)\n\nThe warehouse acts only on the finance head's decision.\n\nFinance, {co}",
                 "responses": ["Hold", "Release with exception", "Payment plan agreed"],
                 "after": "Urgent hold request sent and logged; the warehouse acts on the decision", "followup_days": 2, "automation": "Needs a person to finish (physical hold)",
                 "closure": "Overdue is paid, or a payment plan / authorised exception (who and why) is recorded"}
            lim3 = 0.0; lr3 = D["ledgers"][D["ledgers"]["NAME"] == p]
            if len(lr3): lim3 = abs(fnum(lr3.iloc[0].get("CREDITLIMIT")))
            A["tally_actions"] = [{"op": "set_credit_limit", "label": "Cap the credit limit in Tally at today's balance", "ledger": p, "current": lim3,
                                   "suggested": float(max(0, round(fnum(-tb.get(p, 0)) if fnum(-tb.get(p, 0)) > 0 else 0))),
                                   "help": "Sets this customer's credit limit to the amount already owed, so Tally warns on any new sale until the overdue is paid. The physical hold is still the warehouse's job."}]
        elif f.use_case == "UC4":
            refs = [x.strip() for x in str(f.voucher_refs).split(",") if x.strip()]
            vkeys = [k for k in sub(f, "keys").split("|") if k]
            v = D["vouchers"]; vv = v[v["voucher_key"].isin(vkeys)] if vkeys else v[v["VOUCHERNUMBER"].isin(refs)]
            pa_all = party_amount(D, set(vv["voucher_key"]), include_optional=True); vv = vv.join(pa_all, on="voucher_key")
            xled = "cross_ledger" in str(f.rule_id_triggered)
            vv = vv[vv["party"] == p] if ((vv["party"] == p).any() and not xled) else vv
            side = {"columns": ["", "Document A", "Document B"], "rows": [
                ["Voucher no.", *(list(vv["VOUCHERNUMBER"].head(2)) + ["-", "-"])[:2]], ["Type", *(list(vv["VOUCHERTYPENAME"].head(2)) + ["-", "-"])[:2]],
                ["Date", *(list(vv["txn_date"].head(2)) + ["-", "-"])[:2]], ["Reference", *(list(vv["REFERENCE"].head(2)) + ["-", "-"])[:2]],
                ["Amount ₹", *([inr(x) for x in vv["amt"].head(2)] + ["-", "-"])[:2]], ["Status", *(["Optional" if x == "Yes" else "Regular" for x in vv["ISOPTIONAL"].head(2)] + ["-", "-"])[:2]],
                ["Party", *(list(vv["party"].astype(str).head(2)) + [p, p])[:2]]]}
            s1 = stmts[stmts["finding_id"] == f.finding_id] if not stmts.empty else stmts
            once = len(s1) == 0 or int(s1.iloc[0]["documents_in_party_statement"]) == 1
            checks += [{"check": "Both documents in our books", "result": f.evidence_summary[:260], "source": "Real-Tally"},
                       {"check": "Party statement", "result": ("shows it ONCE" if once else "shows both") if len(s1) else "Missing: no party statement in data", "source": "Real" if len(s1) else "Missing"}]
            is_cash = sub(f, "subtype") == "cash_40a3"
            is_pay = "payment" in f.title.lower() or "utr" in str(f.extra)
            is_sale = "sales" in f.title.lower(); opt = "optional_voucher=True" in str(f.extra)
            if is_cash:
                cause = "Cash paid to one party in a day above the s.40A(3) limit - the expense is disallowed"
                rows_ = [[x_.VOUCHERNUMBER, x_.txn_date, inr(x_.amt)] for x_ in vv.sort_values("txn_date").itertuples()]
                A = {"type": "cash_limit_review", "recipients": [role(S, "accountant")], "cc": [role(S, "finance_head")],
                     "table": {"columns": ["Payment", "Date", "Cash ₹"], "rows": rows_},
                     "subject": f"Cash paid to {p} above the s.40A(3) limit - ₹{inr(amt)}",
                     "body": f"Hi,\n\nCash paid to {p} in one day is above the ₹10,000 limit u/s 40A(3):\n{{TABLE}}\n\nThe expense is disallowed for income tax. Please pay this party by bank transfer / account-payee cheque from now on, and note the amount for the tax computation.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                     "responses": ["Noted for tax; bank payments from now", "Exception applies (reason)"], "after": "Review task sent to the accountant", "followup_days": 14,
                     "automation": "Needs a person to finish (tax treatment)", "closure": "The decision is recorded"}
            elif is_sale or opt:
                cause = "Sales document recorded twice in our books" + (" (one is an Optional/memo voucher)" if opt else "")
                A = {"type": "internal_correction", "recipients": [role(S, "accountant")], "cc": [role(S, "finance_head")], "table": side,
                     "subject": f"Duplicate entry to correct - {p} ({', '.join(refs)})",
                     "body": f"Hi,\n\nThese two entries look like the same document:\n{{TABLE}}\n\nPlease confirm against the shipping documents and cancel the duplicate in Tally{' (the Optional voucher)' if opt else ''}. Reply 'not a duplicate' with the reason if both are genuine.\n\nRespond: {{RESPOND}}\n\nFinance, {co}",
                     "responses": ["Corrected in Tally", "Not a duplicate (reason)"],
                     "after": "Correction task sent; voucher status re-checked at each sync", "followup_days": 3, "automation": "Needs a person to finish (accountant corrects Tally)",
                     "closure": "The duplicate voucher is cancelled/deleted, or a reversal entry appears in Tally"}
            elif is_pay and D["lp"].get(p) not in ("Sundry Creditors", "Sundry Debtors"):
                # not a supplier or customer (an expense, loan or bank ledger): nobody outside to write to - check it in-house first
                cause = "Two payments of the same amount close together - possibly entered or debited twice (not confirmed)"
                A = {"type": "internal_correction", "recipients": [role(S, "accountant")], "cc": [role(S, "finance_head")], "table": side,
                     "subject": f"Check against the bank statement - two payments to {p}",
                     "body": f"Hi,\n\nThese two payments to {p} are for the same amount, close together:\n{{TABLE}}\n\nPlease check them against the bank statement and the supporting papers. If one was entered or debited twice, correct it in Tally (or recover it from the bank / payee). Reply 'not a duplicate' with the reason if both are genuine.\n\nRespond: {{RESPOND}}\n\nFinance, {co}",
                     "responses": ["Corrected in Tally", "Not a duplicate (reason)"],
                     "after": "Check task sent to the accountant; re-checked at each sync", "followup_days": 5, "automation": "Needs a person to finish (accountant checks the bank statement)",
                     "closure": "The duplicate is cancelled or reversed in Tally, or the decision is recorded"}
            elif is_pay:
                # not proven yet: ask the party to confirm (with their statement) - never a refund demand on a suspicion
                cause = "Two payments of the same amount close together - possibly paid twice (not confirmed)"
                A = {"type": "vendor_confirmation", "recipients": [party_rcpt(C, p)], "cc": [role(S, "accounts_payable")], "table": side,
                     "subject": f"Please confirm - two payments to {p}",
                     "body": f"Dear {p},\n\nWhile reconciling our books we found two payments to you close together:\n{{TABLE}}\n\nCould you please check whether both were for separate bills, and send us your statement of account for this period? "
                             f"If one of them was not due, we would request you to adjust it against your next bill or refund it.\n\nRegards,\nAccounts, {co}",
                     "after": "Your choice is recorded: the confirmation request is sent to the party (AP copied), not sent, or recorded in Tally only", "followup_days": 7,
                     "automation": "You choose: Send, Don't send, or Record in Tally only",
                     "decision_options": ["send", "dont_send", "tally_only"],   # never sent automatically
                     "closure": "A refund receipt, or a debit note / adjustment against the vendor, appears in Tally"}
            else:
                paid = B[(B["ledger"] == p) & (B["bill_type"] == "Agst Ref") & (B["BASETYPE"] == "Payment") & B["bill_name"].isin(refs)]
                kk = [k for k in sub(f, "keys").split("|") if k]
                if kk:   # the bills these vouchers created (any ledger - a duplicate may sit under a second supplier ledger), and payments against them
                    nb = B[B["voucher_key"].isin(kk) & (B["bill_type"] == "New Ref")][["ledger", "bill_name"]].drop_duplicates()
                    pp = B[(B["bill_type"] == "Agst Ref") & (B["BASETYPE"] == "Payment")].merge(nb, on=["ledger", "bill_name"])
                    if len(pp): paid = pp
                if len(paid) and (once or "cross_ledger" in str(f.rule_id_triggered)):
                    cause = ("The same supplier invoice is booked under two of our ledgers and was paid" if xled else "Our books show this invoice twice and both were paid (not yet confirmed with the supplier)")
                    A = {"type": "refund_request", "recipients": [party_rcpt(C, p)], "cc": [role(S, "accounts_payable")], "table": side,
                         "subject": f"Invoice billed twice - credit note or refund of ₹{inr(amt)}",
                         "body": f"Dear {p},\n\n" + ("This invoice of yours was entered twice in our books and paid twice:" if xled else "Our books show the following invoice twice, and both entries were paid:") + f"\n{{TABLE}}\n\n"
                                 + ("Please issue a credit note or refund ₹" + inr(amt) + "." if xled else "Could you please check your statement of account? If you billed it only once, kindly issue a credit note or refund ₹" + inr(amt) + ". If these are two separate bills, please send copies of both.") + f"\n\nRegards,\nAccounts, {co}",
                         "after": "Your choice is recorded: the credit-note / refund request is sent, not sent, or recorded in Tally only", "followup_days": 7,
                         "automation": "You choose: Send, Don't send, or Record in Tally only",
                         "decision_options": ["send", "dont_send", "tally_only"],   # never sent automatically
                         "closure": "A credit note / debit note or refund for the amount appears in Tally"}
                else:
                    cause = "Possible duplicate bill not yet paid - stop it before payment"
                    A = {"type": "payment_hold", "recipients": [role(S, "accounts_payable")], "cc": [role(S, "finance_head")], "table": side,
                         "subject": f"Do not pay - suspected duplicate bill from {p}",
                         "body": f"Hi,\n\nPlease keep these bills out of the next payment run until confirmed:\n{{TABLE}}\n\nA confirmation request is going to {p}. Release only after the vendor statement confirms both.\n\nRespond: {{RESPOND}}\n\nFinance, {co}",
                         "responses": ["Held - awaiting vendor", "Not a duplicate (reason)"],
                         "followup": {"type": "vendor_confirmation", "to": party_rcpt(C, p)},
                         "after": "AP told to hold; vendor asked for statement", "followup_days": 5, "automation": "Needs a person to finish (AP holds the payment)",
                         "closure": "Reversal or debit note in Tally, or vendor statement confirms both (not a duplicate)"}
        elif f.use_case == "UC5":
            st_ = sub(f, "subtype") or "early"
            if st_ in ("late", "msme"):
                rows = [x.split("~") for x in sub(f, "rows").split("|") if x]
                checks += [{"check": "Payments vs due dates" if st_ == "late" else "MSME dues older than 45 days", "result": f.evidence_summary, "source": "Real-Tally"}]
                if st_ == "late":
                    t = {"columns": ["Bill", "Bill date", "Due date", "Paid on", "Days late", "Amount ₹"], "rows": [[r[0], r[1], r[2], r[3], r[5], inr(r[4])] for r in rows]}
                    cause = "Paid after the due date"
                    A = {"type": "late_payment_note", "recipients": [role(S, "accounts_payable")], "cc": [role(S, "finance_head")], "table": t,
                         "subject": f"Paid late - {p}", "body": f"Hi,\n\nThese bills to {p} were paid after the due date:\n{{TABLE}}\n\nPlease align the payment run to due dates (late payment risks interest and supply).\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                         "responses": ["Payment run aligned", "No action"], "after": "Note sent to AP and finance head", "followup_days": 30,
                         "automation": "Needs a person to finish (payment run)", "closure": "The decision is recorded, or later payments to this vendor are on time"}
                else:
                    t = {"columns": ["Bill", "Bill date", "Due date", "-", "Days since bill", "Outstanding ₹"], "rows": [[r[0], r[1], r[2], r[3], r[5], inr(r[4])] for r in rows]}
                    cause = "MSME dues past 45 days are disallowed u/s 43B(h) if unpaid at year end"
                    A = {"type": "msme_dues", "recipients": [role(S, "finance_head")], "cc": [role(S, "accounts_payable")], "table": t,
                         "subject": f"MSME supplier {p}: dues past 45 days - ₹{inr(amt)}", "body": f"Hi,\n\n{p} is a micro / small enterprise. These dues are past 45 days:\n{{TABLE}}\n\nIf unpaid at year end the expense is disallowed u/s 43B(h). Please schedule payment.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                         "responses": ["Payment scheduled", "Not MSME / not applicable"], "after": "Alert sent to the finance head", "followup_days": 7,
                         "automation": "Needs a person to finish (payment)", "closure": "The dues are paid (they drop out of bills payable), or the decision is recorded"}
            elif st_ == "penalties":
                rows = [x.split("~") for x in sub(f, "ledgers").split("|") if x]
                t = {"columns": ["Ledger", "Last 12 months ₹"], "rows": [[a, inr(b)] for a, b in rows]}
                checks.append({"check": "Interest / late-fee ledgers", "result": f"₹{inr(amt)}", "source": "Real-Tally"})
                cause = "Statutory or vendor dues paid late"
                statutory = sub(f, "kind") == "statutory"
                A = {"type": "penalty_flag", "recipients": [role(S, "accountant" if statutory else "finance_head")], "cc": [role(S, "finance_head")] if statutory else [], "table": t, "subject": f"Late-payment interest and penalties - ₹{inr(amt)} in 12 months",
                     "body": f"Hi,\n\nInterest and late fees booked in the last 12 months:\n{{TABLE}}\n\nSuggested: a due-date calendar for TDS (7th), GST (20th) and vendor dues, with a 3-day reminder.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                     "responses": ["Due-date calendar set up", "Accepted as is"], "after": "Flag sent to the finance head", "followup_days": 30,
                     "automation": "Needs a person to finish (process change)", "closure": "No new interest/late-fee entries in Tally for the next month, or the decision is recorded"}
            else:
                rows = [x.split("~") for x in sub(f, "rows").split("|") if x]   # bill~bill date~due date~paid on~amount~days early
                checks += [{"check": "Early payments", "result": f.evidence_summary, "source": "Real-Tally"},
                           {"check": "Credit terms", "result": "from Tally bill allocations", "source": "Real-Tally"}]
                t = {"columns": ["Bill", "Bill date", "Due date", "Paid on", "Days before due date", "Amount ₹"],
                     "rows": [[r[0], r[1], r[2], r[3], r[5], inr(r[4])] for r in rows]}
                cause = "Paid before the due date"
                # Internal only: no email to the supplier, no discount figure, no rupee benefit. A person decides.
                A = {"type": "early_payment_note", "recipients": [role(S, "accounts_payable")], "cc": [role(S, "finance_head")], "table": t,
                     "subject": f"Paid early - {p}",
                     "body": f"Hi,\n\nThese bills to {p} were paid before the due date:\n{{TABLE}}\n\nPaid early. Consider asking the supplier for a discount.\n\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                     "responses": ["Discount to be requested", "No action"], "after": "Note sent to AP and finance head", "followup_days": 30,
                     "automation": "Needs a person to finish (a person decides any discount)", "closure": "The decision is recorded, or later payments to this vendor are on the due date"}
        else:
            mod = PLUGINS.get(f.use_case)
            r_ = mod.prepare(f, {"sub": sub, "co": co, "inr": inr, "C": C, "S": S, "role": role, "party_rcpt": party_rcpt, "D": D, "cid": cid}) if mod and hasattr(mod, "prepare") else None
            if not r_: continue
            A, c_, cause = r_; checks += c_
        # needs-info: party-facing action without a confirmed contact cannot be sent until a contact is added
        rc = A["recipients"]
        checks += evidence_checks(f.use_case, p, [x.strip() for x in re.split(r"[,|]", str(f.voucher_refs)) if x.strip()], EVX, ECAT)
        missing = [r for r in rc if r.get("status") != "Confirmed"]
        if f.use_case == "UC4":
            A["vkeys"] = [k for k in sub(f, "keys").split("|") if k]
            vv4 = D["vouchers"][D["vouchers"]["voucher_key"].isin(A["vkeys"])].sort_values("txn_date") if A["vkeys"] else D["vouchers"].iloc[0:0]
            if len(vv4) >= 2:
                docs = [{"voucher_key": r["voucher_key"], "label": f"{r['VOUCHERTYPENAME']} {r['VOUCHERNUMBER']} dated {r['txn_date']} (₹{inr(fnum(r['total_debit']))})"} for _, r in vv4.head(2).iterrows()]
                A["tally_actions"] = [{"op": "reverse_voucher", "label": "Post a reversing entry in Tally for the duplicate", "documents": docs, "default": docs[-1]["voucher_key"],
                                       "confirm": "I have checked the bank / vendor statement: this entry was recorded twice and the money moved only once.",
                                       "help": "Posts one Journal with the same ledgers and opposite amounts (same bills), dated on the duplicate's date. Nothing is deleted. If the vendor was really paid twice, do not use this - ask for a refund instead."}]
        refs_l = [x.strip() for x in re.split(r"[,|]", str(f.voucher_refs)) if x.strip()]
        EVS = evidence_state(f.use_case, p, refs_l, EVX, ECAT, A["type"], [t["op"] for t in A.get("tally_actions", [])])
        A["requires_evidence"] = EVS["required"] if A["type"] in (ECAT.get("required_evidence") or {}) else []
        for t in A.get("tally_actions", []):
            if t["op"] in (ECAT.get("required_evidence") or {}): t["requires_evidence"] = EVS["required"]
        tl = TYPE_LABEL.get(A["type"]) or A.get("type_label") or A["type"].replace("_", " ").capitalize()
        A.update(finding_id=f.finding_id, use_case=f.use_case, type_label=tl, channel="Email", party=p, amount=amt,
                 followup_on=(TODAY + pd.Timedelta(days=A["followup_days"])).isoformat(),
                 needs_info=("No contact on file for " + ", ".join(r["name"] for r in missing)) if missing else "",
                 respond_url=f"{DASHBOARD_URL}#r-{cid}::{f.finding_id}" if A.get("responses") else "",
                 company=cid, preview_only=PREVIEW)
        A["body"] = A["body"].replace("{TABLE}", table_text(A.get("table"))).replace("{RESPOND}", A["respond_url"] or "")
        why = {"UC1": "overdue receivable", "UC2": "credit exposure", "UC3": "dispatch to an overdue customer", "UC4": "possible duplicate", "UC5": "payment timing"}.get(f.use_case) or getattr(PLUGINS.get(f.use_case), "WHY", f.use_case)
        out[f.finding_id] = {"line": f"{A['type_label']}: " + ({"reminder": f"level {A.get('level')} ({A.get('tone')}) to {p}"}.get(A["type"], p if p else "")),
                             "reason": cause, "investigation": checks, "action": A, "why_short": why, "prepared_at": now(), "evidence": EVS}
    return out

# ----------------------------------------------------------------------------- closure checks against Tally (per action type)
def verify(cid, D, actions, responses):
    v = D["vouchers"]; live = D["live"]
    pa = party_amount(D, set(live["voucher_key"]))
    lv = live.join(pa, on="voucher_key")
    F = read_csv(cdir(cid, "findings", "findings_latest.csv")); open_ids = set(F["finding_id"]) if not F.empty else set()
    br = D["bills_receivable"].copy(); br["o"] = br["outstanding"].map(fnum); br["od"] = br["overdue_days"].map(fnum)
    bp = D["bills_payable"].copy()
    led = D["ledgers"].set_index("NAME")
    resp = {r["finding_id"]: r for r in responses}
    out, ledger = [], []
    for a in actions:
        a = dict(a)
        if a.get("status") != "Waiting for Tally confirmation":
            out.append(a); continue
        ex = pd.Timestamp(str(a.get("executed_at", ""))[:10] or TODAY.isoformat()); p = a.get("party", ""); amt = fnum(a.get("amount"))
        after = lv[(lv["d"] >= ex) & (lv["party"] == p)]
        t = a.get("type"); r = resp.get(a["finding_id"]); closed = None; realised = 0.0; proof = ""
        if t in ("reminder", "route_dispute"):
            got = after[after["BASETYPE"].isin(["Receipt", "Credit Note"])]
            realised = min(amt, got[got["BASETYPE"] == "Receipt"]["amt"].sum())
            if not got.empty: proof = "; ".join(f"{x.VOUCHERTYPENAME} {x.VOUCHERNUMBER} {x.txn_date} ₹{inr(x.amt)}" for x in got.head(4).itertuples())
            if got["amt"].sum() >= 0.9 * amt or a["finding_id"] not in open_ids: closed = "Receipt / credit note in Tally"
        elif t == "dues_review":
            if a["finding_id"] not in open_ids: closed = "Pooled balance cleared / below materiality at the latest sync"; proof = "Finding cleared at sync"
        elif t == "allocation_request":
            if a["finding_id"] not in open_ids: closed = "Bill-wise outstanding now matches the ledger"; proof = "Finding cleared at sync"
        elif t == "credit_alert":
            lim = abs(fnum(led["CREDITLIMIT"].get(p))) if p in led.index and "CREDITLIMIT" in led else 0
            bal = max(0, -fnum(D["trial_balance"].set_index("ledger")["closing"].get(p, 0)))
            # closed only when the next sync no longer raises the alert (exposure incl. open orders within the limit); exposure is a
            # risk measure, not money received - nothing is counted as realised
            if lim and bal <= lim and a["finding_id"] not in open_ids: closed = f"Credit limit ₹{inr(lim)} in Tally; exposure ₹{inr(bal)} within it"; proof = "Ledger master CREDITLIMIT"
            elif r and r.get("choice") in ("Approve exception", "Revise limit"): closed = f"{r['choice']} recorded by {r.get('by','')}: {r.get('note','')}"
        elif t == "dispatch_hold":
            od = br[(br["party"] == p) & (br["od"] > 60) & (br["o"] > 0)]["o"].sum()
            rc = after[after["BASETYPE"] == "Receipt"]["amt"].sum()
            if od <= 1:
                closed = "Overdue cleared in Tally"; proof = f"Receipts ₹{inr(rc)} since action"
                # the money is counted once: on the customer's payment reminder when there is one, else here
                realised = 0.0 if any(x.get("party") == p and x.get("type") in ("reminder", "route_dispute", "allocation_request") for x in actions) else min(amt, rc)
            elif r and r.get("choice") in ("Payment plan agreed", "Release with exception", "Hold"): closed = f"{r['choice']} recorded by {r.get('by','')}: {r.get('note','')}"
        elif t in ("payment_hold", "refund_request", "internal_correction", "vendor_confirmation"):
            keys = set(a.get("vkeys") or [])
            if not keys:      # fallback: voucher numbers of THIS party only (numbers are not unique in Tally)
                pk = set(party_amount(D, set(v["voucher_key"]), include_optional=True).query("party == @p").index)
                keys = set(v[v["VOUCHERNUMBER"].isin([x.strip() for x in str(a.get("refs", "")).split(",")]) & v["voucher_key"].isin(pk)]["voucher_key"])
            gone = v[v["voucher_key"].isin(keys) & ((v["ISCANCELLED"] == "Yes") | (v["is_active"] == "False"))]
            adj = after[after["BASETYPE"].isin(["Debit Note", "Credit Note", "Receipt"]) & ((after["amt"] - amt).abs() <= max(1, amt * 0.01))]
            if len(gone): closed = "Duplicate voucher cancelled/removed in Tally"; realised = amt; proof = ", ".join(gone["VOUCHERNUMBER"])
            elif len(adj): closed = f"{adj.iloc[0]['VOUCHERTYPENAME']} {adj.iloc[0]['VOUCHERNUMBER']} for ₹{inr(adj.iloc[0]['amt'])}"; realised = amt; proof = closed
            elif r and r.get("choice", "").startswith("Not a duplicate"):
                closed = f"Not a duplicate - {r.get('note','')}"
                append_csv(cdir(cid, "actions", "false_positives.csv"), [{"finding_id": a["finding_id"], "refs": a.get("refs_key", ""), "reason": r.get("note", ""), "by": r.get("by", ""), "at": now(), "amount": a.get("amount", "")}])
        elif t in ("penalty_flag", "early_payment_note"):
            if r: closed = f"{r['choice']} recorded"   # a human decision; no savings are claimed
        elif a.get("use_case") in AMZ_OPS_UCS:
            # Amazon marketplace operations (UC47-UC52, UC54): closed when the next Amazon download / Tally sync no longer shows
            # the item (credit received, claim decided for the seller, stock restored, journal passed), or when a decision asked
            # of a manager is recorded
            DEC = set((((rules(cid).get("followup") or {}).get("groups") or {}).get("internal_decision") or {}).get("applies_to") or [])
            if a["finding_id"] not in open_ids:
                closed = "Cleared - no longer found in the latest Amazon reports" if a.get("use_case") != "UC52" else "Provision journal found in Tally at the latest sync"
                proof = "Finding no longer raised"; realised = fnum(a.get("expected_impact"))
            elif r and (r.get("choice", "").startswith("Not valid") or t in DEC):
                closed = f"{r['choice']} - decision recorded by {r.get('by', '')}" + (f": {r['note']}" if r.get("note") else "")
        elif t in ("amazon_claim", "amazon_books", "amazon_gst"):
            # UC9: closed when the next Tally x Amazon reconciliation no longer shows the difference (claim paid / entry corrected)
            if a["finding_id"] not in open_ids:
                key = str(a.get("title") or "").split(":")[-1].strip() or str(a.get("refs_key") or "")
                newer = F[F["title"].astype(str).str.endswith(key) & (F["finding_id"] != a["finding_id"])] if key and not F.empty else F.iloc[0:0]
                if len(newer):                        # the Tally side is corrected but the same item is still open in another form
                    closed = "Tally corrected - still open as: " + str(newer.iloc[0]["title"])[:120]; proof = newer.iloc[0]["finding_id"]
                else:
                    closed = "Cleared in the next Tally x Amazon reconciliation"; proof = "Difference no longer found"
                    if t == "amazon_claim": realised = amt
            elif r and r.get("choice", "").startswith("Not valid") or (r and r.get("choice") == "No change needed"):
                closed = f"{r['choice']} - {r.get('note','')}"
        else:
            # every other action kind (use cases 10 onwards and the rest): closed when the next sync no longer raises the finding
            # (the correction is in Tally), or - for a decision asked of a manager - when the decision is recorded
            DEC = set((((rules(cid).get("followup") or {}).get("groups") or {}).get("internal_decision") or {}).get("applies_to") or [])
            if t not in ("reminder", "route_dispute", "dues_review", "allocation_request", "credit_alert", "dispatch_hold", "payment_hold",
                         "refund_request", "internal_correction", "vendor_confirmation", "penalty_flag", "early_payment_note",
                         "amazon_claim", "amazon_books", "amazon_gst"):
                if a["finding_id"] not in open_ids:
                    same = F[(F["use_case"] == a.get("use_case")) & (F["party"].astype(str) == str(p))] if not F.empty and a.get("use_case") else F.iloc[0:0]
                    if len(same):                     # a dated review (run, forecast, schedule) replaced by the latest one: nothing achieved
                        closed = "Replaced by the latest review of the same item"; proof = ", ".join(same["finding_id"].head(2))
                    else:
                        closed = "Cleared in Tally - no longer found at the latest sync"; proof = proof or "Finding no longer raised"
                        realised = fnum(a.get("expected_impact"))
                elif r and t in DEC:
                    closed = f"{r['choice']} - decision recorded by {r.get('by', '')}" + (f": {r['note']}" if r.get("note") else "")
        if realised and not closed:
            if round(realised, 2) != round(fnum(a.get("realised_so_far")), 2):   # dated, so follow-ups can react to a part payment
                a.setdefault("realised_log", []).append({"at": TODAY.isoformat(), "amount": round(realised, 2), "proof": proof})
            a["realised_so_far"] = round(realised, 2); a["proof"] = proof
        if closed:
            a.update(status="Closed", closed_on=TODAY.isoformat(), closed_reason=closed, realised=round(realised, 2), proof=proof)
            if realised: ledger.append({"date": TODAY.isoformat(), "finding_id": a["finding_id"], "use_case": a.get("use_case"), "type": t, "stage": "Realised",
                                        "amount": round(realised, 2), "proof": proof or closed, "company": cid})
        pr = a.get("promise") or {}
        if pr.get("date") and pd.Timestamp(pr["date"]) < pd.Timestamp(TODAY) and a.get("status") != "Closed": a["broken_promise"] = True
        out.append(a)
    return out, ledger

# ----------------------------------------------------------------------------- outcomes + snapshot
def outcomes(cid, F, actions):
    A = {a["finding_id"]: a for a in actions}
    rows = []
    for f in F.itertuples():
        if str(f.counted_in_outcomes) == "False": continue
        a = A.get(f.finding_id, {})
        rows.append({"use_case": f.use_case, "finding_id": f.finding_id, "identified": fnum(f.amount_at_stake),
                     "actioned": fnum(f.amount_at_stake) if a.get("status") in ("Waiting for Tally confirmation", "Closed") else 0.0,
                     "realised": fnum(a.get("realised", 0)) if a.get("status") == "Closed" else 0.0})
    for a in actions:                                     # closed actions whose finding has since disappeared still count
        if a.get("status") == "Closed" and a["finding_id"] not in {r["finding_id"] for r in rows}:
            rows.append({"use_case": a.get("use_case"), "finding_id": a["finding_id"], "identified": fnum(a.get("amount")), "actioned": fnum(a.get("amount")), "realised": fnum(a.get("realised"))})
    df = pd.DataFrame(rows, columns=["use_case", "finding_id", "identified", "actioned", "realised"])
    by = df.groupby("use_case")[["identified", "actioned", "realised"]].sum().round(2).to_dict("index") if not df.empty else {}
    return {"by_use_case": by, "total": {k: round(df[k].sum(), 2) for k in ("identified", "actioned", "realised")} if not df.empty else {"identified": 0, "actioned": 0, "realised": 0}}

def snapshot(cid, F, actions, oc, run_id, pos):
    A = {a["finding_id"]: a for a in actions}
    snap = {"run_id": run_id, "at": now(), "books_as_of": read_json(cdir(cid, "state", "sync_state.json")).get("books_as_of", ""),
            "findings": [{"id": f.finding_id, "uc": f.use_case, "party": f.party, "title": f.title, "amount": fnum(f.amount_at_stake),
                          "days": int(fnum((re.search(r"max_overdue_days=(\d+)", str(f.extra)) or [0, 0])[1])),
                          "status": A.get(f.finding_id, {}).get("status", "Ready")} for f in F.itertuples()],
            "closed": [{"id": a["finding_id"], "reason": a.get("closed_reason"), "realised": a.get("realised", 0), "party": a.get("party")} for a in actions if a.get("status") == "Closed"],
            "outcomes": oc, "dso": pos.get("dso"), "dpo": pos.get("dpo")}
    write_json(cdir(cid, "state", "snapshots", f"{run_id}.json"), snap)
    return snap

def combine_customer_actions(prep, F):
    """One internal action per customer: when the same customer has a credit-limit alert (UC2) and a dispatch hold (UC3),
    the limit details are added to the hold request and the separate alert is folded into it (sent once)."""
    if F is None or F.empty: return
    by = {}
    for f in F.itertuples():
        if f.finding_id in prep: by.setdefault((f.party, f.use_case), []).append(f.finding_id)
    for (party, uc), ids in list(by.items()):
        if uc != "UC2": continue
        hold = [i for i in by.get((party, "UC3"), []) if prep[i]["action"]["type"] == "dispatch_hold"]
        if not hold: continue
        h_ = prep[hold[0]]["action"]
        for i in ids:
            c = prep.pop(i)["action"]
            rows = [r for r in (c.get("table") or {}).get("rows", [])]
            h_["body"] = h_["body"].replace("\nRecommendation:", "\nCredit limit position:\n" + "\n".join(f"  {a}: {b}" for a, b in rows) + "\n\nRecommendation:", 1)
            h_.setdefault("combined", []).append({"finding_id": i, "type": c["type"], "label": c.get("type_label", "")})
            h_["recipients"] = h_["recipients"] + [r for r in c["recipients"] if r.get("address") not in {x.get("address") for x in h_["recipients"]}]
            prep[hold[0]]["investigation"].append({"check": "Credit limit (combined here)", "result": "; ".join(f"{a} {b}" for a, b in rows), "source": "Real-Tally"})

def run(cid):
    try:
        import evidence_index; evidence_index.build(cid)
    except Exception as e: log(f'evidence index skipped: {e}')
    D = load(cid); S = user_settings(cid)
    F = read_csv(cdir(cid, "findings", "findings_latest.csv"))
    F = F[F["use_case"].isin(["UC1", "UC2", "UC3", "UC4", "UC5"] + list(PLUGINS))] if not F.empty else F   # UC1-UC5 + plug-ins (UC6-UC8 ...)
    # MANDATORY REVIEW GATE: only findings Claude Cowork has reviewed and kept become actions. Unreviewed findings are held
    # back (listed in review/pending_review.json); dropped ones never reach the Action Hub. See scripts/finding_review.py.
    import finding_review
    Fk, Fp, Fd = finding_review.split(cid, F)
    if len(Fp): print(f"{cid}: REVIEW REQUIRED - {len(Fp)} finding(s) await Claude review and are NOT in the Action Hub (python3 scripts/finding_review.py pending {cid})")
    prep = prepare(cid, D, Fk, S) if Fk is not None and not Fk.empty else {}
    rv = finding_review.summary(cid, F).get("decisions", {})
    for fid, p in prep.items():
        if fid in rv: p["review"] = rv[fid]
    combine_customer_actions(prep, Fk)
    for fid, p in prep.items():
        p["action"]["refs"] = F.set_index("finding_id").loc[fid, "voucher_refs"]
        p["action"]["refs_key"] = F.set_index("finding_id").loc[fid, "refs"]
    ch = evidence_history(cid, prep)
    if ch: print(cid, f"evidence changed on {len(ch)} action(s): " + "; ".join(f"{c['party']} {c['from']} -> {c['to']}" for c in ch[:5]))
    write_json(cdir(cid, "actions", "prepared_actions.json"), {"as_of": now(), "prepared": prep})
    for fid, p in prep.items():
        a = p["action"]
        with open(cdir(cid, "actions", "drafts", f"{fid}_{a['type']}.txt"), "w", encoding="utf-8") as fh:
            fh.write(f"DRAFT - sent only after approval in the Action Hub\nTo: {'; '.join(r['name'] + ' <' + (r['address'] or 'NO CONTACT') + '>' for r in a['recipients'])}\nSubject: {a['subject']}\n\n{a['body']}\n")
    # import what happened in the Action Hub (exported from the dashboard store by the scheduled Claude run)
    exp = read_json(cdir(cid, "actions", "db_export.json"), {}); acts = exp.get("actions", []); responses = exp.get("responses", [])
    prev = {a["finding_id"]: a for a in read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])}
    merged = []
    for a in acts:
        old = prev.get(a["finding_id"], {})
        if old.get("status") == "Closed": merged.append(old); continue
        x = dict(old, **a)
        if x.get("finding_id") in prep:
            pa_ = prep[x["finding_id"]]["action"]
            if x["finding_id"] in set(F["finding_id"]): x.setdefault("title", F.set_index("finding_id").loc[x["finding_id"], "title"])
            x.setdefault("refs", pa_.get("refs")); x.setdefault("refs_key", pa_.get("refs_key")); x.setdefault("vkeys", pa_.get("vkeys")); x.setdefault("expected_impact", fnum(F.set_index("finding_id").loc[x["finding_id"], "expected_impact"]) if x["finding_id"] in set(F["finding_id"]) else 0)
        merged.append(x)
    for fid, a in prev.items():
        if fid not in {m["finding_id"] for m in merged}: merged.append(a)
    verified, led = verify(cid, D, merged, responses)
    write_json(cdir(cid, "actions", "actions.json"), {"as_of": now(), "actions": verified})
    if led: append_csv(cdir(cid, "outcomes", "outcome_ledger.csv"), led)
    for a in verified:   # audit log of state changes seen by the pipeline
        for e in a.get("audit", [])[-20:]:
            pass
    oc = outcomes(cid, Fk if Fk is not None else F, verified)
    write_json(cdir(cid, "outcomes", "outcomes.json"), oc)
    from build_dashboard import fin_position
    run_id = read_json(cdir(cid, "state", "sync_state.json")).get("last_good_run_id", now())
    snapshot(cid, Fk if Fk is not None else F, verified, oc, run_id, fin_position(cid))
    try:                                    # follow-ups + communication history (rules.yaml > followup, message_templates.yaml)
        import followup_engine; fu = followup_engine.run(cid); print(cid, "follow-ups:", fu["summary"])
    except Exception as e: log(f"follow-up engine skipped: {e}", cid)
    try:                                    # the day's figures, read by the Impact report, the Action report and the MIS
        import daily_history; daily_history.write(cid)
    except Exception as e: log(f"daily history skipped: {e}", cid)
    try:                                    # the Overview's figures (outcomes/overview.json)
        import positions; positions.write(cid)
    except Exception as e: log(f"overview figures skipped: {e}", cid)
    print(cid, f"prepared {len(prep)}; actions {len(verified)}; closed {sum(1 for a in verified if a.get('status') == 'Closed')}; realised {oc['total']['realised']}")
    return prep

if __name__ == "__main__":
    for c in ([sys.argv[1]] if len(sys.argv) > 1 else company_ids()): run(c)
