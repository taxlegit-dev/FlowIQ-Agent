"""amazon_recon.py - Tally (the books) vs Amazon Seller Central (the marketplace's own records), for a company that sells on
Amazon.in. Used by the plug-in use case scripts/usecases/uc9_amazon_recon.py; switched on per company only.

Source files: the Seller Central downloads, as Amazon names them, in companies/<company>/evidence/amazon/ (any sub-folders):
  Orders (All Orders report), Tax_Reports_MTR (monthly B2C / B2B), Settlements_FlatFileV2, Payments (Date Range /
  unified transaction report, Disbursements), Tax_Invoices (Amazon fee invoices), Fulfilment_FBA (inbound shipments, inventory
  ledger detailed / summary, reimbursements, removal orders, customer returns), Inventory (active listings), Fee_Schedule
  (rate card) and the supporting records (bank statement, GSTR-8, 26AS / AIS, GSTR-2B, SKU master, own-warehouse returns log).
A file that is not there makes its checks "Missing" - nothing is assumed.

The checks (rule ids follow the company's Tally x Amazon mapping document):
  R01 order completeness   R02 invoice accuracy   R03 GST classification   R04 cut-off   R05 refunds vs credit notes
  R06 settlement vs Tally  R07 unsettled orders   R08 settlement vs bank   R09 fee audit (rate card)
  R10 TCS rate and GSTR-8  R11 TDS vs 26AS        R12 ITC on Amazon fee invoices        R13 FBA inventory
  R14 open receivable bills not explained by any of the above
Every exception carries: rule, check, key (order / settlement / invoice / SKU), party, amount, what Tally says, what Amazon
says, the likely cause, the recommended action and an action type. Ledger / godown names and tolerances come from the
company's rules (thresholds of the use case), defaulting to the names in the mapping document.
"""
import datetime as dt, glob, math, os, re
import pandas as pd

DEF = {
    "receivable_ledger": "Amazon.in Seller Receivable", "payout_clearing": "Amazon Payout Clearing", "fees_clearing": "Amazon Fees Clearing",
    "reserve_ledger": "Amazon Reserve Held", "reimbursement_ledger": "Amazon Reimbursement Income",
    "tcs_ledgers": {"CGST": "TCS Receivable - CGST (s.52)", "SGST": "TCS Receivable - SGST (s.52)", "IGST": "TCS Receivable - IGST (s.52)"},
    "tds_ledger": "TDS Receivable - s.393(1) e-commerce (194-O)", "shipping_ledger": "Shipping Charges Recovered",
    "output_tax": {"CGST": "Output CGST", "SGST": "Output SGST", "IGST": "Output IGST"},
    "input_tax": {"CGST": "Input CGST", "SGST": "Input SGST", "IGST": "Input IGST"},
    # company-specific: found in the company's own Tally data (amazon_ops.tally_names) or set in the rules - never assumed
    "bank_ledger": "", "fba_godown": "", "own_godown": "", "home_state": "",
    "tol_rs": 0.01, "fee_tol_rs": 2.0, "tax_tol_rs": 1.0, "unsettled_days": 30, "return_days": 45, "bank_value_days": 1,
}


def _f(x):
    try:
        s = str(x).replace(",", "").strip()
        return float(s) if s not in ("", "nan", "None") else 0.0
    except Exception:
        return 0.0


def _d(s, fmts=("%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y", "%m/%d/%Y", "%d/%m/%Y", "%d/%m/%y", "%d-%b-%Y", "%d %b %Y")):
    s = str(s or "").strip()
    if not s or s == "nan": return None
    s0 = s[:10] if re.match(r"\d{4}-\d{2}-\d{2}", s) else s.split(" ")[0] if not re.match(r"\d{2} [A-Z][a-z]{2} \d{4}", s) else " ".join(s.split(" ")[:3])
    for f in fmts:
        try: return dt.datetime.strptime(s0, f).date()
        except Exception: pass
    return None


def r2(x): return round(float(x) + 0.0, 2)


# ------------------------------------------------------------------ Amazon / external files
class Src:
    def __init__(self, folder):
        self.folder = folder
        self.files = [p for p in glob.glob(os.path.join(folder, "**", "*"), recursive=True) if os.path.isfile(p)]
        self.missing = []

    def find(self, *pats):
        out = [p for p in self.files if any(re.search(pt, os.path.basename(p), re.I) for pt in pats)]
        return sorted(out)

    def read(self, what, *pats, sep=None):
        ps = self.find(*pats)
        if not ps: self.missing.append(what); return pd.DataFrame()
        fr = []
        for p in ps:
            s = sep or ("\t" if p.lower().endswith(".txt") else ",")
            df = pd.read_csv(p, sep=s, dtype=str, keep_default_na=False)
            df["_file"] = os.path.basename(p); fr.append(df)
        return pd.concat(fr, ignore_index=True)


def load_amazon(folder):
    S = Src(folder); A = {}
    A["mtr"] = S.read("Amazon tax report (MTR B2C / B2B)", r"^MTR_B2[BC]")
    A["orders"] = S.read("Amazon All Orders report", r"All_?Orders")
    A["stl"] = S.read("Amazon settlement reports (flat file V2)", r"^\d{8,}\.txt$")
    A["dr"] = S.read("Amazon Date Range / unified transaction report", r"UnifiedTransaction|DateRange")
    A["disb"] = S.read("Amazon disbursements", r"^Disbursements")
    A["taxinv"] = S.read("Amazon fee tax invoices", r"Tax_Invoice_Report")
    A["inbound"] = S.read("FBA inbound shipments", r"FBA_Inbound")
    A["ledger"] = S.read("FBA inventory ledger (detailed)", r"Inventory_Ledger_Detailed")
    A["ledger_sum"] = S.read("FBA inventory ledger (summary)", r"Inventory_Ledger_Summary")
    A["reimb"] = S.read("FBA reimbursements", r"^Reimbursements")
    A["removal"] = S.read("FBA removal orders", r"Removal_Order")
    A["fba_returns"] = S.read("FBA customer returns", r"FBA_Customer_Returns")
    A["listings"] = S.read("Active listings report", r"Active_Listings")
    A["ratecard"] = S.read("Amazon fee schedule / rate card", r"Fee_Schedule|Rate_Card")
    A["bank"] = S.read("Bank statement", r"Bank_Statement")
    A["gstr8"] = S.read("GSTR-8 (TCS credit)", r"GSTR-8")
    A["as26"] = S.read("Form 26AS / AIS (TDS)", r"26AS|AIS")
    A["gstr2b"] = S.read("GSTR-2B (Amazon fee invoices)", r"GSTR-2B")
    A["skus"] = S.read("SKU master", r"SKU_Master")
    A["own_returns"] = S.read("Own-warehouse returns receiving log", r"Returns_Receiving")
    A["_missing"] = S.missing; A["_files"] = len(S.files)
    return A


# ------------------------------------------------------------------ Tally side
def tally_frames(D, C):
    V = D["live"].copy(); L = D["L_live"].copy()
    I = D["inventory_lines"]; I = I[I["voucher_key"].isin(set(V["voucher_key"]))].copy()
    B = D["bill_allocations"]; B = B[B["voucher_key"].isin(set(V["voucher_key"]))].copy()
    for df, c in ((I, "amount"), (B, "amount"), (I, "actual_qty")): df[c] = df[c].map(_f)
    V["REFERENCE"] = V["REFERENCE"].fillna("").astype(str).str.strip(); V["NARRATION"] = V["NARRATION"].fillna("").astype(str)
    V["date"] = pd.to_datetime(V["txn_date"]).dt.date
    led = L.pivot_table(index="voucher_key", columns="ledger", values="a", aggfunc="sum").fillna(0.0)
    T = {"V": V, "L": L, "I": I, "B": B, "led": led}
    return T


def lsum(T, keys, ledger):
    """Signed amount of a ledger on the given vouchers (Tally sign: negative = Dr)."""
    if ledger not in T["led"].columns: return pd.Series(0.0, index=list(keys))
    return T["led"].reindex(list(keys))[ledger].fillna(0.0)


# ------------------------------------------------------------------ the reconciliation
class Recon:
    def __init__(self, D, A, C, asof):
        self.D, self.A, self.C, self.asof = D, A, dict(DEF, **(C or {})), asof
        self.T = tally_frames(D, self.C); self.ex = []; self.summary = {}; self.timing = []

    def add(self, rule, check, key, amount, tally, amazon, cause, action, atype, party="Amazon", sku="", sev=None, kind="exception", **kw):
        self.ex.append(dict(rule=rule, check=check, key=str(key), party=party, sku=sku, amount=r2(amount), tally=tally, amazon=amazon,
                            cause=cause, action=action, action_type=atype, severity=sev, kind=kind, **kw))

    def run(self):
        for f in (self.orders, self.refunds, self.settlements, self.unsettled, self.bank, self.fees, self.tcs, self.tds, self.itc,
                  self.inventory, self.receivable):
            try: f()
            except Exception as e:
                import traceback
                self.summary.setdefault("errors", []).append(f"{f.__name__}: {e} {traceback.format_exc()[-400:]}")
        return self

    # ---------------------------------------------------------------- helpers on Amazon data
    def sku_item(self):
        if hasattr(self, "_skuitem"): return self._skuitem
        m = {}
        S = self.A["skus"]
        if not S.empty:
            for r in S.to_dict("records"): m[r["SKU"]] = r.get("Item (Tally stock item)") or r.get("Item") or ""
        self._skuitem = m
        return m

    def mtr(self):
        if hasattr(self, "_mtr"): return self._mtr
        M = self.A["mtr"].copy()
        if M.empty: self._mtr = M; return M
        num = ["Invoice Amount", "Tax Exclusive Gross", "Total Tax Amount", "Quantity", "Cgst Tax", "Sgst Tax", "Igst Tax", "Utgst Tax",
               "Shipping Cgst Tax", "Shipping Sgst Tax", "Shipping Igst Tax", "Shipping Amount", "Shipping Amount Basis", "Principal Amount",
               "Principal Amount Basis", "Item Promo Discount", "Item Promo Discount Basis", "Item Promo Tax", "Shipping Promo Discount",
               "Shipping Promo Discount Basis", "Shipping Promo Tax", "Tcs Cgst Amount", "Tcs Sgst Amount", "Tcs Igst Amount", "Igst Rate", "Cgst Rate"]
        for c in num:
            if c in M: M[c] = M[c].map(_f)
        M["date"] = M["Invoice Date"].map(_d); M["state"] = M["Ship To State"].str.upper().str.strip()
        M["b2b"] = M["_file"].str.contains("B2B", case=False)
        M["gstin"] = M.get("Customer Bill To Gstid", pd.Series("", index=M.index)).fillna("").str.strip()
        self._mtr = M
        return M

    def sales(self):
        """Tally sales vouchers per Amazon order: invoice value, taxable, tax by head, qty by item, date, GSTIN, godown."""
        if hasattr(self, "_sales"): return self._sales
        C, T = self.C, self.T; V = T["V"]
        S = V[V["BASETYPE"] == "Sales"].copy()
        k = S["voucher_key"]
        S["inv"] = (-lsum(T, k, C["receivable_ledger"])).values
        S["ship"] = lsum(T, k, C["shipping_ledger"]).values
        for h, l in C["output_tax"].items(): S["t_" + h] = lsum(T, k, l).values
        S["tax"] = S[["t_CGST", "t_SGST", "t_IGST"]].sum(axis=1)
        I = T["I"][T["I"]["voucher_key"].isin(set(k))]
        S["taxable"] = S["voucher_key"].map(I.groupby("voucher_key")["amount"].sum()).fillna(0.0) + S["ship"]
        S["qty"] = S["voucher_key"].map(I.groupby("voucher_key").apply(lambda g: dict(g.groupby("item")["actual_qty"].sum()), include_groups=False))
        S["godown"] = S["voucher_key"].map(I.groupby("voucher_key")["godown"].first())
        S["order"] = S["REFERENCE"]
        self._sales = S
        return S

    def credit_notes(self):
        if hasattr(self, "_cn"): return self._cn
        C, T = self.C, self.T; V = T["V"]
        N = V[V["BASETYPE"] == "Credit Note"].copy()
        N["amt"] = lsum(T, N["voucher_key"], C["receivable_ledger"]).values
        I = T["I"][T["I"]["voucher_key"].isin(set(N["voucher_key"]))]
        N["qty"] = N["voucher_key"].map(I.groupby("voucher_key").apply(lambda g: dict(g.groupby("item")["actual_qty"].sum()), include_groups=False))
        N["godown"] = N["voucher_key"].map(I.groupby("voucher_key")["godown"].first())
        N["order"] = N["REFERENCE"]
        self._cn = N
        return N

    def _units(self, vouchers, sign):
        """Units by item on FBA-godown vouchers, signed as their effect on (Tally - Amazon) FBA stock."""
        out = {}
        for r in vouchers.itertuples():
            if getattr(r, "godown", "") != self.C["fba_godown"]: continue
            for k, v in (getattr(r, "qty", None) or {}).items(): out[k] = out.get(k, 0) + sign * v
        return out

    def orders(self):
        """R01 completeness, R02 accuracy, R03 GST classification, R04 cut-off - every Amazon shipment vs its Tally sales voucher."""
        M = self.mtr(); C = self.C; tol = max(C["tol_rs"], 0.011)
        if M.empty: return
        S = self.sales(); si = self.sku_item()
        sh = M[M["Transaction Type"] == "Shipment"].copy()
        sh["tax_cs"] = sh["Cgst Tax"] + sh["Sgst Tax"] + sh["Shipping Cgst Tax"] + sh["Shipping Sgst Tax"]
        sh["tax_i"] = sh["Igst Tax"] + sh["Shipping Igst Tax"]
        sh["item"] = sh["Sku"].map(si).fillna(sh["Sku"])
        g = sh.groupby("Order Id")
        O = g.agg(inv=("Invoice Amount", "sum"), taxable=("Tax Exclusive Gross", "sum"), tax=("Total Tax Amount", "sum"), invno=("Invoice Number", "first"),
                  date=("date", "first"), state=("state", "first"), b2b=("b2b", "max"), gstin=("gstin", "max"), promo=("Item Promo Discount", "sum"),
                  ship=("Shipping Amount", "sum"), chan=("Fulfillment Channel", "first"), tax_cs=("tax_cs", "sum"), tax_i=("tax_i", "sum"))
        O["qty"] = g.apply(lambda x: dict(x.groupby("item")["Quantity"].sum()), include_groups=False)
        O["promo_tax"] = g["Item Promo Tax"].sum() if "Item Promo Tax" in sh else 0
        self.summary["amazon_orders_shipped"] = len(O); self.summary["amazon_sales_value"] = r2(O["inv"].sum())
        self._O = O
        bo = S.groupby("order")
        # duplicates: more than one sales voucher for one order
        for oid, grp in bo:
            if len(grp) > 1 and oid:
                g2 = grp.sort_values("date")
                extra = g2.iloc[1:]
                self.add("R01", "Duplicate sales invoice", oid, extra["inv"].sum(),
                         f"{len(grp)} sales vouchers: " + ", ".join(f"{r.VOUCHERNUMBER} {r.date} Rs {r.inv:,.2f}" for r in g2.itertuples()),
                         f"1 shipment, invoice {O.at[oid, 'invno'] if oid in O.index else '-'}",
                         "The same Amazon order is booked twice - sales, GST and the receivable are overstated",
                         "Cancel the duplicate sales voucher in Tally (keep the one matching the Amazon invoice number)", "books_correction",
                         vouchers=", ".join(extra["VOUCHERNUMBER"]), fba_units=self._units(extra, -1))
        tally_orders = set(S["order"])
        for oid, o in O.iterrows():
            if oid not in tally_orders:
                self.add("R01", "Amazon shipment not booked in Tally", oid, o["inv"], "No sales voucher with this order ID",
                         f"Invoice {o['invno']} dated {o['date']} Rs {o['inv']:,.2f}",
                         "Sales invoice not entered - revenue, output GST and the receivable are understated",
                         "Book the sales invoice in Tally from the Amazon tax invoice", "books_correction",
                         fba_units={k: v for k, v in (o["qty"] or {}).items()} if str(o["chan"]).upper() == "AFN" else {})
        AO = self.A["orders"]; status = {}
        if not AO.empty: status = AO.groupby("amazon-order-id")["order-status"].first().to_dict()
        for oid, grp in bo:
            if oid in O.index: continue
            st = status.get(oid, "")
            if st.lower() == "cancelled":
                cause = "Order was cancelled on Amazon but a sales invoice was booked - sales and GST overstated"
                act = "Cancel / reverse the sales voucher in Tally"; chk = "Sales booked for a cancelled order"
            else:
                cause = "Sales voucher has no matching shipment in Amazon's tax report"
                act = "Check the order on Seller Central; reverse the voucher if no sale took place"; chk = "Sales voucher not found in Amazon"
            self.add("R01", chk, oid, grp["inv"].sum(), ", ".join(grp["VOUCHERNUMBER"]) + f" Rs {grp['inv'].sum():,.2f}",
                     f"Order status on Amazon: {st or 'not found'}", cause, act, "books_correction", vouchers=", ".join(grp["VOUCHERNUMBER"]),
                     fba_units=self._units(grp, -1))
        # one-to-one matched orders: R02 / R03 / R04
        one = S[S["order"].isin(O.index)].groupby("order").filter(lambda x: len(x) == 1).set_index("order")
        home = C["home_state"].upper()
        for oid, t in one.iterrows():
            o = O.loc[oid]
            d_inv = t["inv"] - o["inv"]
            # R02 quantity / value
            qt, qa = {k: v for k, v in (t["qty"] or {}).items() if v}, {k: v for k, v in (o["qty"] or {}).items() if v}
            if qt != qa:
                wrong_item = set(qt) != set(qa) and sum(qt.values()) == sum(qa.values())
                self.add("R02", "Wrong item (SKU) on the sales voucher" if wrong_item else "Quantity differs from the Amazon invoice", oid,
                         o["inv"] if wrong_item else abs(d_inv), f"{t['VOUCHERNUMBER']}: " + ", ".join(f"{k} x{v:g}" for k, v in qt.items()),
                         f"{o['invno']}: " + ", ".join(f"{k} x{v:g}" for k, v in qa.items()), ("A different stock item was invoiced - stock of both items is wrong" if wrong_item else "Quantity keyed wrongly - sales value and stock are wrong"),
                         "Correct the quantity on the sales voucher (or issue a credit / debit note)", "books_correction", vouchers=t["VOUCHERNUMBER"],
                         fba_units={k: qa.get(k, 0) - qt.get(k, 0) for k in set(qt) | set(qa)} if t["godown"] == C["fba_godown"] else {})
            elif abs(d_inv) > tol:
                promo = -o["promo"]
                if abs(d_inv - promo) <= 0.05 and promo:
                    chk, cause = "Promotion discount not applied", "Invoice booked at list price; Amazon's promotion discount was ignored - sales and GST overstated"
                elif abs(d_inv + o["ship"]) <= 0.05 and o["ship"]:
                    chk, cause = "Shipping charge not booked", "Shipping charged to the buyer was left out of the sales voucher - sales and GST understated"
                elif abs(t["taxable"] - o["taxable"]) <= 0.05 and abs(t["tax"] - o["tax"]) > tol:
                    chk, cause = "GST rate differs", "Taxable value agrees but GST differs - wrong GST rate on the item in Tally"
                else:
                    chk, cause = "Invoice value differs", "Sales voucher value differs from the Amazon invoice"
                self.add("R02", chk, oid, abs(d_inv), f"{t['VOUCHERNUMBER']}: Rs {t['inv']:,.2f} (taxable {t['taxable']:,.2f}, GST {t['tax']:,.2f})",
                         f"{o['invno']}: Rs {o['inv']:,.2f} (taxable {o['taxable']:,.2f}, GST {o['tax']:,.2f})", cause,
                         "Correct the sales voucher to the Amazon tax invoice", "books_correction", vouchers=t["VOUCHERNUMBER"], diff=r2(d_inv))
            elif abs(t["taxable"] - o["taxable"]) > 0.05 and abs(t["tax"] - o["tax"]) > 0.05:
                self.add("R02", "GST rate differs", oid, abs(t["tax"] - o["tax"]), f"{t['VOUCHERNUMBER']}: taxable {t['taxable']:,.2f}, GST {t['tax']:,.2f}",
                         f"{o['invno']}: taxable {o['taxable']:,.2f}, GST {o['tax']:,.2f}", "Same invoice total but a different GST rate - output GST wrong",
                         "Correct the GST rate on the stock item / voucher", "books_correction", vouchers=t["VOUCHERNUMBER"])
            # R03 tax type by ship-to state
            intra = o["state"] == home
            t_cs, t_i = abs(t["t_CGST"]) + abs(t["t_SGST"]), abs(t["t_IGST"])
            if home and ((intra and t_i > 0.05) or (not intra and t_cs > 0.05)):   # skipped when the company's GST state is unknown
                self.add("R03", "Wrong GST type (IGST vs CGST/SGST)", oid, t["tax"], f"{t['VOUCHERNUMBER']}: " + ("IGST" if t_i else "CGST+SGST") + f" Rs {t['tax']:,.2f}, place of supply {t['PLACEOFSUPPLY']}",
                         f"Ship-to {o['state'].title()} -> " + ("CGST+SGST" if intra else "IGST"), "Tax type does not follow the buyer's ship-to state",
                         "Correct the place of supply / tax ledgers on the voucher; amend in GSTR-1", "gst_correction", vouchers=t["VOUCHERNUMBER"])
            elif str(t["PLACEOFSUPPLY"]).strip().upper() not in ("", "NAN") and str(t["PLACEOFSUPPLY"]).strip().upper() != o["state"]:
                self.add("R03", "Place of supply differs from ship-to state", oid, t["tax"], f"{t['VOUCHERNUMBER']}: place of supply {t['PLACEOFSUPPLY']}",
                         f"Ship-to {o['state'].title()}", "Place of supply keyed wrongly", "Correct the place of supply; amend in GSTR-1", "gst_correction", vouchers=t["VOUCHERNUMBER"])
            if o["b2b"] and o["gstin"] and str(t.get("PARTYGSTIN") or "").strip() in ("", "nan"):
                self.add("R03", "B2B order booked without the buyer's GSTIN", oid, o["taxable"], f"{t['VOUCHERNUMBER']}: no buyer GSTIN (reported as B2C)",
                         f"Amazon Business order, buyer GSTIN {o['gstin']}", "Buyer cannot claim input credit; GSTR-1 table 4 understated",
                         "Add the buyer GSTIN to the voucher and report it as B2B in GSTR-1", "gst_correction", vouchers=t["VOUCHERNUMBER"])
            # R04 cut-off
            if o["date"] and t["date"] and (o["date"].year, o["date"].month) != (t["date"].year, t["date"].month):
                self.add("R04", "Invoice booked in a different month", oid, t["inv"], f"{t['VOUCHERNUMBER']} dated {t['date']}",
                         f"Amazon invoice {o['invno']} dated {o['date']}", "Cut-off error - sales and GST fall in the wrong month",
                         "Change the voucher date to the Amazon invoice date (GSTR-1 period)", "books_correction", vouchers=t["VOUCHERNUMBER"])

    def refunds(self):
        """R05 - every Amazon refund vs its Tally credit note (by order ID), and credit notes with no Amazon refund."""
        M = self.mtr(); C = self.C
        if M.empty: return
        rf = M[M["Transaction Type"] == "Refund"].copy(); rf["item"] = rf["Sku"].map(self.sku_item()).fillna(rf["Sku"])
        g = rf.groupby("Order Id")
        R = g.agg(amt=("Invoice Amount", "sum"), cn=("Credit Note No", "first"), date=("date", "first"), chan=("Fulfillment Channel", "first"))
        R["amt"] = -R["amt"]
        R["qty"] = g.apply(lambda x: dict(x.groupby("item")["Quantity"].sum()), include_groups=False)
        self._R = R
        N = self.credit_notes(); bn = N.groupby("order")
        self.summary["amazon_refunds"] = len(R); self.summary["amazon_refund_value"] = r2(R["amt"].sum())
        for oid, r in R.iterrows():
            if oid not in bn.groups:
                self.add("R05", "Amazon refund without a credit note", oid, r["amt"], "No credit note for this order",
                         f"Refund {r['cn']} dated {r['date']} Rs {r['amt']:,.2f}", "Refund not booked - sales, GST and the receivable are overstated",
                         "Book the credit note in Tally from Amazon's credit note", "books_correction", afn_refund=str(r["chan"]).upper() == "AFN", refund_qty=r["qty"])
                continue
            n = bn.get_group(oid); ta = n["amt"].sum()
            if len(n) > 1:
                self.add("R05", "Duplicate credit note", oid, ta - r["amt"], ", ".join(f"{x.VOUCHERNUMBER} Rs {x.amt:,.2f}" for x in n.itertuples()),
                         f"One refund {r['cn']} Rs {r['amt']:,.2f}", "The same refund is booked twice - sales understated", "Cancel the duplicate credit note",
                         "books_correction", vouchers=", ".join(n["VOUCHERNUMBER"].iloc[1:]), fba_units=self._units(n.iloc[1:], 1))
            elif abs(ta - r["amt"]) > max(C["tol_rs"], 0.011):
                self.add("R05", "Credit note amount differs from the refund", oid, abs(ta - r["amt"]), f"{n['VOUCHERNUMBER'].iloc[0]} Rs {ta:,.2f}",
                         f"Refund {r['cn']} Rs {r['amt']:,.2f}", "Credit note value differs from Amazon's refund",
                         "Correct the credit note to Amazon's credit note", "books_correction", vouchers=n["VOUCHERNUMBER"].iloc[0], diff=r2(ta - r["amt"]))
        for oid, n in bn:
            if oid not in R.index:
                self.add("R05", "Credit note with no Amazon refund", oid, n["amt"].sum(), ", ".join(f"{x.VOUCHERNUMBER} Rs {x.amt:,.2f}" for x in n.itertuples()),
                         "No refund for this order in Amazon's tax report", "Credit note booked without a refund - sales understated",
                         "Check the order on Seller Central; cancel the credit note if no refund was made", "books_correction", vouchers=", ".join(n["VOUCHERNUMBER"]),
                         fba_units=self._units(n, 1))

    # ---------------------------------------------------------------- settlements
    def stl(self):
        if hasattr(self, "_stl"): return self._stl
        S = self.A["stl"].copy()
        if S.empty: self._stl = (S, pd.DataFrame()); return self._stl
        H = S[S["total-amount"].astype(str).str.strip() != ""].copy()
        H = H.groupby("settlement-id").agg(start=("settlement-start-date", "first"), end=("settlement-end-date", "first"),
                                            deposit=("deposit-date", "first"), total=("total-amount", "first"))
        for c in ("start", "end", "deposit"): H[c] = H[c].map(_d)
        H["total"] = H["total"].map(_f)
        Lx = S[S["transaction-type"].astype(str).str.strip() != ""].copy()
        Lx["amt"] = Lx["amount"].map(_f); Lx["qty"] = Lx["quantity-purchased"].map(_f)
        Lx["posted"] = Lx["posted-date"].map(_d)
        self._stl = (Lx, H)
        return self._stl

    def settlements(self):
        """R06 - each Amazon settlement vs its Tally settlement journal, head by head; the difference is traced to the line."""
        C, T = self.C, self.T; Lx, H = self.stl()
        if H.empty: return
        V = T["V"]; J = V[(V["BASETYPE"] == "Journal") & V["REFERENCE"].isin(set(H.index))]
        self.summary["settlements"] = len(H); self.summary["settlement_total"] = r2(H["total"].sum())
        tcs_l = C["tcs_ledgers"]; tds_l = C["tds_ledger"]
        for sid, h in H.iterrows():
            x = Lx[Lx["settlement-id"] == sid]
            j = J[J["REFERENCE"] == sid]
            if j.empty:
                self.add("R06", "Settlement not booked in Tally", sid, h["total"], "No settlement journal with this settlement ID",
                         f"Settlement {h['start']} to {h['end']}, deposit {h['deposit']}, total Rs {h['total']:,.2f}",
                         "Fees, TCS / TDS and order collections of this settlement are missing from the books",
                         "Book the settlement journal from the settlement report", "books_correction")
                continue
            if len(j) > 1:
                self.add("R06", "Settlement booked twice", sid, h["total"], ", ".join(j["VOUCHERNUMBER"]), f"One settlement, total Rs {h['total']:,.2f}",
                         "The settlement journal is duplicated", "Cancel the duplicate journal", "books_correction", vouchers=", ".join(j["VOUCHERNUMBER"].iloc[1:]))
            k = j["voucher_key"]
            ot = x[x["transaction-type"] == "other-transaction"]
            def sm(mask): return float(x.loc[mask, "amt"].sum())
            ad = x["amount-description"]; at = x["amount-type"]
            heads = {
                "Net payout (total)": (h["total"], -float(lsum(T, k, C["payout_clearing"]).sum())),
                "TCS - CGST": (-sm(ad == "TCS-CGST"), -float(lsum(T, k, tcs_l["CGST"]).sum())),
                "TCS - SGST": (-sm(ad == "TCS-SGST"), -float(lsum(T, k, tcs_l["SGST"]).sum())),
                "TCS - IGST": (-sm(ad == "TCS-IGST"), -float(lsum(T, k, tcs_l["IGST"]).sum())),
                "TDS (194-O)": (-sm(ad.str.startswith("TDS")), -float(lsum(T, k, tds_l).sum())),
                "Amazon fees": (-sm((at == "ItemFees") | ad.isin(["Storage Fee", "Cost of Advertising", "LightningDealFee", "RemovalComplete"])),
                                -float(lsum(T, k, C["fees_clearing"]).sum())),
                "Reserve movement": (-sm(ad.str.contains("Reserve")), -float(lsum(T, k, C["reserve_ledger"]).sum())),
                "Reimbursements": (sm(ad.str.startswith("WAREHOUSE")), float(lsum(T, k, C["reimbursement_ledger"]).sum())),
                "Order collections (net of refunds)": (sm(at.isin(["ItemPrice", "Promotion"])), float(lsum(T, k, C["receivable_ledger"]).sum())),
            }
            tol = max(C["tol_rs"], 0.011)
            diffs = {hd: tl - az for hd, (az, tl) in heads.items() if hd != "Net payout (total)" and abs(tl - az) > tol}
            used = set()
            # an amount booked to the wrong head shows as two equal and opposite differences in the same journal
            for a_ in list(diffs):
                for b_ in list(diffs):
                    if a_ >= b_ or a_ in used or b_ in used: continue
                    if abs(diffs[a_] + diffs[b_]) <= tol:
                        over, under = (a_, b_) if diffs[a_] > 0 else (b_, a_)
                        used |= {a_, b_}
                        self.add("R06", "Settlement amount posted to the wrong ledger", sid, abs(diffs[a_]),
                                 f"{j['VOUCHERNUMBER'].iloc[0]}: {over} Rs {heads[over][1]:,.2f}, {under} Rs {heads[under][1]:,.2f}",
                                 f"Settlement {sid}: {over} Rs {heads[over][0]:,.2f}, {under} Rs {heads[under][0]:,.2f}",
                                 f"Rs {abs(diffs[a_]):,.2f} of {under} was booked as {over}",
                                 f"Pass a rectification journal: move Rs {abs(diffs[a_]):,.2f} from {over} to {under}", "books_correction",
                                 vouchers=j["VOUCHERNUMBER"].iloc[0], head=f"{under} -> {over}", diff=r2(diffs[a_]))
            rest = {h_: d_ for h_, d_ in diffs.items() if h_ not in used}
            if len(rest) > 2 and abs(sum(rest.values())) <= tol * len(rest):
                over = [h_ for h_, d_ in rest.items() if d_ > 0]; under = [h_ for h_, d_ in rest.items() if d_ < 0]
                amt = sum(d_ for d_ in rest.values() if d_ > 0); used |= set(rest)
                self.add("R06", "Settlement amount posted to the wrong ledger", sid, amt,
                         f"{j['VOUCHERNUMBER'].iloc[0]}: " + ", ".join(f"{h_} Rs {heads[h_][1]:,.2f}" for h_ in over + under),
                         f"Settlement {sid}: " + ", ".join(f"{h_} Rs {heads[h_][0]:,.2f}" for h_ in over + under),
                         f"Rs {amt:,.2f} of {' + '.join(under)} was booked as {' + '.join(over)}",
                         f"Pass a rectification journal: move Rs {amt:,.2f} from {' + '.join(over)} to {' + '.join(under)}", "books_correction",
                         vouchers=j["VOUCHERNUMBER"].iloc[0], head=f"{' + '.join(under)} -> {' + '.join(over)}", diff=r2(amt))
            for head, dfr in diffs.items():
                if head in used: continue
                az, tl = heads[head]
                cand = ot[(ot["amt"].abs() - abs(dfr)).abs() <= 0.011]
                line = f"{cand.iloc[0]['amount-description']} Rs {cand.iloc[0]['amt']:,.2f} posted {cand.iloc[0]['posted']}" if not cand.empty else ""
                if line:
                    chk, cause, act = f"Settlement line not booked - {cand.iloc[0]['amount-description']}", f"Settlement line not booked: {line}", "Pass the missing entry in the settlement journal"
                else:
                    chk, cause, act = f"Settlement journal differs - {head}", f"{head} in the journal differs from the settlement", "Correct the settlement journal to the settlement report"
                self.add("R06", chk, sid, abs(dfr), f"{j['VOUCHERNUMBER'].iloc[0]}: {head} Rs {tl:,.2f}",
                         f"Settlement {sid}: {head} Rs {az:,.2f}", cause, act, "books_correction", vouchers=j["VOUCHERNUMBER"].iloc[0], head=head, diff=r2(dfr))
            az, tl = heads["Net payout (total)"]
            explained = sum(e.get("diff", 0) for e in self.ex if e["rule"] == "R06" and e["key"] == sid and e["check"].startswith("Settlement line not booked"))
            if abs(tl - az) > tol and abs(abs(tl - az) - abs(explained)) > tol:
                self.add("R06", "Settlement journal differs - net payout", sid, abs(tl - az), f"Payout clearing Rs {tl:,.2f}", f"Settlement total Rs {az:,.2f}",
                         "Net payout booked differs from the settlement total", "Correct the settlement journal", "books_correction", vouchers=j["VOUCHERNUMBER"].iloc[0])

    def unsettled(self):
        """R07 - shipped orders Amazon has not paid (no Order line in any settlement / the Date Range report) after N days;
        and orders paid at a different value than invoiced."""
        C = self.C; M = self.mtr(); Lx, H = self.stl()
        if M.empty or Lx.empty: return
        if not hasattr(self, "_O"): self.orders_only()
        O = self._O
        paid = Lx[Lx["transaction-type"] == "Order"]
        DR = self.A["dr"]
        dr_orders = set(DR.loc[DR["type"].str.strip() == "Order", "order id"]) if not DR.empty else set()
        po = paid[paid["amount-type"].isin(["ItemPrice", "Promotion"])].groupby("order-id")["amt"].sum()
        end = self.asof
        for oid, o in O.iterrows():
            if oid in po.index or oid in dr_orders:
                if oid in po.index and abs(po[oid] - o["inv"]) > 0.05:
                    self.add("R07", "Amazon paid a different amount than invoiced", oid, abs(o["inv"] - po[oid]), f"Invoice {o['invno']} Rs {o['inv']:,.2f}",
                             f"Settled Rs {po[oid]:,.2f}", "Amazon's settlement for the order differs from the invoice value",
                             "Raise a case with Amazon Seller Support for the short payment", "amazon_claim", diff=r2(po[oid] - o["inv"]))
                continue
            age = (end - o["date"]).days if o["date"] else 0
            if age > C["unsettled_days"]:
                self.add("R07", "Order shipped but not paid by Amazon", oid, o["inv"], f"Invoice {o['invno']} dated {o['date']}",
                         f"No Order transaction in any settlement ({age} days since shipment)", "Amazon has not settled this order",
                         "Raise a case with Amazon Seller Support quoting the order ID and invoice", "amazon_claim", age=age)
            else:
                self.timing.append(dict(rule="R07", key=oid, amount=r2(o["inv"]), what=f"Shipped {o['date']}, not settled yet ({age} days) - within {C['unsettled_days']} days"))

    def orders_only(self):
        n = len(self.ex); self.orders(); del self.ex[n:]

    def bank(self):
        """R08 - Amazon disbursements vs Tally receipts vs the bank statement (by settlement ID and UTR)."""
        C, T = self.C, self.T; Db = self.A["disb"]
        if Db.empty: return
        V = T["V"]; Lx, H = self.stl()
        Db = Db.copy(); Db["amt"] = Db["Amount (INR)"].map(_f); Db["date"] = Db["Disbursement date"].map(_d)
        Db["utr"] = Db["Trace ID / UTR"].str.strip(); Db["sid"] = Db["Settlement ID"].str.strip()
        Rc = V[V["BASETYPE"] == "Receipt"].copy()
        Rc["bank_amt"] = (-lsum(T, Rc["voucher_key"], C["bank_ledger"])).values
        Rc["utr"] = Rc["NARRATION"].str.extract(r"UTR\s*([A-Z0-9]+)", expand=False).fillna("")
        Bk = self.A["bank"].copy()
        if not Bk.empty:
            Bk["dep"] = Bk["Deposit Amt."].map(_f); Bk["ref"] = Bk["Chq./Ref.No."].fillna("").str.strip(); Bk["date"] = Bk["Date"].map(_d)
        bank_by_utr = {r["ref"]: r for r in Bk.to_dict("records")} if not Bk.empty else {}
        amz_rc = Rc[Rc["REFERENCE"].isin(set(Db["sid"])) | Rc["NARRATION"].str.contains("Amazon", case=False)]
        for d in Db.to_dict("records"):
            rc = amz_rc[(amz_rc["REFERENCE"] == d["sid"]) | ((amz_rc["utr"] == d["utr"]) & (d["utr"] != ""))]
            bk = bank_by_utr.get(d["utr"])
            ok = str(d.get("Status", "")).strip().lower() == "succeeded"
            if not ok:
                if not rc.empty:
                    self.add("R08", "Receipt booked for a failed disbursement", d["sid"], rc["bank_amt"].sum(), ", ".join(f"{r.VOUCHERNUMBER} Rs {r.bank_amt:,.2f}" for r in rc.itertuples()),
                             f"Disbursement {d['utr']} Rs {d['amt']:,.2f} - status {d.get('Status')}", "Amazon's payout failed but the money is shown as received in the bank book",
                             "Reverse the receipt and follow up with Amazon for the re-payout (check the bank account on Seller Central)", "amazon_claim",
                             vouchers=", ".join(rc["VOUCHERNUMBER"]))
                else:
                    self.add("R08", "Disbursement failed - payout pending", d["sid"], d["amt"], "No receipt (correct)", f"Disbursement {d['utr']} Rs {d['amt']:,.2f} failed",
                             "Amazon could not pay this settlement into the bank", "Ask Amazon to re-initiate the payout; check bank details on Seller Central", "amazon_claim")
                continue
            if rc.empty:
                if d["amt"] == 0: continue
                self.add("R08", "Disbursement not booked in Tally", d["sid"], d["amt"], "No receipt for this settlement",
                         f"Disbursement {d['utr']} Rs {d['amt']:,.2f} on {d['date']}" + (f"; in bank on {bk['date']}" if bk else ""),
                         "Money received from Amazon not entered in the bank book", "Book the receipt (Dr bank, Cr Amazon Payout Clearing)", "books_correction")
            else:
                if len(rc) > 1:
                    self.add("R08", "Disbursement booked twice", d["sid"], rc["bank_amt"].sum() - d["amt"], ", ".join(f"{r.VOUCHERNUMBER} Rs {r.bank_amt:,.2f}" for r in rc.itertuples()),
                             f"One disbursement {d['utr']} Rs {d['amt']:,.2f}", "The same payout is booked twice - bank balance overstated", "Cancel the duplicate receipt",
                             "books_correction", vouchers=", ".join(rc["VOUCHERNUMBER"].iloc[1:]))
                elif abs(rc["bank_amt"].iloc[0] - d["amt"]) > max(C["tol_rs"], 0.011):
                    self.add("R08", "Receipt amount differs from the disbursement", d["sid"], abs(rc["bank_amt"].iloc[0] - d["amt"]),
                             f"{rc['VOUCHERNUMBER'].iloc[0]} Rs {rc['bank_amt'].iloc[0]:,.2f}", f"Disbursement {d['utr']} Rs {d['amt']:,.2f}",
                             "Receipt keyed at a different amount", "Correct the receipt to the disbursement amount", "books_correction", vouchers=rc["VOUCHERNUMBER"].iloc[0])
            if d["amt"] and not Bk.empty:
                if not bk:
                    if d["date"] and (self.asof - d["date"]).days <= C["bank_value_days"] + 1:
                        self.timing.append(dict(rule="R08", key=d["sid"], amount=r2(d["amt"]), what=f"Disbursed {d['date']} - in transit to the bank at period end"))
                    else:
                        self.add("R08", "Disbursement not credited in the bank", d["sid"], d["amt"], "Receipt booked" if not rc.empty else "No receipt",
                                 f"Disbursement {d['utr']} Rs {d['amt']:,.2f} on {d['date']} - not in the bank statement", "Payout not received in the bank",
                                 "Ask Amazon for the payment trace and check with the bank", "amazon_claim")
                elif abs(bk["dep"] - d["amt"]) > max(C["tol_rs"], 0.011):
                    self.add("R08", "Bank credit differs from the disbursement", d["sid"], abs(bk["dep"] - d["amt"]), f"Bank credit Rs {bk['dep']:,.2f} on {bk['date']}",
                             f"Disbursement Rs {d['amt']:,.2f}", "Amount credited differs", "Check with the bank / Amazon", "amazon_claim")
        # Amazon receipts in Tally that match no disbursement
        known = set(Db["sid"]) | set(Db["utr"])
        for r in amz_rc.itertuples():
            if r.REFERENCE not in known and r.utr not in known:
                self.add("R08", "Receipt with no Amazon disbursement", r.REFERENCE or r.VOUCHERNUMBER, r.bank_amt, f"{r.VOUCHERNUMBER} Rs {r.bank_amt:,.2f} ({r.NARRATION[:60]})",
                         "No matching disbursement", "Receipt does not match any Amazon payout", "Check the bank statement; reverse if not received", "books_correction", vouchers=r.VOUCHERNUMBER)

    # ---------------------------------------------------------------- fee audit
    def ratecard(self):
        """The seller's rate card -> fee rules. Read from the Fee Schedule file; nothing assumed when a row is missing."""
        RC = self.A["ratecard"]; r = {"referral": {}, "closing": [], "gst": 0.18}
        if RC.empty: return None
        def rs(s):
            m = re.findall(r"Rs\s*([\d,.]+)", str(s)); return [float(x.replace(",", "")) for x in m]
        for x in RC.to_dict("records"):
            fee, ap, val = str(x.get("Fee", "")), str(x.get("Applies to", "")), str(x.get("Rate / amount (excl GST)", ""))
            bas = str(x.get("Basis", ""))
            g = re.search(r"(\d+)%", str(x.get("GST", "")))
            if g: r["gst"] = int(g.group(1)) / 100
            if fee.lower().startswith("referral"):
                m = re.search(r"([\d.]+)%", val)
                if m: r["referral"][ap.strip()] = float(m.group(1)) / 100
            elif fee.lower().startswith("fixed closing"):
                lim = rs(ap); fba = re.search(r"FBA\s*Rs\s*([\d.]+)", val); es = re.search(r"Easy Ship\s*Rs\s*([\d.]+)", val)
                r["closing"].append((lim[0] if lim and "above" not in ap.lower() else 1e12, float(fba.group(1)) if fba else None, float(es.group(1)) if es else None))
            elif fee.lower().startswith("easy ship weight"):
                v = rs(val)
                if "first" in bas.lower() and v: r["es_first"] = v[0]
                elif "additional" in bas.lower() and v: r["es_next"] = v[0]
            elif fee.lower().startswith("fba pick"):
                v = rs(val); r["fba_pick"] = v[0] if v else None
            elif fee.lower().startswith("fba weight"):
                v = rs(val); b = bas.lower()
                if "up to 500" in b: r["fba_w1"] = v[0]
                elif "500 g - 1" in b or "1 kg" in b and "additional" not in b: r["fba_w2"] = v[0]
                elif "additional" in b: r["fba_wn"] = v[0]
            elif fee.lower().startswith("refund admin"):
                m = re.search(r"(\d+)%", bas + " " + val); mx = rs(val)
                r["refund_pct"] = float(m.group(1)) / 100 if m else None; r["refund_max"] = mx[0] if mx else None
        r["closing"].sort()
        return r

    def fees(self):
        """R09 - every referral, closing, FBA and Easy Ship fee recomputed from the rate card, the SKU's category and weight;
        duplicate fee lines. Differences above the per-line tolerance are summed by SKU and fee type."""
        C = self.C; Lx, H = self.stl(); rc = self.ratecard()
        if Lx.empty: return
        if not rc: self.summary.setdefault("missing", []).append("Fee audit: rate card not found"); return
        Ls = self.A["listings"]; Sk = self.A["skus"]
        cat, wt = {}, {}
        if not Ls.empty:
            cat.update(dict(zip(Ls["seller-sku"], Ls["category"]))); wt.update({k: _f(v) for k, v in zip(Ls["seller-sku"], Ls["item-package-weight-kg"])})
        if not Sk.empty:
            for x in Sk.to_dict("records"):
                cat.setdefault(x["SKU"], x.get("Category", "")); wt.setdefault(x["SKU"], _f(x.get("Package weight kg")))
        g1 = 1 + rc["gst"]; tol = C["fee_tol_rs"]
        o = Lx[Lx["transaction-type"] == "Order"]
        price = o[o["amount-type"].isin(["ItemPrice", "Promotion"])].groupby("order-item-code")["amt"].sum()      # referral: net of promotions
        list_price = o[o["amount-type"] == "ItemPrice"].groupby("order-item-code")["amt"].sum()                   # closing-fee band: item price before promotions
        qty = o[(o["amount-type"] == "ItemPrice") & (o["amount-description"] == "Principal")].groupby("order-item-code")["qty"].first()
        owt = o[(o["amount-type"] == "ItemPrice") & (o["amount-description"] == "Principal")].assign(w=lambda x: x["sku"].map(wt) * x["qty"]).groupby("order-id")["w"].sum()
        f = o[o["amount-type"] == "ItemFees"].copy()
        f["price"] = f["order-item-code"].map(price); f["list_price"] = f["order-item-code"].map(list_price); f["q"] = f["order-item-code"].map(qty).fillna(1); f["w"] = f["sku"].map(wt)
        f["rate"] = f["sku"].map(cat).map(rc["referral"])
        def expected(r):
            d = r["amount-description"]; fba = r["fulfillment-id"] == "AFN"
            if d == "Commission": return None if pd.isna(r["rate"]) else -r["rate"] * r["price"] * g1
            if d == "FixedClosingFee":
                u = r["list_price"] / r["q"] if r["q"] else r["list_price"]
                for lim, a, e in rc["closing"]:
                    if u <= lim: return -((a if fba else e) or 0) * r["q"] * g1
            if d == "FBAPerUnitFulfillmentFee" and rc.get("fba_pick") is not None: return -rc["fba_pick"] * r["q"] * g1
            if d == "FBAWeightBasedFee" and rc.get("fba_w1") is not None and not pd.isna(r["w"]):
                x = r["w"]; v = rc["fba_w1"] if x <= .5 else rc["fba_w2"] if x <= 1 else rc["fba_w2"] + rc["fba_wn"] * math.ceil(x - 1)
                return -v * r["q"] * g1
            if d == "EasyShipWeightHandlingFee" and rc.get("es_first") is not None:
                sw = owt.get(r["order-id"], 0)
                return -(rc["es_first"] + rc["es_next"] * math.ceil(max(sw - .5, 0) / .5 - 1e-9)) * g1
            return None
        import math
        f["exp"] = f.apply(expected, axis=1)
        dup = f.duplicated(["settlement-id", "order-item-code", "amount-description"], keep="first")
        for r in f[dup].itertuples():
            self.add("R09", "Duplicate fee charged", f"{r[f.columns.get_loc('order-id') + 1]}", -r.amt,
                     f"{r[f.columns.get_loc('amount-description') + 1]} Rs {-r.amt:,.2f} charged twice", f"Settlement {r[f.columns.get_loc('settlement-id') + 1]}, SKU {r.sku}",
                     "Amazon charged the same fee twice on one order item", "Raise a case with Amazon Seller Support to reverse the duplicate fee", "amazon_claim", sku=r.sku)
        f = f[~dup & f["exp"].notna()]
        f["over"] = f["exp"] - f["amt"]          # positive = charged more than the rate card
        bad = f[f["over"].abs() > tol]
        self.summary["fee_lines_checked"] = int(len(f)); self.summary["fee_lines_wrong"] = int(len(bad))
        for (sku, desc), g in bad.groupby(["sku", "amount-description"]):
            ov = g["over"].sum()
            if ov <= 0: continue       # undercharged by Amazon: not a claim
            self.add("R09", f"Fee overcharged - {desc}", f"{sku} | {desc}", ov, f"Expected Rs {-g['exp'].sum():,.2f} on {len(g)} order lines (rate card)",
                     f"Charged Rs {-g['amt'].sum():,.2f} ({g['order-id'].nunique()} orders, {g['posted'].min()} to {g['posted'].max()})",
                     f"{desc} charged above the rate card for SKU {sku} (category {cat.get(sku, '?')}, weight {wt.get(sku, '?')} kg)",
                     "Raise a fee-dispute case with Amazon Seller Support with the order list; check the SKU's category / weight on Seller Central",
                     "amazon_claim", sku=sku, lines=len(g), orders=", ".join(g["order-id"].unique()[:20]))
        # refund administration fee
        rf = Lx[Lx["transaction-type"] == "Refund"]
        if rc.get("refund_pct") and not rf.empty:
            comm = o[o["amount-description"] == "Commission"].groupby("order-id")["amt"].sum()
            rfc = rf[rf["amount-description"] == "RefundCommission"]
            for r in rfc.itertuples():
                ref_back = rf[(rf["order-id"] == r[rf.columns.get_loc("order-id") + 1]) & (rf["amount-description"] == "Commission")]["amt"].sum()
                exp_ = -min(abs(ref_back) / g1 * rc["refund_pct"], rc["refund_max"] or 1e9) * g1
                if r.amt - exp_ < -tol:
                    self.add("R09", "Fee overcharged - RefundCommission", f"{r[rf.columns.get_loc('order-id') + 1]}", exp_ - r.amt,
                             f"Expected Rs {-exp_:,.2f}", f"Charged Rs {-r.amt:,.2f}", "Refund administration fee above the rate card",
                             "Raise a fee-dispute case with Amazon", "amazon_claim", sku=r.sku)

    # ---------------------------------------------------------------- TCS / TDS / ITC
    def tcs(self):
        """R10 - TCS withheld at 0.5% of net taxable value (settlement lines) and GSTR-8 by month vs the MTR's TCS."""
        C = self.C; Lx, H = self.stl(); tol = C["tax_tol_rs"]
        if not Lx.empty:
            x = Lx[Lx["transaction-type"].isin(["Order", "Refund"])]
            taxable = x[x["amount-description"].isin(["Principal", "Shipping"])].groupby(["settlement-id", "transaction-type", "order-item-code"])["amt"].sum()
            tcs = x[x["amount-description"].str.startswith("TCS")].groupby(["settlement-id", "transaction-type", "order-item-code"])["amt"].sum()
            j = pd.concat([taxable.rename("tx"), tcs.rename("tcs")], axis=1).fillna(0.0)
            j["exp"] = -0.005 * j["tx"]; j["d"] = j["tcs"] - j["exp"]
            for sid, g in j.groupby(level=0):
                d = g["d"].sum()
                if abs(d) > tol and (g["d"].abs() > 0.05).sum() >= 1:
                    bad = g[g["d"].abs() > 0.05]
                    self.add("R10", "TCS withheld at the wrong rate", sid, abs(d), f"Expected TCS Rs {-g['exp'].sum():,.2f} (0.5% of net taxable Rs {g['tx'].sum():,.2f})",
                             f"Withheld Rs {-g['tcs'].sum():,.2f} ({len(bad)} lines differ)", "Amazon withheld TCS at a rate other than 0.5%",
                             "Raise a case with Amazon for the excess TCS / check the credit in GSTR-2A (TCS)", "amazon_claim", diff=r2(d))
        M = self.mtr(); G8 = self.A["gstr8"]
        if M.empty or G8.empty: return
        M = M.copy(); M["per"] = M["date"].map(lambda d: d.strftime("%m%Y") if d else "")
        sgn = M["Transaction Type"].map({"Shipment": 1, "Refund": 1}).fillna(1)
        mt = M.groupby("per")[["Tcs Igst Amount", "Tcs Cgst Amount", "Tcs Sgst Amount"]].sum()
        for r in G8.to_dict("records"):
            per = str(r["Tax period"]).zfill(6)
            if per not in mt.index: continue
            exp = mt.loc[per]; got = {"IGST": _f(r["Integrated Tax"]), "CGST": _f(r["Central Tax"]), "SGST": _f(r["State/UT Tax"])}
            e = {"IGST": exp["Tcs Igst Amount"], "CGST": exp["Tcs Cgst Amount"], "SGST": exp["Tcs Sgst Amount"]}
            d = {h: got[h] - e[h] for h in got}
            if any(abs(v) > tol for v in d.values()):
                tot = sum(d.values())
                self.add("R10", "GSTR-8 TCS differs from Amazon's tax report", f"{per[:2]}-{per[2:]}", abs(tot),
                         "MTR TCS: " + ", ".join(f"{h} Rs {e[h]:,.2f}" for h in e), "GSTR-8: " + ", ".join(f"{h} Rs {got[h]:,.2f}" for h in got),
                         "TCS credit reported by Amazon in GSTR-8 " + ("is short" if tot < 0 else "is more") + " than the TCS on the month's sales",
                         "Ask Amazon to amend GSTR-8; claim only the credit shown in the electronic cash ledger", "amazon_claim", diff=r2(tot))

    def tds(self):
        """R11 - TDS (194-O / s.393) withheld in settlements vs the TDS credit shown in Form 26AS / AIS, by month."""
        C = self.C; Lx, H = self.stl(); A26 = self.A["as26"]
        if Lx.empty or A26.empty: return
        t = Lx[Lx["amount-description"].str.startswith("TDS")].groupby("settlement-id")["amt"].sum()
        S = H.join(t.rename("tds")).fillna(0.0)
        S["txn"] = S["end"].map(lambda d: d - dt.timedelta(days=1) if d else None)
        S["mon"] = S["txn"].map(lambda d: d.strftime("%Y-%m") if d else "")
        A26 = A26.copy(); A26["d"] = A26["Transaction Date"].map(_d); A26["mon"] = A26["d"].map(lambda d: d.strftime("%Y-%m") if d else "")
        A26["dep"] = A26["TDS Deposited"].map(_f)
        a = A26.groupby("mon")["dep"].sum(); s = (-S.groupby("mon")["tds"].sum())
        for mon in sorted(set(a.index) | set(s.index)):
            d = a.get(mon, 0.0) - s.get(mon, 0.0)
            if abs(d) > C["tax_tol_rs"]:
                miss = [sid for sid, r in S[S["mon"] == mon].iterrows() if r["txn"] not in set(A26["d"])]
                self.add("R11", "TDS not reflected in 26AS" if d < 0 else "26AS TDS exceeds TDS withheld", mon, abs(d),
                         f"TDS withheld in settlements: Rs {s.get(mon, 0.0):,.2f}" + (f" (settlements {', '.join(miss)})" if miss else ""),
                         f"26AS: Rs {a.get(mon, 0.0):,.2f}", "Amazon has not deposited / reported TDS for these settlements - the credit cannot be claimed",
                         "Ask Amazon to file / revise its TDS return for the month; follow up until 26AS shows the credit", "amazon_claim", diff=r2(d))

    def itc(self):
        """R12 - Amazon fee / advertising invoices: GSTR-2B and Amazon's tax invoice report vs the Tally fee journals."""
        C, T = self.C, self.T; B2 = self.A["gstr2b"]; TI = self.A["taxinv"]; V = T["V"]
        fj = V[(V["BASETYPE"] == "Journal") & V["REFERENCE"].str.match(r"^(IN|ADS)-", na=False)].copy()
        if fj.empty and B2.empty and TI.empty: return
        for h, l in C["input_tax"].items(): fj["i_" + h] = (-lsum(T, fj["voucher_key"], l)).values
        fj["itc"] = fj[["i_CGST", "i_SGST", "i_IGST"]].sum(axis=1)
        by = fj.groupby("REFERENCE")
        inv = {}
        if not TI.empty:
            for r in TI.to_dict("records"): inv[r["Invoice Number"]] = dict(tax=_f(r["CGST"]) + _f(r["SGST"]) + _f(r["IGST"]), total=_f(r["Invoice Total"]), date=r["Invoice Date"], src="tax invoice report")
        in2b = {}
        if not B2.empty:
            for r in B2.to_dict("records"):
                in2b[r["Invoice number"]] = dict(tax=_f(r["Integrated Tax"]) + _f(r["Central Tax"]) + _f(r["State/UT Tax"]), total=_f(r["Invoice Value"]), date=r["Invoice Date"], avail=r.get("ITC Availability", "Y"))
        for no in sorted(set(inv) | set(in2b)):
            src = in2b.get(no) or inv.get(no)
            if no not in by.groups:
                self.add("R12", "Amazon fee invoice not booked - input credit not taken", no, src["tax"], "No fee journal with this invoice number",
                         f"Amazon invoice {no} dated {src['date']} Rs {src['total']:,.2f}, GST Rs {src['tax']:,.2f}" + (" (in GSTR-2B)" if no in in2b else " (not in GSTR-2B)"),
                         "Fees are understated and the GST input credit is not claimed", "Book the Amazon fee invoice journal and claim the ITC", "books_correction")
                continue
            g = by.get_group(no)
            if len(g) > 1:
                self.add("R12", "Amazon fee invoice booked twice", no, g["itc"].iloc[1:].sum(), ", ".join(f"{r.VOUCHERNUMBER} ITC Rs {r.itc:,.2f}" for r in g.itertuples()),
                         f"One invoice, GST Rs {src['tax']:,.2f}", "Input credit claimed twice - excess ITC (interest exposure)", "Cancel the duplicate journal; reverse the excess ITC",
                         "gst_correction", vouchers=", ".join(g["VOUCHERNUMBER"].iloc[1:]))
            elif abs(g["itc"].iloc[0] - src["tax"]) > C["tax_tol_rs"]:
                self.add("R12", "Input GST on Amazon invoice differs", no, abs(g["itc"].iloc[0] - src["tax"]), f"{g['VOUCHERNUMBER'].iloc[0]} ITC Rs {g['itc'].iloc[0]:,.2f}",
                         f"Invoice GST Rs {src['tax']:,.2f}", "Input credit booked differs from the invoice", "Correct the fee journal", "gst_correction", vouchers=g["VOUCHERNUMBER"].iloc[0])
            if no in inv and in2b and no not in in2b:
                self.add("R12", "Amazon invoice booked but not in GSTR-2B", no, src["tax"], f"{g['VOUCHERNUMBER'].iloc[0]} ITC Rs {g['itc'].iloc[0]:,.2f}",
                         "Not in GSTR-2B", "Input credit taken but Amazon has not reported the invoice - ITC at risk", "Ask Amazon to report the invoice in GSTR-1; hold the credit until it appears",
                         "amazon_claim", vouchers=g["VOUCHERNUMBER"].iloc[0])
        for no in by.groups:
            if no not in inv and no not in in2b and (inv or in2b):
                g = by.get_group(no)
                self.add("R12", "Fee journal with no Amazon invoice", no, g["itc"].sum(), f"{g['VOUCHERNUMBER'].iloc[0]} ITC Rs {g['itc'].sum():,.2f}", "No such Amazon invoice",
                         "Input credit booked without an invoice", "Check the invoice on Seller Central; reverse if it does not exist", "gst_correction", vouchers=", ".join(g["VOUCHERNUMBER"]))

    # ---------------------------------------------------------------- FBA inventory
    def items_from_tally(self):
        """SKU -> Tally stock item (the item's alias), opening by godown - from the stored Tally masters."""
        import gzip, json
        from common import cdir
        sku2item, opening = {}, {}
        p = cdir(self.D.get("_cid", ""), "mirror", "objects", "masters", "STOCKITEM.jsonl.gz") if self.D.get("_cid") else ""
        if p and os.path.exists(p):
            for line in gzip.open(p, "rt", encoding="utf-8"):
                o = json.loads(line); names = []
                for n in (o.get("NAME") or []):
                    names += n.get("NAME", []) if isinstance(n, dict) else [n]
                if not names: continue
                item = names[0]
                for al in names[1:]: sku2item[al] = item
                for b in (o.get("BATCHALLOCATIONS") or []):
                    opening[(item, b.get("GODOWNNAME", ""))] = opening.get((item, b.get("GODOWNNAME", "")), 0) + _f(str(b.get("OPENINGBALANCE", "0")).split()[0])
        for k, v in self.sku_item().items(): sku2item.setdefault(k, v)
        return sku2item, opening

    def inventory(self):
        """R13 - FBA stock: inbound shipped vs Tally transfers and vs units received; lost / damaged events vs reimbursements
        and write-offs; refunded FBA orders vs customer returns (45 days); Easy Ship refunds vs the own-warehouse returns log;
        removals; and the Tally FBA godown vs Amazon's ending balance, SKU by SKU, after the timing items."""
        C, T = self.C, self.T; V = T["V"]; I = T["I"]; fba = C["fba_godown"]; own = C["own_godown"]
        sku2item, opening = self.items_from_tally(); item2sku = {v: k for k, v in sku2item.items()}
        end = self.asof; expl = {}          # SKU -> units of the FBA difference explained (positive = Tally higher than Amazon)
        def ex(sku, q): expl[sku] = expl.get(sku, 0) + q
        sj = V[V["VOUCHERTYPENAME"] == "Stock Journal"][["voucher_key", "VOUCHERNUMBER", "NARRATION", "date"]]
        SJ = I.merge(sj, on="voucher_key")
        # (a) inbound shipments
        IB = self.A["inbound"]
        if not IB.empty:
            IB = IB.copy(); IB["shipped"] = IB["Units Shipped"].map(_f); IB["recv"] = IB["Units Received"].map(_f)
            SJ["shipment"] = SJ["NARRATION"].str.extract(r"shipment\s+(FBA[0-9A-Z]+)", expand=False)
            tin = SJ[(SJ["godown"] == fba) & (SJ["is_inward"] == "Yes") & SJ["shipment"].notna()].groupby(["shipment", "item"])["actual_qty"].sum()
            amz = IB.groupby(["Shipment ID", "Merchant SKU"]).agg(shipped=("shipped", "sum"), recv=("recv", "sum"), status=("Status", "first"), created=("Created", "first"))
            for (shp, sku), a in amz.iterrows():
                item = sku2item.get(sku, sku); tq = float(tin.get((shp, item), 0.0))
                if abs(tq - a["shipped"]) > 0:
                    self.add("R13", "FBA transfer quantity differs from the shipment", f"{shp} | {sku}", 0, f"Stock journal: {item} x{tq:g}",
                             f"Inbound shipment {shp}: shipped {a['shipped']:g}", "Stock transfer to FBA keyed with a different quantity",
                             "Correct the stock journal to the shipment quantity", "books_correction", sku=sku, units=a["shipped"] - tq)
                    ex(sku, tq - a["shipped"])
                if a["recv"] < a["shipped"] and str(a["status"]).upper() == "CLOSED":
                    short = a["shipped"] - a["recv"]; reimb = self._reimb_for(sku, "inbound", short)
                    if not reimb:
                        self.add("R13", "FBA inbound shortage not reimbursed", f"{shp} | {sku}", short * self._claim_value(sku, item), f"Transferred {a['shipped']:g} units ({item})",
                                 f"Amazon received {a['recv']:g} (shipment closed {a['created']})", f"{short:g} units lost in Amazon's receiving",
                                 "Open a 'shipment discrepancy' case with Amazon within the claim window; write off the units once reimbursed", "amazon_claim", sku=sku, units=short)
                    ex(sku, short)
        # (b) lost / damaged in the FBA ledger vs reimbursements vs Tally write-offs
        LG = self.A["ledger"]; RB = self.A["reimb"]
        RB = RB.copy() if not RB.empty else pd.DataFrame(columns=["reimbursement-id", "sku", "quantity-reimbursed-total", "amount-total", "approval-date", "reason"])
        if not RB.empty: RB["q"] = RB["quantity-reimbursed-total"].map(_f); RB["amt"] = RB["amount-total"].map(_f); RB["d"] = RB["approval-date"].map(_d)
        self._RB = RB
        if not LG.empty:
            LG = LG.copy(); LG["q"] = LG["Quantity"].map(_f); LG["d"] = LG["Date"].map(_d)
            adj = LG[(LG["Event Type"] == "Adjustments") & (LG["q"] < 0)].sort_values("d")
            used = set()
            for r in adj.to_dict("records"):
                c = RB[(RB["sku"] == r["MSKU"]) & (RB["q"] == -r["q"]) & (~RB["reimbursement-id"].isin(used))]
                c = c[c["d"].map(lambda d: d is not None and d >= r["d"])].sort_values("d") if not c.empty else c
                if not c.empty: used.add(c.iloc[0]["reimbursement-id"]); continue
                age = (end - r["d"]).days
                why = {"E": "damaged", "M": "lost", "D": "destroyed"}.get(r["Reason"], r["Reason"])
                if age <= 60:
                    self.timing.append(dict(rule="R13", key=f"{r['MSKU']} {r['Reference ID']}", amount=0, what=f"{-r['q']:g} units {why} on {r['d']} - reimbursement awaited"))
                else:
                    item = sku2item.get(r["MSKU"], r["MSKU"])
                    self.add("R13", f"FBA units {why} - not reimbursed", r["Reference ID"], -r["q"] * self._claim_value(r["MSKU"], item),
                             f"Stock still shown at FBA in Tally ({item})", f"Inventory ledger {r['d']}: {-r['q']:g} units {why} (ref {r['Reference ID']}), no reimbursement after {age} days",
                             f"Amazon {why} the units in its warehouse and has not paid for them", "File a lost / damaged inventory reimbursement claim with Amazon", "amazon_claim",
                             sku=r["MSKU"], units=-r["q"])
                ex(r["MSKU"], -r["q"])
            self._adj_used = used
        # reimbursements vs Tally write-off stock journals (narration carries the reimbursement id)
        if not RB.empty:
            wo = SJ[SJ["NARRATION"].str.contains("reimbursement", case=False) & (SJ["godown"] == fba) & (SJ["is_inward"] == "No")].copy()
            wo["rid"] = wo["NARRATION"].str.extract(r"reimbursement\s+(\d+)", expand=False)
            wq = wo.groupby("rid")["actual_qty"].sum()
            for r in RB.to_dict("records"):
                rid = str(r["reimbursement-id"]); item = sku2item.get(r["sku"], r["sku"])
                if rid not in wq.index:
                    # the same reimbursement also missing from the settlement journal (income not booked) = one exception, not two
                    inc = [e for e in self.ex if e["rule"] == "R06" and e["check"].startswith("Settlement line not booked - WAREHOUSE") and abs(e["amount"] - r["amt"]) <= 0.011]
                    if inc:
                        self.ex.remove(inc[0])
                        self.add("R13", "Amazon reimbursement received but not booked", rid, r["amt"],
                                 f"Settlement journal {inc[0].get('vouchers', '')} has no reimbursement income; no write-off stock journal",
                                 f"Reimbursement {rid} on {r['d']}: {r['q']:g} units of {r['sku']}, Rs {r['amt']:,.2f} credited in settlement {inc[0]['key']}",
                                 "Reimbursement income not booked (Payout Clearing left with a credit) and the units are still in FBA stock",
                                 "Book the reimbursement income in the settlement journal and pass the write-off stock journal", "books_correction",
                                 sku=r["sku"], units=r["q"], vouchers=inc[0].get("vouchers", ""))
                    else:
                        self.add("R13", "Reimbursed units not written off in Tally", rid, r["q"] * self._unit_value(r["sku"], item), f"No write-off stock journal for reimbursement {rid}",
                                 f"Reimbursement {rid} on {r['d']}: {r['q']:g} units, Rs {r['amt']:,.2f}", "FBA stock in Tally includes units Amazon has paid for - stock overstated",
                                 "Pass the write-off stock journal (FBA godown to Lost & Damaged)", "books_correction", sku=r["sku"], units=r["q"])
                    ex(r["sku"], r["q"])
                elif abs(wq[rid] - r["q"]) > 0:
                    self.add("R13", "Write-off quantity differs from the reimbursement", f"{r['sku']} | {rid}", 0, f"Write-off {wq[rid]:g} units", f"Reimbursed {r['q']:g} units",
                             "Write-off keyed with a different quantity", "Correct the write-off stock journal", "books_correction", sku=r["sku"], units=r["q"] - wq[rid])
                    ex(r["sku"], r["q"] - wq[rid])
        # (c) refunded FBA orders: the unit must come back to FBA within N days (else claim)
        M = self.mtr(); FR = self.A["fba_returns"]
        if not M.empty:
            rf = M[(M["Transaction Type"] == "Refund")].copy()
            rf["chan"] = rf["Fulfillment Channel"].str.upper()
            if not FR.empty:
                FR = FR.copy(); FR["q"] = FR["quantity"].map(_f); FR["d"] = FR["return-date"].map(_d)
                ret = FR.groupby(["order-id", "sku"]).agg(q=("q", "sum"), d=("d", "min"))
            else:
                ret = pd.DataFrame(columns=["q", "d"])
            reimb_orders = set(RB.get("amazon-order-id", pd.Series(dtype=str)).fillna("")) - {""}
            N = self.credit_notes(); cn_god = N.groupby("order")["godown"].first().to_dict()
            for r in rf[rf["chan"] == "AFN"].to_dict("records"):
                key = (r["Order Id"], r["Sku"]); got = ret.loc[key, "q"] if key in ret.index else 0
                if got >= r["Quantity"]: continue
                age = (end - r["date"]).days if r["date"] else 0
                item = sku2item.get(r["Sku"], r["Sku"])
                if r["Order Id"] in reimb_orders: continue
                if age <= C["return_days"]:
                    self.timing.append(dict(rule="R13", key=f"{r['Order Id']} {r['Sku']}", amount=r2(-r["Invoice Amount"]), what=f"Refunded {r['date']}, return in transit ({age} days)"))
                else:
                    self.add("R13", "Refunded FBA order - item not returned", r["Order Id"], -r["Invoice Amount"],
                             f"Credit note took {r['Quantity'] - got:g} unit(s) of {item} back into {cn_god.get(r['Order Id'], fba)}",
                             f"Refund on {r['date']}; no customer return at FBA after {age} days", "Amazon refunded the buyer but the unit never came back",
                             "File a 'refund without return' reimbursement claim with Amazon", "amazon_claim", sku=r["Sku"], units=r["Quantity"] - got)
                if cn_god.get(r["Order Id"]) == fba: ex(r["Sku"], r["Quantity"] - got)
            # Easy Ship refunds vs the own-warehouse returns log
            OR = self.A["own_returns"]
            if not OR.empty:
                OR = OR.copy(); OR["q"] = OR["Units"].map(_f); OR["d"] = OR["Return received date"].map(_d)
                got_own = OR.groupby(["Order ID", "SKU"])["q"].sum()
                for r in rf[rf["chan"] == "MFN"].to_dict("records"):
                    key = (r["Order Id"], r["Sku"])
                    if got_own.get(key, 0) >= r["Quantity"]: continue
                    age = (end - r["date"]).days if r["date"] else 0
                    if age <= C["return_days"]:
                        self.timing.append(dict(rule="R13", key=f"{r['Order Id']} {r['Sku']}", amount=r2(-r["Invoice Amount"]), what=f"Easy Ship refund {r['date']}, return in transit ({age} days)"))
                        continue
                    self.add("R13", "Easy Ship refund - item not received back", r["Order Id"], -r["Invoice Amount"], f"Credit note put the unit back into {own}",
                             f"Refund on {r['date']}; not in the returns receiving log after {age} days", "The buyer was refunded but the item did not reach the warehouse",
                             "File a SAFE-T claim with Amazon; reverse the stock entry of the credit note", "amazon_claim", sku=r["Sku"], units=r["Quantity"])
                bad = OR[OR["Condition on receipt"].str.contains("damaged|not resaleable", case=False, na=False)]
                for r in bad.to_dict("records"):
                    oid = r["Order ID"]; m = rf[(rf["Order Id"] == oid)]
                    val = -m["Invoice Amount"].sum() if not m.empty else 0
                    self.add("R13", "Return received damaged - SAFE-T claim", oid, val, f"Credit note took the unit back as stock ({own})",
                             f"Received {r['d']}: {r['Condition on receipt']} ({r['SKU']})", "Returned item is not resaleable but sits in stock",
                             "File a SAFE-T claim with Amazon; move the unit to damaged stock / write it off", "amazon_claim", sku=r["SKU"], units=r["q"])
        # (d) removal orders: shipped from FBA must reach the own warehouse (log) and be booked (stock journal)
        RM = self.A["removal"]; OR = self.A["own_returns"]
        if not RM.empty:
            for r in RM.to_dict("records"):
                q = _f(r.get("shipped-quantity")); oid = r["order-id"]; sku = r["sku"]
                if not q: continue
                rec = OR[OR["Order ID"] == oid] if not OR.empty else OR
                booked = SJ[SJ["NARRATION"].str.contains(oid, na=False)]
                if rec.empty:
                    self.add("R13", "Removal order not received at the warehouse", f"{oid} | {sku}", q * self._unit_value(sku, sku2item.get(sku, sku)),
                             "No stock journal" if booked.empty else "Stock journal booked", f"Removal {oid}: {q:g} units shipped {r.get('last-updated-date')} (tracking {r.get('tracking-number')})",
                             "Units left FBA but did not arrive at the warehouse", "Trace the shipment with the carrier; open a removal-order case with Amazon", "amazon_claim", sku=sku, units=q)
                    ex(sku, q)
                elif booked.empty:
                    self.add("R13", "Removal received but not booked in Tally", f"{oid} | {sku}", 0, "No stock journal FBA to warehouse", f"Received {q:g} units",
                             "Stock movement not booked", "Pass the stock journal", "books_correction", sku=sku, units=q)
                    ex(sku, q)
        # effects of order / refund exceptions on the FBA godown (already reported under R01 / R02 / R05)
        FRq = {}
        if not self.A["fba_returns"].empty:
            for r in self.A["fba_returns"].to_dict("records"): FRq[(r["order-id"], r["sku"])] = FRq.get((r["order-id"], r["sku"]), 0) + _f(r["quantity"])
        for e in self.ex:
            for it, q in (e.get("fba_units") or {}).items(): ex(item2sku.get(it, it), q)
            if e.get("afn_refund"):
                for it, q in (e.get("refund_qty") or {}).items():
                    sku = item2sku.get(it, it); back = FRq.get((e["key"], sku), 0)
                    if back: ex(sku, -min(back, q))          # Amazon took the unit back; Tally has no credit note
        # (e) FBA godown in Tally vs Amazon's ending balance, SKU by SKU
        LS = self.A["ledger_sum"]
        if not LS.empty:
            LS = LS.copy(); LS["m"] = LS["Date"].map(lambda s: s[3:] + s[:2] if "/" in s else s)
            last = LS[LS["m"] == LS["m"].max()]; amz_end = last.groupby("MSKU")["Ending Warehouse Balance"].apply(lambda s: s.map(_f).sum())
            mv = I[I["godown"] == fba].copy(); mv["s"] = mv.apply(lambda r: r["actual_qty"] if r["is_inward"] == "Yes" else -r["actual_qty"], axis=1)
            tq = mv.groupby("item")["s"].sum()
            for sku, aq in amz_end.items():
                item = sku2item.get(sku, sku); tly = opening.get((item, fba), 0) + float(tq.get(item, 0))
                diff = tly - aq; rest = diff - expl.get(sku, 0)
                self.summary.setdefault("fba_stock", []).append(dict(sku=sku, item=item, tally=tly, amazon=aq, diff=diff, explained=expl.get(sku, 0), unexplained=rest))
                if abs(rest) >= 1:
                    self.add("R13", "FBA stock differs from Amazon - unexplained", sku, abs(rest) * self._unit_value(sku, item), f"Tally {fba}: {tly:g} units ({item})",
                             f"Amazon ending balance {aq:g} units", f"{rest:+g} units not explained by transfers, returns, reimbursements or removals",
                             "Investigate the SKU's inventory ledger; claim from Amazon or correct the books", "investigate", sku=sku, units=rest)

    def _unit_value(self, sku, item):
        S = self.A["skus"]
        if not S.empty:
            m = S[S["SKU"] == sku]
            if not m.empty: return _f(m.iloc[0].get("Landed cost"))
        return 0.0

    def _claim_value(self, sku, item):
        """What Amazon pays per lost / damaged unit: its own per-unit rate for the SKU in the reimbursements report; for a SKU never
        reimbursed, Amazon's observed rate (median of amount-per-unit / list price excl. GST over all reimbursements) x the SKU's price.
        Falls back to the landed cost when there is no reimbursement history."""
        RB = getattr(self, "_RB", None); Ls = self.A["listings"]
        if RB is not None and not RB.empty:
            m = RB[RB["sku"] == sku]
            if not m.empty: return _f(m.iloc[0].get("amount-per-unit"))
            if not Ls.empty:
                px = {r["seller-sku"]: _f(r["price"]) / (1 + _f(r.get("gst-rate")) / 100) for r in Ls.to_dict("records")}
                rat = [_f(r["amount-per-unit"]) / px[r["sku"]] for r in RB.to_dict("records") if px.get(r["sku"])]
                if rat and px.get(sku): return round(sorted(rat)[len(rat) // 2] * px[sku], 2)
        return self._unit_value(sku, item)

    def _reimb_for(self, sku, kind, q):
        RB = getattr(self, "_RB", self.A["reimb"])
        if RB is None or RB.empty: return False
        m = RB[(RB["sku"] == sku) & RB["reason"].str.contains("Inbound|Shipment", case=False, na=False)]
        return not m.empty

    def receivable(self):
        """R14 - every open bill on the Amazon receivable ledger must be explained by an exception above or by timing
        (an order in a settlement that has not closed yet). Unexplained open bills are reported."""
        C = self.C; BR = self.D.get("bills_receivable", pd.DataFrame())
        if BR is None or BR.empty: return
        BR = BR[BR["party"] == C["receivable_ledger"]].copy(); BR["o"] = BR["outstanding"].map(_f)
        BR = BR[BR["o"].abs() > 0.01]
        Lx, H = self.stl(); last_end = max([d for d in H["end"] if d] or [None]) if not H.empty else None
        keys = {e["key"] for e in self.ex} | {str(t["key"]).split(" ")[0] for t in self.timing}
        O = getattr(self, "_O", None)
        self.summary["open_receivable_bills"] = int(len(BR)); self.summary["open_receivable_value"] = r2(BR["o"].sum())
        DR = self.A["dr"]
        open_stl = {}
        if not DR.empty:
            o_ = DR[~DR["settlement id"].isin(set(H.index))]
            open_stl = o_.groupby("order id")["settlement id"].first().to_dict()
        tim = 0
        for r in BR.to_dict("records"):
            oid = str(r["bill_ref"]).strip()
            if oid in keys: continue
            if oid in open_stl:
                tim += 1; self.timing.append(dict(rule="R14", key=oid, amount=r2(r["o"]), what=f"In settlement {open_stl[oid]}, not closed at period end")); continue
            shipped = O.at[oid, "date"] if O is not None and oid in O.index else _d(r.get("bill_date"))
            if last_end and shipped and shipped >= last_end - dt.timedelta(days=1):
                tim += 1; self.timing.append(dict(rule="R14", key=oid, amount=r2(r["o"]), what=f"Shipped {shipped}; settles in the next settlement")); continue
            self.add("R14", "Open Amazon receivable not explained", oid, abs(r["o"]), f"Bill {oid} dated {r.get('bill_date')} open Rs {r['o']:,.2f}",
                     "Not open on Amazon's side (no exception or timing explains it)", "Bill left open in Tally - wrong bill reference in a settlement journal or a missed adjustment",
                     "Check the bill-wise allocation in the settlement journals and correct it", "books_correction")
        self.summary["open_bills_timing"] = tim
