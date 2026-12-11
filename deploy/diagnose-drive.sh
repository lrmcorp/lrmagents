#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=drive): is the Drive notes writer set up? Checks the Apps Script
# web app and the shared secret without creating a file (an unknown action is refused after the secret check).
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent python - <<'PY' 2>&1 | grep -v '^\['
import json, os, urllib.request, urllib.error
url, secret = os.environ.get("LRMAGENT_DRIVE_WEBAPP_URL", ""), os.environ.get("LRMAGENT_DRIVE_SECRET", "")
print("web app url:", ("ends with /" + url.rstrip("/").rsplit("/", 1)[-1] + (", script.google.com/macros/s/" if "script.google.com/macros/s/" in url else ", NOT a script.google.com/macros/s/ address") + f", {len(url)} chars, id ends …{url.rstrip('/').rsplit('/', 2)[-2][-6:]}") if url else "MISSING", "| secret:", "set" if secret else "MISSING", "| groups:", os.environ.get("LRMAGENT_DRIVE_GROUPS", "(default)"))
try:
    import sys; sys.path.insert(0, "/app")
    from config import load_config; load_config()
    from agent import lrm_google as g
    v = g.public_view().get("drive") or {}
    print("drive sign-in:", "connected as " + (v.get("email") or "?") if v.get("connected") else "not connected")
    if v.get("connected"):
        folder = os.environ.get("LRMAGENT_DRIVE_FOLDER", "18ZtqKQ3WzE_OXoZsr3ZXnAfvulbb3zzC")
        req = urllib.request.Request(f"https://www.googleapis.com/drive/v3/files/{folder}?fields=name,owners(emailAddress),capabilities(canAddChildren)&supportsAllDrives=true",
                                     headers={"Authorization": "Bearer " + g._access_token("drive")})
        try:
            print("folder:", json.loads(urllib.request.urlopen(req, timeout=30).read()))
        except urllib.error.HTTPError as e:
            print("folder check failed:", e.code, e.read()[:200])
except Exception as e:
    print("drive sign-in check failed:", type(e).__name__, str(e)[:200])
if url and secret:
    try:
        req = urllib.request.Request(url, data=json.dumps({"secret": secret, "action": "check"}).encode(), method="POST", headers={"Content-Type": "application/json"})
        out = json.loads(urllib.request.urlopen(req, timeout=60).read())
        print("apps script answered:", out, "->", "OK (secret accepted)" if out.get("error") == "unknown action" else "PROBLEM")
    except Exception as e:
        print("apps script call failed:", type(e).__name__, str(e)[:200])
    # Step by step, without following redirects: where does the 401 come from?
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    op = urllib.request.build_opener(NoRedirect)
    from urllib.parse import urlparse
    for method, data in (("GET", None), ("POST", json.dumps({"secret": "x", "action": "check"}).encode())):
        try:
            r = op.open(urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}), timeout=30)
            print(method, "->", r.status, r.read(160))
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "")
            body = e.read()[:300].decode(errors="replace").replace("\n", " ")
            print(method, "->", e.code, "location host:", urlparse(loc).netloc or "-", "| www-authenticate:", e.headers.get("WWW-Authenticate", "-"), "| body:", body[:220])
PY
sudo -n docker compose -f deploy/compose.yaml logs --no-color --since 48h cowagent 2>&1 | grep -E '\[DriveNotes\]' | cut -c1-260 | tail -10
