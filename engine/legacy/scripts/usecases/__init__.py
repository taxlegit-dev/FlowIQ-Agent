"""
scripts/usecases/ - plug-in use cases. UC1-UC5 live in run_usecases.py; every other use case is one file here.

A use case file defines:
    ID   = "UC9"                          # must also have a block in config/rules.yaml > use_cases (name, thresholds, owner ...)
    WHY  = "short reason"                 # one line used in the Action Hub
    def detect(D, F, ctx): ...            # adds findings with F.add(ID, ...); returns a note ("" when it ran normally)
    def prepare(f, ctx): ...              # optional: (action dict, investigation checks, cause) for one finding, or None
and lists its data needs in config/usecase_requirements.yaml (checked by data_inventory.py before detect runs).
Nothing in the Tally connector, the stored data or the engine changes to add one. A missing field is reported, never assumed.
"""
import glob, importlib, os, re

HERE = os.path.dirname(os.path.abspath(__file__))


def discover():
    """Plug-ins in use-case number order; a plug-in with RUN_LAST = True (it reads the other use cases' findings, e.g. the
    payment run, the close tracker, the audit pack) runs after all the others."""
    mods = []
    for p in glob.glob(os.path.join(HERE, "uc*.py")):
        m = importlib.import_module("usecases." + os.path.splitext(os.path.basename(p))[0])
        if getattr(m, "ID", None) and hasattr(m, "detect"): mods.append(m)
    key = lambda m: (bool(getattr(m, "RUN_LAST", False)), int(re.sub(r"\D", "", m.ID) or 0))
    return {m.ID: m for m in sorted(mods, key=key)}


class Ctx:
    """What a use case gets besides the data (D) and the findings list (F)."""
    def __init__(self, cid, R, inventory=None):
        self.cid, self.R, self.inv = cid, R, (inventory or {}).get("use_cases", {})

    def thresholds(self, uc):
        return (self.R["use_cases"].get(uc) or {}).get("thresholds") or {}

    def check(self, uc, check_id):
        """(runnable, missing list) for one check of a use case, from the data inventory (config/usecase_requirements.yaml)."""
        for c in (self.inv.get(uc) or {}).get("checks", []):
            if c["id"] == check_id: return c["runnable"], c.get("missing", [])
        return True, []
