"""GST Portal returns through a GST Suvidha Provider (GSP), fetched on this PC.

The taxpayer's GSP session (opened with the OTP the portal sends) is kept on this PC. auth.py gives this connector a function
that fetches one return: straight from the client's own GSP account, or - with "Sign in with FlowIQ" - through FlowIQ's
pass-through, which signs the call with FlowIQ's GSP keys and hands the answer straight back without storing it. GSTR-2B is
kept as the portal's JSON (the engine recognises it by its structure and files it by tax period for UC6); GSTR-1 and GSTR-3B
are summarised into the columns the engine reads (gstr1_summary / gstr3b_summary: UC38, UC65), with the portal JSON kept beside.
"""
from __future__ import annotations

import json

from .base import Connector, ConnectorError, Ctx, SignInExpired, keep, write, write_csv

G1_COLS = ["month", "taxable", "tax_amount", "igst", "cgst", "sgst", "cess"]
G3_COLS = ["month", "output", "itc", "3_1_a_taxable_outward_value", "3_1_a_tax", "3_1_c_nil_exempt_outward", "3_1_d_inward_supplies_liable_to_reverse_charge_tax",
           "4_a_5_itc_all_other", "4_b_itc_reversed"]


def _n(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _tax(d: dict) -> float:
    return sum(_n((d or {}).get(k)) for k in ("iamt", "camt", "samt", "csamt"))


def gstr1_row(j: dict, m: str) -> dict:
    """GSTR-1 summary (RETSUM): taxable value and tax over all sections (credit / debit notes as the portal nets them)."""
    secs = (j.get("data") or j).get("sec_sum") or []
    r = {"month": m, "taxable": 0.0, "tax_amount": 0.0, "igst": 0.0, "cgst": 0.0, "sgst": 0.0, "cess": 0.0}
    for s in secs:
        sign = -1 if str(s.get("sec_nm", "")).upper() in ("CDNR", "CDNUR") and str(s.get("typ", "")).upper() == "C" else 1
        r["taxable"] += sign * _n(s.get("ttl_tax") or s.get("ttl_txval"))
        for k, f in (("igst", "ttl_igst"), ("cgst", "ttl_cgst"), ("sgst", "ttl_sgst"), ("cess", "ttl_cess")):
            r[k] += sign * _n(s.get(f))
    r["tax_amount"] = r["igst"] + r["cgst"] + r["sgst"] + r["cess"]
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in r.items()}


def gstr3b_row(j: dict, m: str) -> dict:
    d = j.get("data") or j
    sd = d.get("sup_details") or {}; itc = d.get("itc_elg") or {}
    avl = itc.get("itc_avl") or []; rev = itc.get("itc_rev") or []
    oth = sum(_tax(x) for x in avl if str(x.get("ty", "")).upper() == "OTH")
    row = {"month": m, "3_1_a_taxable_outward_value": _n((sd.get("osup_det") or {}).get("txval")), "3_1_a_tax": _tax(sd.get("osup_det")),
           "3_1_c_nil_exempt_outward": _n((sd.get("osup_nil_exmp") or {}).get("txval")), "3_1_d_inward_supplies_liable_to_reverse_charge_tax": _tax(sd.get("isup_rev")),
           "4_a_5_itc_all_other": oth, "4_b_itc_reversed": sum(_tax(x) for x in rev)}
    row["output"] = row["3_1_a_tax"] + _tax(sd.get("osup_zero"))
    row["itc"] = _tax(itc.get("itc_net")) or (sum(_tax(x) for x in avl) - row["4_b_itc_reversed"])
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in row.items()}


class GstPortal(Connector):
    ID = "gst_portal"
    LABEL = "GST Portal (connected)"

    def fetch(self, ctx: Ctx) -> None:
        get = ctx.conn.get("fetch_return")
        if get is None:
            raise ConnectorError("the GST Portal is not signed in - verify the OTP in FlowIQ Agent > Connections")
        gstin = ctx.options.get("gstin", "")
        if not gstin:
            raise ConnectorError("no GSTIN on the connection - connect the GST Portal again in FlowIQ Agent > Connections")
        g1, g3 = [], []
        months = [m for m in self.months(ctx, back=2, first_back=6) if m < ctx.today.strftime("%Y-%m")]   # returns exist for closed months
        for m in months:
            if ctx.time_left() < 30:
                ctx.notes.append("time budget reached - the remaining months are fetched in the next run")
                break
            per = m[5:] + m[:4]                                # MMYYYY as the portal writes it
            for ret in ("gstr2b", "gstr1", "gstr3b"):
                try:
                    data = get(ret, per)
                except SignInExpired:
                    raise
                except Exception as e:                          # one return not available never stops the rest
                    status = getattr(e, "status", 0)
                    if status in (401, 403, 412):
                        raise SignInExpired("the GST Portal session has ended - verify a new OTP in FlowIQ Agent > Connections", status) from None
                    ctx.notes.append(f"{ret.upper()} {m}: not available ({status or 'network'})")
                    continue
                if not data:
                    ctx.notes.append(f"{ret.upper()} {m}: not filed / not generated yet")
                    continue
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                if ret == "gstr2b":
                    write(ctx, f"GSTR2B_{gstin}_{per}.json", raw, "gstr2b", m)
                elif ret == "gstr1":
                    keep(ctx, f"GSTR1_{gstin}_{per}.json", raw); g1.append(gstr1_row(data, m))
                else:
                    keep(ctx, f"GSTR3B_{gstin}_{per}.json", raw); g3.append(gstr3b_row(data, m))
            ctx.state.setdefault("done_months", []).append(m) if m not in ctx.state.get("done_months", []) else None
        # one summary file each, all months fetched so far (rows of earlier runs kept)
        for name, rows, cols, typ in (("GSTR1_Summary.csv", g1, G1_COLS, "gstr1_summary"), ("GSTR3B_Summary.csv", g3, G3_COLS, "gstr3b_summary")):
            if not rows:
                continue
            old = {r["month"]: r for r in ctx.state.get(name, [])}
            old.update({r["month"]: r for r in rows})
            ctx.state[name] = [old[k] for k in sorted(old)]
            write_csv(ctx, name, ctx.state[name], cols, typ)
