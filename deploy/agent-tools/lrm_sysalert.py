"""Technical problems for the owner, held back until they matter.

A problem that recovers by itself is not sent when it happens. report() records it in lrm_sysalert.json
under the data root; if the same key is still reported 2 hours after it was first seen, the owner gets one
line (once per problem per day). At 08:00 WIB one "Status sistem" message lists what was reported in the
last 24 hours and is still unresolved; nothing is sent when all is well. resolved() clears a problem.
Owner text is plain Indonesian with group names, never JIDs or raw errors.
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

AGENT = "default"
ESCALATE_AFTER = 2 * 3600
DIGEST_HOUR = 8
DIGEST_UNTIL = 12      # a digest missed by a restart still goes out before noon, never later that day
WINDOW = 24 * 3600
KEEP = 7 * 86400
EVERY = 60
WIB = datetime.timezone(datetime.timedelta(hours=7))
MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
NO_NAME = "grup tanpa nama"
GATEWAY = os.environ.get("WHATSAPP_GATEWAY_URL", "http://whatsapp-gateway:8080").rstrip("/")

_lock = threading.RLock()
STATE_FILE = None  # tests point this at a temp file
_JID = re.compile(r"[\w.+-]+@(g\.us|s\.whatsapp\.net|lid|broadcast)\b")


def _path():
    if STATE_FILE:
        return Path(STATE_FILE)
    from config import get_data_root
    return Path(get_data_root()) / "lrm_sysalert.json"


def load():
    try:
        return json.loads(_path().read_text())
    except Exception:
        return {}


def save(state):
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(_path())


def _post(text):
    from config import conf
    req = urllib.request.Request(f"{GATEWAY}/whatsapp/internal/notify-owner", method="POST",
                                 data=json.dumps({"agentId": AGENT, "text": text}).encode(),
                                 headers={"Authorization": "Bearer " + str(conf().get("external_api_token") or ""),
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()


def _send_async(text):
    def run():
        try:
            _post(text)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[SysAlert] owner not told: {type(e).__name__}")
    threading.Thread(target=run, daemon=True).start()


send = _send_async  # tests replace this


def group_name(name):
    """The group's name for owner text; a JID or nothing becomes "grup tanpa nama"."""
    name = str(name or "").strip()
    return NO_NAME if not name or "@" in name else name


def model_problem(why):
    """(reason, action) in plain Indonesian for a model failure message."""
    low = str(why or "").lower()
    if any(w in low for w in ("saldo", "credit", "402", "balance", "quota")):
        return "saldo model habis", "isi saldo model"
    if "kunci" in low or "api key" in low:
        return "kunci model belum diisi", "isi kunci model di console"
    return "model tidak menjawab", None


def _clean(text):
    text = re.sub(r"\s+", " ", _JID.sub(NO_NAME, str(text or ""))).strip().rstrip(".")
    return re.sub(r"(?i)\bgrup grup tanpa nama", NO_NAME, text)


def _when(ts):
    t = datetime.datetime.fromtimestamp(ts, WIB)
    return f"{t.day} {MONTHS[t.month - 1]} {t:%H:%M}"


def _day(ts):
    return datetime.datetime.fromtimestamp(ts, WIB).date().isoformat()


def line(item):
    count = f" {item['count']}x" if item.get("tally") and item.get("count", 1) > 1 else ""
    tail = f" Perlu: {item['action']}." if item.get("action") else (" Sudah dicoba ulang otomatis." if item.get("retrying") else "")
    return f"{item['text']}{count} sejak {_when(item['first'])}.{tail}"


def report(key, text, action=None, retrying=False, tally=False, now=None):
    """A problem happened. Sends one line only when it is still happening 2 hours after it was first seen."""
    now = now or time.time()
    out = None
    try:
        with _lock:
            state = load()
            items = state.setdefault("items", {})
            item = items.get(key)
            if item is None or item.get("resolved"):
                item = {"first": now, "count": 0, "escalated": (item or {}).get("escalated")}
                items[key] = item
            item.update(text=_clean(text), action=_clean(action) or None, retrying=bool(retrying), tally=bool(tally),
                        last=now, count=item.get("count", 0) + 1, resolved=None)
            if now - item["first"] >= ESCALATE_AFTER and item.get("escalated") != _day(now):
                item["escalated"] = _day(now)
                out = "Masalah sistem: " + line(item)
            save(state)
    except Exception as e:  # noqa: BLE001 - an alert never breaks the caller
        logger.warning(f"[SysAlert] not recorded: {type(e).__name__}")
        return
    logger.warning(f"[SysAlert] {key}: {text}")
    if out:
        send(out)


def resolved(key, now=None):
    """The thing works again: it drops out of the digest and a new failure starts a new 2-hour wait."""
    now = now or time.time()
    try:
        with _lock:
            state = load()
            item = (state.get("items") or {}).get(key)
            if item and not item.get("resolved"):
                item["resolved"] = now
                save(state)
                logger.info(f"[SysAlert] {key}: resolved")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[SysAlert] not resolved: {type(e).__name__}")


def digest_text(state, now):
    open_ = sorted((i for i in (state.get("items") or {}).values() if not i.get("resolved") and now - i["last"] < WINDOW),
                   key=lambda i: i["first"])
    if not open_:
        return ""
    t = datetime.datetime.fromtimestamp(now, WIB)
    return "\n".join([f"Status sistem {t.day} {MONTHS[t.month - 1]}"] + [f"{n}. {line(i)}" for n, i in enumerate(open_, 1)])


def run_once(now=None):
    """Sends the day's digest once, from 08:00 WIB; returns its text ("" when nothing is open)."""
    now = now or time.time()
    t = datetime.datetime.fromtimestamp(now, WIB)
    with _lock:
        state = load()
        if state.get("digestDay") == t.date().isoformat() or not (DIGEST_HOUR <= t.hour < DIGEST_UNTIL):
            return ""
        text = digest_text(state, now)
        state["digestDay"] = t.date().isoformat()
        state["items"] = {k: i for k, i in (state.get("items") or {}).items()
                          if now - (i.get("resolved") or i["last"]) < KEEP}
        save(state)
    if text:
        send(text)
    return text


def _loop():
    while True:
        try:
            run_once()
        except Exception as e:  # noqa: BLE001 - disk trouble: try again next minute
            logger.warning(f"[SysAlert] digest failed: {type(e).__name__}")
        time.sleep(EVERY)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, name="lrm-sysalert", daemon=True).start()
