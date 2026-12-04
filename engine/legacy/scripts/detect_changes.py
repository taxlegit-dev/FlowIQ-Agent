"""detect_changes.py - commits a validated staging fetch into data/ for one company.

* Upsert by stable key; classify new / modified / cancelled / suspected-deleted / unchanged.
* Earlier versions go to history/ (never overwritten). Missing records are soft-deleted, not removed.
* Transactions are written partitioned by voucher month: data/transactions/<FY>/<YYYY-MM>/.
* Point-in-time snapshots (bills, trial balance, stock) go to data/balances/<sync_date>/.
* Writes sync_log.csv, runs/<run_id>.json, changes_log.csv, census, sync_state.json, data_health.json.
If validation fails nothing is written to data/ and the watermark does not move.
Usage: python scripts/detect_changes.py <company_id> <staging_folder> [run_type]
"""
import glob, os, sys, traceback
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import (load_yaml, cdir, read_csv, write_csv, append_csv, read_json, write_json, now, fnum, h, log, TODAY, rules)
from normalize import normalize, validate, KEYS

TXN = ("vouchers", "voucher_lines", "bill_allocations", "inventory_lines", "gst_lines")
EXTRA = ("cost_centre_lines", "bank_allocations", "voucher_links", "budgets_tally")
MASTERS = ("groups", "ledgers", "stock_items", "voucher_types")

def load_current(cid):
    cur = {n: read_csv(cdir(cid, "data", "masters", f"{n}.csv")) for n in MASTERS}
    for n in TXN:
        parts = glob.glob(os.path.join(cdir(cid, "data", "transactions"), "*", "*", f"{n}.csv"))
        cur[n] = pd.concat([read_csv(p) for p in parts], ignore_index=True) if parts else pd.DataFrame()
    return cur

TALLY_PRIMARY = {"Bank Accounts", "Bank OD A/c", "Branch / Divisions", "Capital Account", "Cash-in-Hand", "Current Assets",
                 "Current Liabilities", "Deposits (Asset)", "Direct Expenses", "Direct Incomes", "Duties & Taxes", "Fixed Assets",
                 "Indirect Expenses", "Indirect Incomes", "Investments", "Loans & Advances (Asset)", "Loans (Liability)",
                 "Misc. Expenses (ASSET)", "Provisions", "Purchase Accounts", "Reserves & Surplus", "Sales Accounts",
                 "Secured Loans", "Stock-in-Hand", "Sundry Creditors", "Sundry Debtors", "Suspense A/c", "Unsecured Loans"}

def group_mapping(cid=None):
    """The company's own groups that behave as a Tally pre-defined group, from config/companies/<cid>/rules.yaml:
        group_mapping: {"SUNDRY DEBTOR": "Sundry Debtors"}
    e.g. members / flat owners kept under a custom group below Current Assets instead of Sundry Debtors. Keys match the group
    name case-insensitively; values must be a Tally pre-defined group. Empty (the default) = Tally's own grouping only."""
    if not cid: return {}
    try:
        from common import rules
        m = rules(cid).get("group_mapping") or {}
    except Exception:
        return {}
    return dict(m) if isinstance(m, dict) else {}

def primary_groups(groups, mapping=None):
    """Nearest Tally pre-defined group up the parent chain (same meaning as Tally's own 'primary group'). A group in the
    company's group_mapping counts as the Tally group it is mapped to (it and every group below it)."""
    par = dict(zip(groups.get("NAME", []), groups.get("PARENT", [])))
    mp = {}
    for k, v in (mapping or {}).items():                  # values must name a Tally pre-defined group (any case)
        v = next((t for t in TALLY_PRIMARY if t.lower() == str(v or "").strip().lower()), None)
        if k and v: mp[str(k).strip().lower()] = v
    def top(g, depth=0):
        if g and str(g).strip().lower() in mp: return mp[str(g).strip().lower()]
        if g in TALLY_PRIMARY or depth > 25 or not g: return g
        return top(par.get(g, ""), depth + 1) or g
    return {g: top(g) for g in set(par) | TALLY_PRIMARY}

def ledger_primary(ledgers, groups, cid=None, mapping=None):
    """Ledger -> primary group. Pass cid to apply that company's group_mapping (or pass the mapping itself)."""
    pg = primary_groups(groups, mapping if mapping is not None else group_mapping(cid))
    return {r["NAME"]: pg.get(r["PARENT"], r["PARENT"]) for _, r in ledgers.iterrows()}

def remap_trial_balance(tb, cid, ledgers=None, groups=None):
    """The trial balance is built on the PC with Tally's own grouping. When the company has a group_mapping, recompute
    primary_group from the masters so every screen and check sees the mapped groups. No mapping = returned unchanged."""
    mp = group_mapping(cid)
    if not mp or tb is None or getattr(tb, "empty", True) or "ledger" not in tb: return tb
    from common import cdir, read_csv
    led = ledgers if ledgers is not None else read_csv(cdir(cid, "data", "masters", "ledgers.csv"))
    grp = groups if groups is not None else read_csv(cdir(cid, "data", "masters", "groups.csv"))
    if led.empty or "NAME" not in led: return tb
    lp = ledger_primary(led, grp, mapping=mp)
    tb = tb.copy()
    tb["primary_group"] = [lp.get(l, g) for l, g in zip(tb["ledger"], tb.get("primary_group", pd.Series([""] * len(tb))))]
    return tb

def diff_table(name, new, old, key, run_id, fetch_complete=True, refetched=None, deleted=None):
    """Returns (merged_current_df, changes list, history rows, counts).
    refetched: voucher keys fetched again in this run - their old line / bill / stock rows that are not in the new fetch were
               replaced in Tally (e.g. a ledger changed on an edited voucher) and are retired.
    deleted:   voucher keys that are no longer in Tally (from the voucher list of a changes-only sync)."""
    counts = dict(new=0, modified=0, cancelled=0, suspected_deleted=0, unchanged=0, restored=0, replaced_rows=0)
    changes, hist = [], []
    stamp = now()
    new = new.copy()
    if new.empty and not old.empty: new = pd.DataFrame(columns=old.columns)     # nothing re-fetched for this table
    if old.empty:
        new["is_active"] = "True"; new["first_seen_sync"] = run_id; new["last_altered_sync_id"] = run_id
        new["deleted_detected_on"] = ""; new["deleted_detected_in_sync"] = ""
        counts["new"] = len(new)
        if name in ("vouchers",) or name in MASTERS:
            changes += [{"sync_run_id": run_id, "table": name, "key": k, "change": "new", "detected_at": stamp,
                         "txn_date": d, "alter_id": a, "changed_fields": ""}
                        for k, d, a in zip(new[key], new.get("txn_date", [""] * len(new)), new.get("source_alter_id", [""] * len(new)))][:50000]
        return new, changes, hist, counts
    o = old.set_index(key); n = new.set_index(key)
    common_k = n.index.intersection(o.index)
    new_k = n.index.difference(o.index); gone_k = o.index.difference(n.index)
    mod = common_k[(n.loc[common_k, "record_hash"] != o.loc[common_k, "record_hash"]).values] if len(common_k) else common_k
    _meta = {"record_hash", "sync_run_id", "extracted_at", "last_altered_sync_id", "first_seen_sync", "is_active",
             "deleted_detected_on", "deleted_detected_in_sync", "company_id", "source", "source_alter_id", "ALTERID", "ALTEREDON"}
    _newcols = [c for c in n.columns if c not in o.columns and c not in _meta]
    if _newcols and len(mod) and name != "vouchers":     # the fetch gained a column (e.g. GST duty head): not a change by itself
        _sh = [c for c in n.columns if c in o.columns and c not in _meta]
        _a = n.loc[mod, _sh].astype(str).agg("|".join, axis=1); _b = o.loc[mod, _sh].astype(str).agg("|".join, axis=1)
        mod = mod[(_a != _b).values]
    counts["new"], counts["modified"] = len(new_k), len(mod)
    counts["unchanged"] = len(common_k) - len(mod)
    keep_cols = [c for c in ("first_seen_sync",) if c in o.columns]
    n["first_seen_sync"] = run_id
    if len(common_k): n.loc[common_k, "first_seen_sync"] = o.loc[common_k, "first_seen_sync"].values if "first_seen_sync" in o else run_id
    n["last_altered_sync_id"] = o["last_altered_sync_id"].reindex(n.index).fillna(run_id) if "last_altered_sync_id" in o else run_id
    n.loc[mod, "last_altered_sync_id"] = run_id; n.loc[new_k, "last_altered_sync_id"] = run_id
    n["is_active"] = "True"; n["deleted_detected_on"] = ""; n["deleted_detected_in_sync"] = ""
    for k in mod:
        before, after = o.loc[k], n.loc[k]
        fields = [c for c in n.columns if c in o.columns and c not in ("record_hash", "sync_run_id", "extracted_at",
                  "last_altered_sync_id", "first_seen_sync", "is_active") and str(before[c]) != str(after[c])]
        kind = "cancelled" if (name == "vouchers" and str(after.get("ISCANCELLED")) == "Yes" and str(before.get("ISCANCELLED")) != "Yes") else "modified"
        if kind == "cancelled": counts["cancelled"] += 1; counts["modified"] -= 1
        if name == "vouchers" or name in MASTERS:
            changes.append({"sync_run_id": run_id, "table": name, "key": k, "change": kind, "detected_at": stamp,
                            "txn_date": after.get("txn_date", ""), "alter_id": after.get("source_alter_id", ""),
                            "changed_fields": "; ".join(f"{c}: {str(before[c])[:60]} -> {str(after[c])[:60]}" for c in fields[:8])})
        hist.append(dict(before.to_dict(), **{key: k, "superseded_in_sync": run_id, "superseded_at": stamp}))
    if name in ("vouchers",) or name in MASTERS:
        for k in new_k:
            changes.append({"sync_run_id": run_id, "table": name, "key": k, "change": "new", "detected_at": stamp,
                            "txn_date": n.loc[k].get("txn_date", ""), "alter_id": n.loc[k].get("source_alter_id", ""), "changed_fields": ""})
    gone = o.loc[gone_k].copy()
    vk = pd.Series(gone.index, index=gone.index) if name == "vouchers" else (gone["voucher_key"] if "voucher_key" in gone else pd.Series("", index=gone.index))
    sel = pd.Series(bool(fetch_complete), index=gone.index)
    if deleted: sel |= vk.isin(deleted)
    if refetched and name != "vouchers" and name not in MASTERS:
        rep_ = vk.isin(refetched) & ~sel
        counts["replaced_rows"] = int((rep_ & (gone["is_active"].astype(str) != "False" if "is_active" in gone else True)).sum())
        sel |= rep_
    if len(gone) and sel.any():
        act = gone["is_active"].astype(str) != "False" if "is_active" in gone else pd.Series(True, index=gone.index)
        newly = act & sel
        gone.loc[newly, "is_active"] = "False"
        gone.loc[newly, "deleted_detected_on"] = TODAY.isoformat(); gone.loc[newly, "deleted_detected_in_sync"] = run_id
        counts["suspected_deleted"] = int(newly.sum())
        if name == "vouchers" or name in MASTERS:
            for k in gone.index[newly]:
                changes.append({"sync_run_id": run_id, "table": name, "key": k, "change": "suspected_deleted",
                                "detected_at": stamp, "txn_date": gone.loc[k].get("txn_date", ""), "alter_id": gone.loc[k].get("source_alter_id", ""),
                                "changed_fields": ""})
    merged = pd.concat([n, gone]).reset_index().rename(columns={"index": key})
    return merged, changes, hist, counts

def census(v):
    if v.empty: return pd.DataFrame()
    a = v[v["is_active"].astype(str) != "False"].copy()
    a["dr"] = a["total_debit"].map(fnum)
    return (a.groupby(["period", "VOUCHERTYPENAME"]).agg(count=("voucher_key", "size"), total_debit=("dr", "sum"))
             .round(2).reset_index())

def balances(cid, cur, tables, sync_date):
    """Point-in-time snapshot (not incremental): bills receivable/payable, trial balance, stock summary."""
    out = cdir(cid, "data", "balances", sync_date)
    lp = ledger_primary(cur["ledgers"], cur["groups"], cid)
    v = cur["vouchers"]; live = v[(v["is_active"].astype(str) != "False") & (v["ISCANCELLED"] != "Yes") & (v["ISOPTIONAL"] != "Yes")]
    livek = set(live["voucher_key"])
    latest_entry = live["txn_date"].max() if not live.empty else ""
    from common import reporting_date
    asof = reporting_date(cid, latest_entry or None, sync_date).date().isoformat()   # one reporting date (default: the date Tally was read)
    # --- trial balance: master opening + voucher movements
    # Ledger OPENINGBALANCE from Tally = opening at the start of Tally's CURRENT period (FY of the latest voucher),
    # so the trial balance = that opening + movements dated on/after that period start.
    from common import fy_of
    # Tally's current period = the FY containing today (verified on a real company: master opening = closing after the last voucher,
    # entries stopped Jul-2024 while the current period is later). Using the latest voucher's FY double-counted that year.
    from common import TODAY
    cps = fy_of(max(asof or "", TODAY.isoformat()))[2:6] + "-04-01"
    L = cur["voucher_lines"]; L = L[L["voucher_key"].isin(livek) & (L["txn_date"] >= cps)]
    mv = L.assign(a=L["amount"].map(fnum)).groupby("ledger")["a"].agg(
        dr=lambda s: -s[s < 0].sum(), cr=lambda s: s[s > 0].sum())
    led = cur["ledgers"][["NAME", "PARENT", "OPENINGBALANCE"]].copy()
    led["opening"] = led["OPENINGBALANCE"].map(fnum)
    tb = led.set_index("NAME").join(mv, how="outer").fillna({"opening": 0, "dr": 0, "cr": 0}).reset_index().rename(columns={"index": "ledger", "NAME": "ledger"})
    tb["closing"] = tb["opening"] - tb["dr"] + tb["cr"]          # Tally sign: negative = debit
    tb["primary_group"] = tb["ledger"].map(lp).fillna("")
    tb["period_from"] = cps; tb["as_on"] = asof
    write_csv(tb[["ledger", "PARENT", "primary_group", "opening", "dr", "cr", "closing", "period_from", "as_on"]].round(2), os.path.join(out, "trial_balance.csv"))
    # --- bills outstanding: Tally Bill collection if fetched, else derived from bill allocations
    bills = tables.get("bills", pd.DataFrame())
    if not bills.empty and "CLOSINGBALANCE" in bills:
        b = bills.rename(columns={"NAME": "bill_ref", "PARENT": "party"}).copy()
        b["pending"] = b["CLOSINGBALANCE"].map(fnum); b["bill_date"] = b["BILLDATE"].map(lambda x: str(pd.to_datetime(x, format="%Y%m%d", errors="coerce").date()) if x else "")
        b["credit_days_raw"] = b.get("BILLCREDITPERIOD", ""); b["due_date_raw"] = b.get("BILLDUEDATE", ""); b["source"] = "TALLY_BILLS"
    else:
        B = cur["bill_allocations"]; B = B[B["voucher_key"].isin(livek)].copy(); B["a"] = B["amount"].map(fnum)
        g = B.groupby(["ledger", "bill_name"])
        b = g.agg(pending=("a", "sum"), bill_date=("txn_date", "min"), credit_days_raw=("credit_period", "first")).reset_index()
        b = b.rename(columns={"ledger": "party", "bill_name": "bill_ref"}); b["source"] = "DERIVED_FROM_VOUCHERS"; b["due_date_raw"] = ""
    b["primary_group"] = b["party"].map(lp).fillna("")
    b = b[b["pending"].abs() > 0.5]
    _u = rules(cid)["global"].get("fallback_credit_days_customers")
    user_days = int(_u) if str(_u or "").strip().isdigit() else None
    # The party's Default Credit Period from its Tally ledger: Tally itself applies it when a bill's own credit period is blank.
    L0 = cur["ledgers"]
    ledcp = dict(zip(L0["NAME"], L0["BILLCREDITPERIOD"])) if "BILLCREDITPERIOD" in L0 else {}
    def due(r):
        # Order: the bill's due date / credit period in Tally -> the party ledger's default credit period in Tally ->
        # the user's own rules-sheet value -> "Missing: credit terms not in Tally" (no built-in default, general data rule).
        import re
        bd = pd.to_datetime(r["bill_date"], errors="coerce")
        dd = pd.to_datetime(r.get("due_date_raw") or None, errors="coerce", dayfirst=True)
        if pd.notna(dd): return dd.date().isoformat(), "tally_due_date"
        m = re.search(r"(\d+)\s*Day", str(r.get("credit_days_raw", "")), re.I)
        if m and pd.notna(bd): return (bd + pd.Timedelta(days=int(m.group(1)))).date().isoformat(), "tally_credit_period"
        m = re.search(r"(\d+)\s*Day", str(ledcp.get(r["party"], "") or ""), re.I)
        if m and pd.notna(bd): return (bd + pd.Timedelta(days=int(m.group(1)))).date().isoformat(), "tally_ledger_credit_period"
        if user_days is not None and pd.notna(bd):   # the user's own value from the rules sheet (never a built-in default)
            return (bd + pd.Timedelta(days=user_days)).date().isoformat(), "user_rules_sheet"
        return "", "missing_credit_terms"
    if not b.empty:
        dd = b.apply(due, axis=1, result_type="expand"); b["due_date"], b["due_basis"] = dd[0], dd[1]
        b["overdue_days"] = (pd.Timestamp(asof) - pd.to_datetime(b["due_date"], errors="coerce")).dt.days.clip(lower=0)   # NaN = Missing, never 0 or 60
        b["as_on"] = asof
    rec = b[b["primary_group"] == "Sundry Debtors"].copy(); rec["outstanding"] = -rec["pending"]
    pay = b[b["primary_group"] == "Sundry Creditors"].copy(); pay["outstanding"] = pay["pending"]
    cols = ["party", "bill_ref", "bill_date", "due_date", "due_basis", "overdue_days", "outstanding", "source", "as_on"]
    write_csv(rec[cols].round(2) if not rec.empty else pd.DataFrame(columns=cols), os.path.join(out, "bills_receivable.csv"))
    write_csv(pay[cols].round(2) if not pay.empty else pd.DataFrame(columns=cols), os.path.join(out, "bills_payable.csv"))
    # --- stock summary: opening (master) + inward - outward; last movement date
    si = cur["stock_items"]; I = cur["inventory_lines"]
    I = I[I["voucher_key"].isin(livek)].copy() if "voucher_key" in I else I     # services-only companies have no inventory lines
    if not si.empty and "voucher_key" in I:
        # Orders do not move stock; a bill linked to a receipt / delivery note (Tracking No.) does not move it again - the note did.
        if "BASETYPE" in I:
            I = I[~I["BASETYPE"].isin(["Purchase Order", "Sales Order"])]
            vv = cur["vouchers"]; notes = set(vv.loc[vv["BASETYPE"].isin(["Receipt Note", "Delivery Note"]), "VOUCHERNUMBER"].astype(str)) if "BASETYPE" in vv else set()
            tr = I["tracking_no"].fillna("").astype(str).str.strip() if "tracking_no" in I else pd.Series("", index=I.index)
            I = I[~(I["BASETYPE"].isin(["Purchase", "Sales", "Debit Note", "Credit Note"]) & tr.isin(notes))]
        I["q"] = I["actual_qty"].map(fnum); I["inward"] = I["is_inward"].eq("Yes")
        I["sq"] = I["q"].where(I["inward"], -I["q"].abs())
        mvq = I.groupby("item").agg(net_qty=("sq", "sum"), last_move=("txn_date", "max"),
                                    out_qty_90=("q", lambda s: 0.0), value_in=("amount", lambda s: s.map(fnum).abs().sum()))
        last_out = I[~I["inward"]].groupby("item")["txn_date"].max()
        recent = I[(~I["inward"]) & (pd.to_datetime(I["txn_date"]) >= pd.Timestamp(asof) - pd.Timedelta(days=90))].groupby("item")["q"].sum().abs()
        s = si[["NAME", "PARENT", "BASEUNITS", "OPENINGBALANCE", "OPENINGVALUE", "OPENINGRATE"]].copy() if "OPENINGVALUE" in si else si[["NAME", "PARENT"]].copy()
        s["opening_qty"] = s.get("OPENINGBALANCE", "").map(lambda x: fnum(str(x).split(" ")[0]))
        s["opening_value"] = s.get("OPENINGVALUE", "").map(fnum).abs()
        s = s.set_index("NAME").join(mvq).reset_index().rename(columns={"NAME": "item", "index": "item"})
        s["closing_qty"] = s["opening_qty"] + s["net_qty"].fillna(0)
        s["rate"] = (s["opening_value"] / s["opening_qty"].replace(0, pd.NA)).fillna(0)
        s["closing_value_est"] = (s["closing_qty"].clip(lower=0) * s["rate"]).round(2)
        s["last_outward"] = s["item"].map(last_out).fillna(""); s["out_qty_90d"] = s["item"].map(recent).fillna(0)
        s["as_on"] = asof
        write_csv(s.drop(columns=["out_qty_90", "value_in"], errors="ignore"), os.path.join(out, "stock_summary.csv"))
    return asof

def data_health(cid, cur, sync_date, run, prev_counts, notavail):
    d = os.path.join(cdir(cid, "data", "balances", sync_date))
    tb = read_csv(os.path.join(d, "trial_balance.csv")); rec = read_csv(os.path.join(d, "bills_receivable.csv")); pay = read_csv(os.path.join(d, "bills_payable.csv"))
    checks = []
    def add(name, ok, detail, impact="", weight=10):
        ok = None if ok is None else bool(ok)
        checks.append({"check": name, "status": "PASS" if ok is True else ("WARN" if ok is None else "FAIL"), "detail": detail, "impact": impact, "weight": weight})
    add("tally_reachable_last_sync", run["status"] in ("SUCCESS", "PARTIAL"), f"last sync {run['finished_at']} ({run['status']})", "All findings", 15)
    v = cur["vouchers"]; act = v[v["is_active"].astype(str) != "False"]
    for t_, c in (("vouchers", len(act)), ("ledgers", len(cur["ledgers"]))):
        p = prev_counts.get(t_, 0)
        add(f"row_count_{t_}", (c > 0) and not (p and c < 0.9 * p), f"{c} now vs {p} previous" if p else f"{c} now (first count)", "Completeness", 10)
    tot = tb["closing"].map(fnum).sum() if not tb.empty else 0
    tb_dr = tb["dr"].map(fnum).sum() if not tb.empty else 0; tb_cr = tb["cr"].map(fnum).sum() if not tb.empty else 0
    add("trial_balance_dr_equals_cr", abs(tb_dr - tb_cr) < 1, f"period Dr {tb_dr:,.0f} vs Cr {tb_cr:,.0f}", "All ₹ figures", 15)
    add("trial_balance_closing_nets", None if abs(tot) > 1 else True, f"net closing {tot:,.0f} (non-zero = opening difference / closing stock not in books)", "Balance sheet", 5)
    tol = rules(cid)["global"].get("bill_tie_tolerance_pct", 1)
    for nm, df, grp, sign in (("receivables", rec, "Sundry Debtors", -1), ("payables", pay, "Sundry Creditors", 1)):
        ctrl = sign * float(tb[tb["primary_group"] == grp]["closing"].map(fnum).sum() or 0) if not tb.empty else 0.0   # float(): an empty
        bw = float(df["outstanding"].map(fnum).sum() or 0) if not df.empty else 0.0                                      # text column sums to 
        ok = abs(bw - ctrl) <= max(1000, abs(ctrl) * tol / 100)
        add(f"billwise_{nm}_tie_to_control", ok if ok else None, f"bill-wise {bw:,.0f} vs ledger control {ctrl:,.0f} (diff {bw-ctrl:,.0f})", f"UC1-5 {nm}", 10)
    L = cur["voucher_lines"]; B = cur["bill_allocations"]
    led = cur["ledgers"]; party_ledgers = set(led[led["ISBILLWISEON"] == "Yes"]["NAME"]) if "ISBILLWISEON" in led else set()
    pl = L[L["ledger"].isin(party_ledgers)]
    nob = pl[~pl["voucher_key"].isin(set(B["voucher_key"]))] if not B.empty else pl
    add("party_lines_with_bill_allocation", len(nob) < 0.05 * max(1, len(pl)) or None, f"{len(nob)} of {len(pl)} bill-wise party lines have no bill allocation", "Ageing accuracy", 10)
    lp = ledger_primary(led, cur["groups"], cid)
    parties = led[led["NAME"].map(lp).isin(["Sundry Debtors", "Sundry Creditors"])]
    nogst = parties[(parties.get("PARTYGSTIN", "") == "")]
    add("party_ledgers_missing_gstin", None if len(nogst) else True, f"{len(nogst)} of {len(parties)} party ledgers have no GSTIN (exporters/URD may be valid)", "UC6, UC13", 5)
    nocred = parties[(parties.get("BILLCREDITPERIOD", "") == "")]
    add("party_ledgers_missing_credit_terms", None if len(nocred) else True, (f"Missing: {len(nocred)} of {len(parties)} party ledgers have no credit period in Tally - their bills are not checked for overdue or early payment until the terms are provided" if len(nocred) else f"All {len(parties)} party ledgers have a credit period in Tally"), "UC1, UC5 due dates", 5)
    fut = act[act["txn_date"] > TODAY.isoformat()]
    add("no_future_dated_vouchers", fut.empty, f"{len(fut)} future-dated", "Period accuracy", 5)
    ss = read_csv(os.path.join(d, "stock_summary.csv"))
    neg = ss[ss["closing_qty"].map(fnum) < -0.001] if not ss.empty else ss
    add("no_negative_stock", None if len(neg) else True, f"{len(neg)} items with negative computed stock", "UC14", 5)
    for ds, flds in (notavail or {}).items():
        add(f"not_available_{ds}", None, "NOT_AVAILABLE: " + ", ".join(flds), "Rules marked limited", 0)
    tw = sum(c["weight"] for c in checks) or 1
    score = round(100 * sum(c["weight"] * (1 if c["status"] == "PASS" else 0.5 if c["status"] == "WARN" else 0) for c in checks) / tw)
    hlt = {"company_id": cid, "as_of": now(), "sync_date": sync_date, "score": score, "checks": checks,
           "last_successful_sync": run["finished_at"] if run["status"] != "FAILED" else read_json(cdir(cid, "state", "data_health.json")).get("last_successful_sync", ""),
           "not_available": notavail or {}}
    write_json(cdir(cid, "state", "data_health.json"), hlt)
    return hlt

def deletions(cid, cur, tables, man, refetched, state):
    """Changes-only sync: vouchers in the store but no longer in Tally's voucher list are deleted. Safety: a list that is
    incomplete, or that would delete an unusually large number, is not applied - the next fetch is a full one instead.
    Also notes vouchers whose AlterID moved but which were not fetched (then the next fetch is full)."""
    inc = man.get("incremental") or {}; note = {}
    idx = read_csv(os.path.join(man.get("_stage", ""), "voucher_index.csv")) if man.get("_stage") else pd.DataFrame()
    v = cur.get("vouchers", pd.DataFrame())
    if idx.empty or v.empty:
        note["deletion_check"] = "not run this time" if idx.empty else "nothing stored yet"; return set(), note
    lo = f"{man['from'][:4]}-{man['from'][4:6]}-{man['from'][6:]}" if man.get("from") else ""
    hi = f"{man['to'][:4]}-{man['to'][4:6]}-{man['to'][6:]}" if man.get("to") else "9999"
    act = v[(v["is_active"].astype(str) != "False") & (v["txn_date"].astype(str) >= lo) & (v["txn_date"].astype(str) <= hi)]
    in_tally = set(idx["voucher_key"]) | refetched
    gone = set(act["voucher_key"]) - in_tally
    stored_alter = dict(zip(v["voucher_key"], pd.to_numeric(v["source_alter_id"], errors="coerce").fillna(0)))
    ia = pd.to_numeric(idx["ALTERID"], errors="coerce").fillna(0)
    missed = [k for k, a in zip(idx["voucher_key"], ia) if k not in refetched and (k not in stored_alter or a > stored_alter[k])]
    note.update(vouchers_in_tally=len(idx), deleted_found=len(gone), changed_not_fetched=len(missed))
    if not inc.get("index_complete"):
        note.update(deletion_check="voucher list incomplete - not applied", next_fetch="full", reason="the voucher list did not match the changed vouchers")
        return set(), note
    cap = max(50, int(0.05 * len(act)))
    if len(gone) > cap:
        note.update(deletion_check=f"{len(gone)} deletions is unusually many (limit {cap}) - not applied", next_fetch="full",
                    reason=f"{len(gone)} vouchers missing from Tally's list: confirming with a full fetch")
        return set(), note
    if missed:
        note.update(next_fetch="full", reason=f"{len(missed)} voucher(s) changed in Tally but were not fetched")
    note["deletion_check"] = f"{len(gone)} deleted in Tally"
    return gone, note

def commit(cid, stage, run_type="daily"):
    run_id = os.path.basename(stage.rstrip("/\\"))
    started = now()
    run = {"run_id": run_id, "run_type": run_type, "company": cid, "started_at": started, "status": "FAILED", "errors": [], "retries": 0}
    state = read_json(cdir(cid, "state", "sync_state.json"))
    try:
        tables, man = normalize(stage)
        man["_stage"] = stage
        run["source"] = man.get("source", "")
        if man.get("status") == "FAILED": raise RuntimeError("fetch FAILED: " + "; ".join(e["error"] for e in man.get("errors", [])))
        inc = man.get("incremental") or {}
        changes_only = inc.get("mode") == "changes_only"
        val = validate(tables)
        if changes_only:            # a changes-only sync may bring no vouchers at all (nothing was entered or edited)
            val = [(c, "PASS" if (s == "FAIL" and c.endswith("_present") and c.split("_present")[0] in TXN) else s, d + (" (changes-only sync)" if s == "FAIL" and c.endswith("_present") else ""))
                   for c, s, d in val]
        run["validation"] = val
        if any(s == "FAIL" for _, s, _ in val): raise RuntimeError("validation failed: " + "; ".join(f"{c} {d}" for c, s, d in val if s == "FAIL"))
        cur = load_current(cid)
        all_changes, totals = [], {}
        merged = {}
        refetched = set(tables["vouchers"]["voucher_key"]) if not tables.get("vouchers", pd.DataFrame()).empty else set()
        deleted, inc_note = deletions(cid, cur, tables, man, refetched, state) if changes_only else (set(), {})
        run["incremental"] = dict(inc, **inc_note) if changes_only else {"mode": "full_history"}
        vchk_complete = run_type in ("full", "month_end", "targeted_refetch") or bool(man.get("vouchers_complete"))
        for n in MASTERS + TXN:
            txn_touch = n in TXN and (refetched or deleted) and not cur.get(n, pd.DataFrame()).empty
            if (n not in tables or tables[n] is None or tables[n].empty) and not txn_touch: merged[n] = cur.get(n, pd.DataFrame()); continue
            m, ch, hist, cnt = diff_table(n, tables.get(n, pd.DataFrame()), cur[n], KEYS[n], run_id,
                                          fetch_complete=(run_type in ("full", "month_end", "targeted_refetch")) or (n in TXN and vchk_complete),
                                          refetched=refetched if n in TXN else None, deleted=deleted if n in TXN else None)
            merged[n] = m; totals[n] = cnt; all_changes += ch
            if hist:
                append_csv(cdir(cid, "history", "voucher_revisions.csv" if n == "vouchers" else f"{n}_history.csv" if n in TXN else "masters_history.csv"),
                           [dict(r, table=n) for r in hist])
            dups = int(m[KEYS[n]].duplicated().sum())
            if dups: raise RuntimeError(f"{n}: {dups} duplicate keys after merge - commit aborted")
        # write (only after every table validated)
        rows = 0
        for n in MASTERS: rows += write_csv(merged[n], cdir(cid, "data", "masters", f"{n}.csv"))
        for n in TXN:
            df = merged[n]
            if df.empty: continue
            for (fy, per), part in df.groupby(["fy", "period"]):
                rows += write_csv(part, cdir(cid, "data", "transactions", fy or "NOFY", per or "NODATE", f"{n}.csv"))
        if not tables["company"].empty: write_csv(tables["company"], cdir(cid, "data", "masters", "company.csv"))
        if not tables.get("bills", pd.DataFrame()).empty: write_csv(tables["bills"], cdir(cid, "data", "masters", "bills_raw_latest.csv"))
        _pl = os.path.join(stage, "price_lists.csv")
        if os.path.exists(_pl): write_csv(read_csv(_pl), cdir(cid, "data", "masters", "price_lists.csv"))
        try:                                             # optional masters (cost centres, godowns, units ...) as fetched, latest copy
            _req = load_yaml("data_requirements.yaml").get("datasets", {})
            for _n, _sp in _req.items():
                _f = os.path.join(stage, f"{_n}.csv")
                if _sp.get("optional") and _sp.get("kind") == "collection" and os.path.exists(_f):
                    write_csv(read_csv(_f), cdir(cid, "data", "masters", f"{_n}.csv"))
        except Exception as _e: print(f"  optional masters not stored: {_e}")
        # Universal-connector extras (rebuilt in full from the Tally mirror on every sync, so the latest copy is complete):
        # cost-centre splits, bank allocations (incl. bank-reconciliation date), order / delivery-note links, and the registers
        # built from Tally (BOM, reorder levels, MSME suppliers, budgets) that the use cases read before asking for a document.
        for _f in glob.glob(os.path.join(stage, "*.csv")):
            _n = os.path.basename(_f)[:-4]
            if _n in EXTRA or _n.startswith("register_"):
                try: write_csv(read_csv(_f), cdir(cid, "data", "extra", f"{_n}.csv"))
                except Exception as _e: print(f"  {_n} not stored: {_e}")
        vt_ = merged["vouchers"].set_index("voucher_key") if not merged["vouchers"].empty else pd.DataFrame()
        lp_ = ledger_primary(merged["ledgers"], merged["groups"], cid)
        ch_keys = {c["key"] for c in all_changes if c["table"] == "vouchers"}
        Lc = merged["voucher_lines"]; Lc = Lc[Lc["voucher_key"].isin(ch_keys)] if not Lc.empty else Lc
        cp = (Lc[~Lc["ledger"].map(lp_).isin(["Bank Accounts", "Cash-in-Hand", "Duties & Taxes"])].groupby("voucher_key")["ledger"].first()
              if not Lc.empty else pd.Series(dtype=str))
        mname = {}
        for n_ in MASTERS:
            if not merged[n_].empty and "master_key" in merged[n_]: mname.update(dict(zip(merged[n_]["master_key"], merged[n_]["NAME"])))
        for c in all_changes:
            c["run_type"] = run_type
            if c["table"] in MASTERS: c["party"] = mname.get(c["key"], "")
            if c["table"] == "vouchers" and not vt_.empty and c["key"] in vt_.index:
                r = vt_.loc[c["key"]]
                pn = r.get("PARTYLEDGERNAME", "")
                if not pn or lp_.get(pn) in ("Bank Accounts", "Cash-in-Hand"): pn = cp.get(c["key"], pn)
                c.update(party=pn, voucher_type=r.get("VOUCHERTYPENAME", ""), base_type=r.get("BASETYPE", ""),
                         voucher_no=r.get("VOUCHERNUMBER", ""), amount=r.get("total_debit", ""))
        cols = ["sync_run_id", "run_type", "table", "key", "change", "detected_at", "txn_date", "alter_id", "party", "voucher_type",
                "base_type", "voucher_no", "amount", "changed_fields"]
        clp = cdir(cid, "sync", "changes_log.csv"); old_cl = read_csv(clp)
        if not old_cl.empty and list(old_cl.columns) != cols:            # upgrade the header once (keeps all rows)
            write_csv(old_cl.reindex(columns=cols), clp)
        append_csv(clp, all_changes, cols)
        # census: compare by month with previous
        cen = census(merged["vouchers"]); prev_cen = read_csv(cdir(cid, "state", "census.csv"))
        changed_months = []
        if not prev_cen.empty and not cen.empty:
            a = cen.groupby("period").agg(c=("count", "sum"), d=("total_debit", "sum"))
            b = prev_cen.assign(count=prev_cen["count"].map(fnum), total_debit=prev_cen["total_debit"].map(fnum)).groupby("period").agg(c=("count", "sum"), d=("total_debit", "sum"))
            j = a.join(b, rsuffix="_prev", how="outer").fillna(0)
            changed_months = j[(j["c"] != j["c_prev"]) | ((j["d"] - j["d_prev"]).abs() > 1)].index.tolist()
        write_csv(cen, cdir(cid, "state", "census.csv"))
        sync_date = TODAY.isoformat()
        asof = balances(cid, merged, tables, sync_date)
        vt = merged["vouchers"]
        maxalter = int(pd.to_numeric(vt["source_alter_id"], errors="coerce").max() or 0)
        mt = pd.concat([merged[n] for n in MASTERS if not merged[n].empty])
        maxm = int(pd.to_numeric(mt.get("source_alter_id", pd.Series(dtype=str)), errors="coerce").max() or 0)
        vc = totals.get("vouchers", {})
        run.update(status=man.get("status", "SUCCESS"), finished_at=now(), rows_written=rows, counts=totals,
                   changed_months=changed_months, as_of_books=asof,
                   from_alter_id=state.get("voucher_alter_id", 0), to_alter_id=maxalter,
                   date_range_fetched=f"{man.get('from','')}-{man.get('to','')}", errors=[e["error"] for e in man.get("errors", [])])
        if vchk_complete: state.pop("next_fetch", None); state.pop("next_fetch_reason", None)
        if inc_note.get("next_fetch") == "full": state.update(next_fetch="full", next_fetch_reason=inc_note.get("reason", ""))
        state.update(last_sync_mode="changes_only" if changes_only else "full_history")
        state.update(voucher_alter_id=maxalter, master_alter_id=maxm, last_good_sync=run["finished_at"], last_good_run_id=run_id,
                     books_as_of=asof, latest_voucher_date=str((merged["vouchers"]["txn_date"].max() if not merged["vouchers"].empty else "") or "")[:10],
                     control_totals={"vouchers": int((vt["is_active"] != "False").sum()), "voucher_debit_total": round(vt["total_debit"].map(fnum).sum(), 2)})
        write_json(cdir(cid, "state", "sync_state.json"), state)
        prev_counts = {"vouchers": read_json(cdir(cid, "state", "data_health.json")).get("counts_vouchers", 0)}
        hl = data_health(cid, merged, sync_date, run, prev_counts, man.get("not_available"))
        hl["counts_vouchers"] = int((vt["is_active"] != "False").sum()); write_json(cdir(cid, "state", "data_health.json"), hl)
        run["data_health_score"] = hl["score"]
    except Exception as e:
        run.update(status="FAILED", finished_at=now(), errors=run.get("errors", []) + [str(e)], trace=traceback.format_exc()[-1500:])
        append_csv(cdir(cid, "sync", "failures.csv"), [{"at": now(), "company": cid, "step": "commit", "dataset": "*", "request_xml": "",
                   "response_head": "", "diagnosis": str(e)[:500], "retried": False, "resolved": False}])
        import traceback as _tb; log(f"COMMIT FAILED - previous good data kept: {e} | {_tb.format_exc().strip().splitlines()[-3]}", cid)
    vc = (run.get("counts") or {}).get("vouchers", {})
    mc = sum(((run.get("counts") or {}).get(n, {}) or {}).get("new", 0) + ((run.get("counts") or {}).get(n, {}) or {}).get("modified", 0) for n in MASTERS)
    append_csv(cdir(cid, "sync", "sync_log.csv"), [{
        "run_id": run_id, "run_type": run_type, "company": cid, "started_at": started, "finished_at": run.get("finished_at"),
        "status": run["status"], "from_alter_id": run.get("from_alter_id", ""), "to_alter_id": run.get("to_alter_id", ""),
        "date_range_fetched": run.get("date_range_fetched", ""), "masters_changed": mc,
        "vouchers_fetched": sum(vc.get(k, 0) for k in ("new", "modified", "cancelled", "unchanged")) if vc else 0,
        "new": vc.get("new", 0), "modified": vc.get("modified", 0), "cancelled": vc.get("cancelled", 0),
        "suspected_deleted": vc.get("suspected_deleted", 0), "unchanged": vc.get("unchanged", 0), "rows_written": run.get("rows_written", 0),
        "duplicates_prevented": vc.get("unchanged", 0) + vc.get("modified", 0), "errors": " | ".join(run.get("errors", []))[:500],
        "retries": run.get("retries", 0), "reconciliation_status": "n/a", "drive_mirror_status": "not_enabled"}])
    write_json(cdir(cid, "sync", "runs", f"{run_id}.json"), run)
    log(f"commit {run_id}: {run['status']} vouchers {vc}", cid)
    return run

if __name__ == "__main__":
    print(commit(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "daily")["status"])
