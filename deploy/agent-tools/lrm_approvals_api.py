"""/api/lrm/approvals: the Approval Queue (agent/lrm_approvals.py).

GET                                 -> open codes and their status (console login)
POST {op: "owner_reply", text}      -> {status, message}: the owner's OK / TOLAK / TANYA reply
POST {op: "hold", reason}           -> Lorium's model failed: hold the queue and tell the owner
POST {op: "resume"}                 -> Lorium answered again
POST {op: "hr", phone, text, owner} -> KARYAWAN BARU (agent/lrm_hr_register.py): any private text to Lorium's
                                       number; "ignored" lets the gateway handle it as before
POSTs come only from the WhatsApp gateway (internal API token, gateway's address), which sends only
texts from the owner's own chat with Lorium's number. status "off" means the queue is not set up, and
"ignored" that the text is not an Approval Queue reply: the gateway then passes it to Lorium as usual.
Installed as channel/web/api/lrm_approvals.py; importing it starts the queue's loop.
"""

import hmac
import json

import web

from channel.web.core._common import _require_auth
from common.log import logger


def _internal_caller():
    from config import conf
    token = str(conf().get("external_api_token") or "")
    given = web.ctx.env.get("HTTP_AUTHORIZATION", "").replace("Bearer ", "", 1).strip()
    return bool(token) and not web.ctx.env.get("HTTP_X_FORWARDED_FOR") and hmac.compare_digest(given.encode("utf-8", "surrogateescape"), token.encode("utf-8", "surrogateescape"))


def _out(**body):
    return json.dumps(body, ensure_ascii=False)


class LrmApprovalsHandler:
    def GET(self):
        _require_auth()
        web.header("Content-Type", "application/json; charset=utf-8")
        from agent import lrm_approvals as q
        return _out(status="success", enabled=q.enabled(), branches=q.BRANCHES, open=q.status_text())

    def POST(self):
        web.header("Content-Type", "application/json; charset=utf-8")
        from agent import lrm_approvals as q
        from agent import lrm_origin
        # Agents share this container and can read the token, so only the gateway's address counts.
        if not (_internal_caller() and lrm_origin.from_gateway(web.ctx.env)):
            web.ctx.status = "403 Forbidden"
            return _out(status="error", message=lrm_origin.REFUSED)
        try:
            body = json.loads(web.data() or b"{}")
        except ValueError:
            return _out(status="error", message="invalid JSON")
        op = body.get("op")
        # KARYAWAN BARU (agent/lrm_hr_register.py) runs whether or not the Daily Dose queue is set up.
        if op == "hr" or (op == "owner_reply" and q.is_hr_code(body.get("text"))):
            return self._hr(op, body)
        if not q.enabled():
            return _out(status="off")
        try:
            if op == "owner_reply":
                message = q.owner_reply(str(body.get("text") or "")[:2000])
                return _out(status="ignored") if message is None else _out(status="success", message=message)
            if op == "hold":
                q.hold(str(body.get("reason") or "model tidak menjawab"))
                return _out(status="success")
            if op == "resume":
                q.resume()
                return _out(status="success")
            return _out(status="error", message="unknown op")
        except Exception as e:  # noqa: BLE001 - the owner gets one plain line; details stay in the log
            logger.error(f"[Approvals] {op} failed: {type(e).__name__}: {str(e)[:300]}")
            return _out(status="success", message="Approval Queue gagal memproses balasan ini. Coba lagi sebentar; detail ada di log LRMagent.")


    def _hr(self, op, body):
        from agent import lrm_hr_register as hr
        if not hr.enabled():
            return _out(status="off")
        text = str(body.get("text") or "")[:4000]
        try:
            message = hr.owner_reply(text) if op == "owner_reply" else hr.handle(str(body.get("phone") or ""), text, body.get("owner") is True)
        except Exception as e:  # noqa: BLE001 - the sender gets one plain line; details stay in the log
            logger.error(f"[HR] {op} failed: {type(e).__name__}: {str(e)[:300]}")
            message = "Pendaftaran karyawan baru gagal diproses. Coba lagi sebentar."
        return _out(status="ignored") if message is None else _out(status="success", message=message)


try:
    from agent import lrm_approvals as _q
    _q.start()
except Exception as _e:  # never stop the console from starting
    logger.warning(f"[Approvals] not started: {_e}")
