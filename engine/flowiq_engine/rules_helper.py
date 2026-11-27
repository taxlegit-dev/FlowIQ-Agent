"""Company rules for the web app's Rules page. Runs INSIDE a temporary copy of the legacy package (copied to
scripts/_rules_helper.py by flowiq_engine.rules), so it uses exactly the rules logic the use cases use
(scripts/common.rules = global rules.yaml deep-merged with config/companies/<id>/rules.yaml, and scripts/rules_sheet.py for
labels, defaults and validation). Reads one JSON request on stdin, prints one JSON answer on stdout. Writes nothing outside
the temporary copy; the caller sends the resulting rules file back to the PC.

  view   {cid, profile}                       -> {rows, suggestions}
  apply  {cid, changes:[{path, value, raw}], profile} -> {rules_yaml, changes, errors}
  export {cid}                                -> {name, b64}
"""
import base64
import copy
import datetime as dt
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import yaml  # noqa: E402

import common  # noqa: E402
import rules_sheet as RS  # noqa: E402

# Per-company switches the use cases read but the global rules file does not list (off = the use case runs as before).
SWITCHES = [
    ("use_cases.UC5.thresholds.msme_in_uc18", "UC5", "Run the MSME 45-day check in UC18 instead of UC5",
     "Switch on when UC18 (MSME payments) is selected for this company, so MSME dues are reported once."),
    ("use_cases.UC6.thresholds.rcm_and_blocked_checks", "UC6", "Reverse-charge and blocked-credit (17(5)) checks",
     "Adds: reverse charge not paid, and blocked credit u/s 17(5) kept out of recoverable input credit."),
    ("use_cases.UC7.thresholds.open_po_checks", "UC7", "Open-PO checks",
     "Adds: open purchase orders past their due date, and goods received but not billed."),
    ("mis.financials", "MIS", "Financials pages in the weekly / monthly MIS",
     "Adds profit and loss, balance sheet and cash-flow pages to the MIS for this company."),
]
SWITCH_PATHS = {s[0] for s in SWITCHES}


def _get(d, path):
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _set(d, path, value):
    ks = path.split(".")
    for k in ks[:-1]:
        nxt = d.get(k)
        if not isinstance(nxt, dict):
            nxt = d[k] = {}
        d = nxt
    d[ks[-1]] = value


def _kind(path, cur, dflt):
    v = cur if cur is not None else dflt
    if path.endswith("penalty_ledgers"):
        return "ledgers"
    if path in RS.OPTIONAL_DAYS:
        return "days"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "json"
    if v is None and re.search(r"(_rs|_pct|_days|_n|_multiple|_score)$", path):
        return "number"
    return "text"


def _show(v, path):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    return str(RS._fmt(v, path))


def rows(cid):
    R, G = common.rules(cid), common.rules(None)
    out = []
    for r in RS._rows(cid):
        if r["path"] in SWITCH_PATHS or r["path"].startswith("planned_use_cases.") or r["path"].endswith("_is_default"):
            continue                                            # switches listed below; catalogue placeholders are not built
        uc = r["path"].split(".")[1] if r["path"].startswith("use_cases.") else None
        out.append({"path": r["path"], "area": r["area"], "use_case": uc, "name": r["name"], "rule": r["path"].split(".")[-1],
                    "meaning": r["meaning"], "unit": r["unit"], "why": r["why"], "where": r["where"], "how": r["how"],
                    "status": r["status"], "kind": _kind(r["path"], r["current"], r["default"]),
                    "current": _show(r["current"], r["path"]), "default": _show(r["default"], r["path"]),
                    "changed": r["current"] != r["default"]})
    for path, area, label, how in SWITCHES:
        cur, dflt = bool(_get(R, path)), bool(_get(G, path))
        out.append({"path": path, "area": "Switches", "use_case": area if area.startswith("UC") else None, "name": area,
                    "rule": path.split(".")[-1], "meaning": label, "unit": "yes / no", "why": "", "where": "", "how": how,
                    "status": "", "kind": "bool", "current": "yes" if cur else "no", "default": "yes" if dflt else "no",
                    "changed": cur != dflt})
    return out


def suggestions(profile):
    """The company profile's proposals, flattened: one row per setting with the effect measured on this company's data."""
    out = []
    for uc, x in ((profile or {}).get("use_cases") or {}).items():
        if x.get("outcome") == "not_applicable":
            out.append({"path": f"applicability.{uc}", "use_case": uc, "value": x.get("why", "not applicable"),
                        "show": "not applicable", "class": "not_applicable", "why": x.get("why", ""), "effect": ""})
        for cls, items in (("proposed", x.get("tuning")), ("review", x.get("review")), ("optional", x.get("optional"))):
            for t in items or []:
                eff = "; ".join((f"{u}: {e.get('added', 0)} new" if t.get("coverage") else
                                 f"{u}: {e.get('cleared', 0)} cleared" + (f", {e['added']} new" if e.get("added") else ""))
                                for u, e in (t.get("effect") or {}).items())
                ks = t["key"].split(".")
                owner = ks[1] if len(ks) > 2 and ks[0] == "use_cases" else uc
                out.append({"path": t["key"], "use_case": owner, "value": t["value"], "show": _show(t["value"], t["key"]),
                            "was": _show(t.get("was"), t["key"]), "class": cls, "why": t.get("why", ""), "effect": eff,
                            "cleared_items": (t.get("cleared_items") or [])[:5], "new_items": (t.get("new_items") or [])[:5]})
    return out


def _parse(path, raw, cur_row, cur_val):
    s = str(raw).strip()
    blank = s.lower() in ("", "blank", "clear", "none", "-")
    if path in SWITCH_PATHS:
        if s.lower() in ("yes", "true", "1", "on"):
            return True
        if s.lower() in ("no", "false", "0", "off"):
            return False
        raise ValueError("choose yes or no")
    if path.endswith("penalty_ledgers"):
        return None if blank else [x.strip() for x in s.split("|") if x.strip()]
    if path in RS.OPTIONAL_DAYS:
        if blank:
            return None
        try:
            f = float(s.replace(",", ""))
        except ValueError:
            raise ValueError("enter whole days between 0 and 365, or leave it blank") from None
        if f != int(f) or not 0 <= f <= 365:
            raise ValueError("enter whole days between 0 and 365, or leave it blank")
        return int(f)
    if s == "":
        raise ValueError("enter a value (or use 'Reset to default')")
    return RS._parse(s, cur_val, path)


def apply(cid, changes, profile, company_file):
    rowmap = {r["path"]: r for r in rows(cid)}
    sugg = {s["path"]: s for s in suggestions(profile)}
    R, G = common.rules(cid), common.rules(None)
    cur = copy.deepcopy(company_file)
    done, errors = [], []
    for c in changes:
        path = str(c.get("path", ""))
        try:
            if c.get("reset"):                                  # back to the global default: drop the company's own value
                if path not in rowmap:
                    raise ValueError("unknown rule")
                new = _get(G, path)
                _drop(cur, path)
                if path.startswith("use_cases.") and _get(cur, path + "_is_default"):
                    _drop(cur, path + "_is_default")
            elif c.get("raw", True):
                if path not in rowmap:
                    raise ValueError("unknown rule")
                new = _parse(path, c.get("value", ""), rowmap[path], _get(R, path))
                _set(cur, path, new)
                if path.startswith("use_cases.") and _get(R, path + "_is_default"):
                    _set(cur, path + "_is_default", False)       # a value the owner typed confirms the assumption
            else:                                               # a profile suggestion, applied as measured
                if path not in sugg:
                    raise ValueError("not a current suggestion from the company profile")
                new = sugg[path]["value"]
                _set(cur, path, new)
            old = _get(R, path)
            if old != new or c.get("reset"):
                done.append({"path": path, "old": _show(old, path), "new": _show(new, path)})
        except Exception as e:                                  # noqa: BLE001 - every bad value is reported, none saved
            msg = str(e)
            if "could not convert" in msg or "invalid literal" in msg:
                msg = "enter a number (no commas or units)"
            elif "Expecting" in msg:
                msg = "enter the value in the same form as the current one"
            errors.append({"path": path, "error": msg[:200]})
    if errors:
        return {"rules_yaml": None, "changes": done, "errors": errors}
    head = f"# {cid} - company rules (merged over config/rules.yaml). Last change {dt.datetime.now():%Y-%m-%d %H:%M} from FlowIQ (Rules page)\n"
    text = head + yaml.safe_dump(cur, sort_keys=False, allow_unicode=True) if cur else head
    p = common.company_cfg_path(cid, "rules.yaml")             # read back what the use cases will now use
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    common._RULES.clear()
    after = common.rules(cid)
    for d in done:
        c = next(x for x in changes if x.get("path") == d["path"])
        want = _get(G, d["path"]) if c.get("reset") else (sugg[d["path"]]["value"] if not c.get("raw", True) else None)
        if want is not None and _get(after, d["path"]) != want:
            return {"rules_yaml": None, "changes": done, "errors": [{"path": d["path"], "error": "saved but read back differently"}]}
    return {"rules_yaml": text, "changes": done, "errors": []}


def _drop(d, path):
    ks = path.split(".")
    stack = [d]
    for k in ks[:-1]:
        d = d.get(k) if isinstance(d, dict) else None
        if not isinstance(d, dict):
            return
        stack.append(d)
    d.pop(ks[-1], None)
    for i in range(len(ks) - 2, -1, -1):                       # remove parents left empty
        if not stack[i + 1]:
            stack[i].pop(ks[i], None)


def main():
    req = json.loads(sys.stdin.read() or "{}")
    cmd, cid = req.get("cmd"), req["cid"]
    company_file = common.load_company_yaml(cid, "rules.yaml")
    if cmd == "view":
        res = {"rows": rows(cid), "suggestions": suggestions(req.get("profile"))}
    elif cmd == "apply":
        res = apply(cid, req.get("changes") or [], req.get("profile"), company_file)
    elif cmd == "export":
        out = os.path.join(common.ROOT, "RULES_INPUT.xlsx")
        RS.export(cid, out)
        with open(out, "rb") as f:
            res = {"name": f"RULES_INPUT_{cid}.xlsx", "b64": base64.b64encode(f.read()).decode()}
    else:
        res = {"error": "unknown command"}
    sys.stdout.write("\n" + json.dumps(res, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
