"""common.py - shared helpers for every FlowIQ Automation script (paths, config, CSV I/O, keys, dates)."""
import csv, datetime as dt, hashlib, json, os, re, sys
import pandas as pd
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(ROOT, "config")
TODAY = dt.date.today()

def now(): return dt.datetime.now().isoformat(timespec="seconds")

def load_yaml(name):
    with open(os.path.join(CFG, name), encoding="utf-8") as f:
        return yaml.safe_load(f) or {}

def settings(): return load_yaml("settings.yaml")

_RULES = {}
def deep_merge(base, over):
    """Recursively merge `over` into a copy of `base` (dicts merge, everything else replaces)."""
    import copy
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict): out[k] = deep_merge(out[k], v)
        else: out[k] = copy.deepcopy(v)
    return out

def config_cid(cid):
    """Sandbox / regression copies (folders starting with '_') use the config of the company they were copied from
    (companies/<copy>/source_company.txt)."""
    if cid and cid.startswith("_"):
        p = os.path.join(ROOT, "companies", cid, "source_company.txt")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f: return f.read().strip() or cid
    return cid

def company_cfg_path(cid, name):
    """config/companies/<company_id>/<name> - per-company override files (copies resolve to their source company)."""
    return os.path.join(CFG, "companies", config_cid(cid), name)

def load_company_yaml(cid, name):
    if not cid: return {}
    p = company_cfg_path(cid, name)
    if not os.path.exists(p): return {}
    with open(p, encoding="utf-8") as f: return yaml.safe_load(f) or {}

def rules(company_id=None):
    """Global rules.yaml <- legacy per_company_overrides <- config/companies/<id>/rules.yaml (deep merge)."""
    import copy
    if company_id in _RULES: return copy.deepcopy(_RULES[company_id])
    r = load_yaml("rules.yaml")
    ov = (r.get("per_company_overrides") or {}).get(config_cid(company_id) or "", {}) or {}
    for uc, o in ov.items():                      # legacy: shallow-merge thresholds per use case
        if uc in r["use_cases"]:
            for k, v in o.items():
                if isinstance(v, dict): r["use_cases"][uc].setdefault(k, {}).update(v)
                else: r["use_cases"][uc][k] = v
    co = load_company_yaml(company_id, "rules.yaml")
    if co: r = deep_merge(r, co)
    _RULES[company_id] = r
    return r

def playbooks(company_id=None):
    """Global playbooks.yaml <- config/companies/<id>/playbooks.yaml."""
    return deep_merge(load_yaml("playbooks.yaml"), load_company_yaml(company_id, "playbooks.yaml"))

def evidence_cfg(company_id=None):
    """Global evidence_types.yaml <- config/companies/<id>/evidence.yaml."""
    return deep_merge(load_yaml("evidence_types.yaml"), load_company_yaml(company_id, "evidence.yaml"))

def safe_name(n): return re.sub(r"[^A-Za-z0-9._-]+", "_", n).strip("_")[:80]

def companies_cfg():
    """company_id -> its companies.yaml entry (with defaults filled in)."""
    out = {}
    for c in load_yaml("companies.yaml").get("companies") or []:
        c = c if isinstance(c, dict) else {"tally_name": c}
        cid = safe_name(c["tally_name"])
        out[cid] = dict({"enabled": True, "alias": c["tally_name"], "as_of": "", "entity_type": "",
                         "preview_only": False, "slug": re.sub(r"[^a-z0-9]+", "", (c.get("alias") or c["tally_name"]).lower())[:24]}, **c,
                        company_id=cid)
    return out

def company_cfg(cid):
    src = config_cid(cid); c = companies_cfg().get(src)
    if c: return dict(c, company_id=cid, source_company=src) if src != cid else c
    return {"company_id": cid, "enabled": True, "alias": cid, "as_of": "",
                                                        "entity_type": "", "preview_only": False, "slug": re.sub(r"[^a-z0-9]+", "", cid.lower())[:24]}

def company_ids(include_disabled=False):
    """Company folders to process: enabled entries of companies.yaml that have a folder (else every folder under companies/).
    Folders starting with '_' (sandboxes, regression copies) are never real companies."""
    cc = companies_cfg()
    ids = [k for k, v in cc.items() if include_disabled or v.get("enabled", True)]
    base = os.path.join(ROOT, "companies")
    found = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)) and not d.startswith("_")) if os.path.isdir(base) else []
    if cc: return [i for i in ids if i in found]
    return found

def company_alias(cid):
    if cid.startswith("_"): return cid
    return company_cfg(cid).get("alias") or cid

def dataset_note(cid):
    """A line printed at the foot of reports, only when the company's own settings set one (e.g. for a demonstration
    company: config/companies/<cid>/settings.json > dataset_note). Real companies print nothing."""
    try:
        return str((read_json(os.path.join(ROOT, "config", "companies", cid, "settings.json"), {}) or {}).get("dataset_note") or "").strip()
    except Exception:
        return ""

REPORTING_BASIS = ("sync_date", "latest_voucher", "today")


def reporting_basis(cid):
    """How this company's reporting date is set: its settings (config/companies/<cid>/settings.json > reporting_date,
    saved from Company settings), else companies.yaml `as_of`, else the date Tally was read (sync_date)."""
    b = ""
    try:
        b = str((read_json(os.path.join(ROOT, "config", "companies", cid, "settings.json"), {}) or {}).get("reporting_date") or "").strip()
    except Exception:
        pass
    if not b:
        b = str(company_cfg(cid).get("as_of") or "").strip()
    if b in REPORTING_BASIS or re.match(r"^\d{4}-\d{2}-\d{2}$", b): return b
    return "sync_date"


def reporting_date(cid, latest_voucher=None, sync_date=None):
    """THE date every overdue day, ageing bucket, DSO and bill table of this company is measured at (one date for UC1, the
    snapshot, the first message, the follow-ups and the reports). Default: the date Tally was last read (the sync date).
    The current date (today, the company's time zone) is used only for timing: when a reminder falls due, promise dates,
    "sent on". Per company: latest_voucher (books not kept up to date), today, or a fixed YYYY-MM-DD (a closed period)."""
    b = reporting_basis(cid)
    if re.match(r"^\d{4}-\d{2}-\d{2}$", b): return pd.Timestamp(b)
    if b == "today": return pd.Timestamp(TODAY)
    if b == "latest_voucher" and latest_voucher is not None and str(latest_voucher) not in ("", "NaT", "nan"): return pd.Timestamp(str(latest_voucher)[:10])
    if b == "latest_voucher":
        lv = (read_json(os.path.join(ROOT, "companies", cid, "state", "sync_state.json"), {}) or {}).get("latest_voucher_date")
        if lv: return pd.Timestamp(str(lv)[:10])
    sd = sync_date or (read_json(os.path.join(ROOT, "companies", cid, "state", "sync_state.json"), {}) or {}).get("last_good_sync")
    return pd.Timestamp(str(sd)[:10]) if sd else pd.Timestamp(TODAY)


def asof_date(cid, latest_voucher=None):
    """The date overdue/ageing is measured at (see reporting_date)."""
    return reporting_date(cid, latest_voucher)


def overdue_as_of(b, cid=None, at=None):
    """Bills with overdue_days measured at the company's reporting date (from each bill's due date), so every screen,
    message and report shows the same days for the same bill. Bills with no due date keep NaN (Missing)."""
    if b is None or getattr(b, "empty", True) or "due_date" not in b: return b
    at = pd.Timestamp(at) if at is not None else reporting_date(cid)
    b = b.copy()
    due = pd.to_datetime(b["due_date"], errors="coerce")
    b["overdue_days"] = (at - due).dt.days.clip(lower=0)
    b["as_on"] = at.date().isoformat()
    return b

def cdir(cid, *parts):
    p = os.path.join(ROOT, "companies", cid, *parts)
    os.makedirs(p if not os.path.splitext(p)[1] else os.path.dirname(p), exist_ok=True)
    return p

def read_csv(path, **kw):
    if not os.path.exists(path) or os.path.getsize(path) == 0: return pd.DataFrame()
    try: return pd.read_csv(path, dtype=str, keep_default_na=False, **kw)
    except pd.errors.EmptyDataError: return pd.DataFrame()   # a table with no rows and no header (e.g. a company with no stock items)

def write_csv(df, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    df.to_csv(path, index=False, encoding="utf-8")
    return len(df)

def append_csv(path, rows, cols=None):
    if not rows: return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    cols = cols or list(dict.fromkeys(k for r in rows for k in r))
    if not new:
        with open(path, encoding="utf-8") as f: cols = next(csv.reader(f))
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if new: w.writeheader()
        w.writerows(rows)

def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except (OSError, ValueError): return default if default is not None else {}

def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f: json.dump(obj, f, indent=2, default=str)

def h(*parts): return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]

def fnum(x):
    try: return float(str(x).replace(",", "").replace("(-)", "-")) if str(x).strip() not in ("", "nan", "None") else 0.0
    except ValueError: return 0.0

def fy_of(d):
    d = pd.Timestamp(d)
    y = d.year if d.month >= 4 else d.year - 1
    return f"FY{y}-{str(y + 1)[2:]}"

def mask(acct):
    a = re.sub(r"\s", "", str(acct or ""))
    return ("X" * max(0, len(a) - 4) + a[-4:]) if a else ""

def inr(x):
    """Indian format: 12,34,56,789"""
    x = round(float(x or 0)); s = f"{abs(x):d}"
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = ",".join([head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1])
        s = head + "," + tail
    return ("-" if x < 0 else "") + s

def lakh(x): return f"₹{float(x or 0)/1e5:,.2f} L"

def log(msg, cid=None):
    line = f"[{now()}] {('['+cid+'] ') if cid else ''}{msg}"
    print(line, flush=True)
    p = os.path.join(ROOT, "logs", f"run_{TODAY.isoformat()}.log")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f: f.write(line + "\n")
