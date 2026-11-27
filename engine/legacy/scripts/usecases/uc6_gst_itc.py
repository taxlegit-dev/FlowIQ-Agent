"""
UC6 - GST input credit: purchase register (Tally) vs GSTR-2B (GST portal), bill by bill.

Data: purchase / debit-note vouchers, supplier GSTIN, supplier invoice no. and date, GST lines (all from the stored Tally
data) and the monthly GSTR-2B file (portal JSON or Excel) placed in  companies/<company>/evidence/gstr2b/<YYYY-MM>/  (or
Documents\\GST Recon\\<company>\\<YYYY-MM>\\). Matching is done by scripts/gst2b_recon.py; the Excel working paper by
scripts/gst2b_report.py. Without a 2B file for a month nothing is assumed: the month is reported as Missing.

Per month, before matching:
  1. Tie-out: the purchase register's GST must equal the net movement of the GST input ledgers on purchase / debit-note
     vouchers. A month that does not tie out is not reconciled (reported, nothing assumed).
  2. The GSTIN the 2B file belongs to must be the company's own GSTIN (as printed by Tally on its vouchers).
  4. Blocked credit u/s 17(5): bills marked the way the owner says (rules sheet: blocked_credit_marker) are kept out of
     recoverable ITC; GST booked as input credit on them is a finding.
  5. Journal / payment / other entries posted to the GST input ledgers are listed for review (reverse charge, ITC
     adjustments), not matched.
Findings (one per supplier and status): ITC at risk (in books, not in 2B), value / tax-head / GSTIN mismatches, ITC
marked not available in 2B (3), probable matches to confirm (3), ITC not taken (in 2B, not booked), supplier credit notes
not booked, invalid GSTIN in books, ITC booked on blocked credit. Severity and the smallest amount shown come from the
vendor-priority thresholds on the rules sheet (6).
"""
import glob, json, os, re
import pandas as pd

ID = "UC6"
WHY = "GST input credit at risk"
RISK = {"Missing in 2B — vendor not filed": ("at_risk", "Supplier has not filed GSTR-1"),
        "Missing in 2B — invoice not uploaded": ("at_risk", "Supplier filed but left this invoice out"),
        "Value mismatch": ("mismatch", "Amount in 2B differs from the bill"),
        "Tax head mismatch": ("mismatch", "IGST vs CGST/SGST differs (place of supply)"),
        "GSTIN mismatch": ("mismatch", "Reported against a different GSTIN of the same PAN"),
        "Invalid GSTIN in books": ("books", "Supplier GSTIN missing or invalid in Tally"),
        "Matched — ITC not available": ("not_available", "2B marks this ITC as not available"),
        "Probable match": ("review", "Invoice number differs slightly - confirm it is the same bill"),
        "In 2B only — ITC not available": ("review", "In 2B with ITC not available, not booked in Tally"),
        "In 2B only — not booked in Tally": ("unbooked", "In 2B but not booked in Tally (ITC not claimed)"),
        "Credit note not booked": ("unbooked", "Supplier credit note in 2B not booked in Tally")}
GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]\b")
PURCH = ("Purchase", "Debit Note")


def _docs_root():
    from common import ROOT
    return os.path.dirname(os.path.dirname(ROOT))


def files_2b(cid, own=(), notes=None):
    """{YYYY-MM: path} from the company's evidence/gstr2b folder and the GST Recon folder. When a month has more than one
    file, the one stating the company's own GSTIN (inside the file, else in its name) is used, then the newest; the
    choice is reported."""
    from common import cdir, company_alias, company_cfg
    roots = [cdir(cid, "evidence", "gstr2b")]
    for nm in {cid, company_alias(cid), (company_cfg(cid) or {}).get("tally_name", "")}:
        if nm: roots.append(os.path.join(_docs_root(), "GST Recon", nm))
    cand = {}
    for r in roots:
        for p in glob.glob(os.path.join(r, "*", "*")):
            m = os.path.basename(os.path.dirname(p)); b = os.path.basename(p).lower()
            if not re.fullmatch(r"\d{4}-\d{2}", m) or b.startswith(("books_from_tally", "gst_2b_recon", "~$")) or not b.endswith((".json", ".xlsx", ".xls")): continue
            cand.setdefault(m, []).append(p)
    out = {}
    for m, ps in cand.items():
        rank = lambda p: ((gstin_of_2b(p) in own) if own else bool(gstin_of_2b(p)), os.path.getmtime(p))
        best = max(ps, key=rank); out[m] = best
        if len(ps) > 1 and notes is not None:
            notes.append(f"{m}: {len(ps)} GSTR-2B files found - used {os.path.basename(best)}; remove the others to avoid confusion")
    return out


def gstin_of_2b(path):
    """The recipient GSTIN the 2B file belongs to ('' when the file does not say)."""
    try:
        if path.lower().endswith(".json"):
            raw = json.load(open(path, encoding="utf-8")); d = raw.get("data", raw)
            g = str(d.get("gstin") or raw.get("gstin") or "").strip().upper()
            if g: return g
            m = GSTIN_RE.search(os.path.basename(path).upper()); return m.group(0) if m else ""
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        for ws in wb.worksheets[:2]:
            for row in ws.iter_rows(min_row=1, max_row=15, values_only=True):
                for c in row:
                    m = GSTIN_RE.search(str(c or "").upper())
                    if m: return m.group(0)
    except Exception:
        pass
    m = GSTIN_RE.search(os.path.basename(path).upper())
    return m.group(0) if m else ""


def _month(D, month):
    v = D["live"]; return v[v["BASETYPE"].isin(PURCH) & (v["txn_date"].str[:7] == month)]


def blocked_keys(D, marker):
    """Voucher keys marked as blocked credit. marker: 'voucher_type=<name>; ledger=<name>' (any number), or 'none'."""
    keys, unsupported = set(), []
    for part in [p.strip() for p in str(marker or "").split(";") if p.strip()]:
        if part.lower() == "none": continue
        k, _, val = part.partition("="); k, val = k.strip().lower().replace(" ", "_"), val.strip()
        if not val: unsupported.append(part); continue
        if k == "voucher_type": keys |= set(D["live"].loc[D["live"]["VOUCHERTYPENAME"].str.lower() == val.lower(), "voucher_key"])
        elif k == "ledger": keys |= set(D["voucher_lines"].loc[D["voucher_lines"]["ledger"].str.lower() == val.lower(), "voucher_key"])
        else: unsupported.append(part)
    return keys, unsupported


def books(D, month, exclude=()):
    """Purchase register for one month in the engine's column layout (from the stored Tally data)."""
    from run_usecases import fnum
    v = _month(D, month); v = v[~v["voucher_key"].isin(set(exclude))]
    if v.empty: return pd.DataFrame()
    led = D["ledgers"].set_index("NAME") if "NAME" in D["ledgers"] else pd.DataFrame()
    led = led[~led.index.duplicated()] if not led.empty else led
    G = D["gst_lines"]; G = G[G["voucher_key"].isin(set(v["voucher_key"]))].copy()
    G["a"] = G["amount"].map(fnum).abs(); G["h"] = G.get("tax_head", "").astype(str).str.upper()
    tax = G.pivot_table(index="voucher_key", columns="h", values="a", aggfunc="sum").fillna(0)
    L = D["voucher_lines"]; L = L[L["voucher_key"].isin(set(v["voucher_key"]))].copy(); L["a"] = L["amount"].map(fnum).abs()
    gst_led = set(G["ledger"]); taxable = L[(L["is_party"] != "Yes") & ~L["ledger"].isin(gst_led)].groupby("voucher_key")["a"].sum()
    rows = []
    for r in v.itertuples():
        g = (r.PARTYGSTIN or "") if isinstance(r.PARTYGSTIN, str) else ""
        if not g and r.PARTYLEDGERNAME in led.index: g = str(led.loc[r.PARTYLEDGERNAME].get("PARTYGSTIN") or "")
        t = tax.loc[r.voucher_key] if r.voucher_key in tax.index else {}
        get = lambda k: float(sum(t.get(c, 0) for c in (t.index if hasattr(t, "index") else []) if k in c))
        rows.append({"gstin": g, "party_name": r.PARTYLEDGERNAME, "invoice_no": (r.REFERENCE if isinstance(r.REFERENCE, str) and r.REFERENCE else r.VOUCHERNUMBER),
                     "invoice_date": (r.REFERENCEDATE if isinstance(r.REFERENCEDATE, str) and r.REFERENCEDATE else r.txn_date),
                     "taxable": float(taxable.get(r.voucher_key, 0)), "igst": get("IGST"), "cgst": get("CGST"),
                     "sgst": get("SGST") + get("UTGST"), "cess": get("CESS"),
                     "doc_type": "CN" if r.BASETYPE == "Debit Note" else "INV", "voucher_no": r.VOUCHERNUMBER, "voucher_date": r.txn_date,
                     "voucher_key": r.voucher_key})
    return pd.DataFrame(rows)


def input_ledgers(D):
    """GST ledgers used on purchase-side vouchers (the company's input-credit ledgers, as Tally classifies them)."""
    G = D["gst_lines"]
    return set(G.loc[G["BASETYPE"].isin(PURCH), "ledger"]) if not G.empty and "BASETYPE" in G else set(G.get("ledger", []))


def tie_out(D, month, bk, tol):
    """Register GST (bills +, supplier credit notes -) vs net debit to the GST input ledgers on those vouchers."""
    from run_usecases import fnum
    if bk.empty: return True, 0.0, 0.0
    reg = float(((bk["igst"] + bk["cgst"] + bk["sgst"] + bk["cess"]) * bk["doc_type"].map(lambda t: -1 if t == "CN" else 1)).sum())
    L = D["voucher_lines"]; L = L[L["voucher_key"].isin(set(bk["voucher_key"])) & L["ledger"].isin(input_ledgers(D))]
    led = -float(L["amount"].map(fnum).sum())          # Tally: debit is negative
    return abs(reg - led) <= tol, round(reg, 2), round(led, 2)


def other_entries(D, month):
    """Entries on the GST input ledgers in the month that are not purchase / debit-note / sales vouchers (for review)."""
    from run_usecases import fnum
    L = D["L_live"]; L = L[L["ledger"].isin(input_ledgers(D)) & (L["txn_date"].astype(str).str[:7] == month)]
    L = L[~L["BASETYPE"].isin(PURCH + ("Sales", "Credit Note"))] if "BASETYPE" in L else L.iloc[0:0]
    return L.assign(amt=L["amount"].map(fnum))


def _ninv(x):
    return re.sub(r"[^A-Z0-9]", "", str(x or "").upper()).lstrip("0")

def _last_claim_date(d):
    """s.16(4): input credit for an invoice can be claimed up to 30 November after the end of its financial year."""
    d = pd.to_datetime(d, errors="coerce")
    if pd.isna(d): return None
    fy_end = d.year + (1 if d.month >= 4 else 0)
    return pd.Timestamp(fy_end, 11, 30)

def detect(D, F, ctx):
    import gst2b_recon as gr
    from common import cdir, inr, read_csv
    from run_usecases import fnum
    U = ctx.thresholds(ID); tol = float(U.get("tolerance_rs", 10)); win = int(U.get("date_window_days", 10))
    hi, med = float(U.get("priority_high_rs", 50000)), float(U.get("priority_medium_rs", 5000))
    sev = lambda a: "high" if a >= hi else "medium" if a >= med else "low"
    co = read_csv(cdir(ctx.cid, "data", "masters", "company.csv"))
    cv = lambda k: (str(co[k].iloc[0]).strip().upper() if not co.empty and k in co and isinstance(co[k].iloc[0], str) else "")
    own = {g for g in [cv("GSTREGISTRATIONNUMBER")] + cv("OTHER_GSTINS").split(";") if g}
    notes, done, empty = [], [], []
    # (0) s.16(2) second proviso / Rule 37: GST on supplier bills unpaid for more than 180 days must be reversed (independent of 2B)
    _itc_unpaid(D, F, U, sev, med, notes)
    _rcm_review(D, notes)
    if U.get("rcm_and_blocked_checks"):  # switched on per company (rules.yaml > UC6 > rcm_and_blocked_checks: true); off = UC6 as before
        _rcm_due(D, F, U)                # P2P-11 (enhancement): reverse charge not paid - runs with or without a 2B file
        _blocked_itc(D, F, U)            # P2P-11 (enhancement): credit taken on blocked items u/s 17(5)
    files = files_2b(ctx.cid, own, notes)
    if not files:
        F.status[f"{ID}_missing"] = {"count": 1, "what": "GSTR-2B file", "detail": "Missing: no GSTR-2B file yet - download it from the GST portal (Returns > GSTR-2B, JSON or Excel) and save it in Documents\\GST Recon\\<company>\\<YYYY-MM>\\ or companies\\<company>\\evidence\\gstr2b\\<YYYY-MM>\\"}
        if notes: F.status[f"{ID}_review"] = " · ".join(notes)
        return "Missing: GSTR-2B file (no month to reconcile yet)"
    marker = U.get("blocked_credit_marker")
    if marker in (None, ""):
        notes.append("Missing: how this company marks blocked credit u/s 17(5) (rules sheet: UC6 blocked_credit_marker) - blocked bills are not separated yet")
        bkeys, unsup = set(), []
    else:
        bkeys, unsup = blocked_keys(D, marker)
        if unsup: notes.append("Blocked-credit marker not usable on the stored data: " + "; ".join(unsup) + " (use voucher_type=<name> or ledger=<name>)")
    allR = []
    for m, p in sorted(files.items()):
        g2 = gstin_of_2b(p)
        if g2 and own and g2 not in own:
            notes.append(f"{m}: the GSTR-2B file is for GSTIN {g2}, not this company ({', '.join(sorted(own))}) - month not reconciled"); continue
        if not g2: notes.append(f"{m}: the GSTR-2B file does not state its GSTIN - not checked against the company")
        elif not own: notes.append(f"{m}: the company's own GSTIN is not in the stored data - 2B GSTIN not checked")
        allbk = books(D, m)
        if allbk.empty: empty.append(m); continue
        ok, reg, led = tie_out(D, m, allbk, tol)
        if not ok:
            notes.append(f"{m}: tie-out failed - purchase register GST ₹{inr(reg)} vs GST input ledgers ₹{inr(led)}; month not reconciled until it ties"); continue
        oe = other_entries(D, m)
        if len(oe):
            oe.to_csv(cdir(ctx.cid, "findings", "uc6", f"review_other_entries_{m}.csv"), index=False)
            notes.append(f"{m}: {len(oe)} journal / payment / other entries on the GST input ledgers (net ₹{inr(-oe['amt'].sum())}) listed for review (reverse charge, ITC adjustments)")
        blk = allbk[allbk["voucher_key"].isin(bkeys)]
        bk = allbk[~allbk["voucher_key"].isin(bkeys)]
        for (party), g in blk.groupby("party_name"):
            amt = float((g["igst"] + g["cgst"] + g["sgst"] + g["cess"]).sum())
            if amt <= 0: continue
            invs = ", ".join(g["invoice_no"].astype(str).head(8))
            rows = "|".join(f"{a}~~{t:.2f}~0.00~blocked credit u/s 17(5)" for a, t in zip(g["invoice_no"].astype(str), g["igst"] + g["cgst"] + g["sgst"] + g["cess"]))
            F.add(ID, f"{party}: ITC booked on blocked credit u/s 17(5) - ₹{inr(amt)} GST ({len(g)} doc{'s' if len(g) > 1 else ''}, {m})", amt, amt,
                  f"{ID}.blocked", "GST on a blocked-credit purchase is booked as input credit", f"{len(g)} document(s) in {m}: {invs}",
                  "Real-Tally", "Reverse the input credit on these bills", f"{ID}|{m}|{party}|blocked", severity=sev(amt), floor=med,
                  risk="leakage", party=str(party), vouchers=invs, extra=f"month={m};status=Blocked credit u/s 17(5);kind=blocked;rows={rows}")
        tmp = cdir(ctx.cid, "findings", "uc6", f"books_{m}.csv"); bk.drop(columns="voucher_key").to_csv(tmp, index=False)
        G2 = gr.load_2b_json(p) if p.lower().endswith(".json") else gr.load_2b_excel(p)
        R, B, G, order = gr.reconcile(G2, gr.load_books(tmp), tol, win)
        R.to_csv(cdir(ctx.cid, "findings", "uc6", f"recon_{m}.csv"), index=False)
        try:
            import gst2b_report
            gst2b_report.write_report(cdir(ctx.cid, "findings", "uc6", f"GST_2B_Recon_{m}.xlsx"), R, B, G, order,
                                      company=ctx.cid, period=m, tol=tol, high=hi, medium=med)
        except Exception as e:
            notes.append(f"{m}: Excel working paper not written ({e})")
        done.append(m)
        allR.append(R.assign(month=m))
    # Cross-month matching: a bill booked in one month and reported in another month's 2B is a timing difference, not a gap
    if allR:
        R = pd.concat(allR, ignore_index=True)
        miss = R[R["status"].astype(str).str.startswith("Missing in 2B")].copy(); only = R[R["status"] == "In 2B only — not booked in Tally"].copy()
        drop = set()
        if len(miss) and len(only):
            miss["k"] = miss["bk_inv"].map(_ninv); only["k"] = only["g_inv"].map(_ninv)
            for i, r in miss.iterrows():
                c = only[(only["gstin"] == r["gstin"]) & (only["k"] == r["k"]) & (only["month"] != r["month"]) & ~only.index.isin(drop)
                         & ((only["g_tax"] - r["bk_tax"]).abs() <= tol)]
                if len(c): drop |= {i, c.index[0]}
        if drop:
            notes.append(f"{len(drop) // 2} bill(s) matched across months (booked in one month, in another month's GSTR-2B) - timing only, not reported")
            R = R.drop(index=list(drop))
        R = R[R["status"].isin(RISK)]
        for (m, party, st), g in R.groupby(["month", "party", "status"]):
            kind, root = RISK[st]
            amt = float(g["g_tax"].abs().sum() if kind == "unbooked" or st.startswith("In 2B only") else
                        g["diff_tax"].abs().sum() if kind == "mismatch" else g["bk_tax"].abs().sum())
            # impact only where the credit is actually lost / unclaimed: supplier-not-filed items are 'at risk until filed'
            impact = 0.0 if kind in ("review", "at_risk") else amt
            invs = ", ".join(str(x) for x in (g["bk_inv"].where(g["bk_inv"].astype(str) != "", g["g_inv"])).head(8))
            last = ""
            if kind == "unbooked":
                ld = min((d for d in (_last_claim_date(x) for x in g["g_date"]) if d is not None), default=None)
                if ld is not None: last = f" · last date to claim u/s 16(4): {ld.date()}" + (" - PASSED" if ld < D["asof"] else "")
            note_ = (g["note"].astype(str) + (last if last else "")).str.replace(";", ",").str.replace("|", "/").str.replace("~", "-")
            rows = "|".join(f"{a}~{b}~{c:.2f}~{d:.2f}~{e}" for a, b, c, d, e in zip(g["bk_inv"].astype(str), g["g_inv"].astype(str), g["bk_tax"], g["g_tax"], note_))
            F.add(ID, f"{party}: {st} - ₹{inr(amt)} GST ({len(g)} doc{'s' if len(g) > 1 else ''}, {m})", amt, impact, f"{ID}.{kind}", root,
                  f"{len(g)} document(s) in {m}: {invs}{last}", "Real-Tally + GSTR-2B", g["action"].iloc[0], f"{ID}|{m}|{party}|{st}",
                  severity=sev(amt), floor=med, risk="leakage", party=str(party), vouchers=invs,
                  extra=f"month={m};status={st};kind={kind};impact_basis={'at risk until the supplier files' if kind == 'at_risk' else 'GST credit not available / not claimed'};rows={rows}")
    F.status[f"{ID}_kpi"] = {"months_reconciled": done, "months_without_purchases": empty}
    if notes: F.status[f"{ID}_review"] = " · ".join(notes)
    return "" if done else ("No month reconciled: " + " · ".join(notes) if notes else "No purchases in the months that have a GSTR-2B file")


def _itc_unpaid(D, F, U, sev, med, notes):
    """GST credit on supplier bills still unpaid more than itc_unpaid_days (default 180) after the invoice date."""
    from run_usecases import fnum
    from common import inr
    days = int(fnum(U.get("itc_unpaid_days", 180)) or 180)
    bp = D["bills_payable"]
    if bp.empty: return
    Bn = D["bill_allocations"]; Bn = Bn[(Bn["bill_type"] == "New Ref") & (Bn["BASETYPE"].isin(PURCH))]
    vk = {(r.ledger, str(r.bill_name)): r.voucher_key for r in Bn.itertuples()}
    G = D["gst_lines"]; gst = G.assign(a=G["amount"].map(fnum).abs()).groupby("voucher_key")["a"].sum() if not G.empty else pd.Series(dtype=float)
    tot = D["vouchers"].set_index("voucher_key")["total_debit"].map(fnum)
    x = bp.copy(); x["o"] = x["outstanding"].map(fnum); x["bd"] = pd.to_datetime(x["bill_date"], errors="coerce")
    x = x[(x["o"] > 0) & ((D["asof"] - x["bd"]).dt.days > days)]
    rows = []
    for r in x.itertuples():
        k = vk.get((r.party, str(r.bill_ref)))
        if not k or k not in gst.index or not tot.get(k): continue
        g = float(gst[k]) * min(1.0, r.o / float(tot[k]))
        if g > 0.5: rows.append((r.party, r.bill_ref, r.bill_date, r.o, g, int((D["asof"] - r.bd).days)))
    if not rows: return
    df = pd.DataFrame(rows, columns=["party", "bill", "date", "o", "g", "age"])
    for party, g in df.groupby("party"):
        amt = float(g["g"].sum())
        F.add(ID, f"{party}: GST credit ₹{inr(amt)} on bill(s) unpaid for more than {days} days - reverse u/s 16(2)", amt, amt, f"{ID}.unpaid_{days}d",
              f"Supplier not paid within {days} days of the invoice: the input credit must be added to output tax until paid (Rule 37)",
              f"{len(g)} bill(s), oldest {g['age'].max()} days; outstanding ₹{inr(g['o'].sum())}", "Real-Tally",
              "Pay the supplier, or reverse the credit in GSTR-3B (re-claim after payment)", f"{ID}|unpaid|{party}", severity=sev(amt), floor=med,
              risk="leakage", party=str(party), vouchers=", ".join(g["bill"].astype(str).head(8)),
              extra="month=;status=Unpaid > %d days;kind=unpaid;rows=" % days + "|".join(f"{b}~~{gg:.2f}~0.00~unpaid {a} days" for b, gg, a in zip(g["bill"], g["g"], g["age"])))


RCM_WORDS = re.compile(r"(freight|transport|cartage|gta|legal|advocate|lawyer|security|sponsorship|director|rent.*(residential|vehicle)|import of service)", re.I)

def _rcm_review(D, notes):
    """Reverse charge: lists RCM-marked vouchers and expense entries on typical RCM heads with no GST, for review."""
    from run_usecases import fnum
    from common import inr
    G = D["gst_lines"]
    rcm = G[G["is_rcm"].astype(str).str.lower().isin(["true", "yes", "1"])] if "is_rcm" in G else G.iloc[0:0]
    L = D["L_live"]; withgst = set(G["voucher_key"])
    heads = L[L["ledger"].map(lambda x: bool(RCM_WORDS.search(str(x)))) & ~L["voucher_key"].isin(withgst) & (L["a"] < 0) & ~L["pg"].isin(["Sundry Creditors", "Sundry Debtors", "Bank Accounts", "Cash-in-Hand"])]
    if len(rcm): notes.append(f"Reverse charge: {rcm['voucher_key'].nunique()} voucher(s) marked RCM in Tally - check the tax is paid in cash and the credit taken")
    if len(heads):
        by = heads.groupby("ledger")["a"].sum().abs().sort_values(ascending=False)
        notes.append("Reverse charge review: expenses on typical RCM heads with no GST booked - " + "; ".join(f"{k} ₹{inr(v)}" for k, v in by.head(6).items())
                     + " (check whether RCM applies)")


RCM_RULES_DEFAULT = [  # (pattern on the expense ledger / party, GST rate %, what) - notified reverse-charge services from unregistered or specified suppliers
    (r"freight|transport|roadways|cartage|carrier|gta|goods transport", 5, "goods transport agency (GTA)"),
    (r"legal|advocate|\badv\.|lawyer|counsel", 18, "legal services of an advocate"),
    (r"sitting fee|director.?s? fee", 18, "director's fees"), (r"sponsorship", 18, "sponsorship")]
BLOCKED_DEFAULT = [
    (r"motor ?vehicle|\bcar\b|innova|scorpio|sedan|suv", "motor vehicle for passengers - s.17(5)(a)"),
    (r"canteen|food|catering|caterer|beverage|meal|lunch", "food and beverages - s.17(5)(b)"),
    (r"club|gym|fitness|beauty|health insurance|life insurance|mediclaim", "membership / insurance for employees - s.17(5)(b)"),
    (r"\bgift|diwali gift", "gifts - s.17(5)(h)")]


def _rcm_due(D, F, U):
    """Expense entries on reverse-charge services from suppliers with no GSTIN, where no RCM tax entry is in the voucher."""
    from common import inr
    import pandas as pd
    rules = U.get("rcm_rules") or RCM_RULES_DEFAULT
    L = D["L_live"]; G = D["gst_lines"]
    led = D["ledgers"].drop_duplicates("NAME").set_index("NAME") if not D["ledgers"].empty else pd.DataFrame()
    rcm_v = set(L.loc[L["ledger"].str.contains(r"RCM|reverse charge", case=False, regex=True), "voucher_key"])
    if "is_rcm" in G: rcm_v |= set(G.loc[G["is_rcm"].astype(str).str.lower().isin(["true", "yes", "1"]), "voucher_key"])
    exp = L[L["pg"].isin(["Direct Expenses", "Indirect Expenses"]) & (L["a"] < 0)]
    out = {}
    for r in exp.itertuples():
        party = str(r.PARTYLEDGERNAME or "")
        if not party or party == "nan": continue
        g = str(led.loc[party].get("PARTYGSTIN", "") if party in led.index else "").strip()
        if g and g.lower() != "nan": continue                                 # registered supplier charges GST itself (forward charge)
        txt = f"{r.ledger} {party}"
        hit = next(((rx, rt, what) for rx, rt, what in rules if re.search(rx, txt, re.I)), None)
        if not hit or r.voucher_key in rcm_v: continue
        o = out.setdefault((party, hit[2]), {"rate": hit[1], "rows": [], "keys": []})
        o["rows"].append([r.txn_date, inr(-r.a), inr(-r.a * hit[1] / 100)]); o["keys"].append(r.voucher_key)
    for (party, what), o in out.items():
        taxable = sum(float(x[1].replace(",", "")) for x in o["rows"]); tax = taxable * o["rate"] / 100
        months = sorted({x[0][:7] for x in o["rows"]})
        F.add(ID, f"{party}: reverse charge not paid on {what} - ₹{inr(tax)} GST ({len(o['rows'])} bill(s), {months[0]} to {months[-1]})", tax, 0.0, "UC6.rcm_not_paid",
              "Reverse-charge service from a supplier without GSTIN; the recipient must pay the GST in cash", f"Taxable ₹{inr(taxable)} at {o['rate']}%; no RCM tax entry in these vouchers",
              "Real-Tally", "Book and pay the RCM GST (with interest); take the input credit where allowed", f"UC6|rcm|{party}|{what}", party=party, risk="control_violation",
              extra=f"kind=rcm;status=Reverse charge not paid;month={months[-1]};keys=" + "|".join(o["keys"][:12]) + ";rows=" + "|".join(f"{x[0]}~{what}~{x[1].replace(',', '')}~{x[2].replace(',', '')}~RCM {o['rate']}%" for x in o["rows"]))


def _blocked_itc(D, F, U):
    """Input GST taken in a voucher that debits a blocked item (s.17(5)), outside the company's own blocked-credit marker."""
    from common import inr
    pats = U.get("blocked_itc_patterns") or BLOCKED_DEFAULT
    L = D["L_live"]; inl = set(input_ledgers(D)) if callable(globals().get("input_ledgers")) else set()
    if not inl: inl = set(L.loc[L["ledger"].str.match(r"(?i)input\s+(c|s|i)gst"), "ledger"])
    gst = L[L["ledger"].isin(inl) & (L["a"] < 0)].groupby("voucher_key")["a"].sum().abs()
    narr = D["vouchers"].set_index("voucher_key")["NARRATION"].fillna("").astype(str)
    marker = U.get("blocked_credit_marker")
    bk = blocked_keys(D, marker)[0] if marker else set()
    deb = L[(L["a"] < 0) & ~L["ledger"].isin(inl) & ~L["pg"].isin(["Sundry Creditors", "Sundry Debtors", "Bank Accounts", "Cash-in-Hand", "Duties & Taxes"])]
    out = {}
    for r in deb.itertuples():
        if r.voucher_key not in gst.index or r.voucher_key in bk: continue
        txt = f"{r.ledger} {narr.get(r.voucher_key, '')}"
        hit = next((what for rx, what in pats if re.search(rx, txt, re.I)), None)
        if not hit: continue
        o = out.setdefault((r.ledger, hit), {"rows": [], "keys": set(), "party": str(r.PARTYLEDGERNAME or "")})
        if r.voucher_key in o["keys"]: continue
        o["keys"].add(r.voucher_key); o["rows"].append([r.txn_date, narr.get(r.voucher_key, "")[:60], gst[r.voucher_key]])
    for (ledger, what), o in out.items():
        itc = sum(x[2] for x in o["rows"]); months = sorted({x[0][:7] for x in o["rows"]})
        F.add(ID, f"Input credit taken on a blocked item ({what}): {ledger} - ₹{inr(itc)} ({len(o['rows'])} bill(s), {months[0]} to {months[-1]})", itc, itc, "UC6.blocked_itc",
              "GST credit is not allowed on this item; credit taken in the books", f"{len(o['rows'])} voucher(s) with input GST on {ledger}", "Real-Tally",
              "Reverse the credit (add it to the cost) and correct GSTR-3B", f"UC6|blocked|{ledger}|{what}", party=o["party"], risk="control_violation",
              extra=f"kind=blocked_itc;status=Blocked credit taken;month={months[-1]};keys=" + "|".join(list(o["keys"])[:12]) + ";rows=" + "|".join(f"{x[0]}~{x[1].replace('~', '-').replace('|', '/').replace(';', ',')}~{x[2]:.2f}~0~{what}" for x in o["rows"]))


def prepare(f, x):
    sub = x["sub"]; p = f.party; co = x["co"]; inr = x["inr"]
    rows = [r.split("~") for r in sub(f, "rows").split("|") if r]
    t = {"columns": ["Bill no. (Tally)", "Invoice no. (2B)", "GST in books ₹", "GST in 2B ₹", "Note"], "rows": [[a, b, inr(float(c)), inr(float(d)), e] for a, b, c, d, e in rows]}
    kind, st, m = sub(f, "kind"), sub(f, "status"), sub(f, "month")
    if kind in ("rcm", "blocked_itc"):
        hdr = ["Date", "Service", "Taxable ₹", "GST due ₹", "Note"] if kind == "rcm" else ["Date", "Narration", "Input GST taken ₹", "-", "Why blocked"]
        t = {"columns": hdr, "rows": [[a, b, inr(float(c)), (inr(float(d)) if kind == "rcm" else ""), e] for a, b, c, d, e in rows]}
        A = {"type": "gst_books_correction", "recipients": [x["role"](x["S"], "accountant")], "cc": [x["role"](x["S"], "finance_head"), x["role"](x["S"], "tax_manager")], "table": t,
             "subject": f"GST correction needed: {f.title.split(' - ')[0]}",
             "body": f"Hi,\n\n{f.title}.\n{{TABLE}}\n\n" + ("Please book the reverse-charge tax, pay it in cash with interest and take the credit where allowed." if kind == "rcm"
                     else "Please reverse this input credit (add it to the cost of the item) and correct it in the next GSTR-3B.") + f"\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
             "responses": ["Corrected in Tally / return", "Not applicable - reason recorded"], "after": "Task sent to the accountant", "followup_days": 10,
             "automation": "Needs a person to finish (entry in Tally and the return)", "closure": "The correcting entry is found in Tally, or the decision is recorded"}
        return A, [{"check": "Tally vouchers", "result": f.evidence_summary, "source": "Real-Tally"}], st
    checks = [{"check": "Purchase register (Tally)", "result": f"{len(rows)} document(s) for {m}", "source": "Real-Tally"},
              {"check": "GSTR-2B", "result": st, "source": "GSTR-2B" if kind != "blocked" else "Real-Tally"}]
    if kind in ("at_risk", "mismatch"):
        A = {"type": "gst_vendor_followup", "recipients": [x["party_rcpt"](x["C"], p)], "cc": [x["role"](x["S"], "accounts_payable")], "table": t,
             "subject": f"GST invoices not reflecting in our GSTR-2B ({m})",
             "body": f"Dear {p},\n\nThe invoices below are not reflecting correctly in our GSTR-2B for {m}:\n{{TABLE}}\n\nPlease file / amend them in your GSTR-1 so that the input credit reflects. Until then the GST portion of these bills is kept on hold.\n\nRegards,\nAccounts, {co}",
             "responses": ["Filed / amended by supplier", "Supplier disputes"], "after": "Follow-up sent; GST portion on hold in the payment schedule", "followup_days": 15,
             "automation": "Closes by itself when the invoice appears in a later GSTR-2B", "closure": "The invoice matches in a later GSTR-2B"}
    else:
        A = {"type": "gst_books_correction", "recipients": [x["role"](x["S"], "accountant")], "cc": [x["role"](x["S"], "finance_head")], "table": t,
             "subject": f"GST credit to check in Tally - {p} ({m})",
             "body": f"Hi,\n\n{st} for {p} ({m}):\n{{TABLE}}\n\nPlease check and book / correct these in Tally (or confirm they are not ours) before filing GSTR-3B.\nRecord the decision: {{RESPOND}}\n\nFinance, {co}",
             "responses": ["Booked / corrected in Tally", "No change needed"], "after": "Task sent to the accountant", "followup_days": 10,
             "automation": "Needs a person to finish (entry in Tally)", "closure": "The document matches in the next reconciliation, or the decision is recorded"}
    return A, checks, st
