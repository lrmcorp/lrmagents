"""Standalone tests for the command center API (python3 test_lrm_command.py)."""
import datetime
import os
import sys
import types


def _mod(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


_mod("web", header=lambda *a: None, input=lambda **k: types.SimpleNamespace(**k))
for name in ("channel", "channel.web", "channel.web.core"):
    _mod(name)
_mod("channel.web.core._common", _require_auth=lambda: None)
_mod("common")
_mod("common.log", logger=types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lrm_command_api as c  # noqa: E402

FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


def at(h, m=0):
    return datetime.datetime(2026, 12, 29, h, m, tzinfo=c.WIB).timestamp()


agent = _mod("agent")
NOW = at(8)
CASES = {str(i): dict(code=f"A{i}", branch="Daily Dose PIK 2", status=s, createdAt=cr, updatedAt=up, request={"n": i})
         for i, (s, cr, up) in enumerate([("sent", at(7), at(7)), ("decision", at(6), at(6)), ("asking_admin", at(5), at(5)),
                                          ("approved", at(1), at(7)), ("approved", at(1) - 90000, at(1) - 80000)], 1)}
agent.lrm_approvals = types.SimpleNamespace(enabled=lambda: True, load=lambda: {"cases": CASES}, FINAL=("approved", "rejected", "closed"),
                                            OPEN=("asking_admin", "ready", "sent", "decision", "owner_asked"),
                                            short_branch=lambda b: "DD PIK 2", describe=lambda r: f"Batal {r['n']}")
a = c.approvals(NOW, c.since(NOW)[0])
check("approvals: counts since last night", (a["new"], a["done"], a["open"], a["asking"]) == (4, 1, 3, 1))
check("approvals: oldest waiting first", [w["code"] for w in a["waiting"]] == ["A2", "A1"])
agent.lrm_approvals.enabled = lambda: False
check("approvals: off is None, not zero", c.approvals(NOW, 0) is None)

agent.lrm_sysalert = types.SimpleNamespace(group_name=lambda n: n, WINDOW=86400, load=lambda: {"items": {
    "a": {"text": "API tidak bisa diakses", "first": at(3), "last": at(7)}, "b": {"text": "x", "first": 1, "last": at(7), "resolved": 5},
    "c": {"text": "old", "first": 1, "last": 2}}})
agent.lrm_followups = types.SimpleNamespace(OWNER_AFTER=48 * 3600, load=lambda: {"points": {
    "1": {"status": "OPEN", "group": "DD GG", "since": NOW - 3 * 86400}, "2": {"status": "OPEN", "group": "DD GG", "since": NOW},
    "3": {"status": "SELESAI", "group": "DD MK", "since": 1}}})
f = c.followups(NOW, 0)
check("followups: open, late, per group", (f["open"], f["late"], f["groups"]) == (2, 1, [("DD GG", 2)]))
check("problems: only open and recent", [p["text"] for p in c.problems(NOW, 0)] == ["API tidak bisa diakses"])

_mod("agent.registry", get_agent_registry=lambda: types.SimpleNamespace(list=lambda include_disabled: [types.SimpleNamespace(id="default", name="Lorium")]))
ROWS = [dict(status="done", started_at=at(6), agent_id=""), dict(status="error", started_at=at(5), agent_id="x"),
        dict(status="running", started_at=at(7), agent_id=""), dict(status="done", started_at=at(1) - 2 * 86400, agent_id="")]
_mod("agent.memory", get_conversation_store=lambda: types.SimpleNamespace(list_runs=lambda **k: ROWS if not k["offset"] else []))
r = c.runs(NOW, c.since(NOW)[0])
check("runs: done and failed, running not counted", (r["done"], r["failed"]) == (1, 1))
check("runs: seven days ending today", len(r["days"]) == 7 and r["days"][-1] == ["2026-12-29", 1, 1] and r["days"][-3][1] == 1)
check("runs: agent names", r["agents"] == [["Lorium", 1, 0], ["x", 0, 1]])

check("since: the night counts before noon", c.since(at(8)) == (at(0) - 4 * 3600, True) and c.since(at(13)) == (at(0), False))


def boom(now, start):
    raise RuntimeError("down")


g = c.gather(NOW, {"runs": lambda n, s: 1, "calendar": boom})
check("gather: a broken source is None, the rest stays", g["runs"] == 1 and g["calendar"] is None)

FULL = {"now": NOW, "night": True, "problems": [], "whatsapp": {"numbers": [["Lorium", "connected"], ["Aneka Jaya", "unlinked"]], "connected": 1, "total": 2},
        "runs": r, "approvals": a, "followups": f, "calendar": [{"title": "Rapat", "time": "10:00", "ended": False}, {"title": "Lewat", "time": "07:00", "ended": True}]}
b = c.briefing(FULL, "id")
said = " ".join(x["say"] for x in b["beats"])
check("brief id: greeting", b["hello"] == "Selamat pagi. Saya sudah bangun. Mau dengar briefing?")
check("brief id: figures as gathered", all(x in said for x in ("menyelesaikan 1 tugas. 1 gagal.", "4 permintaan baru", "2 menunggu keputusan", "Aneka Jaya", "2 poin laporan", "1 jadwal lagi", "Rapat jam 10:00")))
check("brief: no 'normal' while a number is off", "normal" not in said)
check("brief: every key is in its sentence", all(x["key"].lower() in x["say"].lower() for x in b["beats"] + b["details"]))
check("brief: details end with how to decide", len(b["details"]) == 3 and "WhatsApp" in b["details"][-1]["say"])
e = c.briefing(FULL, "en")
check("brief en", "1 task." in " ".join(x["say"] for x in e["beats"]) and all(x["key"].lower() in x["say"].lower() for x in e["beats"] + e["details"]))
long_ = c.briefing({**FULL, "problems": [{"text": "Laporan Operasional 15:40 WIB – DD UNTAR → Grup DD Untar - ADM (Lorium) tidak terkirim: melewati batas waktu", "since": 1}]}, "id")
check("brief: a problem is said without its recipients", long_["beats"][0]["say"] == "Ada 1 masalah sistem. Laporan Operasional 15:40 WIB – DD UNTAR tidak terkirim: melewati batas waktu.")
none = c.briefing({"now": at(20), "night": False, **{k: None for k in c.SOURCES}}, "id")
check("brief: unread sources are not mentioned", none["beats"] == [] and none["details"] == [] and none["hello"].startswith("Selamat malam"))
print(f"\n{len(FAILS)} failed" if FAILS else "\nALL PASSED")
sys.exit(bool(FAILS))
