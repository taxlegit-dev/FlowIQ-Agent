"""
UC9 - Amazon marketplace reconciliation: Tally (the books) vs Amazon Seller Central, for companies that sell on Amazon.in.

Switched on per company only (config/companies/<company>/rules.yaml > use_cases > UC9 > enabled: true); off for everyone else.
Data: the company's stored Tally data (sales, credit notes, settlement / fee journals, receipts, stock journals, bill-wise
receivable) and the Seller Central downloads + supporting records in  companies/<company>/evidence/amazon/  (or the folder set
in the rules: thresholds > source_folder). The matching is done by scripts/amazon_recon.py (rules R01-R14 of the company's
Tally x Amazon mapping); the Excel working paper is written to companies/<company>/reports/amazon_recon/.
A missing Amazon file makes its checks "Missing" - nothing is assumed. Timing items (orders in an open settlement, returns
in transit, payouts in transit, reimbursements awaited) are listed in the working paper, not raised as findings.

Each exception becomes one finding; the action is one of:
  amazon_claim   - a case to raise with Amazon Seller Support (fee overcharge, unpaid order, lost / damaged stock, TDS / TCS credit ...)
  amazon_books   - a correction to pass in Tally (missing / duplicate / wrong voucher, unbooked settlement line ...)
  amazon_gst     - a GST correction (tax type, buyer GSTIN, ITC on Amazon invoices)
"""
import json, os
import pandas as pd

ID = "UC9"
WHY = "Tally vs Amazon difference"
TYPE = {"amazon_claim": "amazon_claim", "books_correction": "amazon_books", "gst_correction": "amazon_gst", "investigate": "amazon_books"}
SEV = {"amazon_claim": "high", "books_correction": "medium", "gst_correction": "medium", "investigate": "medium"}
RISK = {"amazon_claim": "leakage", "books_correction": "leakage", "gst_correction": "leakage", "investigate": "leakage"}


def source_folder(cid, T):
    from common import cdir, ROOT
    p = (T or {}).get("source_folder") or ""
    if p and not os.path.isabs(p): p = os.path.join(ROOT, p.replace("<company>", cid))
    return p or cdir(cid, "evidence", "amazon")


def detect(D, F, ctx):
    import amazon_recon as AR
    cid = ctx.cid; T = ctx.thresholds(ID)
    folder = source_folder(cid, T)
    if not os.path.isdir(folder) or not any(os.scandir(folder)):
        F.status[f"{ID}_missing"] = {"count": 1, "what": "Amazon Seller Central files", "detail": f"Missing: Amazon Seller Central downloads in {os.path.relpath(folder)}"}
        return "Missing: Amazon Seller Central files - nothing reconciled"
    A = AR.load_amazon(folder)
    D = dict(D); D["_cid"] = cid
    cfg = {k: v for k, v in T.items() if k in AR.DEF}
    import amazon_ops as AO
    names = AO.tally_names(D, T, cid); cfg.update({k: v for k, v in names.items() if v})
    gap = [lab for k, lab in (("fba_godown", "the Amazon / FBA godown"), ("bank_ledger", "the bank ledger receiving Amazon payouts"),
                              ("home_state", "the company's GST state")) if not names.get(k)]
    if gap: F.status[f"{ID}_names"] = {"count": len(gap), "what": "Tally names", "detail": "Missing: " + "; ".join(gap) +
                                       " - not found in Tally; set it in the rules (UC9 thresholds). The checks that need it are skipped."}
    R = AR.Recon(D, A, cfg, D["asof"].date()).run()
    floor = float(T.get("min_finding_rs", 1) or 0)
    for e in R.ex:
        at = abs(float(e["amount"] or 0))
        if at < floor and not e.get("units"): at = max(at, floor)          # quantity-only exceptions (stock) are kept
        kind = TYPE.get(e["action_type"], "amazon_books")
        title = f"{e['check']}: {e['key']}"
        extra = json.dumps({k: (v if not isinstance(v, (set,)) else list(v)) for k, v in e.items() if k not in ("tally", "amazon", "cause", "action")}, default=str)
        F.add(ID, title, at, at if kind == "amazon_claim" else 0.0, f"UC9.{e['rule']}", e["cause"],
              f"Tally: {e['tally']} | Amazon: {e['amazon']}", "Real-Tally + Amazon", e["action"], f"UC9|{e['rule']}|{e['check']}|{e['key']}",
              severity=e.get("severity") or SEV.get(e["action_type"], "medium"), risk=RISK.get(e["action_type"], "leakage"),
              party=f"Amazon · {e['key']}", item=e.get("sku", ""), vouchers=e.get("vouchers", ""), extra=f"kind={kind}; rule={e['rule']}; data={extra}", floor=0)
    # the working paper + run summary (shown on the dashboard under the use case)
    try:
        from common import cdir
        out = cdir(cid, "reports", "amazon_recon"); os.makedirs(out, exist_ok=True)
        import amazon_recon_report
        amazon_recon_report.write(R, os.path.join(out, "Amazon_Tally_Reconciliation.xlsx"), cid)
    except Exception as ex_:
        F.status[f"{ID}_report_error"] = str(ex_)[:300]
    s = R.summary
    F.status[f"{ID}_kpi"] = {"orders": s.get("amazon_orders_shipped", 0), "settlements": s.get("settlements", 0), "exceptions": len(R.ex),
                             "timing_items": len(R.timing), "claims_rs": round(sum(e["amount"] for e in R.ex if e["action_type"] == "amazon_claim"), 2),
                             "fee_lines_checked": s.get("fee_lines_checked", 0)}
    miss = list(A.get("_missing") or []) + list(s.get("missing") or [])
    if miss: F.status[f"{ID}_missing"] = {"count": len(miss), "what": "Amazon files", "detail": "Missing: " + "; ".join(miss)}
    if s.get("errors"): F.status[f"{ID}_review"] = "Some checks could not run: " + " | ".join(x[:200] for x in s["errors"])
    return ""


def _data(f):
    import re
    m = re.search(r"data=(\{.*\})\s*$", str(f.extra or ""))
    try: return json.loads(m.group(1)) if m else {}
    except Exception: return {}


def prepare(f, x):
    d = _data(f); kind = (x["sub"](f, "kind") or "amazon_books"); co = x["co"]; S = x["S"]; role = x["role"]
    ev = str(f.evidence_summary or "")
    tally, amazon = (ev.split(" | Amazon: ") + [""])[:2]
    tally = tally.replace("Tally: ", "")
    t = {"columns": ["Rule", "Key", "In Tally", "In Amazon", "Amount ₹"],
         "rows": [[d.get("rule", ""), d.get("key", ""), tally, amazon, x["inr"](float(f.amount_at_stake or 0))]]}
    checks = [{"check": "Tally (books)", "result": tally, "source": "Real-Tally"},
              {"check": "Amazon Seller Central", "result": amazon, "source": "Amazon"}]
    if kind == "amazon_claim":
        A = {"type": "amazon_claim", "recipients": [role(S, "accountant")], "cc": [role(S, "finance_head")], "table": t,
             "subject": f"Amazon claim to raise - {d.get('check', f.title)} ({d.get('key', '')})",
             "body": f"Hi,\n\nPlease raise a case with Amazon Seller Support (Seller Central > Help > Get support) for the item below:\n{{TABLE}}\n\n"
                     f"Why: {f.root_cause_hypothesis}\nWhat to ask for: {f.recommended_action}\n\nRecord the case ID and outcome: {{RESPOND}}\n\nFinance, {co}",
             "responses": ["Case raised with Amazon", "Amazon accepted / reimbursed", "Not valid - no claim"], "after": "Claim task sent to the accountant",
             "followup_days": 7, "automation": "Closes by itself when the next reconciliation no longer shows the difference",
             "closure": "The next Tally x Amazon reconciliation no longer shows it (reimbursement / credit received), or the decision is recorded"}
    else:
        A = {"type": "amazon_gst" if kind == "amazon_gst" else "amazon_books", "recipients": [role(S, "accountant")], "cc": [role(S, "finance_head")], "table": t,
             "subject": f"Tally correction - {d.get('check', f.title)} ({d.get('key', '')})",
             "body": f"Hi,\n\nThe Tally entry below does not agree with Amazon:\n{{TABLE}}\n\nWhy: {f.root_cause_hypothesis}\nPlease: {f.recommended_action}\n\n"
                     f"Record when done: {{RESPOND}}\n\nFinance, {co}",
             "responses": ["Corrected in Tally", "No change needed"], "after": "Correction task sent to the accountant", "followup_days": 5,
             "automation": "Closes by itself when the next reconciliation no longer shows the difference",
             "closure": "The corrected entry is in Tally and the next reconciliation agrees, or the decision is recorded"}
    return A, checks, f"{d.get('check', '')} - {d.get('key', '')}: {f.root_cause_hypothesis}"
