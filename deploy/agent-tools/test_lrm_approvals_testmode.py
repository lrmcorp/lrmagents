"""Approval test mode (python3 test_lrm_approvals_testmode.py): Claude's group messages go to the owner,
marked with the group they were meant for, and still go to the group once test mode is off."""
import importlib
import os
import sys
import types


def _mod(name):
    m = types.ModuleType(name)
    sys.modules[name] = m
    return m


_mod("common")
_mod("common.log").logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None)
_mod("config").conf = lambda: {}
sys.modules["config"].get_data_root = lambda: "/tmp"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


def load(test, skip=False):
    os.environ["APPROVAL_TEST_MODE"] = "true" if test else "false"
    os.environ["LRMAGENT_APPROVAL_SKIP_TEST_RESEND"] = "true" if skip else "false"
    import lrm_approvals as q
    q = importlib.reload(q)
    sent = {"owner": [], "group": []}
    q.send_owner = lambda text: sent["owner"].append(text)
    q.send_group = lambda jid, text, mentions=None: sent["group"].append((jid, text, mentions))
    q.admin_mention = lambda case, jid: "6281234567890"
    q.claude_review = lambda case: case["claude"]
    return q, sent


GROUPS = [{"jid": "g1@g.us", "name": "Daily Dose GG - ADM"}]


def new_case():
    return {"code": "A4", "status": "ready", "branch": "Daily Dose Green Garden", "log": [],
            "claude": {"forVersion": "ab12cd34", "version": 2, "question": "Mohon konfirmasi bonus David cukup +1 bulan?"}}


q, sent = load(test=True)
q.group_for = lambda branch, groups=None: "g1@g.us"
case = new_case()
ok, why = q.claude_to_group({}, case, 1000, GROUPS, "question")
check("test mode: nothing to the group", sent["group"] == [] and not ok)
check("test mode: to the owner, marked with the group it was meant for",
      sent["owner"] == ["[TES - seharusnya ke grup Daily Dose GG - ADM]\nA4: Mohon konfirmasi bonus David cukup +1 bulan?"])
check("test mode: no tag, case not asking the admin, not counted as sent", case["status"] == "ready" and not case.get("claudeAsked"))
q.claude_to_group({}, case, 1300, GROUPS, "question")
check("test mode: shown once per file version", len(sent["owner"]) == 1)

q, sent = load(test=False)
q.group_for = lambda branch, groups=None: "g1@g.us"
q.claude_to_group({}, case, 2000, GROUPS, "question")
check("test mode off: the still-relevant question goes to the group, tagged",
      sent["group"] == [("g1@g.us", "A4: Mohon konfirmasi bonus David cukup +1 bulan?", ["6281234567890"])] and case["status"] == "asking_admin")

q, sent = load(test=False, skip=True)
q.group_for = lambda branch, groups=None: "g1@g.us"
other = new_case()
other["testSent"] = [{"field": "question", "forVersion": "ab12cd34", "at": 1}]
q.claude_to_group({}, other, 3000, GROUPS, "question")
check("owner said no resend: skipped and noted", sent["group"] == [] and other["claudeAsked"][-1].get("skipped"))
print("FAILED" if FAILS else "ALL PASSED")
sys.exit(1 if FAILS else 0)
