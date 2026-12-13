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
      sent["owner"] == ["[TES - seharusnya ke grup Daily Dose GG - ADM]\nA4\nMohon konfirmasi bonus David cukup +1 bulan?"])
check("test mode: no tag, case not asking the admin, not counted as sent", case["status"] == "ready" and not case.get("claudeAsked"))
q.claude_to_group({}, case, 1300, GROUPS, "question")
check("test mode: shown once per file version", len(sent["owner"]) == 1)

q, sent = load(test=False)
q.group_for = lambda branch, groups=None: "g1@g.us"
q.claude_to_group({}, case, 2000, GROUPS, "question")
check("test mode off: the still-relevant question goes to the group, tagged",
      sent["group"] == [("g1@g.us", "A4\nMohon konfirmasi bonus David cukup +1 bulan?", ["6281234567890"])] and case["status"] == "asking_admin")

q, sent = load(test=False, skip=True)
q.group_for = lambda branch, groups=None: "g1@g.us"
other = new_case()
other["testSent"] = [{"field": "question", "forVersion": "ab12cd34", "at": 1}]
q.claude_to_group({}, other, 3000, GROUPS, "question")
check("owner said no resend: skipped and noted", sent["group"] == [] and other["claudeAsked"][-1].get("skipped"))

# Long texts from Claude are shortened before they reach a group; facts never change.
q, sent = load(test=False)
long_ = ('A8 Jhason Limman Kurniawan\nPaket 3 bulan sampai 7 Feb 2027. Alasan pengajuan "+2 minggu", tapi tanggal yang diajukan '
         '21 Mar 2027 (+6 minggu). Kalau +2 minggu seharusnya 21 Feb 2027.\n1. Yang benar +2 minggu atau +6 minggu?\n'
         '2. Bonus ini dari promo apa?\n3. Perjanjian dan data wajah Jhason belum diisi di sistem, mohon dilengkapi saat member datang.')
short = ("A8 Jhason Limman Kurniawan, paket 3 bulan s/d 7 Feb 2027\n1. Alasan +2 minggu, diajukan 21 Mar 2027 (+6 minggu). "
         "Yang benar?\n2. Bonusnya dari promo apa?\n3. Perjanjian dan data wajah belum diisi, mohon dilengkapi.")
reply = lambda text: (lambda body: {"choices": [{"message": {"content": text}}]})  # noqa: E731
check("long text shortened", q.shorten_for_group(long_, reply(short)) == (short, True))
check("a new number keeps the original", q.shorten_for_group(long_, reply(short.replace("2027 (+6", "2028 (+6"))) == (long_, False))
check("short text untouched", q.shorten_for_group("A1: Mohon konfirmasi jamnya?", reply(short)) == ("A1: Mohon konfirmasi jamnya?", False))


def boom(body):
    raise OSError("down")


check("model down keeps the original", q.shorten_for_group(long_, boom) == (long_, False))


# A text that announces a decision never reaches the group before the owner decides.
q, sent = load(test=False)
q.group_for = lambda branch, groups=None: "g1@g.us"
dec = new_case()
dec["claude"] = {"forVersion": "v9", "version": 3, "info": "A2 - Brigitta: pengajuan batal tidak disetujui owner. Sesi tidak dikembalikan."}
ok, why = q.claude_to_group({}, dec, 5000, GROUPS, "info")
check("decision text held back from the group", not ok and sent["group"] == [] and "keputusan" in why.lower() or why == "announces a decision the owner has not made")
check("owner told the text was held", sent["owner"] and "tidak dikirim ke grup" in sent["owner"][-1])

# A combined message (two codes, the same question) in test mode: one copy to the owner, nothing to the group.
def pair(question):
    out = {}
    for code, member in (("A4", "David"), ("A5", "Mira")):
        c = new_case()
        c.update(code=code, member=member, claude={"forVersion": f"v-{code}", "version": 1, "question": question})
        out[code] = c
    return {"cases": out}


q, sent = load(test=True)
q.group_for = lambda branch, groups=None: "g1@g.us"
state = pair("Bonus cukup +1 bulan?")
q.claude_round(state, 6000, GROUPS)
check("test mode, combined: one copy to the owner with both blocks and the question once",
      sent["owner"] == ["[TES - seharusnya ke grup Daily Dose GG - ADM]\nA4 - David\n\nA5 - Mira\n\nBonus cukup +1 bulan?"] and sent["group"] == [])
check("test mode, combined: each code marked as shown, none asking", all(c["testSent"] and c["status"] == "ready" for c in state["cases"].values()))
q.claude_round(state, 6100, GROUPS)
check("test mode, combined: shown once", len(sent["owner"]) == 1)
q, sent = load(test=False)
q.group_for = lambda branch, groups=None: "g1@g.us"
q.claude_round(state, 7000, GROUPS)
check("test mode off: the combined message goes to the group, both admins tagged once",
      sent["group"] == [("g1@g.us", "A4 - David\n\nA5 - Mira\n\nBonus cukup +1 bulan?", ["6281234567890"])]
      and all(c["status"] == "asking_admin" for c in state["cases"].values()))

q, sent = load(test=False)
q.group_for = lambda branch, groups=None: "g1@g.us"
state = pair("Pengajuan ini tidak disetujui, sesi tidak dikembalikan.")
q.claude_round(state, 8000, GROUPS)
check("decision guard on a would-be combined message: nothing to the group, the owner told per code",
      sent["group"] == [] and len(sent["owner"]) == 2 and all("tidak dikirim ke grup" in m for m in sent["owner"]))

print("FAILED" if FAILS else "ALL PASSED")
sys.exit(1 if FAILS else 0)
