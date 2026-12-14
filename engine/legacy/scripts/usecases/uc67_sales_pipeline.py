"""
UC67 - Sales pipeline and deals (Zoho CRM vs Tally). Code is needed: every deal is classified, aged and matched to the books.

CRM data: the Zoho CRM connector's files (deals.csv, accounts.csv, stages.csv, stage_log.csv, users.csv) or Zoho's own Deals /
Accounts exports dropped in a folder, in companies/<id>/evidence/crm/ (evidence type crm_records). Tally: sales vouchers to the
customer ledgers (Sundry Debtors); a CRM account is matched to a ledger by GSTIN, else by its name.

Writes reports/sales_pipeline.json (pipeline by stage and owner, forecast against Tally sales by month, win rate, cycle time, data
quality) for the dashboard's Sales pipeline panel, and these findings:
won_not_invoiced / partial_invoicing   deals won in CRM (past won_invoice_days) with no / too little sales booked to the customer
overdue_open     open deals past their closing date, per owner          stuck_open   open deals in one stage over stuck_days, per owner
inactive_large   open deals over large_deal_rs with no activity in inactive_days
incomplete       open deals without an amount, closing date or account
A file that is not there makes its check Missing - nothing is assumed.
"""
import glob, json, os, re
import pandas as pd
from usecases import _lib as X
from common import cdir, inr

ID = "UC67"
WHY = "CRM and books differ"
WON = re.compile(r"(?i)closed[\s_-]*won|^won$")
LOST = re.compile(r"(?i)closed[\s_-]*lost|lost|dead|cancel|disqualif")
SUFFIX = re.compile(r"\b(m\s*/\s*s|messrs|the|private|pvt|limited|ltd|llp|inc|co|company|corp|corporation|india)\b")


def _s(v):
    """A value safe inside a finding's extra (k=v;k=v)."""
    return re.sub(r"[;=|~]", " ", str(v if v is not None and v == v else ""))


def _key(name):
    s = re.sub(r"[^a-z0-9 ]+", " ", str(name).lower().replace("&", " and "))
    return re.sub(r"\s+", "", SUFFIX.sub(" ", s))


def _read(cid, pat):
    base = cdir(cid, "evidence", "crm")
    fs = [p for p in glob.glob(os.path.join(base, "**", "*"), recursive=True) if os.path.isfile(p) and re.search(pat, os.path.basename(p), re.I)
          and p.lower().endswith((".csv", ".xlsx", ".xls"))]
    out = []
    for p in sorted(fs, key=os.path.getmtime):
        try:
            df = pd.read_excel(p, dtype=str) if p.lower().endswith((".xlsx", ".xls")) else pd.read_csv(p, dtype=str, encoding="utf-8-sig")
        except Exception:
            continue
        df.columns = [X._norm(c) for c in df.columns]; out.append(df.fillna(""))
    if not out: return None
    df = pd.concat(out, ignore_index=True)
    k = X.col(df, "id", "record_id", "deal_id")
    return df.drop_duplicates(subset=[k], keep="last") if k else df.drop_duplicates()


def _date(s):
    return pd.to_datetime(s, errors="coerce", utc=True).dt.tz_localize(None) if len(s) else pd.Series(dtype="datetime64[ns]")


def _deals(cid):
    d = _read(cid, r"deal|opportunit")
    if d is None: return None
    c = lambda *n: X.col(d, *n)
    g = lambda col: d[col] if col else pd.Series([""] * len(d), index=d.index)
    out = pd.DataFrame({"id": g(c("id", "record_id")), "deal": g(c("deal_name", "name")), "account_id": g(c("account_id")),
                        "account": g(c("account_name", "account")), "owner": g(c("owner_name", "deal_owner", "owner")),
                        "owner_email": g(c("owner_email")), "stage": g(c("stage")).astype(str).str.strip(), "pipeline": g(c("pipeline")),
                        "currency": g(c("currency")), "rate": g(c("exchange_rate")).map(X.num),
                        "amount": g(c("amount")).map(lambda v: X.num(v) if str(v).strip() else float("nan")),
                        "prob": g(c("probability")).map(lambda v: X.num(v) if str(v).strip() else float("nan")),
                        "closing": _date(g(c("closing_date"))), "created": _date(g(c("created_time"))), "modified": _date(g(c("modified_time"))),
                        "activity": _date(g(c("last_activity_time"))), "deal_type": g(c("type"))})
    out = out[(out["id"].astype(str).str.strip() != "") | (out["deal"].astype(str).str.strip() != "")].copy()
    # amounts in the org's home currency: Zoho's exchange rate is home-currency units per unit of the deal currency
    conv = (out["rate"] > 0) & (out["currency"].astype(str).str.strip().str.upper().isin(["", "INR"]) == False)
    out.loc[conv, "amount"] = out.loc[conv, "amount"] * out.loc[conv, "rate"]
    out["converted"] = conv
    out["deal"] = out["deal"].where(out["deal"].astype(str).str.strip() != "", out["id"])
    out["owner"] = out["owner"].where(out["owner"].astype(str).str.strip() != "", "(no owner)")
    return out


def _classify(deals, stages):
    ftype = {}
    if stages is not None:
        cs, cf = X.col(stages, "stage", "display_value"), X.col(stages, "forecast_type", "type")
        if cs and cf: ftype = {str(a).strip().lower(): str(b) for a, b in zip(stages[cs], stages[cf])}
    def k(s):
        t = ftype.get(str(s).strip().lower(), "")
        if re.search(r"(?i)won", t) or (not t and WON.search(str(s))): return "won"
        if re.search(r"(?i)lost", t) or (not t and LOST.search(str(s))): return "lost"
        return "open"
    deals["state"] = deals["stage"].map(k)
    if stages is not None and X.col(stages, "probability"):   # stage probability when the deal has none
        cp = X.col(stages, "probability"); cs = X.col(stages, "stage", "display_value")
        sp = {str(a).strip().lower(): X.num(b) for a, b in zip(stages[cs], stages[cp]) if str(b).strip()} if cs else {}
        deals["prob"] = deals["prob"].where(deals["prob"].notna(), deals["stage"].str.lower().map(sp))
    deals["prob"] = deals["prob"].where(deals["prob"].notna(), deals["state"].map({"won": 100.0, "lost": 0.0}))
    return deals


def _customers(D):
    """Tally customer ledgers keyed by GSTIN and by name (Sundry Debtors and below)."""
    cust = {l for l, g in D["lp"].items() if g == "Sundry Debtors"}
    by_gst, by_name = {}, {}
    led = D["ledgers"]
    if not led.empty and "PARTYGSTIN" in led.columns:
        for n, g in zip(led["NAME"], led["PARTYGSTIN"]):
            if n in cust and str(g).strip(): by_gst[str(g).strip().upper()] = n
    for n in cust: by_name.setdefault(_key(n), n)
    return cust, by_gst, by_name


def detect(D, F, ctx):
    U = ctx.thresholds(ID)
    deals = _deals(ctx.cid)
    if deals is None:
        F.status[f"{ID}_missing"] = {"count": 1, "what": "CRM deals", "detail": "Missing: CRM deals - connect Zoho CRM in Connections, or add the Deals export to a folder"}
        return "Not applicable: no CRM deals yet"
    stages, accts, log = _read(ctx.cid, r"stage(?!_log)s?\b|^stages"), _read(ctx.cid, r"account"), _read(ctx.cid, r"stage_log")
    deals = _classify(deals, stages)
    now = pd.Timestamp(U.get("as_of")) if U.get("as_of") else pd.Timestamp.now().normalize()
    books = pd.Timestamp(D["asof"])
    mn, tol = float(U.get("min_finding_rs", 0)), float(U.get("tolerance_pct", 5)) / 100
    add = lambda *a, **k: F.add(*a, floor=mn, **k)                       # pipeline items carry no money at stake: UC67's own floor
    # when each deal entered its stage: the connector's stage log, else the last change
    since = {}
    if log is not None and X.col(log, "deal_id") and X.col(log, "since"):
        since = dict(zip(log[X.col(log, "deal_id")].astype(str), _date(log[X.col(log, "since")])))
    deals["stage_since"] = deals["id"].astype(str).map(since).fillna(deals["modified"])
    deals["won_on"] = deals["closing"].where(deals["closing"].notna(), deals["stage_since"])

    # CRM account -> Tally customer
    cust, by_gst, by_name = _customers(D)
    gst = {}
    if accts is not None:
        ci, cn, cg = X.col(accts, "id", "record_id"), X.col(accts, "account_name", "name"), X.col(accts, "gstin", "gst")
        for _, a in accts.iterrows():
            g = str(a[cg]).strip().upper() if cg else ""
            if g:
                if ci: gst[str(a[ci])] = g
                if cn: gst["n:" + _key(a[cn])] = g
    def ledger(r):
        g = gst.get(str(r["account_id"])) or gst.get("n:" + _key(r["account"]))
        if g and g in by_gst: return by_gst[g], "GSTIN"
        n = by_name.get(_key(r["account"])) if str(r["account"]).strip() else None
        return (n, "name") if n else ("", "")
    m = deals.apply(ledger, axis=1, result_type="expand") if len(deals) else pd.DataFrame(columns=[0, 1])
    deals["ledger"], deals["matched_by"] = (m[0], m[1]) if len(deals) else ([], [])

    L = D["L_live"]
    S = L[(L["BASETYPE"] == "Sales") & L["ledger"].isin(cust)].copy()
    S["v"] = -S["a"]                                                      # Tally: debit to the customer is negative
    op, won = deals[deals["state"] == "open"], deals[deals["state"] == "won"]
    amt = lambda df: float(df["amount"].fillna(0).sum())
    wtd = lambda df: float((df["amount"].fillna(0) * df["prob"].fillna(0) / 100).sum())

    # ---- findings: won deals not (fully) invoiced, per customer
    wi, lb, pre = int(U.get("won_invoice_days", 15)), int(U.get("won_lookback_days", 180)), int(U.get("invoice_before_days", 30))
    due = won[(won["won_on"] <= books - pd.Timedelta(days=wi)) & (won["won_on"] >= books - pd.Timedelta(days=lb)) & (won["amount"].fillna(0) > 0)]
    for acc, g in due.groupby(due["ledger"].where(due["ledger"] != "", "?" + due["account"].astype(str))):
        w = amt(g); first = g["won_on"].min()
        if acc.startswith("?"):
            name = acc[1:] or "(no account)"
            booked, party = 0.0, name
            ev = f"No customer ledger in Tally matches the CRM account '{name}' (by GSTIN or name)"
        else:
            booked = float(S[(S["ledger"] == acc) & (S["d"] >= first - pd.Timedelta(days=pre)) & (S["d"] <= books)]["v"].sum()); party = acc
            ev = f"Sales booked to {acc} from {(first - pd.Timedelta(days=pre)).date()} to {books.date()}: ₹{inr(booked)} (matched by {g['matched_by'].iloc[0]})"
        gap = w - booked
        if gap <= max(mn, tol * w): continue
        rows = [[str(r.deal)[:60], str(r.owner), str(r.won_on.date()) if pd.notna(r.won_on) else "", inr(r.amount)] for r in g.itertuples()]
        none = booked <= 0
        add(ID, f"{party}: deals won in CRM ₹{inr(w)}, " + ("no sales invoice in Tally" if none else f"only ₹{inr(booked)} invoiced"), gap, gap,
              f"UC67.{'won_not_invoiced' if none else 'partial_invoicing'}",
              "Won deal not invoiced yet (or invoiced to another ledger / the deal is wrongly marked won)" if none else "Part of the won value not invoiced, or the CRM amount is out of date",
              ev + "; won deals: " + "; ".join(f"{r[0]} ₹{r[3]} ({r[2]})" for r in rows[:4]), "Real-Tally + CRM",
              "Raise the invoice, or correct the deal in the CRM", f"UC67|won|{acc}", severity="high" if none else "medium", risk="leakage", party=party,
              extra=f"subtype={'won_not_invoiced' if none else 'partial_invoicing'};owner_email={_s(g['owner_email'].iloc[0])};owner={_s(g['owner'].iloc[0])};rows=" + X.enc_rows(rows))

    # ---- findings: pipeline hygiene, per owner
    sd, idays, big = int(U.get("stuck_days", 30)), int(U.get("inactive_days", 21)), float(U.get("large_deal_rs", 500000))
    def per_owner(df, sub, title, root, action, sev):
        for (owner, email), g in df.groupby(["owner", "owner_email"], dropna=False):
            v = amt(g)
            if v < mn and mn > 0: continue
            rows = [[str(r.deal)[:60], str(r.stage), str(r.closing.date()) if pd.notna(r.closing) else "", str(int((now - r.stage_since).days)) if pd.notna(r.stage_since) else "", inr(r.amount if pd.notna(r.amount) else 0)]
                    for r in g.sort_values("amount", ascending=False).itertuples()][:50]
            add(ID, title.format(owner=owner, n=len(g), v=inr(v)), v, 0.0, f"UC67.{sub}", root,
                  "; ".join(f"{r[0]} ({r[1]}, ₹{r[4]})" for r in rows[:4]), "CRM", action, f"UC67|{sub}|{owner}", severity=sev, risk="pipeline", party=str(owner),
                  extra=f"subtype={sub};owner_email={_s(email)};owner={_s(owner)};rows=" + X.enc_rows(rows))
    od = op[op["closing"].notna() & (op["closing"] < now)]
    per_owner(od, "overdue_open", "{owner}: {n} open deals past their closing date (₹{v})", "Closing dates not kept up to date, or deals lost but still open - the forecast is overstated",
              "Update the closing date or close the deal", "low")
    st_ = op[op["stage_since"].notna() & ((now - op["stage_since"]).dt.days > sd) & ~op.index.isin(od.index)]
    per_owner(st_, "stuck_open", "{owner}: {n} deals in the same stage for over " + str(sd) + " days (₹{v})", "Deals not progressing", "Move the deals forward or close them", "low")
    last = op["activity"].where(op["activity"].notna(), op["modified"])
    for r in op[(op["amount"].fillna(0) >= big) & last.notna() & ((now - last).dt.days > idays)].itertuples():
        add(ID, f"Large deal {str(r.deal)[:60]} (₹{inr(r.amount)}) with no activity for {int((now - (r.activity if pd.notna(r.activity) else r.modified)).days)} days", r.amount, 0.0,
              "UC67.inactive_large", "A large deal at risk of going cold", f"Stage {r.stage}, owner {r.owner}, closing {r.closing.date() if pd.notna(r.closing) else '-'}", "CRM",
              "Follow up with the customer and log the activity", f"UC67|inactive|{r.id}", severity="medium", risk="pipeline", party=str(r.account or r.owner),
              extra=f"subtype=inactive_large;owner_email={_s(r.owner_email)};owner={_s(r.owner)};rows=" + X.enc_rows([[str(r.deal)[:60], str(r.stage), str(r.owner), inr(r.amount)]]))
    inc = op[op["amount"].isna() | op["closing"].isna() | (op["account"].astype(str).str.strip() == "")]
    if len(inc):
        rows = [[str(r.deal)[:60], str(r.owner), ", ".join(k for k, bad in (("amount", pd.isna(r.amount)), ("closing date", pd.isna(r.closing)), ("account", not str(r.account).strip())) if bad)]
                for r in inc.itertuples()][:100]
        add(ID, f"{len(inc)} open deals without an amount, closing date or account", 0.0, 0.0, "UC67.incomplete", "Deals entered without the fields the forecast needs",
              "; ".join(f"{r[0]}: no {r[2]}" for r in rows[:4]), "CRM", "Fill in the missing fields in the CRM", "UC67|incomplete", severity="low", risk="control_violation",
              extra="subtype=incomplete;rows=" + X.enc_rows(rows))

    # ---- the dashboard's Sales pipeline panel
    closed = deals[deals["state"] != "open"]
    recent = closed[closed["won_on"] >= now - pd.Timedelta(days=365)]
    cyc = (won["won_on"] - won["created"]).dt.days.dropna()
    by_stage = [{"stage": s, "deals": int(len(g)), "value": round(amt(g)), "weighted": round(wtd(g))} for s, g in op.groupby("stage", sort=False)]
    if stages is not None and X.col(stages, "sequence") and X.col(stages, "stage", "display_value"):
        seq = {str(a): X.num(b) for a, b in zip(stages[X.col(stages, "stage", "display_value")], stages[X.col(stages, "sequence")])}
        by_stage.sort(key=lambda r: seq.get(r["stage"], 999))
    owners = []
    for o, g in deals.groupby("owner"):
        go = g[g["state"] == "open"]
        owners.append({"owner": o, "open_deals": int(len(go)), "open_value": round(amt(go)), "weighted": round(wtd(go)),
                       "overdue": int(go.index.isin(od.index).sum()), "stuck": int(go.index.isin(st_.index).sum()),
                       "won_value_12m": round(amt(g[(g["state"] == "won") & (g["won_on"] >= now - pd.Timedelta(days=365))]))})
    owners.sort(key=lambda r: -r["open_value"])
    months = pd.period_range((now - pd.DateOffset(months=5)).to_period("M"), (now + pd.DateOffset(months=6)).to_period("M"), freq="M")
    sales_m = S.groupby(S["d"].dt.to_period("M"))["v"].sum() if len(S) else pd.Series(dtype=float)
    fc = []
    for p in months:
        o_ = op[op["closing"].dt.to_period("M") == p]; w_ = won[won["won_on"].dt.to_period("M") == p]
        fc.append({"month": str(p), "pipeline": round(amt(o_)), "weighted": round(wtd(o_)), "won": round(amt(w_)),
                   "tally_sales": round(float(sales_m.get(p, 0))) if p <= books.to_period("M") else None})
    acc_names = deals[deals["account"].astype(str).str.strip() != ""].drop_duplicates("account")
    unmatched = acc_names[acc_names["ledger"] == ""]["account"].astype(str).tolist()
    out = {"as_of": str(now.date()), "books_as_of": str(books.date()), "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
           "totals": {"open_deals": int(len(op)), "open_value": round(amt(op)), "weighted_value": round(wtd(op)),
                      "won_value_12m": round(amt(recent[recent["state"] == "won"])), "lost_value_12m": round(amt(recent[recent["state"] == "lost"])),
                      "win_rate_pct": round(100 * (recent["state"] == "won").sum() / len(recent), 1) if len(recent) else None,
                      "avg_cycle_days": round(float(cyc.mean()), 1) if len(cyc) else None,
                      "overdue_deals": int(len(od)), "overdue_value": round(amt(od)), "stuck_deals": int(len(st_)), "stuck_value": round(amt(st_))},
           "by_stage": by_stage, "by_owner": owners[:50], "forecast": fc,
           "data_quality": {"deals": int(len(deals)), "no_amount": int(op["amount"].isna().sum()), "no_closing_date": int(op["closing"].isna().sum()),
                            "no_account": int((op["account"].astype(str).str.strip() == "").sum()),
                            "converted_currency": int(deals["converted"].sum()),
                            "accounts": int(len(acc_names)), "accounts_matched": int(len(acc_names) - len(unmatched)), "accounts_unmatched": unmatched[:20]},
           "won_not_invoiced": [{"party": f.party, "amount": f.amount_at_stake, "title": f.title} for f in _rows(F, ("UC67.won_not_invoiced", "UC67.partial_invoicing"))][:50]}
    with open(cdir(ctx.cid, "reports", "sales_pipeline.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1, default=str)
    if accts is None:
        F.status[f"{ID}_missing"] = {"count": 1, "what": "CRM accounts", "detail": "Missing: CRM accounts - deals are matched to Tally customers by account name only"}
    return ""


def _rows(F, rules):
    class R:
        def __init__(s, d): s.party, s.amount_at_stake, s.title = d.get("party", ""), d.get("amount_at_stake", 0), d.get("title", "")
    return [R(r) for r in F.rows if r.get("use_case") == ID and r.get("rule_id_triggered") in rules]


def prepare(f, x):
    rows = X.dec_rows(x["sub"](f, "rows")); co = x["co"]; k = x["sub"](f, "subtype")
    owner, email = x["sub"](f, "owner"), x["sub"](f, "owner_email")
    rep = [{"name": owner or "Deal owner", "address": email, "kind": "internal", "role": "deal_owner", "status": "Confirmed" if email else "Missing"}]
    if k in ("won_not_invoiced", "partial_invoicing"):
        return X.action(x, "invoice_won_deal", "Won deal to invoice", X.who(x, "accountant"), rep + X.who(x, "finance_head"),
                        ["Deal", "Owner", "Won on", "Amount ₹"], rows, f"Invoice won deals: {f.title[:90]}",
                        f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease raise the invoice, or tell us if the deal is not final.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                        ["Invoiced in Tally", "Not final - deal corrected in CRM"], "Task sent to the accountant", 5,
                        "Needs a person to finish (invoice in Tally)", "The sales invoice appears in Tally against the customer"), X.checks(f), WHY
    if k == "incomplete":
        return X.action(x, "crm_update", "CRM data to complete", X.who(x, "sales_owner"), X.who(x, "finance_head"), ["Deal", "Owner", "Missing"], rows,
                        f"CRM: {f.title[:90]}", f"Hi,\n\n{f.title}.\n{{TABLE}}\n\nPlease fill these in Zoho CRM so the forecast is right.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                        ["Updated in CRM"], "Reminder sent", 7, "Needs a person to finish (update in CRM)", "The fields are filled in the next CRM fetch"), X.checks(f), WHY
    cols = ["Deal", "Stage", "Owner", "Amount ₹"] if k == "inactive_large" else ["Deal", "Stage", "Closing date", "Days in stage", "Amount ₹"]
    return X.action(x, "crm_update", "Deal follow-up", rep, X.who(x, "sales_owner"), cols, rows, f"Deals to update: {f.title[:90]}",
                    f"Hi {owner or ''},\n\n{f.title}.\n{{TABLE}}\n\n{f.recommended_action}.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
                    ["Updated in CRM", "Deal closed"], "Reminder sent to the deal owner", 7, "Needs a person to finish (update in CRM)",
                    "The deals are no longer overdue / stuck in the next CRM fetch"), X.checks(f), WHY
