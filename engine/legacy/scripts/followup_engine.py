"""followup_engine.py - follow-ups and the communication history of every Action Hub item, FlowIQ Automation.

What it does, each run, per company:
  1. Builds the full communication history of each action that has been sent: the first message (email / WhatsApp), every
     approved follow-up and escalation, delivery status, approvals, replies received, promises, decisions recorded and the
     Tally result that closed it.
  2. Decides the next step from the follow-up rules (rules.yaml > followup, editable in the Rulesheet): when the next
     reminder is due, how its tone changes, who is copied, whether it also goes on WhatsApp, and when to escalate.
  3. When a step is due, drafts it from the wording in config/message_templates.yaml. A draft is NEVER sent here: it waits
     for one-click approval in the Action Hub (followup.send_mode = approval).

Inputs (companies/<cid>/):
  actions/actions.json            actions as verified against Tally (first message, status, closure)
  actions/prepared_actions.json   recipients, bill table and wording of each action
  actions/db_export.json          what happened in the Action Hub: approvals, follow-ups sent, decisions recorded
  comms/replies_feed.json         replies received, one record per reply (written by the mailbox reader; for now a prepared
                                  structured file): {finding_id, at, from, channel, type, text, promise_date, promise_amount}
                                  type: paid | part_paid | promise | dispute | query | acknowledged | out_of_office
  actions/whatsapp_log.csv        WhatsApp sends and their delivery status
Output:
  comms/comm_log.json             per action: message group, state, next step and date, counts, events, current draft
Usage: python3 scripts/followup_engine.py [<company_id>]
"""
import datetime as dt, json, os, re, sys, csv
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, cdir, read_json, write_json, fnum, inr, now, TODAY, company_alias, company_ids, rules, load_yaml, reporting_date

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ROLE_LABEL = {"finance_head": "Finance head", "sales_owner": "Sales owner", "sales_head": "Sales head", "accounts_payable": "Accounts payable",
              "accountant": "Accountant", "credit_controller": "Credit controller", "warehouse": "Warehouse in-charge",
              "purchase_head": "Purchase head", "production_head": "Production head", "tax_manager": "Tax manager"}
try:   # actions sent to the company's own team: a "promise" there is a date for a task or decision, not a payment
    from common import load_yaml as _ly
    _G = ((_ly("rules.yaml").get("followup") or {}).get("groups") or {})
    INTERNAL_TYPES = set((_G.get("internal_task") or {}).get("applies_to") or []) | set((_G.get("internal_decision") or {}).get("applies_to") or [])
except Exception:
    INTERNAL_TYPES = set()
AMZ_OPS_UCS = {"UC47", "UC48", "UC49", "UC50", "UC51", "UC52", "UC54"}   # Amazon marketplace operations: a "promise" is a date for a case / task, not a payment
REPLY_LABEL = {"paid": "Says payment made", "part_paid": "Says part payment made", "promise": "Promised to pay", "dispute": "Raised a dispute",
               "query": "Asked a question", "acknowledged": "Acknowledged", "out_of_office": "Out-of-office reply", "decision": "Decision recorded"}

def d(x):
    """date of an ISO date / datetime string (or None)."""
    if not x: return None
    try: return dt.date.fromisoformat(str(x)[:10])
    except ValueError: return None
def ts(x):
    """sortable timestamp string (local time, no zone) from any ISO value."""
    s = str(x or "")
    if not s: return ""
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if t.tzinfo: t = t.astimezone().replace(tzinfo=None)      # the company's own time zone (TZ of the run)
        return t.isoformat(timespec="minutes")
    except ValueError: return s[:16]
def dmy(x):
    x = d(x); return x.strftime("%d-%b-%Y") if x else ""

def add_days(start, n, skip):
    """start + n days; a day in `skip` (e.g. Sunday) moves to the next working day."""
    x = start + dt.timedelta(days=int(n))
    while DAYS[x.weekday()] in skip: x += dt.timedelta(days=1)
    return x

def group_of(atype, recipients, groups):
    for gk, g in groups.items():
        if atype in (g.get("applies_to") or []): return gk
    ext = any(r.get("kind") == "party" for r in recipients or [])
    return "supplier_request" if ext else "internal_task"

def table_text(t):
    if not t or not t.get("rows"): return ""
    cols = t["columns"]; w = [max([len(str(c))] + [len(str(r[i])) for r in t["rows"]]) for i, c in enumerate(cols)]
    line = lambda r: "  ".join(str(x).ljust(w[i]) for i, x in enumerate(r))
    return "\n".join([line(cols), line(["-" * x for x in w])] + [line(r) for r in t["rows"]])

def fill(text, **k):
    for a, b in k.items(): text = text.replace("{" + a + "}", str(b))
    return text

def whatsapp_rows(cid):
    p = cdir(cid, "actions", "whatsapp_log.csv")
    if not os.path.exists(p): return []
    with open(p, encoding="utf-8", newline="") as f: return list(csv.DictReader(f))

def history(cid, a, prep, fups, replies, decisions, wa):
    """All communication events of one action, oldest first."""
    fid = a["finding_id"]; ev = []
    if a.get("executed_at") and a.get("channel") != "whatsapp":
        approver = next((x.get("by") for x in reversed(a.get("audit") or []) if "Approved" in str(x.get("note", ""))), "") or a.get("approved_by", "")
        ev.append({"at": ts(a.get("approved_at") or a["executed_at"]), "kind": "approval", "step": 0, "by": approver or "Owner",
                   "text": "First message approved in the Action Hub"})
        ev.append({"at": ts(a["executed_at"]), "kind": "email", "dir": "out", "step": 0, "tone": "First message",
                   "to": a.get("sent_to") or [r.get("address") for r in (prep.get("recipients") or [])],
                   "cc": a.get("cc") or [], "subject": a.get("subject") or prep.get("subject", ""),
                   "body": a.get("body_sent") or prep.get("body", ""), "status": a.get("delivery") or "Sent"})
    if a.get("executed_at") and a.get("channel") == "whatsapp":
        ev.append({"at": ts(a.get("approved_at") or a["executed_at"]), "kind": "approval", "step": 0, "by": a.get("approved_by") or "Owner",
                   "text": "WhatsApp reminder approved in the Action Hub"})
    w = a.get("whatsapp") or {}
    if w.get("status") in ("Sent", "Delivered", "Read") and w.get("at"):
        ev.append({"at": ts(w["at"]), "kind": "whatsapp", "dir": "out", "step": 0, "tone": "Reminder (approved template)",
                   "to": w.get("to") or [], "text": "WhatsApp reminder: " + " | ".join(w.get("params") or []), "status": w.get("delivery") or w["status"]})
    for f in fups:
        st = f.get("step"); esc = st == "escalation"
        if f.get("approved_at") or f.get("approved_by"):
            ev.append({"at": ts(f.get("approved_at") or f.get("at")), "kind": "approval", "step": st, "by": f.get("approved_by", "Owner"),
                       "text": ("Escalation" if esc else f"Reminder {st}") + " approved in the Action Hub"})
        if f.get("channel", "email") in ("email", "email+whatsapp") and f.get("status", "Sent") != "Not sent":
            ev.append({"at": ts(f.get("at")), "kind": "escalation" if esc else "email", "dir": "internal" if esc else "out", "step": st,
                       "tone": f.get("tone", ""), "to": f.get("to") or [], "cc": f.get("cc") or [], "subject": f.get("subject", ""),
                       "body": f.get("body", ""), "status": f.get("delivery") or f.get("status") or "Sent"})
        if f.get("whatsapp_status") or f.get("channel") == "whatsapp":
            ev.append({"at": ts(f.get("whatsapp_at") or f.get("at")), "kind": "whatsapp", "dir": "out", "step": st, "tone": "Reminder (approved template)",
                       "to": f.get("whatsapp_to") or [], "text": f.get("whatsapp_text") or "WhatsApp reminder (approved template)",
                       "status": f.get("whatsapp_status") or "Sent"})
    for r in replies:
        ev.append({"at": ts(r.get("at")), "kind": "reply", "dir": "in", "channel": r.get("channel", "email"), "from": r.get("from", ""),
                   "type": r.get("type", ""), "label": ("Committed to a date" if r.get("type") == "promise" and (a.get("use_case") in AMZ_OPS_UCS or a.get("type") in INTERNAL_TYPES)
                                                 else REPLY_LABEL.get(r.get("type", ""), "Reply")), "text": r.get("text", ""),
                   "promise_date": r.get("promise_date"), "promise_amount": r.get("promise_amount")})
    for r in decisions:
        ev.append({"at": ts(r.get("at")), "kind": "reply", "dir": "in", "channel": "Action Hub", "from": r.get("by", ""), "type": "decision",
                   "label": "Decision recorded", "text": f"{r.get('choice', '')}" + (f" - {r['note']}" if r.get("note") else "")})
    prev, seen = 0.0, set()
    for x in a.get("realised_log") or []:                 # part payments / part results seen in Tally, dated by the sync that saw them
        amt = fnum(x.get("amount")); delta = round(amt - prev, 2); prev = amt
        items = [i.strip() for i in str(x.get("proof") or "").split(";") if i.strip()]
        new = [i for i in items if i not in seen]; seen |= set(items)
        if delta > 0: ev.append({"at": str(x.get("at"))[:10] + "T13:00", "kind": "tally", "amount": delta,
                                 "text": f"Payment received in Tally: ₹{inr(delta)}" + (f" - {'; '.join(new)}" if new else "")})
    if a.get("status") == "Closed" and a.get("type") in ("reminder", "route_dispute") and round(fnum(a.get("realised")) - prev, 2) > 0:
        # a customer who paid in full at once: the payment that closed the action is a payment received after the follow-up too
        delta = round(fnum(a.get("realised")) - prev, 2)
        items = [i.strip() for i in str(a.get("proof") or "").split(";") if i.strip() and i.strip() not in seen and i.strip().startswith("Receipt")]
        ev.append({"at": (ts(a.get("closed_on")) or "")[:10] + "T13:00", "kind": "tally", "amount": delta,
                   "text": f"Payment received in Tally: ₹{inr(delta)}" + (f" - {'; '.join(items)}" if items else "")})
    if a.get("status") == "Closed":
        ev.append({"at": ts(a.get("closed_on")) or "", "kind": "closed", "text": f"Closed: {a.get('closed_reason', '')}" + (f" - ₹{inr(a['realised'])} realised" if fnum(a.get("realised")) else ""),
                   "proof": a.get("proof", "")})
    return sorted([e for e in ev if e.get("at")], key=lambda e: (e["at"], ["approval", "email", "whatsapp", "escalation", "reply", "tally", "closed"].index(e["kind"])))

def run(cid):
    R = rules(cid); FU = R.get("followup") or {}; G = FU.get("groups") or {}
    T = (load_yaml("message_templates.yaml") or {}).get("email") or {}
    skip = FU.get("skip_days") or []; grace = int(fnum(FU.get("promise_grace_days") or 1)); paid_wait = int(fnum(FU.get("paid_reply_wait_days") or 3))
    S = read_json(os.path.join(ROOT, "config", "companies", cid, "settings.json"), {}) or {}
    roles = S.get("roles") or {}
    company = company_alias(cid) or cid
    RD = reporting_date(cid).date()                       # one reporting date for overdue days; TODAY is only for timing
    acts = read_json(cdir(cid, "actions", "actions.json"), {"actions": []}).get("actions", [])
    prep = {k: v.get("action", {}) for k, v in read_json(cdir(cid, "actions", "prepared_actions.json"), {"prepared": {}}).get("prepared", {}).items()}
    exp = read_json(cdir(cid, "actions", "db_export.json"), {}) or {}
    fu_by = {x["finding_id"]: x.get("followups") or [] for x in exp.get("actions", []) if x.get("finding_id")}
    # what the Action Hub recorded since the last full run (a first message sent, follow-ups) counts at once: the follow-up
    # state can then be worked out on the PC within seconds of a send, a reply or a delivery event (no full run needed)
    by_id = {a.get("finding_id"): a for a in acts}
    for x in exp.get("actions", []) or []:
        fid = x.get("finding_id")
        if not fid or (by_id.get(fid) or {}).get("status") == "Closed": continue
        if fid in by_id: by_id[fid] = dict(by_id[fid], **{k: v for k, v in x.items() if v not in (None, "")})
        elif x.get("executed_at"):
            P0 = prep.get(fid) or {}
            by_id[fid] = dict({"finding_id": fid, "type": P0.get("type"), "party": P0.get("party", ""), "amount": P0.get("amount"),
                               "use_case": P0.get("use_case", "")}, **x)
    acts = list(by_id.values())
    for a in acts:                                         # follow-ups already merged into actions.json win (same list)
        if a.get("followups"): fu_by[a["finding_id"]] = a["followups"]
    dec_by = {}
    for r in exp.get("responses", []) or []: dec_by.setdefault(r.get("finding_id"), []).append(r)
    rep_by = {}
    for r in read_json(cdir(cid, "comms", "replies_feed.json"), {"replies": []}).get("replies", []):
        if d(r.get("at")) and d(r["at"]) <= TODAY: rep_by.setdefault(r["finding_id"], []).append(r)
    wa = whatsapp_rows(cid)
    out = {}
    for a in acts:
        fid = a.get("finding_id")
        if not fid or not a.get("executed_at"): continue
        if d(a["executed_at"]) and d(a["executed_at"]) > TODAY: continue
        P = prep.get(fid) or {}
        gk = group_of(a.get("type") or P.get("type"), P.get("recipients") or [], G); g = G.get(gk) or {}
        first_gap = g.get("first_reminder_after_days"); gaps = ([first_gap] + list(g.get("next_gaps_days") or [])) if first_gap not in (None, "") else []
        maxr = len(gaps); tones = list(g.get("tone_by_reminder") or []); ccs = list(g.get("copy_by_reminder") or [])
        fups = sorted([f for f in fu_by.get(fid, []) if d(f.get("at")) and d(f["at"]) <= TODAY], key=lambda f: str(f.get("at")))
        reps = sorted(rep_by.get(fid, []), key=lambda r: str(r.get("at"))); decs = [r for r in dec_by.get(fid, []) if d(r.get("at")) and d(r["at"]) <= TODAY]
        ev = history(cid, a, P, fups, reps, decs, wa)
        sent = [e for e in ev if e["kind"] in ("email", "whatsapp", "escalation") and e.get("dir") in ("out", "internal")]
        reminders = sorted({e["step"] for e in sent if isinstance(e.get("step"), int) and e["step"] > 0})
        n = len(reminders); escalated = any(e["kind"] == "escalation" for e in ev)
        last_out = max((d(e["at"]) for e in sent), default=d(a["executed_at"]))
        last_out_ts = max((e["at"] for e in sent), default=ts(a["executed_at"]))
        real = [r for r in ev if r["kind"] == "reply" and r.get("type") != "out_of_office"]
        after = [r for r in real if r["at"] > last_out_ts]
        tally_after = [e for e in ev if e["kind"] == "tally" and e["at"] > last_out_ts]
        if tally_after and (not after or tally_after[-1]["at"] >= after[-1]["at"]):   # a part payment after the last message / reply
            after = after + [{"at": tally_after[-1]["at"], "type": "part_received", "amount": sum(e["amount"] for e in tally_after)}]
        st = {"group": gk, "group_name": g.get("name", gk), "reminders_sent": n, "max_reminders": maxr, "messages_sent": len(sent),
              "first_sent": ts(a["executed_at"]), "last_contact": last_out_ts, "replied": bool(real),
              "last_reply": real[-1] if real else None, "escalated": escalated, "draft": None, "next_date": "", "next_action": ""}
        def draft(stage, kind, due):
            tpl = (T.get(gk) or T.get("internal_task") or {}).get(stage) or {}
            if not tpl: return None
            rc = P.get("recipients") or [{"name": a.get("party", ""), "address": (a.get("sent_to") or [""])[0], "kind": "party"}]
            to_name = re.sub(r"\s*\(.*\)$", "", rc[0].get("name") or a.get("party", "")) if rc else a.get("party", "")
            prom = next((r for r in reversed(real) if r.get("type") == "promise"), {}) or {}
            tb = json.loads(json.dumps(P.get("table") or {})); cols = tb.get("columns") or []
            if "Due date" in cols and "Days overdue" in cols:      # days overdue at the reporting date - the same days UC1 shows
                i, j = cols.index("Due date"), cols.index("Days overdue")
                for r in tb.get("rows", []):
                    if d(r[i]): r[j] = max(0, (RD - d(r[i])).days)
            table = table_text(tb) if gk in ("customer_payment", "supplier_request") or stage == "escalation" else ""
            days = max([int(fnum(r[j])) for r in tb.get("rows", [])] or [0]) if "Days overdue" in cols else 0
            now_amt = fnum(P.get("amount")) if P.get("amount") else max(0.0, fnum(a.get("amount")) - fnum(a.get("realised_so_far")))
            k = dict(party=a.get("party", ""), name=to_name or a.get("party", ""), company=company, amount=f"₹{inr(now_amt or a.get('amount'))}",
                     invoices=("\n" + table + "\n") if table else "", days=days, first_sent=dmy(a["executed_at"]), last_sent=dmy(last_out),
                     sent_count=len({(e['step']) for e in sent}), subject=re.sub(r"^\[FlowIQ Automation\]\s*", "", a.get("subject") or P.get("subject", "")),
                     action=P.get("type_label") or a.get("type", ""), promise_date=dmy(prom.get("promise_date")),
                     promise_amount=f"₹{inr(prom.get('promise_amount'))}" if prom.get("promise_amount") else "the amount promised",
                     reply_summary=(real[-1]["text"][:160] if real else ""), sender=f"Accounts team, {company}", as_of=dmy(RD))
            cc_role = ""
            if stage.startswith("reminder_"):
                i = int(stage.split("_")[1]) - 1; cc_role = ccs[i] if i < len(ccs) else ""
            elif stage == "promise_missed": cc_role = ccs[min(n, len(ccs) - 1)] if ccs else ""
            if stage == "escalation":
                er = g.get("escalate_to") or "finance_head"; x = roles.get(er) or {}
                to = [{"name": x.get("name") or ROLE_LABEL.get(er, er), "address": x.get("email", ""), "role": er}]
                k["name"] = x.get("name") or ROLE_LABEL.get(er, er)
            else:
                to = [{"name": r.get("name"), "address": r.get("address"), "role": r.get("role", "")} for r in rc]
            cc = []
            if cc_role:
                x = roles.get(cc_role) or {}; cc = [{"name": x.get("name") or ROLE_LABEL.get(cc_role, cc_role), "address": x.get("email", ""), "role": cc_role}]
            step_no = "escalation" if stage == "escalation" else n + 1
            wa_on = isinstance(step_no, int) and step_no in (g.get("whatsapp_on_reminders") or []) and gk == "customer_payment"
            mob = next((r.get("mobile") for r in rc if r.get("mobile")), "")
            return {"stage": stage, "step": step_no, "kind": kind, "tone": tpl.get("tone", ""), "due": due.isoformat(),
                    "drafted_on": max(due, TODAY if due > TODAY else due).isoformat(),
                    "waiting_days": max(0, (TODAY - due).days), "to": to, "cc": cc,
                    "subject": fill(tpl.get("subject", ""), **k), "body": fill(tpl.get("body", ""), **k).strip(),
                    "whatsapp": {"to": [mob], "template": "payment_reminder"} if (wa_on and mob) else None,
                    "channel": "email+whatsapp" if (wa_on and mob) else "email",
                    "missing": [t["name"] for t in to + cc if not t.get("address")]}
        if a.get("status") == "Closed":
            st.update(state="closed", state_label="Closed", next_action=a.get("closed_reason", ""), closed_on=a.get("closed_on", ""))
        elif not gaps:
            st.update(state="no_followup", state_label="Information only - no follow-up", next_action="Nothing further: the note was for information")
        else:
            last_r = after[-1] if after else None
            due = None; stage = None
            last_msg = next((e for e in reversed(ev) if e["kind"] in ("email", "escalation") and e.get("dir") in ("out", "internal")), None)
            bounced = bool(last_msg and re.match(r"(?i)(bounced|blocked|marked as spam|not delivered)", str(last_msg.get("status") or "")))
            if bounced:    # shown on the action; the next reminder goes to the corrected address (Tally, contact sheet or Your team)
                st["bounced"] = str(last_msg.get("status"))
            if last_r and last_r["type"] in ("dispute", "query"):
                st.update(state="replied_review", state_label="Replied - needs your review", next_action="Read the reply and decide the next step")
            elif last_r and last_r["type"] == "decision":
                st.update(state="decided", state_label="Decision recorded - waiting for Tally", next_action="FlowIQ closes it when Tally shows the result")
            elif last_r and last_r["type"] == "promise" and d(last_r.get("promise_date")):
                due = add_days(d(last_r["promise_date"]), grace, skip); stage = "promise_missed" if (T.get(gk) or {}).get("promise_missed") else (f"reminder_{n + 1}" if n < maxr else "escalation")
                if TODAY < due:
                    st.update(state="promised", state_label=(f"Promised payment by {dmy(last_r['promise_date'])}" if gk == "customer_payment" else f"Committed to complete by {dmy(last_r['promise_date'])}"), next_date=due.isoformat(),
                              next_action=f"If not received, a follow-up is drafted on {dmy(due)}"); due = None
            elif last_r and last_r["type"] == "part_received":
                due = add_days(d(last_r["at"]), gaps[min(n, maxr - 1)] if gaps else 7, skip); stage = f"reminder_{n + 1}" if n < maxr else "escalation"
                if TODAY < due:
                    st.update(state="part_received", state_label=f"Part payment ₹{inr(last_r['amount'])} received - balance follow-up due {dmy(due)}",
                              next_date=due.isoformat(), next_action=f"Follow-up for the balance will be drafted on {dmy(due)} if it is still unpaid"); due = None
            elif last_r and last_r["type"] in ("paid", "part_paid"):
                due = add_days(d(last_r["at"]), paid_wait, skip); stage = f"reminder_{n + 1}" if n < maxr else "escalation"
                if TODAY < due:
                    st.update(state="paid_claimed", state_label="Party says paid - checking Tally", next_date=due.isoformat(),
                              next_action=f"Waiting for the receipt to reach Tally; follow-up on {dmy(due)} if not"); due = None
            else:
                base = d(last_r["at"]) if last_r and last_r["type"] == "acknowledged" else last_out
                if n < maxr: due = add_days(base, gaps[n], skip); stage = f"reminder_{n + 1}"
                elif not escalated: due = add_days(base, g.get("escalate_after_days") or 1, skip); stage = "escalation"
                else:
                    st.update(state="escalated", state_label=f"Escalated to {ROLE_LABEL.get(g.get('escalate_to', ''), g.get('escalate_to', ''))} - waiting",
                              next_action=g.get("escalation_action", ""))
                if due and TODAY < due:
                    lab = "Escalation" if stage == "escalation" else f"Reminder {n + 1}"
                    st.update(state="waiting", state_label=("Acknowledged - " if last_r else "Waiting for reply - ") + f"{lab.lower()} due {dmy(due)}",
                              next_date=due.isoformat(), next_action=f"{lab} ({(tones[n] if stage != 'escalation' and n < len(tones) else 'internal escalation')}) will be drafted on {dmy(due)}")
                    due = None
            if due and stage:
                dr = draft(stage, "escalation" if stage == "escalation" else "reminder", due)
                if dr:
                    lab = "Escalation" if stage == "escalation" else ("Promise follow-up" if stage == "promise_missed" else f"Reminder {n + 1}")
                    st.update(state="draft_ready", state_label=f"{lab} ready for your approval", draft=dr, next_date=due.isoformat(),
                              next_action=f"Approve the {lab.lower()} ({dr['tone']}) in the Action Hub" + (" - email and WhatsApp" if dr.get("whatsapp") else ""))
        if st.get("bounced") and st.get("state") not in ("closed",):
            st["state_label"] = f"Last email not delivered ({st['bounced']}) - correct the address. " + st.get("state_label", "")
        st["events"] = ev; st["party"] = a.get("party", ""); st["use_case"] = a.get("use_case") or P.get("use_case", ""); st["type"] = a.get("type") or P.get("type", "")
        st["type_label"] = P.get("type_label", ""); st["amount"] = fnum(a.get("amount") or P.get("amount"))
        st["amount_now"] = fnum(P.get("amount")) if (P.get("amount") and a.get("status") != "Closed") else (0.0 if a.get("status") == "Closed" else st["amount"])
        out[fid] = st
    # actions prepared but not yet approved (nothing sent): listed so the history is complete
    for fid, P in prep.items():
        if fid in out: continue
        out[fid] = {"group": group_of(P.get("type"), P.get("recipients"), G), "state": "awaiting_first_approval", "state_label": "First message waiting for your approval",
                    "reminders_sent": 0, "messages_sent": 0, "replied": False, "events": [], "party": P.get("party", ""), "use_case": P.get("use_case", ""),
                    "type": P.get("type", ""), "type_label": P.get("type_label", ""), "amount": fnum(P.get("amount")), "next_action": "Approve the first message in the Action Hub"}
    summary = {}
    for v in out.values(): summary[v["state"]] = summary.get(v["state"], 0) + 1
    res = {"as_of": TODAY.isoformat(), "generated_at": now(), "summary": summary, "actions": out}
    write_json(cdir(cid, "comms", "comm_log.json"), res)
    return res

if __name__ == "__main__":
    for c in ([sys.argv[1]] if len(sys.argv) > 1 else company_ids()):
        r = run(c); print(c, r["summary"])
