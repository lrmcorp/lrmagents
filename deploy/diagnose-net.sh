#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=net): confirms the sandbox has no internet egress
# but cowagent can still reach it. No secrets printed.
cd ~/cowagent || exit 1
dc() { sudo -n docker compose -f deploy/compose.yaml exec -T "$@" </dev/null; }
echo "== sandbox networks (should be sandbox_net only)"
sudo -n docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$(sudo -n docker compose -f deploy/compose.yaml ps -q sandbox)" 2>/dev/null
echo "== sandbox -> internet (expect failure)"
dc sandbox python3 -c "import socket; socket.setdefaulttimeout(5); 
try:
    socket.create_connection(('api.github.com',443)); print('REACHED internet (BAD)')
except Exception as e: print('blocked (good):', type(e).__name__)"
echo "== cowagent -> sandbox:8099 (expect reachable)"
dc cowagent python3 -c "import socket; socket.setdefaulttimeout(5)
try:
    socket.create_connection(('sandbox',8099)); print('cowagent reaches sandbox:8099 (good)')
except Exception as e: print('cowagent CANNOT reach sandbox (BAD):', type(e).__name__)"
echo "== business sites from the VPS (DNS, connect, first byte, status)"
for url in https://limitlessfitness.id/login https://dailydosepilates.com/workspace; do
  curl -s -o /dev/null --max-time 130 -w "host  $url -> %{http_code} ip=%{remote_ip} dns=%{time_namelookup}s connect=%{time_connect}s tls=%{time_appconnect}s first-byte=%{time_starttransfer}s total=%{time_total}s\n" "$url" || echo "host  $url -> failed ($?)"
done
getent ahosts limitlessfitness.id | head -3
dc cowagent python3 -c "
import time, urllib.request
for u in ('https://limitlessfitness.id/login',):
    t = time.time()
    try:
        r = urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=40)
        print('cowagent', u, '->', r.status, f'{time.time()-t:.1f}s', len(r.read()), 'bytes')
    except Exception as e:
        print('cowagent', u, '-> failed', type(e).__name__, str(e)[:160], f'{time.time()-t:.1f}s')
"
