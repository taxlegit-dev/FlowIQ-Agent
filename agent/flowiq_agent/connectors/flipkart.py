"""Flipkart Marketplace Seller APIs - orders (shipments) and returns, fetched on this PC with the seller's own authorisation
(their Self Access application, or OAuth through FlowIQ's app - see auth.py).

Written as month files the engine's Flipkart reconciliation (UC66) reads: Flipkart_Orders_<YYYYMM>.csv and
Flipkart_Returns_<YYYYMM>.csv (one row per order item / return, amounts from the order's price components). Flipkart's payouts
are not available through its public API: the Seller Hub payments report goes into a folder (Connections says so).
"""
from __future__ import annotations

from .base import Connector, ConnectorError, Ctx, Http, qs, write_csv

BASE = "https://api.flipkart.net/sellers"
EVIDENCE = "flipkart_reports"
ORDER_COLS = ["order_item_id", "order_id", "order_date", "dispatch_date", "status", "sku", "quantity", "invoice_amount", "selling_price", "shipping_charge"]
RETURN_COLS = ["return_id", "order_item_id", "return_date", "completed_date", "source", "status", "quantity", "amount", "reason"]


def _g(d: dict, *keys, default=""):
    for k in keys:
        cur = d
        for part in k.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur not in (None, ""):
            return cur
    return default


def _num(v) -> float:
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return 0.0


class Flipkart(Connector):
    ID = "flipkart"
    LABEL = "Flipkart (connected)"

    def __init__(self, http: Http | None = None):
        self.http = http or Http()

    def fetch(self, ctx: Ctx) -> None:
        tok = ctx.conn.get("access_token")
        if not tok:
            raise ConnectorError("no access token - reconnect Flipkart in FlowIQ Agent > Connections")
        self.h = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
        prices = ctx.state.setdefault("unit_price", {})       # order item -> price per unit (for returns), kept between runs
        for m in self.months(ctx, back=2, first_back=6):
            if ctx.time_left() < 60:
                ctx.notes.append("time budget reached - the remaining Flipkart months are fetched in the next run")
                break
            a, b = self.month_range(m)
            rows = []
            for state_type, states in (("postDispatch", ["SHIPPED", "DELIVERED", "RETURNED", "RETURN_REQUESTED"]), ("cancelled", None)):
                flt = {"type": state_type, "orderDate": {"from": a.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "to": b.strftime("%Y-%m-%dT%H:%M:%S.000Z")}}
                if states:
                    flt["states"] = states
                if state_type == "cancelled":
                    flt["cancellationType"] = "marketplaceCancellation"
                body = {"filter": flt, "pagination": {"pageSize": 20}}
                url, method = f"{BASE}/v3/shipments/filter/", "POST"
                while url:
                    r = self.http.request(method, url, self.h, body if method == "POST" else None)
                    for sh in r.get("shipments", []):
                        for it in sh.get("orderItems", []):
                            pc = it.get("priceComponents") or {}
                            qty = _num(it.get("quantity") or 1) or 1.0
                            amt = _num(_g(pc, "totalPrice", "customerPrice") or 0)
                            oid = str(it.get("orderItemId", ""))
                            prices[oid] = round(amt / qty, 2)
                            rows.append({"order_item_id": oid, "order_id": it.get("orderId", ""), "order_date": str(it.get("orderDate", ""))[:10],
                                         "dispatch_date": str(_g(sh, "dispatchedDate", "shippedDate", "packagedDate", "dispatchByDate"))[:10],
                                         "status": it.get("status", "CANCELLED" if state_type == "cancelled" else ""), "sku": it.get("sku", ""),
                                         "quantity": qty, "invoice_amount": amt, "selling_price": _num(pc.get("sellingPrice", 0)),
                                         "shipping_charge": _num(pc.get("shippingCharge", 0))})
                    nxt = r.get("nextPageUrl") if r.get("hasMore") else None
                    url, method = (BASE + nxt if nxt and nxt.startswith("/") else nxt), "GET"
            write_csv(ctx, f"Flipkart_Orders_{m.replace('-', '')}.csv", rows, ORDER_COLS, EVIDENCE, m)
            ret = []
            for source in ("customer_return", "courier_return"):
                url = f"{BASE}/v2/returns?" + qs({"source": source, "createdAfter": a.strftime("%Y-%m-%d"), "createdBefore": b.strftime("%Y-%m-%d")})
                while url:
                    r = self.http.request("GET", url, self.h)
                    for it in r.get("returnItems", []):
                        oid = str(it.get("orderItemId", "")); q = _num(it.get("quantity") or 1) or 1.0
                        ret.append({"return_id": it.get("returnId", ""), "order_item_id": oid, "return_date": str(_g(it, "createdDate", "returnDate"))[:10],
                                    "completed_date": str(_g(it, "completedDate", "updatedDate"))[:10], "source": source, "status": it.get("status", ""),
                                    "quantity": q, "amount": round(prices.get(oid, 0.0) * q, 2), "reason": it.get("reason", "")})
                    nxt = r.get("nextUrl") or r.get("nextPageUrl")
                    url = (BASE + nxt if nxt and nxt.startswith("/") else nxt) if r.get("hasMore") else None
            if any(not x["amount"] for x in ret):
                ctx.notes.append("some returns have no order price yet (order older than the fetched months) - amount left blank")
            write_csv(ctx, f"Flipkart_Returns_{m.replace('-', '')}.csv", ret, RETURN_COLS, EVIDENCE, m)
            ctx.state.setdefault("done_months", []).append(m) if m not in ctx.state.get("done_months", []) else None
        if len(prices) > 50000:                                # keep the price memory bounded
            for k in list(prices)[: len(prices) - 50000]:
                prices.pop(k)
        ctx.notes.append("payouts: add the Seller Hub payments report to a folder - Flipkart does not offer it through its API")
