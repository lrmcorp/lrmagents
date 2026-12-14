"""Lorium's analysis of the admins' replies to the operational reports, saved to Google Drive.

The WhatsApp gateway notes what happens in Lorium's groups (Lorium's scheduled posts, members'
messages, Lorium's answers; display names only). Every few minutes this reads that journal, and for
each report posted at a report hour (10:00, 15:00, 20:00 WIB) writes one text file per report per
group into the owner's Drive folder: created within 30 minutes of the report, then extended below
when admins or Lorium write again. Lorium's own behaviour in the groups does not change.

Drive is written with the separate Drive sign-in on the Connections page (the folder owner's account;
folder LRMAGENT_DRIVE_FOLDER), or else through an Apps Script web app run by that account
(LRMAGENT_DRIVE_WEBAPP_URL, secret LRMAGENT_DRIVE_SECRET). LRMAGENT_DRIVE_GROUPS limits it to groups whose name
contains one of the comma-separated words ("all" for every group of Lorium's).
"""
import datetime
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from common.log import logger

WEBAPP = os.environ.get("LRMAGENT_DRIVE_WEBAPP_URL", "").strip()
SECRET = os.environ.get("LRMAGENT_DRIVE_SECRET", "").strip()
FOLDER = os.environ.get("LRMAGENT_DRIVE_FOLDER", "18ZtqKQ3WzE_OXoZsr3ZXnAfvulbb3zzC").strip()
GROUPS = [g.strip().lower() for g in os.environ.get("LRMAGENT_DRIVE_GROUPS", "all").split(",") if g.strip()]
SLOTS = [int(h) for h in os.environ.get("LRMAGENT_REPORT_HOURS", "10,15,20").split(",") if h.strip().isdigit()]
GATEWAY = os.environ.get("LRMAGENT_GATEWAY_URL", "http://whatsapp-gateway:8080").rstrip("/")
MODEL = os.environ.get("LRMAGENT_DRIVE_MODEL", "deepseek-flash")  # DeepSeek V4 Flash
# Tried in turn when a model fails or answers empty (its thinking can use up a small token budget).
FALLBACKS = [m.strip() for m in os.environ.get("LRMAGENT_DRIVE_FALLBACK", "deepseek-v4-pro").split(",") if m.strip()]
MAX_TOKENS = int(os.environ.get("LRMAGENT_DRIVE_MAX_TOKENS", "8000") or 8000)
# One retry on the same model when thinking used up the budget before any answer.
RETRY_TOKENS = int(os.environ.get("LRMAGENT_DRIVE_RETRY_TOKENS", "24000") or 24000)
FIRST_WRITE_AFTER = 20 * 60   # the file exists by report + 30 min (checked every 5)
FOLLOW_FOR = 6 * 3600         # replies counted for this long after a report (or until the next one)
EVERY = 300
WIB = datetime.timezone(datetime.timedelta(hours=7))

CHASE_HEADER = "Mohon update poin laporan yang belum dijawab:"  # first line of lrm_followups' group message

_PHONE = re.compile(r"\+?\d[\d\s().-]{8,}\d")
_SECRETISH = re.compile(r"\b(?=[A-Za-z0-9_\-]{24,}\b)(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{24,}\b")
_PASSWORD = re.compile(r"(?i)\b(password|passwd|pwd|kata sandi|sandi|token|otp|pin)\b\s*[:=]?\s*[^\s,;]+")


def scrub(text):
    """No phone numbers, passwords, tokens or long secret-like strings in a Drive file."""
    text = _SECRETISH.sub("[disembunyikan]", str(text or ""))
    text = _PASSWORD.sub(lambda m: f"{m.group(1)}: [disembunyikan]", text)
    return _PHONE.sub("[nomor]", text)


def wanted(group_name):
    name = (group_name or "").lower()
    return "all" in GROUPS or any(g in name for g in GROUPS)


def slot_of(at):
    """The report hour a post belongs to ("1000"), or None for posts outside the report hours."""
    t = datetime.datetime.fromtimestamp(at / 1000, WIB)
    for h in SLOTS:
        start = t.replace(hour=h, minute=0, second=0, microsecond=0)
        if start - datetime.timedelta(minutes=5) <= t <= start + datetime.timedelta(minutes=45):
            return start
    return None


def cases(group):
    """Each report in a group with what followed it: [(report, start, entries_after)]."""
    # Lorium's own chase of open points is an action in the group, not part of a report.
    entries = sorted(({**e, "kind": "reply"} if e.get("kind") == "report" and str(e.get("text", "")).startswith(CHASE_HEADER) else e
                      for e in group["entries"]), key=lambda e: e["at"])
    reports = [e for e in entries if e.get("kind") == "report" and slot_of(e["at"])]
    # Several posts in one slot (a long report sent in parts) are one report.
    merged = []
    for r in reports:
        start = slot_of(r["at"])
        if merged and merged[-1][1] == start:
            merged[-1][0]["text"] += "\n" + r["text"]
            merged[-1][0]["last"] = r["at"]
        else:
            merged.append(({**r, "last": r["at"]}, start))
    out = []
    for i, (report, start) in enumerate(merged):
        until = merged[i + 1][0]["at"] if i + 1 < len(merged) else report["at"] + FOLLOW_FOR * 1000
        after = [e for e in entries if report["last"] < e["at"] < until and e.get("kind") in ("member", "reply")]
        out.append((report, start, after))
    return out


def _line(e):
    at = datetime.datetime.fromtimestamp(e["at"] / 1000, WIB).strftime("%H:%M")
    return f"[{at}] {e['who']}: {e['text']}"


_PROMPT = """Kamu menulis catatan arsip untuk owner tentang satu laporan operasional di grup WhatsApp "{group}" dan balasan admin atasnya.
Tulis HANYA isi di bawah ini, bahasa Indonesia, singkat dan faktual, tanpa markdown, tanpa kalimat pembuka atau penutup.
Jangan tulis nomor telepon, password, token, atau data kesehatan (sebut "alasan kesehatan" saja, tanpa detail penyakit).
"Balasan admin" = pesan orang selain Lorium; satu baris per balasan: nama, jam, inti balasan.
"Analisa Lorium" dan "Tindakan/keputusan" diambil dari pesan Lorium setelah laporan; kalau Lorium belum menulis apa pun, salin STATUS TAGIHAN di bawah apa adanya. Jangan pernah menulis "Belum ada" di dua bagian itu.
"Hal yang belum terjawab admin": poin di laporan atau pertanyaan Lorium yang belum dijawab; "Tidak ada" kalau semua sudah.
{form}

LAPORAN (dikirim Lorium {when} WIB):
{report}

PESAN SETELAH LAPORAN:
{after}

STATUS TAGIHAN (poin laporan yang ditagih otomatis ke grup):
{chase}"""

_FULL = """Grup: {group}
Cabang: (nama cabang/bisnis dari nama grup atau isi laporan)
Jam laporan: {when}
Ringkasan laporan: (3-5 baris)
Balasan admin:
Analisa Lorium:
Tindakan/keputusan yang dikirim Lorium ke grup:
Hal yang belum terjawab admin:"""

_NO_CHASE = "Belum ditagih; ditagih otomatis besok 10:00 jika belum dijawab"

_UPDATE = """Ini TAMBAHAN untuk catatan yang sudah ada: tulis hanya bagian ini, tentang pesan baru di bawah saja.
Balasan admin:
Analisa Lorium:
Tindakan/keputusan yang dikirim Lorium ke grup:
Hal yang belum terjawab admin:"""


class ModelError(RuntimeError):
    """Every model failed; the message is one plain line for the owner."""


def ask(prompt, post=None, parse=None, tag="DriveNotes"):
    """The model's answer (passed through parse when given), trying the fallbacks in turn; raises ModelError."""
    from config import conf
    why = "model tidak bisa dihubungi"
    attempts = []
    for model in [MODEL] + [m for m in FALLBACKS if m != MODEL]:
        attempts += [(model, MAX_TOKENS), (model, RETRY_TOKENS)] if RETRY_TOKENS > MAX_TOKENS else [(model, MAX_TOKENS)]
    skip = set()
    for model, budget in attempts:
        if model in skip:
            continue
        body = {"model": model, "max_tokens": budget, "temperature": 0.2, "messages": [{"role": "user", "content": prompt}]}
        try:
            if post is None:
                key = conf().get("deepseek_api_key")
                if not key:
                    raise RuntimeError("kunci DeepSeek belum diisi")
                base = (conf().get("deepseek_api_base") or "https://api.deepseek.com/v1").rstrip("/")
                req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                             headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=300) as r:
                    reply = json.loads(r.read())
            else:
                reply = post(body)
            choice = reply["choices"][0]
            text = str(choice["message"].get("content") or "").strip()
            text = re.sub(r"```[a-z]*\n?|```", "", text).replace("**", "").strip()
            if not text or (parse is None and text.startswith("{")):
                ran_out = choice.get("finish_reason") == "length"
                if not ran_out or budget >= RETRY_TOKENS:
                    skip.add(model)
                raise RuntimeError("jawaban model kosong" + (" (batas token habis untuk berpikir)" if ran_out else ""))
            if parse is None:
                return text
            try:
                return parse(text)
            except Exception:
                raise RuntimeError("jawaban model bukan JSON yang benar")
        except urllib.error.HTTPError as e:
            skip.add(model)
            why = "saldo model habis" if e.code == 402 else f"model menolak (HTTP {e.code})"
        except Exception as e:  # noqa: BLE001 - written as one plain line, never the raw error
            why = "model tidak menjawab tepat waktu" if "timed out" in str(e).lower() else (
                str(e)[:80] if isinstance(e, RuntimeError) else "model tidak bisa dihubungi")
            if "batas token" not in why:
                skip.add(model)
        logger.warning(f"[{tag}] {model} ({budget} token): {why}")
    raise ModelError(why)


_LORIUM_FIELDS = ("Analisa Lorium:", "Tindakan/keputusan yang dikirim Lorium ke grup:")


def fill_lorium_fields(text, chase):
    """Analisa Lorium and Tindakan never read "Belum ada": an empty or "Belum ada" value becomes the chase status."""
    if not chase:
        return text
    lines, out, i = text.split("\n"), [], 0
    while i < len(lines):
        line = lines[i]
        label = next((f for f in _LORIUM_FIELDS if line.strip().startswith(f)), None)
        if label is None:
            out.append(line)
            i += 1
            continue
        value = line.strip()[len(label):].strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if not value and re.match(r"(?i)^[-\s]*belum ada\b", nxt):
            value, i = nxt, i + 1
        if not value or value in ("-", "Belum ada", "Belum ada.") or re.match(r"(?i)^[-\s]*belum ada\b", value):
            value = chase
        out.append(f"{label} {value}")
        i += 1
    return "\n".join(out)


def compose(group, report, start, after, update=False, post=None, chase=""):
    """The file text (or the update section), or one line "Analisa gagal: ..." when the model fails.

    chase: what the follow-ups did about this report's open points, used when Lorium wrote nothing.
    """
    when = start.strftime("%H:%M")
    form = _UPDATE if update else _FULL.format(group=group, when=when)
    prompt = _PROMPT.format(group=group, when=when, form=form, report=report["text"][:6000],
                            after="\n".join(_line(e) for e in after)[:8000] or "(belum ada)",
                            chase=chase or _NO_CHASE)
    alert = sysalert()
    try:
        text = scrub(fill_lorium_fields(ask(prompt, post), chase or _NO_CHASE))
    except ModelError as e:
        why = str(e)
    else:
        alert.resolved(f"drive-notes:model:{group}")
        return text
    reason, action = alert.model_problem(why)
    alert.report(f"drive-notes:model:{group}", f"Analisa laporan grup {alert.group_name(group)} ({when}) gagal: {reason}",
                 action, retrying=True)
    return f"Analisa gagal: {why}"


def sysalert():
    try:
        from agent import lrm_sysalert
    except ImportError:
        import lrm_sysalert
    return lrm_sysalert


def file_name(start, group):
    safe = re.sub(r'[\\/:*?"<>|]+', " ", group).strip()
    return f"{start:%Y-%m-%d %H%M} - {safe}"


def _signed_in():
    try:
        from agent import lrm_google
        return lrm_google.drive_connected()
    except Exception:
        return False


def ready():
    return _signed_in() or bool(WEBAPP and SECRET)


def drive_write(name, content, file_id="", post=None):
    payload = {"secret": SECRET, "action": "write", "name": name, "content": content, "fileId": file_id}
    if post is not None:
        return post(payload)
    if _signed_in():
        from agent import lrm_google
        return {"ok": True, "fileId": lrm_google.drive_upload(name, content, FOLDER, file_id)}
    req = urllib.request.Request(WEBAPP, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:  # Apps Script answers through a redirect, which urllib follows
        out = json.loads(r.read())
    if not out.get("ok"):
        raise RuntimeError(out.get("error") or "Drive refused the file")
    return out


# State: report key -> {fileId, name, seen (number of entries written), content}
def _state_path():
    from config import get_data_root
    return Path(get_data_root()) / "lrm_drive_notes.json"


def _load():
    try:
        return json.loads(_state_path().read_text())
    except Exception:
        return {}


def _save(state):
    cutoff = time.time() - 4 * 86400
    state = {k: v for k, v in state.items() if v.get("at", 0) > cutoff}
    tmp = _state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(_state_path())


def _followups():
    try:
        from agent import lrm_followups
    except ImportError:
        import lrm_followups
    return lrm_followups


def _chase(key, start, now, store):
    """(status text for Analisa/Tindakan, events signature) from the follow-up store; never fails."""
    try:
        return _followups().report_status(key, start, now, store)
    except Exception as e:  # noqa: BLE001 - the file is still written, with the generic line
        logger.warning(f"[DriveNotes] follow-up status not read: {type(e).__name__}")
        return _NO_CHASE, []


def run_once(journal=None, write=None, model=None, now=None, state=None, followups=None):
    """One pass; returns the names written. journal/write/model/now/state/followups are for tests."""
    now = now or time.time()
    if followups is None:
        try:
            followups = _followups().load()
        except Exception:  # noqa: BLE001
            followups = {}
    if journal is None:
        from config import conf
        req = urllib.request.Request(f"{GATEWAY}/whatsapp/internal/journal?hours=36",
                                     headers={"Authorization": "Bearer " + str(conf().get("external_api_token") or "")})
        with urllib.request.urlopen(req, timeout=30) as r:
            journal = json.loads(r.read()).get("groups") or []
    keep = state is None
    state = _load() if state is None else state
    written = []
    for group in journal:
        name = group.get("name") or group.get("jid")
        if not wanted(name):
            continue
        for report, start, after in cases(group):
            key = f"{group.get('jid')}|{start.isoformat()}"
            rec = state.get(key)
            if rec is None:
                if now - report["at"] / 1000 < FIRST_WRITE_AFTER and not any(e["kind"] == "reply" for e in after):
                    continue  # give the admins and Lorium a moment; written by report + 30 min at the latest
                if now - report["at"] / 1000 > FOLLOW_FOR + 3600:
                    continue  # an old report seen for the first time (e.g. after a restart): leave it
                chase, events = _chase(key, start, now, followups)
                content = compose(name, report, start, after, post=model, chase=chase)
                fname = file_name(start, name)
                out = drive_write(fname, content, post=write)
                state[key] = {"fileId": out.get("fileId", ""), "name": fname, "seen": len(after), "content": content, "at": now,
                              "fu": events}
                written.append(fname)
            elif rec.get("content", "").startswith("Analisa gagal") and now - report["at"] / 1000 <= FOLLOW_FOR + 3600:
                chase, events = _chase(key, start, now, followups)
                content = compose(name, report, start, after, post=model, chase=chase)
                if not content.startswith("Analisa gagal"):
                    drive_write(rec["name"], content, rec.get("fileId", ""), post=write)
                    rec.update(seen=len(after), content=content, at=now, fu=events)
                    written.append(rec["name"])
            elif len(after) > rec["seen"]:
                new = after[rec["seen"]:]
                section = compose(name, report, start, new, update=True, post=model, chase=_chase(key, start, now, followups)[0])
                stamp = datetime.datetime.fromtimestamp(new[-1]["at"] / 1000, WIB).strftime("%H:%M")
                content = f"{rec['content']}\n\n--- Tambahan {stamp} WIB ---\n{section}"
                drive_write(rec["name"], content, rec.get("fileId", ""), post=write)
                rec.update(seen=len(after), content=content, at=now)
                written.append(rec["name"])
    # A point chased or answered since the file was last written: appended without asking the model,
    # also for reports older than the journal window.
    for key, rec in state.items():
        if rec.get("content", "").startswith("Analisa gagal") or "|" not in key:
            continue
        try:
            start = datetime.datetime.fromisoformat(key.split("|", 1)[1])
        except ValueError:
            continue
        chase, events = _chase(key, start, now, followups)
        if events and events != rec.get("fu") and any(e[1] != "OPEN" or e[2] for e in events):
            stamp = datetime.datetime.fromtimestamp(now, WIB).strftime("%d/%m %H:%M")
            content = f"{rec['content']}\n\n--- Status tagihan {stamp} WIB ---\n{_followups().report_lines(key, store=followups)}"
            drive_write(rec["name"], content, rec.get("fileId", ""), post=write)
            rec.update(content=content, at=now, fu=events)
            if rec["name"] not in written:
                written.append(rec["name"])
    if keep:
        _save(state)
    return written


def _loop():
    while True:
        if not ready():
            time.sleep(EVERY)
            continue
        try:
            done = run_once()
            if done:
                logger.info(f"[DriveNotes] wrote {len(done)} file(s): {', '.join(done)}")
            sysalert().resolved("drive-notes:round")
        except Exception as e:  # noqa: BLE001 - try again next round
            logger.warning(f"[DriveNotes] round failed: {type(e).__name__}: {str(e)[:160]}")
            sysalert().report("drive-notes:round", "Catatan laporan grup belum bisa ditulis ke Drive", retrying=True)
        time.sleep(EVERY)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, name="lrm-drive-notes", daemon=True).start()
    logger.info(f"[DriveNotes] on for groups: {', '.join(GROUPS)}")
