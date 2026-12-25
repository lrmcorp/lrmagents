"""/api/lorium/approval-message: the owner's Apps Script says a Claude file in AI/Approvals/Claude changed.

POST {kode, cabang, jenis, teks, fileId, fileName, versiFileLorium, modifiedTime}
  -> {ok: true, sent, reason}           checked within WAIT seconds
  -> {ok: true, sent: false, queued: true, reason}   still running; it finishes on its own
The body only names the code. The text is always read again from Drive (agent/lrm_approvals.check_code),
so a forged body can at most make LRMagent look at the folder early.

Auth: X-LRM-Token header equal to LRMAGENT_APPROVAL_WEBHOOK_TOKEN (24+ characters, else 404).
Installed as channel/web/api/lrm_approval_webhook.py.
"""
import hmac
import json
import os
import threading
import time

import web

from common.log import logger

MIN_TOKEN = 24
MAX_FAILURES = 10
WINDOW = 600
WAIT = 15.0

_failures = {}
_lock = threading.Lock()
_running = set()


def _json(status, body):
    web.ctx.status = status
    web.header("Content-Type", "application/json; charset=utf-8")
    return json.dumps(body, ensure_ascii=False)


def _expected_token():
    token = os.environ.get("LRMAGENT_APPROVAL_WEBHOOK_TOKEN", "").strip()
    return token if len(token) >= MIN_TOKEN else ""


def _client():
    try:
        from channel.web.core._common import _client_ip
        return _client_ip()
    except Exception:
        env = getattr(web.ctx, "env", {}) or {}
        return (env.get("REMOTE_ADDR") or "").strip() or "unknown"


def _authorize():
    """None when the caller may proceed, else the response to send."""
    expected = _expected_token()
    if not expected:
        return _json("404 Not Found", {"error": "not found"})
    # The right token always works: a stranger's wrong guesses must not lock the owner out.
    offered = (web.ctx.env.get("HTTP_X_LRM_TOKEN") or "").strip()
    if offered and hmac.compare_digest(offered.encode("utf-8", "surrogateescape"), expected.encode("utf-8", "surrogateescape")):
        return None
    client = _client()
    now = time.time()
    with _lock:
        stamps = [t for t in _failures.get(client, ()) if now - t < WINDOW]
        if stamps:
            _failures[client] = stamps
        else:
            _failures.pop(client, None)
    if len(stamps) >= MAX_FAILURES:
        web.header("Retry-After", str(max(1, int(WINDOW - (now - stamps[-MAX_FAILURES])))))
        return _json("429 Too Many Requests", {"error": "too many wrong tokens; try again later"})
    with _lock:
        if len(_failures) > 5000:
            for key in [k for k, v in _failures.items() if not v or now - v[-1] >= WINDOW]:
                _failures.pop(key, None)
        _failures.setdefault(client, []).append(now)
    logger.warning(f"[Approvals] webhook: wrong or missing token from {client}")
    return _json("401 Unauthorized", {"error": "wrong token"})


def _check(code, wait=None):
    """check_code(code) within `wait` seconds, else {queued}; one check per code at a time."""
    from agent import lrm_approvals as q
    with _lock:
        if code in _running:
            return {"sent": False, "queued": True, "reason": f"{code} is already being checked"}
        _running.add(code)
    box, done = {}, threading.Event()

    def work():
        try:
            box["result"] = q.check_code(code)
        except Exception as e:  # noqa: BLE001 - details stay in the log
            logger.error(f"[Approvals] webhook check {code} failed: {type(e).__name__}: {str(e)[:300]}")
            box["result"] = {"sent": False, "reason": f"check failed ({type(e).__name__})"}
        finally:
            with _lock:
                _running.discard(code)
            done.set()

    threading.Thread(target=work, name=f"lrm-approval-check-{code}", daemon=True).start()
    if done.wait(WAIT if wait is None else wait):
        return box["result"]
    return {"sent": False, "queued": True, "reason": "still checking; the message goes out when ready"}


class LrmApprovalWebhookHandler:
    def GET(self):
        denied = _authorize()
        if denied is not None:
            return denied
        return _json("405 Method Not Allowed", {"error": "use POST"})

    def POST(self):
        denied = _authorize()
        if denied is not None:
            return denied
        try:
            body = json.loads(web.data() or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _json("400 Bad Request", {"error": "send a JSON object"})
        from agent import lrm_approvals as q
        if not q.enabled():
            return _json("200 OK", {"ok": True, "sent": False, "reason": "the Approval Queue is off"})
        code = str(body.get("kode") or "").strip().upper()[:8]
        result = _check(code) if code else {"sent": False, "reason": "kode is missing"}
        logger.info(f"[Approvals] webhook {code or '-'} ({str(body.get('jenis') or '-')[:8]}): "
                    f"{'sent' if result.get('sent') else 'not sent'}, {result.get('reason')}")
        return _json("200 OK", {"ok": True, **result})
