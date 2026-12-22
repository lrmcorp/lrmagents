"""Business skills are listed for Lorium only, and every one is in deploy/skills."""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import lrm_business_skills as B  # noqa: E402

here = Path(__file__).resolve().parent.parent / "skills"
fails = []
for name, ok in [
    ("26 skills", len(B.SKILLS) == 26),
    ("all vendored with SKILL.md", all((here / s / "SKILL.md").is_file() for s in B.SKILLS)),
    ("Lorium sees them", B.hidden_for("default") == frozenset() and B.hidden_for(None) == frozenset()),
    ("other agents do not", B.hidden_for("dd-gg") == B.SKILLS),
]:
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)
print("FAILED" if fails else "ALL PASSED")
sys.exit(1 if fails else 0)
