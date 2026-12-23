"""Is this conversation the owner's? For tools that reach the owner's personal
accounts (Gmail, Calendar): the console, the WhatsApp number's own chat
("Message yourself") and LRMagent's own morning brief are; other WhatsApp
contacts and API callers are not.
Installed as agent/lrm_owner.py by the LRMagent image.
"""

import json
import os
import urllib.parse
import urllib.request

from common.log import logger

GATEWAY_URL = os.environ.get("WHATSAPP_GATEWAY_URL", "http://whatsapp-gateway:8080").rstrip("/")
WHATSAPP_PREFIX = "openai:conversation:whatsapp:"
BRIEF_PREFIX = "openai:conversation:lrm-brief:"
# The console's voice page (signed-in owner only) and reports one agent asks of another for the owner.
OWNER_PREFIXES = (BRIEF_PREFIX, "openai:conversation:lrm-voice:", "openai:conversation:lrm-report:")
REFUSAL = ("This uses the owner's personal accounts, so only the owner can use it: from the LRMagent console or the "
           "WhatsApp number's own chat (Message yourself).")


def owner_session(session_id, group=False):
    """(allowed, whatsapp target {agentId, chat} or None). With group, a WhatsApp group counts while the
    owner wrote its latest message: only for asking other agents (ask_agent), as the whole group reads the answer."""
    session_id = str(session_id or "")
    if session_id.startswith("scheduler_"):
        allowed, target = _scheduled_owner(session_id)
        if not allowed:
            # Evidence for lrm_task_output: this run really was refused, so a "report failed" answer is one.
            try:
                try:
                    from agent import lrm_task_runs
                except ImportError:
                    import lrm_task_runs  # standalone tests
                lrm_task_runs.note_refusal(session_id)
            except Exception as e:
                logger.debug(f"[owner] refusal not recorded: {e}")
        return allowed, target
    if not session_id.startswith("openai:"):
        return True, None
    if session_id.startswith(OWNER_PREFIXES):
        return True, None
    if not session_id.startswith(WHATSAPP_PREFIX):
        return False, None
    agent_id, _, chat = session_id[len(WHATSAPP_PREFIX):].partition(":")
    try:
        from config import conf
        token = str(conf().get("external_api_token") or "")
        request = urllib.request.Request(f"{GATEWAY_URL}/whatsapp/internal/owner?" + urllib.parse.urlencode({"agent": agent_id, "chat": chat, **({"group": "1"} if group else {})}),
                                         headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request, timeout=10) as r:
            owner = json.loads(r.read()).get("owner") is True
    except Exception as e:
        logger.warning(f"[owner] check failed: {e}")
        owner = False
    return owner, ({"agentId": agent_id, "chat": chat} if owner else None)


def _scheduled_owner(session_id):
    # A scheduled run (its own session "scheduler_<run id>_<task id>"): the owner's only
    # when the task was set up by the owner (console, Tasks page, their own WhatsApp chat),
    # never because a contact or a group member got an agent to schedule it.
    try:
        from agent.tools.scheduler.integration import get_task_store
        store = get_task_store()
        # Resolve the task from whichever underscore field of the session is its id, so the
        # owner check does not depend on where the task id sits (run id vs task id ordering).
        task = next((t for t in (store.get_task(f) for f in session_id[len("scheduler_"):].split("_") if f) if t), None)
    except Exception as e:
        logger.warning(f"[owner] scheduled task not found for {session_id[-12:]}: {e}")
        return False, None
    if not task:
        return False, None
    origin = str((task.get("action") or {}).get("origin_session_id") or "")
    if not origin:
        return True, None  # made on the console's Tasks page (signed-in owner)
    return owner_session(origin)
