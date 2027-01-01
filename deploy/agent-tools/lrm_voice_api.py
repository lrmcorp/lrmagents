"""/api/lrm/voice: the console's Personal page (the orb) talks to the personal assistant.

GET                       -> {agent: {id, name}, voice: {...health}}
POST ?op=stt   (audio)    -> {text, language}           speech to text (voice service)
POST ?op=tts   {text,lang}-> audio/mpeg                  the assistant's voice (voice service)
POST ?op=chat  {text, image?, lang?} -> {text, speech, hud, agent}
     One turn with the personal agent in today's voice conversation; an image (a camera
     frame, data URL) is saved in its workspace and handed to its vision tool.
POST ?op=talk  {text, image?, lang?, audio?, early?, agent?} -> event stream
     The same turn while it is being made: each sentence with its audio (see talk()).
Signed-in console only. Installed as channel/web/api/lrm_voice.py by the LRMagent image.
"""
import base64
import datetime
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import web

from channel.web.core._common import _require_auth
from common.log import logger

VOICE_URL = os.environ.get("LRMAGENT_VOICE_URL", "http://voice:8095").rstrip("/")


def _token():
    from config import conf
    return str(conf().get("external_api_token") or "")


def _voice(path, data=None, headers=None, timeout=180):
    request = urllib.request.Request(f"{VOICE_URL}{path}", data=data, method="POST" if data is not None else "GET",
                                     headers={"Authorization": f"Bearer {_token()}", **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as r:
        return r.read(), r.headers


def _json(status, body):
    web.ctx.status = status
    web.header("Content-Type", "application/json; charset=utf-8")
    return json.dumps(body, ensure_ascii=False)


HUD = re.compile(r"```hud\s*(.*?)```", re.S)


def split_hud(text):
    """(spoken text, panels) from an answer that may end with a ```hud block."""
    panels = []
    for raw in HUD.findall(text or ""):
        try:
            data = json.loads(raw)
            panels += data if isinstance(data, list) else [data]
        except ValueError:
            continue
    spoken = HUD.sub("", text or "")
    # A reply cut by max_tokens leaves an unclosed fence (the HUD JSON): never speak it.
    if spoken.count("```") % 2:
        spoken = spoken[:spoken.rfind("```")]
    spoken = spoken.strip()
    clean = []
    for p in panels[:12]:
        if isinstance(p, dict) and p.get("type") in ("stat", "chart", "list", "image", "text", "link"):
            clean.append(p)
    return spoken, clean


_MD_IMAGE = re.compile(r"!\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?\s*\)")
_MD_LINK = re.compile(r"(?<!!)\[([^\]\n]+)\]\(\s*<?(https?://[^)\s>]+)>?\s*\)")
_LOCAL_PATH = re.compile(r"(?:file://)?/(?:home|app|tmp|root|var)/[^\s)\]>'\"]+")
_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")
FILE_URL = "/api/lrm/voice?op=file&f="


def _workspace_file(path, workspace):
    """The path as a file inside the personal workspace, or None (outside it, missing, or not a picture)."""
    try:
        root = Path(workspace).resolve()
        target = (root / path).resolve() if not str(path).startswith("/") else Path(path).resolve()
        target.relative_to(root)
    except Exception:
        return None
    return target if target.suffix.lower() in _IMAGE_EXT and target.is_file() else None


def media_panels(text, workspace=None):
    """(text to say, panels): markdown pictures become image panels (local screenshots through
    op=file), web links become link panels, and no file path or markdown is ever spoken."""
    from urllib.parse import quote
    panels = []

    def image(m):
        alt, url = m.group(1).strip(), m.group(2)
        if re.match(r"https?://", url):
            panels.append({"type": "image", "title": alt or "Picture", "url": url})
        elif workspace:
            found = _workspace_file(re.sub(r"^file://", "", url), workspace)
            if found:
                rel = found.relative_to(Path(workspace).resolve()).as_posix()
                panels.append({"type": "image", "title": "Screenshot" if "screenshot" in (alt or rel).lower() else (alt or "Picture"),
                               "url": FILE_URL + quote(rel)})
        return " "

    def link(m):
        panels.append({"type": "link", "title": m.group(1).strip(), "url": m.group(2)})
        return m.group(1)

    said = _MD_IMAGE.sub(image, text or "")
    said = _MD_LINK.sub(link, said)
    said = _LOCAL_PATH.sub("", said)
    said = re.sub(r"[ \t]+([.,!?])", r"\1", re.sub(r"[ \t]{2,}", " ", said))
    return re.sub(r"\n{3,}", "\n\n", said).strip(), panels


def vocabulary():
    """Names the owner says (agents, the company), for speech-to-text and to fix near-misses."""
    names = ["LRMagent", "Lorium", "Sora", "Reyner", "Liando Reyfort Management"]
    try:
        from agent.registry import get_agent_registry
        names += [p.name for p in get_agent_registry().list() if getattr(p, "name", "")]
    except Exception:
        pass
    seen, out = set(), []
    for n in names:
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def fix_names(text, names=None):
    """A misheard name ("Morium") becomes the real one ("Lorium"): words of 5+ letters only."""
    import difflib
    words = {w.lower(): w for n in (names if names is not None else vocabulary()) for w in re.findall(r"[A-Za-z]{5,}", n)}

    def fix(m):
        w = m.group(0)
        if w.lower() in words:
            return w
        best = difflib.get_close_matches(w.lower(), list(words), n=1, cutoff=0.8)
        return words[best[0]] if best and abs(len(best[0]) - len(w)) <= 1 else w
    return re.sub(r"[A-Za-z]{5,}", fix, text or "")


def _save_image(data_url, ws):
    m = re.match(r"data:image/(jpeg|png|webp);base64,(.+)$", data_url or "", re.S)
    if not m:
        return None
    raw = base64.b64decode(m.group(2))
    if len(raw) > 6 << 20:
        raise ValueError("image too large")
    folder = os.path.join(ws, "tmp", "camera")
    os.makedirs(folder, exist_ok=True)
    for name in sorted(os.listdir(folder))[:-40]:  # keep the last 40 frames
        try:
            os.remove(os.path.join(folder, name))
        except OSError:
            pass
    path = os.path.join(folder, f"{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}.{m.group(1).replace('jpeg', 'jpg')}")
    with open(path, "wb") as f:
        f.write(raw)
    return path


def voice_model():
    """A fast model for spoken turns (LRMAGENT_VOICE_MODEL, else the first 'flash'-like model on
    offer): the full chain (Codex, then DeepSeek Pro) takes far too long for a conversation."""
    wanted = os.environ.get("LRMAGENT_VOICE_MODEL", "").strip()
    try:
        from channel.web.api.openai_compat import _model_catalog
        models = [m for p in _model_catalog() for m in (p.get("models") or [])]
    except Exception:
        return None
    if wanted:
        return wanted if wanted in models else None
    return next((m for m in models if re.search(r"flash|mini|haiku|fast|lite", m, re.I)), None)


# Asia/Jakarta is a fixed UTC+7 (no daylight saving), so the owner's wall clock needs no tz database.
_WIB = datetime.timezone(datetime.timedelta(hours=7))
_ID_DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
# Anchored to the whole utterance so "jam berapa meeting besok" is left to the model, not answered as the time.
_TIME_Q = re.compile(r"^(?:hey |ok )?(?:sora[, ]+)?(?:what(?:'s| is)? the time|what time is it(?: now)?|time now|current time|the time|"
                     r"jam berapa(?: sekarang)?|pukul berapa(?: sekarang)?|sekarang jam berapa)\s*\??$", re.I)
_DATE_Q = re.compile(r"^(?:hey |ok )?(?:sora[, ]+)?(?:what(?:'s| is)? (?:the |today'?s )?date|what day is it(?: today)?|today'?s date|"
                     r"what(?:'s| is) today|hari apa(?: (?:ini|sekarang))?|hari ini hari apa|tanggal berapa(?: (?:ini|sekarang|hari ini))?|"
                     r"tanggal berapa hari ini)\s*\??$", re.I)


# Small talk the iPhone hears most: answered at once (and its voice comes from the TTS cache after the first time).
_LEAD = r"^(?:hey |hai |halo |hi |hello |ok )?(?:sora )?"
_GREET = re.compile(_LEAD + r"(?:halo|hai|hello|hi|hey|selamat (pagi|siang|sore|malam)|good (morning|afternoon|evening))?"
                    r"(?: sora)?(?: ?(?:apa kabar|bagaimana kabar(?:mu| kamu| anda)?|gimana kabar(?:nya|mu)?|kabar(?:mu)? (?:baik|gimana)|"
                    r"how are you(?: doing)?|how(?:'s| is) it going))?(?: sora)?$", re.I)
_THANKS = re.compile(_LEAD + r"(?:terima kasih(?: banyak)?|makasih(?: ya)?|thanks?(?: you)?(?: so much)?|thank you)(?: sora)?$", re.I)
_ID_TEXT = re.compile(r"\b(yang|dan|tidak|saya|aku|anda|kamu|ini|itu|untuk|dengan|sudah|akan|bisa|ada|apa|berapa|tolong|cek|hari|laporan|kirim|buat)\b", re.I)
_ID_WORDS = re.compile(r"\b(halo|hai|selamat|pagi|siang|sore|malam|apa|kabar|bagaimana|gimana|terima|kasih|makasih)\b", re.I)


def _small_talk(q, lang):
    plain = re.sub(r"\s+", " ", re.sub(r"[^\w' ]+", " ", q)).strip()
    if not plain:
        return None
    want_id = lang == "id" or (lang != "en" and bool(_ID_WORDS.search(plain)))
    if _THANKS.match(plain):
        return "Sama-sama. Kabari saja kalau butuh yang lain." if want_id else "You're welcome. Just ask if you need anything else."
    m = _GREET.match(plain)
    if not m or not plain:
        return None
    asks_how = bool(re.search(r"kabar|how are|how's|how is", plain, re.I))
    part = m.group(1)
    if want_id:
        hello = f"Selamat {part}" if part else "Halo"
        return f"{hello}, kabar saya baik. Ada yang bisa saya bantu?" if asks_how else f"{hello}. Ada yang bisa saya bantu?"
    hello = f"Good {m.group(2)}" if m.group(2) else "Hi"
    return f"{hello}, I'm doing well. What can I do for you?" if asks_how else f"{hello}. What can I do for you?"


def reflex(text, lang=None):
    """An instant answer for the few deterministic, high-frequency asks (the current time and
    date), so the orb replies without a model round-trip. Returns {text, hud} or None. English
    and Bahasa Indonesia only; anything else falls through to the model."""
    q = (text or "").strip()
    if not q or len(q) > 48:
        return None
    is_time = bool(_TIME_Q.match(q))
    is_date = bool(_DATE_Q.match(q))
    if not (is_time or is_date):
        said = _small_talk(q, lang)
        return {"text": said, "hud": []} if said else None
    want_id = lang == "id" or (lang != "en" and bool(re.search(r"\b(jam|pukul|berapa|hari|tanggal|sekarang|ini)\b", q, re.I)))
    now = datetime.datetime.now(_WIB)
    hhmm = now.strftime("%H:%M")
    dmy = now.strftime("%d-%m-%Y")
    if is_time and not is_date:
        said = f"Sekarang jam {hhmm}." if want_id else f"It's {hhmm}."
    elif want_id:
        said = f"Hari ini {_ID_DAYS[now.weekday()]}, {dmy}" + (f", jam {hhmm}." if is_time else ".")
    else:
        said = f"Today is {now.strftime('%A')}, {dmy}" + (f", {hhmm}." if is_time else ".")
    return {"text": said, "hud": []}


# "Buka YouTube", "putar lagu ...": answered at once with a link. Only these addresses can open by themselves.
_SITES = {
    "youtube": ("YouTube", "https://www.youtube.com/"), "instagram": ("Instagram", "https://www.instagram.com/"),
    "facebook": ("Facebook", "https://www.facebook.com/"), "tiktok": ("TikTok", "https://www.tiktok.com/"),
    "google": ("Google", "https://www.google.com/"), "gmail": ("Gmail", "https://mail.google.com/"),
    "google maps": ("Google Maps", "https://www.google.com/maps"), "maps": ("Google Maps", "https://www.google.com/maps"),
    "google drive": ("Google Drive", "https://drive.google.com/"), "spotify": ("Spotify", "https://open.spotify.com/"),
    "netflix": ("Netflix", "https://www.netflix.com/"), "wikipedia": ("Wikipedia", "https://www.wikipedia.org/"),
    "tokopedia": ("Tokopedia", "https://www.tokopedia.com/"), "shopee": ("Shopee", "https://shopee.co.id/"),
    "daily dose": ("Daily Dose", "https://dailydosepilates.com/"), "limitless": ("Limitless Fitness", "https://limitlessfitness.id/"),
    "limitless fitness": ("Limitless Fitness", "https://limitlessfitness.id/"),
}
_SEARCH = {"youtube": "https://www.youtube.com/results?search_query=", "spotify": "https://open.spotify.com/search/",
           "google": "https://www.google.com/search?q="}
_ASK = r"^(?:(?:hey|hai|halo|ok) )?(?:sora )?(?:tolong |coba |please |can you )?"
_END = r"(?: (?:dong|ya|sora|please|sekarang|now))*$"
_OPEN_Q = re.compile(_ASK + r"(?:buka(?:kan|in)?|open(?: up)?) (?:website |situs |aplikasi |app )?(.+?)" + _END, re.I)
_PLAY_Q = re.compile(_ASK + r"(?:putar(?:kan|in)?|puterin|setel(?:kan|in)?|mainkan|play) (?:(lagu|musik|music|songs?)(?: |$))?(.*?)"
                     r"(?: ?(?:di|on|in|from|dari) (youtube|spotify))?" + _END, re.I)
_FIND_Q = re.compile(_ASK + r"(?:cari(?:kan|in)?|search(?: for)?|find) (.+?) (?:di|on|in) (youtube|spotify|google)" + _END, re.I)


def open_command(text, lang=None, spoken_only=False):
    """{text, hud, open} for "open this site" and "play this song", else None. The page opens ``open`` in a new tab;
    a voice-only call has no screen, so it says so instead."""
    plain = re.sub(r"\s+", " ", re.sub(r"[^\w'&+ -]+", " ", text or "")).strip()
    if not plain or len(plain) > 90:
        return None
    name = url = ""
    find, play, site = _FIND_Q.match(plain), _PLAY_Q.match(plain), _OPEN_Q.match(plain)
    if find:
        where, what = find.group(2).lower(), find.group(1).strip()
        name, url = f"{what} - {_SITES[where][0]}", _SEARCH[where] + urllib.parse.quote(what, safe="")
    elif play and (play.group(1) or play.group(3)):  # a bare "play ..." may mean anything
        where, what = (play.group(3) or "youtube").lower(), play.group(2).strip()
        name = f"{what} - {_SITES[where][0]}" if what else _SITES[where][0]
        url = _SEARCH[where] + urllib.parse.quote(what or "music", safe="")
    elif site and site.group(1).lower() in _SITES:
        name, url = _SITES[site.group(1).lower()]
    if not url:
        return None
    want_id = lang == "id" or (lang != "en" and bool(re.search(r"\b(buka\w*|putar\w*|puterin|setel\w*|mainkan|cari\w*|tolong|lagu|di)\b", plain, re.I)))
    if spoken_only:
        said = ("Dari panggilan ini saya tidak bisa membuka aplikasi. Minta ke Siri, atau buka halaman Sora." if want_id
                else "I can't open apps from this call. Ask Siri, or use the Sora page.")
        return {"text": said, "hud": []}
    return {"text": f"Siap, {name}." if want_id else f"Here's {name}.",
            "hud": [{"type": "link", "title": name, "url": url}], "open": url}


# Fast lane: small talk and general questions go straight to the model (under a second);
# the full agent (tools, memory, about 8 s) only when the model says the turn needs it.
FAST = os.environ.get("LRMAGENT_VOICE_FAST", "on").lower() not in ("0", "off", "false", "no")
FAST_MODEL = os.environ.get("LRMAGENT_VOICE_FAST_MODEL", "deepseek-flash")
HANDOFF = "[[AGENT]]"
_HISTORY = {"day": "", "turns": []}
_FAST_RULES = """You are {name}, the owner's personal assistant at Liando Reyfort Management, talking by voice.
Warm, calm, quick, like a trusted chief of staff; light humour.
Answer in one to three short spoken sentences, in the language the owner used, with no markdown, lists or emoji.
Now: {now} (Asia/Jakarta).

Answer yourself only small talk, general knowledge, advice, explanations, translations, maths and ideas.
Reply with exactly {handoff} and nothing else when the turn needs anything you do not have here: the owner's
email, calendar, reports, branches, staff, WhatsApp, reminders, tasks, files, the web or current news, the
camera, the owner's personal notes or past conversations, or any action to take. The same for any question about a
person, branch or business of the owner that the notes below do not answer: never say you do not know it.

What you know about the owner:
{owner}"""


def _remember(day, user, reply):
    if _HISTORY["day"] != day:
        _HISTORY.update(day=day, turns=[])
    _HISTORY["turns"] = (_HISTORY["turns"] + [{"role": "user", "content": user}, {"role": "assistant", "content": reply}])[-12:]


def _owner_notes(profile):
    try:
        return (Path(profile.workspace) / "USER.md").read_text(encoding="utf-8")[:2500].strip()
    except Exception:
        return ""


def _fast_body(text, lang, profile):
    day = datetime.date.today().isoformat()
    turns = _HISTORY["turns"] if _HISTORY["day"] == day else []
    now = datetime.datetime.now(_WIB)
    system = _FAST_RULES.format(name=profile.name, handoff=HANDOFF, owner=_owner_notes(profile) or "(nothing yet)",
                                now=f"{_ID_DAYS[now.weekday()]} {now:%d-%m-%Y %H:%M}")
    if lang:
        system += f"\nThe owner spoke {({'id': 'Bahasa Indonesia', 'zh': 'Mandarin', 'en': 'English'}).get(lang, lang)}."
    # Small talk needs no reasoning pass; without it the first word comes sooner.
    return {"model": FAST_MODEL, "max_tokens": 400, "thinking": {"type": "disabled"},
            "messages": [{"role": "system", "content": system}, *turns, {"role": "user", "content": text}]}


def _fast_open(body):
    from config import conf
    base = (conf().get("deepseek_api_base") or "https://api.deepseek.com/v1").rstrip("/")
    request = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {conf().get('deepseek_api_key')}", "Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(request, timeout=20)
    except urllib.error.HTTPError as e:
        if e.code != 400 or "thinking" not in body:
            raise
        return _fast_open({k: v for k, v in body.items() if k != "thinking"})


def _fast_on():
    from config import conf
    return bool(FAST and conf().get("deepseek_api_key"))


def fast_reply(text, lang, profile, post=None):
    """The model's own spoken answer, or None when the turn needs the full agent (or the lane is down)."""
    if not _fast_on():
        return None
    day = datetime.date.today().isoformat()
    body = _fast_body(text, lang, profile)
    started = time.time()
    try:
        if post is None:
            with _fast_open(body) as r:
                reply = json.loads(r.read())
        else:
            reply = post(body)
        answer = str(reply["choices"][0]["message"].get("content") or "").strip()
    except Exception as e:  # noqa: BLE001 - the agent answers instead
        logger.warning(f"[Voice] fast lane failed, using the agent: {type(e).__name__}: {str(e)[:120]}")
        return None
    if not answer or "[[AGENT" in answer or answer.strip("[]. ").upper() == "AGENT":
        logger.info(f"[Voice] fast lane handed the turn to the agent after {time.time() - started:.1f}s")
        return None
    answer = media_panels(split_hud(answer)[0])[0]
    _remember(day, text, answer)
    logger.info(f"[Voice] fast lane answered in {time.time() - started:.1f}s ({len(answer)} chars)")
    return answer


_END = re.compile(r"[.!?…]+[\"')\]]*\s+|[。！？]+|\n+")
_PAUSE = re.compile(r"[,;:]\s+|[，；：]")


def take_sentence(buffer, first=False):
    """(a piece ready to be spoken or '', what is left). The first piece may end at a comma, so the voice starts sooner."""
    for m in _END.finditer(buffer):
        if len(buffer[:m.end()].strip()) >= (6 if first else 30):
            return buffer[:m.end()].strip(), buffer[m.end():]
    if first:
        for m in _PAUSE.finditer(buffer):
            if m.end() >= 25:
                return buffer[:m.end()].strip(), buffer[m.end():]
    return "", buffer


def in_sentences(text):
    out, rest = [], text.strip()
    while True:
        piece, rest = take_sentence(rest + " ", not out)
        rest = rest.strip()
        if not piece:
            return out + ([rest] if rest else [])
        out.append(piece)


def fast_stream(text, lang, profile, opener=None):
    """Yields the spoken answer piece by piece while the model still writes. Yields nothing when the turn needs the agent."""
    if not _fast_on():
        return
    day = datetime.date.today().isoformat()
    body = {**_fast_body(text, lang, profile), "stream": True}
    buffer, said, started = "", [], time.time()
    try:
        with (opener or _fast_open)(body) as r:
            for line in r:
                line = line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                if line[5:].strip() == "[DONE]":
                    break
                choices = json.loads(line[5:]).get("choices") or [{}]
                buffer += (choices[0].get("delta") or {}).get("content") or ""
                head = buffer.lstrip()
                if not said and (head.startswith("[") or "AGENT".startswith(head[:5].upper())):
                    if len(head) < 9:
                        continue  # may still turn out to be the hand-off marker
                    if "AGENT" in head[:9]:
                        break
                if "[[AGENT" in buffer:
                    break
                piece, buffer = take_sentence(buffer, not said)
                if piece:
                    said.append(piece)
                    yield piece
    except Exception as e:  # noqa: BLE001 - the agent answers instead, or what was said stands
        logger.warning(f"[Voice] fast stream stopped after {len(said)} pieces: {type(e).__name__}: {str(e)[:120]}")
        if not said:
            return
    rest = buffer.strip()
    if "[[AGENT" in rest or (not said and rest.strip("[]. ").upper() == "AGENT"):
        rest = ""
    if rest:
        said.append(rest)
        yield rest
    if said:
        _remember(day, text, " ".join(said))
        logger.info(f"[Voice] fast stream answered in {time.time() - started:.1f}s ({len(said)} pieces)")


_WAIT = {"id": "Sebentar, saya cek dulu.", "zh": "稍等，我查一下。", "en": "One moment, let me check."}


def _tts(text, lang=None, voice=None):
    return _voice("/tts", data=json.dumps({"text": text[:4000], "lang": lang, "voice": voice, "format": "mp3", "engine": "google"}).encode(),
                  headers={"Content-Type": "application/json"}, timeout=300)


def talk(req, stream=None, full=None, speak=None):
    """One spoken turn as events: 'say' (a sentence with its audio) as soon as each is ready, 'panels', then 'done'.

    early: the owner may not have finished. Only an answer that changes nothing is given; 'agent' says the rest must wait.
    agent: skip the quick lane, it already handed this turn over.
    """
    from agent import lrm_personal
    lrm_personal.ensure_agent()
    profile = lrm_personal.profile()
    if profile is None:
        raise RuntimeError("the personal assistant does not exist yet")
    text, image, lang = fix_names(str(req.get("text") or "").strip()[:4000]), req.get("image"), req.get("lang") or None
    early, aloud = bool(req.get("early")), req.get("audio") is not False
    speak = speak or (lambda t: _tts(t, lang)[0])
    events, gone, started = queue.Queue(), threading.Event(), time.time()
    pool = ThreadPoolExecutor(max_workers=3)

    def say(piece, **extra):
        piece = media_panels(split_hud(piece)[0])[0]
        if piece and not gone.is_set():
            events.put(({"type": "say", "text": piece, **extra}, pool.submit(speak, piece) if aloud else None))

    def panels(result):
        if result.get("hud") or result.get("open"):
            events.put(({"type": "panels", "hud": result.get("hud") or [], "open": result.get("open")}, None))

    def work():
        try:
            quick = (reflex(text, lang) or open_command(text, lang)) if image is None else None
            if quick:
                panels(quick)
                for piece in in_sentences(quick["text"]):
                    say(piece)
                return events.put(({"type": "done"}, None))
            if image is None and text and not req.get("agent"):
                spoke = False
                for piece in (stream or fast_stream)(text, lang, profile):
                    if gone.is_set():
                        return None
                    spoke = True
                    say(piece)
                if spoke:
                    return events.put(({"type": "done"}, None))
            if early:
                return events.put(({"type": "agent"}, None))
            if gone.is_set():
                return None
            if aloud:
                say(_WAIT.get(lang or ("id" if _ID_TEXT.search(text) else "en"), _WAIT["en"]), wait=True)
            result = (full or chat)(text, image, lang, quick=False)
            panels(result)
            for piece in in_sentences(result["text"]):
                say(piece)
            events.put(({"type": "done"}, None))
        except Exception as e:  # noqa: BLE001 - the page shows the reason
            logger.warning(f"[Voice] talk failed: {e}")
            events.put(({"type": "error", "error": str(e)[:500]}, None))

    threading.Thread(target=work, daemon=True, name="lrm-voice-talk").start()
    first = True
    try:
        while True:
            try:
                event, audio = events.get(timeout=10)
            except queue.Empty:
                yield b": still working\n\n"
                continue
            if audio is not None:
                try:
                    event["audio"] = base64.b64encode(audio.result()).decode()
                except Exception as e:  # noqa: BLE001 - the page speaks this sentence with the device voice
                    logger.warning(f"[Voice] no audio for a sentence: {type(e).__name__}: {str(e)[:120]}")
            if first and event["type"] == "say":
                first = False
                logger.info(f"[Voice] first words ready after {time.time() - started:.1f}s")
            event["seconds"] = round(time.time() - started, 2)
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()
            if event["type"] in ("done", "error", "agent"):
                return
    finally:
        gone.set()
        pool.shutdown(wait=False, cancel_futures=True)


def chat(text, image=None, lang=None, spoken_only=False, quick=True):
    from agent import lrm_personal
    from config import conf
    lrm_personal.ensure_agent()
    profile = lrm_personal.profile()
    if profile is None:
        raise RuntimeError("the personal assistant does not exist yet")
    # Deterministic quick asks skip the model entirely (not when a camera frame is attached).
    text = fix_names(text) if text else text
    known = reflex(text, lang) if image is None and quick else None
    if known is not None:
        return {"text": known["text"], "hud": known["hud"], "agent": {"id": profile.id, "name": profile.name}}
    opened = open_command(text, lang, spoken_only) if image is None and quick else None
    if opened is not None:
        return {**opened, "agent": {"id": profile.id, "name": profile.name}}
    if image is None and text and quick:
        said = fast_reply(text, lang, profile)
        if said:
            return {"text": said, "hud": [], "agent": {"id": profile.id, "name": profile.name}}
    if spoken_only:
        # The iPhone only plays the voice, so a hud block would be tokens nobody sees.
        parts = ["[Voice call from the owner's iPhone: answer at once in one to three short spoken sentences, like a person "
                 "talking; no lists, markdown or hud block; use tools only when the question needs them.]"]
    else:
        parts = ["[Voice conversation on the Personal page: answer at once in one to three short spoken sentences, like a person "
                 "talking; use tools only when the question needs them; put details in a ```hud block.]"]
    if lang:
        parts.append(f"[The owner spoke {({'id': 'Bahasa Indonesia', 'zh': 'Mandarin', 'en': 'English'}).get(lang, lang)}.]")
    if image:
        path = _save_image(image, profile.workspace)
        if path:
            parts.append(f"[The owner is showing you their camera; the frame is saved at {path}. Look at it with the vision tool.]")
    day_turns = _HISTORY["turns"] if _HISTORY["day"] == datetime.date.today().isoformat() else []
    if day_turns:
        said = "\n".join(f"{'Owner' if t['role'] == 'user' else 'You'}: {t['content']}" for t in day_turns[-6:])
        parts.append(f"[Earlier in this voice chat, answered without you:\n{said}]")
    parts.append(text or "What do you see?")
    port = int(conf().get("web_port") or os.environ.get("WEB_PORT") or 9899)
    day = datetime.date.today().isoformat()
    body = {"agent_id": profile.id, "conversation_id": f"lrm-voice:{profile.id}:{day}", "stream": False,
            "messages": [{"role": "user", "content": "\n".join(parts)}]}
    fast = voice_model()
    if fast:
        body["model"] = fast
        logger.info(f"[Voice] spoken turn on {fast}")
    else:
        logger.warning("[Voice] no fast model on offer; using the agent's own model (slower). Set LRMAGENT_VOICE_MODEL.")
    # A spoken answer is one to three short sentences; capping it keeps the reply, and so the voice, quick.
    cap = int(os.environ.get("LRMAGENT_VOICE_MAX_TOKENS", "220") or 0)
    if cap > 0:
        body["max_tokens"] = cap

    began = time.time()

    def ask(payload):
        request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", method="POST", data=json.dumps(payload).encode(),
                                         headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=900) as r:
            return str(json.loads(r.read())["choices"][0]["message"]["content"]).strip()
    try:
        try:
            answer = ask(body)
        except urllib.error.HTTPError as e:
            if not fast or e.code != 404:
                raise
            body.pop("model", None)  # the fast model went away: the agent's own model
            answer = ask(body)
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read() or b"{}").get("error", {}).get("message")
        except ValueError:
            why = None
        raise RuntimeError(why or f"the assistant answered {e.code}")
    logger.info(f"[Voice] spoken turn answered in {time.time() - began:.1f}s ({len(answer)} chars)")
    spoken, panels = split_hud(answer)
    spoken, media = media_panels(spoken, profile.workspace)
    panels = (media + panels)[:12]
    if text and spoken:
        _remember(day, text, spoken)
    return {"text": spoken, "hud": panels, "agent": {"id": profile.id, "name": profile.name}}


class LrmVoiceHandler:
    def GET(self):
        _require_auth()
        from agent import lrm_personal
        from urllib.parse import parse_qs
        query = parse_qs(web.ctx.env.get("QUERY_STRING", ""))
        if (query.get("op") or [""])[0] == "file":
            # Pictures Sora made (browser screenshots) shown in her panels; only inside her workspace.
            p = lrm_personal.profile()
            found = _workspace_file((query.get("f") or [""])[0], p.workspace) if p else None
            if found is None or (query.get("f") or [""])[0].startswith("/"):
                return _json("404 Not Found", {"error": "not found"})
            types = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
            web.header("Content-Type", types[found.suffix.lower()])
            web.header("Cache-Control", "private, max-age=3600")
            web.header("X-Content-Type-Options", "nosniff")
            return found.read_bytes()
        lrm_personal.ensure_agent()
        p = lrm_personal.profile()
        try:
            health = json.loads(_voice("/health", timeout=5)[0])
        except Exception as e:
            health = {"ok": False, "error": str(e)[:120]}
        return _json("200 OK", {"agent": {"id": p.id, "name": p.name} if p else None, "voice": health})

    def POST(self):
        _require_auth()
        # The query string only: web.input() would parse the body, and audio is not form text.
        from urllib.parse import parse_qs
        op = (parse_qs(web.ctx.env.get("QUERY_STRING", "")).get("op") or [""])[0]
        started = time.time()
        try:
            if op == "stt":
                try:
                    declared = int(web.ctx.env.get("CONTENT_LENGTH") or 0)
                except ValueError:
                    declared = -1
                if not 0 < declared <= 25 << 20:
                    return _json("400 Bad Request", {"error": "send 1 byte to 25 MB of audio"})
                data = web.data()
                if not data or len(data) > 25 << 20:
                    return _json("400 Bad Request", {"error": "send 1 byte to 25 MB of audio"})
                lang = web.ctx.env.get("HTTP_X_LANG") or ""
                from urllib.parse import quote
                prompt = quote(", ".join(vocabulary()) + ".")
                body, _ = _voice("/stt", data=data, headers={"Content-Type": "application/octet-stream", "X-Prompt": prompt,
                                                             **({"X-Early": "1"} if web.ctx.env.get("HTTP_X_EARLY") else {}),
                                                             **({"X-Lang": lang} if lang else {})}, timeout=300)
                result = json.loads(body)
                result["text"] = fix_names(result.get("text") or "")
                return _json("200 OK", result)
            req = json.loads(web.data() or b"{}")
            if op == "tts":
                body, headers = _tts(str(req.get("text") or ""), req.get("lang"), req.get("voice"))
                web.header("Content-Type", headers.get("Content-Type") or "audio/mpeg")
                web.header("X-Lang", headers.get("X-Lang") or "")
                return body
            if op == "talk":
                web.header("Content-Type", "text/event-stream; charset=utf-8")
                web.header("Cache-Control", "no-cache")
                web.header("X-Accel-Buffering", "no")
                return talk(req)
            if op == "chat":
                result = chat(str(req.get("text") or "").strip()[:4000], req.get("image"), req.get("lang"))
                result["seconds"] = round(time.time() - started, 1)
                return _json("200 OK", result)
            return _json("404 Not Found", {"error": "unknown op"})
        except urllib.error.HTTPError as e:
            try:
                why = json.loads(e.read() or b"{}").get("error")
            except ValueError:
                why = None
            return _json("502 Bad Gateway", {"error": f"voice service: {why or e.code}"})
        except urllib.error.URLError as e:
            return _json("503 Service Unavailable", {"error": f"The voice service is not reachable ({e.reason})."})
        except Exception as e:
            logger.warning(f"[Voice] {op} failed: {e}")
            return _json("500 Internal Server Error", {"error": str(e)[:1500]})


# The personal assistant exists from the first start, so it shows up on the Agents page.
try:
    from agent import lrm_personal as _p
    _p.ensure_agent()
    _p.ensure_preferences()
except Exception as _e:  # never stop the console from starting
    logger.warning(f"[Personal] not created at start: {_e}")

# Who does what: descriptions, Lorium's name, teammates in every profile and the vault (hourly).
try:
    from agent import lrm_team as _team
    _team.start_background()
except Exception as _e:
    logger.warning(f"[Team] not started: {_e}")
