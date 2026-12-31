#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=firecrawl): is the tool registered, and does it read and search for real? Uses about 4 credits.
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T -e HOME=/home/agent cowagent python - <<'PY' 2>&1 | grep -v '^\['
import json, os, sys, time
sys.path.insert(0, "/app")
from config import load_config; load_config()
print("key:", "set" if os.environ.get("FIRECRAWL_API_KEY") else "none (keyless)")
import agent.tools as tools
print("registered:", hasattr(tools, "Firecrawl"))
from agent.tools.tool_manager import ToolManager
m = ToolManager(); m.load_tools(); print("in tool list:", "firecrawl" in m.tool_classes, "of", len(m.tool_classes))
from agent.tools.web_fetch.web_fetch import WebFetch
from agent.tools.firecrawl.firecrawl import Firecrawl, _path
for url in ("https://dailydosepilates.com/", "https://quotes.toscrape.com/js/"):
    for name, tool, args in (("web_fetch", WebFetch(), {"url": url}), ("firecrawl", Firecrawl(), {"action": "read", "url": url})):
        t = time.time(); r = tool.execute(args); text = r.result if isinstance(r.result, str) else json.dumps(r.result)
        print(f"{name} {url}: {r.status}, {len(text)} chars, {time.time() - t:.1f}s |", text[:260].replace("\n", " "))
t = time.time(); r = Firecrawl().execute({"action": "search", "query": "harga kelas reformer pilates Jakarta 2026"})
print(f"search: {r.status}, {time.time() - t:.1f}s |", str(r.result)[:700])
print("state:", _path().read_text())
PY
