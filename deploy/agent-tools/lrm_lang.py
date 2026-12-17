"""The language agents write their daily memory in (agent/memory/summarizer.py reads it).

The owner picks it in the Vault page; it is stored in <data root>/lrm_lang.json. Chinese lines already
in the memory notes are translated to that language by a background job, once per note."""
import json
import os
import re
import threading
import time
from pathlib import Path

LANGS = {"id": "Indonesian (Bahasa Indonesia)", "en": "English"}
DEFAULT = os.environ.get("LRMAGENT_MEMORY_LANG", "id")
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")
_lock = threading.Lock()


def _path():
    try:
        from config import get_data_root
        root = get_data_root()
    except Exception:
        root = os.environ.get("LRMAGENT_DATA", "/tmp")
    return Path(root) / "lrm_lang.json"


def _read():
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def get():
    code = _read().get("memory") or DEFAULT
    return code if code in LANGS else "id"


def set_lang(code):
    if code not in LANGS:
        raise ValueError("unknown language")
    with _lock:
        data = _read()
        data["memory"] = code
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(p)
    kick()
    return code


def rule():
    """Appended to the summarizer's English prompts."""
    return (f"\n\nWrite every line in {LANGS[get()]}, whatever language the conversation used. "
            "Never write Chinese. Keep names, numbers, dates and codes exactly as they are. "
            "If nothing is worth recording, reply with exactly \"None\".")


def has_chinese(text):
    return bool(_CJK.search(text or ""))


_TRANSLATE = """Translate each numbered line below into {lang}. Keep names, numbers, dates, codes and the leading "- " exactly.
Reply only with JSON: {{"lines": ["...", "..."]}}, the same number of lines in the same order.

{lines}"""


def translate_lines(lines, ask):
    """Lines in the chosen language, through ask(prompt, parse=...); the originals when the reply does not fit."""
    shown = "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))

    def parse(text):
        out = json.loads(text[text.index("{"):text.rindex("}") + 1])["lines"]
        if not isinstance(out, list) or len(out) != len(lines):
            raise ValueError("line count")
        return [str(x) for x in out]
    return ask(_TRANSLATE.format(lang=LANGS[get()], lines=shown), parse=parse, tag="Lang")


def fix_file(path, ask, batch=40):
    """Translate the Chinese lines of one note in place; True when the note changed."""
    text = path.read_text(encoding="utf-8")
    rows = text.split("\n")
    todo = [i for i, r in enumerate(rows) if has_chinese(r)]
    if not todo:
        return False
    for k in range(0, len(todo), batch):
        part = todo[k:k + batch]
        for i, new in zip(part, translate_lines([rows[i] for i in part], ask)):
            if not has_chinese(new):
                rows[i] = new
    new_text = "\n".join(rows)
    if new_text == text:
        return False
    if path.read_text(encoding="utf-8") != text:  # written meanwhile: try again next round
        return False
    path.write_text(new_text, encoding="utf-8")
    return True


def _workspaces():
    from agent.registry import get_agent_registry
    for profile in get_agent_registry().list():
        if getattr(profile, "workspace", None):
            yield Path(profile.workspace)


def sweep(ask, workspaces=None, log=None):
    """Translate every Chinese line in the agents' memory notes; the number of notes changed."""
    changed = 0
    for ws in workspaces if workspaces is not None else _workspaces():
        notes = [ws / "MEMORY.md"] + sorted((ws / "memory").rglob("*.md")) if (ws / "memory").is_dir() else [ws / "MEMORY.md"]
        for note in notes:
            try:
                if note.is_file() and fix_file(note, ask):
                    changed += 1
                    if log:
                        log(f"[Lang] translated {note}")
            except Exception as e:  # one bad note must not stop the rest
                if log:
                    log(f"[Lang] {note}: {e}")
    return changed


_wake = threading.Event()
_started = False


def kick():
    _wake.set()


def _loop():
    from common.log import logger
    try:
        from agent import lrm_drive_notes as notes
    except ImportError:
        import lrm_drive_notes as notes
    time.sleep(120)
    while True:
        try:
            n = sweep(notes.ask, log=logger.info)
            if n:
                logger.info(f"[Lang] {n} memory notes translated to {LANGS[get()]}")
        except Exception as e:
            logger.warning(f"[Lang] sweep failed: {e}")
        _wake.wait(6 * 3600)
        _wake.clear()


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, name="lrm-lang", daemon=True).start()
