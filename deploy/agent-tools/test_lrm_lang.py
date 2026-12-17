"""Tests for lrm_lang: language setting and translating Chinese lines in memory notes."""
import json
import os
import sys
import tempfile
from pathlib import Path

DATA = tempfile.mkdtemp()
os.environ["LRMAGENT_DATA"] = DATA
sys.path.insert(0, os.path.dirname(__file__))
import lrm_lang as L  # noqa: E402

FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


L._path = lambda: Path(DATA) / "lrm_lang.json"
L.kick = lambda: None
check("default is Indonesian", L.get() == "id" and "Indonesian" in L.rule() and "Never write Chinese" in L.rule())
L.set_lang("en")
check("set to English", L.get() == "en" and "English" in L.rule())
try:
    L.set_lang("zh")
    check("Chinese refused", False)
except ValueError:
    check("Chinese refused", True)
L.set_lang("id")

ws = Path(tempfile.mkdtemp())
(ws / "memory").mkdir()
note = ws / "memory" / "2026-12-14.md"
note.write_text("# Daily Memory: 2026-12-14\n\n## Daily Summary (23:54)\n\n- Sunrise Padel 报告：所有跟进事项已解决。\n"
                "- Konfirmasi nominal Stella sudah sesuai.\n", encoding="utf-8")
seen = {}


def ask(prompt, parse=None, tag=None):
    seen["prompt"] = prompt
    return parse(json.dumps({"lines": ["- Laporan Sunrise Padel: semua tindak lanjut sudah selesai."]}))


check("one note changed", L.sweep(ask, [ws]) == 1)
text = note.read_text(encoding="utf-8")
check("Chinese line translated, others kept", "Laporan Sunrise Padel" in text and not L.has_chinese(text)
      and "Konfirmasi nominal Stella sudah sesuai." in text and "Indonesian" in seen["prompt"])
check("second sweep changes nothing", L.sweep(ask, [ws]) == 0)

note.write_text("- 还是中文\n", encoding="utf-8")
L.sweep(lambda p, parse=None, tag=None: parse(json.dumps({"lines": ["- 仍然中文"]})), [ws])
check("a reply still in Chinese is not written", note.read_text(encoding="utf-8") == "- 还是中文\n")
L.sweep(lambda p, parse=None, tag=None: parse(json.dumps({"lines": []})), [ws])
check("a reply with the wrong line count changes nothing", note.read_text(encoding="utf-8") == "- 还是中文\n")

print("FAILED" if FAILS else "ALL PASSED")
sys.exit(1 if FAILS else 0)
