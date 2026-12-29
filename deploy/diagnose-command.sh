#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=command): does every source of the command center answer with real data?
# Read only: counts and timings, no member names.
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T -e HOME=/home/agent cowagent python - <<'PY' 2>&1 | grep -v '^\['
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
from agent.memory import get_conversation_store
import datetime, glob, json, sqlite3
st = get_conversation_store()
print("run store:", getattr(st, "_db_path", None) or getattr(st, "db_path", "?"), "ready:", st._runs_ready)
hm = lambda t: datetime.datetime.fromtimestamp(t, c.WIB).strftime("%d %H:%M") if t else "-"
for path in glob.glob("/home/agent/cow/memory/long-term/index.db"):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    print(path, "runs, 7 days:", db.execute("SELECT task_source, status, COUNT(*) FROM runs WHERE started_at > ? GROUP BY 1, 2", (int(now) - 7 * 86400,)).fetchall())
    for r in db.execute("SELECT status, started_at, ended_at, error, extras FROM runs WHERE task_source = 'scheduler' AND started_at > ? ORDER BY started_at", (int(now) - 14 * 3600,)):
        print("  ", hm(r[1]), hm(r[2]), r[0], (json.loads(r[4] or "{}") or {}).get("task_name", "")[:60], "|", (r[3] or "")[:120])
from agent import lrm_activity as act
with act._lock, act._connect() as conn:
    print("tool calls per 10 min, last 5 h:", [(hm(r[0] * 600), r[1]) for r in conn.execute("SELECT CAST(ts / 600 AS INTEGER) AS b, COUNT(*) FROM activity WHERE ts > ? GROUP BY b", (now - 5 * 3600,))])
print("problems:", [(p["text"][:150], f"{(now - p['since']) / 3600:.1f} h") for p in d["problems"] or []])
print("not connected:", [n for n, s in d["whatsapp"]["numbers"] if s != "connected"])
PY
echo "host up since: $(uptime -s) $(date +%Z)"; sudo -n journalctl --list-boots --no-pager 2>/dev/null | tail -3
sudo -n docker events --since 5h --until 0s --filter type=container --filter event=die --filter event=start --format '{{.Time}} {{.Action}} {{.Actor.Attributes.name}}' 2>/dev/null | grep cowagent-cowagent | tail -8
curl -s -o /dev/null -w 'signed out: %{http_code}\n' https://agent.hasseedev.com/api/lrm/command
echo "== host, 29 Dec 15:30 to 22:40 WIB"
sudo -n journalctl -k --no-pager --since "20 hours ago" 2>/dev/null | grep -iE "oom|out of memory|killed process|blocked for more|hung|soft lockup|I/O error" | cut -c1-200 | tail -12
sudo -n journalctl --no-pager --since "10 hours ago" 2>/dev/null | cut -c1-13 | sort | uniq -c | tail -14
sudo -n journalctl -u docker --no-pager --since "10 hours ago" 2>/dev/null | grep -vE "ShouldRestart|sandbox" | cut -c1-220 | tail -12
sudo -n docker inspect --format '{{.Name}} created {{.Created}} started {{.State.StartedAt}} restarts {{.RestartCount}} oom {{.State.OOMKilled}}' $(sudo -n docker ps -aq --filter name=cowagent) 2>/dev/null
(command -v sar >/dev/null && sar -r -f /var/log/sa/sa$(date +%d) 2>/dev/null | tail -30) || echo "no sar"
sudo -n grep -hE "Dec 29 (0[7-9]|1[0-5]):" /var/log/cron /var/log/syslog 2>/dev/null | grep -iE "recover|lrmagent|cowagent" | tail -5 | cut -c1-200
