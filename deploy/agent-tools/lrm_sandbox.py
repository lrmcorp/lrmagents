"""Where an agent's command runs, and which files a chat may open.

Console chats are the owner's and run as before. WhatsApp and API chats
(``openai:`` sessions) run their shell commands in the sandbox container
(agent/lrm_sandbox_server.py), which has the workspace but none of LRMagent's
secrets, and may not open LRMagent's own settings with the file tools.
Hooked into the bash tool and the tool gate by the LRMagent image.
Installed as agent/lrm_sandbox.py.
"""

import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from types import SimpleNamespace

SANDBOX_URL = os.environ.get("LRMAGENT_SANDBOX_URL", "").rstrip("/")
SANDBOX_TOKEN = os.environ.get("SANDBOX_TOKEN", "")
FILE_TOOLS = ("read", "ls", "search_files", "write", "edit", "send", "vision", "transcribe_audio")
_SECRET_NAMES = re.compile(r"(^|/)(config\.json|\.env(\..*)?|lrm_google\.json|.*\.sqlite|id_[a-z0-9]+|.*\.pem|.*\.key)$", re.I)


def origin_session(session):
    """The chat a session acts for. A scheduled run ("scheduler_<run id>_<task id>") acts for the
    chat its task was set up in; an unknown task counts as an outside chat (sandboxed)."""
    session = str(session or "")
    if not session.startswith("scheduler_"):
        return session
    try:
        from agent.tools.scheduler.integration import get_task_store
        store = get_task_store()
        # Resolve the task from whichever underscore field of the session is its id, so the
        # lookup does not depend on where the task id sits (run id vs task id ordering).
        task = next((t for t in (store.get_task(f) for f in session[len("scheduler_"):].split("_") if f) if t), None)
    except Exception:
        task = None
    if not task:
        return "openai:unknown-scheduled-task"
    return str((task.get("action") or {}).get("origin_session_id") or "")  # empty: made on the Tasks page


def sandboxed(tool_or_executor):
    session = str(getattr(getattr(tool_or_executor, "model", None), "session_id", "") or "")
    return origin_session(session).startswith("openai:")


def run(tool, command, timeout, env, dotenv_vars):
    """The command's result from the sandbox for WhatsApp/API chats; None to run it here."""
    if not sandboxed(tool):
        return None
    if not (SANDBOX_URL and SANDBOX_TOKEN):
        return SimpleNamespace(returncode=126, stdout="", stderr=(
            "Commands from WhatsApp and API chats run in LRMagent's sandbox, which is not set up on this server."))
    # Only what a command may need: the skills' own keys (env_config) and the run identity.
    passed = dict(dotenv_vars or {})
    for key in ("AGENT_WORKSPACE", "COW_AGENT_RUN_ID", "COW_CLIENT_SOURCE"):
        if env.get(key):
            passed[key] = env[key]
    body = {"command": command, "cwd": getattr(tool, "cwd", "") or "", "timeout": int(timeout), "env": passed}
    request = urllib.request.Request(f"{SANDBOX_URL}/exec", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {SANDBOX_TOKEN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=int(timeout) + 30) as r:
            out = json.loads(r.read())
    except (urllib.error.URLError, OSError, ValueError) as e:
        return SimpleNamespace(returncode=126, stdout="", stderr=f"LRMagent's command sandbox did not answer ({e}). Try again in a moment.")
    if out.get("timed_out"):
        raise subprocess.TimeoutExpired(command, timeout)
    return SimpleNamespace(returncode=int(out.get("returncode", 1)), stdout=out.get("stdout", ""), stderr=out.get("stderr", ""))


def _private_roots():
    roots = []
    try:
        from config import get_data_root
        roots.append(os.path.realpath(get_data_root()))
    except Exception:
        pass
    roots += [os.path.realpath(os.path.expanduser("~/.cow")), "/proc", "/etc/shadow", "/run/secrets", "/root"]
    return [r for r in roots if r and r != "/"]


# Files that steer agents with the owner's powers: scheduled tasks (a task's origin decides whose powers its
# runs get), skills and the prompt files every session loads. A contact's chat must not write them.
_CONTROL_DIRS = {"scheduler", "skills"}
_CONTROL_NAMES = re.compile(r"^(AGENT|AGENTS|USER|MEMORY|RULE|RULES|SOUL|IDENTITY|TOOLS)\.md$|^(mcp|config)\.json$|^\.env", re.I)


def control_file(full, workspace):
    """full (a real path) is a scheduler, skill or prompt file of any agent in this workspace."""
    roots = {r for r in (workspace, os.path.realpath(os.path.expanduser("~/cow")), "/home/agent/cow") if r}
    for root in roots:
        if full == root or full.startswith(root.rstrip(os.sep) + os.sep):
            parts = [p for p in full[len(root):].split(os.sep) if p]
            if parts and parts[0] == "agents":
                parts = parts[2:]  # agents/<id>/... is that agent's own workspace
            if parts and (parts[0] in _CONTROL_DIRS or _CONTROL_NAMES.search(parts[-1])):
                return True
    return False


_NOTES_REFUSAL = ("That folder holds the owner's private chat notes, so it can't be searched or listed as a whole from "
                  "this chat. Use a folder that doesn't contain memory/chats (for example knowledge/).")


def private_path_refusal(executor, tool_name, arguments):
    """A refusal when a WhatsApp/API chat's file tool points at LRMagent's own settings, else None."""
    if tool_name not in FILE_TOOLS + ("bash",) or not sandboxed(executor):
        return None
    from agent import lrm_memory
    session = getattr(getattr(executor, "model", None), "session_id", "")
    workspace = ""
    try:
        workspace = os.path.realpath(executor.agent.effective_cwd())
    except Exception:
        pass
    arguments = arguments or {}
    if tool_name == "bash":
        # The sandbox mounts the workspace, chat notes included: a contact's command may not reach them.
        from agent.lrm_personal import bash_reaches
        notes = lrm_memory.note_dirs() + ([os.path.join(workspace, "memory", lrm_memory.FOLDER)] if workspace else [])
        if bash_reaches(arguments.get("command"), workspace, notes) and lrm_memory.is_contact(session):
            return "Chat notes are private to the owner, so commands from this chat can't read, list or search them."
        return None
    values = []
    for key, value in arguments.items():
        if isinstance(value, str) and key in ("path", "file_path", "file", "directory", "dir", "target", "image", "audio", "url"):
            values.append(value)
        elif isinstance(value, list) and key in ("paths", "files", "images"):
            values += [v for v in value if isinstance(v, str)]
    if tool_name == "search_files":  # no path searches the whole workspace
        searched = os.path.realpath(os.path.join(workspace or "/", os.path.expanduser(str(arguments.get("path") or "."))))
        if lrm_memory.covers_notes(searched) and lrm_memory.is_contact(session):
            return _NOTES_REFUSAL
    roots = _private_roots()
    for raw in values:
        if raw.startswith(("http://", "https://")):
            continue
        path = raw[7:] if raw.startswith("file://") else raw
        full = os.path.realpath(os.path.join(workspace or "/", os.path.expanduser(path)))
        if lrm_memory.hidden_from(session, full):
            return "Chat notes are private to the owner, so they can't be opened from this chat."
        # Received WhatsApp media sits in one folder per agent: a chat reads only its own agent's.
        if full.startswith("/media/whatsapp" + os.sep):
            own = str(getattr(getattr(executor, "model", None), "agent_id", "") or "default")
            if not full.startswith(f"/media/whatsapp/{own}{os.sep}") and lrm_memory.is_contact(session):
                return "That photo, document or voice note came to another agent's chat, so it can't be opened from here."
        if tool_name in ("write", "edit") and control_file(full, workspace) and lrm_memory.is_contact(session):
            return ("Scheduled tasks, skills and the agents' instruction and memory files can only be changed by the owner, "
                    "from the console or the owner's own chat.")
        inside_private = any(full == r or full.startswith(r + os.sep) for r in roots)
        in_workspace = bool(workspace) and (full == workspace or full.startswith(workspace + os.sep))
        # Secret-looking files anywhere outside the workspace; a project's own config.json is fine.
        if inside_private or (not in_workspace and _SECRET_NAMES.search(full)):
            return ("That file belongs to LRMagent's private settings, so it can't be opened from WhatsApp or API chats. "
                    "Ask the owner to look at it in the console if it is needed.")
    return None
