"""rules_sheet.py - the rules and thresholds as an Excel sheet a person can fill in (RULES_INPUT.xlsx), and back.

  python scripts/rules_sheet.py export [--company <id>] [--out RULES_INPUT.xlsx]
      Writes every rule the use cases use (global settings, severity bands, each use case's thresholds, owner and SLA) with the
      value in force now for that company. Only the yellow "Your value" column is meant to be filled.
  python scripts/rules_sheet.py check  <filled.xlsx> --company <id>
      Reads the filled sheet, validates every "Your value", prints old -> new. Writes nothing.
  python scripts/rules_sheet.py apply  <filled.xlsx> --company <id>
      Same check, then saves the changes as that company's OWN rules (config/companies/<id>/rules.yaml, merged over the
      global rules). The previous file is kept as rules.yaml.bak_<timestamp>. Other companies are never affected.
"""
import copy, datetime as dt, json, os, re, shutil, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import ROOT, rules, load_yaml, company_cfg_path, deep_merge
import yaml

UCS = ["UC1", "UC2", "UC3", "UC4", "UC5"]
MEANING = {
    "send_mode": ("How follow-ups go out: approval = each one waits for one-click approval in the Action Hub", 'approval'),
    "skip_days": ("Days on which no follow-up falls due (it moves to the next working day)", 'day names'),
    "promise_grace_days": ("Days after a promised payment date before FlowIQ follows up", 'days'),
    "paid_reply_wait_days": ('Days to wait for a payment the party says is made to reach Tally', 'days'),
    "applies_to": ("Kinds of action that follow these rules", 'action kinds'),
    "first_reminder_after_days": ('Days after the first message with no reply and no Tally result before the first reminder (blank = no follow-up)', 'days'),
    "next_gaps_days": ('Days before each later reminder, in order; smaller numbers make follow-ups more frequent', 'days, comma separated'),
    "tone_by_reminder": ('Tone of each reminder in order (wording in message_templates.yaml)', 'names'),
    "copy_by_reminder": ('Who is copied on each reminder, by role (blank = nobody)', 'roles'),
    "whatsapp_on_reminders": ('Which reminders (1, 2, 3...) also go on WhatsApp', 'reminder numbers'),
    "escalate_after_days": ('Days after the last reminder before the matter is escalated', 'days'),
    "escalate_to": ('Who receives the escalation, by role', 'role'),
    "escalation_action": ('What the escalation recommends', 'text'),
    "price_increase_pct": ("Rate increase over the item's earlier average that is reported", '%'),
    "supplier_spread_pct": ("Difference between two suppliers' rates for the same item that is reported", '%'),
    "compare_window_days": ("Days over which suppliers' rates are compared", 'days'),
    "include_reorder_level": ('Add the reorder level to the requirement', 'true / false'),
    "excess_cover_days": ('Stock cover (days of use) above which a purchase is excess', 'days'),
    "emergency_premium_pct": ('Premium over the usual rate for an unplanned purchase to be reported', '%'),
    "on_time_grace_days": ('Days after the PO due date still counted as on time', 'days'),
    "min_score": ('Supplier score below which a review is raised', 'score / 100'),
    "months": ('Months of history used', 'months'),
    "w_delivery": ('Weight of delivery in the supplier score', 'points'),
    "w_quality": ('Weight of quality in the supplier score', 'points'),
    "w_price": ('Weight of price in the supplier score', 'points'),
    "dn_window_days": ('Days after the receipt note within which the debit note is expected', 'days'),
    "turnaround_days": ('Days the job worker may keep material', 'days'),
    "billing_tolerance_pct": ('Billed quantity above the returned quantity that is reported', '%'),
    "job_work_godown_regex": ('Name pattern of job-worker godowns', 'text pattern'),
    "job_work_ledger_regex": ('Name pattern of job-work charge ledgers', 'text pattern'),
    "freight_ledger_regex": ('Name pattern of freight ledgers', 'text pattern'),
    "tolerance_rs": ('Difference ignored as rounding', '₹'),
    "deposit_due_day": ('Day of the next month by which TDS is due', 'day'),
    "buyer_turnover_above_10cr": ("Company's previous-year turnover above ₹10 crore (TDS on purchase of goods applies)", 'true / false'),
    "lower_deduction_parties": ('Payees with a lower / nil deduction certificate (separate with |)', 'names'),
    "min_short_rs": ('Smallest TDS shortfall that is shown', '₹'),
    "run_window_days": ('Days ahead covered by the payment run', 'days'),
    "include_overdue": ('Include overdue bills in the payment run', 'true / false'),
    "po_practice_pct": ('Share of bills with a PO above which POs count as normal practice', '%'),
    "no_po_min_rs": ('Smallest bill without a PO that is reported', '₹'),
    "capex_min_rs": ('Smallest expense entry screened for a capital item', '₹'),
    "revenue_in_fa_min_rs": ('Smallest fixed-asset entry screened for a revenue item', '₹'),
    "date_window_days": ('Days of difference allowed when matching bank and books', 'days'),
    "stale_cheque_days": ('Days after which an unpresented cheque is stale', 'days'),
    "usage_tolerance_pct": ('Material use above the BOM that is reported', '%'),
    "scrap_tolerance_pct": ('Scrap above the norm that is reported', '%'),
    "wip_godown_regex": ('Name pattern of WIP godowns', 'text pattern'),
    "non_moving_days": ('Days without outward movement for an item to be non-moving', 'days'),
    "slow_cover_months": ('Months of use above which stock is slow-moving', 'months'),
    "under_absorption_pct": ('Under-absorption of overheads that is reported', '%'),
    "recent_months": ('Recent months checked', 'months'),
    "overhead_ledger_regex": ('Name pattern of factory overhead ledgers', 'text pattern'),
    "recurring_min_months": ('Months out of the last six an expense must appear in to count as recurring', 'months'),
    "prepaid_min_rs": ('Smallest annual payment screened for a prepaid part', '₹'),
    "suspense_age_days": ('Days after which a suspense item is reported', 'days'),
    "suspense_ledger_regex": ('Name pattern of suspense / clearing ledgers', 'text pattern'),
    "reversal_days": ('Days within which a reversing journal is a risk flag', 'days'),
    "pf_due_day": ('Day of the next month by which PF is due', 'day'),
    "esi_due_day": ('Day of the next month by which ESI is due', 'day'),
    "budget_tolerance_pct": ('Overrun over budget that is reported', '%'),
    "weeks": ('Weeks in the cash forecast', 'weeks'),
    "min_cash_rs": ('Minimum cash balance; a week below it is flagged (blank = 0)', '₹ or blank'),
    "po_overdue_days": ('Days after the PO due date before an open PO is reported', 'days'),
    "grn_unbilled_days": ('Days after the receipt note before a missing bill is reported', 'days'),
    "global.materiality_floor": ("Findings below this amount are not shown (counted only)", "₹"),
    "global.fallback_credit_days_customers": ("Optional: credit days for customer bills when Tally has no credit period on the bill or on the customer's ledger. Blank = those bills show as Missing", "days or blank"),
    "global.fallback_credit_days_suppliers": ("Optional: credit days for supplier bills when Tally has no credit period on the bill or on the supplier's ledger. Blank = those bills show as Missing", "days or blank"),
    "cfo_mis.target_dso": ("Optional: your DSO target for the MIS. Blank = DSO is shown without a target", "days or blank"),
    "severity_model.bands.critical": ("Amount at stake from which a finding is Critical", "₹"),
    "severity_model.bands.high": ("Amount at stake from which a finding is High", "₹"),
    "severity_model.bands.medium": ("Amount at stake from which a finding is Medium", "₹"),
    "ageing_buckets": ("Ageing bucket limits (days overdue)", "days list"),
    "recovery_pct_by_bucket": ("Optional, MIS only: your own expected recovery % for 0-30, 31-60, 61-90, 91-180, 180+ days overdue. Blank = the plan shows the full overdue", "% list"),
    "warn_pct": ("Credit-limit use that triggers a warning", "%"), "high_pct": ("Credit-limit use that is a breach", "%"),
    "critical_pct": ("Credit-limit use at which new orders should be held", "%"),
    "flag_no_limit_above": ("Flag customers with no credit limit whose balance is above", "₹"),
    "medium_overdue_days": ("Overdue days from which new dispatch is flagged", "days"),
    "high_overdue_days": ("Overdue days from which a dispatch hold is recommended", "days"),
    "invoice_amount_window_days": ("Same party + amount within this many days = possible duplicate bill", "days"),
    "payment_window_days": ("Day window for the weaker check: same payee + same amount, no bill reference", "days"),
    "payment_same_amount_check": ("Weaker check on or off: same payee + same amount with no bill reference ('Possible duplicate, please verify')", "yes / no"),
    "payment_same_bill_window_days": ("Same bill reference paid twice within this many days = duplicate payment (always checked)", "days"),
    "penalty_ledgers": ("Ledgers counted as penalties, late fees or interest on late payment (chosen by Claude from your Tally ledger names)", "ledger names, separated by |"),
    "ref_similarity_pct": ("Bill reference similarity that counts as the same reference", "%"),
    "amount_tolerance_pct": ("Amount difference still treated as the same (0 = exact)", "%"),
    "exact_ref_window_days": ("Same reference within this many days = duplicate", "days"),
    "early_days": ("Paid more than this many days before the due date = flagged as paid early", "days"),
    "use_cases.UC6.thresholds.tolerance_rs": ("GST difference between books and 2B still treated as matched", "₹"),
    "use_cases.UC6.thresholds.date_window_days": ("Invoice date difference between books and 2B still treated as the same invoice", "days"),
    "use_cases.UC6.thresholds.priority_high_rs": ("GST at risk per supplier and month from which the item is High priority", "₹"),
    "use_cases.UC6.thresholds.priority_medium_rs": ("GST at risk from which the item is Medium priority and shown (smaller items are counted, not shown)", "₹"),
    "use_cases.UC6.thresholds.blocked_credit_marker": ("How your books mark blocked credit u/s 17(5): voucher_type=<name> and/or ledger=<name> (separate with ;), or none", "text"),
    "use_cases.UC7.thresholds.rate_tolerance_pct": ("Billed rate above the PO rate by more than this = flagged", "%"),
    "use_cases.UC7.thresholds.qty_tolerance": ("Billed quantity above the quantity received by more than this = flagged", "units"),
    "use_cases.UC7.thresholds.grn_window_days": ("Receipt notes within this many days of the bill count for the bill (when the bill has no Tracking No.)", "days"),
    "use_cases.UC8.thresholds.rate_tolerance_pct": ("Invoice rate different from the sales order / price list by more than this = flagged", "%"),
    "use_cases.UC8.thresholds.require_customer_po": ("Your customers need their PO number on every invoice", "yes / no"),
    "approval_limit_rs": ("Approval limit per bill; bills split to stay under it are flagged", "₹"),
    "split_window_days": ("Days within which bills to one supplier are added up", "days"),
    "duplicate_amount_tolerance_pct": ("Amount difference still treated as the same bill", "%"),
    "duplicate_window_days": ("Days within which a repeat counts as a duplicate", "days"),
    "round_amount_rs": ("Payments in exact multiples of this are flagged as round amounts", "₹"),
    "cash_payee_day_limit_rs": ("Cash paid to one payee in a day above this is flagged (s.40A(3))", "₹"),
    "cash_receipt_limit_rs": ("Cash received at or above this is flagged (s.269ST)", "₹"),
    "payee_median_multiple": ("A payment above this many times the payee's usual amount is flagged", "times"),
    "dispute_stale_days": ("Dispute with no update for this many days is escalated", "days"),
    "dispute_escalate_days": ("Dispute older than this is escalated", "days"),
    "followup_gap_days": ("Overdue case with no follow-up for this many days is flagged", "days"),
    "investigate_top_n": ("Number of largest overdue invoices investigated", "count"),
    "advance_adjust_days": ("Advance not adjusted against a bill within this many days is flagged", "days"),
    "unsupported_payment_rs": ("Payment to an expense ledger above this needs a document", "₹"),
    "overdue_dispatch_days": ("New invoice to a customer overdue by more than this is flagged", "days"),
    "credit_note_share_pct": ("Credit notes above this share of a customer's sales are flagged", "%"),
    "credit_note_large_rs": ("A single credit note above this is flagged", "₹"),
    "period_end_days": ("Credit notes in the last this-many days of a period are flagged", "days"),
    "return_spike_multiple": ("Returns above this many times the usual level are flagged", "times"),
    "top1_share_pct": ("Largest customer above this share is flagged", "%"),
    "top5_share_pct": ("Top five customers above this share are flagged", "%"),
    "no_receipt_days": ("No receipt from a customer for this many days counts towards the warning", "days"),
    "warning_score": ("Score at or above which a customer is on the bad-debt watch-list", "points"),
    "owner_role": ("Who owns this use case's actions (role)", "role"), "sla_days": ("Days to act on a finding", "days"),
    "min_overdue_days": ("Bills overdue by fewer days than this are not shown (grace period)", "days"),
    "exclude_parties_regex": ("Parties to leave out of this check (e.g. marketplaces, government, group companies)", "names separated by |"),
    "min_overdue_amount": ("Overdue below this amount on the dispatch date does not trigger a dispatch hold", "₹"),
    "lookback_days": ("Dispatches in the last this-many days = hold now; older ones = credit-control lapse", "days"),
    "cash_limit_per_day": ("Cash paid to one person in a day above this is flagged (s.40A(3))", "₹"),
    "late_days": ("Paid more than this many days after the due date = flagged as paid late", "days"),
    "early_exclude_parties_regex": ("Payees paid on demand (utilities, government) - not flagged as paid early", "names separated by |"),
    "msme_suppliers": ("Suppliers registered as micro / small enterprises (Udyam), if Tally does not hold it", "ledger names separated by |"),
    "use_cases.UC7.thresholds.grn_coverage_pct": ("A missing receipt note is flagged only for suppliers whose bills normally have one (share of bill lines with a receipt note)", "%"),
    "use_cases.UC6.thresholds.itc_unpaid_days": ("GST credit on a supplier bill unpaid for more than this many days must be reversed (s.16(2), Rule 37)", "days"),
}

# Why each rule exists, where it is used, and how each use case applies it (shown on the Rules sheet).
INFO = {
    "global.materiality_floor": ("Keeps the list to items worth a person's time.", "Every use case, when a finding is created; dashboard and MIS.",
                                 "Every use case: a finding whose amount at stake is below this value is counted but not shown."),
    "global.fallback_credit_days_customers": ("Due date = bill date + the bill's credit period in Tally, else the customer ledger's Default Credit Period in Tally. Only when both are blank is a bill without a due date.",
                                              "Customer bill due dates (sync), UC1 ageing, UC3 overdue check, MIS overdue 60+.",
                                              "Blank (default): those bills show 'Missing: credit terms not in Tally' and are skipped. Filled: due date = bill date + this many days, labelled 'from your rules sheet'."),
    "global.fallback_credit_days_suppliers": ("Due date = bill date + the bill's credit period in Tally, else the supplier ledger's Default Credit Period in Tally. Only when both are blank is early payment unmeasurable.",
                                              "UC5 paid-early check; MIS paid-early figures.",
                                              "Blank (default): those bills show 'Missing: credit terms not in Tally' and are skipped. Filled: due date = bill date + this many days, labelled 'from your rules sheet'."),
    "cfo_mis.target_dso": ("Compares DSO with your own target.", "MIS: DSO tile, Receivables page, Basis page.",
                           "Blank (default): DSO is shown as a fact with no target and no 'cash released' figure. Filled: DSO above it shows amber/red."),
    "severity_model.bands.critical": ("Ranks findings by the money involved.", "Severity of every finding; dashboard order; MIS scorecard.",
                                      "UC1-UC4: amount at stake at or above this value = Critical. UC5: uses the amount paid early (not a loss or saving)."),
    "severity_model.bands.high": ("Ranks findings by the money involved.", "Severity of every finding; dashboard order; MIS scorecard.", "At or above this value (and below Critical) = High."),
    "severity_model.bands.medium": ("Ranks findings by the money involved.", "Severity of every finding; dashboard order; MIS scorecard.", "At or above this value (and below High) = Medium; below = Low."),
    "ageing_buckets": ("Older debts are harder to collect.", "UC1 ageing and expected collection; dashboard ageing; MIS ageing chart.", "UC1: each overdue customer bill is placed in a band by days overdue."),
    "recovery_pct_by_bucket": ("Your estimate of how much of each band can still be collected.", "UC1 expected collection; MIS collections plan.",
                               "UC1: overdue amount in each band × this %. One value per band (0-30, 31-60, 61-90, 91-180, 180+)."),
    "warn_pct": ("Early warning before a customer reaches the limit.", "UC2 credit-limit check.", "UC2: outstanding ÷ Tally credit limit at or above this % = warning."),
    "high_pct": ("Marks a customer over the limit.", "UC2 credit-limit check.", "UC2: at or above this % of the Tally credit limit = breach."),
    "critical_pct": ("Point where new orders should wait.", "UC2 credit-limit check; MIS hold-orders level.", "UC2: at or above this % = hold new orders until someone decides."),
    "flag_no_limit_above": ("A large balance with no credit limit is uncontrolled.", "UC2 'no credit limit set' check.",
                            "UC2: a customer with no credit limit in Tally and a balance above this amount is flagged."),
    "medium_overdue_days": ("Selling more to a customer who is already late adds risk.", "UC3 new-dispatch check.", "UC3: a new invoice while bills are overdue by this many days = flagged."),
    "high_overdue_days": ("At this point dispatch should stop.", "UC3 new-dispatch check.", "UC3: overdue by this many days = dispatch hold recommended."),
    "invoice_amount_window_days": ("The same bill is often entered twice within a few days.", "UC4 duplicate-bill check.", "UC4: same party and amount within this many days = possible duplicate bill."),
    "payment_window_days": ("A payment repeated within a few days, with no bill reference to tell them apart, may be a duplicate.", "UC4 weaker same-amount check.",
                            "UC4: same payee and exactly the same amount (any amount) within this many days, when at least one payment has no bill reference = 'Possible duplicate, please verify' (at most medium)."),
    "payment_same_amount_check": ("Trading businesses often pay the same amount repeatedly; this lets you switch the weaker check off.", "UC4 weaker same-amount check.",
                                  "UC4: yes = the weaker check runs; no = only the same-bill and same-UTR checks run. Payments for different bills are never flagged."),
    "payment_same_bill_window_days": ("A bill paid twice is the clearest sign of a duplicate payment.", "UC4 same-bill check (always on).",
                                      "UC4: two payments of exactly the same amount (any amount) against the same bill reference within this many days = 'Duplicate payment'."),
    "penalty_ledgers": ("Ledger names differ in every company, so Claude reads your Tally ledger names and picks the penalty / late-fee / interest-on-late-payment ones.",
                        "UC5 penalties check.", "UC5: debits to these ledgers in the last 12 months are flagged to the finance head. Blank = not reviewed yet (Missing). Add or remove names separated by |."),
    "ref_similarity_pct": ("Bill numbers are often typed slightly differently.", "UC4 duplicate-bill check.", "UC4: bill references at least this similar count as the same reference."),
    "amount_tolerance_pct": ("Duplicates are normally the exact amount.", "UC4 duplicate checks.", "UC4: amounts within this % count as the same (0 = exact rupee match)."),
    "exact_ref_window_days": ("The same bill number booked twice is a duplicate even weeks apart.", "UC4 duplicate-bill check.", "UC4: same bill reference within this many days = duplicate."),
    "early_days": ("Paying well before the due date may be a point to review with the supplier.", "UC5 paid-early check; MIS Payables page.",
                   "UC5: a payment made more than this many days before the due date (from Tally terms) is flagged as 'Paid X days before the due date'. No discount or rupee benefit is calculated."),
    "use_cases.UC6.thresholds.tolerance_rs": ("Rounding differences should not become follow-ups.", "UC6 GSTR-2B match.", "UC6: books vs 2B tax within this amount = matched."),
    "use_cases.UC6.thresholds.date_window_days": ("Suppliers often date the invoice a few days off.", "UC6 GSTR-2B match.", "UC6: same supplier + invoice number with dates within this window = same invoice."),
    "use_cases.UC6.thresholds.priority_high_rs": ("Puts the largest GST gaps first.", "UC6 findings and the Vendor Summary of the GST working paper.", "UC6: GST at risk at or above this = High."),
    "use_cases.UC6.thresholds.priority_medium_rs": ("Keeps very small GST differences out of the action list.", "UC6 findings and the GST working paper.", "UC6: at or above this = Medium and shown; below = Low, counted in the working paper only."),
    "use_cases.UC6.thresholds.blocked_credit_marker": ("Blocked credit u/s 17(5) must not be counted as recoverable input credit, and every company marks it differently.", "UC6 blocked-credit check.", "UC6: bills marked this way are kept out of the 2B match; GST booked as input credit on them becomes a finding. Blank = Missing (not separated yet)."),
    "use_cases.UC7.thresholds.rate_tolerance_pct": ("Small rounding in rates is normal.", "UC7 rate check.", "UC7: billed rate > PO rate × (1 + this %) = flagged."),
    "use_cases.UC7.thresholds.qty_tolerance": ("Allows for weighing / counting differences.", "UC7 quantity check.", "UC7: billed qty > received qty + this = flagged."),
    "use_cases.UC7.thresholds.grn_window_days": ("Goods normally arrive close to the bill date.", "UC7 quantity / no-GRN checks.", "UC7: used only when the bill line has no Tracking No. linking it to a receipt note."),
    "use_cases.UC8.thresholds.rate_tolerance_pct": ("Small rounding in rates is normal.", "UC8 rate checks.", "UC8: invoice rate differs from the order / price list by more than this % = flagged."),
    "use_cases.UC8.thresholds.require_customer_po": ("Many large customers reject invoices without their PO number.", "UC8 PO-reference check.", "UC8: yes = invoices with no reference (PO) number are flagged; no (default) = not checked."),
    "owner_role": ("Each action needs a named owner.", "Recipients of this use case's actions.", "The role whose email receives the action (set the person in Settings → Contacts)."),
    "sla_days": ("Actions need a follow-up date.", "Follow-up date and overdue-action status.", "Days from the finding to the follow-up."),
}
OPTIONAL_DAYS = {"global.fallback_credit_days_customers", "global.fallback_credit_days_suppliers", "cfo_mis.target_dso"}

def pc_path(p):
    """The path as the owner sees it on the PC (the device shell mounts Documents at $HOME/mnt/Documents)."""
    p = os.path.abspath(p); i = p.find("/mnt/Documents/")
    return ("Documents\\" + p[i + len("/mnt/Documents/"):].replace("/", "\\")) if i >= 0 else p

def _rows(cid):
    R = rules(cid); G = rules(None); out = []
    def add(area, name, path, cur, dflt, status=""):
        key = path.split(".")[-1] if path.startswith(("use_cases", "planned_use_cases", "followup")) else path
        m, unit = MEANING.get(path, MEANING.get(key, ("", "")))
        why, where, how = INFO.get(path, INFO.get(key, ("", "", "")))
        out.append({"area": area, "name": name, "path": path, "meaning": m, "unit": unit, "current": cur, "default": dflt,
                    "why": why, "where": where, "how": how, "status": status})
    for k in ("materiality_floor", "fallback_credit_days_customers", "fallback_credit_days_suppliers"):
        cur = R["global"].get(k)
        add("Global", "All use cases", f"global.{k}", cur, G["global"].get(k),
            ("Blank = Missing (never assumed)" if cur in (None, "") else "Your value") if "fallback" in k else "")
    td = (R.get("cfo_mis") or {}).get("target_dso")
    add("MIS", "CFO MIS", "cfo_mis.target_dso", td, (G.get("cfo_mis") or {}).get("target_dso"), "Blank = no target shown" if td in (None, "") else "Your value")
    for k in ("critical", "high", "medium"):
        add("Severity", "All use cases", f"severity_model.bands.{k}", R["severity_model"]["bands"].get(k), G["severity_model"]["bands"].get(k))
    for uc in R["use_cases"]:
        u, g = R["use_cases"][uc], G["use_cases"].get(uc, {}); th = u.get("thresholds") or {}
        for k, v in th.items():
            if k.endswith("_is_default"): continue          # internal flag, set when the owner confirms a value
            st = ""
            if th.get(f"{k}_is_default"): st = "ASSUMPTION (global default) - type a value to confirm or change it"
            if k == "blocked_credit_marker":
                st = "Missing: not told yet - type voucher_type=<name>, ledger=<name> or none" if v in (None, "") else "Your value"
            if k == "penalty_ledgers":
                st = ("Missing: not reviewed yet" if v is None or (isinstance(v, str) and not v.strip()) else
                      "Reviewed by Claude: none of your ledgers are penalties" if v == [] else "Chosen by Claude from your Tally ledgers - check the list")
            add(uc, u.get("name", uc), f"use_cases.{uc}.thresholds.{k}", v, (g.get("thresholds") or {}).get(k), st)
        for k in ("owner_role", "sla_days"): add(uc, u.get("name", uc), f"use_cases.{uc}.{k}", u.get(k), g.get(k))
    # Follow-up rules (rules.yaml > followup): reminder gaps, tone, copies, WhatsApp, escalation - per message group
    fu, gfu = R.get("followup") or {}, G.get("followup") or {}
    for k in ("send_mode", "skip_days", "promise_grace_days", "paid_reply_wait_days"):
        if k in fu: add("Follow-up", "All follow-ups", f"followup.{k}", fu.get(k), gfu.get(k))
    for gk, g in (fu.get("groups") or {}).items():
        gg = (gfu.get("groups") or {}).get(gk) or {}
        for k in ("applies_to", "first_reminder_after_days", "next_gaps_days", "tone_by_reminder", "copy_by_reminder",
                  "whatsapp_on_reminders", "escalate_after_days", "escalate_to", "escalation_action"):
            if k in g: add("Follow-up", g.get("name", gk), f"followup.groups.{gk}.{k}", g.get(k), gg.get(k),
                           "No follow-up for this group" if k == "first_reminder_after_days" and g.get(k) in (None, "") else "")
    # Catalogue use cases (config/usecase_catalogue.yaml): not running yet; their thresholds are set here in advance
    for pid, p in (R.get("planned_use_cases") or {}).items():
        gp = ((G.get("planned_use_cases") or {}).get(pid) or {}).get("thresholds") or {}
        for k, v in ((p or {}).get("thresholds") or {}).items():
            st = ("Missing: you set it (used only when this use case is built)" if v in (None, "") else
                  "ASSUMPTION (reference value) - not used until this use case is built")
            add(f"Planned {pid}", p.get("name", pid), f"planned_use_cases.{pid}.thresholds.{k}", v, gp.get(k), st)
    return out

def _fmt(v, path=""):
    if isinstance(v, list): return (" | " if path.endswith("penalty_ledgers") else ", ").join(str(x) for x in v)   # ledger names may contain commas
    if isinstance(v, dict): return json.dumps(v)
    return "" if v is None else v

def export(cid=None, out=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.worksheet.datavalidation import DataValidation
    out = out or os.path.join(ROOT, "RULES_INPUT.xlsx")
    wb = Workbook(); rd = wb.active; rd.title = "Read me"
    A = lambda **k: Font(name="Arial", **k)
    lines = [("RULES_INPUT - rules and thresholds for every use case (UC1-UC8 and any added later)", A(bold=True, size=14, color="14213D")),
             (f"Company: {cid or 'GLOBAL defaults (every company)'}  ·  exported {dt.date.today():%d-%b-%Y}", A(size=10, color="5B6577")), ("", A()),
             (f"This file: {pc_path(out)}", A(bold=True, size=10, color="14213D")), ("", A()),
             ("How to read it", A(bold=True, size=11, color="14213D")),
             ("Every rule the checks use is on the Rules sheet, with: what it means, why it exists, where it is used, and how each use case applies it.", A(size=10)),
             ("'Current value' is what the analysis uses today. 'Status' marks assumptions you have not confirmed and optional values left blank.", A(size=10)),
             ("Nothing is guessed: when Tally has no credit period, the bill shows 'Missing: credit terms not in Tally' unless you fill the optional credit-days rows.", A(size=10)),
             ("", A()),
             ("How to change it", A(bold=True, size=11, color="14213D")),
             ("1. Type the new value in the yellow 'Your value' column. Leave it empty to keep the current value.", A(size=10)),
             ("2. To confirm an ASSUMPTION as it is, type the same value again.", A(size=10)),
             ("3. Lists are comma separated (e.g. 30, 60, 90, 180). Amounts in rupees without commas. Percentages as plain numbers (5 = 5%).", A(size=10)),
             (f"4. Save the file with the same name in the same place ({pc_path(out)}), then tell Claude 'done'.", A(size=10)),
             ("Claude then shows you every change (old -> new) and saves it only after you confirm. The changes apply to this company only.", A(size=10, italic=True))]
    for i, (t, f) in enumerate(lines, 1): rd.cell(i, 1, t).font = f
    rd.column_dimensions["A"].width = 120; rd.sheet_view.showGridLines = False
    ws = wb.create_sheet("Rules"); ws.sheet_view.showGridLines = False
    hdr = ["Area", "Use case", "Rule", "What it means", "Why it exists", "Where it is used", "How each use case applies it",
           "Unit", "Current value", "Global default", "Status", "Your value", "rule_key"]
    YV = hdr.index("Your value") + 1
    for c, h in enumerate(hdr, 1):
        x = ws.cell(1, c, h); x.font = A(bold=True, color="FFFFFF"); x.fill = PatternFill("solid", fgColor="14213D"); x.alignment = Alignment(wrap_text=True, vertical="center")
    for r, row in enumerate(_rows(cid), 2):
        vals = [row["area"], row["name"], row["path"].split(".")[-1], row["meaning"], row["why"], row["where"], row["how"], row["unit"],
                _fmt(row["current"], row["path"]), _fmt(row["default"], row["path"]), row["status"], None, row["path"]]
        for c, v in enumerate(vals, 1):
            x = ws.cell(r, c, v); x.font = A(size=10, color="0000FF" if c == YV else ("B25E00" if c == YV - 1 and v else "000000"), bold=(c == YV - 1 and bool(v)))
            x.alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(r, YV).fill = PatternFill("solid", fgColor="FFFF99")
    for col, w in zip("ABCDEFGHIJKLM", (9, 24, 24, 40, 34, 30, 48, 10, 14, 14, 26, 14, 10)): ws.column_dimensions[col].width = w
    ws.column_dimensions["M"].hidden = True; ws.freeze_panes = "D2"
    wb.save(out); return out

def _parse(raw, cur, path):
    s = str(raw).strip()
    if isinstance(cur, bool):
        if s.lower() in ("true", "yes", "1"): return True
        if s.lower() in ("false", "no", "0"): return False
        raise ValueError("must be yes or no")
    if isinstance(cur, list):
        parts = [p.strip() for p in s.replace(";", ",").split(",") if p.strip()]
        if cur and all(isinstance(x, (int, float)) for x in cur): vals = [float(p) if "." in p else int(p) for p in parts]
        else: vals = parts
        if path.startswith("followup."):            # follow-up lists may grow or shrink (more or fewer reminders)
            if path.endswith(("_days", "_reminders")): vals = [int(float(p)) for p in parts]
            return vals
        if cur and isinstance(cur[0], (int, float)) and len(vals) != len(cur): raise ValueError(f"needs {len(cur)} values, got {len(vals)}")
        return vals
    if isinstance(cur, dict):
        v = json.loads(s)
        if not isinstance(v, dict) or set(v) != set(cur): raise ValueError("keep the same keys: " + ", ".join(cur))
        return v
    if cur is None and re.search(r"(_rs|_pct|_days|_n|_multiple|_score)$", path):   # a blank number the owner fills in
        v = float(s.replace(",", "")); return int(v) if v == int(v) else v
    if isinstance(cur, (int, float)) and not isinstance(cur, bool):
        v = float(s.replace(",", "")); v = int(v) if v == int(v) and isinstance(cur, int) else v
        if v < 0: raise ValueError("cannot be negative")
        if path.endswith("_pct") and v > 1000: raise ValueError("percentage looks too large")
        return v
    return s

def read_filled(xlsx, cid):
    from openpyxl import load_workbook
    ws = load_workbook(xlsx, data_only=True)["Rules"]
    hdr = [c.value for c in ws[1]]; ik, iy = hdr.index("rule_key"), hdr.index("Your value")
    cur = {r["path"]: r for r in _rows(cid)}; changes, errors = [], []; R = rules(cid)
    for row in ws.iter_rows(min_row=2, values_only=True):
        key, yv = row[ik], row[iy]
        if not key or yv is None or str(yv).strip() == "": continue
        if key not in cur: errors.append(f"{key}: unknown rule (row was added or renamed)"); continue
        try:
            if key.endswith("penalty_ledgers"):           # ledger names separated by |; 'blank' clears (= not reviewed)
                s = str(yv).strip()
                new = None if s.lower() in ("blank", "clear", "none", "-") else [x.strip() for x in s.split("|") if x.strip()]
            elif key in OPTIONAL_DAYS:                    # optional day values: a whole number of days, or 'blank' to clear
                s = str(yv).strip().lower()
                if s in ("blank", "clear", "none", "-"): new = None
                else:
                    try: f_ = float(s.replace(",", ""))
                    except ValueError: raise ValueError("enter whole days between 0 and 365, or 'blank'")
                    if f_ != int(f_) or not (0 <= f_ <= 365): raise ValueError("enter whole days between 0 and 365, or 'blank'")
                    new = int(f_)
            else:
                new = _parse(yv, cur[key]["current"], key)
            if new != cur[key]["current"]: changes.append({"path": key, "area": cur[key]["area"], "old": cur[key]["current"], "new": new})
            flag = key + "_is_default"                    # a value typed for an ASSUMPTION confirms it, even when unchanged
            if key.startswith("use_cases.") and _get(R, flag):
                changes.append({"path": flag, "area": cur[key]["area"], "old": True, "new": False, "note": "confirmed by the owner"})
        except Exception as e: errors.append(f"{key}: '{yv}' - {e}")
    return changes, errors

def _get(d, path):
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d: return None
        d = d[k]
    return d

def apply(xlsx, cid):
    changes, errors = read_filled(xlsx, cid)
    if errors: return {"applied": False, "changes": changes, "errors": errors}
    if not changes: return {"applied": False, "changes": [], "errors": [], "note": "no changes"}
    p = company_cfg_path(cid, "rules.yaml"); os.makedirs(os.path.dirname(p), exist_ok=True)
    cur = {}
    if os.path.exists(p):
        shutil.copy2(p, p + ".bak_" + dt.datetime.now().strftime("%Y%m%d%H%M%S"))
        with open(p, encoding="utf-8") as f: cur = yaml.safe_load(f) or {}
    for c in changes:
        d = cur; ks = c["path"].split(".")
        for k in ks[:-1]: d = d.setdefault(k, {})
        d[ks[-1]] = c["new"]
    with open(p, "w", encoding="utf-8") as f:
        f.write(f"# {cid} - company rules (merged over config/rules.yaml). Last change {dt.datetime.now():%Y-%m-%d %H:%M} from RULES_INPUT.xlsx\n")
        yaml.safe_dump(cur, f, sort_keys=False, allow_unicode=True)
    import common; common._RULES.clear()
    after = rules(cid)
    for c in changes:                                  # read back what the engine will now use
        d = after
        for k in c["path"].split("."): d = d[k]
        if d != c["new"]: return {"applied": False, "changes": changes, "errors": [f"{c['path']}: saved but read back as {d}"]}
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "logs", "rules_changes.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), "company": cid, "source": os.path.basename(xlsx), "changes": changes}, ensure_ascii=False, default=str) + "\n")
    return {"applied": True, "changes": changes, "errors": [], "file": os.path.relpath(p, ROOT)}

# ----------------------------------------------------------------------------- penalty ledgers (UC5)
# Claude reads the company's own ledger names and decides, with its own judgement, which ones are penalties, late fees or
# interest on late payment. These two helpers only list the names and save Claude's choice (exact file writes, logged).
NON_PENALTY_GROUPS = {"Sundry Debtors", "Sundry Creditors", "Bank Accounts", "Cash-in-Hand", "Bank OD A/c"}

def _ledgers(cid):
    from common import cdir, read_csv
    from detect_changes import ledger_primary
    led = read_csv(cdir(cid, "data", "masters", "ledgers.csv")); grp = read_csv(cdir(cid, "data", "masters", "groups.csv"))
    if led.empty: return []
    lp = ledger_primary(led, grp, cid)
    return sorted(({"ledger": r["NAME"], "parent": r.get("PARENT", ""), "group": lp.get(r["NAME"], "")}
                   for _, r in led.iterrows() if lp.get(r["NAME"], "") not in NON_PENALTY_GROUPS), key=lambda x: x["ledger"])

def penalty_candidates(cid):
    """Ledger names Claude has not reviewed yet (all of them the first time), with their Tally group."""
    from common import cdir, read_json
    st = read_json(cdir(cid, "state", "penalty_review.json"), {}) or {}
    reviewed = set(st.get("reviewed", []))
    allx = _ledgers(cid)
    return {"company": cid, "current": rules(cid)["use_cases"]["UC5"]["thresholds"].get("penalty_ledgers"),
            "reviewed_at": st.get("reviewed_at"), "ledgers_total": len(allx), "new": [x for x in allx if x["ledger"] not in reviewed]}

def penalty_save(cid, names):
    """Save Claude's full list of penalty ledgers (may be empty = reviewed, none found) and mark every current ledger as reviewed."""
    from common import cdir, write_json
    allx = _ledgers(cid); known = {x["ledger"] for x in allx}
    bad = [n for n in names if n not in known]
    if bad: return {"saved": False, "errors": [f"not a ledger in this company's Tally data: {n}" for n in bad]}
    p = company_cfg_path(cid, "rules.yaml"); os.makedirs(os.path.dirname(p), exist_ok=True); cur = {}
    if os.path.exists(p):
        shutil.copy2(p, p + ".bak_" + dt.datetime.now().strftime("%Y%m%d%H%M%S"))
        with open(p, encoding="utf-8") as f: cur = yaml.safe_load(f) or {}
    old = rules(cid)["use_cases"]["UC5"]["thresholds"].get("penalty_ledgers")
    cur.setdefault("use_cases", {}).setdefault("UC5", {}).setdefault("thresholds", {})["penalty_ledgers"] = sorted(names)
    with open(p, "w", encoding="utf-8") as f:
        f.write(f"# {cid} - company rules (merged over config/rules.yaml). Last change {dt.datetime.now():%Y-%m-%d %H:%M}: penalty ledgers chosen by Claude\n")
        yaml.safe_dump(cur, f, sort_keys=False, allow_unicode=True)
    import common; common._RULES.clear()
    write_json(cdir(cid, "state", "penalty_review.json"), {"reviewed_at": dt.datetime.now().isoformat(timespec="seconds"), "reviewed": sorted(known), "chosen": sorted(names)})
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "logs", "rules_changes.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), "company": cid, "source": "Claude penalty-ledger review",
                            "changes": [{"path": "use_cases.UC5.thresholds.penalty_ledgers", "old": old, "new": sorted(names)}]}, ensure_ascii=False, default=str) + "\n")
    return {"saved": True, "penalty_ledgers": sorted(names), "reviewed": len(known), "errors": []}

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit(0)
    cid = a[a.index("--company") + 1] if "--company" in a else None
    if a[0] == "penalty-candidates":
        if not cid: print("--company is required"); sys.exit(2)
        print(json.dumps(penalty_candidates(cid), ensure_ascii=False, default=str)); sys.exit(0)
    if a[0] == "penalty-save":
        if not cid: print("--company is required"); sys.exit(2)
        raw = a[a.index("--ledgers") + 1] if "--ledgers" in a else ""
        res = penalty_save(cid, [x.strip() for x in raw.split("|") if x.strip()])
        print(json.dumps(res, ensure_ascii=False)); sys.exit(0 if res["saved"] else 1)
    if a[0] == "export":
        print(export(cid, a[a.index("--out") + 1] if "--out" in a else None))
    elif a[0] in ("check", "apply"):
        if not cid: print("--company is required"); sys.exit(2)
        res = apply(a[1], cid) if a[0] == "apply" else dict(zip(("changes", "errors"), read_filled(a[1], cid)))
        for c in res["changes"]: print(f"  {c['area']:8} {c['path']}: {c['old']} -> {c['new']}")
        for e in res["errors"]: print("  ERROR", e)
        print(json.dumps({k: v for k, v in res.items() if k not in ("changes",)}, default=str))
        sys.exit(1 if res["errors"] else 0)
    else: print(__doc__); sys.exit(2)
