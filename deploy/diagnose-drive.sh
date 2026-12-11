#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=drive): is the Drive notes writer set up? Checks the Apps Script
# web app and the shared secret without creating a file (an unknown action is refused after the secret check).
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent python - <<'PY' 2>&1 | grep -v '^\['
import json, os, urllib.request
url, secret = os.environ.get("LRMAGENT_DRIVE_WEBAPP_URL", ""), os.environ.get("LRMAGENT_DRIVE_SECRET", "")
print("web app url:", ("ends with /" + url.rstrip("/").rsplit("/", 1)[-1] + (", script.google.com/macros/s/" if "script.google.com/macros/s/" in url else ", NOT a script.google.com/macros/s/ address") + f", {len(url)} chars") if url else "MISSING", "| secret:", "set" if secret else "MISSING", "| groups:", os.environ.get("LRMAGENT_DRIVE_GROUPS", "(default)"))
if url and secret:
    try:
        req = urllib.request.Request(url, data=json.dumps({"secret": secret, "action": "check"}).encode(), method="POST", headers={"Content-Type": "application/json"})
        out = json.loads(urllib.request.urlopen(req, timeout=60).read())
        print("apps script answered:", out, "->", "OK (secret accepted)" if out.get("error") == "unknown action" else "PROBLEM")
    except Exception as e:
        print("apps script call failed:", type(e).__name__, str(e)[:200])
PY
sudo -n docker compose -f deploy/compose.yaml logs --no-color --since 48h cowagent 2>&1 | grep -E '\[DriveNotes\]' | cut -c1-260 | tail -10
