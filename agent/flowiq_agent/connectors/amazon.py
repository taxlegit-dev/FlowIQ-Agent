"""Amazon Selling Partner API (Seller Central) - reports fetched on this PC with the seller's own authorisation
(their own private app, or Login with Amazon through FlowIQ's app - see auth.py).

Files are named as Seller Central names its downloads, so the engine's Amazon reconciliation (UC9) and marketplace operations
(UC47-UC54) read them unchanged: settlement reports (<id>.txt), All_Orders, MTR_B2C / MTR_B2B, FBA_Customer_Returns,
Inventory_Ledger_Detailed, Reimbursements, Active_Listings. A report Amazon has not finished is collected in the next run.
No buyer-identifying (restricted) report is requested.
"""
from __future__ import annotations

import time

from .base import Connector, ConnectorError, Ctx, Http, qs, write

HOSTS = {"eu": "https://sellingpartnerapi-eu.amazon.com", "na": "https://sellingpartnerapi-na.amazon.com", "fe": "https://sellingpartnerapi-fe.amazon.com"}
MARKETPLACE_IN = "A21TJRUUN4KGV"
API = "/reports/2021-06-30"
SETTLEMENT = "GET_V2_SETTLEMENT_REPORT_DATA_FLAT_FILE_V2"
# report type -> (file name, ext, by month)
REPORTS = {
    "GET_FLAT_FILE_ALL_ORDERS_DATA_BY_ORDER_DATE_GENERAL": ("All_Orders_{m}", "txt", True),
    "GET_GST_MTR_B2C_CUSTOM": ("MTR_B2C_{m}", "csv", True),
    "GET_GST_MTR_B2B_CUSTOM": ("MTR_B2B_{m}", "csv", True),
    "GET_FBA_FULFILLMENT_CUSTOMER_RETURNS_DATA": ("FBA_Customer_Returns_{m}", "txt", True),
    "GET_LEDGER_DETAIL_VIEW_DATA": ("Inventory_Ledger_Detailed_{m}", "txt", True),
    "GET_FBA_REIMBURSEMENTS_DATA": ("Reimbursements_{m}", "txt", True),
    "GET_MERCHANT_LISTINGS_ALL_DATA": ("Active_Listings_{d}", "txt", False),
}
EVIDENCE = "marketplace_reports"


class Amazon(Connector):
    ID = "amazon"
    LABEL = "Amazon (connected)"

    def __init__(self, http: Http | None = None, poll_s: float = 20, max_wait_s: float = 600):
        self.http, self.poll_s, self.max_wait_s = http or Http(), poll_s, max_wait_s

    def fetch(self, ctx: Ctx) -> None:
        tok = ctx.conn.get("access_token")
        if not tok:
            raise ConnectorError("no access token - reconnect Amazon in FlowIQ Agent > Connections")
        o = ctx.options
        self.host = HOSTS.get(o.get("region", "eu"), HOSTS["eu"])
        self.h = {"x-amz-access-token": tok, "Accept": "application/json"}
        mkt = o.get("marketplace_id") or MARKETPLACE_IN
        pend = ctx.state.setdefault("pending", {})          # report id -> {name, ext, period}
        # 1. reports asked for in an earlier run
        self._collect(ctx, pend)
        # 2. settlement reports (Amazon creates them itself): every new one since the last run
        since = ctx.state.get("settlements_since") or f"{ctx.today.replace(day=1).year - 1}-{ctx.today.month:02d}-01T00:00:00Z"
        seen = set(ctx.state.get("settlements", []))
        url = f"{self.host}{API}/reports?" + qs({"reportTypes": SETTLEMENT, "processingStatuses": "DONE", "pageSize": 100, "createdSince": since})
        newest = since
        while url and ctx.time_left() > 60:
            r = self.http.request("GET", url, self.h)
            for rep in r.get("reports", []):
                if rep["reportId"] in seen or not rep.get("reportDocumentId"):
                    continue
                self._document(ctx, rep["reportDocumentId"], f"{rep['reportId']}.txt", (rep.get("dataEndTime") or "")[:7])
                seen.add(rep["reportId"])
                newest = max(newest, rep.get("createdTime") or newest)
            nt = r.get("nextToken")
            url = f"{self.host}{API}/reports?" + qs({"nextToken": nt}) if nt else None
        ctx.state["settlements"] = sorted(seen)[-500:]
        ctx.state["settlements_since"] = newest
        # 3. this run's report requests (one per report type and month still changing)
        months = self.months(ctx, back=1, first_back=6)
        for rt, (pat, ext, monthly) in REPORTS.items():
            for m in (months if monthly else [None]):
                if ctx.time_left() < 120:
                    ctx.notes.append("time budget reached - the remaining Amazon reports are fetched in the next run")
                    break
                if monthly and m in ctx.state.get(f"done:{rt}", []) and m < months[-2]:
                    continue
                body = {"reportType": rt, "marketplaceIds": [mkt]}
                if monthly:
                    a, b = self.month_range(m)
                    body.update(dataStartTime=a.strftime("%Y-%m-%dT%H:%M:%SZ"), dataEndTime=b.strftime("%Y-%m-%dT%H:%M:%SZ"))
                try:
                    rid = self.http.request("POST", f"{self.host}{API}/reports", self.h, body)["reportId"]
                except ConnectorError as e:          # e.g. a report this seller's account does not have (MTR without GST invoicing)
                    ctx.notes.append(f"{pat.split('_{')[0]}: {e}")
                    break
                name = pat.format(m=(m or "").replace("-", ""), d=ctx.today.strftime("%Y%m%d"))
                pend[rid] = {"name": f"{name}.{ext}", "period": m or "", "type": rt}
        self._collect(ctx, pend, wait=True)

    def _collect(self, ctx: Ctx, pend: dict, wait: bool = False) -> None:
        end = time.time() + (min(self.max_wait_s, max(0, ctx.time_left() - 60)) if wait else 0)
        while pend:
            for rid in list(pend):
                r = self.http.request("GET", f"{self.host}{API}/reports/{rid}", self.h)
                st = r.get("processingStatus")
                if st == "DONE" and r.get("reportDocumentId"):
                    x = pend.pop(rid)
                    self._document(ctx, r["reportDocumentId"], x["name"], x["period"])
                    if x.get("period"):
                        ctx.state.setdefault(f"done:{x['type']}", []).append(x["period"])
                elif st in ("CANCELLED", "FATAL"):
                    pend.pop(rid)                      # CANCELLED = no data for the period; FATAL = Amazon could not build it
            if not pend or time.time() > end:
                return
            time.sleep(self.poll_s)

    def _document(self, ctx: Ctx, doc_id: str, name: str, period: str) -> None:
        d = self.http.request("GET", f"{self.host}{API}/documents/{doc_id}", self.h)
        data = self.http.request("GET", d["url"], raw=True)
        if (d.get("compressionAlgorithm") or "").upper() == "GZIP":
            import gzip
            data = gzip.decompress(data)
        write(ctx, name, data, EVIDENCE, period)
