#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=ask): one business question to the CMO agent (lrmcmo) in its own conversation,
# to check that it uses the hundred-million-offers skill. Prints the answer and the skill files it read.
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent sh -c 'cd /app && PYTHONPATH=/app python - <<PY 2>&1 | grep -v "^\["
import json, textwrap, time, urllib.request, urllib.error
from config import load_config, conf
load_config()
port = int(conf().get("web_port") or 9899)
q = ("Tes dari owner, jangan kirim apa pun ke WhatsApp atau grup: buat grand slam offer untuk paket Reformer Group Class 10 sesi "
     "Daily Dose Pilates. Pakai Value Equation dan tulis singkat.")
body = {"agent_id": "lrmcmo", "conversation_id": "lrm-diagnose:skills:" + str(int(time.time())), "stream": False,
        "messages": [{"role": "user", "content": q}]}
req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=json.dumps(body).encode(), method="POST",
                             headers={"Authorization": "Bearer " + str(conf().get("external_api_token") or ""), "Content-Type": "application/json"})
t = time.time()
try:
    r = json.load(urllib.request.urlopen(req, timeout=900))
    print("model:", r.get("model"), f"{time.time()-t:.0f}s")
    for line in str(r["choices"][0]["message"]["content"]).splitlines():
        for part in textwrap.wrap(line, 300) or [""]:
            print("A|", part)
except urllib.error.HTTPError as e:
    print("failed:", e.code, e.read()[:800])
except Exception as e:
    print("failed:", e)
PY' </dev/null
echo "== agents with the business skills"
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent sh -c 'cd /app && PYTHONPATH=/app python - <<PY 2>&1 | grep -v "^\[" | tail -40
from config import load_config
load_config()
import agent.team  # noqa: F401  (adds the console-made agents to the registry, as in the app)
from agent.registry import get_agent_registry
from agent.lrm_business_skills import gets_skills
from agent.skills.manager import build_skill_manager
for aid in ("default", "lrmcmo", "dd-gg", "lrm-cfo"):
    try:
        n = len([e for e in build_skill_manager(agent_id=aid).filter_skills() if e.skill.name == "hundred-million-offers"])
        print(aid, "|", "listed" if gets_skills(aid) else "-", "| offers skill visible" if n else "| not visible")
    except Exception as e:
        print(aid, "| error", e)
PY' </dev/null
echo "== agent names on disk"
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent sh -c 'grep -rhoE "\"(id|name)\": *\"[^\"]{1,60}\"" /app/config.json /home/agent/cow/agents.json /home/agent/cow/agents/*/agent.json 2>/dev/null | sort -u | head -60; ls /home/agent/cow/agents 2>/dev/null' </dev/null
echo "== skill files read"
sudo -n docker compose -f deploy/compose.yaml logs --no-color --since 20m cowagent 2>&1 | grep -E "hundred-million-offers|SKILL.md|value-equation" | cut -c1-300 | tail -15
