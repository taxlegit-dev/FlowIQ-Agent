"""Zoho CRM - deals and accounts for the sales pipeline (UC67), fetched read-only on this PC.

Zoho keeps each account in one data centre (India: www.zohoapis.in); the API address comes from the sign-in (options
api_domain), never assumed. Every run fetches only what changed since the last one (If-Modified-Since), removes deleted deals,
and rewrites the company's tables in this folder:

  deals.csv        one row per deal: stage, amount, probability, closing date, owner, account, pipeline, times
  accounts.csv     one row per account: name, owner, industry, state, GSTIN (when the org has a GSTIN field)
  stages.csv       the Stage pick-list: order, probability, open / won / lost
  users.csv        deal owners: name, e-mail, active
  stage_log.csv    stage changes seen by FlowIQ (deal, stage, since): kept on this PC between runs, for stage ageing

Contacts (personal data) are not read. Files are labelled crm_records and go into the evidence like any folder.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timedelta

from .base import Connector, ConnectorError, Ctx, Http, qs, write

VERSION = "v8"
EVIDENCE = "crm_records"
API_HOST = re.compile(r"^https://(www\.)?zohoapis\.[a-z]{2,3}(\.[a-z]{2})?$")
DEAL_FIELDS = ["Deal_Name", "Account_Name", "Owner", "Stage", "Pipeline", "Amount", "Currency", "Exchange_Rate", "Probability",
               "Expected_Revenue", "Closing_Date", "Created_Time", "Modified_Time", "Last_Activity_Time", "Lead_Source", "Type"]
ACCOUNT_FIELDS = ["Account_Name", "Owner", "Industry", "Billing_State", "Modified_Time"]
DEAL_COLS = ["id", "deal_name", "account_id", "account_name", "owner_id", "owner_name", "owner_email", "stage", "pipeline", "amount",
             "currency", "exchange_rate", "probability", "expected_revenue", "closing_date", "created_time", "modified_time",
             "last_activity_time", "lead_source", "type"]
ACCOUNT_COLS = ["id", "account_name", "gstin", "owner_name", "industry", "billing_state", "modified_time"]
STAGE_COLS = ["stage", "sequence", "probability", "forecast_type"]
USER_COLS = ["id", "full_name", "email", "status"]
LOG_COLS = ["deal_id", "stage", "since"]
MAX_PAGES = 600                                   # 120,000 records per module per run at most (Zoho's limit is 100,000 by page token)


def api_base(domain: str) -> str:
    d = (domain or "").strip().rstrip("/")
    if not API_HOST.match(d):
        raise ConnectorError("the Zoho API address from the sign-in is not a Zoho address - connect Zoho CRM again")
    return f"{d}/crm/{VERSION}"


def _v(x, key="name"):
    """A Zoho value: lookups come as {name, id, email}, pick lists as text or {name}."""
    if isinstance(x, dict):
        return x.get(key) if x.get(key) is not None else ""
    return "" if x is None else x


def _iso(t: str) -> str:
    return str(t or "")[:19]


class ZohoCrm(Connector):
    ID = "zoho_crm"
    LABEL = "Zoho CRM (connected)"
    BUDGET_S = 600

    def __init__(self, http: Http | None = None):
        self.http = http or Http(timeout=60, retries=3)

    # -- calls -----------------------------------------------------------------------------------------------------------
    def _get(self, path: str, params: dict | None = None, since: str = "") -> dict:
        h = dict(self.h)
        if since:
            h["If-Modified-Since"] = since
        r = self.http.request("GET", f"{self.base}{path}" + (f"?{qs(params)}" if params else ""), h)
        if isinstance(r, dict) and r.get("status") == "error":
            code = str(r.get("code", ""))
            raise ConnectorError(f"Zoho answered {code or 'an error'}" + (" - API credits for today are used up; FlowIQ continues next run" if "LIMIT" in code else ""))
        return r or {}

    def _records(self, ctx: Ctx, module: str, fields: list[str], since: str = "") -> list[dict]:
        out, token, page = [], "", 1
        for _ in range(MAX_PAGES):
            if ctx.time_left() < 30:
                raise ConnectorError(f"time budget reached while reading {module} - the rest is fetched next run")
            p = {"fields": ",".join(fields[:50]), "per_page": 200, "sort_by": "Modified_Time", "sort_order": "asc"}
            p.update({"page_token": token} if token else {"page": page})
            r = self._get(f"/{module}", p, since)
            out += r.get("data") or []
            info = r.get("info") or {}
            if not info.get("more_records"):
                break
            token = info.get("next_page_token") or ""
            page += 1
        return out

    def _available(self, module: str) -> dict:
        """API name -> field metadata, from Zoho's Fields API (only fields this org has are asked for)."""
        r = self._get("/settings/fields", {"module": module})
        return {f.get("api_name"): f for f in (r.get("fields") or []) if f.get("api_name")}

    # -- fetch ----------------------------------------------------------------------------------------------------------
    def fetch(self, ctx: Ctx) -> None:
        tok = ctx.conn.get("access_token")
        if not tok:
            raise ConnectorError("no access token - reconnect Zoho CRM in FlowIQ Agent > Connections")
        self.base = api_base(ctx.options.get("api_domain", ""))
        self.h = {"Authorization": f"Zoho-oauthtoken {tok}", "Accept": "application/json"}
        st = ctx.state

        org = (self._get("/org").get("org") or [{}])[0]
        org_id = str(org.get("zgid") or org.get("id") or "")
        if st.get("org_id") and org_id and st["org_id"] != org_id:
            raise ConnectorError("this sign-in belongs to a different Zoho CRM organisation than before - disconnect and connect the right account")
        st.update(org_id=org_id, org_name=org.get("company_name", ""), currency=org.get("iso_code", ""), time_zone=org.get("time_zone", ""))
        ctx.account = {"org_id": org_id, "org_name": org.get("company_name", "")}
        ctx.notes.append(f"Zoho CRM organisation: {org.get('company_name', '')}")

        now = datetime.now().astimezone()
        daily = st.get("meta_at", "")[:10] != now.strftime("%Y-%m-%d") or not (ctx.out / "stages.csv").exists()
        dmeta = self._available("Deals") if daily or not st.get("deal_fields") else None
        if dmeta is not None:
            st["deal_fields"] = [f for f in DEAL_FIELDS if f in dmeta]
            stage = dmeta.get("Stage") or {}
            rows = [{"stage": v.get("display_value") or v.get("actual_value", ""), "sequence": v.get("sequence_number", i),
                     "probability": v.get("probability", ""), "forecast_type": v.get("forecast_type", "")}
                    for i, v in enumerate(stage.get("pick_list_values") or [], 1)]
            self._csv(ctx, "stages.csv", rows, STAGE_COLS)
        if daily or not st.get("account_fields"):
            ameta = self._available("Accounts")
            gst = next((k for k, f in ameta.items() if re.search(r"gst", f"{k} {f.get('field_label', '')}", re.I)), "")
            st["account_fields"] = [f for f in ACCOUNT_FIELDS if f in ameta] + ([gst] if gst else [])
            st["gstin_field"] = gst
            users, page = [], 1
            while page <= 20:
                r = self._get("/users", {"type": "AllUsers", "page": page, "per_page": 200})
                users += r.get("users") or []
                if not (r.get("info") or {}).get("more_records"):
                    break
                page += 1
            self._csv(ctx, "users.csv", [{"id": u.get("id", ""), "full_name": u.get("full_name", ""), "email": u.get("email", ""),
                                           "status": u.get("status", "")} for u in users], USER_COLS)
            st["meta_at"] = now.isoformat(timespec="seconds")

        # deals and accounts: only what changed since the last run (5 minutes overlap), the first time everything
        since = st.get("cursor", "")
        hdr = (datetime.fromisoformat(since) - timedelta(minutes=5)).isoformat(timespec="seconds") if since else ""
        started = now.isoformat(timespec="seconds")
        deals = self._load(ctx, "deals.csv")
        log = {(r["deal_id"]): r for r in self._rows(ctx, "stage_log.csv")}
        for d in self._records(ctx, "Deals", st["deal_fields"], hdr):
            row = {"id": d.get("id", ""), "deal_name": d.get("Deal_Name", ""), "account_id": _v(d.get("Account_Name"), "id"),
                   "account_name": _v(d.get("Account_Name")), "owner_id": _v(d.get("Owner"), "id"), "owner_name": _v(d.get("Owner")),
                   "owner_email": _v(d.get("Owner"), "email"), "stage": _v(d.get("Stage")), "pipeline": _v(d.get("Pipeline")),
                   "amount": d.get("Amount") if d.get("Amount") is not None else "", "currency": _v(d.get("Currency")),
                   "exchange_rate": d.get("Exchange_Rate") or "", "probability": d.get("Probability") if d.get("Probability") is not None else "",
                   "expected_revenue": d.get("Expected_Revenue") if d.get("Expected_Revenue") is not None else "",
                   "closing_date": d.get("Closing_Date") or "", "created_time": _iso(d.get("Created_Time")), "modified_time": _iso(d.get("Modified_Time")),
                   "last_activity_time": _iso(d.get("Last_Activity_Time")), "lead_source": _v(d.get("Lead_Source")), "type": _v(d.get("Type"))}
            old = log.get(row["id"])
            if not old or old["stage"] != row["stage"]:        # a stage FlowIQ has not seen for this deal: it starts now (or when created)
                # first seen: the last change is the latest it can have entered the stage (ageing is never overstated)
                log[row["id"]] = {"deal_id": row["id"], "stage": row["stage"], "since": row["modified_time"] or started[:19]}
            deals[row["id"]] = row
        gone = self._deleted(ctx, since)
        for i in gone:
            deals.pop(i, None); log.pop(i, None)
        accounts = self._load(ctx, "accounts.csv")
        gf = st.get("gstin_field", "")
        for a in self._records(ctx, "Accounts", st["account_fields"], hdr):
            accounts[a.get("id", "")] = {"id": a.get("id", ""), "account_name": a.get("Account_Name", ""), "gstin": str(a.get(gf) or "").strip().upper() if gf else "",
                                         "owner_name": _v(a.get("Owner")), "industry": _v(a.get("Industry")), "billing_state": a.get("Billing_State") or "",
                                         "modified_time": _iso(a.get("Modified_Time"))}
        self._csv(ctx, "deals.csv", list(deals.values()), DEAL_COLS)
        self._csv(ctx, "accounts.csv", list(accounts.values()), ACCOUNT_COLS)
        self._csv(ctx, "stage_log.csv", list(log.values()), LOG_COLS)
        st["cursor"] = started
        st["counts"] = {"deals": len(deals), "accounts": len(accounts), "deleted_this_run": len(gone)}
        ctx.notes.append(f"{len(deals)} deals, {len(accounts)} accounts")

    def _deleted(self, ctx: Ctx, since: str) -> list[str]:
        if not since:
            return []
        out, page = [], 1                                       # removing an id already gone is harmless, so no time filter here
        while page <= 50:
            r = self._get("/Deals/deleted", {"type": "all", "page": page, "per_page": 200}, since)
            out += [str(x.get("id")) for x in r.get("data") or [] if x.get("id")]
            if not (r.get("info") or {}).get("more_records"):
                break
            page += 1
        return out

    # -- files ----------------------------------------------------------------------------------------------------------
    def _rows(self, ctx: Ctx, name: str) -> list[dict]:
        p = ctx.out / name
        if not p.exists():
            return []
        return list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"))))

    def _load(self, ctx: Ctx, name: str) -> dict:
        return {r["id"]: r for r in self._rows(ctx, name) if r.get("id")}

    def _csv(self, ctx: Ctx, name: str, rows: list[dict], cols: list[str]) -> None:
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
        data = buf.getvalue().encode("utf-8")
        p = ctx.out / name
        if p.exists() and p.read_bytes() == data:          # unchanged: not written again (nothing new for the engine)
            return
        write(ctx, name, data, EVIDENCE)
