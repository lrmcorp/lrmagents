#!/usr/bin/env bash
# Runs on the VPS: a container Docker lists as running but whose processes are gone ("cannot exec in a
# stopped state", 0 B memory) is never restarted by its restart policy, so recreate it here.
# Prints only service names; the details go to ~/cowagent/recover.log for diagnose to read.
cd ~/cowagent || exit 0
files=(-f deploy/compose.yaml); [[ -f deploy/compose.sandbox.yaml ]] && files+=(-f deploy/compose.sandbox.yaml)
dc() { sudo -n docker compose "${files[@]}" "$@" </dev/null; }
for svc in $(dc ps --services --status running 2>/dev/null); do
  timeout 20 sudo -n docker compose "${files[@]}" exec -T "$svc" true </dev/null >/dev/null 2>&1 && continue
  {
    echo "== $(date -u '+%F %T') UTC: $svc did not answer; recreating"
    sudo -n docker inspect --format '{{json .State}}' "$(dc ps -q "$svc")" 2>&1 | cut -c1-600
    sudo -n dmesg -T 2>/dev/null | grep -iE 'out of memory|killed process|oom' | tail -5
    dc logs --no-color --tail 20 "$svc" 2>&1 | cut -c1-300
  } >> recover.log 2>&1
  echo "recovering: $svc"
  dc up -d --force-recreate --no-deps "$svc" >/dev/null 2>&1 || echo "recover failed: $svc"
done
exit 0
