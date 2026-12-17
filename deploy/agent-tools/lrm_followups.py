"""Lorium chases the report points the branch admins have not answered.

From each operational report (10:00, 15:00, 20:00 WIB) in the groups the Drive notes cover, the model
lists the points that need an admin answer; they are kept in lrm_followups.json under the data root.
Every round the admins' newer messages are checked against the open points (the model judges each one);
an answered point becomes SELESAI and is never chased again. A decision by the owner or management (journal
role "owner"/"management") is final: it closes every open point about that person in the group. Each day at 10:00 WIB, points open for 24
hours or more go to their branch group in one message through Lorium's number, and points open for 48
hours or more go to the owner's own chat in one list. Errors go to lrm_sysalert, never to a group.

FOLLOWUP_TEST_MODE=true sends the group message to the owner instead, marked with the group it was meant
for, and does not count it as a chase.
"""
import datetime
import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

from common.log import logger

try:
    from agent import lrm_drive_notes as notes
    from agent import lrm_sysalert as alert
except ImportError:
    import lrm_drive_notes as notes
    import lrm_sysalert as alert

AGENT = os.environ.get("LORIUM_AGENT", "default").strip() or "default"
TEST_MODE = os.environ.get("FOLLOWUP_TEST_MODE", "").strip().lower() in ("1", "true", "yes", "on")
CHASE_HOUR = 10
CHASE_UNTIL = 13          # a chase missed by a restart still goes out before 13:00, never later that day
DECIDED_KEEP = 14 * 86400  # a decision taken in the group keeps the same person's point from being asked again
OWNER_AFTER = 48 * 3600
EXTRACT_AFTER = 50 * 60   # a report in parts is complete 45 minutes after its hour
KEEP = 21 * 86400
EVERY = 300
WIB = notes.WIB
DAYS = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
HEADER = notes.CHASE_HEADER


def when(ts):
    """Sen 12 Des 20:00 (WIB) for a Unix time in seconds."""
    t = datetime.datetime.fromtimestamp(ts, WIB)
    return f"{DAYS[t.weekday()]} {t.day} {MONTHS[t.month - 1]} {t:%H:%M}"


def _day(ts):
    return datetime.datetime.fromtimestamp(ts, WIB).date().isoformat()


_NOT_ADMIN = re.compile(r"(?i)\b(otomatis|lorium|bot|chatbot|ai|agent|lrmagent|auto[- ]?reply|balasan sistem)\b")


def admin_task(p):
    """Notes about Lorium or its automatic replies are not the branch admin's to answer."""
    return not _NOT_ADMIN.search(f"{p.get('problem', '')} {p.get('need', '')}")


def chase_due(p, now):
    """A point is chased the morning after its report day."""
    return _day(p["since"]) < _day(now) and admin_task(p)


def next_chase(since, now):
    """When a point from `since` is first chased, as "besok 10:00", "hari ini 10:00" or "Sel 15 Des 10:00"."""
    at = datetime.datetime.fromtimestamp(since, WIB).replace(hour=CHASE_HOUR, minute=0, second=0, microsecond=0) \
        + datetime.timedelta(days=1)
    today = datetime.datetime.fromtimestamp(now, WIB).date()
    if at.date() == today + datetime.timedelta(days=1):
        return "besok 10:00"
    if at.date() == today:
        return "hari ini 10:00"
    return when(at.timestamp())


def _clean(text, words=None):
    text = re.sub(r"\s+", " ", notes.scrub(str(text or ""))).strip().rstrip(".")
    return " ".join(text.split()[:words]) if words else text


# Store: {"points": {id: point}, "extracted": {report key: at}, "next": n, "chaseDay": "YYYY-MM-DD",
#         "chasedGroups": {day: [jid]}, "ownerDay": day}
def _path():
    from config import get_data_root
    return Path(get_data_root()) / "lrm_followups.json"


def load():
    try:
        return json.loads(_path().read_text())
    except Exception:
        return {}


def save(store):
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False))
    tmp.replace(_path())


def _closed_path():
    return _path().with_name("lrm_followups_closed.json")


def _apply_closed(store, now):
    """Points the owner closed with TUTUP (kept in their own file so a running round cannot overwrite them)."""
    try:
        closed = json.loads(_closed_path().read_text())
    except Exception:
        return
    for pid, at in closed.items():
        p = (store.get("points") or {}).get(pid)
        if p and p["status"] != "SELESAI":
            p.update(status="SELESAI", answeredAt=at, note="ditutup owner")


def owner_close(text, now=None):
    """The owner's "TUTUP 1 3" / "TUTUP semua" on the last >48h list. Returns the reply, or None if not one."""
    m = re.match(r"(?i)^\s*tutup\b(.*)", str(text or ""), re.S)
    if not m:
        return None
    now = now or time.time()
    listed = load().get("ownerList") or []
    if not listed:
        return "Tidak ada daftar Belum dijawab admin yang bisa ditutup."
    rest = m.group(1)
    if re.search(r"(?i)\bsemua\b", rest):
        everyone = load().get("ownerAll") or listed
        try:
            closed = json.loads(_closed_path().read_text())
        except Exception:
            closed = {}
        closed.update({pid: now for pid in everyone})
        tmp = _closed_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(closed))
        tmp.replace(_closed_path())
        return f"Ditutup, tidak ditagih lagi: semua {len(everyone)} poin."
    else:
        picks = sorted({int(n) for n in re.findall(r"\b\d{1,3}\b", rest)})
    bad = [n for n in picks if not 1 <= n <= len(listed)]
    picks = [n for n in picks if 1 <= n <= len(listed)]
    if not picks:
        return f"Tulis nomor dari daftar terakhir (1 sampai {len(listed)}), misalnya TUTUP 1 3, atau TUTUP semua."
    try:
        closed = json.loads(_closed_path().read_text())
    except Exception:
        closed = {}
    for n in picks:
        closed[listed[n - 1]] = now
    tmp = _closed_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(closed))
    tmp.replace(_closed_path())
    out = "Ditutup, tidak ditagih lagi: " + ", ".join(str(n) for n in picks) + "."
    if bad:
        out += " Nomor " + ", ".join(str(n) for n in bad) + " tidak ada di daftar."
    return out


def _points(store, jid=None, status=None):
    return [p for p in (store.get("points") or {}).values()
            if (jid is None or p["jid"] == jid) and (status is None or p["status"] == status)]


def report_status(key, start, now, store):
    """(text for the Drive note's Analisa/Tindakan fields, events signature) for one report."""
    mine = [p for p in _points(store) if key in p.get("reports", [])]
    events = [[p["id"], p["status"], len(p.get("chased") or [])] for p in sorted(mine, key=lambda p: p["id"])]
    if not mine:
        if key in (store.get("extracted") or {}):
            return "Tidak ada poin laporan yang perlu ditagih ke admin", events
        return f"Belum ditagih; ditagih otomatis {next_chase(start.timestamp(), now)} jika belum dijawab", events
    names = lambda ps: ", ".join(p["name"] or p["problem"] for p in ps)  # noqa: E731
    parts = []
    chased = [p for p in mine if p["status"] == "OPEN" and p.get("chased")]
    for at in sorted({p["chased"][-1] for p in chased}):
        parts.append(f"Ditagih ke grup {when(at)}, belum dijawab: {names([p for p in chased if p['chased'][-1] == at])}")
    waiting = [p for p in mine if p["status"] == "OPEN" and not p.get("chased")]
    if waiting:
        parts.append(f"Belum ditagih; ditagih otomatis {next_chase(min(p['since'] for p in waiting), now)} "
                     f"jika belum dijawab: {names(waiting)}")
    done = [p for p in mine if p["status"] == "SELESAI"]
    if done:
        parts.append("Sudah dijawab admin: " + ", ".join(f"{p['name'] or p['problem']} ({when(p['answeredAt'])})" for p in done))
    return ". ".join(parts), events


def report_lines(key, store):
    """One line per point of a report, for the status block appended to its Drive note."""
    out = []
    for p in sorted((p for p in _points(store) if key in p.get("reports", [])), key=lambda p: p["id"]):
        head = f"- {p['name']} - {p['problem']}" if p["name"] else f"- {p['problem']}"
        if p["status"] == "SELESAI":
            out.append(f"{head}: SELESAI, dijawab admin {when(p['answeredAt'])}" + (f" ({p['note']})" if p.get("note") else ""))
        elif p.get("chased"):
            out.append(f"{head}: ditagih ke grup {', '.join(when(t) for t in p['chased'])}, belum dijawab")
        else:
            out.append(f"{head}: belum ditagih")
    return "\n".join(out) or "Tidak ada poin laporan yang perlu ditagih ke admin"


_EXTRACT = """Dari laporan operasional Lorium di grup WhatsApp "{group}" di bawah, daftar poin yang perlu dijawab atau ditindaklanjuti admin cabang: member atau lead yang perlu dihubungi, masalah yang perlu kepastian, pertanyaan untuk admin.
Aturan:
- Hanya poin yang tertulis di laporan. Jangan menambah poin, nama atau fakta.
- Lewati poin yang di laporan sudah tertulis selesai atau beres.
- Lewati catatan tentang Lorium, balasan otomatis, bot, AI atau sistem LRMagent sendiri: itu bukan tugas admin cabang.
- Tanpa nomor telepon, password, atau detail penyakit (tulis "alasan kesehatan").
- name: nama member/lead persis seperti tertulis di laporan, "" kalau poinnya tidak tentang satu orang.
- problem: masalahnya, paling banyak 12 kata.
- need: apa yang harus dijawab admin, paling banyak 12 kata.
- same_as: id dari POIN TERBUKA kalau orang dan masalahnya sama, selain itu "".
- Lewati poin tentang orang dan masalah yang sudah ada di SUDAH DIPUTUSKAN (misalnya pembatalan yang sudah diputuskan hangus): jangan tanyakan reschedule atau refund lagi.
Jawab hanya JSON: {{"points": [{{"name": "", "problem": "", "need": "", "same_as": ""}}]}}, atau {{"points": []}}.

POIN TERBUKA DI GRUP INI:
{open}

SUDAH DIPUTUSKAN DI GRUP INI:
{decided}

LAPORAN ({when} WIB):
{report}"""

_CHECK = """Poin laporan di grup WhatsApp "{group}" yang menunggu jawaban admin, lalu pesan admin di grup itu.
Untuk setiap poin, nilai apakah admin sudah menjawab atau menyelesaikannya: jawaban jelas tentang orang dan masalah itu (sudah dihubungi dan hasilnya, sudah beres, kabar terbaru, atau alasan tidak bisa). Sapaan, "oke", "siap", "akan dicek", "belum ada jawaban", atau "bukan tugas admin" belum dihitung jawaban. Jawaban harus menyebut nama orang atau kode poin itu; pesan tentang orang lain tidak menjawab poin ini.
Jawaban umum untuk semua poin sekaligus ("semua sudah teratasi", "aman semua", "sudah beres semua") tanpa menyebut orang dan hasilnya BUKAN jawaban: answered false, vague true.
Keputusan yang sudah diambil di grup tentang orang itu (misalnya "Ratih K Untar hangus", "refund tidak diberikan", "reschedule ke Sabtu") adalah jawaban: answered true, decision berisi keputusannya (paling banyak 8 kata).
Pesan bertanda [OWNER] atau [MANAGEMENT] berasal dari owner atau manajemen. Keputusan mereka tentang orang itu final: answered true, decision berisi keputusannya, walaupun admin kemudian menulis lain.
Hanya pesan yang waktunya sesudah "sejak" poin itu yang dihitung.
msg: nomor pesan yang menjawab, 0 kalau belum. note: inti jawaban dengan nama admin, paling banyak 15 kata, "" kalau belum. Tanpa nomor telepon.
vague: true kalau admin hanya menjawab umum untuk semua poin. decision: keputusan kalau ada, selain itu "".
Jawab hanya JSON: {{"answers": [{{"id": "F1", "answered": false, "msg": 0, "note": "", "vague": false, "decision": ""}}]}}, satu entri per poin.

POIN:
{points}

PESAN ADMIN:
{messages}"""


def _json(key):
    def parse(text):
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
        items = data[key]
        if not isinstance(items, list):
            raise ValueError(key)
        return [i for i in items if isinstance(i, dict)]
    return parse


def _named_in(name, report):
    """A point's name must appear in the report; the model may not bring in anyone else."""
    words = [w for w in re.findall(r"\w+", name.lower()) if len(w) >= 3]
    return bool(words) and all(w in report.lower() for w in words)


def _same_person(a, b):
    wa = {w for w in re.findall(r"\w+", (a or "").lower()) if len(w) >= 3}
    wb = {w for w in re.findall(r"\w+", (b or "").lower()) if len(w) >= 3}
    return bool(wa) and bool(wb) and (wa <= wb or wb <= wa)


_BLANKET = re.compile(r"(?i)\b(semua|semuanya|all)\b.*\b(sudah|udah|aman|beres|teratasi|selesai|done|clear|oke)\b"
                      r"|\b(sudah|udah)\s+(teratasi|beres|aman|selesai)\s+(semua|semuanya)\b")


# Replies that only promise or report no progress never close a point.
_NOT_RESOLVED = re.compile(
    r"(?i)\b(belum|blm)\s+(ada\s+)?(jawaban|kabar|respon|balasan|info|update|dijawab|dibalas|direspon|dihubungi|dicek|tahu)"
    r"|\b(akan|mau|nanti|segera)\s+(di)?(cek|tanya|tanyakan|konfirmasi|follow\s*up|fu|hubungi)"
    r"|\b(di)?cek\s+dulu|\bbukan\s+(tugas|tanggung\s*jawab|bagian)|\bmasih\s+(menunggu|nunggu|proses|dicek)|\btunggu\s+kabar")


def not_resolved(text):
    return bool(_NOT_RESOLVED.search(text or ""))


def _words(text):
    return {w for w in re.findall(r"\w+", (text or "").lower()) if len(w) >= 3}


def names_point(p, text):
    """True when the answering message is about this point: it names its A-code, or every person in it,
    or for an unnamed point shares a word of five letters or more with the problem."""
    said = _words(text)
    codes = {c.lower() for c in re.findall(r"\b[Aa]\d+\b", f"{p.get('name') or ''} {p.get('problem') or ''}")}
    if codes & said:
        return True
    people = [n for n in re.split(r"\s*(?:,|/|&|\+|\bdan\b)\s*", p.get("name") or "") if n.strip()]
    if people:
        return all(_words(n) & said for n in people)
    return bool({w for w in _words(p.get("problem")) if len(w) >= 5} & said)


def vague_text(points):
    lines = ["Terima kasih. Mohon rincian per poin, supaya bisa dicatat:"]
    for i, p in enumerate(sorted(points, key=lambda p: (p["since"], p["id"])), 1):
        head = f"{p['name']} - {p['problem']}" if p["name"] else p["problem"]
        lines.append(f"{i}. {head}. Perlu: {p['need']}.")
    return "\n".join(lines)


def extract(store, group, key, report, start, now, model=None):
    """New points of one report into the store (or the report added to matching open points)."""
    jid, name = group.get("jid"), group.get("name") or group.get("jid")
    opened = _points(store, jid, "OPEN")
    listing = "\n".join(f"{p['id']} | {p['name'] or '-'} | {p['problem']}" for p in opened) or "(tidak ada)"
    decided = [p for p in _points(store, jid, "SELESAI") if p.get("decision") and (p.get("decidedBy") or now - p["since"] < DECIDED_KEEP)]
    shown = "\n".join(f"{p['name'] or '-'} | {p['problem']} | keputusan: {p['decision']}" for p in decided) or "(tidak ada)"
    items = notes.ask(_EXTRACT.format(group=name, open=listing, decided=shown, when=start.strftime("%H:%M"), report=report["text"][:6000]),
                      model, parse=_json("points"), tag="Followups")
    points = store.setdefault("points", {})
    for item in items:
        same = points.get(str(item.get("same_as") or ""))
        if same and same["jid"] == jid and same["status"] == "OPEN":
            if key not in same["reports"]:
                same["reports"].append(key)
            continue
        who, problem, need = _clean(item.get("name"), 6), _clean(item.get("problem"), 16), _clean(item.get("need"), 16)
        if not problem or (who and not _named_in(who, report["text"])) \
                or not admin_task({"problem": problem, "need": need}):
            continue
        if who and any(_same_person(who, d["name"]) for d in decided):  # already decided in the group: not asked again
            continue
        store["next"] = int(store.get("next") or 0) + 1
        pid = f"F{store['next']}"
        points[pid] = {"id": pid, "jid": jid, "group": name, "report": key, "reports": [key], "since": start.timestamp(),
                       "name": who, "problem": problem, "need": need or "kabar terbaru", "status": "OPEN",
                       "chased": [], "answeredAt": None, "note": "", "checkedUpTo": 0, "created": now}
    store.setdefault("extracted", {})[key] = now


def check(store, group, now, model=None):
    """Mark the open points of a group the admins have answered since their last check; True when any were checked."""
    jid, name = group.get("jid"), group.get("name") or group.get("jid")
    said = sorted((e for e in group.get("entries", []) if e.get("kind") == "member" and e["at"] / 1000 <= now), key=lambda e: e["at"])
    due = [p for p in _points(store, jid, "OPEN")
           if any(e["at"] / 1000 > max(p["since"], p.get("checkedUpTo") or 0) for e in said)]
    if not due:
        return False
    since = min(p["since"] for p in due)
    msgs = [e for e in said if e["at"] / 1000 > since][-80:]
    shown = "\n".join(f"[{i}] [{when(e['at'] / 1000)}] {_role_tag(e)}{e['who']}: {e['text']}" for i, e in enumerate(msgs, 1))
    listing = "\n".join(f"{p['id']} | sejak {when(p['since'])} | {p['name'] or '-'} - {p['problem']} | Perlu: {p['need']}" for p in due)
    answers = notes.ask(_CHECK.format(group=name, points=listing, messages=shown[-8000:]), model, parse=_json("answers"), tag="Followups")
    verdict = {str(a.get("id")): a for a in answers}
    upto = msgs[-1]["at"] / 1000
    vague = []

    def read(p):
        a = verdict.get(p["id"]) or {}
        n = a.get("msg") if isinstance(a.get("msg"), int) else 0
        return a, (msgs[n - 1] if 1 <= n <= len(msgs) else None), _clean(a.get("decision"), 10)

    for p in due:  # final decisions first, so they also close the same person's other points
        a, hit, decision = read(p)
        if p["status"] == "OPEN" and hit is not None and hit.get("role") in ROLES and decision and hit["at"] / 1000 > p["since"] \
                and names_point(p, hit["text"]) and not not_resolved(hit["text"]):
            close_person(store, p, hit, decision, _clean(a.get("note"), 20))
    for p in due:
        if p["status"] != "OPEN":
            continue
        a, hit, decision = read(p)
        # A blanket "semua sudah teratasi" that names nobody is not an answer, whatever the model said.
        blanket = hit is not None and _BLANKET.search(hit["text"] or "") and not decision \
            and not (p["name"] and _same_person(p["name"], hit["text"]))
        # The answer must name this point and settle it; "belum ada jawaban" or "akan dicek" never closes it.
        settled = hit is not None and names_point(p, hit["text"]) and not not_resolved(hit["text"])
        if a.get("answered") is True and hit is not None and hit["at"] / 1000 > p["since"] and not blanket and settled:
            p.update(status="SELESAI", answeredAt=hit["at"] / 1000, note=_clean(a.get("note"), 20))
            if decision:
                p["decision"] = decision
        else:
            # Any blanket message after the report asks for detail on every point still open.
            last = max((e["at"] / 1000 for e in msgs if e["at"] / 1000 > p["since"] and _BLANKET.search(e.get("text") or "")), default=0)
            if a.get("vague") is True:
                last = max(last, hit["at"] / 1000 if hit is not None else upto)
            if last and (p.get("vagueAsked") or 0) < last:
                vague.append(p)
                p["vagueAsked"] = last
        p["checkedUpTo"] = upto
    if vague:
        store.setdefault("vague", {})[jid] = [p["id"] for p in vague]
    return True


ROLES = ("owner", "management")


def _role_tag(e):
    return f"[{e['role'].upper()}] " if e.get("role") in ROLES else ""


def close_person(store, point, hit, decision, note):
    """A final decision by the owner or management: this point and every open point about the same person
    in that group become SELESAI."""
    at = hit["at"] / 1000
    for p in _points(store, point["jid"], "OPEN"):
        if p is point or (point["name"] and _same_person(p["name"], point["name"])):
            p.update(status="SELESAI", answeredAt=at, note=note, decision=decision, decidedBy=hit["role"])
        p["checkedUpTo"] = max(p.get("checkedUpTo") or 0, at)


def chase_text(points):
    lines = [HEADER]
    for i, p in enumerate(sorted(points, key=lambda p: (p["since"], p["id"])), 1):
        head = f"{p['name']} - {p['problem']}" if p["name"] else p["problem"]
        lines.append(f"{i}. {head} (sejak {when(p['since'])}). Perlu: {p['need']}.")
    return "\n".join(lines)


def owner_order(points):
    return sorted(points, key=lambda p: (p["group"], p["since"]))


OWNER_PER_GROUP = 3


def owner_shown(points):
    """The points listed by number: the oldest few per group; the rest are only counted."""
    by_group = {}
    for p in owner_order(points):
        by_group.setdefault(p["group"], []).append(p)
    return [p for ps in by_group.values() for p in ps[:OWNER_PER_GROUP]]


def owner_text(points):
    by_group = {}
    for p in owner_order(points):
        by_group.setdefault(p["group"], []).append(p)
    lines = [f"Belum dijawab admin lebih dari 2 hari: {len(points)} poin di {len(by_group)} grup", ""]
    i = 0
    for group, ps in by_group.items():
        lines.append(f"{alert.group_name(group)} ({len(ps)})")
        for p in ps[:OWNER_PER_GROUP]:
            i += 1
            who = f"{p['name']}: {p['problem']}" if p["name"] else p["problem"]
            lines.append(f"{i}. {' '.join(who.split()[:10])}")
        if len(ps) > OWNER_PER_GROUP:
            lines.append(f"+{len(ps) - OWNER_PER_GROUP} poin lain, sudah ditagih ke grup")
        lines.append("")
    lines.append("Balas TUTUP 1 3 untuk menutup nomor tertentu, atau TUTUP semua.")
    return "\n".join(lines)


def gateway(path, body):
    from config import conf
    req = urllib.request.Request(notes.GATEWAY + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + str(conf().get("external_api_token") or ""),
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def run_once(journal=None, send=None, model=None, now=None, store=None, persist=None):
    """One round; returns what was sent as [(where, text)]. Arguments other than now are for tests."""
    now = now or time.time()
    send = send or gateway
    if store is None:
        store = load()
        persist = persist or save
    persist = persist or (lambda s: None)
    _apply_closed(store, now)
    for p in _points(store, status="OPEN"):
        if not admin_task(p):  # points read before this rule existed
            p.update(status="SELESAI", answeredAt=now, note="bukan tugas admin")
    if journal is None:
        from config import conf
        req = urllib.request.Request(f"{notes.GATEWAY}/whatsapp/internal/journal?hours=72",
                                     headers={"Authorization": "Bearer " + str(conf().get("external_api_token") or "")})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                journal = json.loads(r.read()).get("groups") or []
        except Exception as e:  # noqa: BLE001 - nothing is chased without the latest admin messages
            logger.warning(f"[Followups] journal not read: {type(e).__name__}")
            alert.report("followups:journal", "Catatan grup WhatsApp untuk tagihan poin laporan tidak terbaca", retrying=True, now=now)
            return []
    alert.resolved("followups:journal", now)
    sent, failed = [], None
    groups = [g for g in journal if notes.wanted(g.get("name") or g.get("jid"))]
    names = {g.get("jid"): g.get("name") for g in journal if g.get("name") and "@" not in str(g.get("name"))}
    for p in (store.get("points") or {}).values():  # a point read before its group's name was known
        if names.get(p.get("jid")) and "@" in str(p.get("group")):
            p["group"] = names[p["jid"]]
    for group in groups:
        for report, start, _after in notes.cases(group):
            key = f"{group.get('jid')}|{start.isoformat()}"
            if key in (store.get("extracted") or {}) or now < start.timestamp() + EXTRACT_AFTER:
                continue
            try:
                extract(store, group, key, report, start, now, model)
            except notes.ModelError as e:
                failed = (group, f"Poin laporan grup {alert.group_name(group.get('name'))} ({start:%H:%M}) tidak bisa dibaca", e)
                break
        if failed:
            break
        try:
            check(store, group, now, model)
        except notes.ModelError as e:
            failed = (group, f"Jawaban admin grup {alert.group_name(group.get('name'))} tidak bisa diperiksa", e)
            break
        alert.resolved(f"followups:model:{group.get('jid')}", now)
    store["points"] = {k: p for k, p in (store.get("points") or {}).items() if now - p["since"] < KEEP}
    store["extracted"] = {k: t for k, t in (store.get("extracted") or {}).items() if now - t < KEEP}
    if failed:
        reason, action = alert.model_problem(failed[2])
        alert.report(f"followups:model:{failed[0].get('jid')}", f"{failed[1]}: {reason}; tagihan ke grup menunggu",
                     action, retrying=True, now=now)
    persist(store)

    t = datetime.datetime.fromtimestamp(now, WIB)
    today = t.date().isoformat()
    for jid, ids in list((store.get("vague") or {}).items()):
        asked = [store["points"][i] for i in ids if i in store.get("points", {}) and store["points"][i]["status"] == "OPEN"]
        if asked:
            text = vague_text(asked)
            try:
                if TEST_MODE:
                    text = f"[TES - seharusnya ke grup {asked[0]['group']}]\n{text}"
                    send("/whatsapp/internal/notify-owner", {"agentId": AGENT, "text": text})
                    sent.append(("owner", text))
                else:
                    send("/whatsapp/internal/send", {"agentId": AGENT, "chat": jid, "text": text})
                    sent.append((jid, text))
            except Exception as e:  # noqa: BLE001 - asked again with the next chase instead
                logger.warning(f"[Followups] detail request to {jid} not sent: {type(e).__name__}")
        store["vague"].pop(jid, None)
    persist(store)
    if failed or store.get("chaseDay") == today or not (CHASE_HOUR <= t.hour < CHASE_UNTIL):
        return sent
    done = store.setdefault("chasedGroups", {}).setdefault(today, [])
    for jid in sorted({p["jid"] for p in _points(store, status="OPEN")}):
        due = [p for p in _points(store, jid, "OPEN") if chase_due(p, now)]
        if not due or jid in done:
            continue
        text = chase_text(due)
        try:
            if TEST_MODE:
                text = f"[TES - seharusnya ke grup {due[0]['group']}]\n{text}"
                send("/whatsapp/internal/notify-owner", {"agentId": AGENT, "text": text})
                sent.append(("owner", text))
            else:
                send("/whatsapp/internal/send", {"agentId": AGENT, "chat": jid, "text": text})
                sent.append((jid, text))
                for p in due:
                    p.setdefault("chased", []).append(now)
        except Exception as e:  # noqa: BLE001 - the other groups still go; this one is tried again next round
            logger.warning(f"[Followups] chase to {jid} not sent: {type(e).__name__}")
            alert.report(f"followups:send:{jid}", f"Tagihan poin laporan ke grup {alert.group_name(due[0]['group'])} gagal terkirim",
                         retrying=True, now=now)
            persist(store)
            return sent
        alert.resolved(f"followups:send:{jid}", now)
        done.append(jid)
        persist(store)  # saved per group, so a restart never sends the same chase twice
    if store.get("ownerDay") != today:
        late = [p for p in _points(store, status="OPEN") if now - p["since"] >= OWNER_AFTER]
        if late:
            text = owner_text(late)
            try:
                send("/whatsapp/internal/notify-owner", {"agentId": AGENT, "text": text})
                sent.append(("owner", text))
                store["ownerList"] = [p["id"] for p in owner_shown(late)]
                store["ownerAll"] = [p["id"] for p in late]
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[Followups] owner list not sent: {type(e).__name__}")
                return sent
        store["ownerDay"] = today
    store["chaseDay"] = today
    store["chasedGroups"] = {d: v for d, v in store["chasedGroups"].items() if d >= _day(now - 3 * 86400)}
    persist(store)
    return sent


def _loop():
    while True:
        try:
            out = run_once()
            if out:
                logger.info(f"[Followups] sent {len(out)} message(s)")
        except Exception as e:  # noqa: BLE001 - journal or disk trouble: try again next round
            logger.warning(f"[Followups] round failed: {type(e).__name__}: {str(e)[:160]}")
        time.sleep(EVERY)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, name="lrm-followups", daemon=True).start()
    logger.info(f"[Followups] on for groups: {', '.join(notes.GROUPS)}" + (" (test mode: chases go to the owner)" if TEST_MODE else ""))
