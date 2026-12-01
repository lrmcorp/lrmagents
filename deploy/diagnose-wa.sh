#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=wa): can each agent work in its WhatsApp groups?
# Mode, allowed numbers, the groups its number is in, ticked or not, and which members it answers.
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent python - <<'PY' 2>&1 | grep -v '^\['
import json, urllib.request
from config import load_config, conf
load_config()
tok = str(conf().get("external_api_token") or "")
def get(path):
    req = urllib.request.Request("http://whatsapp-gateway:8080" + path, headers={"Authorization": "Bearer " + tok})
    return json.load(urllib.request.urlopen(req, timeout=60))
status = get("/whatsapp/internal/status")
for a in status["accounts"]:
    if a["status"] != "connected":
        print(f"== {a['agent']}: {a['status']}"); continue
    try:
        r = get(f"/whatsapp/internal/setup?agent={a['agent']}")
    except Exception as e:
        print(f"== {a['agent']}: setup failed {e}"); continue
    print(f"== {r['agent']}: groups={r['groupPolicy']} dms={r['dmPolicy']} allowed={len(r['allowFrom'])} owners={len(r['ownerNumbers'])}")
    for g in r["groups"]:
        m = g["members"]
        no = [x for x in m if not x["allowed"] and x["number"]]
        print(f"  - {g['name']} | ticked={g['ticked']} for-agent={g['tickedForAgent']} | members={len(m)} answered={sum(x['allowed'] for x in m)}"
              + (" | not answered: " + ", ".join(f"{x['name'] or '?'} …{x['number'][-4:]}" for x in no[:25]) if no else ""))
PY
