"""LRMagent voice service (internal, Docker network only).

POST /stt   body: audio (any format ffmpeg/PyAV reads: webm, ogg, m4a, wav)
            -> {"text", "language", "duration"}          (faster-whisper, multilingual)
POST /tts   {"text", "lang"?: "en"|"zh"|"id", "voice"?, "speed"?, "format"?: "wav"|"ogg"|"mp3"}
            -> audio                                        (Kokoro 82M, int8)
GET  /health, /voices
Every call but /health needs "Authorization: Bearer <COWAGENT_API_TOKEN>".

Languages: English and Mandarin use Kokoro's native voices; Bahasa Indonesia is spoken
with Indonesian phonemes (espeak-ng) on a Kokoro voice, as Kokoro has no Indonesian speaker.
"""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import uuid
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODELS = os.environ.get("MODELS", "/models")
TOKEN = os.environ.get("COWAGENT_API_TOKEN", "")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
KOKORO = {
    "kokoro-v1.0.int8.onnx": ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.int8.onnx",
                              "ae315a79b623f244700e4afb9246c46a26066782e049ba174bf3ba433970ee9c"),
    "voices-v1.0.bin": ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin",
                        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"),
}
# Default voice per language; any Kokoro voice name can be asked for instead.
VOICES = {"en": ("af_heart", "en-us"), "zh": ("zf_xiaoxiao", "cmn"), "id": ("af_heart", "id")}
LANG_CODE = {"en": "en-us", "en-gb": "en-gb", "zh": "cmn", "id": "id", "ms": "id"}
MAX_TEXT = 4000

_lock = threading.Lock()
_kokoro = None
_whisper = None
_stt_lock = threading.Lock()
_tts_lock = threading.Lock()


def _fetch(name):
    path = os.path.join(MODELS, name)
    url, sha = KOKORO[name]
    if os.path.exists(path):
        return path
    tmp = path + ".part"
    with urllib.request.urlopen(url, timeout=600) as r, open(tmp, "wb") as f:
        digest = hashlib.sha256()
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            f.write(chunk)
    if digest.hexdigest() != sha:
        os.remove(tmp)
        raise RuntimeError(f"{name}: checksum mismatch")
    os.replace(tmp, path)
    return path


def kokoro():
    global _kokoro
    with _lock:
        if _kokoro is None:
            from kokoro_onnx import Kokoro
            _kokoro = Kokoro(_fetch("kokoro-v1.0.int8.onnx"), _fetch("voices-v1.0.bin"))
        return _kokoro


def whisper():
    global _whisper
    with _lock:
        if _whisper is None:
            from faster_whisper import WhisperModel
            _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", download_root=os.path.join(MODELS, "whisper"),
                                    cpu_threads=int(os.environ.get("OMP_NUM_THREADS", "2")))
        return _whisper


# Language
_ID_WORDS = set("""yang dan di ini itu aku saya kamu anda tidak apa sudah akan bisa untuk dengan dari ke juga ada
mau tolong terima kasih bagaimana kenapa kapan dimana siapa berapa hari ini besok kemarin sekarang nanti tapi atau
karena jadi lagi sama banget gak nggak enggak dong ya kok sih deh nih buat bikin lihat cari kirim laporan rapat""".split())


def detect_lang(text):
    if re.search(r"[一-鿿]", text):
        return "zh"
    words = re.findall(r"[a-zA-Z]+", text.lower())
    if not words:
        return "en"
    hits = sum(1 for w in words if w in _ID_WORDS)
    return "id" if hits / len(words) >= 0.15 or hits >= 3 else "en"


def clean_for_speech(text):
    """Markdown and links are read badly: keep the words."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"```.*\Z", " ", text, flags=re.S)  # unclosed fence of a cut-off reply
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " link ", text)
    text = re.sub(r"[*_`#>|~]+", " ", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    return re.sub(r"\s+", " ", text).strip()


def chunks(text, limit=320):
    """Sentences, packed up to `limit` characters, so long answers synthesise piece by piece."""
    parts = re.split(r"(?<=[.!?。！？])\s+|(?<=[。！？])", text)
    out, cur = [], ""
    for p in (x.strip() for x in parts):
        if not p:
            continue
        if len(cur) + len(p) + 1 > limit and cur:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur} {p}".strip()
    if cur:
        out.append(cur)
    return out


def synthesize(text, lang=None, voice=None, speed=1.0):
    import numpy as np
    text = clean_for_speech(text)[:MAX_TEXT]
    if not text:
        raise ValueError("nothing to say")
    lang = lang if lang in VOICES or lang in LANG_CODE else detect_lang(text)
    default_voice, code = VOICES.get(lang, VOICES["en"])
    code = LANG_CODE.get(lang, code)
    voice = voice or default_voice
    k = kokoro()
    if voice not in k.get_voices():
        voice = default_voice
    pieces, rate = [], 24000
    with _tts_lock:
        for part in chunks(text):
            samples, rate = k.create(part, voice=voice, speed=max(0.6, min(1.6, float(speed or 1.0))), lang=code)
            pieces.append(samples)
            pieces.append(np.zeros(int(rate * 0.12), dtype=samples.dtype))
    return np.concatenate(pieces), rate, lang, voice


# Google Cloud Chirp 3 HD: natural voices with a free monthly character quota. Kokoro stays the
# fallback when there is no key, Google fails, or this month's quota is nearly used up.
GOOGLE_KEY = os.environ.get("GOOGLE_TTS_API_KEY", "").strip()
GOOGLE_VOICE = os.environ.get("GOOGLE_TTS_VOICE", "Callirrhoe").strip() or "Callirrhoe"
GOOGLE_RATE = float(os.environ.get("GOOGLE_TTS_RATE", "1.1") or 1.0)
# Kept well under Google's free monthly quota: a monthly cap, a daily cap so one busy day cannot use up
# the month, and long texts left to Kokoro. Past any of them Kokoro speaks, so it stays free.
GOOGLE_LIMIT = int(os.environ.get("GOOGLE_TTS_MONTHLY_CHARS", "500000") or 0)
GOOGLE_DAILY = int(os.environ.get("GOOGLE_TTS_DAILY_CHARS", "25000") or 0)
GOOGLE_MAX_TEXT = int(os.environ.get("GOOGLE_TTS_MAX_TEXT", "600") or 0)
GOOGLE_LOCALE = {"id": "id-ID", "en": "en-US", "zh": "cmn-CN"}
GOOGLE_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
_USAGE = os.path.join(MODELS, "google_tts_usage.json")
_CACHE = os.path.join(MODELS, "tts-cache")
_usage_lock = threading.Lock()


def _read_usage():
    try:
        with open(_USAGE) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    month, day = time.strftime("%Y-%m"), time.strftime("%Y-%m-%d")
    return {"month": month, "chars": int(d.get("chars", 0)) if d.get("month") == month else 0,
            "day": day, "day_chars": int(d.get("day_chars", 0)) if d.get("day") == day else 0}


def google_usage():
    """Characters sent to Google this calendar month."""
    return _read_usage()["chars"]


def google_today():
    return _read_usage()["day_chars"]


def _add_usage(n):
    with _usage_lock:
        d = _read_usage()
        d["chars"] += n
        d["day_chars"] += n
        tmp = _USAGE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, _USAGE)


def _cache_path(name, rate, text):
    return os.path.join(_CACHE, hashlib.sha256(f"{name}|{rate}|{text}".encode()).hexdigest() + ".wav")


def _cache_put(path, audio):
    try:
        os.makedirs(_CACHE, exist_ok=True)
        with open(path + ".tmp", "wb") as f:
            f.write(audio)
        os.replace(path + ".tmp", path)
        files = sorted((os.path.join(_CACHE, n) for n in os.listdir(_CACHE) if n.endswith(".wav")), key=os.path.getmtime)
        for old in files[:-300]:
            os.remove(old)
    except OSError:
        pass


def google_request(text, lang, voice=None, rate=None):
    """The Text-to-Speech request body for one answer."""
    locale = GOOGLE_LOCALE.get(lang, "en-US")
    body = {"input": {"text": text},
            "voice": {"languageCode": locale, "name": f"{locale}-Chirp3-HD-{voice or GOOGLE_VOICE}"},
            "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000}}
    rate = GOOGLE_RATE if rate is None else float(rate)
    if abs(rate - 1.0) > 0.01:
        body["audioConfig"]["speakingRate"] = max(0.7, min(1.5, rate))
    return body


def synthesize_google(text, lang=None, voice=None, rate=None, post=None):
    """(wav bytes, lang, voice name) from Chirp 3 HD; raises so the caller can fall back to Kokoro."""
    text = clean_for_speech(text)[:MAX_TEXT]
    if not text:
        raise ValueError("nothing to say")
    if not GOOGLE_KEY:
        raise RuntimeError("no Google key")
    lang = lang if lang in GOOGLE_LOCALE else detect_lang(text)
    body = google_request(text, lang, voice, rate)
    # The same sentence again (a greeting, "Sekarang jam …") is served from disk and costs nothing.
    cached = _cache_path(body["voice"]["name"], body["audioConfig"].get("speakingRate", 1.0), text)
    if os.path.exists(cached):
        with open(cached, "rb") as f:
            return f.read(), lang, body["voice"]["name"]
    if GOOGLE_MAX_TEXT and len(text) > GOOGLE_MAX_TEXT:
        raise RuntimeError("long text: spoken by Kokoro to save the free quota")
    if GOOGLE_LIMIT and google_usage() + len(text) > GOOGLE_LIMIT:
        raise RuntimeError("this month's Google allowance is used up")
    if GOOGLE_DAILY and google_today() + len(text) > GOOGLE_DAILY:
        raise RuntimeError("today's Google allowance is used up")
    post = post or _google_post
    try:
        audio = post(body)
    except urllib.error.HTTPError as e:
        # A voice that does not take a speaking rate: try once at normal speed.
        if e.code != 400 or "speakingRate" not in body["audioConfig"]:
            raise
        body["audioConfig"].pop("speakingRate")
        audio = post(body)
    _add_usage(len(text))
    if len(text) <= 200:
        _cache_put(cached, audio)
    return audio, lang, body["voice"]["name"]


def _google_post(body):
    # The key goes in a header, so it never shows up in a URL or a log line.
    request = urllib.request.Request(GOOGLE_URL, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-Goog-Api-Key": GOOGLE_KEY})
    with urllib.request.urlopen(request, timeout=20) as r:
        return base64.b64decode(json.loads(r.read())["audioContent"])


def encode(samples, rate, fmt):
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, samples, rate, format="WAV", subtype="PCM_16")
    return wav_as(buf.getvalue(), fmt)


def wav_as(wav, fmt):
    """WAV bytes as the requested format: wav as is, ogg/opus for WhatsApp, mp3 for the iPhone (a tenth of the WAV size)."""
    codecs = {"ogg": (["-c:a", "libopus", "-b:a", "32k", "-f", "ogg"], "audio/ogg; codecs=opus"),
              "mp3": (["-c:a", "libmp3lame", "-b:a", "48k", "-f", "mp3"], "audio/mpeg")}
    if fmt not in codecs:
        return wav, "audio/wav"
    args, ctype = codecs[fmt]
    proc = subprocess.run(["ffmpeg", "-v", "error", "-f", "wav", "-i", "pipe:0", "-ac", "1", *args, "pipe:1"],
                          input=wav, capture_output=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode()[:200])
    return proc.stdout, ctype


def decode(data):
    """Any recording (webm/opus from Chrome, mp4/aac from Safari, ogg, wav) -> 16 kHz mono float32.

    ffmpeg does the decoding: faster-whisper's own decoder (PyAV) changes its API between
    releases, and a browser recording should never fail on that."""
    import numpy as np
    with tempfile.NamedTemporaryFile(suffix=".audio") as f:
        f.write(data)
        f.flush()
        proc = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", f.name, "-f", "s16le", "-ac", "1", "-ar", "16000", "pipe:1"],
                              capture_output=True, timeout=120)
    if proc.returncode != 0 or not proc.stdout:
        raise ValueError("could not read that recording: " + proc.stderr.decode(errors="replace")[:160].strip())
    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


GROQ_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_STT_MODEL", "whisper-large-v3-turbo")
_GROQ_LANG = {"indonesian": "id", "malay": "id", "javanese": "id", "english": "en", "chinese": "zh", "mandarin": "zh"}
DEFAULT_PROMPT = "LRMagent, Lorium, Sora, Reyner, Liando Reyfort Management."


def transcribe_groq(data, lang=None, prompt=None, post=None):
    """Whisper large-v3-turbo on Groq: far more accurate than the local small model and back in
    well under a second. The prompt carries names the owner uses (agents, branches)."""
    boundary = "lrm" + uuid.uuid4().hex
    fields = {"model": GROQ_MODEL, "response_format": "verbose_json", "temperature": "0", "prompt": (prompt or DEFAULT_PROMPT)[:800]}
    if lang:
        fields["language"] = lang
    body = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.webm"\r\n'
             f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    if post is None:
        request = urllib.request.Request("https://api.groq.com/openai/v1/audio/transcriptions", data=body, method="POST",
                                         headers={"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": f"multipart/form-data; boundary={boundary}",
                                                  # Groq's edge refuses Python's default User-Agent with a 403.
                                                  "User-Agent": "lrmagent-voice/1.0"})
        with urllib.request.urlopen(request, timeout=20) as r:
            reply = json.loads(r.read())
    else:
        reply = post(body, boundary)
    language = str(reply.get("language") or lang or "").lower()
    return {"text": str(reply.get("text") or "").strip(), "language": _GROQ_LANG.get(language, language[:2]),
            "duration": round(float(reply.get("duration") or 0), 2), "engine": "groq"}


def transcribe(data, lang=None, prompt=None, cloud_only=False):
    if cloud_only and not GROQ_KEY:
        raise RuntimeError("no cloud speech-to-text")
    if GROQ_KEY:
        try:
            return transcribe_groq(data, lang, prompt)
        except Exception as e:  # noqa: BLE001 - the local model answers instead
            if cloud_only:
                raise
            why = getattr(e, "read", lambda: b"")()[:200].decode(errors="replace")
            print(f"[voice] Groq speech-to-text unavailable, using the local model: {type(e).__name__}: {str(e)[:120]} {why}", flush=True)
    audio = decode(data)
    with _stt_lock:
        # Fast settings for short spoken requests: one beam, no timestamps, no carrying text
        # between segments, silence skipped.
        segments, info = whisper().transcribe(audio, language=lang or None, vad_filter=True, beam_size=1, best_of=1,
                                              without_timestamps=True, condition_on_previous_text=False,
                                              initial_prompt=(prompt or DEFAULT_PROMPT)[:400])
        text = " ".join(s.text.strip() for s in segments).strip()
    language = {"ms": "id", "jw": "id"}.get(info.language, info.language)
    return {"text": text, "language": language, "duration": round(info.duration, 2), "engine": "local"}


# Http
class Handler(BaseHTTPRequestHandler):
    server_version = "lrm-voice"

    def log_message(self, fmt, *args):  # quiet: no request lines with text in them
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorised(self):
        given = self.headers.get("Authorization", "").replace("Bearer ", "", 1).strip()
        return bool(TOKEN) and hmac.compare_digest(given.encode("utf-8", "surrogateescape"), TOKEN.encode("utf-8", "surrogateescape"))

    def _body(self, limit):
        size = int(self.headers.get("Content-Length") or 0)
        if size < 0 or size > limit:
            raise ValueError("too large")
        return self.rfile.read(size)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True, "tts_loaded": _kokoro is not None, "stt_loaded": _whisper is not None, "whisper": WHISPER_MODEL, "stt_cloud": bool(GROQ_KEY),
                                    "google": bool(GOOGLE_KEY), "google_voice": GOOGLE_VOICE, "google_chars": google_usage(), "google_limit": GOOGLE_LIMIT,
                                    "google_today": google_today(), "google_daily": GOOGLE_DAILY})
        if not self._authorised():
            return self._send(403, {"error": "internal endpoint"})
        if self.path == "/voices":
            return self._send(200, {"defaults": {k: v[0] for k, v in VOICES.items()}, "voices": sorted(kokoro().get_voices())})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._authorised():
            return self._send(403, {"error": "internal endpoint"})
        started = time.time()
        try:
            if self.path.startswith("/stt"):
                lang = self.headers.get("X-Lang") or None
                prompt = urllib.parse.unquote(self.headers.get("X-Prompt") or "") or None
                # X-Early: a first try while the owner may still be talking; not worth the slow local model.
                result = transcribe(self._body(25 << 20), lang, prompt, bool(self.headers.get("X-Early")))
                result["seconds"] = round(time.time() - started, 2)
                return self._send(200, result)
            if self.path == "/tts":
                req = json.loads(self._body(64 << 10) or b"{}")
                fmt = req.get("format") or "wav"
                # Google only when asked for (Sora's own page); WhatsApp voice notes and the rest stay on Kokoro.
                engine = str(req.get("engine") or "").lower()
                data = None
                if engine in ("google", "google-only") and GOOGLE_KEY:
                    try:
                        wav, lang, voice = synthesize_google(str(req.get("text") or ""), req.get("lang"), req.get("gvoice"), req.get("rate"))
                        data, ctype = wav_as(wav, fmt)
                    except ValueError:
                        raise
                    except Exception as e:  # noqa: BLE001 - Kokoro answers instead
                        if engine == "google-only":
                            raise
                        print(f"[voice] Google TTS unavailable, using Kokoro: {type(e).__name__}: {str(e)[:120]}", flush=True)
                if data is None:
                    samples, rate, lang, voice = synthesize(str(req.get("text") or ""), req.get("lang"), req.get("voice"), req.get("speed") or 1.0)
                    data, ctype = encode(samples, rate, fmt)
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Lang", lang)
                self.send_header("X-Voice", voice)
                self.end_headers()
                self.wfile.write(data)
                return None
            return self._send(404, {"error": "not found"})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001 - the caller gets a reason, the service keeps running
            return self._send(500, {"error": f"{type(e).__name__}: {e}"[:300]})


def warm():
    # Load both models in the background so the first question is not slow.
    for load in (kokoro, whisper):
        try:
            load()
        except Exception as e:  # noqa: BLE001
            print(f"[voice] {load.__name__} not loaded yet: {e}", flush=True)


if __name__ == "__main__":
    threading.Thread(target=warm, daemon=True).start()
    port = int(os.environ.get("PORT", "8095"))
    print(f"[voice] listening on {port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
