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
echo "== WhatsApp Web version (what the gateway uses, and what web.whatsapp.com says now)"
sudo -n docker compose -f deploy/compose.yaml logs --no-color --tail 3000 whatsapp-gateway 2>&1 | grep -i 'web version' | tail -3 | cut -c1-200
curl -s --max-time 20 -A 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36' https://web.whatsapp.com/sw.js | grep -oE 'client_revision[^0-9]{0,6}[0-9]+' | head -2
curl -s --max-time 20 https://raw.githubusercontent.com/WhiskeySockets/Baileys/master/src/Defaults/baileys-version.json | head -c 200; echo
sudo -n docker compose -f deploy/compose.yaml logs --no-color --tail 400 whatsapp-gateway 2>&1 | grep -E '"reason"' | sed -E 's/.*"agent":"([^"]+)".*"reason":"([^"]+)".*/\1 \2/' | sort | uniq -c | head -15
echo "== other version sources"
curl -s --max-time 20 -A 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36' 'https://web.whatsapp.com/check-update?version=2.3000.1043857760&platform=web' | head -c 300; echo
curl -s --max-time 20 https://raw.githubusercontent.com/wppconnect-team/wa-version/main/versions.json | python3 -c "import sys,json; d=json.load(sys.stdin); v=d.get('currentVersion') or d; print('wppconnect current:', v if isinstance(v,str) else str(v)[:200])" 2>&1 | head -2
curl -s --max-time 20 -o /tmp/wa.html -w 'web.whatsapp.com %{http_code} %{size_download}B\n' -A 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36' https://web.whatsapp.com/; grep -oE 'client_revision[^0-9]{0,6}[0-9]+|"version":"2\.3000\.[0-9]+"' /tmp/wa.html | head -3
