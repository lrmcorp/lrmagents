"""KARYAWAN BARU: register a new employee in the HRD system over WhatsApp with Lorium. Code decides, never the model.

- Starts when someone writes "KARYAWAN BARU" in a private chat with Lorium's number. Allowed: the owner and
  LRMAGENT_HR_NUMBERS (approvers), active employees by the HRD by-phone lookup, and an unknown number
  registering itself (its No WA must be the sender's number; 3 drafts per number per day).
- The filled form is parsed here, checked against the HRD options, and asked back field by field.
- An approver's OK creates the account. Anyone else's OK sends the summary with a code (K1, K2, ... monthly)
  to the approvers, and only "OK K3" / "TOLAK K3 alasan" from an approver decides it.
- On success the employee gets their login on WhatsApp (password 12345678, to change at first login).
- Every result is logged to Drive AI/Karyawan without password, salary or phone numbers.
- NIK, NPWP and bank numbers are never taken over WhatsApp. The client can only read options and create.
Off unless LRMAGENT_HRD_API_BASE and LRMAGENT_HRD_API_TOKEN are set.
Installed as agent/lrm_hr_register.py; the gateway reaches it through /api/lrm/approvals (op "hr").
"""
import datetime
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from common.log import logger

API_BASE = os.environ.get("LRMAGENT_HRD_API_BASE", "https://hrd.hrgroup.id").strip().rstrip("/")
API_TOKEN = os.environ.get("LRMAGENT_HRD_API_TOKEN", "").strip()
API_PATH = "/api/v1/agent/employees"
AGENT = os.environ.get("LORIUM_AGENT", "default").strip() or "default"
OWNER_NAME = os.environ.get("LRMAGENT_OWNER_NAME", "Reyner").strip() or "Reyner"
FOLDER = os.environ.get("LRMAGENT_DRIVE_FOLDER", "18ZtqKQ3WzE_OXoZsr3ZXnAfvulbb3zzC").strip()
GATEWAY = os.environ.get("WHATSAPP_GATEWAY_URL", "http://whatsapp-gateway:8080").rstrip("/")
PASSWORD = "12345678"  # the HRD system's first password; the employee must change it

DRAFT_TTL = 24 * 3600
PENDING_TTL = 7 * 86400
DAILY_STARTS = 3
OPTIONS_TTL = 600
WIB = datetime.timezone(datetime.timedelta(hours=7))
MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]

_lock = threading.RLock()
STATE_FILE = None  # tests point this at a temp file


def _numbers(raw):
    """LRMAGENT_HR_NUMBERS: "62812...,62813...:Ana" -> {phone: name}."""
    out = {}
    for part in str(raw or "").split(","):
        num, _, name = part.partition(":")
        num = phone_norm(num)
        if num:
            out[num] = name.strip()
    return out


def enabled():
    return bool(API_BASE and API_TOKEN)


def approvers():
    return _numbers(os.environ.get("LRMAGENT_HR_NUMBERS", ""))


FORM = "\n".join([
    "Nama lengkap:", "Nama panggilan:", "No WA:", "Email (opsional):", "Cabang:", "Jabatan:",
    "Status (tetap/kontrak/training):", "Tanggal mulai:", "Shift (P/S/M/fleksibel/kantor):", "Gaji pokok per bulan:",
])
FIELDS = ["fullName", "nickname", "phone", "email", "branch", "position", "status", "startDate", "shift", "salary"]
LABELS = {"fullName": "Nama lengkap", "nickname": "Nama panggilan", "phone": "No WA", "email": "Email",
          "branch": "Cabang", "position": "Jabatan", "status": "Status", "startDate": "Tanggal mulai",
          "shift": "Shift", "salary": "Gaji pokok per bulan", "username": "Username"}
# Longest first, so "nama panggilan" wins over "nama".
_ALIASES = sorted([
    ("nama lengkap", "fullName"), ("nama", "fullName"), ("nama panggilan", "nickname"), ("panggilan", "nickname"),
    ("no wa", "phone"), ("nomor wa", "phone"), ("no whatsapp", "phone"), ("whatsapp", "phone"), ("wa", "phone"),
    ("no hp", "phone"), ("nomor hp", "phone"), ("hp", "phone"), ("email", "email"), ("e mail", "email"),
    ("cabang", "branch"), ("jabatan", "position"), ("posisi", "position"), ("status", "status"),
    ("tanggal mulai", "startDate"), ("tgl mulai", "startDate"), ("mulai kerja", "startDate"), ("mulai", "startDate"),
    ("shift", "shift"), ("gaji pokok", "salary"), ("gaji", "salary"), ("fee per hari", "salary"), ("fee", "salary"),
    ("nik", "_secret"), ("ktp", "_secret"), ("no ktp", "_secret"), ("npwp", "_secret"), ("rekening", "_secret"),
    ("no rek", "_secret"), ("nomor rekening", "_secret"), ("no rekening", "_secret"), ("bank", "_secret"),
], key=lambda a: -len(a[0]))
STATUSES = ["tetap", "kontrak", "training"]
SHIFTS = ["P", "S", "M", "fleksibel", "kantor"]
SECRET_NOTE = ("NIK, NPWP dan nomor rekening tidak dikirim lewat WhatsApp, jadi tidak disimpan. "
               "Karyawan mengisinya sendiri di sistem setelah login.")


# Text

def norm(text):
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def plain(text):
    """A value typed by the requester, safe to echo: no markdown links or file references."""
    return re.sub(r"\s+", " ", re.sub(r"[\[\]()<>*_~`|]", "", str(text or ""))).strip()[:120]


def phone_norm(value):
    d = re.sub(r"\D", "", str(value or ""))
    if d.startswith("0"):
        d = "62" + d[1:]
    elif d.startswith("8"):
        d = "62" + d
    return d if re.fullmatch(r"628\d{7,12}", d) else ""


def mask(phone):
    return f"nomor …{phone[-4:]}" if phone else "nomor tidak dikenal"


def wib(t):
    return datetime.datetime.fromtimestamp(t, WIB)


def date_label(iso):
    d = datetime.date.fromisoformat(iso)
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def money(n):
    return "Rp " + f"{n:,}".replace(",", ".")


def _label_field(label):
    label = norm(re.sub(r"\([^)]*\)", " ", label))
    label = norm(re.sub(r"[^a-z0-9 ]", " ", label))
    for alias, field in _ALIASES:
        if label == alias or label.startswith(alias + " "):
            return field
    return None


def parse_form(text):
    """({field: value}, secret_dropped) from "Label: value" lines. Empty values are left out."""
    found, secret = {}, False
    for line in str(text or "").splitlines():
        label, sep, value = line.partition(":")
        if not sep:
            continue
        field = _label_field(re.sub(r"^[\s\-*•\d.)]+", "", label))
        if field == "_secret":
            secret = secret or bool(value.strip())
        elif field and value.strip():
            found[field] = value.strip()[:200]
    return found, secret


_MONTH_NUM = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "mei": 5, "may": 5, "jun": 6, "jul": 7, "agu": 8, "agt": 8,
              "aug": 8, "sep": 9, "okt": 10, "oct": 10, "nov": 11, "des": 12, "dec": 12}


def parse_date(value):
    v = norm(value)
    try:
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", v):
            y, mo, d = map(int, m.groups())
        elif m := re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", v):
            d, mo, y = map(int, m.groups())
        elif m := re.fullmatch(r"(\d{1,2})\s+([a-z]+)\.?\s+(\d{4})", v):
            d, y = int(m.group(1)), int(m.group(3))
            mo = _MONTH_NUM.get(m.group(2)[:3]) or _MONTH_NUM.get(m.group(2)[:3].replace("agt", "agu"))
            if not mo:
                return None
        else:
            return None
        return datetime.date(y, mo, d).isoformat()
    except ValueError:
        return None


def parse_money(value):
    v = norm(value).replace("rp", "").replace(" ", "")
    v = re.sub(r"/(hari|bulan|bln|hr)$", "", v)
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)(jt|juta|rb|ribu|k)", v)
    if m:
        n = float(m.group(1).replace(",", "."))
        return int(round(n * (1_000_000 if m.group(2) in ("jt", "juta") else 1000))) or None
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", v):
        return int(re.sub(r"\D", "", v))
    if re.fullmatch(r"\d+", v):
        return int(v) or None
    return None


def username_base(full_name):
    ascii_ = unicodedata.normalize("NFKD", full_name).encode("ascii", "ignore").decode()
    words = [re.sub(r"[^a-z]", "", w) for w in ascii_.lower().split()]
    words = [w for w in words if w]
    if not words:
        return ""
    return words[0] if len(words) == 1 else f"{words[0]}.{words[-1]}"


# Options from the HRD system

def _opts(items):
    """[(value to send, [labels], display name)] for branches/positions/statuses/shifts in any of the usual shapes."""
    out = []
    for it in items or []:
        if isinstance(it, dict):
            if it.get("supported") is False:  # listed by the HRD system but not available (e.g. freelance)
                continue
            value = it.get("id", it.get("value", it.get("code", it.get("name"))))
            labels = [it.get(k) for k in ("name", "code", "value", "label")] + list(it.get("aliases") or [])
            out.append((value, [norm(x) for x in labels if x not in (None, "")], str(it.get("name") or it.get("label") or value)))
        elif it not in (None, ""):
            out.append((it, [norm(it)], str(it)))
    return out


def pick(value, options):
    """("ok", (value, name)) | ("many", [names]) | ("none", None): exact name/alias, else a unique substring."""
    q = norm(value)
    exact = [o for o in options if q in o[1]]
    if len(exact) == 1:
        return "ok", (exact[0][0], exact[0][2])
    hits = exact or [o for o in options if any(q in label for label in o[1])]
    if len(hits) == 1:
        return "ok", (hits[0][0], hits[0][2])
    return ("many", [o[2] for o in hits]) if hits else ("none", None)


# Outside calls (tests replace these)

class HrdError(Exception):
    def __init__(self, message, status=0, code="", details=None):
        super().__init__(message)
        self.status, self.code, self.details = status, code, details

    @property
    def technical(self):
        return self.status in (0, 401, 403, 404) or self.status >= 500


def _http(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    # Cloudflare refuses Python's default User-Agent.
    req = urllib.request.Request(API_BASE + path, data=data, method=method, headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "LRMagent",
        "Authorization": f"Bearer {API_TOKEN}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            err = (json.loads(e.read() or b"{}") or {}).get("error") or {}
        except ValueError:
            err = {}
        err = err if isinstance(err, dict) else {"message": str(err)}
        raise HrdError(str(err.get("message") or f"HTTP {e.code}")[:200], e.code, str(err.get("code") or ""), err.get("details"))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise HrdError(f"tidak bisa dihubungi ({type(e).__name__})")


def hrd_options():
    return _http("GET", API_PATH + "/options")


def hrd_by_phone(phone):
    return _http("GET", API_PATH + "/by-phone?" + urllib.parse.urlencode({"phone": phone}))


def hrd_username(username):
    return _http("GET", API_PATH + "/username-available?" + urllib.parse.urlencode({"username": username}))


def hrd_create(body):
    return _http("POST", API_PATH, body)


def _gateway(path, body):
    from config import conf
    req = urllib.request.Request(GATEWAY + path, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": "Bearer " + str(conf().get("external_api_token") or ""), "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        r.read()


def send_wa(phone, text):
    """A private message from Lorium's number to a number that is not a designated contact (this flow only)."""
    _gateway("/whatsapp/internal/hr-send", {"phone": phone, "text": text})


def send_owner(text):
    _gateway("/whatsapp/internal/notify-owner", {"agentId": AGENT, "text": text})


def drive_write(name, content, file_id, state):
    from agent import lrm_google
    if not lrm_google.drive_connected():
        raise RuntimeError("Drive belum tersambung")
    if not state.get("folder"):
        state["folder"] = lrm_google.drive_folder(FOLDER, "Karyawan")
    return lrm_google.drive_upload(name, content, state["folder"], file_id)


def _sysalert():
    try:
        from agent import lrm_sysalert
    except ImportError:
        import lrm_sysalert
    return lrm_sysalert


_options_cache = {"at": 0, "data": None}


def options(now):
    if _options_cache["data"] is None or now - _options_cache["at"] > OPTIONS_TTL:
        _options_cache.update(data=hrd_options() or {}, at=now)
    return _options_cache["data"]


def _technical(e, now):
    logger.warning(f"[HR] HRD API error: {e.status} {str(e)[:200]}")
    if e.status in (401, 403):
        text, action = "API HRD menolak akses", "cek token API HRD"
    elif e.status == 404:
        text, action = "API HRD tidak ditemukan", "developer cek endpoint HRD"
    else:
        text, action = "API HRD tidak bisa diakses", None
    _sysalert().report("hr:api", text, action, retrying=False, now=now)


# State

def _path():
    if STATE_FILE:
        return Path(STATE_FILE)
    from config import get_data_root
    return Path(get_data_root()) / "lrm_hr_register.json"


def load(now):
    try:
        state = json.loads(_path().read_text())
    except Exception:
        state = {}
    state.setdefault("counter", {"month": "", "n": 0})
    state["drafts"] = {k: d for k, d in (state.get("drafts") or {}).items() if now - d.get("updatedAt", 0) < DRAFT_TTL}
    state["pending"] = {k: d for k, d in (state.get("pending") or {}).items() if now - d.get("updatedAt", 0) < PENDING_TTL}
    day = wib(now).date().isoformat()
    state["starts"] = {k: v for k, v in (state.get("starts") or {}).items() if v.get("day") == day}
    return state


def save(state):
    path = _path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(path)


def next_code(state, now):
    month = wib(now).strftime("%Y-%m")
    if state["counter"].get("month") != month:
        state["counter"] = {"month": month, "n": 0}
    # Codes restart every month: never reuse one still pending, or "OK K1" would create the wrong account.
    state["counter"]["n"] += 1
    while f"K{state['counter']['n']}" in state.get("pending", {}):
        state["counter"]["n"] += 1
    return f"K{state['counter']['n']}"


# Validation

def validate(draft, now):
    """(values, problems). values hold what is sent; problems one line per field, in form order."""
    raw, values, problems = draft.get("raw") or {}, {}, []
    opts = options(now)
    for field in FIELDS:
        v = raw.get(field, "")
        label = LABELS[field]
        rejected = (draft.get("rejected") or {}).get(field)
        if rejected and rejected[0] == v:
            problems.append(f"{label}: {rejected[1]}")
            continue
        if not v:
            if field != "email":
                problems.append(f"{label}: belum diisi.")
            continue
        shown = plain(v)
        if field in ("fullName", "nickname"):
            if not re.search(r"[^\W\d_]", v):
                problems.append(f"{label}: '{shown}' bukan nama.")
            else:
                values[field] = plain(v)
        elif field == "phone":
            p = phone_norm(v)
            if not p:
                problems.append(f"No WA: '{shown}' bukan nomor WhatsApp yang benar. Tulis seperti 0812xxxxxxx.")
            elif draft["by"]["kind"] == "self" and p != draft["by"]["phone"]:
                problems.append(f"No WA: harus nomor WhatsApp yang Anda pakai sekarang ({draft['by']['phone']}).")
            else:
                values["phone"] = p
        elif field == "email":
            if re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", v.lower()):
                values["email"] = v.lower()
            else:
                problems.append(f"Email: '{shown}' bukan alamat email yang benar. Kosongkan jika tidak ada.")
        elif field in ("branch", "position"):
            items = _opts(opts.get("branches" if field == "branch" else "positions"))
            kind, hit = pick(v, items)
            noun = "cabang" if field == "branch" else "jabatan"
            if kind == "ok":
                values[field] = hit
            elif kind == "many":
                problems.append(f"{label}: '{shown}' cocok dengan {len(hit)} {noun}: {', '.join(hit)}. Tulis yang mana.")
            else:
                problems.append(f"{label}: '{shown}' tidak ditemukan. Pilihan: {', '.join(o[2] for o in items)}.")
        elif field in ("status", "shift"):
            items = _opts(opts.get("statuses" if field == "status" else "shifts") or (STATUSES if field == "status" else SHIFTS))
            kind, hit = pick(v, items)
            if kind == "ok":
                values[field] = hit
            else:
                names = [o[2] for o in items]
                problems.append(f"{label}: '{shown}' tidak dikenal. Pilih {', '.join(names[:-1])} atau {names[-1]}.")
        elif field == "startDate":
            d = parse_date(v)
            if d:
                values[field] = d
            else:
                problems.append(f"Tanggal mulai: '{shown}' tidak bisa dibaca. Tulis seperti 15/12/2026.")
        elif field == "salary":
            n = parse_money(v)
            if n:
                values[field] = n
            else:
                problems.append(f"{label}: '{shown}' tidak bisa dibaca. Tulis seperti 4.500.000 atau 4,5jt.")
    return values, problems


def pick_username(full_name):
    base = username_base(full_name)
    if not base:
        return ""
    r = hrd_username(base) or {}
    return base if r.get("available") else str(r.get("suggestion") or "")


def summary_lines(values, username):
    return [
        f"Nama lengkap: {values['fullName']}", f"Nama panggilan: {values['nickname']}", f"No WA: {values['phone']}",
        f"Email: {values.get('email') or '-'}", f"Cabang: {values['branch'][1]}", f"Jabatan: {values['position'][1]}",
        f"Status: {values['status'][1]}", f"Tanggal mulai: {date_label(values['startDate'])}", f"Shift: {values['shift'][1]}",
        f"Gaji pokok per bulan: {money(values['salary'])}", f"Username: {username}",
    ]


def who(by):
    if by.get("owner"):
        return OWNER_NAME
    if by.get("name"):
        return by["name"] if by["kind"] != "self" else f"{by['name']} (karyawan baru sendiri)"
    return mask(by.get("phone"))


def is_approver(by):
    return by["kind"] == "approver"


# The flow

START = re.compile(r"(?i)^\s*karyawan\s+baru\b")
OK = re.compile(r"(?i)^\s*(ok|oke|okay|ya|setuju)\s*[.!]*\s*$")
CANCEL = re.compile(r"(?i)^\s*(batal|batalkan|cancel)\s*[.!]*\s*$")
DECISION = re.compile(r"(?i)^\s*(ok|oke|tolak)\s+(k\d{1,4})\b\s*(.*)$", re.S)


def requester(phone, owner, now):
    """{kind: approver|employee|self, phone, name, owner}, or None when this number may not start."""
    if owner:
        return {"kind": "approver", "phone": phone, "name": OWNER_NAME, "owner": True}
    names = approvers()
    if phone in names:
        return {"kind": "approver", "phone": phone, "name": names[phone]}
    found = hrd_by_phone(phone) or {}
    if found.get("registered") and found.get("active"):
        return {"kind": "employee", "phone": phone, "name": plain(found.get("name")), "branch": plain(found.get("branch"))}
    return {"kind": "self", "phone": phone, "name": ""}


def _ask_back(problems, secret):
    out = ["Data belum lengkap. Perbaiki baris ini lalu kirim lagi (cukup baris yang salah):", *problems]
    if secret:
        out += ["", SECRET_NOTE]
    return "\n".join(out)


def _review(state, key, draft, now, secret=False):
    """Validate; ask back, or show the summary and wait for OK."""
    values, problems = validate(draft, now)
    if problems:
        draft["stage"] = "form"
        return _ask_back(problems, secret)
    username = pick_username(values["fullName"])
    if not username:
        draft["stage"] = "form"
        return _ask_back(["Nama lengkap: tidak bisa dibuat username. Tulis nama dengan huruf biasa."], secret)
    draft.update(stage="confirm", username=username)
    tail = "Balas OK untuk membuat akun, atau BATAL." if is_approver(draft["by"]) else "Balas OK untuk mengajukan ke approver, atau BATAL."
    out = ["Ringkasan karyawan baru:", *summary_lines(values, username), "", tail]
    if secret:
        out += ["", SECRET_NOTE]
    return "\n".join(out)


def handle(phone, text, owner=False, now=None):
    """A private text to Lorium's number. Returns the reply, or None to let it go on as a normal message."""
    now = now or time.time()
    if not enabled():
        return None
    phone = phone_norm(phone) if phone else ""
    text = str(text or "")
    if not owner and not phone:
        return None
    key = "owner" if owner else phone
    try:
        if (owner or phone in approvers()) and DECISION.match(text):
            return decide(text, {"kind": "approver", "phone": phone, "name": OWNER_NAME if owner else approvers()[phone], "owner": owner}, now)
        if START.match(text):
            return _start(key, phone, owner, text, now)
        with _lock:
            state = load(now)
            draft = state["drafts"].get(key)
            if not draft:
                return None
            if CANCEL.match(text):
                state["drafts"].pop(key)
                save(state)
                return "Draf karyawan baru dibatalkan."
            if OK.match(text) and draft.get("stage") == "confirm":
                return _confirmed(state, key, draft, now)
            fields, secret = parse_form(text)
            if not fields and not secret:
                if draft["by"]["kind"] == "self":
                    return ("Balas OK untuk mengajukan ke approver, atau BATAL." if draft.get("stage") == "confirm"
                            else "Kirim data dengan format 'Label: isi', misalnya 'Cabang: Daily Dose GG', atau BATAL.")
                return None
            draft["raw"].update(fields)
            draft["updatedAt"] = now
            reply = _review(state, key, draft, now, secret)
            save(state)
            return reply
    except HrdError as e:
        if not e.technical:
            raise
        _technical(e, now)
        return "Pendaftaran karyawan baru gagal karena sistem HRD tidak bisa dihubungi. Coba lagi nanti."


def _start(key, phone, owner, text, now):
    by = requester(phone, owner, now)
    with _lock:
        state = load(now)
        if not is_approver(by):
            used = state["starts"].setdefault(phone, {"day": wib(now).date().isoformat(), "n": 0})
            if used["n"] >= DAILY_STARTS:
                save(state)
                return f"Batas {DAILY_STARTS} pendaftaran per hari sudah tercapai. Coba lagi besok."
            used["n"] += 1
        draft = {"by": by, "raw": {}, "stage": "form", "createdAt": now, "updatedAt": now}
        state["drafts"][key] = draft
        fields, secret = parse_form(START.sub("", text, count=1))
        if fields:
            draft["raw"].update(fields)
            reply = _review(state, key, draft, now, secret)
        else:
            reply = FORM + "\n\nSalin form ini, isi, lalu kirim balik. Ketik BATAL untuk membatalkan."
            if secret:
                reply += "\n\n" + SECRET_NOTE
        save(state)
        return reply


def _confirmed(state, key, draft, now):
    """The requester's OK on the summary: create now (approver), or send to the approvers."""
    draft["code"] = draft.get("code") or next_code(state, now)
    code = draft["code"]
    state["drafts"].pop(key, None)
    draft.update(stage="pending", updatedAt=now, requesterKey=key)
    state["pending"][code] = draft
    save(state)
    if is_approver(draft["by"]):
        return _create(code, draft["by"], now, own=True)
    values, _ = validate(draft, now)
    by = draft["by"]
    origin = f"{values['fullName']} sendiri ({by['phone']})" if by["kind"] == "self" else f"{who(by)} ({by['phone']})"
    msg = "\n".join([f"Pengajuan karyawan baru {code}, diajukan oleh {origin}:", *summary_lines(values, draft["username"]), "",
                     f"Balas OK {code} untuk membuat akun, atau TOLAK {code} alasan."])
    sent = 0
    for target in [None, *approvers()]:
        try:
            send_owner(msg) if target is None else send_wa(target, msg)
            sent += 1
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[HR] {code} not sent to an approver: {type(e).__name__}")
    if not sent:
        _sysalert().report("hr:approvers", "Pengajuan karyawan baru tidak terkirim ke approver", "cek WhatsApp Lorium", now=now)
    return f"Data sudah diajukan ke approver dengan kode {code}. Anda akan dikabari hasilnya di sini."


def decide(text, approver, now=None):
    """An approver's "OK K3" / "TOLAK K3 alasan". Returns the approver's reply."""
    now = now or time.time()
    m = DECISION.match(str(text or ""))
    if not m:
        return None
    action, code, rest = m.group(1).lower(), m.group(2).upper(), plain(m.group(3))
    with _lock:
        state = load(now)
        draft = state["pending"].get(code)
        if not draft:
            return f"{code} tidak ada di daftar pengajuan karyawan yang menunggu."
        if draft.get("decided"):
            return f"{code} sudah diputuskan oleh {draft['decided']}."
        if action == "tolak":
            draft["decided"] = who(approver)
            state["pending"].pop(code)
            save(state)
    if action == "tolak":
        values, _ = validate(draft, now)
        reason = rest or "-"
        _log(draft, values, f"ditolak: {reason}", approver, now)
        _tell_requester(draft, f"Pengajuan karyawan baru {code} ({values.get('fullName', '')}) ditolak. Alasan: {reason}")
        return f"{code} ditolak. Pengaju sudah dikabari."
    return _create(code, approver, now)


def _tell_requester(draft, text):
    by = draft["by"]
    try:
        send_owner(text) if by.get("owner") else send_wa(by["phone"], text)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[HR] requester not told: {type(e).__name__}")
        return False


def create_body(values, username, by, code):
    return {"fullName": values["fullName"], "nickname": values["nickname"], "phone": values["phone"],
            "email": values.get("email") or None, "branchId": values["branch"][0], "positionId": values["position"][0],
            "status": values["status"][0], "startDate": values["startDate"], "shift": values["shift"][0],
            "salary": values["salary"], "username": username, "requestedBy": f"{who(by)} ({by.get('phone') or 'owner'})", "code": code}


# API field -> form field, for 422 details
_API_FIELDS = {"fullName": "fullName", "nickname": "nickname", "phone": "phone", "email": "email", "branchId": "branch",
               "positionId": "position", "status": "status", "startDate": "startDate", "shift": "shift", "salary": "salary"}


def field_errors(details):
    """{form field: message} from a 422's details ({field: msg} or [{field, message}])."""
    pairs = details.items() if isinstance(details, dict) else [((d or {}).get("field"), (d or {}).get("message")) for d in details or []]
    out = {}
    for f, msg in pairs:
        msg = msg[0] if isinstance(msg, list) and msg else msg
        if _API_FIELDS.get(str(f)):
            out[_API_FIELDS[str(f)]] = plain(msg or "tidak diterima sistem HRD") or "tidak diterima sistem HRD"
    return out


def _settle(code, draft, now, back=None):
    """Drop `code` from the pending list; back="form"/"confirm" returns the draft to its requester."""
    with _lock:
        state = load(now)
        state["pending"].pop(code, None)
        if back:
            draft.pop("creating", None)
            draft.update(stage=back, updatedAt=now)
            state["drafts"][draft["requesterKey"]] = draft
        save(state)


def _create(code, approver, now, own=False):
    """Create the account for pending `code`. own: the requester is an approver and said OK themself.
    Returns the reply for whoever said OK."""
    with _lock:
        state = load(now)
        draft = state["pending"].get(code)
        if not draft or draft.get("decided") or draft.get("creating"):
            return f"{code} sedang diproses atau sudah diputuskan."
        draft["creating"] = now
        if not own:
            draft["decided"] = who(approver)
        save(state)
    by = draft["by"]
    values, problems = validate(draft, now)
    name = values.get("fullName") or plain(draft["raw"].get("fullName"))
    username = draft["username"]
    try:
        if problems:
            raise HrdError("data tidak lengkap", 422, "", {})
        try:
            result = hrd_create(create_body(values, username, by, code)) or {}
        except HrdError as e:
            if e.status not in (409, 422) or not _username_problem(e):
                raise
            username = pick_username(values["fullName"])
            if not username or username == draft["username"]:
                raise
            result = hrd_create(create_body(values, username, by, code)) or {}
        _sysalert().resolved("hr:api", now)
    except HrdError as e:
        if e.technical:
            _technical(e, now)
            _log(draft, values, "gagal: sistem HRD tidak bisa dihubungi", approver, now)
            if own:
                _settle(code, draft, now, back="confirm")
            else:
                with _lock:
                    state = load(now)
                    if code in state["pending"]:
                        state["pending"][code].update(creating=None, decided=None, driveFile=draft.get("driveFile"))
                        save(state)
            retry = "OK" if own else f"OK {code}"
            reply = f"Pendaftaran {name} gagal karena sistem HRD tidak bisa dihubungi. Draf disimpan; balas {retry} lagi nanti untuk mencoba ulang."
            return reply if own else f"{code}: {reply}"
        errors = field_errors(e.details) if e.status == 422 else {}
        if problems or errors:
            draft["rejected"] = {**(draft.get("rejected") or {}), **{f: (draft["raw"].get(f, ""), m) for f, m in errors.items()}}
            lines = problems or [f"{LABELS[f]}: {m}" for f, m in errors.items()]
            _log(draft, values, "gagal: data perlu diperbaiki (" + ", ".join(l.split(":")[0] for l in lines) + ")", approver, now)
            _settle(code, draft, now, back="form")
            fix = _ask_back(lines, False)
            if own:
                return f"Pendaftaran {name} gagal: data ditolak sistem HRD.\n{fix}"
            _tell_requester(draft, f"Pengajuan {code} perlu diperbaiki.\n{fix}")
            return f"{code} gagal: data ditolak sistem HRD. Pengaju sudah diminta memperbaiki."
        if e.status == 409:
            reason = "username sudah dipakai" if _username_problem(e) else "karyawan sudah terdaftar"
        else:
            reason = plain(str(e)) or f"HTTP {e.status}"
        _log(draft, values, f"gagal: {reason}", approver, now)
        _settle(code, draft, now)
        reply = f"Pendaftaran {name} gagal: {reason}."
        if own:
            return reply
        _tell_requester(draft, f"Pengajuan karyawan baru {code} gagal: {reason}.")
        return f"{code}: {reply} Pengaju sudah dikabari."
    _settle(code, draft, now)
    username = plain(result.get("username") or username)
    login = str(result.get("loginUrl") or API_BASE)
    welcome = "\n".join([
        f"Halo {values['nickname']},", f"akun HRD Anda ({values['fullName']}) sudah dibuat.", f"Login: {login}",
        f"Username: {username}", f"Password: {PASSWORD}", "Wajib ganti password saat login pertama.",
        "Isi sendiri NIK KTP, NPWP dan nomor rekening di sistem setelah login."])
    try:
        send_wa(values["phone"], welcome)
        wa_ok = True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[HR] welcome not sent: {type(e).__name__}")
        wa_ok = False
    _log(draft, values, "berhasil", approver, now, username)
    report = f"Pendaftaran {values['fullName']} berhasil. Username: {username}."
    if wa_ok:
        report += f" Info login sudah dikirim ke WhatsApp {values['nickname']}."
    else:
        report += ("\nPesan WhatsApp ke karyawan gagal terkirim. Tolong teruskan info login ini:\n"
                   f"Login: {login}\nUsername: {username}\nPassword: {PASSWORD}\nWajib ganti password saat login pertama.")
    if own:
        return report
    # A new person registering themself already has the welcome message.
    if by["phone"] != values["phone"] or not wa_ok:
        _tell_requester(draft, f"Pengajuan karyawan baru {code} disetujui. {report}")
    return f"{code} disetujui. {report}"


def _username_problem(e):
    return "USERNAME" in (e.code or "").upper() or "username" in str(e).lower() or "username" in json.dumps(e.details or {}).lower()


def log_text(draft, values, result, approver, now, username=""):
    """The Drive record: no password, no salary, no phone numbers."""
    by = draft["by"]
    inputter = f"{values.get('fullName') or '-'} (mendaftar sendiri)" if by["kind"] == "self" else who(by)
    return "\n".join([
        f"KARYAWAN BARU {draft.get('code', '')}".strip(),
        f"Nama: {values.get('fullName') or plain(draft['raw'].get('fullName')) or '-'}",
        f"Cabang: {(values.get('branch') or ('', '-'))[1]}",
        f"Jabatan: {(values.get('position') or ('', '-'))[1]}",
        f"Status: {(values.get('status') or ('', '-'))[1]}",
        f"Tanggal mulai: {date_label(values['startDate']) if values.get('startDate') else '-'}",
        f"Username: {username or draft.get('username') or '-'}",
        f"Diinput oleh: {inputter}",
        f"Disetujui/ditolak oleh: {who(approver) if approver else '-'}",
        f"Waktu: {wib(now):%d-%m-%Y %H:%M} WIB",
        f"Hasil: {result}",
    ])


def _log(draft, values, result, approver, now, username=""):
    name = f"{wib(now):%Y-%m-%d} - {values.get('fullName') or 'Tanpa nama'} - {(values.get('branch') or ('', 'Tanpa cabang'))[1]}"
    try:
        with _lock:
            state = load(now)
            draft["driveFile"] = drive_write(name, log_text(draft, values, result, approver, now, username), draft.get("driveFile") or "", state)
            save(state)
    except Exception as e:  # noqa: BLE001 - the registration itself already happened
        logger.warning(f"[HR] Drive log not written: {type(e).__name__}: {str(e)[:200]}")
        _sysalert().report("hr:drive", "Catatan karyawan baru tidak tersimpan ke Drive", "cek sambungan Drive", now=now)


def owner_reply(text, now=None):
    """The owner's "OK K3" / "TOLAK K3 alasan", from lrm_approvals.owner_reply."""
    if not enabled():
        return None
    return decide(text, {"kind": "approver", "phone": "", "name": OWNER_NAME, "owner": True}, now)
