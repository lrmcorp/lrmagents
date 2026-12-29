"""GET /api/lrm/command?lang=id|en: the command center's figures and Sora's spoken briefing (console login required).

Read only, and only real figures: a source that can't be read is None, shown as "not available" and left out
of the briefing, never 0. No model is used, so the briefing starts at once and can't misquote a number.
Installed as channel/web/api/lrm_command.py by the LRMagent image.
"""
import concurrent.futures
import datetime
import json
import os
import re
import time
import urllib.request

import web

from channel.web.core._common import _require_auth
from common.log import logger

WIB = datetime.timezone(datetime.timedelta(hours=7))
GATEWAY = os.environ.get("WHATSAPP_GATEWAY_URL", "http://whatsapp-gateway:8080").rstrip("/")
MAX_CASES = 5
_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="lrm-command")
_calendar = {"at": 0.0, "data": None}


def since(now):
    """(start, True when it is "since last night"): before noon the night counts, later only today."""
    t = datetime.datetime.fromtimestamp(now, WIB)
    midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)
    if t.hour < 12:
        return (midnight - datetime.timedelta(hours=4)).timestamp(), True
    return midnight.timestamp(), False


def approvals(now, start):
    from agent import lrm_approvals as q
    if not q.enabled():
        return None
    cases = list(q.load()["cases"].values())

    def row(c):
        return {"code": c["code"], "branch": q.short_branch(c.get("branch")), "text": q.describe(c.get("request") or {}),
                "status": c["status"], "since": c.get("createdAt")}
    waiting = sorted((c for c in cases if c["status"] in ("sent", "decision")), key=lambda c: c.get("createdAt") or 0)
    open_ = [c for c in cases if c["status"] in q.OPEN]
    branches = {}
    for c in open_:
        name = q.short_branch(c.get("branch"))
        branches[name] = branches.get(name, 0) + 1
    return {"new": sum((c.get("createdAt") or 0) >= start for c in cases),
            "done": sum(c["status"] in q.FINAL and (c.get("updatedAt") or 0) >= start for c in cases),
            "open": len(open_), "asking": sum(c["status"] in ("asking_admin", "owner_asked") for c in open_),
            "waiting": [row(c) for c in waiting], "branches": sorted(branches.items(), key=lambda x: (-x[1], x[0]))}


def followups(now, start):
    from agent import lrm_followups as f
    from agent import lrm_sysalert as alert
    points = [p for p in (f.load().get("points") or {}).values() if p.get("status") == "OPEN"]
    groups = {}
    for p in points:
        name = alert.group_name(p.get("group"))
        groups[name] = groups.get(name, 0) + 1
    return {"open": len(points), "late": sum(now - (p.get("since") or now) > f.OWNER_AFTER for p in points),
            "groups": sorted(groups.items(), key=lambda x: (-x[1], x[0]))}


def _agent_names():
    from agent.registry import get_agent_registry
    return {p.id: p.name or p.id for p in get_agent_registry().list(include_disabled=True)}


def runs(now, start):
    from agent.memory import get_conversation_store
    store = get_conversation_store()
    if store is None:
        return None
    week = datetime.datetime.fromtimestamp(now, WIB).replace(hour=0, minute=0, second=0, microsecond=0) - datetime.timedelta(days=6)
    rows = []
    for page in range(15):
        got = store.list_runs(task_source="scheduler", since=int(week.timestamp()), limit=200, offset=page * 200)
        rows += got
        if len(got) < 200:
            break
    names = _agent_names()
    days = {(week + datetime.timedelta(days=i)).date().isoformat(): [0, 0] for i in range(7)}
    done = failed = 0
    agents = {}
    for r in rows:
        at = r.get("started_at") or 0
        ok, bad = r.get("status") == "done", r.get("status") == "error"
        day = datetime.datetime.fromtimestamp(at, WIB).date().isoformat()
        if day in days and (ok or bad):
            days[day][0 if ok else 1] += 1
        if at >= start and (ok or bad):
            done, failed = done + ok, failed + bad
            name = names.get(r.get("agent_id") or "default", r.get("agent_id") or "Lorium")
            a = agents.setdefault(name, [0, 0])
            a[0 if ok else 1] += 1
    return {"done": done, "failed": failed, "days": [[d, *v] for d, v in days.items()],
            "agents": sorted(([n, *v] for n, v in agents.items()), key=lambda x: -(x[1] + x[2]))[:10]}


def pulse(now, start):
    """Tool calls per hour over the last 24 hours, oldest first."""
    from agent import lrm_activity as act
    first = int(now // 3600) - 23
    hours = [0] * 24
    with act._lock, act._connect() as conn:
        for hour, n in conn.execute("SELECT CAST(ts / 3600 AS INTEGER) AS h, COUNT(*) FROM activity WHERE ts >= ? GROUP BY h", (first * 3600,)):
            if 0 <= hour - first < 24:
                hours[hour - first] = n
    return {"hours": hours, "total": sum(hours), "tool_ok": len(act.pending())}


def whatsapp(now, start):
    with urllib.request.urlopen(f"{GATEWAY}/whatsapp/health", timeout=5) as r:
        accounts = json.loads(r.read()).get("accounts") or []
    names = _agent_names()
    rows = [[names.get(a["agent"], a["agent"]), a["status"]] for a in accounts]
    return {"connected": sum(s == "connected" for _, s in rows), "total": len(rows), "numbers": rows}


def problems(now, start):
    from agent import lrm_sysalert as alert
    items = [i for i in (alert.load().get("items") or {}).values() if not i.get("resolved") and now - i["last"] < alert.WINDOW]
    return [{"text": i["text"], "since": i["first"]} for i in sorted(items, key=lambda i: i["first"])]


def working(now, start):
    from agent import lrm_busy
    return lrm_busy.state()["runs"]


def calendar(now, start):
    from agent import lrm_google as g
    if not g.public_view().get("connected"):
        return None
    if now - _calendar["at"] > 120 or _calendar["data"] is None:
        _calendar.update(at=now, data=g.calendar_list(days=1))
    out = []
    for e in _calendar["data"]:
        at = "" if e["all_day"] else datetime.datetime.fromisoformat(e["start"].replace("Z", "+00:00")).astimezone(WIB).strftime("%H:%M")
        ended = not e["all_day"] and datetime.datetime.fromisoformat(e["end"].replace("Z", "+00:00")).timestamp() < now
        out.append({"title": e["title"], "time": at, "ended": ended})
    return out


SOURCES = {"approvals": approvals, "followups": followups, "runs": runs, "pulse": pulse, "whatsapp": whatsapp,
           "problems": problems, "working": working, "calendar": calendar}


def gather(now, sources=None):
    start, night = since(now)
    jobs = {name: _pool.submit(fn, now, start) for name, fn in (sources or SOURCES).items()}
    deadline = time.time() + 12
    out = {"now": now, "night": night}
    for name, job in jobs.items():
        try:
            out[name] = job.result(timeout=max(0.1, deadline - time.time()))
        except Exception as e:  # noqa: BLE001 - one broken source leaves the rest of the screen working
            logger.warning(f"[Command] {name}: {type(e).__name__}: {str(e)[:120]}")
            out[name] = None
    return out


def _plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def briefing(d, lang="id"):
    """{hello, beats, details, close}: what Sora says. A beat is {say, key, focus, row}: key is the word shown large,
    focus the panel that lights up, row = [number, label] for the counting list."""
    t = datetime.datetime.fromtimestamp(d["now"], WIB)
    en = lang == "en"
    beats = []

    def beat(say_id, say_en, key, focus, n=None, row_en=""):
        beats.append({"say": say_en if en else say_id, "key": str(key), "focus": focus, "row": None if n is None else [n, row_en]})

    when_id, when_en = ("Sejak tadi malam", "Since last night") if d["night"] else ("Hari ini", "So far today")
    wa, bad = d["whatsapp"], d["problems"]
    down = [n for n, s in wa["numbers"] if s != "connected"] if wa else []
    if bad:
        first = re.sub(r"\s*→.*?(?= tidak |:|$)", "", bad[0]["text"], count=1)  # the recipients are on the screen
        beat(f"Ada {len(bad)} masalah sistem. {first}.", f"There {'is' if len(bad) == 1 else 'are'} {_plural(len(bad), 'system problem')}. The first: {first}.",
             len(bad), "health", len(bad), "system problem" + "s" * (len(bad) != 1))
    elif bad is not None and wa and not down:
        beat("Sistem normal, semua nomor WhatsApp tersambung.", "Systems are normal, and every WhatsApp number is connected.", "normal", "health")
    if down:
        few = ", ".join(down[:3]) + (f", +{len(down) - 3}" if len(down) > 3 else "")
        beat(f"{len(down)} nomor WhatsApp tidak tersambung: {few}.", f"{_plural(len(down), 'WhatsApp number')} not connected: {few}.",
             len(down), "whatsapp", len(down), f"WhatsApp number{'s' * (len(down) != 1)} not connected")
    r = d["runs"]
    if r:
        beat(f"{when_id} para agent menyelesaikan {r['done']} tugas." + (f" {r['failed']} gagal." if r["failed"] else ""),
             f"{when_en} the agents finished {_plural(r['done'], 'task')}." + (f" {r['failed']} failed." if r["failed"] else ""),
             r["done"], "runs", r["done"], f"task{'s' * (r['done'] != 1)} done by the agents")
    a = d["approvals"]
    if a:
        if a["new"]:
            beat(f"{a['new']} permintaan baru masuk dari cabang.", f"{_plural(a['new'], 'new request')} came in from the branches.",
                 a["new"], "branches", a["new"], "new request" + "s" * (a["new"] != 1))
        n = len(a["waiting"])
        if n:
            beat(f"{n} menunggu keputusan Anda.", f"{n} {'is' if n == 1 else 'are'} waiting for your decision.", n, "waiting", n, "waiting for you")
        else:
            beat("Tidak ada yang menunggu keputusan Anda.", "Nothing is waiting for your decision.", "Tidak ada" if not en else "Nothing", "waiting", 0, "waiting for you")
    f = d["followups"]
    if f and f["open"]:
        top, count = f["groups"][0]
        beat(f"{f['open']} poin laporan belum dijawab admin, paling banyak di {top}.",
             f"{_plural(f['open'], 'report point')} still {'needs' if f['open'] == 1 else 'need'} an answer from the admins, most of them in {top}.",
             f["open"], "followups", f["open"], "not answered by admins")
    c = d["calendar"]
    if c is not None:
        left = [e for e in c if not e["ended"]]
        if left:
            e = left[0]
            at_id, at_en = (f" jam {e['time']}", f" at {e['time']}") if e["time"] else ("", "")
            beat(f"Di kalender ada {len(left)} jadwal lagi hari ini. Berikutnya {e['title']}{at_id}.",
                 f"You have {_plural(len(left), 'event')} left on your calendar today. Next is {e['title']}{at_en}.",
                 len(left), "calendar", len(left), "still on your calendar today")
        else:
            beat("Kalender Anda kosong untuk sisa hari ini.", "Your calendar is clear for the rest of the day.", "kosong" if not en else "clear", "calendar")
    waiting = (a or {}).get("waiting") or []
    details = [{"say": f"{w['code']}, {w['branch']}. {w['text']}.", "key": w["code"], "focus": "waiting", "row": None} for w in waiting[:MAX_CASES]]
    if details:
        rest = len(waiting) - len(details)
        more = (f" {rest} lainnya ada di layar." if not en else f" {rest} more on the screen.") if rest else ""
        details.append({"say": (f"{more} To decide, answer Lorium on WhatsApp with OK or TOLAK and the code." if en
                                else f"{more} Untuk memutuskan, balas Lorium di WhatsApp dengan OK atau TOLAK dan kodenya.").strip(),
                        "key": "WhatsApp", "focus": "waiting", "row": None})
    part_id = "pagi" if t.hour < 11 else "siang" if t.hour < 15 else "sore" if t.hour < 18 else "malam"
    part_en = "morning" if t.hour < 12 else "afternoon" if t.hour < 18 else "evening"
    return {"lang": "en" if en else "id",
            "hello": (f"Good {part_en}. I'm up. Do you want the briefing?" if en else f"Selamat {part_id}. Saya sudah bangun. Mau dengar briefing?"),
            "beats": beats, "details": details,
            "close": (("Shall I read out what needs your decision?" if en else "Mau saya bacakan yang perlu keputusan Anda?") if details
                      else ("That's all. What would you like to do?" if en else "Itu saja. Ada yang mau dikerjakan?"))}


class LrmCommandHandler:
    def GET(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        web.header("Cache-Control", "no-store")
        data = gather(time.time())
        data["briefing"] = briefing(data, "en" if web.input(lang="id").lang == "en" else "id")
        return json.dumps({"status": "success", **data}, ensure_ascii=False)
