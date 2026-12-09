"""Housing-society use cases UC55-UC65: wiring, configuration and a run on a company with no registers (every check that needs
a register reports it as Missing, nothing is assumed). With FLOWIQ_AOA_DATASET set to a golden dataset folder, the full answer-key
check also runs (tests/society_fixture.py + tests/society_check.py)."""
import json, os, re, shutil, subprocess, sys
from pathlib import Path

import pandas as pd
import pytest
import yaml

from flowiq_engine.settings import LEGACY

sys.path.insert(0, str(LEGACY / "scripts"))
SOC = [f"UC{i}" for i in range(55, 66)]


def _cfg(name):
    return yaml.safe_load((LEGACY / "config" / name).read_text(encoding="utf-8"))


def test_society_plugins_are_wired():
    import usecases as UCP
    mods = UCP.discover()
    R, REQ, EV = _cfg("rules.yaml"), _cfg("usecase_requirements.yaml"), _cfg("evidence_types.yaml")
    for uc in SOC:
        m = mods[uc]
        assert m.ID == uc and m.WHY and callable(m.detect) and callable(m.prepare)
        b = R["use_cases"][uc]
        assert b["enabled"] is False and b["owner_role"] and b["sla_days"] and b["name"]
        assert R["outcome_mapping"]["use_case_metric"][uc] in R["outcome_mapping"]["metrics"]
        assert uc in R["outcome_mapping"]["precedence"]
        assert uc in REQ["use_cases"] and uc in EV["use_cases"]
        for need in REQ["use_cases"][uc]["needs"].values():       # every register a use case needs is a known evidence type
            if need["type"] == "evidence": assert need["evidence"] in EV["types"], need
        for kind in EV["use_cases"][uc]: assert kind in EV["types"], kind
        for spec in getattr(m, "SPECS", {}).values(): assert {"type", "label", "to", "ask"} <= set(spec)
    assert set(R["society"]) >= {"flat_key_pattern", "suspense_ledger_regex", "member_income_regex"}


def test_society_catalogue_matches_web():
    ts = (LEGACY.parent.parent / "web" / "src" / "lib" / "catalogue.ts")
    if not ts.exists(): pytest.skip("web catalogue not in this checkout")
    ids = set(re.findall(r'id: "(UC\d+)"', ts.read_text(encoding="utf-8")))
    assert set(SOC) <= ids


def test_society_runs_with_no_registers():
    """A society in Tally with none of its registers added: no error, no finding from a register it does not have, and the
    missing registers are listed."""
    import usecases as UCP, run_usecases as RU, common
    cid = "_pytest_society"
    R = common.rules(cid)
    for uc in SOC: R["use_cases"][uc]["enabled"] = True
    mem = [f"A-{i:04d} Member {i}" for i in (101, 102)]
    ledgers = pd.DataFrame({"NAME": mem + ["Maintenance Charges", "Bank CA"], "PARENT": ["Members - Tower A"] * 2 + ["Direct Incomes", "Bank Accounts"],
                            "OPENINGBALANCE": ["-5000", "0", "0", "0"]})
    groups = pd.DataFrame({"NAME": ["Members - Tower A"], "PARENT": ["Sundry Debtors"]})
    v = pd.DataFrame({"voucher_key": ["v1", "v2"], "VOUCHERNUMBER": ["MB/1", "RV/1"], "VOUCHERTYPENAME": ["Sales", "Receipt"], "BASETYPE": ["Sales", "Receipt"],
                      "REFERENCE": ["MB/1", "N1"], "NARRATION": ["Maintenance bill", "NEFT"], "PARTYLEDGERNAME": [mem[0], mem[0]],
                      "txn_date": ["2026-04-01", "2026-04-05"], "ISCANCELLED": "No", "ISOPTIONAL": "No", "total_debit": ["3000", "3000"]})
    v["d"] = pd.to_datetime(v["txn_date"]); v["amt"] = 3000.0
    L = pd.DataFrame({"voucher_key": ["v1", "v1", "v2", "v2"], "ledger": [mem[0], "Maintenance Charges", "Bank CA", mem[0]], "a": [-3000.0, 3000.0, -3000.0, 3000.0],
                      "BASETYPE": ["Sales", "Sales", "Receipt", "Receipt"], "VOUCHERTYPENAME": ["Sales", "Sales", "Receipt", "Receipt"], "PARTYLEDGERNAME": mem[0]})
    L["d"] = pd.to_datetime(["2026-04-01"] * 2 + ["2026-04-05"] * 2)
    D = {"ledgers": ledgers, "groups": groups, "vouchers": v, "live": v, "voucher_lines": L, "L_live": L, "bill_allocations": pd.DataFrame(),
         "inventory_lines": pd.DataFrame(), "bills_raw": pd.DataFrame(), "trial_balance": pd.DataFrame(), "asof": pd.Timestamp("2026-10-31"),
         "lp": {**{m: "Sundry Debtors" for m in mem}, "Maintenance Charges": "Direct Incomes", "Bank CA": "Bank Accounts"}}
    try:
        F = RU.Findings(cid, R); ctx = UCP.Ctx(cid, R, {}); mods = UCP.discover()
        for uc in SOC:
            note = mods[uc].detect(D, F, ctx)
            assert isinstance(note, str)
        assert not [r for r in F.rows if r["use_case"] != "UC55"]          # nothing from a register that is not there
        missing = " ".join(str(v.get("detail", "")) for k, v in F.status.items() if k.endswith("_missing"))
        for kind in ("society_payments", "society_bills", "contracts_register", "fd_register", "discom_bills", "form26as"):
            assert kind in missing
    finally:
        shutil.rmtree(LEGACY / "companies" / cid, ignore_errors=True)


@pytest.mark.skipif(not os.environ.get("FLOWIQ_AOA_DATASET"), reason="set FLOWIQ_AOA_DATASET to a housing-society golden dataset folder")
def test_society_answer_key():
    ds = Path(os.environ["FLOWIQ_AOA_DATASET"]); here = Path(__file__).parent; cid = "_pytest_aoa"
    try:
        subprocess.run([sys.executable, str(here / "society_fixture.py"), str(ds), str(LEGACY), cid], check=True)
        out = subprocess.run([sys.executable, str(here / "society_check.py"), str(LEGACY), cid, str(ds / "99_Answer_Key" / "planted_scenarios.json")],
                             check=True, capture_output=True, text=True).stdout
        assert "MISSED" not in out and "ERROR" not in out, out
    finally:
        shutil.rmtree(LEGACY / "companies" / cid, ignore_errors=True)
        shutil.rmtree(LEGACY / "config" / "companies" / cid, ignore_errors=True)
