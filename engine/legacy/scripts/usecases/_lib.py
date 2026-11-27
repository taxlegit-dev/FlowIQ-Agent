"""_lib.py - shared helpers for the plug-in use cases (not a use case itself: discover() loads uc*.py only).

Everything here reads the stored Tally data (D) or the company's own documents (evidence index). Nothing is assumed:
a missing source returns None and the use case reports "Missing: ...".
"""
import os, re, glob, datetime as dt
import pandas as pd

from common import cdir, read_csv, fnum, inr, ROOT, load_yaml

# ----------------------------------------------------------------------------- Income-tax Act reference by transaction date
NEW_ACT_FROM = pd.Timestamp("2026-04-01")      # Income-tax Act, 2025 applies to amounts paid / credited on or after 1-Apr-2026
TDS_SECTION = {   # nature -> (1961 Act section, 2025 Act reference)
    "contractor": ("194C", "s.393(1)"), "professional": ("194J", "s.393(1)"), "rent_building": ("194-I(b)", "s.393(1)"),
    "rent_plant": ("194-I(a)", "s.393(1)"), "commission": ("194H", "s.393(1)"), "purchase_goods": ("194Q", "s.393(1)"), "salary": ("192", "s.392")}


def tds_ref(nature, when):
    old, new = TDS_SECTION.get(nature, ("", ""))
    return f"{new} of the Income-tax Act, 2025 (earlier s.{old})" if pd.Timestamp(when) >= NEW_ACT_FROM else f"s.{old} of the Income-tax Act, 1961"


def act_ref(old_section, when):
    """Label for a 1961-Act provision whose rule continues under the Income-tax Act, 2025."""
    return (f"s.{old_section} (Income-tax Act, 1961) and its corresponding provision in the Income-tax Act, 2025"
            if pd.Timestamp(when) >= NEW_ACT_FROM else f"s.{old_section} of the Income-tax Act, 1961")


# ----------------------------------------------------------------------------- registers (non-Tally documents)
def _norm(c):
    return re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_")


# registers the connector builds from Tally (scripts/mirror_stage.py registers()) and the columns that identify a row
TALLY_REGISTERS = {"bom": ["finished_good", "component"], "reorder_levels": ["item"], "vendor_master": ["vendor"], "budget": ["month", "ledger"]}


def tally_register(cid, kind):
    """The register as kept in Tally (data/extra/register_<kind>.csv), or None when Tally holds none of it."""
    if kind not in TALLY_REGISTERS: return None
    df = read_csv(cdir(cid, "data", "extra", f"register_{kind}.csv"))
    if df.empty: return None
    df = df.fillna("").astype(str)
    df["_file"] = "Tally"
    return df


def register(cid, kind, all_files=False):
    """Tally first, then the company's documents. For the registers Tally can hold (BOM, reorder levels, MSME suppliers,
    budgets) the rows come from Tally; a document of the same evidence type adds rows Tally lacks and replaces Tally's row for
    the same key (the owner's file is the more specific source). Everything else: documents only. None = neither has it."""
    tal = tally_register(cid, kind)
    doc = _documents(cid, kind, all_files)
    if tal is None or doc is None: return doc if tal is None else tal
    keys = TALLY_REGISTERS[kind]
    ren = {}
    for c in tal.columns:                                   # use the document's own column names so one table comes back
        dc = col(doc, c) if c != "_file" else None
        if dc and dc not in ren.values(): ren[c] = dc
    tal = tal.rename(columns=ren)
    kc = [ren.get(k, k) for k in keys]
    if all(k in doc.columns for k in kc):
        have = set(map(tuple, doc[kc].astype(str).apply(lambda c: c.str.strip().str.lower()).values))
        tal = tal[[tuple(str(x).strip().lower() for x in r) not in have for r in tal[kc].values]]
    return pd.concat([doc, tal], ignore_index=True).fillna("")


def _documents(cid, kind, all_files=False):
    """The company's document(s) of an evidence type as a DataFrame with normalised column names, or None.
    Files come from the evidence index (Settings > evidence sources), classified by config/evidence_types.yaml keywords."""
    idx = read_csv(cdir(cid, "evidence", "evidence_index.csv"))
    if idx.empty or "type" not in idx: return None
    rows = idx[(idx["type"].astype(str).str.split(",").map(lambda t: kind in t)) & (idx["status"].astype(str) == "ok")]
    if "extracted" in rows:                                 # a file from an agent folder: only its checked rows (extracted/<sha>.csv)
        ext = rows["extracted"].fillna("").astype(str)
        src = rows["source_id"].fillna("").astype(str) if "source_id" in rows else ext.map(lambda _: "")
        rows = rows.assign(file=[e if e else (f if not s_ else "") for e, f, s_ in zip(ext, rows["file"].astype(str), src)])
        rows = rows[rows["file"] != ""]
    files = [os.path.join(ROOT, f) for f in rows["file"].astype(str) if f.lower().endswith((".csv", ".xlsx", ".xls"))]
    files = [f for f in files if os.path.exists(f)]
    if not files: return None
    files = sorted(files, key=os.path.getmtime)
    out = []
    for f in (files if all_files else files[-1:]):
        try:
            df = pd.read_csv(f, encoding="utf-8-sig", dtype=str) if f.lower().endswith(".csv") else pd.read_excel(f, dtype=str)
        except Exception:
            continue
        df.columns = [_norm(c) for c in df.columns]
        df["_file"] = os.path.basename(f)
        out.append(df.fillna(""))
    return pd.concat(out, ignore_index=True) if out else None


def col(df, *names):
    """First column whose normalised name starts with one of the names."""
    if df is None: return None
    for n in names:
        n = _norm(n)
        for c in df.columns:
            if c == n or c.startswith(n): return c
    return None


def num(s):
    return fnum(str(s).replace("₹", "").replace(",", "").replace("%", "").strip() or 0)


# ----------------------------------------------------------------------------- Tally data helpers
def group_of(D, name):
    return D["lp"].get(name, "")


def ledgers_in(D, *groups):
    return {k for k, g in D["lp"].items() if g in groups}


def vlive(D, *bases):
    v = D["live"]
    return v[v["BASETYPE"].isin(bases)] if bases else v


def lines(D, *bases):
    """Ledger lines of live vouchers (a = Tally sign: debit negative)."""
    L = D["L_live"]
    return L[L["BASETYPE"].isin(bases)] if bases else L


def items(D, *bases):
    I = D["inventory_lines"]
    if I.empty: return I
    I = I[I["voucher_key"].isin(set(D["live"]["voucher_key"]))].copy()
    if bases: I = I[I["BASETYPE"].isin(bases)]
    vv = D["vouchers"][["voucher_key", "VOUCHERNUMBER", "REFERENCE", "NARRATION"]].drop_duplicates("voucher_key")
    I = I.drop(columns=[c for c in ("VOUCHERNUMBER", "REFERENCE", "NARRATION") if c in I.columns]).merge(vv, on="voucher_key", how="left")
    for c in ("actual_qty", "billed_qty", "rate", "amount"): I[c] = I[c].map(fnum) if c in I else 0.0
    I["d"] = pd.to_datetime(I["txn_date"])
    for c in ("order_no", "tracking_no", "godown"):
        I[c] = I[c].fillna("").astype(str).str.strip().replace({"Not Applicable": "", "nan": ""}) if c in I else ""
    return I


def stock_moves(D):
    """Item movements that change stock (orders excluded; a bill linked to a receipt / delivery note is not counted again).
    Columns: item, godown, q (+ in / - out), d, BASETYPE, voucher_key, rate, amount."""
    I = items(D)
    if I.empty: return I
    I = I[~I["BASETYPE"].isin(["Purchase Order", "Sales Order"])]
    notes = set(vlive(D, "Receipt Note", "Delivery Note")["VOUCHERNUMBER"].astype(str))
    I = I[~(I["BASETYPE"].isin(["Purchase", "Sales", "Debit Note", "Credit Note"]) & I["tracking_no"].isin(notes))].copy()
    I["q"] = I["actual_qty"].abs().where(I["is_inward"].astype(str) == "Yes", -I["actual_qty"].abs())
    return I


def opening_stock(D):
    si = D["stock_items"]
    if si.empty: return {}
    return {r["NAME"]: fnum(str(r.get("OPENINGBALANCE", "")).split(" ")[0]) for _, r in si.iterrows()}


def item_rate(D):
    """Book rate per item: opening rate, else standard cost, else latest purchase rate."""
    si = D["stock_items"]; out = {}
    for _, r in si.iterrows():
        rt = fnum(str(r.get("OPENINGRATE", "")).split("/")[0]) or fnum(str(r.get("STANDARDCOST", "")).split("/")[0])
        out[r["NAME"]] = rt
    P = items(D, "Purchase")
    for it, g in P.sort_values("d").groupby("item"):
        if not out.get(it): out[it] = float(g["rate"].iloc[-1])
    return out


def closing_stock(D):
    """{item: closing qty} from the stored stock summary."""
    s = D["stock_summary"]
    return {} if s.empty else dict(zip(s["item"], s["closing_qty"].map(fnum)))


def opening_by_godown(cid):
    """{(item, godown): opening qty} from the stored Tally stock-item masters (batch allocations); {} when not stored."""
    import gzip, json
    p = os.path.join(cdir(cid, "mirror"), "objects", "masters", "STOCKITEM.jsonl.gz"); out = {}
    if not os.path.exists(p): return out
    for l in gzip.open(p, "rt", encoding="utf-8"):
        o = json.loads(l); nm = o.get("@NAME") or o.get("NAME")
        for b in o.get("BATCHALLOCATIONS") or []:
            q = fnum(str(b.get("OPENINGBALANCE", "")).split(" ")[0])
            if q: out[(nm, b.get("GODOWNNAME", ""))] = out.get((nm, b.get("GODOWNNAME", "")), 0.0) + q
    return out


def godown_stock(D, upto=None, cid=None):
    """{(item, godown): qty} from opening (in the opening godown, per the masters' batch allocation is not stored: opening is put in
    the godown where the item first moves) + movements up to a date."""
    M = stock_moves(D)
    if upto is not None: M = M[M["d"] <= pd.Timestamp(upto)]
    out = M.groupby(["item", "godown"])["q"].sum().to_dict()
    og = opening_by_godown(cid) if cid else {}
    if og:
        for k, q in og.items(): out[k] = out.get(k, 0.0) + q
        return out
    op = opening_stock(D)
    first = M.sort_values("d").groupby("item")["godown"].first().to_dict() if not M.empty else {}
    for it, q in op.items():
        if q: out[(it, first.get(it, ""))] = out.get((it, first.get(it, "")), 0.0) + q
    return out


def bills(D):
    B = D["bill_allocations"]
    if B.empty: return B
    B = B[B["voucher_key"].isin(set(D["live"]["voucher_key"]))].copy()
    B["a"] = B["amount"].map(fnum); B["d"] = pd.to_datetime(B["txn_date"]); B["pg"] = B["ledger"].map(D["lp"])
    return B


def party_info(D):
    L = D["ledgers"]
    return L.drop_duplicates("NAME").set_index("NAME") if not L.empty else L


def month(d):
    return pd.Timestamp(d).strftime("%Y-%m")


MONTHS = {m.lower(): i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def months_in_text(s):
    """Service months a narration names ('for Sep 2026', 'September 2026', '09/2026') -> list of 'YYYY-MM'."""
    out = []
    for m, y in re.findall(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-']+(20\d\d)\b", str(s), re.I):
        out.append(f"{y}-{MONTHS[m.lower()[:3]]:02d}")
    for mo, y in re.findall(r"\b(0?[1-9]|1[0-2])/(20\d\d)\b", str(s)):
        out.append(f"{y}-{int(mo):02d}")
    return out


def date_range_in_text(s):
    """(start, end) from '1-Jul-2026 to 30-Jun-2027' or '01-04-2026 to 31-03-2027' style text, else None."""
    pat = r"(\d{1,2}[-/ ](?:[A-Za-z]{3,9}|\d{1,2})[-/ ]20\d\d)"
    m = re.search(pat + r"\s*(?:to|-|till|until)\s*" + pat, str(s), re.I)
    if not m: return None
    try:
        a, b = pd.to_datetime(m.group(1), dayfirst=True), pd.to_datetime(m.group(2), dayfirst=True)
        return (a, b) if b > a else None
    except Exception:
        return None


# ----------------------------------------------------------------------------- findings / actions
def enc_rows(rows):
    return "|".join("~".join(str(c).replace("|", "/").replace("~", "-").replace(";", ",") for c in r) for r in rows)


def dec_rows(s):
    return [r.split("~") for r in str(s or "").split("|") if r]


def action(x, typ, label, recipients, cc, columns, rows, subject, body, responses, after, followup, automation, closure):
    return {"type": typ, "type_label": label, "recipients": recipients, "cc": cc, "table": {"columns": columns, "rows": rows},
            "subject": subject, "body": body, "responses": responses, "after": after, "followup_days": followup,
            "automation": automation, "closure": closure}


def who(x, *roles):
    return [x["role"](x["S"], r) for r in roles]


def checks(f, *extra):
    out = [{"check": "What the data shows", "result": f.evidence_summary, "source": f.evidence_status}]
    for c, r, s in extra: out.append({"check": c, "result": r, "source": s})
    return out


def missing_reg(ctx, uc, label, kind):
    """Records what is missing for a use case and returns the note."""
    return f"Missing: {label} (evidence type '{kind}') - add it in Settings > Evidence and data sources; this check is skipped, nothing assumed"
