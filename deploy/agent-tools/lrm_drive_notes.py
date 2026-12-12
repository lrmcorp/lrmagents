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
MAX_TOKENS = int(os.environ.get("LRMAGENT_DRIVE_MAX_TOKENS", "4000") or 4000)
FIRST_WRITE_AFTER = 20 * 60   # the file exists by report + 30 min (checked every 5)
FOLLOW_FOR = 6 * 3600         # replies counted for this long after a report (or until the next one)
EVERY = 300
WIB = datetime.timezone(datetime.timedelta(hours=7))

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
    entries = sorted(group["entries"], key=lambda e: e["at"])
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
"Analisa Lorium" dan "Tindakan/keputusan" diambil dari pesan Lorium setelah laporan; kalau Lorium belum menjawab, tulis "Belum ada".
"Hal yang belum terjawab admin": poin di laporan atau pertanyaan Lorium yang belum dijawab; "Tidak ada" kalau semua sudah.
{form}

LAPORAN (dikirim Lorium {when} WIB):
{report}

PESAN SETELAH LAPORAN:
{after}"""

_FULL = """Grup: {group}
Cabang: (nama cabang/bisnis dari nama grup atau isi laporan)
Jam laporan: {when}
Ringkasan laporan: (3-5 baris)
Balasan admin:
Analisa Lorium:
Tindakan/keputusan yang dikirim Lorium ke grup:
Hal yang belum terjawab admin:"""

_UPDATE = """Ini TAMBAHAN untuk catatan yang sudah ada: tulis hanya bagian ini, tentang pesan baru di bawah saja.
Balasan admin:
Analisa Lorium:
Tindakan/keputusan yang dikirim Lorium ke grup:
Hal yang belum terjawab admin:"""


def compose(group, report, start, after, update=False, post=None):
    """The file text (or the update section), or one line "Analisa gagal: ..." when the model fails."""
    from config import conf
    when = start.strftime("%H:%M")
    form = _UPDATE if update else _FULL.format(group=group, when=when)
    prompt = _PROMPT.format(group=group, when=when, form=form, report=report["text"][:6000],
                            after="\n".join(_line(e) for e in after)[:8000] or "(belum ada)")
    why = "model tidak bisa dihubungi"
    for model in [MODEL] + [m for m in FALLBACKS if m != MODEL]:
        body = {"model": model, "max_tokens": MAX_TOKENS, "temperature": 0.2, "messages": [{"role": "user", "content": prompt}]}
        try:
            if post is None:
                key = conf().get("deepseek_api_key")
                if not key:
                    raise RuntimeError("kunci DeepSeek belum diisi")
                base = (conf().get("deepseek_api_base") or "https://api.deepseek.com/v1").rstrip("/")
                req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                             headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    reply = json.loads(r.read())
            else:
                reply = post(body)
            choice = reply["choices"][0]
            text = str(choice["message"].get("content") or "").strip()
            text = re.sub(r"```[a-z]*\n?|```", "", text).replace("**", "").strip()
            if not text or text.startswith("{"):
                raise RuntimeError("jawaban model kosong" + (" (batas token habis untuk berpikir)" if choice.get("finish_reason") == "length" else ""))
            return scrub(text)
        except urllib.error.HTTPError as e:
            why = "saldo model habis" if e.code == 402 else f"model menolak (HTTP {e.code})"
        except Exception as e:  # noqa: BLE001 - written as one plain line, never the raw error
            why = "model tidak menjawab tepat waktu" if "timed out" in str(e).lower() else (
                str(e)[:80] if isinstance(e, RuntimeError) else "model tidak bisa dihubungi")
        logger.warning(f"[DriveNotes] {model}: {why}")
    _tell_owner(f"Analisa laporan grup {group} ({when}) gagal: {why}. Saya coba lagi otomatis di putaran berikutnya.")
    return f"Analisa gagal: {why}"


_last_told = {"at": 0}


def _tell_owner(text):
    """A failed analysis goes to the owner's own chat only (never a group), at most once an hour."""
    if time.time() - _last_told["at"] < 3600:
        return
    _last_told["at"] = time.time()
    try:
        from agent import lrm_activity
        lrm_activity._notify_owner("default", "\u26a0\ufe0f " + text)
    except Exception:
        pass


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


def run_once(journal=None, write=None, model=None, now=None, state=None):
    """One pass; returns the names written. journal/write/model/now/state are for tests."""
    now = now or time.time()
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
                content = compose(name, report, start, after, post=model)
                fname = file_name(start, name)
                out = drive_write(fname, content, post=write)
                state[key] = {"fileId": out.get("fileId", ""), "name": fname, "seen": len(after), "content": content, "at": now}
                written.append(fname)
            elif rec.get("content", "").startswith("Analisa gagal") and now - report["at"] / 1000 <= FOLLOW_FOR + 3600:
                content = compose(name, report, start, after, post=model)
                if not content.startswith("Analisa gagal"):
                    drive_write(rec["name"], content, rec.get("fileId", ""), post=write)
                    rec.update(seen=len(after), content=content, at=now)
                    written.append(rec["name"])
            elif len(after) > rec["seen"]:
                new = after[rec["seen"]:]
                section = compose(name, report, start, new, update=True, post=model)
                stamp = datetime.datetime.fromtimestamp(new[-1]["at"] / 1000, WIB).strftime("%H:%M")
                content = f"{rec['content']}\n\n--- Tambahan {stamp} WIB ---\n{section}"
                drive_write(rec["name"], content, rec.get("fileId", ""), post=write)
                rec.update(seen=len(after), content=content, at=now)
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
        except Exception as e:  # noqa: BLE001 - try again next round
            logger.warning(f"[DriveNotes] round failed: {type(e).__name__}: {str(e)[:160]}")
        time.sleep(EVERY)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, name="lrm-drive-notes", daemon=True).start()
    logger.info(f"[DriveNotes] on for groups: {', '.join(GROUPS)}")
