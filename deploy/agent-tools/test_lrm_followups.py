"""Standalone tests for lrm_followups and its part in the Drive notes (python3 test_lrm_followups.py)."""
import datetime
import json
import os
import sys
import types


def _mod(name):
    m = types.ModuleType(name)
    sys.modules[name] = m
    return m


_mod("common")
_mod("common.log").logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
_mod("config").conf = lambda: {"deepseek_api_key": "sk-test"}
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["LRMAGENT_DRIVE_GROUPS"] = "all"
os.environ.pop("FOLLOWUP_TEST_MODE", None)
import lrm_drive_notes as n  # noqa: E402
import lrm_followups as f  # noqa: E402
import lrm_sysalert as alert  # noqa: E402
import tempfile  # noqa: E402

alert.STATE_FILE = tempfile.mktemp(suffix=".json")
ALERTS = []
alert.send = ALERTS.append

FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


WIB = f.WIB


def ms(d, h, m=0):
    return int(datetime.datetime(2026, 12, d, h, m, tzinfo=WIB).timestamp() * 1000)


def sec(d, h, m=0):
    return ms(d, h, m) / 1000


class Model:
    """Answers the extraction and check prompts from tables; counts calls; can be made to fail."""

    def __init__(self):
        self.points, self.answers, self.calls, self.broken = [], {}, [], False

    def __call__(self, body):
        prompt = body["messages"][0]["content"]
        kind = "extract" if prompt.startswith("Dari laporan operasional") else "check" if prompt.startswith("Poin laporan di grup") else "drive"
        self.calls.append((kind, prompt))
        if self.broken:
            raise TimeoutError("timed out")
        if kind == "extract":
            return {"choices": [{"message": {"content": json.dumps({"points": self.points.pop(0) if self.points else []})}}]}
        if kind == "check":
            ids = [line.split(" | ")[0] for line in prompt.split("POIN:\n")[1].split("\n\nPESAN ADMIN:")[0].splitlines()]
            return {"choices": [{"message": {"content": json.dumps({"answers": [self.answers.get(i, {"id": i, "answered": False, "msg": 0, "note": ""}) for i in ids]})}}]}
        return {"choices": [{"message": {"content": "Grup: X\nBalasan admin: -\nAnalisa Lorium: Belum ada\nTindakan/keputusan yang dikirim Lorium ke grup:\nBelum ada\nHal yang belum terjawab admin: Josephine"}}]}


class Gateway:
    def __init__(self):
        self.sent, self.fail = [], False

    def __call__(self, path, body):
        if self.fail:
            raise OSError("down")
        self.sent.append((path, body))
        return {"ok": True}

    def to_groups(self):
        return [b for p, b in self.sent if p.endswith("/send")]

    def to_owner(self):
        return [b["text"] for p, b in self.sent if p.endswith("/notify-owner")]


PIK = "120363001@g.us"
pik = {"jid": PIK, "name": "Daily Dose PIK2 - ADM", "entries": [
    {"at": ms(12, 20, 0), "kind": "report", "who": "Lorium", "text": "Laporan 20:00\n1. Josephine belum dihubungi soal perpanjangan paket.\n2. Andi minta refund kelas batal."},
]}
model, gw, store = Model(), Gateway(), {}
model.points = [[
    {"name": "Josephine", "problem": "belum dihubungi soal perpanjangan paket", "need": "kapan Josephine dihubungi dan hasilnya", "same_as": ""},
    {"name": "Andi", "problem": "minta refund kelas batal", "need": "status refund Andi", "same_as": ""},
    {"name": "Budi Santoso", "problem": "komplain AC", "need": "kabar AC", "same_as": ""},
]]
run = lambda now, journal=None: f.run_once(journal or [pik], gw, model, now, store)  # noqa: E731

run(sec(12, 20, 30))
check("report not read before it is complete", not store.get("points") and not model.calls)
run(sec(12, 20, 55))
pts = store["points"]
check("points listed from the report", sorted(p["name"] for p in pts.values()) == ["Andi", "Josephine"])
check("a name not in the report is dropped (no invented points)", all(p["name"] != "Budi Santoso" for p in pts.values()))
check("point fields", pts["F1"]["status"] == "OPEN" and pts["F1"]["since"] == sec(12, 20) and pts["F1"]["group"] == "Daily Dose PIK2 - ADM"
      and pts["F1"]["chased"] == [] and pts["F1"]["answeredAt"] is None)
run(sec(12, 21, 0))
check("each report is read by the model once", [c[0] for c in model.calls].count("extract") == 1)

# The 10:00 report repeats Josephine: the same point, not a new one; Andi is answered at 10:40.
pik["entries"] += [
    {"at": ms(13, 9, 0), "kind": "member", "who": "Sinta", "text": "pagi semua"},
    {"at": ms(13, 10, 0), "kind": "report", "who": "Lorium", "text": "Laporan 10:00\nJosephine belum dihubungi."},
    {"at": ms(13, 10, 40), "kind": "member", "who": "Sinta", "text": "Refund Andi sudah ditransfer kemarin sore"},
]
model.points = [[{"name": "Josephine", "problem": "belum dihubungi", "need": "kabar Josephine", "same_as": "F1"}]]
model.answers = {"F2": {"id": "F2", "answered": True, "msg": 2, "note": "Sinta: refund sudah ditransfer"}}
model.calls.clear()
run(sec(13, 10, 5))
first = ("Mohon update poin laporan yang belum dijawab:\n"
         "1. Josephine - belum dihubungi soal perpanjangan paket (sejak Sab 12 Des 20:00). Perlu: kapan Josephine dihubungi dan hasilnya.\n"
         "2. Andi - minta refund kelas batal (sejak Sab 12 Des 20:00). Perlu: status refund Andi.")
check("last night's points are chased the next morning", [b["text"] for b in gw.to_groups()] == [first] and store["chaseDay"] == "2026-12-13")
check("a member greeting before the check is judged once", [c[0] for c in model.calls] == ["check"] and store["points"]["F2"]["status"] == "OPEN")
run(sec(13, 11, 0))
check("repeated point joins the open one", len(store["points"]) == 2 and len(store["points"]["F1"]["reports"]) == 2)
check("answered point -> SELESAI with note and time", store["points"]["F2"]["status"] == "SELESAI"
      and store["points"]["F2"]["answeredAt"] == sec(13, 10, 40) and "refund" in store["points"]["F2"]["note"])
model.calls.clear()
run(sec(13, 11, 5))
check("no new admin message, no model call", model.calls == [])

# 14 Dec 10:00: Josephine chased again, Andi (SELESAI) not.
run(sec(14, 10, 1))
expected = ("Mohon update poin laporan yang belum dijawab:\n"
            "1. Josephine - belum dihubungi soal perpanjangan paket (sejak Sab 12 Des 20:00). Perlu: kapan Josephine dihubungi dan hasilnya.")
check("chase sent once to the group, exact format", [(b["chat"], b["text"], b["agentId"]) for b in gw.to_groups()][1:] == [(PIK, expected, "default")])
check("chase time recorded", store["points"]["F1"]["chased"] == [sec(13, 10, 5), sec(14, 10, 1)] and store["points"]["F2"]["chased"] == [sec(13, 10, 5)])
check("nothing to the owner before 48 hours", gw.to_owner() == [])
restarted = json.loads(json.dumps(store))
f.run_once([pik], gw, model, sec(14, 10, 6), restarted)
f.run_once([pik], gw, model, sec(14, 12, 0), restarted)
check("restart: not sent twice the same day", len(gw.to_groups()) == 2)

# 15 Dec 10:00: chased again, and the owner gets the >48h list once.
store = restarted
run(sec(15, 10, 1))
check("chased again the next day", len(gw.to_groups()) == 3 and len(store["points"]["F1"]["chased"]) == 3)
owner = gw.to_owner()
check("owner list once, after the chase", len(owner) == 1 and gw.sent[-1][0].endswith("/notify-owner") and owner[0] ==
      "Belum dijawab admin lebih dari 2 hari: 1 poin di 1 grup\n\nDaily Dose PIK2 - ADM (1)\n"
      "1. Josephine: belum dihubungi soal perpanjangan paket\n\n"
      "Balas TUTUP 1 3 untuk menutup nomor tertentu, atau TUTUP semua.")
run(sec(15, 10, 30))
check("owner list not repeated that day", len(gw.to_owner()) == 1 and len(gw.to_groups()) == 3)

# Answered after the chase -> SELESAI, never chased again, nothing to the owner.
pik["entries"].append({"at": ms(15, 12, 0), "kind": "member", "who": "Rina", "text": "Josephine sudah ditelepon, perpanjang Jumat"})
model.answers = {"F1": {"id": "F1", "answered": True, "msg": 3, "note": "Rina: sudah ditelepon, perpanjang Jumat"}}
run(sec(15, 12, 5))
check("answer after the chase -> SELESAI", store["points"]["F1"]["status"] == "SELESAI")
run(sec(16, 10, 1))
check("SELESAI never chased, owner told nothing", len(gw.to_groups()) == 3 and len(gw.to_owner()) == 1)

# A message from before a point's report does not close it, even when the model says so.
early = {"jid": "e@g.us", "name": "NEW MGT - ADM", "entries": [
    {"at": ms(12, 20, 0), "kind": "report", "who": "Lorium", "text": "Laporan 20:00\nLina belum bayar."},
    {"at": ms(12, 21, 0), "kind": "member", "who": "Dewi", "text": "Tari sudah bayar"},
    {"at": ms(13, 10, 0), "kind": "report", "who": "Lorium", "text": "Laporan 10:00\nTari belum bayar."},
    {"at": ms(13, 10, 20), "kind": "member", "who": "Dewi", "text": "noted"},
]}
m2, g2, s2 = Model(), Gateway(), {}
m2.points = [[{"name": "Lina", "problem": "belum bayar", "need": "status pembayaran Lina", "same_as": ""}],
             [{"name": "Tari", "problem": "belum bayar", "need": "status pembayaran Tari", "same_as": ""}]]
f.run_once([early], g2, m2, sec(13, 11, 0), s2)
m2.answers = {"F2": {"id": "F2", "answered": True, "msg": 1, "note": "Dewi: Tari sudah bayar"}}
early["entries"].append({"at": ms(13, 11, 30), "kind": "member", "who": "Dewi", "text": "cek dulu"})
f.run_once([early], g2, m2, sec(13, 11, 35), s2)
check("message older than the report is not an answer", s2["points"]["F2"]["status"] == "OPEN" and s2["points"]["F1"]["status"] == "OPEN")

# Test mode: the chase goes to the owner, marked, and the point is not counted as chased.
f.TEST_MODE = True
m3, g3, s3 = Model(), Gateway(), {}
untar = {"jid": "u@g.us", "name": "Daily Dose Untar - ADM", "entries": [
    {"at": ms(13, 15, 0), "kind": "report", "who": "Lorium", "text": "Laporan 15:00\nKevin belum isi form cuti."}]}
m3.points = [[{"name": "Kevin", "problem": "belum isi form cuti", "need": "kapan Kevin isi form", "same_as": ""}]]
f.run_once([untar], g3, m3, sec(13, 16, 0), s3)
f.run_once([untar], g3, m3, sec(14, 15, 30), s3)
check("test mode: nothing outside the 10:00 chase", g3.sent == [])
f.run_once([untar], g3, m3, sec(15, 10, 1), s3)
f.run_once([untar], g3, m3, sec(15, 10, 6), s3)
check("test mode: owner copy marked with the group, once", g3.to_groups() == [] and g3.to_owner() == [
    "[TES - seharusnya ke grup Daily Dose Untar - ADM]\nMohon update poin laporan yang belum dijawab:\n"
    "1. Kevin - belum isi form cuti (sejak Min 13 Des 15:00). Perlu: kapan Kevin isi form."])
check("test mode: point not marked as chased", s3["points"]["F1"]["chased"] == [])
f.TEST_MODE = False

# Model failure while checking answers: no chase that round, the owner told once.
m4, g4, s4 = Model(), Gateway(), {}
new = {"jid": "n@g.us", "name": "NEW MGT - ADM", "entries": [
    {"at": ms(12, 20, 0), "kind": "report", "who": "Lorium", "text": "Laporan 20:00\nMaya belum konfirmasi jadwal."}]}
m4.points = [[{"name": "Maya", "problem": "belum konfirmasi jadwal", "need": "jadwal Maya", "same_as": ""}]]
f.run_once([new], g4, m4, sec(12, 21, 0), s4)
new["entries"].append({"at": ms(14, 9, 0), "kind": "member", "who": "Tono", "text": "Maya sudah konfirmasi Selasa"})
m4.broken = True
f.run_once([new], g4, m4, sec(14, 10, 1), s4)
f.run_once([new], g4, m4, sec(14, 10, 6), s4)
check("model failure -> no chase", g4.to_groups() == [] and s4["points"]["F1"]["chased"] == [] and s4.get("chaseDay") != "2026-12-14")
check("model failure -> nothing to the owner right away, no group", g4.to_owner() == [] and ALERTS == [])
item = alert.load()["items"]["followups:model:n@g.us"]
check("model failure -> recorded by name, plain line", item["count"] == 2 and "NEW MGT - ADM" in item["text"]
      and "@" not in item["text"] and "\n" not in item["text"])
f.run_once([new], g4, m4, sec(14, 12, 2), s4)
check("still failing 2 hours later -> one line to the owner", len(ALERTS) == 1 and "NEW MGT - ADM" in ALERTS[0])
m4.broken = False
m4.answers = {"F1": {"id": "F1", "answered": True, "msg": 1, "note": "Tono: Maya konfirmasi Selasa"}}
f.run_once([new], g4, m4, sec(14, 12, 7), s4)
check("next round verifies first, then sends nothing for the answered point", g4.to_groups() == [] and s4["points"]["F1"]["status"] == "SELESAI"
      and s4["chaseDay"] == "2026-12-14")
check("model answers again -> resolved", bool(alert.load()["items"]["followups:model:n@g.us"]["resolved"]))

# The gateway refusing a group: the owner hears of it, the point is not marked, retried next round.
m5, g5, s5 = Model(), Gateway(), {}
grp = {"jid": "g@g.us", "name": "Limitless - ADM", "entries": [
    {"at": ms(12, 20, 0), "kind": "report", "who": "Lorium", "text": "Laporan 20:00\nRaka belum bayar cicilan."}]}
m5.points = [[{"name": "Raka", "problem": "belum bayar cicilan", "need": "status cicilan Raka", "same_as": ""}]]
f.run_once([grp], g5, m5, sec(12, 21, 0), s5)
g5.fail = True
f.run_once([grp], g5, m5, sec(14, 10, 1), s5)
g5.fail = False
f.run_once([grp], g5, m5, sec(14, 10, 6), s5)
check("send failure -> retried next round, chased once", len(g5.to_groups()) == 1 and s5["points"]["F1"]["chased"] == [sec(14, 10, 6)])
check("send failure -> recorded, then resolved", bool(alert.load()["items"]["followups:send:g@g.us"]["resolved"]) and len(ALERTS) == 1)

# Drive notes: Analisa Lorium and Tindakan never "Belum ada"; the chase and the answer show up.
fu = {"points": {}, "extracted": {}}
key = f"{PIK}|{datetime.datetime(2026, 12, 12, 20, 0, tzinfo=WIB).isoformat()}"
fu["points"]["F1"] = {"id": "F1", "jid": PIK, "group": "Daily Dose PIK2 - ADM", "reports": [key], "since": sec(12, 20), "name": "Josephine",
                      "problem": "belum dihubungi", "need": "kabar", "status": "OPEN", "chased": [], "answeredAt": None, "note": ""}
fu["extracted"][key] = sec(12, 20, 55)
writes = []


def write(payload):
    writes.append(payload)
    return {"ok": True, "fileId": "D1"}


drive = {}
dm = Model()
journal = [{"jid": PIK, "name": "Daily Dose PIK2 - ADM", "entries": [pik["entries"][0]]}]
n.run_once(journal, write, dm, sec(12, 20, 30), drive, fu)
text = writes[-1]["content"]
check("drive: no 'Belum ada' in Analisa/Tindakan", "Belum ada" not in text)
check("drive: not yet chased says when it will be", "Analisa Lorium: Belum ditagih; ditagih otomatis lusa" not in text
      and "Analisa Lorium: Belum ditagih; ditagih otomatis besok 10:00 jika belum dijawab: Josephine" in text
      and "Tindakan/keputusan yang dikirim Lorium ke grup: Belum ditagih" in text)
check("drive: the prompt carries the chase status", "STATUS TAGIHAN" in dm.calls[-1][1] and "Josephine" in dm.calls[-1][1].split("STATUS TAGIHAN")[1])
fu["points"]["F1"]["chased"] = [sec(14, 10, 1)]
n.run_once(journal, write, dm, sec(14, 10, 5), drive, fu)
check("drive: the chase is appended to the report's file", writes[-1]["fileId"] == "D1" and
      "--- Status tagihan 14/12 10:05 WIB ---\n- Josephine - belum dihubungi: ditagih ke grup Sen 14 Des 10:01, belum dijawab" in writes[-1]["content"])
count = len(writes)
n.run_once(journal, write, dm, sec(14, 10, 10), drive, fu)
check("drive: unchanged status is not appended again", len(writes) == count)
fu["points"]["F1"].update(status="SELESAI", answeredAt=sec(15, 12, 0), note="Rina: sudah ditelepon")
n.run_once([], write, dm, sec(15, 12, 5), drive, fu)
check("drive: SELESAI added to the file, also outside the journal window", len(writes) == count + 1 and
      "Josephine - belum dihubungi: SELESAI, dijawab admin Sel 15 Des 12:00 (Rina: sudah ditelepon)" in writes[-1]["content"])
status, _ = f.report_status(key, datetime.datetime(2026, 12, 12, 20, tzinfo=WIB), sec(14, 11), {"points": {"F1": {**fu["points"]["F1"], "status": "OPEN"}}})
check("status text after a chase", status == "Ditagih ke grup Sen 14 Des 10:01, belum dijawab: Josephine")
check("fill: empty and 'Belum ada' become the chase", n.fill_lorium_fields("Analisa Lorium:\nBelum ada.\nTindakan/keputusan yang dikirim Lorium ke grup: -", "X")
      == "Analisa Lorium: X\nTindakan/keputusan yang dikirim Lorium ke grup: X")
check("fill: Lorium's own analysis kept", n.fill_lorium_fields("Analisa Lorium: minta bukti transfer", "X") == "Analisa Lorium: minta bukti transfer")
check("next chase wording", f.next_chase(sec(13, 10), sec(13, 11)) == "besok 10:00" and f.next_chase(sec(12, 20), sec(12, 21)) == "besok 10:00"
      and f.next_chase(sec(13, 10), sec(12, 9)) == "Sen 14 Des 10:00")

# Lorium's chase post is journaled as a report at 10:00; it is not part of that day's report.
mixed = {"jid": PIK, "name": "x", "entries": [
    {"at": ms(14, 10, 0), "kind": "report", "who": "Lorium", "text": "Laporan 10:00"},
    {"at": ms(14, 10, 1), "kind": "report", "who": "Lorium", "text": expected}]}
cs = n.cases(mixed)
check("chase post is not merged into the report", len(cs) == 1 and cs[0][0]["text"] == "Laporan 10:00" and cs[0][2][0]["kind"] == "reply")
check("no phone number in a point", f._clean("hubungi 0812-3456-7890 segera") == "hubungi [nomor] segera")

# The owner closes points from the >48h list with TUTUP.
import pathlib  # noqa: E402
_tmp = pathlib.Path(tempfile.mkdtemp())
f._path = lambda: _tmp / "lrm_followups.json"
pts = {"F1": {"id": "F1", "group": "G", "since": 1, "status": "OPEN", "name": "Josephine", "problem": "x", "jid": "j"},
       "F2": {"id": "F2", "group": "G", "since": 2, "status": "OPEN", "name": "", "problem": "y", "jid": "j"}}
check("owner list tells how to close", "TUTUP 1 3" in f.owner_text(list(pts.values())))
f.save({"points": pts, "ownerList": ["F1", "F2"]})
check("TUTUP with numbers", f.owner_close("TUTUP 2 9") == "Ditutup, tidak ditagih lagi: 2. Nomor 9 tidak ada di daftar.")
check("TUTUP without a number asks", f.owner_close("tutup").startswith("Tulis nomor"))
st = f.load()
f._apply_closed(st, 5)
check("closed point is SELESAI, the other stays open", st["points"]["F2"]["status"] == "SELESAI" and st["points"]["F1"]["status"] == "OPEN")
f.owner_close("Tutup semua")
st = f.load()
f._apply_closed(st, 5)
check("TUTUP semua closes all", all(p["status"] == "SELESAI" for p in st["points"].values()))
check("other text is not TUTUP", f.owner_close("ok A1") is None)

_fresh = pathlib.Path(tempfile.mkdtemp())
f._path = lambda: _fresh / "lrm_followups.json"  # no TUTUP file from the test above

# "Semua sudah teratasi" with no detail: not SELESAI, the group is asked for detail per point once.
vg = {"jid": "v@g.us", "name": "Daily Dose Untar - ADM", "entries": [
    {"at": ms(14, 20, 0), "kind": "report", "who": "Lorium", "text": "Laporan 20:00\nMaya belum bayar.\nRatih K minta reschedule atau refund."},
    {"at": ms(14, 21, 30), "kind": "member", "who": "Dewi", "text": "Semua sudah teratasi ya"},
]}
m3, g3, s3 = Model(), Gateway(), {}
m3.points = [[{"name": "Maya", "problem": "belum bayar", "need": "status pembayaran Maya", "same_as": ""},
              {"name": "Ratih K", "problem": "minta reschedule atau refund", "need": "reschedule atau refund", "same_as": ""}]]
m3.answers = {"F1": {"id": "F1", "answered": True, "msg": 1, "note": "Dewi: semua teratasi"}}
f.run_once([vg], g3, m3, sec(14, 21, 35), s3)
check("blanket answer is not SELESAI", s3["points"]["F1"]["status"] == "OPEN" and s3["points"]["F2"]["status"] == "OPEN")
asks = [b["text"] for b in g3.to_groups()]
check("blanket answer -> one request for detail per point", len(asks) == 1 and asks[0].startswith("Terima kasih. Mohon rincian per poin")
      and "1. Maya - belum bayar. Perlu: status pembayaran Maya." in asks[0] and "2. Ratih K" in asks[0])
f.run_once([vg], g3, m3, sec(14, 21, 50), s3)
check("detail asked once per blanket message", len(g3.to_groups()) == 1)

# A decision in the group (hangus) closes the point and the same person is not asked again.
vg["entries"].append({"at": ms(14, 22, 0), "kind": "member", "who": "Dewi", "text": "Ratih K Untar hangus ya, sudah diinfokan"})
m3.answers = {"F2": {"id": "F2", "answered": True, "msg": 2, "note": "Dewi: Ratih K hangus", "decision": "hangus"}}
f.run_once([vg], g3, m3, sec(14, 22, 5), s3)
check("decision -> SELESAI with the decision", s3["points"]["F2"]["status"] == "SELESAI" and s3["points"]["F2"]["decision"] == "hangus")
vg["entries"].append({"at": ms(15, 10, 0), "kind": "report", "who": "Lorium", "text": "Laporan 10:00\nRatih K minta reschedule atau refund."})
m3.points = [[{"name": "Ratih K", "problem": "minta reschedule atau refund", "need": "reschedule atau refund", "same_as": ""}]]
m3.answers = {}
f.run_once([vg], g3, m3, sec(15, 10, 55), s3)
check("decided person is not asked again", not any(p["name"] == "Ratih K" and p["status"] == "OPEN" for p in s3["points"].values()))
check("the decision is shown to the reader of the next report", "Ratih K | minta reschedule atau refund | keputusan: hangus"
      in [c[1] for c in m3.calls if c[0] == "extract"][-1])

# An owner/management decision in the group is final: it closes every open point about that person.
def final_case(role):
    jid = f"{role}@g.us"
    g = {"jid": jid, "name": "Daily Dose Untar - ADM", "entries": [
        {"at": ms(16, 10, 0), "kind": "report", "who": "Lorium", "text": "Laporan 10:00\nRatih K minta reschedule.\nRatih K minta refund.\nMaya belum bayar."},
        {"at": ms(16, 10, 50), "kind": "member", "who": "Boss", "text": "Ratih K hangus, tidak ada reschedule atau refund", **({"role": role} if role else {})},
        {"at": ms(16, 10, 52), "kind": "member", "who": "Dewi", "text": "Siap pak"},
    ]}
    m, gw_, st = Model(), Gateway(), {}
    m.points = [[{"name": "Ratih K", "problem": "minta reschedule", "need": "jadwal baru", "same_as": ""},
                 {"name": "Ratih K", "problem": "minta refund", "need": "status refund", "same_as": ""},
                 {"name": "Maya", "problem": "belum bayar", "need": "status pembayaran", "same_as": ""}]]
    m.answers = {"F1": {"id": "F1", "answered": True, "msg": 1, "note": "Ratih K hangus", "decision": "hangus"}}
    f.run_once([g], gw_, m, sec(16, 10, 55), st)
    return g, m, gw_, st


for role in ("owner", "management"):
    g, m, gw_, st = final_case(role)
    pts = st["points"]
    check(f"{role} decision -> both Ratih K points SELESAI, decidedBy {role}",
          all(pts[i]["status"] == "SELESAI" and pts[i]["decision"] == "hangus" and pts[i]["decidedBy"] == role for i in ("F1", "F2"))
          and pts["F3"]["status"] == "OPEN")
    check(f"{role} message is marked for the model", f"[{role.upper()}] Boss: Ratih K hangus" in [c[1] for c in m.calls if c[0] == "check"][-1])
    g["entries"] += [{"at": ms(16, 12, 0), "kind": "member", "who": "Dewi", "text": "Ratih K minta reschedule lagi ke Sabtu"},
                     {"at": ms(31, 15, 0), "kind": "report", "who": "Lorium", "text": "Laporan 15:00\nRatih K minta reschedule ke Sabtu."}]
    m.points = [[{"name": "Ratih K", "problem": "minta reschedule ke Sabtu", "need": "jadwal baru", "same_as": ""}]]
    m.answers = {}
    f.run_once([g], gw_, m, sec(31, 15, 55), st)  # 15 days on: past the 14 days a plain decision is kept
    check(f"{role} decision is final: later admin talk does not reopen, the person is never asked again",
          all(p["status"] == "SELESAI" for p in st["points"].values() if p["name"] == "Ratih K")
          and not any(p["name"] == "Ratih K" and p["status"] == "OPEN" for p in st["points"].values())
          and "Ratih K | minta reschedule | keputusan: hangus" in [c[1] for c in m.calls if c[0] == "extract"][-1])

g, m, gw_, st = final_case(None)
pts = st["points"]
check("admin decision without a role: closes only its own point, not final",
      pts["F1"]["status"] == "SELESAI" and not pts["F1"].get("decidedBy") and pts["F2"]["status"] == "OPEN")

# Notes about Lorium's own automatic replies are never chased in a branch group.
check("auto-reply note is not an admin task", not f.admin_task({"problem": "Balasan otomatis menyebut identitas cabang keliru",
                                                                 "need": "Perbaiki identitas cabang pada balasan otomatis"}))
check("member point is an admin task", f.admin_task({"problem": "belum bayar", "need": "status pembayaran Maya"}))
old = {"points": {"F9": {"id": "F9", "jid": "x@g.us", "group": "G", "since": sec(12, 20), "name": "", "status": "OPEN",
                         "problem": "Balasan otomatis menyebut identitas cabang keliru", "need": "Perbaiki balasan otomatis",
                         "chased": [], "reports": []}}}
g9 = Gateway()
f.run_once([], g9, Model(), sec(16, 10, 1), old)
check("an open auto-reply note is closed and not chased", old["points"]["F9"]["status"] == "SELESAI" and not g9.to_groups())

# Many points: the owner sees at most 3 per group by number, the rest counted; group ids never shown.
many = [{"id": f"M{i}", "group": "Daily Dose GG - ADM" if i < 5 else "120363415050821942@g.us", "since": i, "name": f"Orang{i}",
         "problem": "izin cuti belum dijawab admin cabang sampai sekarang sudah lama sekali", "jid": "j"} for i in range(7)]
txt = f.owner_text(many)
check("owner list: grouped, 3 per group, rest counted", "Daily Dose GG - ADM (5)" in txt and "+2 poin lain" in txt
      and "2. Orang6" in txt and "5. Orang2" in txt and "6." not in txt and "@g.us" not in txt and "grup tanpa nama (2)" in txt)
check("owner list: shown ids match the numbers", [p["id"] for p in f.owner_shown(many)] == ["M5", "M6", "M0", "M1", "M2"])

# A point closes only when the answer names it and settles it (16-17 Dec: Octa, Andre/Ten/Shelly).
check("'belum ada jawaban' does not settle", f.not_resolved("Octa belum ada jawaban kak") and f.not_resolved("nanti dicek dulu")
      and f.not_resolved("itu bukan tugas admin") and not f.not_resolved("Octa sudah bayar tadi siang"))
three = {"name": "Andre, Ten, Shelly", "problem": "member sudah diinfokan"}
check("answer about other people does not name the point",
      not f.names_point(three, "Ridho dan Christoforus sudah diinfokan") and not f.names_point(three, "Andre sudah diinfokan")
      and f.names_point(three, "Andre, Ten dan Shelly sudah diinfokan semua"))
check("A-code names the point", f.names_point({"name": "Shelly", "problem": "A34 bonus referal"}, "a34 sudah diproses"))
octa = {"points": {"F1": {"id": "F1", "jid": "o@g.us", "group": "Daily Dose PIK2 - ADM", "since": sec(16, 10), "name": "Octa",
                          "status": "OPEN", "problem": "belum konfirmasi pembayaran", "need": "status bayar Octa",
                          "chased": [], "reports": []}}}
og = {"jid": "o@g.us", "name": "Daily Dose PIK2 - ADM",
      "entries": [{"at": ms(16, 12), "kind": "member", "who": "Rina", "text": "Octa belum ada jawaban kak"}]}
om = Model()
om.answers = {"F1": {"id": "F1", "answered": True, "msg": 1, "note": "Rina: Octa belum ada jawaban"}}
f.check(octa, og, sec(16, 13), om)
check("Octa: 'belum ada jawaban' keeps the point open", octa["points"]["F1"]["status"] == "OPEN")
og["entries"].append({"at": ms(16, 14), "kind": "member", "who": "Rina", "text": "Ridho dan Christoforus sudah bayar"})
om.answers = {"F1": {"id": "F1", "answered": True, "msg": 2, "note": "Rina: sudah bayar"}}
f.check(octa, og, sec(16, 15), om)
check("answer about someone else keeps the point open", octa["points"]["F1"]["status"] == "OPEN")
og["entries"].append({"at": ms(16, 16), "kind": "member", "who": "Rina", "text": "Octa sudah transfer tadi sore"})
om.answers = {"F1": {"id": "F1", "answered": True, "msg": 3, "note": "Rina: Octa sudah transfer"}}
f.check(octa, og, sec(16, 17), om)
check("a real answer naming Octa closes it", octa["points"]["F1"]["status"] == "SELESAI")

print("FAILED" if FAILS else "ALL PASSED")
sys.exit(1 if FAILS else 0)
