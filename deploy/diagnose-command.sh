#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=command): does every source of the command center answer with real data?
# Read only: counts and timings, no member names.
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent python - <<'PY' 2>&1 | grep -v '^\['
import sys, time
sys.path.insert(0, "/app")
from config import load_config; load_config()
from channel.web.api import lrm_command as c
now = time.time(); start, night = c.since(now)
for name, fn in c.SOURCES.items():
    t = time.time()
    try:
        v = fn(now, start)
        if isinstance(v, dict):
            v = {k: (len(x) if isinstance(x, (list, tuple)) else x) for k, x in v.items()}
        elif isinstance(v, list):
            v = f"{len(v)} items"
        print(f"{name}: {v} ({time.time() - t:.1f}s)")
    except Exception as e:
        print(f"{name}: FAILED {type(e).__name__}: {str(e)[:200]}")
t = time.time(); d = c.gather(now); b = c.briefing(d, "id")
print(f"gather {time.time() - t:.1f}s, missing: {[k for k in c.SOURCES if d[k] is None]}")
print("beats:", len(b["beats"]), "details:", len(b["details"]), "| counting list:", [x["row"] for x in b["beats"] if x["row"]])
print("page:", __import__("os").path.exists("/app/channel/web/static/brand/command.html"), "| route:", "/api/lrm/command" in open("/app/channel/web/web_channel.py").read())
PY
curl -s -o /dev/null -w 'signed out: %{http_code}\n' https://agent.hasseedev.com/api/lrm/command
