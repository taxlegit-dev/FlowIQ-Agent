#!/usr/bin/env python3
"""
GSTR-2B vs Purchase Register (Tally) reconciliation engine.

Usage:
  python gst2b_recon.py --gstr2b <2B.json|2B.xlsx> --books <books.csv|xlsx|json> \
      --out <report.xlsx> [--company "Name"] [--period "Sep-2026"] [--tol 10] [--carry <prev_report.xlsx>]

Books file columns (any of the aliases below are accepted):
  gstin, party_name, invoice_no, invoice_date, taxable, igst, cgst, sgst, cess,
  doc_type (INV/CN/DN), voucher_no, voucher_date
"""
import argparse, json, re, sys, datetime as dt
from difflib import SequenceMatcher
import pandas as pd

# ----------------------------------------------------------------- helpers
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_valid(g):
    g = (g or "").strip().upper()
    if not GSTIN_RE.match(g):
        return False
    total = 0
    for i, ch in enumerate(g[:14]):
        v = CHARS.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return CHARS[(36 - total % 36) % 36] == g[14]


FY_RE = re.compile(r"(?<!\d)(?:20)?(\d{2})[-/](?:20)?(\d{2})(?!\d)")


class _FY:
    @staticmethod
    def sub(repl, s):
        """Remove financial-year tokens (24-25, 2024-25, 2024/2025) only when years are consecutive."""
        return FY_RE.sub(lambda m: repl if int(m.group(2)) == (int(m.group(1)) + 1) % 100 else m.group(0), s)


FY_PAT = _FY


def norm_inv(s):
    s = str(s or "").upper().strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    s = FY_PAT.sub("", s)                      # drop FY tokens like 24-25 / 2024-25
    s = re.sub(r"[^A-Z0-9]", "", s)
    s = re.sub(r"(?<![0-9])0+(?=[0-9])", "", s)  # leading zeros inside segments
    return s


def core_digits(s):
    d = re.findall(r"\d+", FY_PAT.sub("", str(s or "")))
    return str(int(d[-1])) if d else ""


def to_date(v):
    if v is None or (isinstance(v, float) and pd.isna(v)) or v == "":
        return None
    if isinstance(v, (dt.date, dt.datetime, pd.Timestamp)):
        return pd.Timestamp(v).date()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%b-%Y", "%d-%b-%y", "%Y%m%d", "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(str(v).strip()[:11], fmt).date()
        except ValueError:
            pass
    try:
        return pd.to_datetime(v, dayfirst=True).date()
    except Exception:
        return None


def num(v):
    try:
        if v is None or v == "" or (isinstance(v, float) and pd.isna(v)):
            return 0.0
        return float(str(v).replace(",", ""))
    except ValueError:
        return 0.0


# ----------------------------------------------------------------- 2B loaders
def _items_sum(doc):
    keys = ("txval", "igst", "cgst", "sgst", "cess")
    if doc.get("items"):
        return {k: sum(num(i.get(k)) for i in doc["items"]) for k in keys}
    return {k: num(doc.get(k)) for k in keys}


def load_2b_json(path):
    raw = json.load(open(path, encoding="utf-8"))
    d = raw.get("data", raw)
    dd = d.get("docdata", d)
    rows = []
    for sec, doc_key, num_key in (("B2B", "inv", "inum"), ("B2BA", "inv", "inum"),
                                  ("CDNR", "nt", "ntnum"), ("CDNRA", "nt", "ntnum")):
        for sup in dd.get(sec.lower(), []) or []:
            for doc in sup.get(doc_key, []) or []:
                t = _items_sum(doc)
                dtype = "INV"
                if sec.startswith("CDNR"):
                    dtype = "CN" if str(doc.get("typ", "C")).upper().startswith("C") else "DN"
                rows.append(dict(section=sec, gstin=sup.get("ctin", ""), party_name=sup.get("trdnm", ""),
                                 invoice_no=doc.get(num_key, ""), invoice_date=to_date(doc.get("dt")),
                                 doc_type=dtype, taxable=t["txval"], igst=t["igst"], cgst=t["cgst"],
                                 sgst=t["sgst"], cess=t["cess"], pos=doc.get("pos", ""),
                                 rcm=doc.get("rev", "N"), itc_avail=doc.get("itcavl", "Y"),
                                 reason=doc.get("rsn", ""), supplier_period=sup.get("supprd", ""),
                                 filing_date=sup.get("supfildt", "")))
    for doc in dd.get("impg", []) or []:
        rows.append(dict(section="IMPG", gstin="IMPORT", party_name="Customs (Bill of Entry)",
                         invoice_no=doc.get("boenum", ""), invoice_date=to_date(doc.get("boedt")),
                         doc_type="BOE", taxable=num(doc.get("txval")), igst=num(doc.get("igst")),
                         cgst=0.0, sgst=0.0, cess=num(doc.get("cess")), pos="", rcm="N",
                         itc_avail="Y", reason="", supplier_period="", filing_date=""))
    return pd.DataFrame(rows)


XL_MAP = {
    "gstin": ["gstin of supplier", "supplier gstin", "gstin"],
    "party_name": ["trade/legal name", "trade name", "legal name", "supplier name"],
    "invoice_no": ["invoice number", "note number", "invoice no", "note no"],
    "invoice_date": ["invoice date", "note date"],
    "note_type": ["note type"],
    "taxable": ["taxable value"],
    "igst": ["integrated tax"], "cgst": ["central tax"], "sgst": ["state/ut tax", "state tax"],
    "cess": ["cess"], "pos": ["place of supply"], "rcm": ["reverse charge"],
    "itc_avail": ["itc availability"], "reason": ["reason"],
    "supplier_period": ["period"], "filing_date": ["filing date"],
}


def _find_header(df):
    for i in range(min(15, len(df))):
        row = " | ".join(str(x).lower() for x in df.iloc[i].tolist())
        if "gstin" in row and ("invoice" in row or "note" in row):
            return i
    return None


def load_2b_excel(path):
    xl = pd.ExcelFile(path)
    rows = []
    for sh in xl.sheet_names:
        s = sh.upper().replace(" ", "")
        if s not in ("B2B", "B2B-CDNR", "B2BA", "B2B-CDNRA", "B2B(ITCREVERSAL)") and not s.startswith("B2B"):
            continue
        raw = pd.read_excel(path, sheet_name=sh, header=None, dtype=object)
        h = _find_header(raw)
        if h is None:
            continue
        # 2B excel uses 2-row headers (e.g. "Invoice details" / "Invoice number"): merge them
        hdr = []
        for c in range(raw.shape[1]):
            a = str(raw.iat[h, c]) if pd.notna(raw.iat[h, c]) else ""
            b = str(raw.iat[h + 1, c]) if h + 1 < len(raw) and pd.notna(raw.iat[h + 1, c]) else ""
            hdr.append((b or a).strip().lower())
        start = h + 2 if any("number" in x or "taxable" in x for x in hdr) and not any(
            "number" in str(raw.iat[h, c]).lower() for c in range(raw.shape[1])) else h + 1
        body = raw.iloc[start:].copy()
        body.columns = hdr
        col = {}
        for key, aliases in XL_MAP.items():
            for c in hdr:
                if any(a in c for a in aliases) and key not in col:
                    col[key] = c
        for _, r in body.iterrows():
            g = str(r.get(col.get("gstin"), "") or "").strip()
            if not GSTIN_RE.match(g.upper()):
                continue
            dtype = "INV"
            if "CDNR" in s:
                nt = str(r.get(col.get("note_type"), "C") or "C").upper()
                dtype = "DN" if nt.startswith("D") else "CN"
            rows.append(dict(section=sh, gstin=g.upper(), party_name=r.get(col.get("party_name"), ""),
                             invoice_no=r.get(col.get("invoice_no"), ""),
                             invoice_date=to_date(r.get(col.get("invoice_date"))), doc_type=dtype,
                             **{k: num(r.get(col.get(k))) for k in ("taxable", "igst", "cgst", "sgst", "cess")},
                             pos=r.get(col.get("pos"), ""), rcm=r.get(col.get("rcm"), "N"),
                             itc_avail=r.get(col.get("itc_avail"), "Yes"), reason=r.get(col.get("reason"), ""),
                             supplier_period=r.get(col.get("supplier_period"), ""),
                             filing_date=r.get(col.get("filing_date"), "")))
    return pd.DataFrame(rows)


# ----------------------------------------------------------------- books loader
BOOK_ALIASES = {
    "gstin": ["gstin", "gstin/uin", "party gstin", "gst no", "supplier gstin", "gstin_uin"],
    "party_name": ["party_name", "party name", "particulars", "supplier", "party", "ledger"],
    "invoice_no": ["invoice_no", "supplier invoice no", "supplier invoice no.", "reference", "bill no",
                   "invoice no", "inv no", "reference no", "supplier_invoice_no"],
    "invoice_date": ["invoice_date", "supplier invoice date", "reference date", "bill date", "invoice date"],
    "voucher_no": ["voucher_no", "voucher no", "voucher no.", "vch no"],
    "voucher_date": ["voucher_date", "date", "voucher date"],
    "taxable": ["taxable", "taxable value", "taxable amount", "assessable value"],
    "igst": ["igst", "integrated tax", "igst amount"], "cgst": ["cgst", "central tax", "cgst amount"],
    "sgst": ["sgst", "state tax", "sgst/utgst", "state/ut tax", "sgst amount"],
    "cess": ["cess", "cess amount"], "doc_type": ["doc_type", "voucher type", "type"],
}


def load_books(path):
    if path.lower().endswith(".json"):
        df = pd.DataFrame(json.load(open(path, encoding="utf-8")))
    elif path.lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(path, dtype=object)
    else:
        df = pd.read_csv(path, dtype=object)
    lower = {c.lower().strip(): c for c in df.columns}
    out = pd.DataFrame()
    for key, aliases in BOOK_ALIASES.items():
        src = next((lower[a] for a in aliases if a in lower), None)
        out[key] = df[src] if src is not None else None
    out["gstin"] = out["gstin"].fillna("").astype(str).str.strip().str.upper()
    for k in ("taxable", "igst", "cgst", "sgst", "cess"):
        out[k] = out[k].map(num)
    out["invoice_date"] = out["invoice_date"].map(to_date)
    out["voucher_date"] = out["voucher_date"].map(to_date)
    out["invoice_date"] = out["invoice_date"].fillna(out["voucher_date"])
    def dtype(v):
        v = str(v or "").lower()
        if "credit" in v or v == "cn" or "return" in v:
            return "CN"
        if "debit" in v or v == "dn":
            return "DN"
        return "INV"
    out["doc_type"] = out["doc_type"].map(dtype)
    # credit notes may come in as negatives from Tally: use absolute values
    for k in ("taxable", "igst", "cgst", "sgst", "cess"):
        out[k] = out[k].abs()
    return out


# ----------------------------------------------------------------- matching
def prep(df, prefix):
    df = df.copy().reset_index(drop=True)
    df["key"] = df["invoice_no"].map(norm_inv)
    df["core"] = df["invoice_no"].map(core_digits)
    df["pan"] = df["gstin"].astype(str).str[2:12]
    df["tax"] = df[["igst", "cgst", "sgst", "cess"]].sum(axis=1).round(2)
    df["rid"] = [f"{prefix}{i+1:05d}" for i in range(len(df))]
    return df


def reconcile(b2b, books, tol=10.0, date_window=10):
    B, G = prep(books, "BK"), prep(b2b, "2B")
    used_b, used_g, pairs = set(), set(), []

    def take(bi, gi, status, note):
        used_b.add(bi); used_g.add(gi); pairs.append((bi, gi, status, note))

    def free(df, used):
        return df[~df.index.isin(used)]

    # Pass 1/2: same GSTIN + same normalised number + same doc type
    gidx = {}
    for gi, r in G.iterrows():
        gidx.setdefault((r.gstin, r.key, r.doc_type), []).append(gi)
    for bi, r in B.iterrows():
        for gi in gidx.get((r.gstin, r.key, r.doc_type), []):
            if gi in used_g:
                continue
            g = G.loc[gi]
            dtax, dtxv = abs(r.tax - g.tax), abs(r.taxable - g.taxable)
            head_mix = (r.igst > 0) != (g.igst > 0)
            if dtax <= tol and dtxv <= max(tol, 1) and not head_mix:
                date_ok = r.invoice_date == g.invoice_date
                take(bi, gi, "Matched" if date_ok and dtax <= 1 else "Matched (tolerance)",
                     "" if date_ok else "Invoice date differs")
            elif head_mix:
                take(bi, gi, "Tax head mismatch", "IGST vs CGST/SGST — check place of supply")
            else:
                take(bi, gi, "Value mismatch", f"Tax diff ₹{r.tax - g.tax:,.2f}; taxable diff ₹{r.taxable - g.taxable:,.2f}")
            break

    # Pass 3: same GSTIN + same numeric core + tax within tol  (invoice-number format difference)
    for bi, r in free(B, used_b).iterrows():
        if not r.core:
            continue
        c = free(G, used_g)
        c = c[(c.gstin == r.gstin) & (c.core == r.core) & (c.doc_type == r.doc_type) & ((c.tax - r.tax).abs() <= tol)]
        if len(c):
            take(bi, c.index[0], "Probable match", "Invoice number format differs — confirm")

    # Pass 4: same GSTIN + tax within tol + date window + fuzzy number
    for bi, r in free(B, used_b).iterrows():
        c = free(G, used_g)
        c = c[(c.gstin == r.gstin) & (c.doc_type == r.doc_type) & ((c.tax - r.tax).abs() <= tol)]
        best, score = None, 0.0
        for gi, g in c.iterrows():
            if r.invoice_date and g.invoice_date and abs((r.invoice_date - g.invoice_date).days) > date_window:
                continue
            s = SequenceMatcher(None, r.key, g.key).ratio()
            if s > score:
                best, score = gi, s
        if best is not None and score >= 0.6:
            take(bi, best, "Probable match", f"Invoice no. similar ({score:.0%}) — confirm")

    # Pass 5: same PAN, different GSTIN (vendor branch / wrong GSTIN in books)
    for bi, r in free(B, used_b).iterrows():
        if len(r.pan) != 10:
            continue
        c = free(G, used_g)
        c = c[(c.pan == r.pan) & (c.gstin != r.gstin) & (c.doc_type == r.doc_type) &
              ((c.key == r.key) | (((c.tax - r.tax).abs() <= tol) & (c.core == r.core)))]
        if len(c):
            take(bi, c.index[0], "GSTIN mismatch", f"Books GSTIN {r.gstin} vs 2B {c.iloc[0].gstin} (same PAN)")

    # leftovers
    g_gstins = set(G.gstin)
    rows = []
    def row(b, g, status, note, action):
        rows.append(dict(
            status=status, note=note, action=action,
            gstin=(b.gstin if b is not None else g.gstin),
            party=(b.party_name if b is not None and str(b.party_name) not in ("", "None", "nan") else (g.party_name if g is not None else "")),
            doc_type=(b.doc_type if b is not None else g.doc_type),
            bk_id=b.rid if b is not None else "", bk_voucher=b.voucher_no if b is not None else "",
            bk_inv=b.invoice_no if b is not None else "", bk_date=b.invoice_date if b is not None else None,
            bk_taxable=b.taxable if b is not None else 0.0, bk_igst=b.igst if b is not None else 0.0,
            bk_cgst=b.cgst if b is not None else 0.0, bk_sgst=b.sgst if b is not None else 0.0,
            bk_cess=b.cess if b is not None else 0.0,
            g_inv=g.invoice_no if g is not None else "", g_date=g.invoice_date if g is not None else None,
            g_taxable=g.taxable if g is not None else 0.0, g_igst=g.igst if g is not None else 0.0,
            g_cgst=g.cgst if g is not None else 0.0, g_sgst=g.sgst if g is not None else 0.0,
            g_cess=g.cess if g is not None else 0.0,
            g_itc=g.itc_avail if g is not None else "", g_section=g.section if g is not None else "",
            g_period=g.supplier_period if g is not None else ""))

    ACT = {
        "Matched": "None", "Matched (tolerance)": "None — rounding/date only",
        "Probable match": "Confirm match; correct invoice no. in Tally if needed",
        "Value mismatch": "Ask vendor to amend GSTR-1 or correct Tally entry; claim lower of the two",
        "Tax head mismatch": "Check place of supply; vendor to amend IGST/CGST-SGST",
        "GSTIN mismatch": "Correct party GSTIN in Tally or ask vendor to re-report against right GSTIN",
    }
    for bi, gi, st, note in pairs:
        g = G.loc[gi]
        if st.startswith("Matched") and str(g.itc_avail).upper() in ("N", "NO"):
            st, note = "Matched — ITC not available", f"2B marks ITC unavailable {g.reason}".strip()
        row(B.loc[bi], g, st, note, ACT.get(st, "Do not claim; check reason (POS/Sec 16(4))"))
    for bi, b in free(B, used_b).iterrows():
        if not gstin_valid(b.gstin):
            row(b, None, "Invalid GSTIN in books", "GSTIN missing or fails checksum",
                "Fix party GSTIN in Tally ledger master")
        elif b.gstin not in g_gstins:
            row(b, None, "Missing in 2B — vendor not filed", "No document from this GSTIN in 2B",
                "Follow up with vendor to file GSTR-1; hold ITC (and payment) until reflected")
        else:
            row(b, None, "Missing in 2B — invoice not uploaded", "Vendor filed but this invoice is absent",
                "Ask vendor to upload/amend in GSTR-1; carry forward to next 2B")
    for gi, g in free(G, used_g).iterrows():
        if str(g.itc_avail).upper() in ("N", "NO"):
            st, act = "In 2B only — ITC not available", "No ITC; verify reason (POS/Sec 16(4)) and whether booking needed"
        elif g.doc_type == "CN":
            st, act = "Credit note not booked", "Book vendor credit note in Tally and reverse ITC"
        else:
            st, act = "In 2B only — not booked in Tally", "Locate bill; book in Tally or reject in IMS if not yours"
        row(None, g, st, g.reason or "", act)

    R = pd.DataFrame(rows)
    sign = R["doc_type"].map(lambda t: -1 if t == "CN" else 1)
    R["bk_tax"] = (R[["bk_igst", "bk_cgst", "bk_sgst", "bk_cess"]].sum(axis=1)) * sign
    R["g_tax"] = (R[["g_igst", "g_cgst", "g_sgst", "g_cess"]].sum(axis=1)) * sign
    R["diff_tax"] = (R["bk_tax"] - R["g_tax"]).round(2)
    order = ["Value mismatch", "Tax head mismatch", "GSTIN mismatch", "Missing in 2B — vendor not filed",
             "Missing in 2B — invoice not uploaded", "Invalid GSTIN in books", "Matched — ITC not available",
             "Credit note not booked", "In 2B only — not booked in Tally", "In 2B only — ITC not available",
             "Probable match", "Matched (tolerance)", "Matched"]
    R["_o"] = R["status"].map({s: i for i, s in enumerate(order)})
    R = R.sort_values(["_o", "party", "bk_inv", "g_inv"]).drop(columns="_o").reset_index(drop=True)
    return R, B, G, order


if __name__ == "__main__":
    from report import write_report
    ap = argparse.ArgumentParser()
    ap.add_argument("--gstr2b", required=True)
    ap.add_argument("--books", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--company", default="")
    ap.add_argument("--period", default="")
    ap.add_argument("--tol", type=float, default=10.0)
    a = ap.parse_args()
    g = load_2b_json(a.gstr2b) if a.gstr2b.lower().endswith(".json") else load_2b_excel(a.gstr2b)
    b = load_books(a.books)
    if g.empty:
        sys.exit("No documents read from the 2B file — check the format.")
    R, B, G, order = reconcile(g, b, tol=a.tol)
    write_report(a.out, R, B, G, order, a.company, a.period, a.tol)
    print(R["status"].value_counts().to_string())
    print(f"Books ITC {R.bk_tax.sum():,.2f} | 2B ITC {R.g_tax.sum():,.2f}")
