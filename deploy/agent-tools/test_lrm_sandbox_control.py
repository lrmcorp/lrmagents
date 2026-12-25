"""control_file: contact chats may not write scheduled tasks, skills or prompt files."""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(__file__))
for name in ("common", "common.log"):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["common.log"].logger = types.SimpleNamespace(info=print, warning=print, debug=print, error=print)
import lrm_sandbox as s  # noqa: E402

W = "/home/agent/cow"
CASES = [
    ("/home/agent/cow/scheduler/tasks.json", True),
    ("/home/agent/cow/agents/dd-gg/AGENT.md", True),
    ("/home/agent/cow/agents/dd-gg/skills/x/SKILL.md", True),
    ("/home/agent/cow/MEMORY.md", True),
    ("/home/agent/cow/.env", True),
    ("/home/agent/cow/agents/dd-gg/memory/2026-12-01.md", False),
    ("/home/agent/cow/tmp/rekap.md", False),
    ("/home/agent/cow/knowledge/menu.md", False),
]
fails = [p for p, want in CASES if s.control_file(p, W) != want]
for p in fails:
    print("FAIL", p)
print("FAILED" if fails else "ALL PASSED")
sys.exit(1 if fails else 0)
