"""Standalone tests for the Approval Queue's group side (python3 test_lrm_approvals_groups.py): requests posted
only in a branch group, owner/management decisions there, merging with API requests, "all" branches."""
import copy
import datetime
import os
import sys
import tempfile
import types


def _mod(name):
    m = types.ModuleType(name)
    sys.modules[name] = m
    return m


_mod("common")
_mod("common.log").logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                                  error=lambda *a, **k: None, debug=lambda *a, **k: None)
_mod("config").conf = lambda: {"external_api_token": "t"}
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["LRMAGENT_DD_API_BASE"] = "http://dd.test"
os.environ["LRMAGENT_DD_API_TOKEN"] = "tok"
os.environ.pop("LRMAGENT_APPROVAL_BRANCHES", None)
import lrm_approvals as q  # noqa: E402
import lrm_sysalert as alert  # noqa: E402

alert.STATE_FILE = tempfile.mktemp(suffix=".json")
ALERTS = []
alert.send = ALERTS.append
q.CLAUDE_EVERY = 0
FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


WIB = q.WIB
T = lambda d, h, m=0: datetime.datetime(2026, 12, d, h, m, tzinfo=WIB).timestamp()  # noqa: E731
ms = lambda d, h, m=0: int(T(d, h, m) * 1000)  # noqa: E731
iso = lambda t: datetime.datetime.fromtimestamp(t, WIB).isoformat()  # noqa: E731
UNTAR = "444-4@g.us"
GROUPS = [{"jid": UNTAR, "name": "Daily Dose Untar - ADM", "agent": "default", "agents": []},
          {"jid": "333-3@g.us", "name": "Daily Dose MK - ADM", "agent": "default", "agents": []}]


def api_request(id_, member="Ratih Kusuma", branch="Daily Dose Untar", created=None, **over):
    req = {"id": id_, "type": "cancel", "status": "pending", "createdAt": iso(created or T(15, 10)), "version": 1,
           "requestedBy": {"name": "Sinta", "role": "admin"}, "branch": {"name": branch}, "member": {"name": member},
           "booking": {"classType": "Reformer", "className": "Reformer", "startAt": iso(T(19, 8)), "seats": 1,
                       "participants": [{"name": member}]},
           "package": {"name": "Reformer 10x", "classType": "Reformer", "branch": {"name": branch}, "active": True,
                       "startsAt": iso(T(1, 0)), "expiresAt": iso(T(31, 23)), "sessionsTotal": 10, "sessionsLeft": 4, "sessionsLeftAfter": 4},
           "history30d": {}}
    req.update(over)
    return req


class Fake:
    def __init__(self):
        self.reqs, self.owner, self.group, self.mentions, self.decided, self.drive = {}, [], [], [], [], {}
        self.journal, self.model, self.prompts = [], None, []
        self.setup = [{"jid": UNTAR, "members": [{"number": "6281200000001", "name": "Sinta"}, {"number": "6281200000002", "name": "Dewi"}]}]
        q.STATE_FILE = tempfile.mktemp(suffix=".json")
        q.api_pending = lambda: [copy.deepcopy(r) for r in self.reqs.values() if r["status"] == "pending"]
        q.api_get = self.get
        q.api_decide = self.decide
        q.send_owner = self.owner.append
        q.send_group = self.send_group
        q.gateway_groups = lambda: GROUPS
        q.gateway_setup = lambda: self.setup
        q.drive_write = lambda name, content, file_id, state: self.drive.__setitem__(name, content) or (file_id or f"f{len(self.drive)}")
        q.claude_files = lambda: []
        q.gateway_journal = lambda hours: copy.deepcopy(self.journal)
        q.ask_model = self.ask

    def ask(self, prompt):
        self.prompts.append(prompt)
        if isinstance(self.model, Exception):
            raise self.model
        return copy.deepcopy(self.model or {"requests": [], "decisions": []})

    def send_group(self, jid, text, mentions=None):
        self.group.append((jid, text))
        self.mentions.append(mentions)

    def get(self, id_):
        if id_ not in self.reqs:
            raise q.ApiError("HTTP 404", 404)
        return copy.deepcopy(self.reqs[id_])

    def decide(self, id_, action, body):
        self.decided.append((id_, action))
        self.reqs[id_].update(status="approved" if action == "approve" else "rejected", version=self.reqs[id_]["version"] + 1)
        return {"ok": True}

    def say(self, at, who, text, role=None):
        g = next((g for g in self.journal if g["jid"] == UNTAR), None)
        if not g:
            g = {"jid": UNTAR, "name": "Daily Dose Untar - ADM", "entries": []}
            self.journal.append(g)
        g["entries"].append({"at": at, "kind": "member", "who": who, "text": text, **({"role": role} if role else {})})


def run(now):
    q.run_once(now)
    return q.load()


def drive_of(fake, code):
    return next((text for name, text in fake.drive.items() if f" - {code} - " in name), "")


# "all" is the default and covers every branch
check("default branches: all", q.BRANCHES == ["all"] and q.in_pilot("Limitless Fitness Jakarta Barat") and q.in_pilot("Daily Dose MK"))
check("polled every 2 minutes", q.POLL_EVERY == 120 and q.GROUP_EVERY == 120)
fake = Fake()
fake.reqs["m1"] = api_request("m1", member="Budi Hartono", branch="Daily Dose MK")
s = run(T(15, 10, 5))
check("all: a request from a branch outside the old pilot opens a case", [c["branch"] for c in s["cases"].values()] == ["Daily Dose MK"])
check("all: an ADM group of any branch counts", q.branch_for_group(UNTAR, GROUPS) == "Daily Dose Untar")
check("API case: Drive file written in the round it opened", "Kode: A1" in drive_of(fake, "A1"))

# A request posted only in the group becomes a case and a Drive file at once
fake = Fake()
fake.say(ms(15, 8, 50), "Sinta", "pagi semua")
fake.say(ms(15, 9, 0), "Sinta", "Mohon approve batal Ratih K, Reformer Sabtu 08:00, sakit demam")
fake.model = {"requests": [{"msgIndex": 2, "kind": "cancel", "memberName": "Ratih K", "details": "Reformer Sabtu 08:00, sakit demam"},
                           {"msgIndex": 1, "kind": "cancel", "memberName": "Semua", "details": "x"}], "decisions": []}
s = run(T(15, 9, 5))
a1 = q.find(s, "A1")
check("group request -> case A1 from the group", a1 and a1["source"] == "group" and a1["admin"] == "Sinta" and a1["member"] == "Ratih K"
      and a1["groupMessages"][0]["text"].startswith("Mohon approve batal Ratih K") and len(s["cases"]) == 1)
check("a message without a request word is never a request, whatever the model says", len(s["cases"]) == 1)
text = drive_of(fake, "A1")
check("group case: Drive file at once, same format, 'Tidak ada di sistem' for system data",
      "Kode: A1" in text and "Di sistem: Tidak ada di sistem" in text and "Paket: Tidak ada di sistem" in text
      and "Versi sistem: Tidak ada di sistem" in text and "PERMINTAAN DI GRUP" in text and "Sinta: Mohon approve batal Ratih K" in text
      and "HASIL AUDIT" in text and "RIWAYAT" in text)
check("read-up-to mark at the last message read", s["groupRead"][UNTAR] == ms(15, 9, 0))
check("plain cancel from the group: ready, no question to the admin", a1["status"] == "ready" and fake.group == [])
prompts = len(fake.prompts)
fake.say(ms(15, 9, 6), "Dewi", "oke siap")
s = run(T(15, 9, 8))
check("no request or decision word -> no model call, mark still moves", len(fake.prompts) == prompts and s["groupRead"][UNTAR] == ms(15, 9, 6))

fake.say(ms(15, 9, 10), "Dewi", "Ratih K batal ya kak, tolong dibantu")
fake.say(ms(15, 9, 12), "Dewi", "Mohon refund Maya Lestari 1 sesi, kelas dibatalkan studio")
fake.model = {"requests": [{"msgIndex": 1, "kind": "cancel", "memberName": "Ratih K", "details": "batal"},
                           {"msgIndex": 2, "kind": "refund", "memberName": "Maya Lestari", "details": "refund 1 sesi, kelas dibatalkan studio"}],
              "decisions": []}
s = run(T(15, 9, 14))
check("same member and request -> attached to A1, no new code", len(q.find(s, "A1")["groupMessages"]) == 2 and q.find(s, "A3") is None)
a2 = q.find(s, "A2")
check("refund from the group -> Perlu keputusan Anda", a2["member"] == "Maya Lestari" and a2["status"] == "decision" and q.placement(a2) == "decide")

s = run(T(15, 11, 0))
digest = fake.owner[-1]
check("group cases go to the owner in the wave's digest", digest.startswith("Approval DD Untar, 2 permintaan\nSiap OK:\nA1 Ratih K, batal dari grup")
      and "Perlu keputusan Anda:\nA2 Maya Lestari, refund dari grup" in digest and "tidak ada di sistem" in digest)

# OK / TOLAK on a group case: a message to the group, no system call
msg = q.owner_reply("OK A1", now=T(15, 11, 5))
check("group OK: owner told the group was asked", msg == "A1 disetujui. Permintaan ini tidak ada di sistem; grup admin sudah diminta memprosesnya.")
check("group OK: posted to the branch group, requester tagged, no API call",
      fake.group[-1] == (UNTAR, "A1 disetujui owner: Batal Ratih K, Reformer Sabtu 08:00, sakit demam. Mohon diproses di sistem.")
      and fake.mentions[-1] == ["6281200000001"] and fake.decided == [])
msg = q.owner_reply("TOLAK A2 bukan kebijakan refund kami.", now=T(15, 11, 6))
check("group TOLAK: posted with the reason, no API call", msg == "A2 ditolak. Grup admin sudah diberi tahu."
      and fake.group[-1] == (UNTAR, "A2 ditolak owner: bukan kebijakan refund kami.") and fake.mentions[-1] == ["6281200000002"] and fake.decided == [])
s = q.load()
check("group cases recorded as decided and written to their file", q.find(s, "A1")["status"] == "approved" and q.find(s, "A2")["status"] == "rejected"
      and "Mohon diproses di sistem" in q.find(s, "A1")["execution"]["result"])
run(T(15, 11, 7))
check("the file shows the owner's decision", "KEPUTUSAN OWNER\nOK oleh Reyner" in drive_of(fake, "A1"))

# A later API request for the same member and kind joins the group case
fake = Fake()
fake.say(ms(15, 9, 0), "Sinta", "Mohon approve batal Ratih K Reformer Sabtu")
fake.model = {"requests": [{"msgIndex": 1, "kind": "cancel", "memberName": "Ratih K", "details": "Reformer Sabtu"}], "decisions": []}
run(T(15, 9, 5))
fake.reqs["r9"] = api_request("r9", created=T(15, 10))
fake.reqs["r8"] = api_request("r8", member="Ratih Kusuma", created=T(19, 10), type="reschedule")
s = run(T(15, 10, 5))
a1 = q.find(s, "A1")
check("API request merges into the group case: same code, system id and data", a1["id"] == "r9" and a1["groupId"].startswith("g:")
      and a1["request"]["booking"]["className"] == "Reformer" and "r9" in s["cases"] and a1["groupId"] not in s["cases"])
check("another kind is its own case", q.find(s, "A2")["id"] == "r8")
check("the merged case keeps its Drive file name", sorted(n for n in fake.drive if " - A1 - " in n) == [a1["driveName"]]
      and "Permintaan yang sama masuk di sistem" in drive_of(fake, "A1"))

# A group request for a case that is already open joins it
fake.say(ms(15, 10, 10), "Dewi", "kak tolong batal Ratih Kusuma yang Sabtu ya")
fake.model = {"requests": [{"msgIndex": 1, "kind": "cancel", "memberName": "Ratih Kusuma", "details": "Sabtu"}], "decisions": []}
s = run(T(15, 10, 12))
check("group message for an open API case is attached, no new code", len(q.find(s, "A1")["groupMessages"]) == 2 and q.find(s, "A3") is None)

# An owner decision in the group decides the case: no system call, no questions, one digest line
fake = Fake()
fake.reqs["r5"] = api_request("r5", booking={**api_request("x")["booking"], "seats": 2})  # seats differ: a question to the admin
run(T(15, 10, 5))
check("anomaly asked in the group", q.find(q.load(), "A1")["status"] == "asking_admin" and len(fake.group) == 1)
fake.say(ms(15, 10, 10), "Dewi", "Ratih K hangus ya kak")
prompts = len(fake.prompts)
s = run(T(15, 10, 12))
check("an admin message without a role is not a decision (no model call)", q.find(s, "A1")["status"] == "asking_admin" and len(fake.prompts) == prompts)
fake.say(ms(15, 10, 14), "Reyner", "Ratih K hangus, tidak ada refund", role="owner")
fake.model = {"requests": [], "decisions": [{"msgIndex": 1, "code": "", "memberName": "Ratih K", "decision": "hangus"}]}
s = run(T(15, 10, 16))
a1 = q.find(s, "A1")
check("owner decision in the group -> case decided there", a1["status"] == q.GROUP_DECIDED and a1["groupDecision"]["by"] == "owner"
      and a1["groupDecision"]["decision"] == "hangus")
check("nothing executed, nothing sent per case", fake.decided == [] and fake.owner == [] and len(fake.group) == 1)
check("the file has KEPUTUSAN DI GRUP with who, time and text", "KEPUTUSAN DI GRUP\nhangus oleh owner Reyner, 2026-12-15 10:14: Ratih K hangus, tidak ada refund"
      in drive_of(fake, "A1") and "Diputuskan di grup oleh owner Reyner 10:14: hangus" in drive_of(fake, "A1"))
check("the owner/management message is marked for the model", "[OWNER] Reyner: Ratih K hangus" in fake.prompts[-1])
fake.say(ms(15, 10, 30), "Dewi", "Ratih K minta reschedule saja ya")
fake.model = {"requests": [], "decisions": []}
s = run(T(15, 13, 5))  # past the 2-hour admin wait, in the 13:00 wave
a1 = q.find(s, "A1")
check("no 2-hour escalation, no reminder, still decided", a1["status"] == q.GROUP_DECIDED and len(fake.group) == 1)
check("one digest line 'Diputuskan di grup'", fake.owner == ["Approval DD Untar\nDiputuskan di grup: A1 Ratih Kusuma (hangus, owner 10:14)\nBalas: OK A1 / TOLAK A1 alasan"])
run(T(15, 15, 5))
check("the line is sent once", len(fake.owner) == 1)
check("admin answer to the old question is refused", "tidak sedang menunggu" in q.answer_from_admin("Untar", {"code": "A1", "answer": "2 kursi"}, now=T(15, 15, 6))["reply"])
msg = q.owner_reply("OK A1", now=T(15, 15, 10))
check("the owner's own OK still executes it in the system", msg == "A1 sudah di-approve." and fake.decided == [("r5", "approve")])

# A management decision naming the code
fake = Fake()
fake.reqs["r6"] = api_request("r6", member="Joko Widodo")
run(T(15, 9, 5))
fake.say(ms(15, 9, 20), "Bu Lina", "A1 tolak, sudah lewat batas", role="management")
fake.say(ms(15, 9, 21), "Bu Lina", "A1 apa kabar", role="management")
fake.model = {"requests": [], "decisions": [{"msgIndex": 1, "code": "A1", "memberName": "", "decision": "ditolak"},
                                            {"msgIndex": 2, "code": "A1", "memberName": "", "decision": "disetujui"}]}
s = run(T(15, 9, 22))
check("management decision with the code -> decided, the guard drops the one without a decision word",
      q.find(s, "A1")["status"] == q.GROUP_DECIDED and q.find(s, "A1")["groupDecision"] == {
          "by": "management", "who": "Bu Lina", "at": T(15, 9, 20), "text": "A1 tolak, sudah lewat batas", "decision": "ditolak"})

# A classification failure keeps the read-up-to mark; the next round reads the same messages
fake = Fake()
fake.say(ms(15, 9, 0), "Sinta", "Mohon approve freeze Andi Wijaya 1 bulan, dinas luar kota")
fake.model = TimeoutError("timed out")
s = run(T(15, 9, 5))
check("model failure: no case, mark not moved, recorded for the owner", s["cases"] == {} and UNTAR not in s.get("groupRead", {})
      and "tidak bisa dibaca" in alert.load()["items"][f"approvals:groups:{UNTAR}"]["text"] and ALERTS == [])
fake.model = {"requests": [{"msgIndex": 1, "kind": "freeze", "memberName": "Andi Wijaya", "details": "1 bulan, dinas luar kota"}], "decisions": []}
s = run(T(15, 9, 7))
check("next round: the same message becomes a case, mark moves, alert resolved", q.find(s, "A1")["member"] == "Andi Wijaya"
      and q.find(s, "A1")["status"] == "decision" and s["groupRead"][UNTAR] == ms(15, 9, 0)
      and bool(alert.load()["items"][f"approvals:groups:{UNTAR}"]["resolved"]))
fake.journal = []
q.gateway_journal = lambda hours: (_ for _ in ()).throw(q.ApiError("tidak bisa dihubungi"))
s = run(T(15, 9, 10))
check("journal not readable: recorded, mark kept", s["groupRead"][UNTAR] == ms(15, 9, 0) and "approvals:journal" in alert.load()["items"])

print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)
