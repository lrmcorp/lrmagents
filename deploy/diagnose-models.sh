#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=models): DeepSeek balance, models on offer, and one short call
# per model with how much of the answer is reasoning vs content. No keys printed.
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T cowagent python - <<'PY' 2>&1 | grep -v '^\['
import json, time, urllib.request, urllib.error
from config import load_config, conf
load_config()
key, base = conf().get("deepseek_api_key"), (conf().get("deepseek_api_base") or "https://api.deepseek.com/v1").rstrip("/")
root = base[:-3] if base.endswith("/v1") else base
H = {"Authorization": "Bearer " + str(key), "Content-Type": "application/json", "User-Agent": "LRMagent/1.0"}
def get(url):
    try:
        return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=30))
    except urllib.error.HTTPError as e:
        return {"http": e.code, "body": e.read()[:200].decode(errors="replace")}
    except Exception as e:
        return {"error": str(e)[:200]}
print("deepseek key:", "set" if key else "MISSING")
print("balance:", get(root + "/user/balance"))
models = get(base + "/models")
ids = [m.get("id") for m in (models.get("data") or [])] if isinstance(models, dict) else []
print("models on offer:", ids or models)
prompt = "Ringkas dalam 3 poin: laporan operasional cabang hari ini ada 2 komplain AC dan 1 kelas penuh. Admin sudah menjawab AC sudah diperbaiki."
for m in (ids or ["deepseek-flash", "deepseek-v4-pro"]):
    for mt in (900, 4000):
        t = time.time()
        try:
            body = {"model": m, "max_tokens": mt, "messages": [{"role": "user", "content": prompt}]}
            r = json.load(urllib.request.urlopen(urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), headers=H), timeout=120))
            msg = r["choices"][0]["message"]; u = r.get("usage") or {}
            print(f"{m} max_tokens={mt}: {time.time()-t:.1f}s finish={r['choices'][0].get('finish_reason')} content={len(msg.get('content') or '')} reasoning={len(msg.get('reasoning_content') or '')} usage={u.get('completion_tokens')}")
        except urllib.error.HTTPError as e:
            print(f"{m} max_tokens={mt}: HTTP {e.code} {e.read()[:200].decode(errors='replace')}")
        except Exception as e:
            print(f"{m} max_tokens={mt}: {type(e).__name__} {str(e)[:150]}")
import agent.lrm_plans as lp
print("plans:", lp.models())
PY
sudo -n docker compose -f deploy/compose.yaml exec -T teammates codex login status 2>&1 | tail -2
sudo -n docker compose -f deploy/compose.yaml logs --no-color --since 30h cowagent 2>&1 | grep -E '\[DriveNotes\]|usage limit|insufficient|402|Insufficient Balance|rate limit' | cut -c1-230 | tail -20
