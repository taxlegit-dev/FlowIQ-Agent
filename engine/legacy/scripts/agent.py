"""agent.py - FlowIQ Automation Tally agent for Windows (standard library only). Runs every 5 minutes via Task Scheduler
(installed by INSTALL_AGENT.bat). It only FETCHES from Tally (read-only); Claude's scheduled run processes the data.
It also does the few jobs that need Windows itself, asked for by Claude through inbox/agent_requests/<id>.json:
  tally_check        connection check + list of open companies -> logs/tally_sync_last.log (replaces RUN_TALLY_SYNC.bat)
  desktop_shortcut   "FlowIQ Dashboard" shortcut to the dashboard on the user's real Desktop (OneDrive Desktop included)
  setup_mode         keep the fast setup mode on for N more minutes
Answers go to logs/agent_requests/<id>.json. Setup mode (first 60 minutes after INSTALL_AGENT.bat): each run keeps checking
for work every 15 seconds until just before the next 5-minute run, so setup steps do not wait.

Runs a fetch when:
  * inbox/SYNC_NOW exists (written by 'Sync now'); its text says incremental or full
  * the daily incremental time has passed today and today's incremental has not run (also catches up after start-up)
  * it is on/after the monthly full-sync day and this month's full sync has not run
On failure: logs the reason, retries ONCE after 15 minutes, keeps the last good data.
"""
import datetime as dt, json, os, sys, time, traceback
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path.insert(0, HERE)
STATE = os.path.join(ROOT, "logs", "agent_state.json"); LOCK = os.path.join(ROOT, "logs", "agent.lock")
FLAG = os.path.join(ROOT, "inbox", "SYNC_NOW")
REQ = os.path.join(ROOT, "inbox", "agent_requests"); RES = os.path.join(ROOT, "logs", "agent_requests")
SETUP = os.path.join(ROOT, "logs", "setup_mode_until.txt")
LOOP = float(os.environ.get("FQ_AGENT_LOOP", "270")); TICK = float(os.environ.get("FQ_AGENT_TICK", "15"))

def jread(p, d):
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except Exception: return d

def jwrite(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(o, f, indent=2)
    os.replace(p + ".tmp", p)

def log(msg):
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    with open(os.path.join(ROOT, "logs", "agent.log"), "a", encoding="utf-8") as f: f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")

def hm(s, default):
    try: h_, m_ = str(s or default).split(":"); return int(h_), int(m_)
    except Exception: return hm(default, "12:30")

def due(now, st, cfg):
    sync = cfg.get("sync", {})
    ih, im = hm(sync.get("incremental_time"), "12:30"); fh, fm = hm(sync.get("full_time"), "12:30"); fday = int(sync.get("full_day", 1) or 1)
    if os.path.exists(FLAG):
        try: kind = open(FLAG, encoding="utf-8").read().strip() or "incremental"
        except Exception: kind = "incremental"
        return ("full" if "full" in kind else "incremental"), "Sync now"
    if st.get("retry_at") and now >= dt.datetime.fromisoformat(st["retry_at"]):
        return st.get("retry_type", "incremental"), "retry after failure"
    month = now.strftime("%Y-%m")
    if now.day >= fday and st.get("last_full_month") != month and now >= now.replace(hour=fh, minute=fm, second=0):
        return "full", "monthly full sync" + (" (catch-up)" if now.day > fday else "")
    if st.get("last_incremental_date") != now.date().isoformat() and now >= now.replace(hour=ih, minute=im, second=0):
        if st.get("last_full_date") == now.date().isoformat(): return None, ""   # full sync today already covers it
        late = (now - now.replace(hour=ih, minute=im)).total_seconds() > 1800
        return "incremental", "daily incremental" + (" (catch-up after start-up)" if late else "")
    return None, ""

def main():
    cfg = jread(os.path.join(ROOT, "config", "user_settings.json"), {})
    st = jread(STATE, {}); now = dt.datetime.now()
    if os.path.exists(LOCK) and time.time() - os.path.getmtime(LOCK) < 1800: return
    cy = os.path.join(ROOT, "config", "companies.yaml")
    if not os.path.exists(FLAG) and not any(l.strip().startswith("- tally_name:") for l in open(cy, encoding="utf-8")) if os.path.exists(cy) else False:
        return                                   # new install, no company chosen yet: nothing to fetch on schedule
    kind, why = due(now, st, cfg)
    if not kind: return
    open(LOCK, "w").write(str(os.getpid()))
    try:
        if os.path.exists(FLAG):
            try: os.remove(FLAG)
            except OSError: pass
        import tally_connector as tc
        cfg_t = tc.settings()
        log(f"start {kind} sync ({why})")
        st.update(last_attempt_at=now.isoformat(timespec="seconds"), last_attempt_type=kind, last_attempt_reason=why, status="running")
        jwrite(STATE, st)
        try:
            cos = tc.cmd_companies(cfg_t, quiet=True)
            if not cos: raise tc.TallyError("No company is open in Tally.", "Open TallyPrime and load the company.")
            if str((tc.load_yaml(os.path.join(ROOT, "config", "settings.yaml")).get("tally") or {}).get("connector", "mirror")) == "classic":
                res = tc.cmd_fetch_all(cfg_t, run_type=kind)
            else:                                   # universal connector: full copy of all Tally data, changes only, then the classic tables
                import mirror_stage; res = mirror_stage.fetch_all(kind)
            bad = [r for r in res if r.get("status") in ("FAILED", "INCOMPLETE")] if res else [{"errors": [{"error": "no company fetched"}]}]   # INCOMPLETE: the retry resumes it
            if bad: raise tc.TallyError("; ".join(e["error"] for r in bad for e in r.get("errors", [])) or "fetch failed", "See sync/failures.csv")
            st.update(status="ok", last_success_at=dt.datetime.now().isoformat(timespec="seconds"), last_success_type=kind,
                      last_result="; ".join(f"{r['company']}: {r['status']} {r['counts'].get('vouchers', 0)} vouchers" for r in res),
                      last_error="", retry_at=None, retried=False, pending_processing=True)
            if kind == "full": st.update(last_full_month=now.strftime("%Y-%m"), last_full_date=now.date().isoformat())
            st["last_incremental_date"] = now.date().isoformat()
            log("ok " + st["last_result"])
        except Exception as e:
            fix = getattr(e, "fix", "")
            msg = f"{e}" + (f" | FIX: {fix}" if fix else "")
            if not st.get("retried"):
                st.update(status="failed - retry in 15 min", last_error=msg, retry_at=(now + dt.timedelta(minutes=15)).isoformat(timespec="seconds"), retry_type=kind, retried=True)
            else:
                st.update(status="failed", last_error=msg, retry_at=None, retried=False)
                if kind == "incremental": st["last_incremental_date"] = now.date().isoformat()   # give up for today; last good data kept
            log("FAILED " + msg)
        st["last_run_at"] = dt.datetime.now().isoformat(timespec="seconds"); jwrite(STATE, st)
    finally:
        try: os.remove(LOCK)
        except OSError: pass

def setup_active():
    try: return dt.datetime.now() < dt.datetime.fromisoformat(open(SETUP, encoding="utf-8").read().strip())
    except Exception: return False

def tally_check(req):
    """Connection check + open companies (what RUN_TALLY_SYNC.bat used to do, without fetching)."""
    import io, contextlib, tally_connector as tc
    cfg = tc.settings(); buf = io.StringIO(); rows = []; started = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with contextlib.redirect_stdout(buf):
        try: ok = tc.cmd_doctor(cfg)
        except Exception as e: ok = False; print(f"  FAIL {e}")
        try: rows = tc.cmd_companies(cfg)                 # prints "N company(ies) open in Tally:" and one line per company
        except Exception as e: print(f"  FAIL {e}" + (f"\n    FIX: {e.fix}" if getattr(e, "fix", "") else ""))
    out = buf.getvalue()
    with open(os.path.join(ROOT, "logs", "tally_sync_last.log"), "w", encoding="utf-8") as f:
        f.write(f"Run started {started} (agent tally_check)\n{out}Run finished {dt.datetime.now():%Y-%m-%d %H:%M:%S}\n")
    return {"reachable": bool(rows), "checks_ok": bool(ok), "companies": [{"name": r["NAME"], "books_from": tc.tdate(r.get("BOOKSFROM")) or ""} for r in rows],
            "fix": [l.strip()[4:].strip() for l in out.splitlines() if l.strip().startswith("FIX:")]}

def desktop_dir():
    """The user's real Desktop: the shell folder from the registry (OneDrive moves it), else the usual places."""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                p = os.path.expandvars(winreg.QueryValueEx(k, "Desktop")[0])
                if os.path.isdir(p): return p
        except Exception: pass
    home = os.path.expanduser("~")
    for p in (os.path.join(home, "Desktop"), os.path.join(home, "OneDrive", "Desktop")):
        if os.path.isdir(p): return p
    raise RuntimeError("Desktop folder not found")

def desktop_shortcut(req):
    import re
    url = str(req.get("url") or "")
    if not re.fullmatch(r"https://claude\.ai/[A-Za-z0-9/_\-]+", url): raise ValueError("only a claude.ai dashboard link can be put on the Desktop")
    name = re.sub(r'[\\/:*?"<>|]', "", str(req.get("name") or "FlowIQ Dashboard")).strip() or "FlowIQ Dashboard"
    icon = os.path.join(ROOT, "assets", "flowiq.ico"); path = os.path.join(desktop_dir(), name + ".url")
    txt = "[InternetShortcut]\r\nURL=" + url + "\r\n" + (f"IconFile={icon}\r\nIconIndex=0\r\n" if os.path.exists(icon) else "")
    with open(path, "w", encoding="utf-8", newline="") as f: f.write(txt)
    log(f"desktop shortcut: {path} -> {url}"); return {"path": path, "url": url}

def setup_mode(req):
    mins = max(1, min(240, int(req.get("minutes") or 60)))
    until = (dt.datetime.now() + dt.timedelta(minutes=mins)).isoformat(timespec="seconds")
    os.makedirs(os.path.dirname(SETUP), exist_ok=True); open(SETUP, "w", encoding="utf-8").write(until); return {"setup_mode_until": until}

def tally_capabilities(req):
    """Which optional voucher fields (orders, godowns, e-invoice, e-way bill, HSN / GST rate per line...) the open
    company keeps. Read-only, one small request on a recent window. Answer also saved in logs/tally_capabilities.json."""
    import io, contextlib, tally_connector as tc, tally_capabilities as tcap
    cfg = tc.settings(); out = {}
    cos = [req["company"]] if req.get("company") else [r["NAME"] for r in tc.cmd_companies(cfg, quiet=True)]
    for co in cos:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): res = tcap.probe(tc, cfg, co, req.get("to"), say=print)
        out[co] = {"window": res.get("window"), "vouchers_seen": res.get("vouchers_seen"), "error": res.get("error", ""),
                   "voucher_types_seen": res.get("voucher_types_seen"), "base_fields_filled": res.get("base_fields_filled"),
                   "fields": {k: v["status"] + (f" ({v['filled']}) e.g. {v.get('samples')}" if v.get("filled") else "")
                              + (f" placeholders {v['placeholders_seen']}" if v.get("placeholders_seen") else "") for k, v in (res.get("fields") or {}).items()},
                   "log": buf.getvalue()[-600:]}
    return out

def mirror(req):
    """Universal copy of everything the company keeps in Tally (scripts/tally_mirror.py): discovery, full / changes-only
    extraction, lossless storage under companies/<company>/mirror/. Read-only."""
    import io, contextlib, tally_mirror as tm
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res = tm.run(req["company"], req.get("mode") or "auto", req.get("from"), req.get("to"))
    res["log_tail"] = buf.getvalue()[-1500:]
    log(f"mirror {req['company']}: {res.get('status')} {res.get('kind')} {res.get('vouchers_fetched')} vouchers, {res.get('requests')} requests")
    return res

HANDLERS = {"mirror": mirror, "tally_capabilities": tally_capabilities, "tally_check": tally_check, "desktop_shortcut": desktop_shortcut, "setup_mode": setup_mode}

def process_requests():
    """Jobs Claude asked for (inbox/agent_requests/*.json): answer in logs/agent_requests/<id>.json, then move the request to done/."""
    if not os.path.isdir(REQ): return
    import glob, shutil
    for p0 in sorted(glob.glob(os.path.join(REQ, "*.json"))):
        p = p0[:-5] + ".running"
        try: os.replace(p0, p)                    # claimed by this run; another agent run will not pick it up
        except OSError: continue
        req = jread(p, {}); rid = str(req.get("id") or os.path.splitext(os.path.basename(p))[0]); kind = req.get("type")
        out = {"id": rid, "type": kind, "at": dt.datetime.now().isoformat(timespec="seconds")}
        try:
            if kind not in HANDLERS: raise ValueError(f"unknown request type {kind!r}")
            out.update(ok=True, result=HANDLERS[kind](req))
        except Exception as e:
            out.update(ok=False, error=str(e)[:400]); log(f"request {rid} ({kind}) failed: {e}")
        jwrite(os.path.join(RES, rid + ".json"), out)
        os.makedirs(os.path.join(REQ, "done"), exist_ok=True)
        try: shutil.move(p, os.path.join(REQ, "done", os.path.basename(p0)))
        except OSError: pass

def mis_exports():
    """MIS reports the processing step queued for a folder outside Documents (Settings > MIS > save folder)."""
    import shutil
    q = os.path.join(ROOT, "inbox", "mis_exports.json"); Q = jread(q, {"items": []}); left = []
    if not Q.get("items"): return
    for it in Q["items"]:
        try:
            dst = os.path.expandvars(os.path.expanduser(it["dst"])); os.makedirs(dst, exist_ok=True)
            shutil.copy2(os.path.join(ROOT, it["src"]), os.path.join(dst, os.path.basename(it["src"]))); log(f"MIS copied to {dst}")
        except Exception as e:
            it["error"] = str(e); it["tries"] = it.get("tries", 0) + 1
            if it["tries"] < 5: left.append(it)
            else: log(f"MIS copy to {it.get('dst')} given up: {e}")
    jwrite(q, {"items": left})

def quick_steps():
    """What can arrive at any moment: Claude's requests, a Sync now, approved Tally entries and WhatsApp reminders."""
    try: process_requests()
    except Exception: log("requests step failed: " + traceback.format_exc()[-400:])
    try: main()
    except Exception: log("agent crash: " + traceback.format_exc()[-800:])
    try:                                    # Action Hub approvals that write to Tally (config/tally_write.json): post + verify
        import tally_write; tally_write.process(log)
    except Exception: log("tally write step failed: " + traceback.format_exc()[-400:])
    try:                                    # WhatsApp reminders queued by Claude after the owner's approval (config/whatsapp.json)
        import whatsapp_send; whatsapp_send.process(log)
    except Exception: log("whatsapp step failed: " + traceback.format_exc()[-400:])

if __name__ == "__main__":
    t0 = time.time()
    quick_steps()
    try:                                    # Settings > Documents: copy folders outside Documents so the processing step can read them
        import sources; sources.mirror(log)
    except Exception: log("sources mirror failed: " + traceback.format_exc()[-400:])
    try: mis_exports()
    except Exception: log("MIS copy step failed: " + traceback.format_exc()[-400:])
    try:                                    # once a day: zip old raw XML, committed fetches and old reports (verified before removal)
        import storage; storage.housekeep(log)
    except Exception: log("storage housekeeping failed: " + traceback.format_exc()[-400:])
    while setup_active() and time.time() - t0 + TICK < LOOP:   # setup mode: keep answering every 15 s until just before the next run
        time.sleep(TICK); quick_steps()
    # WhatsApp reminders approved in the Action Hub are sent within seconds of reaching the queue: between the 5-minute runs,
    # look at the WhatsApp queue every 15 s and send anything new (nothing else runs in this loop).
    try:
        import whatsapp_send
        while time.time() - t0 + TICK < LOOP:
            time.sleep(TICK)
            if os.path.isdir(whatsapp_send.OUTBOX) and any(f.endswith(".json") for f in os.listdir(whatsapp_send.OUTBOX)):
                try: whatsapp_send.process(log)
                except Exception: log("whatsapp step failed: " + traceback.format_exc()[-400:])
    except Exception: log("whatsapp watch failed: " + traceback.format_exc()[-400:])
