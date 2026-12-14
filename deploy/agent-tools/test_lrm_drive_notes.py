"""Standalone tests for lrm_drive_notes (python3 test_lrm_drive_notes.py)."""
import datetime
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
os.environ["LRMAGENT_DRIVE_GROUPS"] = "daily dose gg"
import lrm_drive_notes as n  # noqa: E402
import lrm_sysalert as alert  # noqa: E402
import tempfile  # noqa: E402

alert.STATE_FILE = tempfile.mktemp(suffix=".json")
told = []
alert.send = told.append

FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


WIB = n.WIB
day = datetime.datetime(2026, 12, 12, tzinfo=WIB)
ms = lambda h, m: int(day.replace(hour=h, minute=m).timestamp() * 1000)  # noqa: E731
group = {"jid": "1@g.us", "name": "Daily Dose GG - ADM", "entries": [
    {"at": ms(9, 30), "kind": "member", "who": "Sinta", "text": "pagi"},
    {"at": ms(10, 0), "kind": "report", "who": "Lorium", "text": "Laporan 10:00 bagian 1"},
    {"at": ms(10, 1), "kind": "report", "who": "Lorium", "text": "bagian 2"},
    {"at": ms(10, 12), "kind": "member", "who": "Sinta", "text": "Komplain AC sudah diperbaiki"},
    {"at": ms(10, 20), "kind": "reply", "who": "Lorium", "text": "Oke, kirim foto AC"},
    {"at": ms(12, 0), "kind": "report", "who": "Lorium", "text": "pesan biasa di luar jam laporan"},
]}

cs = n.cases(group)
check("one report per slot, parts joined", len(cs) == 1 and cs[0][0]["text"] == "Laporan 10:00 bagian 1\nbagian 2")
check("only messages after the report", [e["text"] for e in cs[0][2]] == ["Komplain AC sudah diperbaiki", "Oke, kirim foto AC"])
check("file name", n.file_name(cs[0][1], "Daily Dose GG - ADM") == "2026-12-12 1000 - Daily Dose GG - ADM")
check("pilot filter", n.wanted("Daily Dose GG - ADM") and not n.wanted("Daily Dose PIK - ADM"))
check("scrub phone and secrets", n.scrub("hubungi +62 812-3456-7890, password: rahasia123, key abcDEF1234567890ghijklMNOPqr")
      == "hubungi [nomor], password: [disembunyikan], key [disembunyikan]")

writes, prompts = [], []


def write(payload):
    writes.append(payload)
    return {"ok": True, "fileId": "F1"}


def model(body):
    prompts.append(body["messages"][0]["content"])
    return {"choices": [{"message": {"content": "Grup: Daily Dose GG - ADM\nAnalisa Lorium: minta bukti, hubungi 08123456789"}}]}


state = {}
now = ms(10, 25) / 1000
check("written once Lorium has answered", n.run_once([group], write, model, now, state) == ["2026-12-12 1000 - Daily Dose GG - ADM"])
check("no phone number reaches Drive", "[nomor]" in writes[-1]["content"] and "0812" not in writes[-1]["content"])
check("prompt carries the report and replies", "bagian 2" in prompts[-1] and "[10:12] Sinta" in prompts[-1])
check("nothing new, nothing written", n.run_once([group], write, model, now + 300, state) == [] and len(writes) == 1)
group["entries"].append({"at": ms(10, 40), "kind": "member", "who": "Sinta", "text": "Foto terlampir"})
n.run_once([group], write, model, now + 900, state)
check("a later reply extends the same file", writes[-1]["fileId"] == "F1" and "--- Tambahan 10:40 WIB ---" in writes[-1]["content"]
      and writes[-1]["content"].startswith("Grup: Daily Dose GG - ADM"))

quiet = {"jid": "2@g.us", "name": "Daily Dose GG Internal", "entries": [{"at": ms(15, 0), "kind": "report", "who": "Lorium", "text": "Laporan 15:00"}]}
check("no reply yet: waits until 20 minutes", n.run_once([quiet], write, model, ms(15, 10) / 1000, {}) == [])
check("written by report + 30 min even without replies", n.run_once([quiet], write, model, ms(15, 25) / 1000, {}) == ["2026-12-12 1500 - Daily Dose GG Internal"])


def broken(body):
    raise TimeoutError("timed out")


check("a failed analysis is one plain line", n.compose("G", cs[0][0], cs[0][1], [], post=broken) == "Analisa gagal: model tidak menjawab tepat waktu")

# Thinking used the budget: the same model is asked once more with a bigger budget, then the fallback.
tried = []


def empty_then_ok(body):
    tried.append((body["model"], body["max_tokens"]))
    if len(tried) == 1:
        return {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
    return {"choices": [{"message": {"content": "Grup: X"}, "finish_reason": "stop"}]}


check("empty answer -> same model, bigger budget", n.compose("G", cs[0][0], cs[0][1], [], post=empty_then_ok) == "Grup: X"
      and tried == [(n.MODEL, n.MAX_TOKENS), (n.MODEL, n.RETRY_TOKENS)] and n.RETRY_TOKENS > n.MAX_TOKENS >= 8000)
tried.clear()


def empty_twice(body):
    tried.append((body["model"], body["max_tokens"]))
    if body["model"] == n.MODEL:
        return {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
    return {"choices": [{"message": {"content": "Grup: Y"}, "finish_reason": "stop"}]}


check("still empty -> fallback model", n.compose("G", cs[0][0], cs[0][1], [], post=empty_twice) == "Grup: Y"
      and [m for m, _ in tried] == [n.MODEL, n.MODEL, n.FALLBACKS[0]])
tried.clear()


def http_fail(body):
    tried.append(body["model"])
    if body["model"] == n.MODEL:
        raise n.urllib.error.HTTPError("u", 500, "x", {}, None)
    return {"choices": [{"message": {"content": "Grup: Z"}, "finish_reason": "stop"}]}


check("a refused model is not retried", n.compose("G", cs[0][0], cs[0][1], [], post=http_fail) == "Grup: Z"
      and tried == [n.MODEL, n.FALLBACKS[0]])
told.clear()
check("all models empty -> one line, recorded, the owner not told yet", n.compose("G", cs[0][0], cs[0][1], [], post=lambda b: {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})
      .startswith("Analisa gagal: jawaban model kosong") and not told
      and alert.load()["items"]["drive-notes:model:G"]["text"].startswith("Analisa laporan grup G"))
n.compose("G", cs[0][0], cs[0][1], [], post=lambda b: {"choices": [{"message": {"content": "Grup: G"}}]})
check("a later analysis for that group resolves it", bool(alert.load()["items"]["drive-notes:model:G"]["resolved"]))

# A file that failed is analysed again and rewritten on a later round.
st = {}
fail_once = {"n": 0}


def flaky(body):
    fail_once["n"] += 1
    return {"choices": [{"message": {"content": "" if fail_once["n"] <= 2 else "Grup: Daily Dose GG - ADM\nAnalisa Lorium: ok"}}]}


g2 = {"jid": "9@g.us", "name": "Daily Dose GG - ADM", "entries": [{"at": ms(20, 0), "kind": "report", "who": "Lorium", "text": "Laporan 20:00"}]}
writes.clear()
n.run_once([g2], write, flaky, ms(20, 25) / 1000, st)
first = writes[-1]["content"]
n.run_once([g2], write, flaky, ms(20, 30) / 1000, st)
check("failed analysis retried and rewritten", first.startswith("Analisa gagal") and writes[-1]["content"].startswith("Grup:") and len(writes) == 2)

print("FAILED" if FAILS else "ALL PASSED")
sys.exit(1 if FAILS else 0)
