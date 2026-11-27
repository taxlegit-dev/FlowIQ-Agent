"""amazon_ops.py - shared reader for the Amazon marketplace-operations use cases (UC47-UC52, UC54).

These use cases read the weekly Seller Central downloads that are NOT part of the Tally x Amazon reconciliation (UC9):
advertising, deals and coupons, A-to-z / chargeback claims, restock and fulfilment-centre inventory, storage fees and the
November service-fee / adjustment transactions - kept in their own folder so UC9's results never change:
    companies/<company>/evidence/amazon_ops/Amazon_Seller_Central/...   and   .../Supporting_Records/...
(or the folder set in the use case's rules: thresholds > source_folder). The Apr-Oct Seller Central files UC9 uses
(companies/<company>/evidence/amazon) are read, never written: the SKU master, the payments report, the returns logs.
A report that is not there is reported as Missing for the checks that need it - nothing is assumed.
"""
import glob, json, os, re
import pandas as pd

# report -> (sub-folder, file-name pattern); the latest file of each (by name: the date is in the name) is used
REPORTS = {
    "txn": ("Amazon_Seller_Central/Payments", "Transactions_ServiceFees_Adjustments_*.csv"),
    "ads_invoices": ("Amazon_Seller_Central/Advertising", "Amazon_Ads_Invoices_*.csv"),
    "ads_product": ("Amazon_Seller_Central/Advertising", "SP_Advertised_Product_Report_Monthly_*.csv"),
    "ads_daily": ("Amazon_Seller_Central/Advertising", "SP_Campaign_Report_Daily_*.csv"),
    "campaigns": ("Amazon_Seller_Central/Advertising", "Campaign_Settings_*.csv"),
    "deals": ("Amazon_Seller_Central/Promotions", "Deals_Report_*.csv"),
    "coupons": ("Amazon_Seller_Central/Promotions", "Coupons_Performance_*.csv"),
    "claims": ("Amazon_Seller_Central/Performance", "AtoZ_and_Chargeback_Claims_*.csv"),
    "restock": ("Amazon_Seller_Central/Inventory", "FBA_Restock_Inventory_*.csv"),
    "by_fc": ("Amazon_Seller_Central/Inventory", "Inventory_by_Fulfilment_Center_*.csv"),
    "storage": ("Amazon_Seller_Central/Inventory", "Monthly_Storage_Fees_*.csv"),
    "ad_budget": ("Supporting_Records", "Marketing_Ad_Budget_*.csv"),
    "promo_terms": ("Supporting_Records", "Amazon_Promotion_Fee_Terms*.csv"),
    "fc_list": ("Supporting_Records", "Amazon_Fulfilment_Center_List*.csv"),
    "gst_reg": ("Supporting_Records", "GST_Registrations_and_Places_of_Business*.csv"),
}
LABEL = {"txn": "Payments > Transactions (service fees and adjustments)", "ads_invoices": "Amazon Ads invoices", "ads_product": "Sponsored Products advertised product report (monthly)",
         "ads_daily": "Sponsored Products campaign report (daily, this month)", "campaigns": "Campaign settings (start / end date, budget, status)",
         "deals": "Deals report", "coupons": "Coupons performance report", "claims": "A-to-z Guarantee and chargeback claims report",
         "restock": "FBA restock inventory report", "by_fc": "Inventory by fulfilment centre", "storage": "Monthly storage fees report",
         "ad_budget": "Approved advertising budget (company record)", "promo_terms": "Promotion fee terms (company record)",
         "fc_list": "Amazon fulfilment centre list (code, state)", "gst_reg": "GST registrations and places of business (company record)"}


def folder(cid, T):
    from common import cdir, ROOT
    p = (T or {}).get("source_folder") or ""
    if p and not os.path.isabs(p): p = os.path.join(ROOT, p.replace("<company>", cid))
    if p: return p
    ops = cdir(cid, "evidence", "amazon_ops")      # one Amazon folder is enough: the operations reports may sit with UC9's files
    return ops if os.path.isdir(ops) and any(os.scandir(ops)) else cdir(cid, "evidence", "amazon")


def recon_folder(cid):
    from common import cdir
    return cdir(cid, "evidence", "amazon")


def num(x):
    s = str(x if x is not None else "").replace("₹", "").replace(",", "").replace("%", "").strip()
    try: return float(s) if s not in ("", "nan", "None") else 0.0
    except ValueError: return 0.0


# Each report is found ANYWHERE under the company's Amazon folder by a loose name match (Seller Central names change and
# companies save downloads in their own folders): csv, xlsx or txt. The sub-folder in REPORTS is only a preference.
NAME_RE = {
    "txn": r"(service.?fee|adjustment).*transaction|transaction.*(service.?fee|adjustment)|date.?range.?report",
    "ads_invoices": r"ads?.?invoice|invoice.*(advert|sponsored)|advertising.?invoice",
    "ads_product": r"advertised.?product",
    "ads_daily": r"campaign.?report|sponsored.?products?.?campaign",
    "campaigns": r"campaign.?(settings|list|manager)|bulk.?(sheet|operations)",
    "deals": r"deals?(.?report|.?performance)?",
    "coupons": r"coupon",
    "claims": r"a.?to.?z|chargeback|guarantee.?claim",
    "restock": r"restock",
    "by_fc": r"(by|per).?fulfil+ment.?cent|inventory.?(by|per).?(fc|warehouse)|fc.?inventory",
    "storage": r"storage.?fee",
    "ad_budget": r"(ad|advertising|marketing).?budget",
    "promo_terms": r"promotion.?fee|deal.?fee.?(terms|schedule)",
    "fc_list": r"fulfil+ment.?cent(re|er).?(list|master|address)|fc.?(list|master)",
    "gst_reg": r"gst.?registration|place.?of.?business",
}
EXT = (".csv", ".xlsx", ".xls", ".txt")


def _read(path):
    if path.lower().endswith((".xlsx", ".xls")):
        return pd.read_excel(path, dtype=str).fillna("")
    sep = "\t" if path.lower().endswith(".txt") else ","
    return pd.read_csv(path, dtype=str, encoding="utf-8-sig", sep=sep).fillna("")


def _latest(files):
    """The latest file: by the date in its name when there is one, else by modification time."""
    def key(f):
        m = re.findall(r"(20\d{6})", os.path.basename(f))
        return (m[-1] if m else "", os.path.getmtime(f))
    return sorted(files, key=key)[-1] if files else None


def find(base, k):
    sub, pat = REPORTS[k]
    exact = glob.glob(os.path.join(base, sub, pat))
    if exact: return _latest(exact)
    rx = re.compile(NAME_RE[k], re.I)
    hits = [os.path.join(r, f) for r, _, fs in os.walk(base) for f in fs
            if f.lower().endswith(EXT) and rx.search(re.sub(r"[_\-.]+", " ", os.path.splitext(f)[0]))]
    if k == "deals": hits = [h for h in hits if not re.search(r"coupon|fee.?terms", os.path.basename(h), re.I)]
    return _latest(hits)


def load(cid, T, need):
    """{report: DataFrame} for the reports in `need`, plus "_file" names and "_missing" labels (a report not found)."""
    base = folder(cid, T); out = {"_missing": [], "_file": {}, "_folder": base}
    for k in need:
        f = find(base, k) if os.path.isdir(base) else None
        if not f: out["_missing"].append(LABEL[k]); out[k] = None; continue
        try:
            out[k] = _read(f); out["_file"][k] = os.path.basename(f)
        except Exception:
            out["_missing"].append(LABEL[k] + " (file could not be read)"); out[k] = None
    return out


def report_date(name):
    """The 'as of' date in a report's file name (…_YYYYMMDD.csv or …-YYYYMMDD.csv)."""
    m = re.findall(r"(20\d{6})", str(name or ""))
    return pd.Timestamp(m[-1]) if m else None


def _search(roots, rx):
    rx = re.compile(rx, re.I)
    hits = [os.path.join(r, f) for root in roots if os.path.isdir(root) for r, _, fs in os.walk(root) for f in fs
            if f.lower().endswith(EXT) and rx.search(re.sub(r"[_\-.]+", " ", os.path.splitext(f)[0]))]
    return _latest(hits)


def find_all(cid, rx):
    """Every file under the company's Amazon folders whose name matches rx (loose: _ - . read as spaces)."""
    from common import cdir
    rx_ = re.compile(rx, re.I)
    return sorted(os.path.join(r, f) for root in (recon_folder(cid), cdir(cid, "evidence", "amazon_ops")) if os.path.isdir(root)
                  for r, _, fs in os.walk(root) for f in fs
                  if f.lower().endswith(EXT) and rx_.search(re.sub(r"[_\-.]+", " ", os.path.splitext(f)[0])))


def sku_master(cid):
    """The company's SKU master with landed cost (a company record kept with the Amazon files)."""
    from common import cdir
    f = _search([recon_folder(cid), cdir(cid, "evidence", "amazon_ops")], r"sku.*(master|cost)|landed.?cost")
    if not f: return None
    df = _read(f)
    key = next((c for c in df.columns if c.strip().lower() in ("sku", "merchant sku", "seller sku")), None)
    cost = next((c for c in df.columns if re.search(r"landed", c, re.I)), None) or next((c for c in df.columns if re.search(r"\bcost\b", c, re.I)), None)
    if not key or not cost: return None
    return df.rename(columns={cost: "Landed cost"}).set_index(key)


def unified(cid):
    """Seller Central payments report (unified transactions) used by UC9 - read only."""
    f = _search([recon_folder(cid)], r"unified.?transaction|custom.?unified")
    if not f: return None
    u = pd.read_csv(f) if f.lower().endswith(".csv") else pd.read_excel(f); u["d"] = pd.to_datetime(u["date/time"].astype(str).str[:11], format="%d %b %Y", errors="coerce")
    return u


def txn_dates(df):
    return pd.to_datetime(df["date/time"].astype(str).str[:11], format="%d %b %Y", errors="coerce")


def missing(F, uc, items):
    if items:
        F.status[f"{uc}_missing"] = {"count": len(items), "what": "Amazon reports", "detail": "Missing: " + "; ".join(items)}
        return f"Missing: {'; '.join(items)} - add the download to {os.path.join('evidence', 'amazon_ops')}; nothing assumed"
    return ""


def enc(d):
    return "data=" + json.dumps(d, default=str, ensure_ascii=False)


def dec(f):
    m = re.search(r"data=(\{.*\})\s*$", str(f.extra or ""))
    try: return json.loads(m.group(1)) if m else {}
    except Exception: return {}


def claim_action(x, f, d, label, ask, columns, rows, followup=7):
    """Case to raise with Amazon Seller Support (or Amazon Ads support), sent as a task to the accountant."""
    from usecases import _lib as X
    co = x["co"]
    return X.action(x, "amazon_claim", label, X.who(x, "accountant"), X.who(x, "finance_head"), columns, rows,
                    f"Amazon claim to raise - {f.title}",
                    f"Hi,\n\nPlease raise a case with Amazon {d.get('support', 'Seller Support')} for the item below:\n{{TABLE}}\n\n"
                    f"Why: {f.root_cause_hypothesis}\nWhat to ask for: {ask}\n\nRecord the case ID and the outcome: {{RESPOND}}\n\nFinance, {co}",
                    ["Case raised with Amazon", "Amazon credited / reimbursed", "Not valid - no claim"], "Claim task sent to the accountant", followup,
                    "Closes by itself when the next Amazon download shows the credit / the item no longer appears",
                    "The credit appears in the Amazon transactions (or the item no longer appears in the next download), or the decision is recorded")


# ------------------------------------------------------------------ company names read from Tally (never assumed)
FBA_RE = r"\b(fba|amazon|fulfil+ment cent(re|er))\b"


def tally_names(D, T=None, cid=None):
    """The godowns, bank ledger and home state of THIS company, found in its own Tally data. A value set in the rules
    (thresholds) always wins; otherwise: the Amazon / FBA godown = the godown whose name says FBA / Amazon / fulfilment
    centre; the own warehouse = the other godown that moves the most stock; the bank = the bank ledger that receives the
    Amazon payouts (else the busiest bank ledger); the home state = the state on the company's GST registration.
    Anything not found stays blank and is reported as Missing by the caller - nothing is guessed."""
    import re as _re
    T = T or {}
    out = {"fba_godown": str(T.get("fba_godown") or ""), "own_godown": str(T.get("own_godown") or ""),
           "bank_ledger": str(T.get("bank_ledger") or ""), "home_state": str(T.get("home_state") or "")}
    I = D.get("inventory_lines")
    if I is not None and not I.empty and "godown" in I:
        g = I["godown"].astype(str).str.strip()
        counts = g[g.ne("") & g.ne("nan")].value_counts()
        fba = [x for x in counts.index if _re.search(FBA_RE, x, _re.I)]
        if not out["fba_godown"] and fba: out["fba_godown"] = fba[0]
        if not out["own_godown"]:
            own = [x for x in counts.index if x not in fba]
            if own: out["own_godown"] = own[0]
    if not out["bank_ledger"]:
        L, lp = D.get("voucher_lines"), D.get("lp") or {}
        if L is not None and not L.empty:
            banks = {k for k, v in lp.items() if str(v) == "Bank Accounts"}
            B = L[L["ledger"].isin(banks)]
            if not B.empty:
                amz = set(L.loc[L["ledger"].astype(str).str.contains("amazon", case=False, na=False), "voucher_key"])
                pay = B[B["voucher_key"].isin(amz)]
                out["bank_ledger"] = str((pay if not pay.empty else B)["ledger"].value_counts().index[0])
    if not out["home_state"] and cid:
        try:
            from common import cdir, read_csv
            co = read_csv(cdir(cid, "data", "masters", "company.csv"))
            if not co.empty and "STATENAME" in co and str(co["STATENAME"].iloc[0]).strip() not in ("", "nan"):
                out["home_state"] = str(co["STATENAME"].iloc[0]).strip()
        except Exception:
            pass
    return out
