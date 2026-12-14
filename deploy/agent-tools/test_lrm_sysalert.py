"""Standalone tests for lrm_sysalert (python3 test_lrm_sysalert.py)."""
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
_mod("common.log").logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
_mod("config").conf = lambda: {}
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lrm_sysalert as s  # noqa: E402

FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


def T(d, h, m=0):
    return datetime.datetime(2026, 12, d, h, m, tzinfo=s.WIB).timestamp()


s.STATE_FILE = tempfile.mktemp(suffix=".json")
SENT = []
s.send = SENT.append

# Not sent when it happens, nor while it is younger than 2 hours.
s.report("approvals:api:Daily Dose", "API approval Daily Dose tidak bisa diakses", "developer cek endpoint", now=T(14, 10, 7))
s.report("approvals:api:Daily Dose", "API approval Daily Dose tidak bisa diakses", "developer cek endpoint", now=T(14, 11, 0))
check("no immediate send", SENT == [])

# Still happening 2 hours later: one line, once that day.
s.report("approvals:api:Daily Dose", "API approval Daily Dose tidak bisa diakses", "developer cek endpoint", now=T(14, 12, 7))
check("escalated after 2 hours", SENT == ["Masalah sistem: API approval Daily Dose tidak bisa diakses sejak 14 Des 10:07. Perlu: developer cek endpoint."])
s.report("approvals:api:Daily Dose", "API approval Daily Dose tidak bisa diakses", "developer cek endpoint", now=T(14, 16, 0))
check("not escalated twice the same day", len(SENT) == 1)

# Resolved, then failing again the same day: a fresh 2-hour wait and no second line that day.
s.resolved("approvals:api:Daily Dose", now=T(14, 16, 30))
check("resolved clears it", bool(s.load()["items"]["approvals:api:Daily Dose"]["resolved"]))
s.report("approvals:api:Daily Dose", "API approval Daily Dose tidak bisa diakses", now=T(14, 17, 0))
s.report("approvals:api:Daily Dose", "API approval Daily Dose tidak bisa diakses", now=T(14, 19, 30))
check("a new failure the same day is not escalated again", len(SENT) == 1)
s.resolved("approvals:api:Daily Dose", now=T(14, 20, 0))

# A short blip that recovered never reaches the owner.
s.report("drive-notes:model:Daily Dose PIK2 - ADM", "Analisa laporan grup Daily Dose PIK2 - ADM (15:00) gagal: model tidak menjawab",
         retrying=True, now=T(14, 15, 5))
s.resolved("drive-notes:model:Daily Dose PIK2 - ADM", now=T(14, 15, 10))

# Unresolved: a relay held twice, and one whose text carried a group JID.
s.report("relay:prefix:default", "Laporan ke Hansel tidak terkirim karena formatnya tidak sesuai", tally=True, now=T(14, 9, 0))
s.report("relay:prefix:default", "Laporan ke Hansel tidak terkirim karena formatnya tidak sesuai", tally=True, now=T(14, 15, 0))
s.report("followups:send:1203@g.us", "Tagihan poin laporan ke grup 120363402009619635@g.us gagal terkirim", retrying=True, now=T(14, 21, 0))
check("group name: a JID or nothing becomes grup tanpa nama", s.group_name("1203@g.us") == s.group_name("") == "grup tanpa nama"
      and s.group_name("NEW MGT - ADM") == "NEW MGT - ADM")
# Seen once more than 24 hours before the digest: left out.
s.report("approvals:claude", "File tinjauan Claude untuk approval di Drive tidak bisa dibaca", now=T(13, 7, 0))

check("no digest before 08:00", s.run_once(now=T(15, 7, 59)) == "" and len(SENT) == 2)
SENT.clear()
text = s.run_once(now=T(15, 8, 0))
check("digest lists only unresolved items, with names, never JIDs", SENT == [text] and text == "\n".join([
    "Status sistem 15 Des",
    "1. Laporan ke Hansel tidak terkirim karena formatnya tidak sesuai 2x sejak 14 Des 09:00.",
    "2. Tagihan poin laporan ke grup tanpa nama gagal terkirim sejak 14 Des 21:00. Sudah dicoba ulang otomatis."]))
check("digest once a day", s.run_once(now=T(15, 9, 0)) == "" and len(SENT) == 1)

# Everything fine: nothing at all.
s.resolved("relay:prefix:default", now=T(15, 10, 0))
s.resolved("followups:send:1203@g.us", now=T(15, 10, 0))
SENT.clear()
check("empty digest sends nothing", s.run_once(now=T(16, 8, 0)) == "" and SENT == [])

# A digest missed until noon is skipped that day.
s.report("x", "Masalah X", now=T(16, 9, 0))
check("no digest after noon", s.run_once(now=T(17, 13, 0)) == "" and SENT == [])

print("FAILED" if FAILS else "ALL PASSED")
sys.exit(1 if FAILS else 0)
