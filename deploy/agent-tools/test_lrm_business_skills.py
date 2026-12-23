"""Business skills are listed for Lorium only, and every one is in deploy/skills."""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import lrm_business_skills as B  # noqa: E402

here = Path(__file__).resolve().parent.parent / "skills"
fails = []
for name, ok in [
    ("29 skills", len(B.SKILLS) == 29),
    ("all vendored with SKILL.md", all((here / s / "SKILL.md").is_file() for s in B.SKILLS)),
    ("Lorium sees them", B.hidden_for("default") == frozenset() and B.hidden_for(None) == frozenset()),
    ("other agents do not", B.hidden_for("dd-gg", "Daily Dose GG") == B.SKILLS),
    ("CMO by name", B.hidden_for("a7", "CMO") == frozenset() and B.hidden_for("a8", "Agent Marketing HR Group") == frozenset()),
    ("CMO by id", B.hidden_for("lrmcmo", "") == frozenset()),
    ("no partial word", B.hidden_for("a9", "Cmos sensor") == B.SKILLS),
]:
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)
print("FAILED" if fails else "ALL PASSED")
sys.exit(1 if fails else 0)
