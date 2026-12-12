#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=approvals): can Lorium reach the Daily Dose approvals API?
# Read only: lists pending requests (counts and types, no names), never approves anything.
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent python - <<'PY' 2>&1 | grep -v '^\['
import collections, os, sys
sys.path.insert(0, "/app")
from config import load_config; load_config()
print("api base:", os.environ.get("LRMAGENT_DD_API_BASE") or "MISSING", "| token:", "set" if os.environ.get("LRMAGENT_DD_API_TOKEN") else "MISSING",
      "| branches:", os.environ.get("LRMAGENT_APPROVAL_BRANCHES", "(default)"))
try:
    from agent import lrm_approvals as a
    print("queue on:", a.enabled(), "| path:", a.API_PATH)
    items = a.api_pending()
    print("pending requests:", len(items), dict(collections.Counter(i.get("type") for i in items)))
    print("branches seen:", dict(collections.Counter((i.get("branch") or {}).get("name") for i in items)))
except Exception as e:
    print("api call failed:", type(e).__name__, str(e)[:200])
try:
    st = a.load()
    print("test mode:", a.TEST_MODE, "| cases:", len(st.get("cases", {})))
    for c in sorted(st.get("cases", {}).values(), key=lambda c: c.get("createdAt", 0)):
        asked = [x for x in c.get("claudeAsked", []) if not x.get("skipped")]
        print(f"- {c.get('code')} | {c.get('branch')} | {c.get('status')} | claude asked to group: {len(asked)} | test shown: {len(c.get('testSent', []))}")
        for line in (c.get("log") or [])[-3:]:
            print("    ", str(line)[:160])
except Exception as e:
    print("state read failed:", type(e).__name__, str(e)[:200])
PY
sudo -n docker compose -f deploy/compose.yaml logs --no-color --since 6h cowagent 2>&1 | grep -E '\[Approvals\]' | cut -c1-240 | tail -15
