"""normalize.py - turns one staging fetch (parsed Tally CSVs) into clean, keyed tables.

Every row gets: company_id, stable key, record_hash (business content), source_alter_id,
sync_run_id, extracted_at; transaction rows also get txn_date, fy, period.
Usage: python scripts/normalize.py <staging_folder>   (prints a validation summary)
"""
import os, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import read_csv, h, fy_of, fnum, read_json, mask

GST_WORDS = ("CGST", "SGST", "IGST", "CESS", "UTGST")

def _hash_cols(df, cols):
    cols = [c for c in cols if c in df.columns]
    return df[cols].astype(str).agg("|".join, axis=1).map(lambda s: h(s))

HEAD_MAP = {"CENTRAL TAX": "CGST", "CGST": "CGST", "STATE TAX": "SGST", "SGST": "SGST", "SGST/UTGST": "SGST", "UT TAX": "SGST",
            "UTGST": "SGST", "INTEGRATED TAX": "IGST", "IGST": "IGST", "CESS": "CESS", "STATE CESS": "CESS"}

def gst_ledgers(ledgers):
    """{ledger: tax head} from Tally's own GST settings on the ledger (Duty head / Type of duty), so it works whatever the
    ledgers are called. Ledger names are used only for a ledger with no GST setting at all."""
    out = {}
    if ledgers is None or ledgers.empty or "NAME" not in ledgers: return out, {}
    for _, r in ledgers.iterrows():
        head = str(r.get("GSTDUTYHEAD", "") or "").strip().upper()
        tt = str(r.get("TAXTYPE", "") or "").strip().upper()
        if head in HEAD_MAP and (tt in ("", "GST")): out[r["NAME"]] = HEAD_MAP[head]
    by = {n: "tally_gst_setting" for n in out}
    has_setting = set(ledgers.loc[ledgers.get("GSTDUTYHEAD", pd.Series("", index=ledgers.index)).astype(str).str.strip() != "", "NAME"]) \
        if "GSTDUTYHEAD" in ledgers else set()
    for n in ledgers["NAME"].astype(str):             # ledgers with no GST setting in Tally: by name (shown as such)
        if n in out or n in has_setting: continue
        m = __import__("re").search(r"(CGST|SGST|IGST|CESS|UTGST)", n.upper())
        if m: out[n] = "SGST" if m.group(1) == "UTGST" else m.group(1); by[n] = "ledger_name"
    return out, by

def gst_lines(VL, ledgers):
    gl, by = gst_ledgers(ledgers)
    if gl:
        G = VL[VL["ledger"].isin(gl)].copy(); G["tax_head"] = G["ledger"].map(gl); G["identified_by"] = G["ledger"].map(by)
    else:                                            # no ledger master in this fetch: names, as before
        G = VL[VL["ledger"].str.upper().str.contains("|".join(GST_WORDS))].copy()
        G["tax_head"] = G["ledger"].str.upper().str.extract(r"(CGST|SGST|IGST|CESS|UTGST)")[0].replace("UTGST", "SGST")
    G["is_rcm"] = G["ledger"].str.upper().str.contains("RCM|REVERSE")
    if not gl: G["identified_by"] = "ledger_name"
    return G

def normalize(stage):
    man = read_json(os.path.join(stage, "manifest.json"))
    t = {n: read_csv(os.path.join(stage, f"{n}.csv")) for n in
         ("company", "groups", "ledgers", "stock_items", "voucher_types", "vouchers", "voucher_lines",
          "bill_allocations", "inventory_lines", "bills")}
    meta = ["company_id", "sync_run_id", "extracted_at", "source"]
    out = {}
    # ---------------- masters
    for name, kcol in (("groups", "NAME"), ("ledgers", "NAME"), ("stock_items", "NAME"), ("voucher_types", "NAME")):
        df = t[name].copy()
        if df.empty: out[name] = df; continue
        df = df[df["NAME"].astype(str).str.strip() != ""]
        df["master_key"] = df.get("GUID", "").where(df.get("GUID", "") != "", name + "|" + df[kcol]) if "GUID" in df else name + "|" + df[kcol]
        df["source_alter_id"] = df["ALTERID"] if "ALTERID" in df else ""
        biz = [c for c in df.columns if c not in meta + ["master_key", "source_alter_id", "ALTERID", "ALTEREDON"]]
        df["record_hash"] = _hash_cols(df, biz)
        if name == "ledgers":
            for c in ("ACCOUNTNUMBER",):            # never store bank account numbers in full
                if c in df: df["ACCOUNTNUMBER_MASKED"] = df[c].map(mask); df["bank_hash"] = df[c].map(lambda x: h(x) if x else "")
            if "ACCOUNTNUMBER" in df: df = df.drop(columns=["ACCOUNTNUMBER"])
            if "IFSCODE" in df:
                df["bank_hash"] = (df.get("bank_hash", "") + "|" + df["IFSCODE"]).map(lambda x: h(x) if x.strip("|") else "")
        out[name] = df.drop_duplicates("master_key", keep="last")
    # ---------------- vouchers
    v = t["vouchers"].copy()
    if not v.empty:
        v = v.drop_duplicates("voucher_key", keep="last")
        v["txn_date"] = v["DATE"]
        v["fy"] = v["DATE"].map(lambda d: fy_of(d) if d else "")
        v["period"] = v["DATE"].str[:7]
        v["is_cancelled"] = v["ISCANCELLED"].eq("Yes") if "ISCANCELLED" in v else False
        v["is_optional"] = v["ISOPTIONAL"].eq("Yes") if "ISOPTIONAL" in v else False
        v["source_alter_id"] = v.get("ALTERID", "")
        L = t["voucher_lines"].copy()
        if not L.empty:
            L["line_key"] = L["voucher_key"] + "|" + L["line_seq"].astype(str) + "|" + L["ledger"]
            L = L.drop_duplicates("line_key", keep="last")
            L["amount"] = L["amount"].map(fnum)
            sig = L.groupby("voucher_key").apply(lambda g: "~".join(f"{a}:{b:.2f}" for a, b in zip(g["ledger"], g["amount"])), include_groups=False)
            v["lines_sig"] = v["voucher_key"].map(sig).fillna("")
        biz = ["DATE", "VOUCHERTYPENAME", "VOUCHERNUMBER", "REFERENCE", "PARTYLEDGERNAME", "NARRATION",
               "ISCANCELLED", "ISOPTIONAL", "total_debit", "total_credit", "lines_sig"]
        v["record_hash"] = _hash_cols(v, biz)
        v = v.drop(columns=["lines_sig"], errors="ignore")
        out["vouchers"] = v
        dmap = v.set_index("voucher_key")[["txn_date", "fy", "period", "VOUCHERTYPENAME", "BASETYPE", "PARTYLEDGERNAME"]]
        def attach(df, keycols):
            if df.empty: return df
            df = df.drop_duplicates(keycols, keep="last")   # same voucher exported twice (Day Book + orders) -> identical rows
            df = df.join(dmap, on="voucher_key")
            df["record_hash"] = _hash_cols(df, [c for c in df.columns if c not in meta])
            return df
        out["voucher_lines"] = attach(L, ["line_key"])
        B = t["bill_allocations"].copy()
        if not B.empty:
            B["bill_seq"] = B.groupby(["voucher_key", "line_seq"]).cumcount() + 1
            B["bill_key"] = B["voucher_key"] + "|" + B["line_seq"].astype(str) + "|" + B["bill_seq"].astype(str)
            B["amount"] = B["amount"].map(fnum)
        out["bill_allocations"] = attach(B, ["bill_key"])
        I = t["inventory_lines"].copy()
        if not I.empty:
            I["inv_key"] = I["voucher_key"] + "|" + I["inv_seq"].astype(str) + "|" + I["item"]
            for c in ("actual_qty", "billed_qty", "rate", "amount", "discount_pct"): I[c] = I[c].map(fnum)
        out["inventory_lines"] = attach(I, ["inv_key"])
        if not L.empty:
            out["gst_lines"] = gst_lines(out["voucher_lines"], t["ledgers"])
    out["bills"] = t["bills"]
    co = t["company"]   # Tally's Company collection lists every loaded company -> keep this company's row only
    if not co.empty and "NAME" in co:
        mine = co[co["NAME"] == man.get("company", "")]
        if mine.empty:
            mine = co.head(1).copy(); mine.loc[:, [c for c in co.columns if c not in ("company_id", "sync_run_id", "extracted_at", "source")]] = ""
            mine["NAME"] = man.get("company", "")
            bf = (man.get("books_from") or "")
            if bf: mine["BOOKSFROM"] = bf
        co = mine
    out["company"] = co
    return out, man

KEYS = {"groups": "master_key", "ledgers": "master_key", "stock_items": "master_key", "voucher_types": "master_key",
        "vouchers": "voucher_key", "voucher_lines": "line_key", "bill_allocations": "bill_key",
        "inventory_lines": "inv_key", "gst_lines": "line_key"}

def validate(tables):
    """Schema + uniqueness + Dr=Cr. Returns list of (check, status, detail)."""
    res = []
    for n, k in KEYS.items():
        df = tables.get(n, pd.DataFrame())
        if df.empty: res.append((f"{n}_present", "WARN" if n in ("inventory_lines", "gst_lines", "stock_items") else "FAIL", "0 rows")); continue
        d = int(df[k].duplicated().sum())
        res.append((f"{n}_unique_{k}", "PASS" if d == 0 else "FAIL", f"{len(df)} rows, {d} duplicate keys"))
    v = tables.get("vouchers", pd.DataFrame())
    if not v.empty:
        bad = v[(v["total_debit"].map(fnum) - v["total_credit"].map(fnum)).abs() > 1]
        res.append(("vouchers_dr_equals_cr", "PASS" if bad.empty else "FAIL", f"{len(bad)} unbalanced of {len(v)}"))
        res.append(("vouchers_have_dates", "PASS" if (v["txn_date"] != "").all() else "FAIL", ""))
    return res

if __name__ == "__main__":
    tb, man = normalize(sys.argv[1])
    for r in validate(tb): print(*r)
