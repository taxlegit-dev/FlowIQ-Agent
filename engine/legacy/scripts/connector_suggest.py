"""connector_suggest.py - which third-party connections would complete this company's analysis, and why (from its own data).

For each connector in config/connectors.yaml it measures the company's Tally data against the connector's signals (party /
ledger names, how many vouchers, sales and receipts involved; for the GST Portal: input GST booked and months without a
GSTR-2B), checks whether that data already arrives (a connected account, or recent files of the connector's types in the
owner's folders), and which of the connector's use cases are switched on or reported data as Missing.

  recommended   the data shows the business uses the platform and FlowIQ has none of its data -> suggest connecting
  optional      the platform's data already comes in through a folder -> connecting only saves the monthly download
  (none)        connected, or no sign in the books that the platform is used

-> companies/<id>/connectors/suggestions.json (with figures, stays on the PC) and summary() (counts only, for the server).
Usage: python scripts/connector_suggest.py <company_id>
"""
import datetime as dt, json, os, re, sys
import pandas as pd
sys.path.insert(0, os.path.dirname(__file__))
from common import cdir, load_yaml, read_csv, read_json, rules, write_json, now, inr, log


def catalogue():
    return (load_yaml("connectors.yaml") or {}).get("connectors", {}) or {}


def _months_back(asof, n):
    m = pd.Timestamp(asof).to_period("M")
    return [str(m - i) for i in range(1, n + 1)]


def _fresh_types(cid, days):
    """{evidence type: newest file date} for accepted documents of the owner's folders and connected accounts."""
    st = read_json(cdir(cid, "evidence", "intake", "files.json"), {}) or {}
    out = {}
    for v in (st.get("files") or {}).values():
        if v.get("status") != "accepted" or not v.get("type"): continue
        d = str(v.get("decided_at") or v.get("first_seen") or "")[:10]
        if d and (v["type"] not in out or d > out[v["type"]]): out[v["type"]] = d
    return out


def _gstr2b_periods(cid):
    base = cdir(cid, "evidence", "gstr2b"); per = set()
    if os.path.isdir(base):
        for name in os.listdir(base):
            if re.fullmatch(r"20\d\d-\d\d", name) and os.listdir(os.path.join(base, name)): per.add(name)
    st = read_json(cdir(cid, "evidence", "intake", "files.json"), {}) or {}
    for v in (st.get("files") or {}).values():
        if v.get("status") == "accepted" and v.get("type") == "gstr2b" and v.get("period"): per.add(v["period"])
    return per


def measure(cid, D, C, conns, R):
    asof = pd.Timestamp(D["asof"]); L = D["L_live"]; V = D["live"].drop_duplicates("voucher_key").set_index("voucher_key")
    fresh = _fresh_types(cid, 0); ucst = (read_json(cdir(cid, "findings", "uc_status.json"), {}) or {}).get("use_cases", {})
    out = []
    for key, c in C.items():
        sg = c.get("signals") or {}; con = (conns.get(key) or {})
        if str(con.get("status", "")) in ("connected", "syncing"): continue
        pr, lr = sg.get("party_regex") or "", sg.get("ledger_regex") or ""
        rx = "|".join(f"(?:{x.replace('(?i)', '')})" for x in (pr, lr) if x)
        if not rx: continue
        led = {l for l in D["lp"] if re.search(rx, l, re.I)}
        hit = set(L[L["ledger"].isin(led)]["voucher_key"])
        if pr:
            nar = V["NARRATION"].astype(str) + " " + V["PARTYLEDGERNAME"].astype(str)
            hit |= set(V.index[nar.str.contains(pr, regex=True)])
        hv = V.loc[V.index.intersection(list(hit))]
        n = len(hv)
        if key == "gst_portal":
            recent = hv[hv["d"] >= asof - pd.Timedelta(days=95)]
            have = _gstr2b_periods(cid); want = _months_back(asof, 3)
            gap = [m for m in want if m not in have]
            if len(recent) < int(sg.get("min_vouchers", 10)) or not gap: continue
            sig = {"vouchers": int(len(recent)), "months_without_gstr2b": gap,
                   "input_gst": round(float(-L[L["ledger"].isin(led) & L["voucher_key"].isin(set(recent.index)) & (L["a"] < 0)]["a"].sum()), 2)}
            why = (f"{len(recent)} purchase entries in the last 3 months carry input GST of ₹{inr(sig['input_gst'])}, and FlowIQ has no GSTR-2B for "
                   + ", ".join(pd.Period(m).strftime("%b-%Y") for m in gap) + ".")
        else:
            if n < int(sg.get("min_vouchers", 5)): continue
            sales = float(hv[hv["BASETYPE"] == "Sales"]["amt"].sum()); rec = float(hv[hv["BASETYPE"] == "Receipt"]["amt"].sum())
            sig = {"vouchers": int(n), "ledgers": sorted(led)[:8], "sales": round(sales, 2), "receipts": round(rec, 2),
                   "from": str(hv["d"].min().date()), "to": str(hv["d"].max().date())}
            why = (f"{n} entries in Tally involve {c.get('short', key)} ({sig['from']} to {sig['to']})"
                   + (f": sales ₹{inr(sales)}" if sales else "") + (f", receipts ₹{inr(rec)}" if rec else "") + ".")
        fd = int(sg.get("fresh_days", 45))
        recent_files = {t: d for t, d in fresh.items() if t in (c.get("produces") or []) and d >= str((asof - pd.Timedelta(days=fd)).date())}
        ucs = c.get("use_cases") or []
        on = [u for u in ucs if ((R.get("use_cases") or {}).get(u) or {}).get("enabled")]
        blocked = [u for u in on if "Missing" in json.dumps(ucst.get(u, {}))]
        strength = "optional" if recent_files and key != "gst_portal" else "recommended"
        out.append({"connector": key, "name": c.get("name", key), "short": c.get("short", key), "strength": strength,
                    "reason": why + " " + c.get("benefit", ""), "signals": sig, "use_cases": ucs, "use_cases_on": on,
                    "use_cases_to_switch_on": [u for u in ucs if u not in on], "blocked_use_cases": blocked,
                    "data_already_from_folders": recent_files, "adds": c.get("adds") or [], "manual": c.get("manual", "")})
    out.sort(key=lambda s: (s["strength"] != "recommended", -s["signals"].get("vouchers", 0)))
    return out


def run(cid):
    from run_usecases import load
    C = catalogue()
    conns = (read_json(cdir(cid, "state", "connections.json"), {}) or {}).get("connectors", {})
    D = load(cid); R = rules(cid)
    S = measure(cid, D, C, conns, R)
    res = {"as_of": now(), "books_as_of": str(pd.Timestamp(D["asof"]).date()), "suggestions": S,
           "connected": {k: v for k, v in conns.items() if v.get("status") in ("connected", "syncing")}}
    write_json(cdir(cid, "connectors", "suggestions.json"), res)
    log(f"connector suggestions: {', '.join(s['connector'] + ' (' + s['strength'] + ')' for s in S) or 'none'}", cid)
    return res


def summary(res):
    """Counts only (no names, no amounts): what the server keeps to show the suggestion."""
    return [{"connector": s["connector"], "strength": s["strength"], "vouchers": int(s["signals"].get("vouchers", 0)),
             "months_without_gstr2b": len(s["signals"].get("months_without_gstr2b", [])), "use_cases": s["use_cases"],
             "blocked_use_cases": s["blocked_use_cases"]} for s in (res or {}).get("suggestions", [])]


if __name__ == "__main__":
    r = run(sys.argv[1])
    print(json.dumps(summary(r)))
