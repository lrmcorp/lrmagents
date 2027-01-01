"""Standalone tests for the Personal-page voice helpers (python3 test_lrm_voice.py).

reflex() answers the current time/date without a model; split_hud() pulls the HUD block out
of an answer. The in-container modules the handler imports are stubbed so this runs anywhere.
"""
import json
import os
import re
import sys
import types


def _mod(name):
    m = types.ModuleType(name)
    sys.modules[name] = m
    return m


_mod("web")
_mod("common")
_mod("common.log").logger = types.SimpleNamespace(
    warning=lambda *a, **k: None, info=lambda *a, **k: None, debug=lambda *a, **k: None)
_common = _mod("channel")
_mod("channel.web")
_mod("channel.web.core")
_mod("channel.web.core._common")._require_auth = lambda *a, **k: None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lrm_voice_api as _voice_src  # noqa: E402

PASS = {"n": 0, "f": 0}


def check(name, ok):
    PASS["n"] += 1
    if ok:
        print(f"ok   {name}")
    else:
        PASS["f"] += 1
        print(f"FAIL {name}")


def rx(name, text, lang, pattern):
    r = _voice_src.reflex(text, lang)
    check(name, r is not None and bool(re.match(pattern, r["text"])) and r["hud"] == [])


def none(name, text, lang=None):
    check(name, _voice_src.reflex(text, lang) is None)


# Greetings and thanks, as iPhone dictation writes them.
rx("greet id how", "Halo, bagaimana kabarmu?", None, r"^Halo, kabar saya baik\. Ada yang bisa saya bantu\?$")
rx("greet id apa kabar", "apa kabar", None, r"^Halo, kabar saya baik\.")
rx("greet id sora", "Hai Sora", None, r"^Halo\. Ada yang bisa saya bantu\?$")
rx("greet id pagi", "Selamat pagi Sora, apa kabar?", None, r"^Selamat pagi, kabar saya baik\.")
rx("greet en", "Hello, how are you?", None, r"^Hi, I'm doing well\.")
rx("greet en morning", "good morning", None, r"^Good morning\. What can I do for you\?$")
rx("thanks id", "Terima kasih, Sora.", None, r"^Sama-sama\.")
rx("thanks en", "thank you", None, r"^You're welcome\.")
none("greeting with a question", "halo, ada meeting apa besok?")
none("kabar of a branch", "bagaimana kabar cabang Bekasi?")
none("plain ok", "ok")

# Time and date, English and Bahasa Indonesia.
rx("time en", "what time is it", None, r"^It's \d{2}:\d{2}\.$")
rx("time en short", "the time?", None, r"^It's \d{2}:\d{2}\.$")
rx("time id", "jam berapa", None, r"^Sekarang jam \d{2}:\d{2}\.$")
rx("time id sekarang", "jam berapa sekarang?", None, r"^Sekarang jam \d{2}:\d{2}\.$")
rx("time en forced", "jam berapa", "en", r"^It's \d{2}:\d{2}\.$")
rx("date en", "what's the date", None, r"^Today is \w+, \d{2}-\d{2}-\d{4}\.$")
rx("date en today", "what day is it today?", None, r"^Today is \w+, \d{2}-\d{2}-\d{4}\.$")
rx("date id", "hari apa ini", None, r"^Hari ini \w+, \d{2}-\d{2}-\d{4}\.$")
rx("date id tanggal", "tanggal berapa hari ini", None, r"^Hari ini \w+, \d{2}-\d{2}-\d{4}\.$")

# Not the current time/date: these must go to the model, not be hijacked.
none("meeting time en", "what time do we meet tomorrow")
none("meeting time id", "jam berapa meeting besok")
none("date in sentence", "can you move the date of the dentist")
none("empty", "")
rx("greeting answered at once", "hey sora how are you", None, r"^Hi, I'm doing well\.")
none("long", "what time is it in Tokyo right now and also in London please")

# HUD split: the spoken text is clean, only known panel types survive.
sp, pn = _voice_src.split_hud('All good today.\n```hud\n[{"type":"stat","title":"Steps","value":"8,214"},'
                              '{"type":"bogus","x":1},{"type":"list","title":"Next","items":["A","B"]}]\n```')
check("hud spoken clean", sp == "All good today.")
check("hud panels filtered", [p["type"] for p in pn] == ["stat", "list"])
check("hud link panel kept", [p["type"] for p in _voice_src.split_hud(
    'See.\n```hud\n[{"type":"link","title":"Docs","url":"https://example.com"}]\n```')[1]] == ["link"])
check("hud none", _voice_src.split_hud("Just talking, no panels.") == ("Just talking, no panels.", []))
check("hud cut by max_tokens not spoken", _voice_src.split_hud('All good.\n```hud\n[{"type":"stat","ti') == ("All good.", []))
check("closed hud kept, cut one dropped", _voice_src.split_hud(
    'Hi.\n```hud\n{"type":"stat","label":"a","value":"1"}\n```\nMore.\n```hud\n[{"ty') == ("Hi.\n\nMore.", [{"type": "stat", "label": "a", "value": "1"}]))
check("other unclosed fence not spoken", _voice_src.split_hud("Here:\n```json\n{\"a\": 1") == ("Here:", []))
check("closed fence kept", _voice_src.split_hud("Run ```ls``` then go.")[0] == "Run ```ls``` then go.")
check("hud bad json ignored", _voice_src.split_hud("Hi.\n```hud\nnot json\n```")[0] == "Hi.")


# Fast lane: the model's own answer, or a hand-off to the full agent.
import tempfile  # noqa: E402
_conf = {"deepseek_api_key": "sk-test"}
_mod("config").conf = lambda: _conf
_ws = tempfile.mkdtemp()
open(os.path.join(_ws, "USER.md"), "w").write("Owner name: Budi.")
_prof = types.SimpleNamespace(id="personal", name="Sora", workspace=_ws)
_sent = []


def _post(answer):
    def post(body):
        _sent.append(body)
        return {"choices": [{"message": {"content": answer}}]}
    return post


_voice_src._HISTORY.update(day="", turns=[])
got = _voice_src.fast_reply("Siapa nama saya?", "id", _prof, post=_post("Nama Anda Budi."))
check("fast lane answers", got == "Nama Anda Budi.")
check("fast lane prompt has the owner's notes and language", "Owner name: Budi." in _sent[-1]["messages"][0]["content"]
      and "Bahasa Indonesia" in _sent[-1]["messages"][0]["content"])
_voice_src.fast_reply("Dan kabarmu?", None, _prof, post=_post("Baik."))
check("fast lane keeps the conversation", [m["content"] for m in _sent[-1]["messages"][1:]] ==
      ["Siapa nama saya?", "Nama Anda Budi.", "Dan kabarmu?"])
check("hand-off to the agent", _voice_src.fast_reply("Ada email baru?", None, _prof, post=_post("[[AGENT]]")) is None)
check("bare AGENT is a hand-off too", _voice_src.fast_reply("Cek kalender", None, _prof, post=_post("AGENT")) is None)
check("a word containing agent is not", _voice_src.fast_reply("Apa itu travel agent?", None, _prof, post=_post("Travel agent adalah agen perjalanan.")) is not None)


def _boom(body):
    raise OSError("network down")


check("fast lane failure falls back", _voice_src.fast_reply("Halo", None, _prof, post=_boom) is None)
_conf.pop("deepseek_api_key")
check("no key, no fast lane", _voice_src.fast_reply("Halo", None, _prof, post=_post("x")) is None)


# Markdown pictures and links: panels, never spoken; local files only from the workspace.
_shot_dir = os.path.join(_ws, "tmp"); os.makedirs(_shot_dir, exist_ok=True)
open(os.path.join(_shot_dir, "screenshot_006768d8.png"), "wb").write(b"\x89PNG")
reply = ("Aku cek dulu websitenya. ![screenshot_006768d8.png](" + os.path.join(_shot_dir, "screenshot_006768d8.png") + ") "
         "Ini tampilannya, lihat [jadwal kelas](https://example.com/jadwal). File di /home/agent/cow/x.txt juga.")
said, panels = _voice_src.media_panels(reply, _ws)
check("no markdown or path is spoken", said == "Aku cek dulu websitenya. Ini tampilannya, lihat jadwal kelas. File di juga.")
check("screenshot becomes an image panel", panels[0] == {"type": "image", "title": "Screenshot", "url": "/api/lrm/voice?op=file&f=tmp/screenshot_006768d8.png"})
check("web link becomes a link panel", panels[1] == {"type": "link", "title": "jadwal kelas", "url": "https://example.com/jadwal"})
outside = tempfile.mkdtemp(); open(os.path.join(outside, "x.png"), "wb").write(b"x")
check("pictures outside the workspace are not shown", _voice_src.media_panels("![a](" + os.path.join(outside, "x.png") + ")", _ws) == ("", []))
check("no climbing out of the workspace", _voice_src._workspace_file("../" + os.path.basename(outside) + "/x.png", _ws) is None)
check("only pictures are served", _voice_src._workspace_file("USER.md", _ws) is None)
check("web pictures stay as they are", _voice_src.media_panels("![Logo](https://example.com/a.png)")[1] == [{"type": "image", "title": "Logo", "url": "https://example.com/a.png"}])


# Misheard names are fixed; ordinary words are left alone.
names = ["Lorium", "Sora", "DD Surabaya", "Liando Reyfort Management"]
check("Morium -> Lorium", _voice_src.fix_names("Coba kamu punya akses untuk Morium langsung", names) == "Coba kamu punya akses untuk Lorium langsung")
check("Surabya -> Surabaya", _voice_src.fix_names("laporan cabang Surabya", names) == "laporan cabang Surabaya")
check("ordinary words stay", _voice_src.fix_names("Tolong cek laporan forum sekarang", names) == "Tolong cek laporan forum sekarang")


# "Open this site" and "play this song" (idea from JARVIS-AI-Assistant).
def opens(text, url, lang=None):
    r = _voice_src.open_command(text, lang)
    check(f"open: {text!r}", (r or {}).get("open") == url and (not url or r["hud"][0]["url"] == url))


opens("Buka YouTube.", "https://www.youtube.com/")
opens("Hey Sora, tolong buka Google Maps dong", "https://www.google.com/maps")
opens("open instagram", "https://www.instagram.com/")
opens("Putar lagu Bohemian Rhapsody", "https://www.youtube.com/results?search_query=Bohemian%20Rhapsody")
opens("putarkan lagu Tulus di Spotify", "https://open.spotify.com/search/Tulus")
opens("play music", "https://www.youtube.com/results?search_query=music")
opens("play Coldplay on YouTube", "https://www.youtube.com/results?search_query=Coldplay")
opens("cari resep rendang di youtube", "https://www.youtube.com/results?search_query=resep%20rendang")
opens("putar lagu A&B?x=1#y", "https://www.youtube.com/results?search_query=A%26B%20x%201%20y")
for said in ("buka laporan Daily Dose hari ini", "buka data member", "buka evil.com", "play the last voice note", "jam berapa buka daily dose",
             "cari email dari Ana", "putar balik di depan", ""):
    opens(said, None)
check("open: English reply", _voice_src.open_command("open youtube")["text"] == "Here's YouTube.")
call = _voice_src.open_command("buka youtube", None, True)
check("open: a voice-only call says it can't", "open" not in call and call["hud"] == [] and "tidak bisa" in call["text"])

# A spoken turn as a stream (op=talk).
V = _voice_src
check("first piece ends at a sentence", V.take_sentence("Halo Budi. Apa", True) == ("Halo Budi.", "Apa"))
check("a number is not cut", V.take_sentence("Totalnya Rp 1.500.000 untuk", True)[0] == "")
check("an unfinished sentence waits", V.take_sentence("Halo Budi.", True)[0] == "")
check("a long first sentence starts at a comma", V.take_sentence("Kalau menurut saya yang paling penting itu tidur cukup, lalu", True)[1] == "lalu")
check("whole text in pieces", " ".join(V.in_sentences("Oke siap. Ini dia. Yang ketiga panjang sekali kalimatnya. Akhir")) == "Oke siap. Ini dia. Yang ketiga panjang sekali kalimatnya. Akhir")


class _Lines(list):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def _sse(*parts):
    def opener(body):
        _sent.append(body)
        return _Lines([b"data: " + json.dumps({"choices": [{"delta": {"content": p}}]}).encode() + b"\n" for p in parts] + [b"\n", b"data: [DONE]\n"])
    return opener


_conf["deepseek_api_key"] = "sk-test"
V._HISTORY.update(day="", turns=[])
check("stream: pieces in order", list(V.fast_stream("Halo", "id", _prof, _sse("Halo ", "Budi. ", "Aku baik", " sekali hari ini."))) == ["Halo Budi.", "Aku baik sekali hari ini."])
check("stream: remembered", V._HISTORY["turns"][-1]["content"] == "Halo Budi. Aku baik sekali hari ini.")
check("stream: no reasoning pass", _sent[-1]["stream"] and _sent[-1]["thinking"] == {"type": "disabled"})
for marker in (("[[", "AGENT", "]]"), ("AGENT",), ("[[AGENT]]",)):
    check(f"stream: hand-off {marker}", list(V.fast_stream("Email?", "id", _prof, _sse(*marker))) == [])
check("stream: short answers arrive", list(V.fast_stream("Ya?", "id", _prof, _sse("Ag", "ak."))) == ["Agak."])


def _down(body):
    raise OSError("down")


check("stream: failure is silent", list(V.fast_stream("Halo", "id", _prof, _down)) == [])

_lp = _mod("agent.lrm_personal"); _lp.ensure_agent = lambda: None; _lp.profile = lambda: _prof
_mod("agent") if "agent" not in sys.modules else None
sys.modules["agent"].lrm_personal = _lp
FULL = []


def _full(text, image, lang, quick):
    FULL.append((text, quick))
    return {"text": "Ada dua email. Keduanya dari bank.", "hud": [{"type": "stat"}]}


def events(req, pieces=(), speak=lambda t: t.encode()):
    out = [json.loads(e[6:]) for e in V.talk(req, lambda *a: iter(pieces), _full, speak) if e.startswith(b"data")]
    return [(e["type"], base64.b64decode(e.get("audio", "")).decode() or e.get("text")) for e in out]


import base64  # noqa: E402
check("talk: sentences with audio", events({"text": "Halo apa itu pilates"}, ["Satu.", "Dua."]) == [("say", "Satu."), ("say", "Dua."), ("done", None)])
check("talk: early turn never reaches the agent", events({"text": "cek email", "early": True}) == [("agent", None)] and FULL == [])
check("talk: the agent's turn says it is checking first", events({"text": "tolong cek email saya", "lang": "id", "agent": True}, ["x"]) ==
      [("say", "Sebentar, saya cek dulu."), ("panels", None), ("say", "Ada dua email."), ("say", "Keduanya dari bank."), ("done", None)] and FULL == [("tolong cek email saya", False)])


def _mute(t):
    raise OSError("voice down")


check("talk: no voice still gives the text", events({"text": "Halo apa itu pilates"}, ["Satu."], _mute) == [("say", "Satu."), ("done", None)])
check("talk: muted makes no audio", events({"text": "apa itu pilates", "audio": False}, ["Satu."], _mute) == [("say", "Satu."), ("done", None)])
check("talk: known questions are instant", events({"text": "buka youtube"}, ["x"])[0][0] == "panels")

print("FAILED" if PASS["f"] else "ALL PASSED")
sys.exit(1 if PASS["f"] else 0)
