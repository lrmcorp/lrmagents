#!/usr/bin/env bash
# Runs on the VPS (diagnose.yml with part=talk): how soon Sora's first words are ready, and whether turns that need data go to the agent.
cd ~/cowagent || exit 1
sudo -n docker compose -f deploy/compose.yaml exec -T -e HOME=/home/agent cowagent python - <<'PY' 2>&1 | grep -v '^\['
import json, sys, time
sys.path.insert(0, "/app")
from config import load_config; load_config()
from channel.web.api import lrm_voice as V
quick = ["Apa manfaat pilates buat orang yang sering duduk?", "Kasih aku ide makan malam yang sehat.", "How do I sleep better?", "Berapa 15 persen dari 2 juta 400 ribu?", "Aku lagi capek banget hari ini.", "Terjemahkan ke Inggris: saya akan datang terlambat."]
agent = ["Ada email baru?", "Bagaimana laporan Daily Dose hari ini?", "Jadwalku besok apa?", "Kirim WhatsApp ke Ana, bilang rapat jam 3.", "Berapa member yang belum bayar di PIK?", "Berita terbaru soal rupiah?", "Ingatkan aku jam 5 sore.", "Siapa admin Limitless?"]
for want, texts in (("speaks", quick), ("agent", agent)):
    for t in texts:
        V._HISTORY.update(day="", turns=[])
        said, first, kb, end, began = [], None, 0, "", time.time()
        for e in V.talk({"text": t, "lang": "en" if t.startswith("How") else "id", "early": True}):
            if e.startswith(b"data"):
                d = json.loads(e[6:]); end = d["type"]
                if end == "say":
                    first = first or d["seconds"]; kb += len(d.get("audio", "")) * 3 // 4096; said.append(d["text"])
        ok = (end == "agent") == (want == "agent")
        print(f"{'ok ' if ok else 'BAD'} {want}: first words {first}s, all {time.time() - began:.1f}s, {len(said)} pieces, {kb} KB | {t} -> {' / '.join(said)[:150]}")
PY
sudo -n docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' | grep cowagent; free -m | head -3
