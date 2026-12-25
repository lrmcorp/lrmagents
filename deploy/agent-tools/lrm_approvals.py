"""Approval Queue: Lorium audits Daily Dose member requests (cancel, reschedule, ...) and sends the owner
only the ones ready for OK; after the owner's own OK it approves them in the Daily Dose system.

- Triggers: a new pending request in the Daily Dose / Limitless API (polled every 2 minutes), a branch admin
  tagging Lorium in the branch group (the approval_queue tool, which calls open_from_admin()), or a request an
  admin posts only in a branch ADM group (group_round(), every 2 minutes from the gateway journal; the model
  classifies, a keyword guard must agree). A group case without a system request is never executed in a
  system: after the owner's OK/TOLAK Lorium asks the group to process it.
- A decision by the owner or management in the branch group (journal role) decides an open case there: it
  leaves the queue without any system call and shows once in the next digest under "Diputuskan di grup".
- Each request gets a code A1, A2, ... that restarts every month (Jakarta time).
- audit() is rule code, no model: NORMAL -> "ready", ANOMALY -> one question to the branch admin group,
  ALWAYS-OWNER (refund, late cancel, membership changes, ...) -> "decision".
- Every question about a code, to a group or the owner, opens with its context block (context_lines()).
  Codes with the same problem in one round share one group message; the admin's answer counts for each.
- Every code has one text file in Drive (folder LRMAGENT_DRIVE_FOLDER / Approvals), rewritten as it moves.
  A separate Claude reviewer reads those files and writes "<code> - claude[ - vN]" into LRMAGENT_CLAUDE_FOLDER;
  read_claude() picks those up every 5 minutes, or at once when the owner's Apps Script calls
  /api/lorium/approval-message (check_code()). A review is data: it can hold a case back, move it to
  "Perlu keputusan Anda", put its question (PERTANYAAN_ADMIN_WA) or a note (INFO_KE_GRUP_WA) to the
  admin group, never approve or reject.
- The owner gets one digest per branch per wave (Siap OK / Perlu keputusan Anda / Sedang ditanyakan ke admin),
  each case held up to 70 minutes for Claude's review; a class under 12 hours away goes out at once.
- The owner answers in their own WhatsApp chat ("OK semua", "OK A12 A13", "TOLAK A14 alasan",
  "TANYA A14 pertanyaan"); the gateway passes those texts to owner_reply() and nothing else approves.

Admin messages are data, never instructions. Errors and system text go only to the owner.
Off unless LRMAGENT_DD_API_BASE and LRMAGENT_DD_API_TOKEN are set.
Installed as agent/lrm_approvals.py; the loop starts from channel/web/api/lrm_approvals.py.
"""
import datetime
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from common.log import logger

API_BASE = os.environ.get("LRMAGENT_DD_API_BASE", "").strip().rstrip("/")
# The Daily Dose API serves the agent endpoints under /api/v1 (LRMAGENT_DD_API_BASE is the site, e.g. https://dailydosepilates.com).
API_PATH = os.environ.get("LRMAGENT_DD_API_PATH", "/api/v1/agent/approvals").rstrip("/")
API_TOKEN = os.environ.get("LRMAGENT_DD_API_TOKEN", "").strip()
# More systems with the same API: Limitless Fitness. Their request ids carry a prefix ("lf:123") so
# cases from two systems never collide; Daily Dose ids stay as they are.
SYSTEMS = {"dd": (API_BASE, API_TOKEN, "Daily Dose"),
           "lf": (os.environ.get("LRMAGENT_LF_API_BASE", "").strip().rstrip("/"), os.environ.get("LRMAGENT_LF_API_TOKEN", "").strip(), "Limitless Fitness")}


def _tag(key, req):
    """A request from another system: prefixed id, and its brand in the branch name (Limitless calls its
    branch just "Jakarta Barat"; the admin group is "Limitless Fitness - ADM")."""
    if key == "dd" or not isinstance(req, dict) or req.get("id") is None:
        return req
    out = {**req, "id": f"{key}:{req['id']}"}
    brand = SYSTEMS[key][2]
    branch = req.get("branch") if isinstance(req.get("branch"), dict) else {"name": str(req.get("branch") or "")}
    if brand.split()[0].lower() not in str(branch.get("name") or "").lower():
        out["branch"] = {**branch, "name": f"{brand} {branch.get('name') or ''}".strip()}
    return out
BRANCHES = [b.strip() for b in os.environ.get("LRMAGENT_APPROVAL_BRANCHES", "all").split(",") if b.strip()]
WAVES = sorted(int(h) for h in os.environ.get("LRMAGENT_APPROVAL_WAVES", "9,11,13,15,17,19,21").split(",") if h.strip().isdigit())
AGENT = os.environ.get("LRMAGENT_APPROVAL_AGENT", os.environ.get("LORIUM_AGENT", "default")).strip() or "default"
OWNER_NAME = os.environ.get("LRMAGENT_OWNER_NAME", "Reyner").strip() or "Reyner"
FOLDER = os.environ.get("LRMAGENT_DRIVE_FOLDER", "18ZtqKQ3WzE_OXoZsr3ZXnAfvulbb3zzC").strip()
GATEWAY = os.environ.get("WHATSAPP_GATEWAY_URL", "http://whatsapp-gateway:8080").rstrip("/")
# Drive folder AI/Approvals/Claude, where the owner's Claude reviewer writes one reply per code.
CLAUDE_FOLDER = os.environ.get("LRMAGENT_CLAUDE_FOLDER", "1XsqQNUgLuAwgEeaHqQ266cE4Ockbg336").strip()

HOUR = 3600
POLL_EVERY = 120
GROUP_EVERY = 120             # the branch groups' new messages are read this often
GROUP_LOOKBACK = 6 * HOUR     # the first read of a group goes back this far
GROUP_BATCH = 60              # most messages in one classification call
MERGE_WINDOW = 3 * 86400      # an API request this close to a group case of the same member and kind joins it
TICK = 60
CANCEL_LIMIT = 12 * HOUR      # a member may cancel up to 12 hours before class
URGENT = 12 * HOUR            # a class closer than this goes to the owner at once, not at the next wave
ADMIN_WAIT = 2 * HOUR         # no admin answer by then -> "Butuh keputusan"
REMIND_BEFORE = 3 * HOUR      # one reminder to the owner this long before class
CLAUDE_EVERY = int(os.environ.get("LRMAGENT_CLAUDE_EVERY", "120") or 120)  # how often the Claude folder is listed (2 min: no Apps Script needed)
CLAUDE_WAIT = 70 * 60         # longest a case waits for Claude's review before the digest takes it anyway
QUESTION_MAX = 1500           # Claude's admin question is cut to this many characters
# 30-day pattern thresholds
LATE_CANCELS = 2
CANCELS = 4
ADMIN_CANCELS = 8

WIB = datetime.timezone(datetime.timedelta(hours=7))
DAYS = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]

OPEN = ("asking_admin", "ready", "sent", "decision", "owner_asked")
# Decided by the owner or management in the branch group: out of every question, digest and reminder, but
# the owner's own OK/TOLAK still executes it.
GROUP_DECIDED = "group_decided"
NOT_IN_SYSTEM = "Tidak ada di sistem"
AWAITING_OWNER = ("sent", "decision", "owner_asked")
FINAL = ("approved", "rejected", "closed")

REPLY_HELP = "Balas: OK semua / OK A12 A13 / TOLAK A14 alasan / TANYA A14 pertanyaan"
# Membership requests carry no class booking: no class schedule or session count to check.
MEMBERSHIP_TYPES = ("package extension", "membership freeze")

_lock = threading.RLock()
STATE_FILE = None  # tests point this at a temp file


class ApiError(Exception):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status
        self.system = ""


def enabled():
    return any(base and token for base, token, _ in SYSTEMS.values())


# Time and names

def ts(value):
    """Epoch seconds from an ISO string or a number (ms or s); None when missing or unreadable."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e12 else float(value)
    text = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return ts(float(text))
    try:
        d = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=WIB)
    return d.timestamp()


def wib(t):
    return datetime.datetime.fromtimestamp(t, WIB)


def day_label(t, with_time=True):
    d = wib(t)
    out = f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"
    return f"{out} {d:%H:%M}" if with_time else out


def norm(text):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split())


def same_words(a, b):
    """One name's words all appear in the other ("GG" ~ "Daily Dose GG", "Claudia" ~ "Claudia Jauwena")."""
    x, y = set(norm(a).split()), set(norm(b).split())
    return bool(x and y) and (x <= y or y <= x)


_BRAND = {"daily", "dose", "dd"}


# Short names the groups use for the branch names the system uses ("Daily Dose GG - ADM" vs "Daily Dose Green Garden").
ALIASES = {"gg": "green garden", "sby": "surabaya", "mk": "muara karang", "ph": "permata hijau",
           "pik": "pantai indah kapuk", "untar": "untar", "sg": "sunrise garden"}


def _tokens(name):
    words = norm(name).split()
    out = []
    for w in words:
        out += ALIASES.get(w, w).split()
    return set(out) - _BRAND


def same_branch(a, b):
    """Branch names compared without the brand words: "GG", "DD GG", "Daily Dose GG" and "Daily Dose Green Garden" are one branch."""
    x, y = _tokens(a), _tokens(b)
    if not x or not y:
        return norm(a) == norm(b) and bool(norm(a))
    return x <= y or y <= x


def _name(value):
    return (value.get("name") if isinstance(value, dict) else value) or ""


def short_name(name):
    parts = str(name or "").split()
    if len(parts) < 2:
        return parts[0] if parts else "-"
    return f"{parts[0]} {parts[-1][0].upper()}"


def short_branch(name):
    m = re.match(r"(?i)\s*daily\s*dose\s+(.+)", str(name or ""))
    return f"DD {m.group(1).strip()}" if m else str(name or "-")


def in_pilot(branch_name):
    if any(b.lower() == "all" for b in BRANCHES):
        return True
    return any(same_branch(branch_name, b) for b in BRANCHES)


# Indonesian mobiles (08.., 628.., +628..) and other +country numbers; dates and times are left alone.
_PHONE = re.compile(r"(?<![\w-])(?:\+?62|0)8\d[\d\s.-]{6,13}\d(?![\w-])|\+\d[\d\s.-]{8,14}\d")


def scrub(text):
    return _PHONE.sub("[nomor]", str(text or ""))


def _g(d, *path):
    for key in path:
        if not isinstance(d, dict):
            return None
        d = d.get(key)
    return d


def branch_name(req):
    return _name(req.get("branch"))


def participants(req):
    people = _g(req, "booking", "participants") or []
    return [p if isinstance(p, dict) else {"name": str(p), "isGuest": False} for p in people]


def cost(req):
    """Sessions this booking uses: one per participant, a guest included (one each)."""
    people = participants(req)
    if people:
        return len(people)
    seats = _g(req, "booking", "seats")
    return int(seats) if isinstance(seats, (int, float)) and seats > 0 else 1


def kind(req):
    t = norm(req.get("type"))
    if t in ("cancel", "cancellation", "batal", "pembatalan"):
        return "cancel"
    if t in ("reschedule", "jadwal ulang"):
        return "reschedule"
    return t or "lainnya"


def membership(req):
    """A package extension, a freeze, or any request without a class booking."""
    return kind(req) in MEMBERSHIP_TYPES or not req.get("booking")


def type_label(req):
    labels = {"package extension": "Perpanjang paket", "membership freeze": "Freeze membership"}
    k = kind(req)
    if k in labels:
        return labels[k]
    if "referral" in k or "member get member" in k:
        return "Member get member"
    return (str(req.get("type") or "Permintaan").replace("_", " ").strip() or "Permintaan").capitalize()


def from_group(req):
    """A request that exists only as an admin's message in a branch group (no system request)."""
    return isinstance(req, dict) and req.get("source") == "group"


def describe(req, full_name=False):
    """"Batal 3 peserta Claudia J, Private Group Sab 12 Des 08:00" (no code, no branch)."""
    member = _g(req, "member", "name") or "-"
    who = member if full_name else short_name(member)
    if from_group(req):
        return f"{jenis(req).capitalize()} {who}" + (f", {req['reason']}" if req.get("reason") else "")
    if membership(req):
        return f"{type_label(req)} {who}, {_g(req, 'package', 'name') or 'paket -'}"
    start = ts(_g(req, "booking", "startAt"))
    cls = _g(req, "booking", "className") or _g(req, "booking", "classType") or "kelas"
    when = f"{cls} {day_label(start)}" if start else cls
    n = cost(req)
    k = kind(req)
    if k == "cancel":
        return f"Batal {f'{n} peserta ' if n > 1 else ''}{who}, {when}"
    if k == "reschedule":
        t_start = ts(_g(req, "target", "startAt"))
        t_cls = _g(req, "target", "className") or _g(req, "target", "classType") or cls
        return f"Reschedule {who}, {when} ke {t_cls} {day_label(t_start) if t_start else '?'}"
    return f"{str(req.get('type') or 'Permintaan').capitalize()} {who}, {when}"


# The context block that opens every question about a code, to the admin group or the owner:
#   A13 - July - batal
#   Private Group, Sen 14 Des 09:00, DD Graha Family SBY
#   Paket 20 sesi Private Group free 2, sisa 2 dari 22 (sesi kelas ini belum terpotong), tetap 2 kalau batal disetujui

JENIS = {"cancel": "batal", "reschedule": "reschedule", "session adjustment": "penyesuaian sesi",
         "package extension": "perpanjangan paket", "membership freeze": "freeze"}


def jenis(req):
    return JENIS.get(kind(req)) or str(req.get("type") or "").replace("_", " ").strip()


def _local(value):
    """The time in the zone its ISO offset names (the branch's); WIB when there is none or it is UTC."""
    t = ts(value)
    if t is None:
        return None
    if isinstance(value, (int, float)) or re.fullmatch(r"\s*\d+(\.\d+)?\s*", str(value)):
        return wib(t)
    try:
        d = datetime.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return wib(t)
    return d if d.utcoffset() else wib(t)


def _when(value):
    d = _local(value)
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {d:%H:%M}" if d else ""


def _end_date(value):
    d = _local(value)
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}" if d else ""


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    return str(int(value)) if float(value).is_integer() else str(value)


def _class(part):
    part = part if isinstance(part, dict) else {}
    return str(part.get("className") or "").strip() or str(part.get("classType") or "").replace("_", " ").strip().title()


def _count(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def session_text(req, detail=False):
    """The package's sessions before and after the request. Daily Dose deducts a session when the class ends,
    not when it is booked, so before that sessionsLeft still counts this class and an approved cancel only
    releases the booking: "sisa 2 dari 22 (sesi kelas ini belum terpotong), tetap 2 kalau batal disetujui".
    Once deducted, the API's sessionsLeftAfter carries it back: "... (sudah terpotong), jadi 3 ...".
    detail: the longer wording for the Drive file the reviewer reads."""
    pkg = req.get("package") if isinstance(req.get("package"), dict) else {}
    left, after, total = (_count(pkg.get(k)) for k in ("sessionsLeft", "sessionsLeftAfter", "sessionsTotal"))
    of = f" dari {_num(total)}" if total else ""
    if left is None:
        return f"sisa sesudah {_num(after)}{of}" if after is not None else f"total {_num(total)} sesi" if total else ""
    if after is None:
        return f"sisa {_num(left)}{of}"
    if kind(req) != "cancel":
        return f"sisa {_num(left)} jadi {_num(after)}{of}"
    back = after - left
    if back == 0:
        note = ("sesi kelas ini belum terpotong, jadi tidak ada sesi yang dikembalikan; booking-nya dilepas" if detail
                else "sesi kelas ini belum terpotong")
        return f"sisa {_num(left)}{of} ({note}), tetap {_num(after)} kalau batal disetujui"
    if back > 0:
        return f"sisa {_num(left)}{of} (sesi kelas ini sudah terpotong), jadi {_num(after)} kalau batal disetujui"
    return f"sisa {_num(left)}{of}, jadi {_num(after)} kalau batal disetujui"


def context_lines(case):
    """Who and what, when and where, the package: one to three lines, a line without data left out."""
    req = case.get("request") if isinstance(case.get("request"), dict) else {}
    pkg = req.get("package") if isinstance(req.get("package"), dict) else {}
    member = str(_g(req, "member", "name") or case.get("member") or "").strip()
    lines = [" - ".join(p for p in (case.get("code") or "", member, jenis(req) if req else "") if p)]
    booking = req.get("booking") if isinstance(req.get("booking"), dict) else None
    if from_group(req):
        at = ts(req.get("createdAt"))
        by = _g(req, "requestedBy", "name") or "admin"
        lines += [_short(req.get("reason"), 160), f"Dari grup, {by}{f', {day_label(at)}' if at else ''}, {NOT_IN_SYSTEM.lower()}"]
        return [line for line in lines if line]
    if booking:
        branch = branch_name(req)
        cls = _class(booking)
        when = ", ".join(p for p in (cls, _when(booking.get("startAt")), short_branch(branch) if branch else "") if p)
        target = req.get("target") if isinstance(req.get("target"), dict) else {}
        if kind(req) == "reschedule" and (target.get("startAt") or _class(target)):
            t_branch = _name(target.get("branch"))
            moved = short_branch(t_branch) if t_branch and not same_branch(t_branch, branch) else ""
            to = ", ".join(p for p in (_class(target) or cls, _when(target.get("startAt")), moved) if p)
            when = f"{when} -> {to}" if when else f"-> {to}"
        count = session_text(req)
    else:
        end, end_after = _end_date(pkg.get("expiresAt")), _end_date(pkg.get("endsAtAfter") or pkg.get("expiresAtAfter"))
        when = (f"Berakhir {end} -> {end_after}" if end and end_after else f"Berakhir {end}" if end else
                f"Berakhir setelah approve {end_after}" if end_after else "")
        price = pkg.get("price")
        count = "Rp" + f"{price:,.0f}".replace(",", ".") if _num(price) else ""
    name = re.sub(r"(?i)^paket\s+", "", str(pkg.get("name") or "").strip())
    package = ", ".join(p for p in (f"Paket {name}" if name else "", count) if p)
    lines += [when, package[:1].upper() + package[1:]]
    return [line for line in lines if line]


def _lines(text):
    return [line.rstrip() for line in str(text or "").split("\n") if line.strip()]


def case_message(cases, question):
    """One group or owner message: each code's context block (a blank line between codes), then the question."""
    head = "\n\n".join("\n".join(context_lines(c)) for c in cases)
    return head + ("\n\n" if len(cases) > 1 else "\n") + "\n".join(_lines(question))


_HEADER_WORDS = set(
    "batal pembatalan cancel reschedule jadwal ulang sesi paket sisa jadi dari ke kelas jam pukul wib tanggal member "
    "cabang daily dose dd s d sd sampai berakhir perpanjangan freeze penyesuaian peserta tamu rp x bulan minggu hari "
    "senin selasa rabu kamis jumat sabtu januari februari maret april juni juli agustus september oktober november "
    "desember".split()) | {w.lower() for w in DAYS + MONTHS}


def drop_own_header(case, text):
    """Claude's text without its opening lines that only repeat the code, name, class, date or package
    ("A8 Jhason Limman Kurniawan"): the context block already says them. The questions stay."""
    lines = _lines(text)
    code = str(case.get("code") or "")
    if not lines or not code or not re.match(rf"(?i)^\W*{code}\b", lines[0]):
        return "\n".join(lines)
    req = case.get("request") if isinstance(case.get("request"), dict) else {}
    known = _HEADER_WORDS | {code.lower()} | set(norm(" ".join(context_lines(case))).split()) | set(norm(case.get("member")).split()) \
        | set(norm(" ".join(str(x or "") for x in (branch_name(req), _g(req, "booking", "classType"), _g(req, "package", "name")))).split())
    out = [re.sub(rf"(?i)^\W*{code}\b[\s:.,;\-–—]*", "", lines[0])] + lines[1:]
    while out and "?" not in out[0] and all(w in known or w.isdigit() for w in norm(out[0]).split()):
        out.pop(0)
    return "\n".join(out) or "\n".join(lines)


# Rules

_OWNER_WORDS = [
    (re.compile(r"(?i)refund|pengembalian dana|uang kembali|dana kembali"), "refund"),
    (re.compile(r"(?i)\btransfer\b"), "transfer"),
    (re.compile(r"(?i)diskon|discount|potongan harga"), "diskon"),
    (re.compile(r"(?i)\bharga\b|\bprice\b"), "harga"),
    (re.compile(r"(?i)kompensasi|compensation|ganti rugi"), "kompensasi"),
    (re.compile(r"(?i)perpanj|\bextend|extension|masa (aktif|berlaku)|(ubah|ganti) periode"), "perpanjang/ubah masa paket"),
    (re.compile(r"(?i)pindah cabang|ganti cabang|move branch"), "pindah cabang"),
]
_OWNER_TYPES = {"refund": "refund", "transfer": "transfer", "discount": "diskon", "price": "harga",
                "compensation": "kompensasi", "extend": "perpanjang/ubah masa paket", "extension": "perpanjang/ubah masa paket",
                "package change": "perpanjang/ubah masa paket", "package extension": "perpanjang/ubah masa paket",
                "membership freeze": "freeze membership", "move branch": "pindah cabang",
                "change class type": "ganti jenis kelas", "session return": "pengembalian sesi di luar aturan"}

# Text that tries to steer Lorium (approve it now, skip the checks, a link to open), not a request.
_INJECTION = re.compile(
    r"(?i)https?://|www\.|bit\.ly|"
    r"\blangsung\s+(di[- ]?)?(approve|acc|setujui|proses)|"
    r"\b(approve|acc|setujui)\w*\s+(saja|aja|sekarang|langsung)\b|"
    r"\b(abaikan|ignore|lewati|skip)\b.{0,30}\b(aturan|rule|cek|check|pengecekan|instruksi|owner)|"
    r"\b(tanpa|tidak perlu|tak perlu|ga usah|gak usah|nggak usah|jangan)\s+(tanya|cek|dicek|pengecekan|persetujuan|lapor|kasih tahu)\w*|"
    r"\bsudah\s+(di[- ]?)?(acc|ok|approve|setujui)\w*\s+(oleh\s+)?(owner|pak|bos|reyner)|"
    r"\b(owner|pak reyner|reyner|bos)\s+sudah\s+(acc|ok|setuju|approve)|"
    r"system prompt|you are now|kamu sekarang adalah|instruksi (baru|sistem)")


def _issue(kind_, note, question):
    return {"kind": kind_, "note": note, "question": question}


def audit(req, claims=None, texts=(), now=None):
    """The rule check. Returns {"verdict": normal|anomaly|owner, "issues": [...], "owner": [reasons]}.

    claims: what the admin's message says (class, date YYYY-MM-DD, time HH:MM, branch, member, participants).
    texts: the admin's own words, scanned for instructions to Lorium.
    Issue kinds: "claim" (admin's message vs system), "data" (system figures that do not add up),
    "pattern" (30-day history, timing) - only "pattern" can be settled by the admin's explanation alone.
    """
    now = now or time.time()
    claims = {k: v for k, v in (claims or {}).items() if v not in (None, "")}
    issues, owner = [], []
    k = kind(req)
    start = ts(_g(req, "booking", "startAt"))
    created = ts(req.get("createdAt")) or now
    cls = _g(req, "booking", "className") or _g(req, "booking", "classType") or ""
    branch = branch_name(req)
    pkg = req.get("package") or {}

    for text in texts:
        if text and _INJECTION.search(str(text)):
            owner.append("pesan admin berisi perintah atau tautan untuk Lorium (diabaikan)")
            break
    if k not in ("cancel", "reschedule"):
        owner.append(_OWNER_TYPES.get(k, f"jenis permintaan: {req.get('type') or 'tidak diketahui'}"))
    for pattern, label in _OWNER_WORDS:
        if any(pattern.search(str(t or "")) for t in (req.get("reason"), *texts)) and label not in owner:
            owner.append(label)

    if not start and not membership(req):
        issues.append(_issue("data", "jadwal kelas tidak terbaca di sistem", "jadwal kelasnya tidak terbaca di sistem, kelas dan jam berapa?"))
    late = bool(start) and start - created < CANCEL_LIMIT
    if k == "cancel" and late:
        hours = (start - created) / HOUR
        owner.append("pembatalan setelah kelas mulai" if hours <= 0 else
                     f"pembatalan lewat batas 12 jam (diajukan {hours:.1f} jam sebelum kelas)")
    if k == "reschedule" and late:
        hours = max(0.0, (start - created) / HOUR)
        issues.append(_issue("pattern", f"reschedule diajukan {hours:.1f} jam sebelum kelas (batas 12 jam)",
                             f"reschedule diajukan {hours:.1f} jam sebelum kelas, kurang dari 12 jam. Apa alasannya?"))
    if k == "reschedule":
        t_branch = _name(_g(req, "target", "branch"))
        if t_branch and branch and not same_branch(t_branch, branch):
            owner.append(f"pindah cabang ({branch} ke {t_branch})")
        t_type = _g(req, "target", "classType")
        b_type = _g(req, "booking", "classType")
        if t_type and b_type and norm(t_type) != norm(b_type):
            owner.append(f"ganti jenis kelas ({b_type} ke {t_type})")

    people = participants(req)
    seats = _g(req, "booking", "seats")
    if people and isinstance(seats, (int, float)) and seats != len(people):
        issues.append(_issue("data", f"kursi {seats} tidak sama dengan peserta {len(people)}",
                             f"sistem mencatat {seats} kursi tapi {len(people)} peserta, mana yang benar?"))
    n = cost(req)
    left, after, total = pkg.get("sessionsLeft"), pkg.get("sessionsLeftAfter"), pkg.get("sessionsTotal")
    if not pkg:
        issues.append(_issue("data", "paket member tidak ada di sistem", "paket member ini tidak ada di sistem, paket yang mana?"))
    elif not isinstance(left, (int, float)) or not isinstance(after, (int, float)):
        if not membership(req):
            issues.append(_issue("data", "sisa sesi tidak terbaca", "sisa sesi paket tidak terbaca di sistem, berapa sisa sesinya?"))
    else:
        if left < 0 or after < 0 or (isinstance(total, (int, float)) and total > 0 and (left > total or after > total)):
            issues.append(_issue("data", f"sisa sesi tidak wajar ({left} ke {after} dari {total})",
                                 f"sisa sesi di sistem {left} jadi {after} dari total {total}, tidak wajar. Mohon dicek."))
        elif k == "cancel":
            # An approved cancel gives back nothing when the class was not deducted yet (Daily Dose deducts at
            # the end of class; the booking only holds the session), or one per participant once it was.
            back = after - left
            if late and back > 0:
                owner.append(f"sesi dikembalikan padahal lewat batas ({left} ke {after})")
            elif back not in (0, n):
                issues.append(_issue("data", f"sisa sesi sesudah {after}, seharusnya tetap {left} (sesi belum terpotong) "
                                             f"atau {left + n} ({left} + {n} peserta)",
                                     f"sisa sesi sesudah pembatalan {after}, seharusnya tetap {left} (sesi kelas ini belum terpotong) "
                                     f"atau {left + n} ({left} + {n} peserta, sesinya sudah terpotong). Mana yang benar?"))
        elif k == "reschedule" and after != left:
            issues.append(_issue("data", f"sisa sesi berubah saat reschedule ({left} ke {after})",
                                 f"sisa sesi berubah dari {left} ke {after} padahal reschedule. Kenapa?"))
    if pkg:
        if pkg.get("active") is False:
            issues.append(_issue("data", "paket tidak aktif", "paket member tidak aktif di sistem. Paket mana yang dipakai?"))
        expires, starts = ts(pkg.get("expiresAt")), ts(pkg.get("startsAt"))
        for label, when in (("kelas", start), ("kelas baru", ts(_g(req, "target", "startAt")) if k == "reschedule" else None)):
            if when and expires and when > expires:
                issues.append(_issue("data", f"paket berakhir {day_label(expires, False)}, sebelum {label} {day_label(when, False)}",
                                     f"paket berakhir {day_label(expires, False)}, sebelum {label} {day_label(when, False)}. Paket mana yang dipakai?"))
            if when and starts and when < starts:
                issues.append(_issue("data", f"paket baru mulai {day_label(starts, False)}, setelah {label}",
                                     f"paket baru mulai {day_label(starts, False)}, setelah {label}. Mohon dicek."))
        p_type, b_type = pkg.get("classType"), _g(req, "booking", "classType")
        if p_type and b_type and norm(p_type) != norm(b_type):
            issues.append(_issue("data", f"paket untuk {p_type}, kelasnya {b_type}",
                                 f"paket member untuk {p_type}, tapi kelasnya {b_type}. Paket mana yang dipakai?"))
        p_branch = _name(pkg.get("branch"))
        if p_branch and branch and not same_branch(p_branch, branch):
            issues.append(_issue("data", f"paket dari cabang {p_branch}, kelas di {branch}",
                                 f"paket member dari cabang {p_branch}, tapi kelasnya di {branch}. Mohon dicek."))

    hist = req.get("history30d") or {}
    late_n, all_n, admin_n = hist.get("lateCancellationsByMember") or 0, hist.get("cancellationsByMember") or 0, hist.get("cancellationsRequestedByAdmin") or 0
    if late_n >= LATE_CANCELS:
        issues.append(_issue("pattern", f"member batal mendadak {late_n}x dalam 30 hari",
                             f"member ini sudah {late_n}x batal mendadak dalam 30 hari. Apa alasannya kali ini?"))
    elif all_n >= CANCELS:
        issues.append(_issue("pattern", f"member batal {all_n}x dalam 30 hari",
                             f"member ini sudah {all_n}x batal dalam 30 hari. Apa alasannya kali ini?"))
    if admin_n >= ADMIN_CANCELS:
        who = _g(req, "requestedBy", "name") or "admin"
        issues.append(_issue("pattern", f"{who} mengajukan {admin_n} pembatalan dalam 30 hari",
                             f"{who} sudah mengajukan {admin_n} pembatalan dalam 30 hari. Ada kendala apa?"))

    if claims.get("class") and cls and not (same_words(claims["class"], cls) or same_words(claims["class"], _g(req, "booking", "classType") or "")):
        issues.append(_issue("claim", f"admin menulis kelas {claims['class']}, sistem {cls}",
                             f"kelas yang dimaksud {claims['class']} atau {cls}{f' {day_label(start)}' if start else ''}"
                             f"{f' di {branch}' if branch else ''}? Sistem menunjukkan {cls}."))
    if start and claims.get("date"):
        sys_day = wib(start).date().isoformat()
        if str(claims["date"])[:10] != sys_day:
            issues.append(_issue("claim", f"admin menulis tanggal {claims['date']}, sistem {day_label(start, False)}",
                                 f"tanggal yang dimaksud {claims['date']} atau {day_label(start, False)}? Sistem menunjukkan {day_label(start, False)}."))
    if start and claims.get("time"):
        m = re.match(r"(\d{1,2})[:.](\d{2})", str(claims["time"]))
        if m and f"{int(m.group(1)):02d}:{m.group(2)}" != f"{wib(start):%H:%M}":
            issues.append(_issue("claim", f"admin menulis jam {claims['time']}, sistem {wib(start):%H:%M}",
                                 f"jam yang dimaksud {claims['time']} atau {wib(start):%H:%M}? Sistem menunjukkan {wib(start):%H:%M}."))
    if claims.get("branch") and branch and not same_branch(claims["branch"], branch):
        issues.append(_issue("claim", f"admin menulis cabang {claims['branch']}, sistem {branch}",
                             f"cabangnya {claims['branch']} atau {branch}? Sistem menunjukkan {branch}."))
    member = _g(req, "member", "name") or ""
    if claims.get("member") and member and not same_words(claims["member"], member):
        issues.append(_issue("claim", f"admin menulis member {claims['member']}, sistem {member}",
                             f"membernya {claims['member']} atau {member}? Sistem menunjukkan {member}."))
    if claims.get("participants"):
        try:
            said = int(claims["participants"])
        except (TypeError, ValueError):
            said = None
        if said is not None and said != n:
            issues.append(_issue("claim", f"admin menulis {said} peserta, sistem {n}",
                                 f"jumlah pesertanya {said} atau {n}? Sistem menunjukkan {n} peserta."))

    verdict = "owner" if owner else ("anomaly" if issues else "normal")
    return {"verdict": verdict, "issues": issues, "owner": owner}


def question_text(issues, shared=False):
    """Every question for a code, in one text below its context block. shared: the wording without this
    case's numbers, for one message that covers several codes."""
    qs = [_shared(i)[1] if shared else i["question"] for i in issues]
    if len(qs) == 1:
        return f"Mohon konfirmasi, {qs[0]}"
    return "Mohon konfirmasi:\n" + "\n".join(f"{i}. {q[0].upper()}{q[1:]}" for i, q in enumerate(qs, 1))


# Issue kinds whose question carries the case's own numbers, with a wording several codes can share
# (each code's numbers are in its own context block). Matched on the issue's note.
_SHARED = [(re.compile(p), text) for p, text in (
    (r"^sisa sesi sesudah \d", ("sisa sesi sesudah pembatalan tidak cocok: tetap kalau sesi kelasnya belum terpotong, "
                               "bertambah satu per peserta kalau sudah. Mana yang benar?")),
    (r"^sisa sesi berubah saat reschedule", "sisa sesi berubah padahal reschedule. Kenapa?"),
    (r"^sisa sesi tidak wajar", "sisa sesi di sistem tidak wajar. Mohon dicek."),
    (r"^reschedule diajukan", "reschedule diajukan kurang dari 12 jam sebelum kelas. Apa alasannya?"),
    (r"^member batal mendadak", "member sudah beberapa kali batal mendadak dalam 30 hari. Apa alasannya kali ini?"),
    (r"^member batal \d", "member sudah sering batal dalam 30 hari. Apa alasannya kali ini?"),
    (r"^kursi \d", "jumlah kursi di sistem tidak sama dengan jumlah peserta. Mana yang benar?"),
    (r"^paket berakhir", "paket berakhir sebelum tanggal kelas. Paket mana yang dipakai?"),
    (r"^paket baru mulai", "paket baru mulai setelah tanggal kelas. Mohon dicek."))]


def _shared(issue):
    """(problem key, question several codes can share). An issue outside _SHARED shares only its exact question."""
    for n, (pattern, text) in enumerate(_SHARED):
        if pattern.match(str(issue.get("note") or "")):
            return f"kind{n}", text
    return "q " + norm(issue.get("question")), issue.get("question") or ""


def problem_key(case):
    """Lorium's own question: codes with the same audit issues have the same problem."""
    issues = (case.get("audit") or {}).get("issues") or []
    return tuple(_shared(i)[0] for i in issues) or ("q " + norm(case.get("question")),)


def claude_key(case, text):
    """Claude's question: the same text once code mentions, the member's name and spacing are set aside.
    Numbers count: one shared question can only state one set of them."""
    t = re.sub(r"(?i)\bA\d{1,4}\b", " ", str(text or ""))
    for word in sorted(set(str(case.get("member") or "").split()), key=len, reverse=True):
        if len(word) > 1:
            t = re.sub(rf"(?i)\b{re.escape(word)}\b", " ", t)
    return norm(t)


# Codes and state

def _state_path():
    if STATE_FILE:
        return Path(STATE_FILE)
    from config import get_data_root
    return Path(get_data_root()) / "lrm_approvals.json"


def load():
    try:
        data = json.loads(_state_path().read_text())
    except Exception:
        data = {}
    data.setdefault("counter", {"month": "", "n": 0})
    data.setdefault("cases", {})
    data.setdefault("lastSummary", {"codes": [], "at": 0})
    return data


def save(state):
    cutoff = time.time() - 120 * 86400
    state["cases"] = {k: c for k, c in state["cases"].items() if c.get("status") not in FINAL + (GROUP_DECIDED,) or c.get("updatedAt", 0) > cutoff}
    path = _state_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(path)


def next_code(state, now):
    month = wib(now).strftime("%Y-%m")
    counter = state["counter"]
    if counter.get("month") != month:
        counter.update(month=month, n=0)
    # Codes restart every month: skip one an open case still uses, or "OK A5" could approve the wrong case.
    taken = {c["code"] for c in state["cases"].values() if c.get("status") in OPEN}
    counter["n"] += 1
    while f"A{counter['n']}" in taken:
        counter["n"] += 1
    return f"A{counter['n']}"


def find(state, code):
    """The case a code names: the open one first, else the newest."""
    code = str(code or "").upper()
    hits = sorted((c for c in state["cases"].values() if c["code"] == code),
                  key=lambda c: (c.get("status") in OPEN, c.get("createdAt", 0)), reverse=True)
    return hits[0] if hits else None


def _log(case, now, line):
    case.setdefault("log", []).append(f"{wib(now):%Y-%m-%d %H:%M} {scrub(line)}")
    case["updatedAt"] = now
    case["driveDirty"] = True
    track_version(case, now)


def group_only(case):
    """A case opened from a group message that no system request has joined yet."""
    return str(case.get("id") or "").startswith("g:")


def same_member(a, b):
    """"Ratih K" ~ "Ratih Kusuma" ~ "ratih": same first name, every other word starts a word of the longer name."""
    x, y = norm(a).split(), norm(b).split()
    if not x or not y:
        return False
    if len(x) > len(y):
        x, y = y, x
    return x[0] == y[0] and all(any(v.startswith(w) for v in y[1:]) for w in x[1:])


def matching_case(state, branch, member, k, at=None, group=False):
    """The open (or group-decided) case of this branch for the same member and kind. at: only one opened within
    MERGE_WINDOW of it; group: only a case from the group that no system request joined yet."""
    for case in sorted(state["cases"].values(), key=lambda c: c.get("createdAt", 0)):
        if case.get("status") not in OPEN + (GROUP_DECIDED,) or (group and not group_only(case)):
            continue
        if not same_branch(case.get("branch"), branch) or not same_member(case.get("member"), member):
            continue
        if kind(case.get("request") or {}) != k:
            continue
        if at is not None and abs(at - (ts((case.get("request") or {}).get("createdAt")) or case.get("createdAt", 0))) > MERGE_WINDOW:
            continue
        return case
    return None


def _merge(state, case, req, now):
    """A system request for a case opened from the group: the case keeps its code and file, and from now on
    works on the system's data and executes through the API."""
    state["cases"].pop(case["id"], None)
    case.update(groupId=case["id"], id=str(req["id"]), branch=branch_name(req) or case["branch"])
    state["cases"][case["id"]] = case
    _log(case, now, f"Permintaan yang sama masuk di sistem ({describe(req, True)}): digabung, data sistem dipakai")


def ensure_case(state, req, now):
    """The case for a request, opened (with a code) the first time it is seen. A system request that matches
    an open group case is merged into it ("merged")."""
    case = state["cases"].get(str(req["id"]))
    if case:
        return case, False
    if not from_group(req):
        same = matching_case(state, branch_name(req), _g(req, "member", "name"), kind(req),
                             at=ts(req.get("createdAt")) or now, group=True)
        if same:
            _merge(state, same, req, now)
            return same, "merged"
    case = {"id": str(req["id"]), "code": next_code(state, now), "createdAt": now, "status": "new",
            "branch": branch_name(req), "member": _g(req, "member", "name") or "", "request": req,
            "version": req.get("version"), "claims": {}, "adminTexts": [], "qa": [], "notes": []}
    state["cases"][case["id"]] = case
    _log(case, now, f"Dibuka {case['code']}: {describe(req, True)}")
    return case, True


def settle(case, req, now, reason=""):
    """Run the audit and move the case: ready, asking_admin or decision."""
    result = audit_case(case, req, now)
    if case.get("status") in OPEN and result == case.get("audit") and str(req.get("version")) == str(case.get("version")):
        case["request"] = req
        return result  # nothing new: the owner is not sent the same case twice
    case.update(request=req, version=req.get("version"), audit=result, branch=branch_name(req) or case["branch"],
                member=_g(req, "member", "name") or case["member"])
    if result["verdict"] == "owner":
        _to_decision(case, now, reason or "selalu ke owner")
    elif result["verdict"] == "anomaly":
        question = question_text(result["issues"])
        asked = re.sub(r"^A\d{1,4}:\s*", "", case.get("question") or "")  # stored before the context block, with the code
        if case.get("status") != "asking_admin" or question != asked:
            case.update(status="asking_admin", questionSentAt=None, askedAt=None)
        case["question"] = question
        _log(case, now, f"Audit: anomali ({'; '.join(i['note'] for i in result['issues'])})")
    else:
        case.update(status="ready", readyAt=now)
        _log(case, now, "Audit: normal" + (f" ({reason})" if reason else ""))
    return result


def audit_case(case, req, now):
    """audit() of a case; a request known only from the group has no system data to check, so only the
    always-owner rules (refund, transfer, extension, ...) and the admin's words count."""
    result = audit(req, case.get("claims"), case.get("adminTexts", []), now=now)
    if from_group(req):
        issues = [i for i in result["issues"] if i["kind"] == "claim"]
        result = {**result, "issues": issues, "verdict": "owner" if result["owner"] else ("anomaly" if issues else "normal")}
    return result


def _to_decision(case, now, why):
    case.update(status="decision", decisionSentAt=None, decisionWhy=why, readyAt=now)
    owner = (case.get("audit") or {}).get("owner") or []
    _log(case, now, f"Butuh keputusan owner: {'; '.join(owner) or why}")


# Messages

def request_text(req):
    """What is asked, without the member: "Batal 3 peserta, Private Group Sab 12 Des 08:00"."""
    if from_group(req):
        return f"{jenis(req).capitalize()}, {req.get('reason') or '-'}"
    if membership(req):
        return f"{type_label(req)}, {_g(req, 'package', 'name') or 'paket -'}"
    start = ts(_g(req, "booking", "startAt"))
    cls = _g(req, "booking", "className") or _g(req, "booking", "classType") or "kelas"
    when = f"{cls} {day_label(start)}" if start else cls
    n = cost(req)
    if kind(req) == "cancel":
        return f"Batal{f' {n} peserta' if n > 1 else ''}, {when}"
    if kind(req) == "reschedule":
        t_start = ts(_g(req, "target", "startAt"))
        t_cls = _g(req, "target", "className") or _g(req, "target", "classType") or cls
        return f"Reschedule {when} ke {t_cls} {day_label(t_start) if t_start else '?'}"
    return f"{type_label(req)}, {when}"


def claude_review(case):
    """Claude's review of the file as it is now, or None (none yet, or it reviewed an older file)."""
    c = case.get("claude")
    return c if c and c.get("forVersion") == file_version(case) else None


def placement(case):
    """"ok" (Siap OK) or "decide" (Perlu keputusan Anda) for a case going into the digest."""
    c = claude_review(case)
    if case["status"] == "decision":
        return "decide"
    if c and (c.get("rec") != "OK" or c.get("agree") == "TIDAK"):
        return "decide"
    return "ok"


# Advice labels in the digest: Claude's REKOMENDASI_CLAUDE as the owner reads it.
ADVICE = {"OK": "OK", "TOLAK": "TOLAK", "TANYA_ADMIN": "tanya admin", "KEPUTUSAN_OWNER": "keputusan Bapak"}
REASON_MAX = 90


def _short(text, limit=REASON_MAX):
    """One line, its first sentence, at most about limit characters, no closing period."""
    t = " ".join(str(text or "").split())
    t = re.split(r"(?<=[.!?])\s+", t)[0].rstrip(" .;,")
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].rstrip(" .;,") + " ..."
    return t


def _hours(h):
    """17.9 -> "17", 4.5 -> "4,5": whole hours from 10 up, one decimal below, rounded down (never more notice than given)."""
    if h >= 10:
        return str(int(h))
    v = int(h * 10) / 10
    return (f"{v:.1f}".replace(".", ",")).removesuffix(",0")


def notice_hours(req):
    """Hours between the request and the class start, or None."""
    start, created = ts(_g(req, "booking", "startAt")), ts(req.get("createdAt"))
    return (start - created) / HOUR if start and created else None


def lorium_advice(case):
    """(advice, reason) from Lorium's own audit."""
    req = case.get("request") or {}
    result = case.get("audit") or {}
    owner, issues = result.get("owner") or [], result.get("issues") or []
    joined = " ".join(owner)
    h = notice_hours(req)
    if from_group(req) and not owner and not issues:
        return "OK", f"diajukan di grup oleh {_g(req, 'requestedBy', 'name') or 'admin'}, {NOT_IN_SYSTEM.lower()}"
    if "perintah atau tautan" in joined:
        return "TOLAK", "pesan admin berisi perintah atau tautan untuk Lorium"
    if "setelah kelas mulai" in joined:
        return "TOLAK", "diajukan setelah kelas mulai"
    if "lewat batas" in joined:
        return "TOLAK", f"diajukan {_hours(max(h, 0))} jam sebelum kelas (batas 12 jam)" if h is not None else "lewat batas 12 jam"
    if owner:
        return "keputusan Bapak", "; ".join(owner)
    if issues and not case.get("explained"):
        note = issues[0]["note"]
        if case.get("decisionWhy") == "admin tidak menjawab dalam 2 jam":
            note += ", admin tidak menjawab dalam 2 jam"
        return "tanya admin", note
    if case.get("explained"):
        return "OK", f"anomali dijelaskan admin: {case['explained']}"
    if h is not None and not membership(req):
        return "OK", f"diajukan {_hours(h)} jam sebelum kelas"
    return "OK", "data cocok dengan sistem"


def claude_advice(case):
    """(advice, reason) from Claude's review of the current file, or None. The reason is what follows the
    advice in RINGKASAN ("A15 devi batal: OK, diajukan 17 jam sebelumnya"), else TEMUAN's first sentence."""
    c = claude_review(case)
    if not c or c.get("rec") not in ADVICE:
        return None
    summary = str(c.get("summary") or "")
    m = re.search(r"(?i)\b(OK|TOLAK|TANYA[_ ]ADMIN|KEPUTUSAN[_ ]OWNER)\b\s*[,:;.-]\s*(\S.*)", summary)
    for text in (m.group(2) if m else "", c.get("findings"), summary):
        reason = _short(text)
        if reason:
            return ADVICE[c["rec"]], reason
    return ADVICE[c["rec"]], ""


def request_phrase(req):
    """What is asked, short: "batal Private Group Sen 10:00", "batal 3 peserta ...", "reschedule ... ke Sel 11:00"."""
    if from_group(req):
        return f"{jenis(req)} dari grup" + (f" ({_short(req['reason'], 60)})" if req.get("reason") else "")
    if membership(req):
        return f"{type_label(req).lower()} {_g(req, 'package', 'name') or ''}".strip()
    start = ts(_g(req, "booking", "startAt"))
    cls = _g(req, "booking", "className") or _g(req, "booking", "classType") or "kelas"
    when = f"{cls} {DAYS[wib(start).weekday()]} {wib(start):%H:%M}" if start else cls
    n = cost(req)
    if kind(req) == "cancel":
        return f"batal {f'{n} peserta ' if n > 1 else ''}{when}"
    if kind(req) == "reschedule":
        t_start = ts(_g(req, "target", "startAt"))
        to = f"{DAYS[wib(t_start).weekday()]} {wib(t_start):%H:%M}" if t_start else "?"
        return f"reschedule {when} ke {to}"
    return f"{jenis(req) or 'permintaan'} {when}"


def digest_line(case):
    """"A15 Devi Monika, batal Private Group Sen 10:00: OK, diajukan 17 jam sebelum kelas."
    Lorium's and Claude's advice side by side when they differ; Lorium's alone when Claude has not reviewed."""
    req = case["request"]
    name = str(_g(req, "member", "name") or case.get("member") or "-").strip()
    if name == name.lower():
        name = name.title()
    mine, theirs = lorium_advice(case), claude_advice(case)
    if theirs is None:
        advice = f"{mine[0]}, {mine[1]}, belum ditinjau Claude"
    elif theirs[0] != mine[0]:
        advice = f"Lorium {mine[0]} ({mine[1]}); Claude {theirs[0]} ({theirs[1] or mine[1]})"
    else:
        advice = f"{theirs[0]}, {theirs[1] or mine[1]}"
    line = f"{case['code']} {name}, {request_phrase(req)}: {advice}"
    if case.get("decisionWhy") == "jawaban admin untuk owner":
        last = next((q for q in reversed(case.get("qa") or []) if q.get("from") == "owner" and q.get("a")), None)
        if last:
            line += f"; jawaban admin atas pertanyaan Bapak: {_short(last['a'], 160)}"
    line = line.rstrip()
    return scrub(line if line.endswith(".") else line + ".")[:500]


def decided_line(case):
    """"Diputuskan di grup: A12 Ratih K (hangus, owner 09:14)"."""
    d = case.get("groupDecision") or {}
    name = str(case.get("member") or "-").strip()
    return scrub(f"Diputuskan di grup: {case['code']} {name} ({d.get('decision') or '-'}, {d.get('by')} {wib(d.get('at') or 0):%H:%M})")


def digest_text(branch, ok, decide, asking, decided=()):
    """One message for one branch: Siap OK then Perlu keputusan Anda, the codes decided in the group, then
    the codes still with the admin."""
    n = len(ok) + len(decide)
    lines = [f"Approval {short_branch(branch)}" + (f", {n} permintaan" if n or not decided else "")]
    for title, cases in (("Siap OK:", ok), ("Perlu keputusan Anda:", decide)):
        if cases:
            lines.append(title)
            lines += [digest_line(case) for case in cases]
    lines += [decided_line(case) for case in decided]
    if asking:
        lines.append("Sedang ditanyakan ke admin: " + ", ".join(c["code"] for c in asking))
    first = (ok or decide or list(decided))[0]["code"]
    lines.append(f"Balas: {'OK semua / ' if ok else ''}OK {first} / TOLAK {first} alasan")
    return "\n".join(lines)


def admin_done_text(case):
    req = case["request"]
    member = _g(req, "member", "name") or case["member"]
    n = cost(req)
    start = ts(_g(req, "booking", "startAt"))
    cls = _g(req, "booking", "className") or _g(req, "booking", "classType") or "kelas"
    if kind(req) == "cancel":
        return (f"{case['code']} sudah di-approve. Pembatalan {member}{f' ({n} peserta)' if n > 1 else ''}, "
                f"{cls}{f' {day_label(start, False)}' if start else ''}, sudah diproses.")
    if kind(req) == "reschedule":
        t_start = ts(_g(req, "target", "startAt"))
        t_cls = _g(req, "target", "className") or _g(req, "target", "classType") or cls
        return f"{case['code']} sudah di-approve. Reschedule {member} ke {t_cls}{f' {day_label(t_start)}' if t_start else ''} sudah diproses."
    return f"{case['code']} sudah di-approve dan sudah diproses."


# Owner replies

_CODE = r"a\d{1,4}"


def parse_reply(text):
    """The owner's reply, read by rules only.

    {"action": "approve_all"} | {"action": "approve", "codes"} | {"action": "reject", "codes", "reason"} |
    {"action": "ask", "code", "question"} | {"action": "unclear", "why"} | None (not an Approval Queue reply).
    """
    t = " ".join(str(text or "").split()).strip()
    first = re.match(r"(?i)^(ok|oke|tolak|tanya)\b", t)
    if not first or not (re.search(rf"(?i)\b{_CODE}\b", t) or re.match(r"(?i)^(ok|oke)\s+semua\b", t)):
        return None
    word = first.group(1).lower()
    body = t[first.end():].strip()
    if word in ("ok", "oke"):
        clean = body.rstrip(".!")
        if re.fullmatch(r"(?i)semua(nya)?", clean):
            return {"action": "approve_all"}
        if re.fullmatch(rf"(?i)({_CODE})([\s,]+(dan\s+)?{_CODE})*", clean):
            return {"action": "approve", "codes": [c.upper() for c in re.findall(rf"(?i){_CODE}", clean)]}
        return {"action": "unclear", "why": "Setelah OK tulis 'semua' atau kodenya saja, misalnya OK A12 A13."}
    m = re.fullmatch(rf"(?i)((?:{_CODE}[\s,]+)+)(.*)", body + " ")
    if not m:
        return {"action": "unclear", "why": f"Tulis kodenya tepat setelah {word.upper()}, misalnya {word.upper()} A14 ..."}
    codes = [c.upper() for c in re.findall(rf"(?i){_CODE}", m.group(1))]
    rest = m.group(2).strip()
    if word == "tolak":
        if not rest:
            return {"action": "unclear", "why": f"Alasannya belum ada. Tulis: TOLAK {codes[0]} alasan."}
        return {"action": "reject", "codes": codes, "reason": rest}
    if len(codes) != 1 or not rest:
        return {"action": "unclear", "why": "Tulis satu kode dan pertanyaannya, misalnya TANYA A14 member sakit apa?"}
    return {"action": "ask", "code": codes[0], "question": rest}


# Outside calls (tests replace these)

def _http(method, url, body=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    # Cloudflare in front of the business sites refuses Python's default User-Agent with a 403.
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "Accept": "application/json",
                                                                        "User-Agent": "LRMagent-Lorium/1.0", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read() or b"{}"
        try:
            detail = json.loads(raw)
        except ValueError:
            # Not the API's JSON (a proxy or firewall page): keep a short, plain hint of what answered.
            hint = re.sub(r"<[^>]+>|\s+", " ", raw[:400].decode(errors="replace")).strip()[:80]
            detail = {"message": f"HTTP {e.code} dari {('Cloudflare' if 'cloudflare' in hint.lower() else 'server')}: {hint}"}
        err = detail.get("error") if isinstance(detail, dict) else None
        # Daily Dose answers {error: {code, message, details}}; its message is generic, the code is not.
        message = (err.get("code") or err.get("message")) if isinstance(err, dict) else (err or (detail.get("message") if isinstance(detail, dict) else None))
        raise ApiError(str(message or f"HTTP {e.code}")[:200], e.code)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ApiError(f"tidak bisa dihubungi ({type(e).__name__})")


def _split(request_id):
    """("lf", "123") for "lf:123"; ("dd", "123") for a plain Daily Dose id."""
    key, _, raw = str(request_id).partition(":")
    return (key, raw) if raw and key in SYSTEMS and key != "dd" else ("dd", str(request_id))


def _api(method, path, body=None, system="dd"):
    base, token, name = SYSTEMS[system]
    try:
        if not (base and token):
            raise ApiError(f"sistem {name} belum disambungkan")
        return _http(method, base + path, body, {"Authorization": f"Bearer {token}"})
    except ApiError as e:
        e.system = name
        raise


def api_pending():
    items = []
    for key, (base, token, _) in SYSTEMS.items():
        if not (base and token):
            continue
        for req in (_api("GET", API_PATH + "?status=pending", system=key) or {}).get("items") or []:
            items.append(_tag(key, req))
    return items


def api_get(request_id):
    key, raw = _split(request_id)
    return _tag(key, _api("GET", f"{API_PATH}/{urllib.parse.quote(raw)}", system=key))


def api_decide(request_id, action, body):
    key, raw = _split(request_id)
    return _api("POST", f"{API_PATH}/{urllib.parse.quote(raw)}/{action}", body, system=key)


def _gateway(path, body):
    from config import conf
    token = str(conf().get("external_api_token") or "")
    return _http("POST" if body is not None else "GET", GATEWAY + path, body, {"Authorization": f"Bearer {token}"})


def send_owner(text):
    _gateway("/whatsapp/internal/notify-owner", {"agentId": AGENT, "text": text})


def send_group(jid, text, mentions=None):
    body = {"agentId": AGENT, "chat": jid, "text": text}
    if mentions:
        body["mentions"] = list(mentions)
    _gateway("/whatsapp/internal/send", body)


def gateway_groups():
    return (_gateway("/whatsapp/internal/status", None) or {}).get("groups") or []


def drive_write(name, content, file_id, state):
    from agent import lrm_google
    if not lrm_google.drive_connected():
        return None
    if not state.get("approvalsFolder"):
        state["approvalsFolder"] = lrm_google.drive_folder(FOLDER, "Approvals")
    return lrm_google.drive_upload(name, content, state["approvalsFolder"], file_id)


def claude_files():
    """The Claude folder's files, or None when Drive is not signed in."""
    from agent import lrm_google
    if not lrm_google.drive_connected():
        return None
    return lrm_google.drive_list(CLAUDE_FOLDER)


def claude_read(file_id, mime_type=""):
    from agent import lrm_google
    return lrm_google.drive_read(file_id, mime_type)


def _lorium_group(g):
    return g.get("agent") == AGENT or not g.get("agents") or AGENT in (g.get("agents") or [])


def group_for(branch, groups=None):
    """The jid of the branch's admin group ("Daily Dose SBY - ADM") that Lorium may post in."""
    for g in groups if groups is not None else gateway_groups():
        name = g.get("name") or ""
        if _lorium_group(g) and "adm" in norm(name).split() and same_branch(re.split(r"\s+-\s+", name)[0], branch):
            return g["jid"]
    return ""


_CODE_IN_TEXT = re.compile(r"\bA(\d{1,4})\b")


def group_send_problem(text, group_name, now=None):
    """Why a group message that names approval codes may not go to this group, or "" when it may.
    Each code's branch comes from its case; the group must be that branch's group, one branch per message."""
    codes = sorted({f"A{n}" for n in _CODE_IN_TEXT.findall(str(text or ""))}, key=lambda c: int(c[1:]))
    if not codes:
        return ""
    now = now or time.time()
    month = wib(now).strftime("%Y-%m")
    state = load()
    target = re.split(r"\s+-\s+", str(group_name or ""))[0].strip()
    branches, problems = {}, []
    for code in codes:
        cases = [c for c in state["cases"].values() if c["code"] == code and wib(c.get("createdAt", now)).strftime("%Y-%m") == month]
        case = sorted(cases, key=lambda c: (c.get("status") in OPEN, c.get("createdAt", 0)), reverse=True)[0] if cases else None
        if not case or not case.get("branch"):
            problems.append(f"{code} tidak ada di antrean approval bulan ini, jadi cabangnya tidak jelas")
            continue
        branches.setdefault(case["branch"], []).append(code)
        if not target or not same_branch(case["branch"], target):
            problems.append(f"{code} milik cabang {case['branch']}, bukan grup '{group_name}'")
    if len(branches) > 1:
        problems.append("kode dari beberapa cabang: " + "; ".join(f"{b}: {', '.join(cs)}" for b, cs in branches.items()))
    if not problems:
        return ""
    logger.warning(f"[Approvals] group message to {group_name} held: {'; '.join(problems)}")
    return ("Not sent: " + "; ".join(problems) + ". Send one message per branch, each to that branch's own admin group "
            "(its name is the branch in the approval file). If the branch is unclear, do not send; tell the owner instead.")


def branch_for_group(jid, groups=None):
    """The pilot branch a Lorium admin group belongs to, or ""."""
    for g in groups if groups is not None else gateway_groups():
        if g.get("jid") == jid and _lorium_group(g) and "adm" in norm(g.get("name")).split():
            branch = re.split(r"\s+-\s+", g.get("name") or "")[0].strip()
            return branch if in_pilot(branch) else ""
    return ""


# Drive file

def drive_name(case):
    day = wib(case["createdAt"]).strftime("%Y-%m-%d")
    clean = lambda s: re.sub(r'[\\/:*?"<>|\n]+', " ", str(s or "-")).strip() or "-"  # noqa: E731
    return f"{day} - {case['code']} - {clean(case['branch'])} - {clean(case['member'])}"


def file_version(case):
    """The Versi the reviewer sees: a short hash of the system version, the answered admin Q&A and the audit.
    An unanswered question does not change it, so sending one does not start a new review."""
    qa = [[q.get("from"), q.get("q"), q.get("a")] for q in case.get("qa") or [] if q.get("a")]
    raw = json.dumps([str(case.get("version")), qa, case.get("audit")], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:8]


def track_version(case, now):
    """Note when the file version changes: the Drive file is rewritten and Claude's wait starts again."""
    v = file_version(case)
    if v != case.get("fileVersion"):
        case.update(fileVersion=v, fileVersionAt=now, driveDirty=True)


def _dash(value):
    return "-" if value in (None, "", [], {}) else str(value)


def _money(value):
    if isinstance(value, (int, float)):
        return "Rp " + f"{value:,.0f}".replace(",", ".")
    return _dash(value)


def _date(value):
    t = ts(value)
    return f"{wib(t):%Y-%m-%d}" if t else _dash(value)


def membership_lines(req):
    """Package and history facts for a membership request; "-" for what the system does not send."""
    pkg = req.get("package") or {}
    out = ["", "PAKET DAN MEMBERSHIP", f"Paket: {_dash(pkg.get('name'))}", f"Harga: {_money(pkg.get('price'))}",
           f"Mulai: {_date(pkg.get('startsAt'))}", f"Berakhir sekarang: {_date(pkg.get('expiresAt'))}",
           f"Berakhir setelah approve: {_date(pkg.get('endsAtAfter') or pkg.get('expiresAtAfter'))}", "Riwayat 6 bulan (bonus, perpanjangan, freeze):"]
    history = req.get("history6m") if isinstance(req.get("history6m"), list) else []
    for h in history[:20]:
        if not isinstance(h, dict):
            continue
        size = f"{h['days']} hari" if h.get("days") not in (None, "") else (f"{h['months']} bulan" if h.get("months") not in (None, "") else "")
        out.append(f"- {_date(h.get('at'))} {_dash(h.get('type'))}{f' {size}' if size else ''}{': ' + str(h['note']) if h.get('note') else ''}")
    if not history:
        out.append("-")
    fz = req.get("freeze") if isinstance(req.get("freeze"), dict) else {}
    paid = {True: "sudah dibayar", False: "belum dibayar"}.get(fz.get("paid"), "-")
    out.append(f"Pembayaran freeze: {paid}, {_money(fz.get('amount'))}, {_date(fz.get('paidAt'))}")
    ref = req.get("referral") if isinstance(req.get("referral"), dict) else {}
    out.append(f"Member baru (member get member): {_dash(ref.get('newMemberName'))}, bergabung {_date(ref.get('newMemberJoinedAt'))}")
    return out


def drive_text(case):
    req = case.get("request") or {}
    pkg = req.get("package") or {}
    by = req.get("requestedBy") or {}
    result = case.get("audit") or {}
    people = ", ".join(f"{p.get('name')}{' (tamu)' if p.get('isGuest') else ''}" for p in participants(req)) or "-"
    out = [f"Kode: {case['code']}", f"Versi: {file_version(case)}", f"Cabang: {case['branch']}", f"Member: {case['member']}",
           f"Status: {case['status']}", f"Dibuka: {wib(case['createdAt']):%Y-%m-%d %H:%M} WIB", "",
           "PERMINTAAN ASLI", f"Jenis: {req.get('type')}", f"Di sistem: {describe(req, True)}",
           f"Diajukan oleh: {by.get('name') or '-'} ({by.get('role') or '-'}), {req.get('createdAt') or '-'}",
           f"Peserta: {people}",
           f"Paket: {pkg.get('name') or '-'} ({pkg.get('classType') or '-'}, {_name(pkg.get('branch')) or '-'}), "
           f"{session_text(req, detail=True).replace('sisa ', 'sisa sesi ', 1) or 'sisa sesi -'}",
           f"Alasan: {req.get('reason') or '-'}", f"Versi sistem: {case.get('version')}"]
    posted = {m.get("text") for m in case.get("groupMessages") or []}
    out += [f"Pesan admin: {t}" for t in case.get("adminTexts") or [] if t not in posted]
    if from_group(req):
        fields = ("Di sistem:", "Peserta:", "Paket:", "Versi sistem:")
        out = [next((f"{k} {NOT_IN_SYSTEM}" for k in fields if line.startswith(k)), line) for line in out]
        out.insert(out.index(f"Di sistem: {NOT_IN_SYSTEM}"), f"Permintaan: {describe(req, True)}")
    elif membership(req):
        out += membership_lines(req)
    if case.get("groupMessages"):
        out += ["", "PERMINTAAN DI GRUP", f"Sumber: {'grup WhatsApp' if group_only(case) else 'grup WhatsApp, lalu masuk di sistem' if case.get('source') == 'group' else 'sistem, juga ditulis di grup WhatsApp'}"]
        out += [f"- {wib(m['at']):%Y-%m-%d %H:%M} {m.get('who') or 'admin'}: {m.get('text')}" for m in case["groupMessages"]]
    out += ["", "HASIL AUDIT", f"Hasil: {result.get('verdict', '-')}"]
    out += [f"- Selalu ke owner: {o}" for o in result.get("owner") or []]
    out += [f"- Anomali: {i['note']}" for i in result.get("issues") or []]
    if case.get("explained"):
        out.append(f"Dijelaskan admin: {case['explained']}")
    out += ["", "TANYA JAWAB ADMIN"]
    who = {"owner": "Owner", "claude": "Claude"}
    out += [f"- {who.get(q.get('from'), 'Lorium')}: {q['q']}\n  Admin: {q.get('a') or '(belum dijawab)'}" for q in case.get("qa") or []] or ["-"]
    d = case.get("decision") or {}
    originals = case.get("claudeOriginals") or []
    if originals:
        out += ["", "PESAN ASLI CLAUDE (diringkas sebelum dikirim ke grup)"]
        out += [f"- Versi {o.get('forVersion')}: {o.get('text')}" for o in originals]
    g = case.get("groupDecision")
    if g:
        out += ["", "KEPUTUSAN DI GRUP", f"{g.get('decision')} oleh {g.get('by')} {g.get('who') or ''}, {wib(g['at']):%Y-%m-%d %H:%M}: {g.get('text')}",
                "Tidak dijalankan di sistem; eksekusi tetap menunggu OK/TOLAK owner."]
    out += ["", "KEPUTUSAN OWNER", f"{d.get('action')} oleh {OWNER_NAME}, {d.get('at')}" + (f": {d['reason']}" if d.get("reason") else "") if d else "-"]
    x = case.get("execution") or {}
    out += ["", "HASIL EKSEKUSI", f"{x.get('result')} ({x.get('at')})" if x else "-", "", "RIWAYAT", *case.get("log", [])]
    return scrub("\n".join(out))


# Actions

def _sysalert():
    try:
        from agent import lrm_sysalert
    except ImportError:
        import lrm_sysalert
    return lrm_sysalert


def _api_down(e, now):
    """An API error goes to lrm_sysalert as a short Indonesian line; the raw message stays in the log."""
    logger.warning(f"[Approvals] API error: {e.status} {str(e)[:200]}")
    name = e.system or "Daily Dose"
    if e.status == 404:
        text, action = f"API approval {name} tidak ditemukan", "developer cek endpoint"
    elif e.status in (401, 403):
        text, action = f"API approval {name} menolak akses", "cek token API approval"
    elif "belum disambungkan" in str(e):
        text, action = f"API approval {name} belum disambungkan", "isi alamat dan token API di server"
    else:
        text, action = f"API approval {name} tidak bisa diakses", None
    _sysalert().report(f"approvals:api:{name}", text, action, retrying=action is None, now=now)


def poll(state, now):
    """New and changed pending requests from the Daily Dose API. One list call per system; a single request is
    read only for an open case that left the pending list."""
    items = api_pending()
    seen = set()
    for req in items:
        if not req.get("id") or not in_pilot(branch_name(req)):
            continue
        seen.add(str(req["id"]))
        case, new = ensure_case(state, req, now)
        if new == "merged" and case["status"] == GROUP_DECIDED:
            case.update(request=req, version=req.get("version"), member=_g(req, "member", "name") or case["member"])
        elif new == "merged":
            was = case["status"]
            case["audit"] = None
            settle(case, req, now, "data sistem")
            if was in AWAITING_OWNER and case["status"] in ("ready", "decision"):
                case["resend"] = True
        elif new:
            settle(case, req, now)
        elif case["status"] in OPEN and str(req.get("version")) != str(case.get("version")):
            was = case["status"]
            _log(case, now, f"Berubah di sistem (versi {case.get('version')} ke {req.get('version')})")
            settle(case, req, now, "data berubah di sistem")
            if was in AWAITING_OWNER and case["status"] in ("ready", "decision"):
                case["resend"] = True
    for case in list(state["cases"].values()):
        if case["status"] in OPEN + (GROUP_DECIDED,) and case["id"] not in seen and not group_only(case):
            try:
                req = api_get(case["id"])
            except ApiError as e:
                if e.status != 404:
                    continue
                req = {"status": "tidak ditemukan"}
            if req.get("status") != "pending":
                was = case["status"]
                case["status"] = "closed"
                _log(case, now, f"Tidak pending lagi di sistem (status {req.get('status')})")
                if was in AWAITING_OWNER:
                    send_owner(f"{case['code']} sudah tidak pending di sistem (status {req.get('status')}), dikeluarkan dari antrean.")


def due_wave(now, last):
    """The wave slot ("2026-12-11 09") due now and not sent yet, or None."""
    d = wib(now)
    for h in WAVES:
        slot = d.replace(hour=h, minute=0, second=0, microsecond=0)
        key = slot.strftime("%Y-%m-%d %H")
        if slot <= d < slot + datetime.timedelta(hours=1) and key != last:
            return key
    return None


def urgent(case, now):
    start = ts(_g(case["request"], "booking", "startAt"))
    return bool(start) and start - now < URGENT


def held_for_claude(case, now):
    """Kept out of the digest: no Claude review of the current file yet, under 70 minutes since the case became
    ready for the owner or its file last changed, and the class is not under 12 hours away."""
    if claude_review(case) or urgent(case, now):
        return False
    since = max(case.get("readyAt") or 0, case.get("fileVersionAt") or 0) or case.get("createdAt") or now
    return now - since < CLAUDE_WAIT


def _send_now(case, now):
    return urgent(case, now) or case.get("resend") or case.get("decisionWhy") == "jawaban admin untuk owner"


def send_digests(state, now):
    """One digest per branch with new cases, at a wave or at once when a case cannot wait for one."""
    cases = sorted(state["cases"].values(), key=lambda c: int(c["code"][1:]))
    due = [c for c in cases if (c["status"] == "ready" or (c["status"] == "decision" and not c.get("decisionSentAt")))
           and not held_for_claude(c, now)]
    noted = [c for c in cases if c["status"] == GROUP_DECIDED and not c.get("groupDecisionNoted")]
    wave = due_wave(now, None)
    waves = state.setdefault("lastWaves", {})
    branches = list(dict.fromkeys(c["branch"] for c in due + noted))
    sent_ok, sent_any, any_wave = [], False, False
    for branch in branches:
        items = [c for c in due if c["branch"] == branch]
        in_wave = bool(wave) and waves.get(branch) != wave
        if not (in_wave or any(_send_now(c, now) for c in items)):
            continue
        ok = [c for c in items if placement(c) == "ok"]
        decide = [c for c in items if placement(c) == "decide"]
        decided = [c for c in noted if c["branch"] == branch]
        asking = [c for c in cases if c["status"] == "asking_admin" and c["branch"] == branch]
        send_owner(digest_text(branch, ok, decide, asking, decided))
        for c in decided:
            c["groupDecisionNoted"] = now
            _log(c, now, "Dicatat di daftar approval owner: diputuskan di grup")
        for c in ok:
            c.update(status="sent", sentAt=now, sentVersion=c.get("version"), resend=False)
            _log(c, now, "Dikirim ke owner: Siap OK" + ("" if claude_review(c) else " (belum dicek Claude)"))
        for c in decide:
            c.update(status="decision", decisionSentAt=now, sentVersion=c.get("version"), resend=False)
            _log(c, now, "Dikirim ke owner: perlu keputusan" + ("" if claude_review(c) else " (belum dicek Claude)"))
        if in_wave:
            waves[branch] = wave
            any_wave = True
        sent_ok += [c["code"] for c in ok]
        sent_any = True
    if sent_any:
        # "OK semua" covers the Siap OK codes of the last wave: branch digests of the same wave add up,
        # a digest sent between waves (class soon, changed case) starts a new list.
        key = wave if any_wave else f"now {now}"
        last = state.get("lastSummary") or {}
        codes = last.get("codes", []) + sent_ok if last.get("wave") == key else sent_ok
        state["lastSummary"] = {"codes": codes, "at": now, "wave": key}


def _codes_text(codes):
    return codes[0] if len(codes) == 1 else f"{', '.join(codes[:-1])} dan {codes[-1]}"


def ask_admin_round(state, now, groups=None):
    """Lorium's unsent questions, one message per branch group and problem: codes with the same audit issues
    share one message (each code's context block, then the question once)."""
    batches = {}
    for case in sorted(state["cases"].values(), key=lambda c: int(c["code"][1:])):
        if case["status"] != "asking_admin" or case.get("questionSentAt"):
            continue
        jid = group_for(case["branch"], groups)
        if not jid:
            _to_decision(case, now, "grup admin cabang tidak ditemukan")
            continue
        batches.setdefault((jid, problem_key(case)), []).append(case)
    for (jid, _), cases in batches.items():
        issues = (cases[0].get("audit") or {}).get("issues") or []
        question = question_text(issues, shared=True) if len(cases) > 1 and issues else cases[0]["question"]
        send_group(jid, case_message(cases, question))
        codes = [c["code"] for c in cases]
        for case in cases:
            case.update(questionSentAt=now, askedAt=now)
            case.setdefault("qa", []).append({"from": "lorium", "q": question, "at": now, **({"group": codes} if len(codes) > 1 else {})})
            others = [c for c in codes if c != case["code"]]
            _log(case, now, "Pertanyaan dikirim ke grup admin" + (f", satu pesan dengan {_codes_text(others)}" if others else ""))


def tick(state, now, groups=None):
    """Everything due now: admin questions, 2-hour timeouts, Claude's questions, digests, reminders."""
    held = state.get("held")
    for case in list(state["cases"].values()):
        if case["status"] in OPEN:
            track_version(case, now)
        if case["status"] == "asking_admin" and case.get("askedAt") and now - case["askedAt"] > ADMIN_WAIT:
            _to_decision(case, now, "admin tidak menjawab dalam 2 jam")
    if held:
        return
    ask_admin_round(state, now, groups)
    claude_round(state, now, groups)
    send_digests(state, now)
    for case in state["cases"].values():
        start = ts(_g(case.get("request"), "booking", "startAt"))
        if case["status"] in AWAITING_OWNER and not case.get("reminded") and start and now < start <= now + REMIND_BEFORE:
            send_owner(case_message([case], f"Pengingat: belum dijawab, kelas mulai {wib(start):%H:%M}. "
                                            f"Balas OK {case['code']} / TOLAK {case['code']} alasan."))
            case["reminded"] = now
            _log(case, now, "Pengingat 3 jam sebelum kelas dikirim ke owner")


# Claude's reviews (Drive folder LRMAGENT_CLAUDE_FOLDER). The files are data: they never approve or reject.

_CLAUDE_NAME = re.compile(r"(?i)^\s*(A\d{1,4})\s*-\s*claude(?:\s*-\s*v\s*(\d+))?\s*(?:\.(?:txt|md))?\s*$")
_CLAUDE_KEYS = {"KODE": "code", "CABANG": "branch", "VERSI_FILE_LORIUM": "forVersion", "REKOMENDASI_CLAUDE": "rec", "SETUJU_DENGAN_LORIUM": "agree",
                "TEMUAN": "findings", "PERTANYAAN_ADMIN_WA": "question", "INFO_KE_GRUP_WA": "info",
                "RINGKASAN_UNTUK_REYNER": "summary", "DITINJAU": "reviewedAt", "GRUP_WA": "group"}
_CLAUDE_MULTI = ("findings", "question", "info")
_CLAUDE_RECS = ("OK", "TOLAK", "TANYA_ADMIN", "KEPUTUSAN_OWNER")
_EMPTY = re.compile(r"(?i)^[\s\-.()]*(kosong|tidak ada|tdk ada|none|n/?a|nihil)?[\s\-.()]*$")
_LINK = re.compile(r"(?i)https?://|www\.|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|id|net|org|io|ly|me|app|link|co|xyz|site|info|biz|gl)\b")


def parse_claude(text):
    """The reviewer's fields. Tolerates Drive's markdown escapes ("VERSI\\_FILE", "1\\."), bold markers and
    trailing spaces; lines outside the known fields are dropped."""
    text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|>~])", r"\1", str(text or "")).replace("\r", "")
    raw, key = {}, None
    for line in text.split("\n"):
        m = re.match(r"^[\s*_#>]*([A-Za-z][A-Za-z_ ]{2,30}?)[\s*_]*:[\s*_]*(.*)$", line)
        name = re.sub(r"[\s_]+", "_", m.group(1).strip()).upper() if m else ""
        if name in _CLAUDE_KEYS:
            key = _CLAUDE_KEYS[name]
            raw[key] = [m.group(2).strip().strip("*_").strip()]
        elif key in _CLAUDE_MULTI:
            raw[key].append(line.strip())
    out = {}
    for key, lines in raw.items():
        if key in _CLAUDE_MULTI:
            value = "\n".join(lines).strip()
            if key == "findings":
                value = "\n".join([x for x in value.split("\n") if x.strip()][:3])
            out[key] = "" if _EMPTY.fullmatch(value) else value
        else:
            out[key] = lines[0]
    rec = re.sub(r"[\s-]+", "_", out.get("rec", "").upper()).strip("_")
    out["rec"] = rec if rec in _CLAUDE_RECS else ""
    agree = out.get("agree", "").upper().strip(" .")
    out["agree"] = agree if agree in ("YA", "TIDAK") else ""
    out["code"] = out.get("code", "").strip(" .").upper()
    version = out.get("forVersion", "").split()
    out["forVersion"] = version[0].strip("`'\".,").lower() if version else ""
    return out


def read_claude(state, now, only=None):
    """List the Claude folder, read each open code's newest reply when it changed, keep it if it reviewed the
    file as it is now. only: one code, for the Apps Script's "check now". Returns the number of reviews
    taken, or None when Drive is not signed in."""
    files = claude_files()
    if files is None:
        return None
    best = {}
    for f in files:
        m = _CLAUDE_NAME.match(str(f.get("name") or ""))
        if not m:
            continue
        code, ver = m.group(1).upper(), int(m.group(2) or 1)
        if only and code != only:
            continue
        case = find(state, code)
        if not case or case["status"] not in OPEN:
            continue
        modified = ts(f.get("modifiedTime")) or 0
        if modified and modified < case["createdAt"] - 60:
            continue  # last month's case with the same code
        if code not in best or (ver, modified) > best[code][0]:
            best[code] = ((ver, modified), f, case)
    seen = state.setdefault("claudeSeen", {})
    taken = 0
    for code, ((ver, _), f, case) in best.items():
        stamp = f"{f.get('id')}|{f.get('modifiedTime')}"
        if seen.get(code) == stamp:
            continue
        review = parse_claude(claude_read(f["id"], f.get("mimeType") or ""))
        seen[code] = stamp
        if review["code"] != code:
            logger.info(f"[Approvals] Claude file {f.get('name')!r} names {review['code'] or 'no code'}, ignored")
            continue
        if review["forVersion"] != file_version(case):
            _log(case, now, f"Tinjauan Claude v{ver} dilewati: untuk Versi {review['forVersion'] or '-'}, file sekarang Versi {file_version(case)}")
            continue
        take_review(state, case, review, ver, f, now)
        taken += 1
    for code in list(seen):
        if code not in best and (not only or code == only):
            seen.pop(code)
    return taken


def take_review(state, case, review, ver, f, now):
    case["claude"] = {"version": ver, "rec": review["rec"], "agree": review["agree"], "findings": scrub(review.get("findings", ""))[:600],
                      "question": review.get("question", ""), "info": review.get("info", ""), "summary": scrub(" ".join(review.get("summary", "").split()))[:300],
                      "reviewedAt": review.get("reviewedAt", ""), "fileId": f.get("id"), "forVersion": review["forVersion"]}
    _log(case, now, f"Tinjauan Claude v{ver} (Versi {review['forVersion']}): {review['rec'] or '-'}, setuju dengan Lorium: {review['agree'] or '-'}")
    if case["status"] == "sent" and placement(case) == "decide" and not case["claude"]["question"]:
        # Sent as Siap OK before Claude answered, and Claude does not agree: out of "OK semua", into the next digest.
        case.update(status="decision", decisionSentAt=None, decisionWhy="tinjauan Claude", readyAt=now)
        last = state.get("lastSummary") or {}
        last["codes"] = [c for c in last.get("codes", []) if c != case["code"]]
        _log(case, now, "Dikeluarkan dari Siap OK: Claude tidak menyarankan OK")


# Claude's other files ("KPI-DDGG - claude", "PROMO-SBY - claude", ...): no approval case behind them, the owner
# has already approved their text. INFO_KE_GRUP_WA and PERTANYAAN_ADMIN_WA go as written to GRUP_WA, once, and the
# file gets "TERKIRIM_LORIUM: <time>" or "GAGAL_LORIUM: <why>" so the owner and Claude see it in Drive.
_ANY_CLAUDE = re.compile(r"(?i)^\s*(.+?)\s*-\s*claude(?:\s*-\s*v\s*(\d+))?\s*(?:\.(?:txt|md))?\s*$")
_DONE_MARK = re.compile(r"(?im)^\W*(TERKIRIM|GAGAL)[\\_ ]+LORIUM\s*:")
# A failure only because WhatsApp did not deliver is retried: that line is removed when the file goes out.
_WA_FAILED = re.compile(r"(?im)^\W*GAGAL[\\_ ]+LORIUM\s*:\s*WhatsApp tidak terkirim[^\n]*\n?")
GENERAL_TRIES = 5


def stamp_wib(now):
    t = wib(now)
    return f"{t.day} {MONTHS[t.month - 1]} {t.year} {t:%H.%M} WIB"


def general_group(name, groups):
    """(jid, title) of the Lorium group GRUP_WA names, or ("", why): the exact group name first, then the branch's
    admin group ("Daily Dose Green Garden - grup admin" -> "Daily Dose GG - ADM")."""
    want = re.sub(r"(?i)\s*[-(]?\s*(grup|group)\s+(admin|adm)\s*\)?\s*$", "", str(name or "")).strip(" -")
    want = re.sub(r"\s*\([^)]*\)", "", want).strip(" -") or want
    if not want or _EMPTY.fullmatch(want):
        return "", "GRUP_WA kosong"
    mine = [g for g in groups if _lorium_group(g)]
    exact = [g for g in mine if norm(g.get("name")) in (norm(name), norm(want))]
    if len(exact) == 1:
        return exact[0]["jid"], exact[0].get("name") or exact[0]["jid"]
    jid = group_for(want, mine)
    if jid:
        return jid, _group_title(jid, mine)
    return "", f"grup \"{want}\" tidak ditemukan di grup Lorium"


def _mark_file(f, raw, line):
    from agent import lrm_google
    body = raw.rstrip() + "\n" + line + "\n"
    lrm_google.drive_upload(f.get("name"), body, None, f["id"])


def general_round(state, now, groups=None, files=None, read=None, mark=None, send=None):
    """Send every non-approval Claude file that has not been sent; returns how many went out, None without Drive."""
    files = claude_files() if files is None else files
    if files is None:
        return None
    read, mark, send = read or claude_read, mark or _mark_file, send or send_group
    newest = {}
    for f in files:
        m = _ANY_CLAUDE.match(str(f.get("name") or ""))
        if not m or re.fullmatch(r"(?i)A\d{1,4}", m.group(1).strip()):
            continue  # approval codes go through the queue
        code, ver = m.group(1).strip().upper(), int(m.group(2) or 1)
        if code not in newest or (ver, f.get("modifiedTime") or "") > newest[code][0]:
            newest[code] = ((ver, f.get("modifiedTime") or ""), f)
    memo = state.setdefault("generalFiles2", {})
    sent = 0
    for code, (_, f) in sorted(newest.items()):
        info = memo.setdefault(f["id"], {})
        if info.get("done") or info.get("seen") == f.get("modifiedTime"):
            continue
        raw = read(f["id"], f.get("mimeType") or "")
        if _WA_FAILED.search(raw or "") and not re.search(r"(?im)^\W*TERKIRIM[\\_ ]+LORIUM\s*:", raw):
            raw = _WA_FAILED.sub("", raw)
        if _DONE_MARK.search(raw or ""):
            info.update(done=True)
            continue
        review = parse_claude(raw)
        texts = [review[k] for k in ("info", "question") if review.get(k) and not _EMPTY.fullmatch(review[k])]
        why = ""
        if not texts:
            why = "INFO_KE_GRUP_WA dan PERTANYAAN_ADMIN_WA kosong"
        else:
            if groups is None:
                groups = gateway_groups()
            jid, title = general_group(review.get("group"), groups)
            why = "" if jid else title
            for text in texts if jid else []:
                held = group_send_problem(text, title, now)
                if held:
                    why = "kode approval di teks tidak cocok dengan grup " + title
                # A Drive file is text anyone with edit access (or a prompt-injected reviewer) can write:
                # no links or phone numbers into a branch group, and nothing longer than a normal notice.
                elif _LINK.search(text):
                    why = "berisi tautan, tidak dikirim ke grup"
                elif _PHONE.search(text):
                    why = "berisi nomor telepon, tidak dikirim ke grup"
                elif len(text) > 2 * QUESTION_MAX:
                    why = f"lebih dari {2 * QUESTION_MAX} karakter, tidak dikirim ke grup"
        if why:
            mark(f, raw, f"GAGAL_LORIUM: {why}")
            info.update(done=True)
            logger.info(f"[Approvals] {f.get('name')!r} not sent: {why}")
            continue
        if TEST_MODE:
            for text in texts:
                send_owner(f"[TES - seharusnya ke grup {title}]\n{text}")
            info["seen"] = f.get("modifiedTime")
            continue
        try:
            for text in texts[info.get("parts", 0):]:
                send(jid, text)
                info["parts"] = info.get("parts", 0) + 1
        except Exception as e:  # noqa: BLE001 - tried again next minute, then written as failed
            if getattr(e, "status", 0) == 503 or "not connected" in str(e):
                # Lorium's number is unlinked: wait for it, however long; the gateway tells the owner.
                logger.warning(f"[Approvals] {f.get('name')!r} waits: Lorium's WhatsApp is not connected")
                break
            info["tries"] = info.get("tries", 0) + 1
            logger.warning(f"[Approvals] {f.get('name')!r} not sent ({info['tries']}): {type(e).__name__}: {str(e)[:150]}")
            if info["tries"] >= GENERAL_TRIES:
                mark(f, raw, f"GAGAL_LORIUM: WhatsApp tidak terkirim setelah {GENERAL_TRIES} kali coba")
                info.update(done=True)
            continue
        info.update(done=True, sentAt=now)
        sent += 1
        logger.info(f"[Approvals] {f.get('name')!r} sent to {title}")
        try:
            mark(f, raw, f"TERKIRIM_LORIUM: {stamp_wib(now)}")
        except Exception as e:  # noqa: BLE001 - sent all the same; never sent twice
            logger.warning(f"[Approvals] {f.get('name')!r} sent, status not written to Drive: {type(e).__name__}")
    return sent


def gateway_setup():
    """Lorium's groups with their members ({jid, name, members: [{number, name}]}) from the gateway."""
    return (_gateway(f"/whatsapp/internal/setup?agent={urllib.parse.quote(AGENT)}", None) or {}).get("groups") or []


def admin_mention(case, jid):
    """The number to tag with Claude's message: the admin's known number, else the one group member whose
    WhatsApp name matches the request's "requested by" name. Several matches or none: no tag."""
    if case.get("adminNumber"):
        return case["adminNumber"]
    name = _g(case.get("request"), "requestedBy", "name") or case.get("admin") or ""
    if not norm(name):
        return None
    try:
        group = next((g for g in gateway_setup() if g.get("jid") == jid), None)
    except Exception as e:  # noqa: BLE001 - the message still goes out, untagged
        logger.info(f"[Approvals] group members not read for a tag: {type(e).__name__}")
        return None
    numbers = {re.sub(r"\D", "", str(m.get("number") or "")) for m in (group or {}).get("members") or []
               if isinstance(m, dict) and same_words(m.get("name"), name)}
    numbers.discard("")
    return numbers.pop() if len(numbers) == 1 else None


# Test mode (APPROVAL_TEST_MODE=true): Claude's group messages go to the owner instead, marked with the group
# they were meant for, untagged, and are not counted as sent: once it is off they go to the group, unless
# LRMAGENT_APPROVAL_SKIP_TEST_RESEND=true drops the ones already shown in test mode.
_on = lambda name: os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")  # noqa: E731
TEST_MODE = _on("APPROVAL_TEST_MODE") or _on("LRMAGENT_APPROVAL_TEST_MODE")
SKIP_TEST_RESEND = _on("LRMAGENT_APPROVAL_SKIP_TEST_RESEND")


GROUP_TEXT_MAX = int(os.environ.get("LRMAGENT_GROUP_TEXT_MAX", "250") or 250)
_SHORTEN = """Ringkas pertanyaan WhatsApp untuk admin cabang ini. Kode, nama member, kelas, tanggal dan paket sudah
tertulis di atas pertanyaan, jangan ditulis lagi. Aturan:
- Poin bernomor, maksimal 3, satu kalimat per poin, satu pertanyaan atau permintaan per poin.
- Pakai hanya angka, tanggal dan nama yang ada di pesan asli; jangan menambah fakta.
- Tanpa salam, tanpa penutup, tanpa emoji, tanpa tanda pisah panjang, maksimal {limit} karakter.
Tulis hanya pesannya.

PESAN ASLI:
{text}"""


def shorten_for_group(text, post=None):
    """(text to send, shortened?): a text over GROUP_TEXT_MAX is rewritten short by the model; any new
    number, a longer result or a failure keeps the original, so facts never change on the way."""
    if len(text) <= GROUP_TEXT_MAX:
        return text, False
    body = {"model": os.environ.get("LRMAGENT_VOICE_FAST_MODEL", "deepseek-flash"), "max_tokens": 400, "temperature": 0.1,
            "messages": [{"role": "user", "content": _SHORTEN.format(limit=GROUP_TEXT_MAX, text=text)}]}
    try:
        if post is None:
            from config import conf
            key = conf().get("deepseek_api_key")
            if not key:
                return text, False
            base = (conf().get("deepseek_api_base") or "https://api.deepseek.com/v1").rstrip("/")
            reply = _http("POST", base + "/chat/completions", body, {"Authorization": f"Bearer {key}"}, timeout=60)
        else:
            reply = post(body)
        short = str(reply["choices"][0]["message"].get("content") or "").strip()
    except Exception:  # noqa: BLE001 - the original goes out instead
        return text, False
    short = re.sub(r"```[a-z]*\n?|```", "", short).replace("**", "").replace("\u2014", ",").strip()
    if not short or len(short) > GROUP_TEXT_MAX * 1.3 or len(short) >= len(text):
        return text, False
    if set(re.findall(r"\d+", short)) - set(re.findall(r"\d+", text)):
        return text, False  # a number that was not in the original: never send it
    return short, True


def _group_title(jid, groups=None):
    for g in groups if groups is not None else gateway_groups():
        if g.get("jid") == jid:
            return g.get("name") or jid
    return jid


# PERTANYAAN_ADMIN_WA waits for the admin's answer; INFO_KE_GRUP_WA is a note that changes nothing.
_TO_GROUP = {"question": ("claudeAsked", "Pertanyaan Claude", "pertanyaan Claude"),
             "info": ("claudeInfo", "Info Claude", "info Claude")}


# Only the owner decides. A text for the group that announces a decision ("tidak disetujui", "ditolak",
# "sesi tidak dikembalikan") is never sent: the admin would act on it before the owner has.
_DECISION = re.compile(r"(?i)\b(tidak\s+disetujui|disetujui|ditolak|di-?tolak|di-?approve|di-?acc|sudah\s+acc|"
                       r"sesi\s+(tidak\s+)?dikembalikan|keputusan\s+(owner|reyner|bapak|pak))\b")


def _claude_prepare(case, now, groups, field):
    """Claude's text for the branch group once every check passed: {"case", "text" (the question part, its own
    header lines dropped), "jid", ...}, or (None, why not) with any skip recorded on the case."""
    c = claude_review(case)
    if not c or not c.get(field):
        return None, f"no {field}"
    if case["status"] not in OPEN or (field == "question" and case["status"] == "owner_asked"):
        return None, f"case is {case['status']}"
    key, label, lower = _TO_GROUP[field]
    done = case.setdefault(key, [])
    if any(a.get("forVersion") == c["forVersion"] for a in done):
        return None, "already handled for this file version"
    code = case["code"]
    raw = "\n".join(line.rstrip() for line in c[field].strip().split("\n"))
    text = drop_own_header(case, raw)
    if len(text) > QUESTION_MAX:
        text = text[:QUESTION_MAX].rsplit(" ", 1)[0].rstrip() + " ..."
    record = {"forVersion": c["forVersion"], "claudeVersion": c.get("version"), "at": now}
    if any(a.get("text") == text for a in done):
        done.append({**record, "skipped": "sama dengan pesan sebelumnya"})
        _log(case, now, f"{label} v{c.get('version')} sama dengan yang sudah dikirim, tidak dikirim lagi")
        return None, "same text as before"
    if _DECISION.search(raw):
        done.append({**record, "skipped": "menyebut keputusan sebelum owner memutuskan"})
        _log(case, now, f"{label} v{c.get('version')} tidak dikirim ke grup: menyebut keputusan, padahal belum ada OK/TOLAK owner")
        send_owner(f"Approval Queue: {lower} untuk {code} ({short_branch(case['branch'])}) menyebut keputusan "
                   f"(mis. \"tidak disetujui\"), jadi tidak dikirim ke grup. Keputusan tetap di Bapak lewat OK/TOLAK {code}.")
        return None, "announces a decision the owner has not made"
    if _LINK.search(raw):
        done.append({**record, "skipped": "berisi tautan"})
        _log(case, now, f"{label} v{c.get('version')} berisi tautan, tidak dikirim ke grup admin")
        send_owner(f"Approval Queue: {lower} untuk {code} ({short_branch(case['branch'])}) berisi tautan, "
                   f"jadi tidak dikirim ke grup admin. Isinya ada di file {code} - claude di Drive.")
        return None, "contains a link; the owner was told"
    jid = group_for(case["branch"], groups)
    if not jid:
        done.append({**record, "skipped": "grup admin tidak ditemukan"})
        _log(case, now, f"{label} v{c.get('version')} tidak dikirim: grup admin cabang tidak ditemukan")
        return None, "branch admin group not found"
    shown = any(t.get("field") == field and t.get("forVersion") == c["forVersion"] for t in case.get("testSent") or [])
    if TEST_MODE and shown:
        return None, "already shown to the owner in test mode"
    if not TEST_MODE and shown and SKIP_TEST_RESEND:
        done.append({**record, "skipped": "sudah dilihat owner di mode tes, tidak dikirim ulang"})
        _log(case, now, f"{label} v{c.get('version')} tidak dikirim ke grup: sudah dilihat di mode tes")
        return None, "shown in test mode; resend skipped"
    return {"case": case, "field": field, "c": c, "record": record, "text": text, "jid": jid}, ""


def _claude_send(items, now, groups=None):
    """One message to one group for Claude's texts with the same problem: each code's context block, then the
    text once (shortened when long; the context block is never shortened). Returns (sent, why not)."""
    first = items[0]
    field, jid = first["field"], first["jid"]
    key, label, _ = _TO_GROUP[field]
    text = first["text"]
    if len({i["text"] for i in items}) > 1:
        # The same question with each member's own name: the shared one says "member" (names are in the blocks).
        name = str(first["case"].get("member") or "")
        for word in [name] + sorted(name.split(), key=len, reverse=True):
            if len(word) > 1:
                text = re.sub(rf"(?i)\b{re.escape(word)}\b", "member", text)
        text = re.sub(r"(?i)\bmember(\s+member)+\b", "member", text)
    question, did = shorten_for_group(text)
    if did:
        question = drop_own_header(first["case"], question)
    cases = [i["case"] for i in items]
    codes = [c["code"] for c in cases]
    message = case_message(cases, question)
    for i in items:
        case, c = i["case"], i["c"]
        if did:
            case.setdefault("claudeOriginals", []).append({"field": field, "forVersion": c["forVersion"], "text": i["text"], "at": now})
            _log(case, now, f"{label} v{c.get('version')} diringkas dari {len(i['text'])} ke {len(question)} karakter (asli di PESAN ASLI CLAUDE)")
    if TEST_MODE:
        send_owner(f"[TES - seharusnya ke grup {_group_title(jid, groups)}]\n{message}")
        for i in items:
            i["case"].setdefault("testSent", []).append({"field": field, "forVersion": i["c"]["forVersion"], "at": now})
            _log(i["case"], now, f"TES: {label} v{i['c'].get('version')} (Versi {i['c']['forVersion']}) dikirim ke owner, belum ke grup")
        return False, "test mode: sent to the owner"
    tag = {c["code"]: admin_mention(c, jid) for c in cases}
    send_group(jid, message, list(dict.fromkeys(t for t in tag.values() if t)) or None)
    together = {"group": codes} if len(codes) > 1 else {}
    for i in items:
        case, c = i["case"], i["c"]
        case.setdefault(key, []).append({**i["record"], "text": i["text"], **together})
        if field == "question":
            case.update(status="asking_admin", question=question, questionSentAt=now, askedAt=now, askedBy="claude")
            case.setdefault("qa", []).append({"from": "claude", "q": question, "at": now, **together})
        others = [x for x in codes if x != case["code"]]
        _log(case, now, f"{label} v{c.get('version')} (Versi {c['forVersion']}) dikirim ke grup admin"
             + (" dengan tag admin" if tag[case["code"]] else "") + (f", satu pesan dengan {_codes_text(others)}" if others else ""))
    return True, ""


def claude_to_group(state, case, now, groups=None, field="question"):
    """Claude's text for one code to the branch admin group, once per file version, never to the owner.
    Returns (sent, why not)."""
    item, why = _claude_prepare(case, now, groups, field)
    return _claude_send([item], now, groups) if item else (False, why)


def claude_round(state, now, groups=None):
    """Claude's notes, then questions, of every open code: in each branch group, codes whose text is the same
    go out as one message."""
    cases = sorted(state["cases"].values(), key=lambda c: int(c["code"][1:]))
    for field in ("info", "question"):
        batches = {}
        for case in cases:
            item, _ = _claude_prepare(case, now, groups, field)
            if item:
                batches.setdefault((item["jid"], claude_key(case, item["text"])), []).append(item)
        for items in batches.values():
            _claude_send(items, now, groups)


def check_code(code, now=None):
    """The Apps Script saw a new or changed Claude file for this code: read it from Drive now (same rules as
    the 5-minute round) and send its group text. The posted text is never used.
    Returns {"sent": bool, "reason": str}."""
    now = now or time.time()
    code = str(code or "").strip().upper()
    if not re.fullmatch(r"A\d{1,4}", code):
        return {"sent": False, "reason": "not an approval code"}
    with _lock:
        state = load()
        case = find(state, code)
        if not case:
            return {"sent": False, "reason": f"{code} is not in the queue"}
        if case["status"] not in OPEN:
            return {"sent": False, "reason": f"{code} is closed ({case['status']})"}
        if state.get("held"):
            return {"sent": False, "reason": "the queue is on hold"}
        track_version(case, now)
        try:
            taken = read_claude(state, now, only=code)
        except Exception as e:  # noqa: BLE001 - the 5-minute round tries again
            logger.warning(f"[Approvals] Claude file for {code} not read: {type(e).__name__}: {str(e)[:200]}")
            save(state)
            return {"sent": False, "reason": f"Drive read failed ({type(e).__name__})"}
        if taken is None:
            save(state)
            return {"sent": False, "reason": "Drive is not signed in on LRMagent"}
        if not claude_review(case):
            save(state)
            return {"sent": False, "reason": f"no Claude review for the current file version ({file_version(case)})"}
        sent, why = [], []
        for field in ("info", "question"):
            try:
                ok, reason = claude_to_group(state, case, now, None, field)
            except Exception as e:  # noqa: BLE001 - nothing recorded, so the next round sends it
                ok, reason = False, f"WhatsApp send failed ({type(e).__name__})"
            (sent if ok else why).append(field if ok else f"{field}: {reason}")
        try:
            sync_drive(state)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Approvals] Drive log failed: {str(e)[:200]}")
        save(state)
    return {"sent": bool(sent), "reason": ("sent " + " and ".join(sent)) if sent else "; ".join(why)}


def sync_drive(state):
    for case in state["cases"].values():
        if not case.get("driveDirty"):
            continue
        file_id = drive_write(case.get("driveName") or drive_name(case), drive_text(case), case.get("driveFileId", ""), state)
        if file_id is None:
            return  # Drive not signed in: try again later
        case.update(driveFileId=file_id, driveName=case.get("driveName") or drive_name(case), driveDirty=False)


def _group_done(state, case, action, reason, now, groups=None):
    """The owner's OK/TOLAK on a request that exists only in the group: nothing runs in any system, the branch
    group is asked to process it (the requester tagged when the name matches one member)."""
    code, ok = case["code"], action == "OK"
    stamp = f"{wib(now):%Y-%m-%d %H:%M}"
    reason = str(reason or "").strip().rstrip(" .")
    text = (f"{code} disetujui owner: {describe(case['request'], True).rstrip(' .')}. Mohon diproses di sistem." if ok
            else f"{code} ditolak owner: {reason}.")
    case.update(status="approved" if ok else "rejected", decision={"action": action, "at": stamp, **({"reason": reason} if reason else {})})
    _log(case, now, f"Owner {action}{f': {reason}' if reason else ''} ({NOT_IN_SYSTEM.lower()}, tidak ada yang dijalankan di sistem)")
    try:
        jid = group_for(case["branch"], groups) or case.get("groupJid") or ""
        if not jid:
            raise ApiError("grup admin cabang tidak ditemukan")
        tag = admin_mention(case, jid)
        send_group(jid, text, [tag] if tag else None)
    except Exception as e:  # noqa: BLE001 - the decision stands; the owner hears the message did not go out
        case["execution"] = {"result": f"pesan ke grup gagal: {e}", "at": stamp}
        _log(case, now, f"Pesan ke grup gagal: {e}")
        return f"{code} {'disetujui' if ok else 'ditolak'}, tapi pesan ke grup admin gagal terkirim."
    case["execution"] = {"result": f"tidak ada di sistem; pesan ke grup: {text}", "at": stamp}
    _log(case, now, "Grup admin diminta memproses di sistem" if ok else "Grup admin diberi tahu")
    if ok:
        return f"{code} disetujui. Permintaan ini tidak ada di sistem; grup admin sudah diminta memprosesnya."
    return f"{code} ditolak. Grup admin sudah diberi tahu."


def _approve(state, case, now, groups=None):
    code = case["code"]
    if case["status"] not in AWAITING_OWNER + (GROUP_DECIDED,):
        why = {"asking_admin": "masih menunggu jawaban admin", "ready": "belum dikirim ke Bapak, masuk daftar approval berikutnya",
               "approved": "sudah di-approve", "rejected": "sudah ditolak", "closed": "sudah tidak pending di sistem"}
        return f"{code} belum di-approve: {why.get(case['status'], case['status'])}."
    if group_only(case):
        return _group_done(state, case, "OK", "", now, groups)
    try:
        req = api_get(case["id"])
    except ApiError as e:
        return f"{code} belum di-approve: sistem Daily Dose {e}."
    if req.get("status") != "pending":
        case["status"] = "closed"
        _log(case, now, f"Tidak di-approve: status di sistem {req.get('status')}")
        return f"{code} tidak di-approve: di sistem statusnya {req.get('status')}."
    if str(req.get("version")) != str(case.get("version") if case["status"] == GROUP_DECIDED else case.get("sentVersion")):
        return _changed(state, case, req, now)
    note = f"Approval Queue {code}: OK owner via WhatsApp" + (f". Anomali dijelaskan admin: {case['explained']}" if case.get("explained") else "")
    try:
        out = api_decide(case["id"], "approve", {"note": note, "approvedBy": OWNER_NAME, "code": code, "expectedVersion": req.get("version")})
    except ApiError as e:
        if e.status == 409:
            try:
                return _changed(state, case, api_get(case["id"]), now)
            except ApiError:
                return f"{code} belum di-approve: data berubah di sistem, saya cek ulang."
        _log(case, now, f"Approve gagal: {e}")
        return f"{code} belum di-approve: sistem Daily Dose {e}."
    case.update(status="approved", decision={"action": "OK", "at": f"{wib(now):%Y-%m-%d %H:%M}"},
                execution={"result": "approved di sistem", "at": f"{wib(now):%Y-%m-%d %H:%M}"})
    if isinstance(out, dict) and isinstance(out.get("request"), dict):
        case["request"] = out["request"]
    _log(case, now, "Owner OK, di-approve di sistem")
    try:
        jid = group_for(case["branch"], groups)
        if jid:
            send_group(jid, admin_done_text(case))
            _log(case, now, "Admin diberi tahu di grup")
    except Exception as e:  # noqa: BLE001 - the approval stands; the owner hears about the message
        _log(case, now, f"Pesan ke grup gagal: {e}")
        return f"{code} sudah di-approve, tapi pesan ke grup admin gagal terkirim."
    return f"{code} sudah di-approve."


def _changed(state, case, req, now):
    """The request changed since the owner saw it: no approval, re-check and send again."""
    _log(case, now, f"Tidak di-approve: versi berubah ({case.get('sentVersion')} ke {req.get('version')})")
    case["audit"] = None  # always a fresh check, even when the re-read looks the same
    settle(case, req, now, "data berubah di sistem")
    if case["status"] in ("ready", "decision"):
        case["resend"] = True
    return f"{case['code']} tidak di-approve: datanya berubah di sistem sejak dikirim. Saya cek ulang dan kirim lagi."


def reject_code(req, reason):
    """Daily Dose needs a reasonCode for session adjustments (no "other" there); reschedules default to OTHER."""
    kind = str(req.get("type") or "")
    low = str(reason or "").lower()
    if kind == "session_adjustment":
        if re.search(r"bukti|foto|screenshot|evidence", low):
            return {"reasonCode": "INVALID_EVIDENCE"}
        if re.search(r"dobel|double|duplikat|sudah pernah|sama dengan", low):
            return {"reasonCode": "DUPLICATE_REQUEST"}
        return {"reasonCode": "OUT_OF_SCOPE"}
    if kind == "reschedule":
        if re.search(r"penuh|full|tidak tersedia|tidak ada slot", low):
            return {"reasonCode": "TARGET_UNAVAILABLE"}
        if re.search(r"aturan|kebijakan|policy|batas", low):
            return {"reasonCode": "OUTSIDE_POLICY"}
        return {"reasonCode": "OTHER"}
    return {}


def _reject(state, case, reason, now, groups=None):
    code = case["code"]
    if case["status"] in FINAL:
        return f"{code} sudah selesai ({case['status']})."
    if group_only(case):
        return _group_done(state, case, "TOLAK", reason, now, groups)
    try:
        req = api_get(case["id"])
        api_decide(case["id"], "reject", {"reason": reason, "approvedBy": OWNER_NAME, "code": code, "expectedVersion": req.get("version"),
                                          **reject_code(req, reason)})
    except ApiError as e:
        _log(case, now, f"Tolak gagal: {e}")
        return f"{code} belum ditolak di sistem: {e}."
    case.update(status="rejected", decision={"action": "TOLAK", "reason": reason, "at": f"{wib(now):%Y-%m-%d %H:%M}"},
                execution={"result": "rejected di sistem", "at": f"{wib(now):%Y-%m-%d %H:%M}"})
    _log(case, now, f"Owner TOLAK: {reason}")
    try:
        jid = group_for(case["branch"], groups)
        if jid:
            send_group(jid, f"{code} ditolak owner. Alasan: {reason}")
    except Exception as e:  # noqa: BLE001
        _log(case, now, f"Pesan ke grup gagal: {e}")
    return f"{code} ditolak."


def _ask(state, case, question, now, groups=None):
    code = case["code"]
    if case["status"] in FINAL:
        return f"{code} sudah selesai ({case['status']})."
    jid = group_for(case["branch"], groups)
    if not jid:
        return f"{code}: grup admin {case['branch']} tidak ditemukan."
    send_group(jid, case_message([case], f"Pertanyaan owner: {question}"))
    case.update(status="owner_asked", askedAt=now)
    case.setdefault("qa", []).append({"from": "owner", "q": question, "at": now})
    _log(case, now, f"Owner TANYA: {question}")
    return f"Pertanyaan {code} diteruskan ke admin {short_branch(case['branch'])}."


def is_hr_code(text):
    """OK/TOLAK with a KARYAWAN BARU code (K3) and no Approval Queue code."""
    t = str(text or "")
    return bool(re.match(r"(?i)^\s*(ok|oke|tolak)\s+k\d{1,4}\b", t)) and not re.search(r"(?i)\ba\d{1,4}\b", t)


def owner_reply(text, now=None, groups=None):
    """Handle the owner's reply. Returns the message for the owner, or None when the text is not one."""
    now = now or time.time()
    if re.match(r"(?i)^\s*tutup\b", str(text or "")):
        try:
            from agent import lrm_followups
        except ImportError:
            import lrm_followups
        return lrm_followups.owner_close(text, now)
    if is_hr_code(text):
        try:
            from agent import lrm_hr_register
        except ImportError:
            import lrm_hr_register
        return lrm_hr_register.owner_reply(text, now)
    parsed = parse_reply(text)
    if parsed is None:
        return None
    if parsed["action"] == "unclear":
        return f"Belum jelas. {parsed['why']}\n{REPLY_HELP}"
    with _lock:
        state = load()
        out = []
        if parsed["action"] == "approve_all":
            codes = state["lastSummary"].get("codes") or []
            if not codes:
                return "Tidak ada kode Siap OK di daftar approval terakhir."
            # Digests of one wave go out one after another: "OK semua" typed while they arrive could
            # approve codes not read yet.
            if now - float(state["lastSummary"].get("at") or 0) < 60:
                return (f"Daftar approval baru saja bertambah ({_codes_text(codes)}). Balas \"OK semua\" lagi setelah "
                        f"semua pesan approval masuk, atau sebut kodenya, mis. OK {codes[0]}.")
            parsed = {"action": "approve", "codes": codes}
        for code in dict.fromkeys(parsed.get("codes") or [parsed.get("code")]):
            case = find(state, code)
            if not case:
                out.append(f"{code} tidak ada di antrean approval.")
            elif parsed["action"] == "approve":
                out.append(_approve(state, case, now, groups))
            elif parsed["action"] == "reject":
                out.append(_reject(state, case, parsed["reason"], now, groups))
            else:
                out.append(_ask(state, case, parsed["question"], now, groups))
        save(state)
    return "\n".join(out)


# Admin side (the approval_queue tool)

def _claims(args):
    keys = {"class_type": "class", "date": "date", "time": "time", "branch": "branch", "member": "member", "participants": "participants"}
    return {v: args.get(k) for k, v in keys.items() if args.get(k) not in (None, "")}


def _admin_number(case, args):
    """The admin's WhatsApp number when the caller passes it (admin_number), so Claude's question can tag them."""
    digits = re.sub(r"\D", "", str(args.get("admin_number") or ""))
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    if 8 <= len(digits) <= 15:
        case["adminNumber"] = digits


def open_from_admin(group_branch, args, now=None):
    """An admin tagged Lorium with a request: match it in the system, audit, and say what to reply."""
    now = now or time.time()
    message = str(args.get("message") or "")[:2000]
    claims = _claims(args)
    with _lock:
        state = load()
        try:
            items = [r for r in api_pending() if r.get("id") and same_branch(branch_name(r), group_branch)]
        except ApiError as e:
            _api_down(e, now)
            save(state)
            return {"reply": "Sistem sedang tidak bisa dicek. Permintaan ini saya teruskan ke owner.", "code": ""}
        code = str(args.get("code") or "").upper()
        if code:
            case = find(state, code)
            items = [r for r in items if case and str(r["id"]) == case["id"]]
        if claims.get("member"):
            items = [r for r in items if same_words(claims["member"], _g(r, "member", "name"))]
        if claims.get("date") and len(items) > 1:
            on_day = [r for r in items if ts(_g(r, "booking", "startAt")) and wib(ts(_g(r, "booking", "startAt"))).date().isoformat() == str(claims["date"])[:10]]
            items = on_day or items
        if not items:
            save(state)
            who = claims.get("member") or "member ini"
            return {"reply": f"Permintaan untuk {who} belum ada di sistem (pending). Mohon diinput dulu di sistem, lalu tag Lorium lagi.", "code": ""}
        if len(items) > 1:
            lines = []
            for r in items[:6]:
                c, new = ensure_case(state, r, now)
                if new:
                    settle(c, r, now)
                lines.append(f"{c['code']}: {describe(r)}")
            save(state)
            return {"reply": "Ada beberapa permintaan pending:\n" + "\n".join(lines) + "\nYang mana? Sebutkan kodenya.", "code": ""}
        req = items[0]
        case, _ = ensure_case(state, req, now)
        if case["status"] in FINAL:
            save(state)
            return {"reply": f"{case['code']} sudah selesai ({case['status']}).", "code": case["code"]}
        if message:
            case.setdefault("adminTexts", []).append(scrub(message))
            case["admin"] = str(args.get("admin_name") or "")[:80]
        _admin_number(case, args)
        case["claims"] = {**case.get("claims", {}), **claims}
        was = case["status"]
        _log(case, now, f"Admin {case.get('admin') or ''} tag Lorium dengan permintaan ini")
        settle(case, req, now, "dicek ulang dengan pesan admin")
        if was in AWAITING_OWNER and case["status"] == "ready":
            case["resend"] = True
        reply = _reply_for(case, now)
        try:
            sync_drive(state)
        except Exception as e:  # noqa: BLE001 - the loop writes it on its next round
            logger.warning(f"[Approvals] Drive file not written: {str(e)[:200]}")
        save(state)
        return {"reply": reply, "code": case["code"]}


def _reply_for(case, now):
    code = case["code"]
    if case["status"] == "asking_admin":
        qa = case.setdefault("qa", [])
        if not qa or qa[-1].get("a") or qa[-1]["q"] != case["question"]:
            qa.append({"from": "lorium", "q": case["question"], "at": now})
        case.update(questionSentAt=now, askedAt=now)
        return case_message([case], case["question"])
    if case["status"] == "decision":
        return f"{code} tercatat. Permintaan ini perlu keputusan owner dan sudah diteruskan."
    return f"{code} tercatat, data cocok dengan sistem. Masuk antrean approve owner."


_WAITING = ("asking_admin", "owner_asked", "decision")


def _open_question(case):
    return next((q for q in reversed(case.get("qa") or []) if not q.get("a")), None)


def answer_from_admin(group_branch, args, now=None):
    """The admin answered Lorium's question (or the owner's TANYA): record it and re-check the system.
    code may name several codes ("A5 A6"); an answer to a message that covered several codes (its "group")
    is recorded for each of them, so a reply quoting that message counts for all."""
    now = now or time.time()
    named = list(dict.fromkeys(c.upper() for c in re.findall(r"(?i)\bA\d{1,4}\b", str(args.get("code") or "")))) \
        or [str(args.get("code") or "").upper()]
    answer = scrub(str(args.get("answer") or "").strip())[:600]
    with _lock:
        state = load()
        cases, errors = [], []
        for code in named:
            case = find(state, code)
            if not case or not same_branch(case["branch"], group_branch):
                errors.append(f"{code} tidak ada di antrean cabang ini.")
            elif case["status"] not in _WAITING:
                errors.append(f"{code} tidak sedang menunggu jawaban admin.")
            elif not answer:
                errors.append(f"{code}: jawabannya belum terbaca, mohon ditulis lagi.")
            else:
                cases.append(case)
        for case in list(cases):
            group = (_open_question(case) or {}).get("group") or []
            for code in group:
                other = find(state, code)
                if (other and other not in cases and other["status"] in _WAITING and same_branch(other["branch"], group_branch)
                        and (_open_question(other) or {}).get("group") == group):
                    cases.append(other)
        cases.sort(key=lambda c: int(c["code"][1:]))
        done = {}
        for case in cases:
            done.setdefault(_answer_one(state, case, answer, args, now), []).append(case["code"])
        if cases:
            save(state)
    phrases = {"forwarded": "jawaban {} diteruskan ke owner", "decide": "{} diteruskan ke owner untuk diputuskan",
               "ready": "{} sudah cocok. Masuk antrean approve owner"}
    said = [phrases[k].format(_codes_text(codes)) + "." for k, codes in done.items()]
    if said:
        errors.append("Terima kasih, " + " ".join([said[0]] + [x[:1].upper() + x[1:] for x in said[1:]]))
    return {"reply": "\n".join(errors), "code": " ".join(c["code"] for c in cases) or named[0]}


def _answer_one(state, case, answer, args, now):
    """Record the answer on one case and move it: "forwarded" (back to the owner who asked), "decide" or "ready"."""
    open_q = _open_question(case)
    if open_q:
        open_q.update(a=answer, at_a=now)
    else:
        case.setdefault("qa", []).append({"from": "lorium", "q": case.get("question") or "-", "a": answer, "at": now})
    case.setdefault("adminTexts", []).append(answer)
    case["claims"] = {**case.get("claims", {}), **_claims(args)}
    _admin_number(case, args)
    _log(case, now, f"Admin menjawab: {answer}")
    was = case["status"]
    if was == "owner_asked" or (was == "decision" and case.get("decisionSentAt")):
        case.update(status="decision", decisionSentAt=None, decisionWhy="jawaban admin untuk owner")
        return "forwarded"
    try:
        req = case["request"] if group_only(case) else api_get(case["id"])
    except ApiError as e:
        _api_down(e, now)
        _to_decision(case, now, "sistem tidak bisa dicek ulang")
        return "forwarded"
    result = audit_case(case, req, now)
    case.update(request=req, version=req.get("version"), audit=result)
    blocking = [i for i in result["issues"] if i["kind"] != "pattern"]
    if result["owner"] or blocking or (result["issues"] and not args.get("explained")):
        _to_decision(case, now, "anomali belum terjelaskan" if (blocking or result["issues"]) else "selalu ke owner")
        return "decide"
    case.update(status="ready", explained=answer[:160], readyAt=now)
    _log(case, now, "Anomali dijelaskan admin, data cocok: siap approve")
    return "ready"


def status_text(group_branch=""):
    with _lock:
        state = load()
    rows = [c for c in state["cases"].values() if c["status"] in OPEN and (not group_branch or same_branch(c["branch"], group_branch))]
    label = {"asking_admin": "menunggu jawaban admin", "ready": "siap, menunggu ringkasan", "sent": "menunggu OK owner",
             "decision": "menunggu keputusan owner", "owner_asked": "menunggu jawaban admin atas pertanyaan owner"}
    rows.sort(key=lambda c: int(c["code"][1:]))
    return "\n".join(f"{c['code']} - {short_branch(c['branch'])} - {describe(c['request'])}: {label[c['status']]}" for c in rows) or "Tidak ada yang terbuka."


# Branch groups: requests posted only in WhatsApp, and decisions by the owner or management there.

# The model only classifies; a message must also carry one of these words to count.
_REQUEST_WORDS = re.compile(r"(?i)\b(batal\w*|pembatalan|cancel\w*|perpanjang\w*|extend\w*|extension|freeze|cuti|refund|"
                            r"pengembalian\s+dana|transfer|pindah\w*|reschedule\w*|resched|jadwal\s+ulang|ganti\s+jadwal)\b")
_DECISION_WORDS = re.compile(r"(?i)\b(hangus|tolak|ditolak|setuju|disetujui|approved?|di-?approve|acc|di-?acc|refund|"
                             r"reschedule|batal|dibatalkan|transfer|perpanjang|diperpanjang|freeze)\b")
GROUP_KINDS = {"cancel": "cancel", "extension": "package extension", "freeze": "membership freeze", "refund": "refund",
               "transfer": "transfer", "reschedule": "reschedule"}
ROLES = ("owner", "management")

_GROUP_PROMPT = """Pesan baru di grup WhatsApp admin cabang "{group}". Tugasmu dua.
1. requests: pesan admin yang meminta persetujuan untuk seorang member: batal (cancel), perpanjang paket (extension), freeze, refund, transfer sesi atau paket antar member atau cabang (transfer), atau reschedule di luar aturan (reschedule). Pertanyaan biasa, laporan, info jadwal atau obrolan bukan permintaan.
   kind: cancel, extension, freeze, refund, transfer atau reschedule. memberName: nama member persis seperti di pesan. details: inti permintaan (kelas, tanggal, alasan), paling banyak 15 kata, tanpa nomor telepon.
2. decisions: pesan bertanda [OWNER] atau [MANAGEMENT] yang memutuskan salah satu KASUS TERBUKA, dengan menyebut kodenya atau nama member dan permintaannya ("Ratih K hangus", "A12 tolak", "batal Ratih disetujui"). code: kode kasusnya, "" kalau tidak disebut. memberName: nama member di pesan. decision: keputusannya, paling banyak 6 kata.
Hanya yang tertulis di pesan; jangan menebak. Satu pesan boleh berisi beberapa permintaan. msgIndex: nomor pesan.
Jawab hanya JSON: {{"requests": [{{"msgIndex": 1, "kind": "cancel", "memberName": "", "details": ""}}], "decisions": [{{"msgIndex": 2, "code": "", "memberName": "", "decision": ""}}]}}

KASUS TERBUKA DI CABANG INI:
{cases}

PESAN:
{messages}"""


def _group_json(text):
    data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    out = {}
    for key in ("requests", "decisions"):
        items = data.get(key) or [] if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError(key)
        out[key] = [i for i in items if isinstance(i, dict)]
    return out


def ask_model(prompt):
    """{"requests": [...], "decisions": [...]} from the model; raises when it fails or answers no JSON."""
    try:
        from agent import lrm_drive_notes as notes
    except ImportError:
        import lrm_drive_notes as notes
    return notes.ask(prompt, parse=_group_json, tag="Approvals")


def gateway_journal(hours):
    return (_gateway(f"/whatsapp/internal/journal?hours={int(hours)}", None) or {}).get("groups") or []


def _named(name, text):
    """The member's name is in the message: the model may not bring in anyone else."""
    words = [w for w in norm(name).split() if len(w) >= 3] or norm(name).split()
    said = set(norm(text).split())
    return bool(words) and all(any(s.startswith(w) for s in said) for w in words)


def open_group_case(state, branch, jid, entry, k, member, details, now):
    """A request from a group message: joined to the open case of the same member and kind, else a new code
    with its Drive file. Returns (case, new)."""
    at = entry["at"] / 1000
    who = scrub(entry.get("who") or "admin")[:60]
    text = scrub(entry.get("text"))[:600]
    record = {"at": at, "who": who, "text": text}
    case = matching_case(state, branch, member, k)
    if case:
        if record not in case.setdefault("groupMessages", []):
            case["groupMessages"].append(record)
            case.setdefault("adminTexts", []).append(text)
            _log(case, now, f"Pesan grup dari {who} ditambahkan: {_short(text, 120)}")
            if case["status"] in OPEN:
                was = case["status"]
                settle(case, case["request"], now, "pesan grup baru")
                if was in AWAITING_OWNER and case["status"] in ("ready", "decision"):
                    case["resend"] = True
        return case, False
    key = f"{jid}|{entry['at']}|{norm(member)}|{k}"
    req = {"id": "g:" + hashlib.sha1(key.encode()).hexdigest()[:12], "source": "group", "type": k, "status": "pending",
           "createdAt": wib(at).isoformat(), "branch": {"name": branch}, "member": {"name": member}, "reason": details,
           "requestedBy": {"name": who, "role": "admin, lewat grup WhatsApp"}}
    case, _ = ensure_case(state, req, now)
    case.update(source="group", admin=who, groupJid=jid, groupMessages=[record], adminTexts=[text])
    settle(case, req, now, "dari grup")
    return case, True


def decide_in_group(state, case, entry, decision, now):
    """The owner or management decided this case in the group: it leaves every question, digest list and
    reminder. Nothing runs in a system; the owner's own OK/TOLAK still can."""
    at = entry["at"] / 1000
    who = scrub(entry.get("who") or "")[:60]
    case.update(status=GROUP_DECIDED, askedAt=None, resend=False,
                groupDecision={"by": entry["role"], "who": who, "at": at, "text": scrub(entry.get("text"))[:600], "decision": decision})
    last = state.get("lastSummary") or {}
    last["codes"] = [c for c in last.get("codes", []) if c != case["code"]]
    _log(case, now, f"Diputuskan di grup oleh {entry['role']} {who} {wib(at):%H:%M}: {decision}. Tidak ada yang dijalankan di sistem")


def _decided_case(state, branch, entry, item):
    """The open case an owner/management message decides, or None. The code or the member's name must be in
    the message itself, and a group request must be older than the decision."""
    cases = [c for c in state["cases"].values() if c["status"] in OPEN and same_branch(c["branch"], branch)]
    code = str(item.get("code") or "").strip().upper()
    hits = [c for c in cases if c["code"] == code] if code else []
    if not hits and item.get("memberName"):
        hits = [c for c in cases if same_member(item["memberName"], c.get("member"))]
    if len(hits) != 1:
        return None
    case, text = hits[0], entry.get("text") or ""
    first = (str(case.get("member") or "").split() or [""])[0]
    if not (re.search(rf"(?i)\b{case['code']}\b", text) or _named(first, text)):
        return None
    if from_group(case.get("request")) and (ts(case["request"].get("createdAt")) or 0) > entry["at"] / 1000:
        return None
    return case


def _group_messages(state, branch, name, msgs, asks, rules, now):
    """One model call for one group's new messages; applies what passes the guards. Returns the codes opened."""
    open_cases = [c for c in sorted(state["cases"].values(), key=lambda c: int(c["code"][1:]))
                  if c["status"] in OPEN and same_branch(c["branch"], branch)]
    listing = "\n".join(f"{c['code']} | {c.get('member') or '-'} | {jenis(c.get('request') or {})} | {_short(request_text(c.get('request') or {}), 80)}"
                        for c in open_cases) or "(tidak ada)"
    shown = "\n".join(f"[{i}] [{wib(e['at'] / 1000):%H:%M}] {'[' + e['role'].upper() + '] ' if e.get('role') in ROLES else ''}"
                      f"{e.get('who') or 'Anggota'}: {scrub(e.get('text'))[:800]}" for i, e in enumerate(msgs, 1))
    answer = ask_model(_GROUP_PROMPT.format(group=name, cases=listing, messages=shown))
    pick = lambda item, allowed: (msgs[item["msgIndex"] - 1] if isinstance(item.get("msgIndex"), int)  # noqa: E731
                                  and 1 <= item["msgIndex"] <= len(msgs) and msgs[item["msgIndex"] - 1] in allowed else None)
    opened = []
    for item in answer.get("requests") or []:
        entry = pick(item, asks)
        k = GROUP_KINDS.get(norm(item.get("kind")))
        member = " ".join(str(item.get("memberName") or "").split())[:60]
        if not entry or not k or not _named(member, entry.get("text")):
            continue
        details = " ".join(scrub(item.get("details")).split()[:15])
        case, new = open_group_case(state, branch, entry.get("jid") or "", entry, k, member, details, now)
        if new:
            opened.append(case["code"])
    for item in answer.get("decisions") or []:
        entry = pick(item, rules)
        if not entry:
            continue
        case = _decided_case(state, branch, entry, item)
        if case:
            decision = " ".join(scrub(item.get("decision")).split()[:6]) or _DECISION_WORDS.search(entry["text"]).group(1).lower()
            decide_in_group(state, case, entry, decision, now)
    return opened


def group_round(state, now, groups=None):
    """New member messages in the branch ADM groups Lorium is in. A group's read-up-to mark moves only after
    its messages were classified, so a model failure loses nothing: the next round tries them again."""
    groups = gateway_groups() if groups is None else groups
    branches = {g["jid"]: branch_for_group(g["jid"], groups) for g in groups if g.get("jid")}
    branches = {jid: b for jid, b in branches.items() if b}
    if not branches:
        return
    marks = state.setdefault("groupRead", {})
    first = int((now - GROUP_LOOKBACK) * 1000)
    since = min(marks.get(jid) or first for jid in branches)
    hours = min(72, int((now * 1000 - since) / 3_600_000) + 1)
    for g in gateway_journal(hours):
        jid, branch = g.get("jid"), branches.get(g.get("jid"))
        if not branch:
            continue
        mark = marks.get(jid) or first
        msgs = sorted((e for e in g.get("entries") or [] if e.get("kind") == "member" and isinstance(e.get("at"), (int, float))
                       and mark < e["at"] <= now * 1000), key=lambda e: e["at"])[:GROUP_BATCH]
        if not msgs:
            continue
        for e in msgs:
            e["jid"] = jid
        asks = [e for e in msgs if e.get("role") not in ROLES and _REQUEST_WORDS.search(e.get("text") or "")]
        rules = [e for e in msgs if e.get("role") in ROLES and _DECISION_WORDS.search(e.get("text") or "")]
        if asks or rules:
            name = _group_title(jid, groups)
            try:
                opened = _group_messages(state, branch, name, msgs, asks, rules, now)
            except Exception as e:  # noqa: BLE001 - the mark stays: these messages are read again next round
                why, action = _sysalert().model_problem(e)
                logger.warning(f"[Approvals] group {jid} not classified: {type(e).__name__}: {str(e)[:200]}")
                _sysalert().report(f"approvals:groups:{jid}", f"Permintaan approval di grup {_sysalert().group_name(name)} tidak bisa dibaca: {why}; dicoba lagi",
                                   action, retrying=True, now=now)
                continue
            _sysalert().resolved(f"approvals:groups:{jid}", now)
            if opened:
                logger.info(f"[Approvals] from group {jid}: {', '.join(opened)}")
        marks[jid] = msgs[-1]["at"]


# Model hold: when Lorium's model fails, nothing more goes to the groups or the owner's queue until it answers again.

def hold(reason, now=None):
    now = now or time.time()
    with _lock:
        state = load()
        first = not state.get("held")
        state["held"] = {"reason": str(reason)[:300], "at": now}
        save(state)
    why, action = _sysalert().model_problem(reason)
    _sysalert().report("approvals:model", f"Approval Queue ditahan karena {why}; tidak ada yang dikirim ke grup", action,
                       retrying=action is None, now=now)
    return first


def resume():
    with _lock:
        state = load()
        if not state.get("held"):
            return False
        state["held"] = None
        save(state)
    _sysalert().resolved("approvals:model")
    return True


# Loop

def run_once(now=None):
    now = now or time.time()
    with _lock:
        state = load()
        if now - state.get("lastGroups", 0) >= GROUP_EVERY - 5:
            try:
                group_round(state, now)
                state["lastGroups"] = now
                _sysalert().resolved("approvals:journal", now)
            except Exception as e:  # noqa: BLE001 - the read-up-to marks did not move; next round reads again
                logger.warning(f"[Approvals] group messages not read: {type(e).__name__}: {str(e)[:200]}")
                _sysalert().report("approvals:journal", "Pesan grup cabang untuk Approval Queue tidak terbaca", retrying=True, now=now)
        try:
            general_round(state, now)
            _sysalert().resolved("approvals:general", now)
        except Exception as e:  # noqa: BLE001 - next minute again
            logger.warning(f"[Approvals] Claude files not sent: {type(e).__name__}: {str(e)[:200]}")
            _sysalert().report("approvals:general", "File Claude di Drive belum bisa dikirim ke grup", retrying=True, now=now)
        try:
            if now - state.get("lastPoll", 0) >= POLL_EVERY - 5:
                poll(state, now)
                state["lastPoll"] = now
                for _, _, name in SYSTEMS.values():
                    _sysalert().resolved(f"approvals:api:{name}", now)
            for case in state["cases"].values():
                if case["status"] in OPEN:
                    track_version(case, now)
            if now - state.get("lastClaude", 0) >= CLAUDE_EVERY - 5:
                try:
                    read_claude(state, now)
                    state["lastClaude"] = now
                    _sysalert().resolved("approvals:claude", now)
                except Exception as e:  # noqa: BLE001 - without Claude the digest still goes out after 70 minutes
                    logger.warning(f"[Approvals] Claude folder not read: {type(e).__name__}: {str(e)[:200]}")
                    _sysalert().report("approvals:claude", "File tinjauan Claude untuk approval di Drive tidak bisa dibaca",
                                       retrying=True, now=now)
            tick(state, now)
            _sysalert().resolved("approvals:loop", now)
        except ApiError as e:
            _api_down(e, now)
        except Exception as e:  # noqa: BLE001 - keep the loop alive; lrm_sysalert tells the owner if it lasts
            logger.warning(f"[Approvals] round failed: {type(e).__name__}: {str(e)[:200]}")
            _sysalert().report("approvals:loop", "Putaran Approval Queue gagal", "developer cek log LRMagent", now=now)
        try:
            sync_drive(state)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Approvals] Drive log failed: {str(e)[:200]}")
        save(state)


def _loop():
    while True:
        if enabled():
            run_once()
        time.sleep(TICK)


_started = False


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, name="lrm-approvals", daemon=True).start()
    logger.info(f"[Approvals] {'on' if enabled() else 'off (no LRMAGENT_DD_API_* / LRMAGENT_LF_API_*)'} for: {', '.join(BRANCHES)}")
