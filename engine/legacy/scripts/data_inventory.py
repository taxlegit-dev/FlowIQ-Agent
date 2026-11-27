#!/usr/bin/env python3
"""
data_inventory.py - what this company actually keeps in Tally, and what each use case can do with it.

Reads only what is already stored (data/, state/, evidence/, logs/tally_capabilities.json) - it never calls Tally, never
blocks a sync and never fills a gap with an assumed value. The requirements per use case live in
config/usecase_requirements.yaml (edit there, no code change).

Every requirement ends in one of:
  available          kept in Tally (or found in a document source) for >= 90% of the records it applies to
  partial            kept for some records only (the share is shown)
  not_maintained     Tally supports it, but this company has not entered it        -> ask the owner to start recording it
  not_extracted      not in the current Tally extraction / optional-field check yet -> picked up by the next full sync
  missing_external   it is not in Tally and no document / file / answer was found yet -> ask the owner for the source
Each check of a use case is runnable when all its requirements are available or partial; one use case missing data never
affects another.

Output: companies/<id>/state/data_inventory.json (shown in the dashboard Data tab and used by Claude in the final message).
Usage: python3 scripts/data_inventory.py [--company <id>]
"""
import argparse, glob, json, os, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ROOT, cdir, read_csv, read_json, write_json, now, company_ids, company_cfg, company_alias, load_yaml

OK_PCT = 90.0
TALLY_REGISTERS = ("bom", "reorder_levels", "vendor_master", "budget")   # see mirror_stage.registers(): Tally first, documents next
DOCS = os.path.dirname(os.path.dirname(ROOT))          # ...\Documents (FlowIQ\Automation lives two levels below)


def _tx(cid, name):
    ps = glob.glob(os.path.join(cdir(cid, "data", "transactions"), "*", "*", f"{name}.csv"))
    df = pd.concat([read_csv(p) for p in ps], ignore_index=True) if ps else pd.DataFrame()
    if "is_active" in df: df = df[df["is_active"] != "False"]
    return df


def _filled(s):
    return s.fillna("").astype(str).str.strip().str.lower().map(lambda x: x not in ("", "nan", "none", "0", "not applicable", "n/a", "-"))


def _base(v):
    """Base voucher type (Purchase, Sales, Purchase Order, Receipt Note ...); the voucher type name when Tally gave none."""
    b = v["BASETYPE"] if "BASETYPE" in v else pd.Series("", index=v.index)
    b = b.fillna("").astype(str)
    return b.where(b.str.strip() != "", v["VOUCHERTYPENAME"].fillna("").astype(str))


def _primary(groups):
    par = dict(zip(groups.get("NAME", []), groups.get("PARENT", []))) if not groups.empty else {}
    def top(g, depth=0):
        p = par.get(g)
        return g if (not p or str(p).lower() in ("nan", "", "primary") or depth > 20) else top(p, depth + 1)
    return top


def _caps(cid):
    allc = read_json(os.path.join(ROOT, "logs", "tally_capabilities.json"), {}) or {}
    tname = (company_cfg(cid) or {}).get("tally_name", "")
    for k, v in allc.items():
        if isinstance(v, dict) and "|" in k and k.split("|", 1)[1] == tname: return v
    return {}


def _status(pct, n_rows, column_present, cap_status=None):
    if n_rows == 0: return "not_applicable"
    if not column_present:
        return "not_maintained" if cap_status == "not_maintained" else "not_extracted"
    if pct >= OK_PCT: return "available"
    if pct > 0: return "partial"
    return "not_maintained"


class Ctx:
    def __init__(self, cid):
        self.cid = cid
        self.v = _tx(cid, "vouchers"); self.inv = _tx(cid, "inventory_lines"); self.gst = _tx(cid, "gst_lines")
        if not self.v.empty:
            self.v = self.v[(self.v.get("ISCANCELLED", "") != "Yes")].copy(); self.v["_base"] = _base(self.v)
        self.led = read_csv(cdir(cid, "data", "masters", "ledgers.csv")); self.grp = read_csv(cdir(cid, "data", "masters", "groups.csv"))
        self.caps = _caps(cid); self.capf = self.caps.get("fields") or {}
        self.ev = read_csv(cdir(cid, "evidence", "evidence_index.csv"))
        self.settings = read_json(os.path.join(ROOT, "config", "companies", cid, "settings.json"), {}) or {}

    def of(self, base):
        return self.v[self.v["_base"].isin(base)] if not self.v.empty else self.v


def check_need(C, n):
    t = n["type"]; base = n.get("base", [])
    out = {"status": "missing_external", "detail": ""}
    if t == "vouchers":
        k = len(C.of(base))
        out = {"status": "available" if k else "not_maintained", "detail": f"{k} voucher(s)" if k else f"no {' / '.join(base)} vouchers in Tally", "count": k}
    elif t == "voucher_field":
        v = C.of(base); col = n["column"]; capn = n.get("capability")
        cols = [c for c in (col, (C.capf.get(capn) or {}).get("column")) if c and c in v.columns]
        if v.empty: return {"status": "not_applicable", "detail": f"no {' / '.join(base)} vouchers"}
        f = pd.Series(False, index=v.index)
        for c in cols: f |= _filled(v[c])
        pct = round(100 * f.mean(), 1) if len(v) else 0
        out = {"status": _status(pct, len(v), bool(cols), (C.capf.get(capn) or {}).get("status")), "pct": pct,
               "detail": f"{int(f.sum())} of {len(v)} filled ({pct}%)"}
    elif t == "party_gstin":
        v = C.of(base)
        if v.empty: return {"status": "not_applicable", "detail": f"no {' / '.join(base)} vouchers"}
        lg = dict(zip(C.led.get("NAME", []), C.led.get("PARTYGSTIN", []))) if not C.led.empty else {}
        f = _filled(v.get("PARTYGSTIN", pd.Series("", index=v.index))) | _filled(v["PARTYLEDGERNAME"].map(lg))
        pct = round(100 * f.mean(), 1)
        out = {"status": _status(pct, len(v), True), "pct": pct, "detail": f"{int(f.sum())} of {len(v)} have a GSTIN ({pct}%)"}
    elif t == "gst_lines":
        v = C.of(base)
        if v.empty: return {"status": "not_applicable", "detail": f"no {' / '.join(base)} vouchers"}
        has = set(C.gst["voucher_key"]) if not C.gst.empty else set()
        f = v["voucher_key"].isin(has); pct = round(100 * f.mean(), 1)
        out = {"status": _status(pct, len(v), True), "pct": pct, "detail": f"{int(f.sum())} of {len(v)} bills carry GST lines ({pct}%)"}
    elif t == "inventory_lines":
        v = C.of(base)
        if v.empty: return {"status": "not_applicable", "detail": f"no {' / '.join(base)} vouchers"}
        has = set(C.inv["voucher_key"]) if not C.inv.empty else set()
        f = v["voucher_key"].isin(has); pct = round(100 * f.mean(), 1)
        st = _status(pct, len(v), True)
        out = {"status": st, "pct": pct, "detail": f"{int(f.sum())} of {len(v)} vouchers have item lines ({pct}%)" +
               ("" if f.sum() else " - entered in accounting mode (no item, quantity or rate)")}
    elif t == "inventory_field":
        v = C.of(base); keys = set(v["voucher_key"]) if not v.empty else set()
        I = C.inv[C.inv["voucher_key"].isin(keys)] if not C.inv.empty else C.inv
        cap = C.capf.get(n.get("capability", "")) or {}
        if I.empty: return {"status": "not_applicable", "detail": "no item lines to link"}
        col = n["column"]
        if col not in I.columns or not _filled(I[col]).any():
            st = "not_maintained" if cap.get("status") in ("not_maintained", "available") or col in I.columns else "not_extracted"
            return {"status": st, "detail": "not filled on any item line" if st == "not_maintained" else "not in the current extraction (checked at the next full sync)"}
        f = _filled(I[col]); pct = round(100 * f.mean(), 1)
        out = {"status": _status(pct, len(I), True), "pct": pct, "detail": f"{int(f.sum())} of {len(I)} item lines ({pct}%)"}
    elif t == "capability":
        cap = C.capf.get(n["capability"]) or {}
        st = {"available": "available", "not_maintained": "not_maintained"}.get(cap.get("status"), "not_extracted")
        out = {"status": st, "detail": cap.get("status", "not checked yet (next full sync)")}
    elif t == "master_rows":
        df = read_csv(cdir(C.cid, "data", "masters", f"{n['file']}.csv"))
        out = {"status": "available" if len(df) else "not_maintained", "detail": f"{len(df)} row(s)"}
    elif t == "ledger_field":
        if C.led.empty: return {"status": "not_extracted", "detail": "ledgers not stored yet"}
        top = _primary(C.grp); L = C.led[C.led["PARENT"].map(lambda p: top(p) == n["group"] or p == n["group"])]
        if L.empty: return {"status": "not_applicable", "detail": f"no ledgers under {n['group']}"}
        col = n["column"]
        if col not in L.columns: return {"status": "not_extracted", "detail": f"{col} not in the ledger extraction"}
        f = _filled(L[col]); pct = round(100 * f.mean(), 1)
        out = {"status": _status(pct, len(L), True), "pct": pct, "detail": f"{int(f.sum())} of {len(L)} ledgers under {n['group']} ({pct}%)"}
    elif t == "evidence":
        e = n["evidence"]; k = 0
        if e in TALLY_REGISTERS:                             # the connector builds this register from Tally when Tally keeps it
            tr = read_csv(cdir(C.cid, "data", "extra", f"register_{e}.csv"))
            if len(tr):
                return {"status": "available", "where": "tally", "count": len(tr),
                        "detail": f"kept in Tally: {len(tr)} row(s); a document of this type adds to or replaces Tally's rows"}
        if not C.ev.empty and "type" in C.ev:
            k = int(((C.ev["type"] == e) & (C.ev.get("status", "") == "ok") & (C.ev.get("label", "") == "Real")).sum())
        files = []
        if e == "gstr2b":                                   # also the GST Recon month folders (skill gst-2b-recon)
            names = {C.cid, company_alias(C.cid), (company_cfg(C.cid) or {}).get("tally_name", "")}
            for nm in filter(None, names):
                for p in glob.glob(os.path.join(DOCS, "GST Recon", nm, "*", "*")):
                    b = os.path.basename(p).lower()
                    if b.startswith("books_from_tally") or b.startswith("~$"): continue
                    if b.endswith((".json", ".xlsx", ".xls", ".zip", ".csv")): files.append(os.path.relpath(p, DOCS))
        k += len(files)
        out = {"status": "available_external" if k else "missing_external", "count": k,
               "detail": (f"{k} document(s) found" + (f": {', '.join(sorted(set(files))[:3])}" if files else "")) if k else "no document found in your sources yet"}
    elif t == "setting":
        if n.get("source") == "rules":                 # a value the owner sets on the rules sheet
            from common import rules
            cur = rules(C.cid) if hasattr(C, "cid") else {}
        else: cur = C.settings
        for part in n["key"].split("."): cur = cur.get(part) if isinstance(cur, dict) else None
        out = {"status": "available_external" if cur not in (None, "") else "missing_external",
               "detail": f"set: {cur}" if cur not in (None, "") else "not told yet"}
    return out


CATEGORY = {"not_maintained": "Tally supports it, but this company has not recorded it",
            "not_extracted": "not in the current Tally extraction yet (picked up at the next full sync)",
            "missing_external": "not in Tally - needs a document, portal file or your answer",
            "not_applicable": "nothing to check yet (depends on the item above)"}


def build(cid):
    spec = load_yaml("usecase_requirements.yaml").get("use_cases", {})
    C = Ctx(cid)
    # ---- what this company keeps
    vt = []
    if not C.v.empty:
        g = C.v.groupby(["VOUCHERTYPENAME", "_base"]).size().reset_index(name="n").sort_values("n", ascending=False)
        vt = [{"name": r["VOUCHERTYPENAME"], "base": r["_base"], "count": int(r["n"])} for _, r in g.iterrows()]
    req = load_yaml("data_requirements.yaml").get("datasets", {})
    masters = {}
    for ds, sp in req.items():
        if sp.get("kind") != "collection" or ds in ("company", "bills"): continue
        p = cdir(cid, "data", "masters", f"{ds}.csv")
        masters[ds] = len(read_csv(p)) if os.path.exists(p) else ("not fetched yet" if sp.get("optional") else 0)
    capf = C.capf
    keeps = {"voucher_types": vt, "vouchers": int(len(C.v)), "item_lines": int(len(C.inv)),
             "item_invoicing": bool(len(C.inv)), "gst_lines": int(len(C.gst)), "masters": masters,
             "optional_fields": {"probed_at": C.caps.get("probed_at", ""),
                                 "available": sorted(k for k, r in capf.items() if r.get("status") == "available"),
                                 "not_maintained": sorted(k for k, r in capf.items() if r.get("status") == "not_maintained"),
                                 "not_supported": sorted(k for k, r in capf.items() if r.get("status") == "not_supported"),
                                 "note": "" if capf else "not checked yet: Tally is probed on the next full sync while it is open"}}
    # ---- use cases
    ucs, missing = {}, {"not_maintained": [], "not_extracted": [], "missing_external": []}
    for uc, u in spec.items():
        needs = {}
        for nid, n in (u.get("needs") or {}).items():
            try: r = check_need(C, n)
            except Exception as e: r = {"status": "not_extracted", "detail": f"could not be checked: {str(e)[:120]}"}
            needs[nid] = {"label": n["label"], "where": n["where"], "why": n.get("why", ""), **r}
            if r["status"] in missing:
                missing[r["status"]].append({"use_case": uc, "need": nid, "label": n["label"], "why": n.get("why", ""), "detail": r.get("detail", "")})
        good = ("available", "partial", "available_external")
        checks = []
        for kid, k in (u.get("checks") or {}).items():
            miss = [x for x in k["requires"] if needs.get(x, {}).get("status") not in good]
            checks.append({"id": kid, "label": k["label"], "runnable": not miss,
                           "missing": [needs[x]["label"] + " - " + CATEGORY.get(needs[x]["status"], needs[x]["status"]) for x in miss if x in needs]})
        nrun = sum(c["runnable"] for c in checks)
        ucs[uc] = {"name": u["name"], "kpi": u.get("kpi", ""), "status": "ready" if nrun == len(checks) else ("partial" if nrun else "blocked"),
                   "runnable_checks": nrun, "total_checks": len(checks), "checks": checks, "needs": needs}
    out = {"company": cid, "as_of": now(), "tally_keeps": keeps, "use_cases": ucs, "missing": missing,
           "legend": {"available": "kept for >= 90% of records", "partial": "kept for some records", **CATEGORY,
                      "available_external": "found in your documents / answers", "not_applicable": "no records this applies to"}}
    write_json(cdir(cid, "state", "data_inventory.json"), out)
    return out


def summary(d):
    k = d["tally_keeps"]; lines = [f"{d['company']}: {k['vouchers']} vouchers; types: " + ", ".join(f"{x['name']} ({x['count']})" for x in k["voucher_types"]),
                                    f"  item lines: {k['item_lines']} ({'item invoicing' if k['item_invoicing'] else 'accounting-only invoices'}); GST lines: {k['gst_lines']}"]
    for uc, u in d["use_cases"].items():
        lines.append(f"  {uc} {u['name']}: {u['status'].upper()} ({u['runnable_checks']}/{u['total_checks']} checks)")
        for c in u["checks"]:
            lines.append(f"     {'OK ' if c['runnable'] else 'NO '} {c['label']}" + ("" if c["runnable"] else "  <- " + "; ".join(c["missing"])))
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--company"); a = ap.parse_args()
    for c in ([a.company] if a.company else company_ids()):
        try: print(summary(build(c)))
        except Exception as e: print(f"{c}: data inventory failed: {e}")
