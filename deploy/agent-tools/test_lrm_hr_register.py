"""Standalone tests for KARYAWAN BARU (python3 test_lrm_hr_register.py): form parsing, checks, usernames,
approvals, HRD errors, expiry and the Drive log. The HRD API, WhatsApp and Drive are fakes."""
import datetime
import os
import sys
import tempfile
import types


def _mod(name):
    m = types.ModuleType(name)
    sys.modules[name] = m
    return m


_mod("common")
_mod("common.log").logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                                  error=lambda *a, **k: None, debug=lambda *a, **k: None)
_mod("config").conf = lambda: {"external_api_token": "t"}
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["LRMAGENT_HRD_API_TOKEN"] = "tok"
os.environ["LRMAGENT_HR_NUMBERS"] = "081255550001:Ana"
import lrm_hr_register as hr  # noqa: E402
import lrm_sysalert as alert  # noqa: E402

alert.STATE_FILE = tempfile.mktemp(suffix=".json")
ALERTS = []
alert.send = ALERTS.append

FAILS = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        FAILS.append(name)


T0 = datetime.datetime(2026, 12, 14, 10, 0, tzinfo=hr.WIB).timestamp()
ANA = "6281255550001"
BUDI = "6281266660002"   # an active employee
NEW = "6281277770003"    # an unknown number
OPTIONS = {
    "branches": [{"id": 1, "name": "Daily Dose GG", "aliases": ["DD GG"]}, {"id": 2, "name": "Sunrise GG"},
                 {"id": 3, "name": "Daily Dose SBY", "aliases": ["Surabaya"]}],
    "positions": [{"id": 10, "name": "Coach"}, {"id": 11, "name": "Front Desk"}, {"id": 12, "name": "Head Coach"}],
    "statuses": [{"value": "tetap", "label": "tetap", "supported": True}, {"value": "kontrak", "label": "kontrak", "supported": True}, {"value": "training", "label": "training", "supported": True}, {"value": "freelance", "label": "freelance", "supported": False}],
    "shifts": [{"code": "P", "name": "Pagi"}, {"code": "S", "name": "Siang"}, {"code": "M", "name": "Malam"},
               {"code": "fleksibel", "name": "Fleksibel"}],
}


class Fake:
    def reset(self):
        self.created, self.wa, self.owner, self.drive = [], [], [], {}
        self.taken = {"andi.wijaya"}
        self.create_error = None
        self.wa_fail = False
        self.down = False
        hr.STATE_FILE = tempfile.mktemp(suffix=".json")
        hr._options_cache.update(data=None, at=0)
        ALERTS.clear()

    def options(self):
        if self.down:
            raise hr.HrdError("tidak bisa dihubungi (URLError)")
        return OPTIONS

    def by_phone(self, phone):
        if self.down:
            raise hr.HrdError("tidak bisa dihubungi (URLError)")
        return {"registered": True, "active": True, "name": "Budi", "branch": "Daily Dose GG"} if phone == BUDI else {"registered": False}

    def username(self, u):
        if u in self.taken:
            n = 2
            while f"{u}{n}" in self.taken:
                n += 1
            return {"available": False, "suggestion": f"{u}{n}"}
        return {"available": True, "suggestion": u}

    def create(self, body):
        if self.down:
            raise hr.HrdError("tidak bisa dihubungi (URLError)")
        if self.create_error:
            e, self.create_error = self.create_error, None
            raise e
        self.created.append(body)
        return {"employeeId": 7, "userId": 9, "username": body["username"], "loginUrl": "https://hrd.hrgroup.id/login"}

    def send_wa(self, phone, text):
        if self.wa_fail and phone not in (ANA, BUDI):
            raise OSError("gateway 404")
        self.wa.append((phone, text))

    def drive_write(self, name, content, file_id, state):
        fid = file_id or f"f{len(self.drive) + 1}"
        self.drive[fid] = (name, content)
        return fid


F = Fake()
hr.hrd_options, hr.hrd_by_phone, hr.hrd_username, hr.hrd_create = F.options, F.by_phone, F.username, F.create
hr.send_wa, hr.send_owner, hr.drive_write = F.send_wa, (lambda text: F.owner.append(text)), F.drive_write

FILLED = """Nama lengkap: Andi Wijaya
Nama panggilan: Andi
No WA: 0812-7777-0003
Email (opsional):
Cabang: dd gg
Jabatan: coach
Status (tetap/kontrak/training): Kontrak
Tanggal mulai: 15 Des 2026
Shift (P/S/M/fleksibel/kantor): P
Gaji pokok per bulan: 4,5jt"""

# Parsing and single checks

F.reset()
fields, secret = hr.parse_form("- Nama Lengkap : Siti\n*NO WA*: 0812\nGaji pokok/fee per hari: 150rb\nEmail (opsional):\nNIK: 3171\nhalo")
check("parse: loose labels, empty and unknown lines left out", fields == {"fullName": "Siti", "phone": "0812", "salary": "150rb"})
check("parse: NIK is noticed and dropped", secret and "nik" not in str(fields).lower())
check("parse: nama panggilan is not nama lengkap", hr.parse_form("Nama panggilan: Sit")[0] == {"nickname": "Sit"})
check("dates", [hr.parse_date(v) for v in ("15/12/2026", "15-12-2026", "15 Des 2026", "2026-12-15", "1 agustus 2027", "31/02/2026", "besok")]
      == ["2026-12-15", "2026-12-15", "2026-12-15", "2026-12-15", "2027-08-01", None, None])
check("money", [hr.parse_money(v) for v in ("4.500.000", "4,5jt", "150rb", "Rp 4.500.000", "150k", "2 juta", "abc")]
      == [4500000, 4500000, 150000, 4500000, 150000, 2000000, None])
check("phone", [hr.phone_norm(v) for v in ("0812-7777-0003", "+62 812 7777 0003", "812777700003", "12345")]
      == ["6281277770003", "6281277770003", "62812777700003", ""])
check("username: first.last, accents and punctuation gone", hr.username_base("José Ánder-son O'Brien") == "jose.obrien")
check("username: one word", hr.username_base("Sukarno") == "sukarno")
check("username: three words use first and last", hr.username_base("Andi Budi Wijaya") == "andi.wijaya")
check("username: taken -> the API's suggestion", hr.pick_username("Andi Wijaya") == "andi.wijaya2")
check("username: free", hr.pick_username("Rina Sari") == "rina.sari")

# The owner, step by step, with corrections

F.reset()
r = hr.handle("", "KARYAWAN BARU", owner=True, now=T0)
check("start: the form, ready to copy", r.startswith("Nama lengkap:\nNama panggilan:\nNo WA:") and "Gaji pokok per bulan:" in r)
r = hr.handle("", "Nama lengkap: Andi Wijaya\nCabang: GG\nStatus: magang\nTanggal mulai: besok\nShift: X\nGaji pokok: banyak\nJabatan: kepala\nNo WA: 12", owner=True, now=T0 + 60)
check("ask-back: one message, each problem on its own line", r.startswith("Data belum lengkap."))
check("ask-back: ambiguous branch", "Cabang: 'GG' cocok dengan 2 cabang: Daily Dose GG, Sunrise GG. Tulis yang mana." in r)
check("ask-back: empty field", "Nama panggilan: belum diisi." in r)
check("ask-back: status", "Status: 'magang' tidak dikenal. Pilih tetap, kontrak atau training." in r)
check("ask-back: date", "Tanggal mulai: 'besok' tidak bisa dibaca." in r)
check("ask-back: shift", "Shift: 'X' tidak dikenal. Pilih Pagi, Siang, Malam atau Fleksibel." in r)
check("ask-back: salary", "Gaji pokok per bulan: 'banyak' tidak bisa dibaca." in r)
check("ask-back: position not found lists the options", "Jabatan: 'kepala' tidak ditemukan. Pilihan: Coach, Front Desk, Head Coach." in r)
check("ask-back: phone", "No WA: '12' bukan nomor WhatsApp yang benar." in r)
check("ask-back: email is optional", "Email" not in r)
r = hr.handle("", "Cabang: Daily Dose GG\nNama panggilan: Andi\nStatus: kontrak\nTanggal mulai: 15/12/2026\nShift: p\nGaji pokok: 4.500.000\nJabatan: head\nNo WA: 081277770003",
              owner=True, now=T0 + 120)
check("corrections merge into the draft: summary", r.startswith("Ringkasan karyawan baru:") and "Cabang: Daily Dose GG" in r and "Jabatan: Head Coach" in r)
check("summary: username with the collision number", "Username: andi.wijaya2" in r)
check("summary: asks OK or BATAL", r.endswith("Balas OK untuk membuat akun, atau BATAL."))
check("summary: money and date", "Gaji pokok per bulan: Rp 4.500.000" in r and "Tanggal mulai: 15 Des 2026" in r)
check("a chat message while a draft is open still goes to the agent", hr.handle("", "jadwal besok apa?", owner=True, now=T0 + 150) is None)
r = hr.handle("", "OK", owner=True, now=T0 + 180)
body = F.created[-1] if F.created else {}
check("OK: created with the checked values", body.get("branchId") == 1 and body.get("positionId") == 12 and body.get("status") == "kontrak"
      and body.get("shift") == "P" and body.get("salary") == 4500000 and body.get("startDate") == "2026-12-15"
      and body.get("phone") == "6281277770003" and body.get("username") == "andi.wijaya2" and body.get("code") == "K1")
check("OK: no NIK/NPWP/bank fields are sent", not any(k for k in body if any(w in k.lower() for w in ("nik", "npwp", "bank", "rekening"))))
check("OK: requester report", r.startswith("Pendaftaran Andi Wijaya berhasil. Username: andi.wijaya2.") and "Info login sudah dikirim" in r)
wa = F.wa[-1] if F.wa else ("", "")
check("employee WA: to their number with login, username, password and the rules",
      wa[0] == "6281277770003" and "https://hrd.hrgroup.id/login" in wa[1] and "Username: andi.wijaya2" in wa[1] and "Password: 12345678" in wa[1]
      and "Wajib ganti password saat login pertama." in wa[1] and "Isi sendiri NIK KTP, NPWP dan nomor rekening di sistem setelah login." in wa[1])
log = list(F.drive.values())[-1] if F.drive else ("", "")
check("Drive log: name YYYY-MM-DD - Nama - Cabang", log[0] == "2026-12-14 - Andi Wijaya - Daily Dose GG")
check("Drive log: the facts", all(s in log[1] for s in ("Nama: Andi Wijaya", "Jabatan: Head Coach", "Status: kontrak", "Username: andi.wijaya2",
                                                         "Diinput oleh: Reyner", "Hasil: berhasil", "Tanggal mulai: 15 Des 2026")))
check("Drive log: no password, salary or phone", not any(s in log[1] for s in ("12345678", "4500000", "4.500.000", "6281277770003", "0812")))
check("draft closed after the account is made", hr.handle("", "OK", owner=True, now=T0 + 200) is None)

# Whole form in one go, NIK typed in, WA to the employee fails

F.reset()
F.wa_fail = True
hr.handle(ANA, "KARYAWAN BARU", now=T0)
r = hr.handle(ANA, FILLED + "\nNIK: 3171000000000001\nNo rekening: BCA 123", now=T0 + 60)
check("NIK/rekening typed: dropped and explained", "tidak dikirim lewat WhatsApp" in r and "3171000000000001" not in r and r.startswith("Ringkasan"))
r = hr.handle(ANA, "ok", now=T0 + 120)
check("an approver in LRMAGENT_HR_NUMBERS creates with their own OK", len(F.created) == 1)
check("WA to the employee failed: the requester gets the login info", "gagal terkirim" in r and "Password: 12345678" in r and "Username: andi.wijaya2" in r)
check("Drive log names Ana", "Diinput oleh: Ana" in list(F.drive.values())[-1][1])

# 409 / 422

F.reset()
F.create_error = hr.HrdError("Employee exists", 409, "EMPLOYEE_EXISTS")
hr.handle("", "KARYAWAN BARU\n" + FILLED, owner=True, now=T0)
r = hr.handle("", "OK", owner=True, now=T0 + 60)
check("409 EMPLOYEE_EXISTS: short reason", r == "Pendaftaran Andi Wijaya gagal: karyawan sudah terdaftar.")
check("409: failure logged to Drive", "Hasil: gagal: karyawan sudah terdaftar" in list(F.drive.values())[-1][1])

F.reset()
F.create_error = hr.HrdError("Username taken", 409, "USERNAME_TAKEN")
hr.handle("", "KARYAWAN BARU\n" + FILLED, owner=True, now=T0)
F.taken.add("andi.wijaya2")
r = hr.handle("", "OK", owner=True, now=T0 + 60)
check("409 username taken: retried once with the next suggestion", F.created and F.created[-1]["username"] == "andi.wijaya3" and "berhasil" in r)

F.reset()
F.create_error = hr.HrdError("Validation failed", 422, "VALIDATION", {"email": ["sudah dipakai karyawan lain"], "startDate": "terlalu jauh"})
hr.handle("", "KARYAWAN BARU\n" + FILLED + "\nEmail: andi@x.com", owner=True, now=T0)
r = hr.handle("", "OK", owner=True, now=T0 + 60)
check("422: mapped back to the form fields", "Email: sudah dipakai karyawan lain" in r and "Tanggal mulai: terlalu jauh" in r)
r = hr.handle("", "Email: andi2@x.com", owner=True, now=T0 + 120)
check("422: still flags the unchanged field", "Tanggal mulai: terlalu jauh" in r and "Email" not in r.split("\n", 1)[1])
r = hr.handle("", "Tanggal mulai: 2026-12-16", owner=True, now=T0 + 180)
check("422: fixed fields give the summary again", r.startswith("Ringkasan"))
r = hr.handle("", "OK", owner=True, now=T0 + 240)
check("422: second try creates, same code", F.created and F.created[-1]["email"] == "andi2@x.com" and F.created[-1]["code"] == "K1")

# Technical errors

F.reset()
hr.handle("", "KARYAWAN BARU\n" + FILLED, owner=True, now=T0)
F.down = True
r = hr.handle("", "OK", owner=True, now=T0 + 60)
check("API down: short plain reply, draft kept", "tidak bisa dihubungi" in r and "balas OK lagi" in r)
check("API down: recorded in lrm_sysalert", "hr:api" in (alert.load().get("items") or {}))
F.down = False
r = hr.handle("", "OK", owner=True, now=T0 + 120)
check("API back: OK retries and creates", F.created and "berhasil" in r)

# BATAL and expiry

F.reset()
hr.handle("", "KARYAWAN BARU", owner=True, now=T0)
check("BATAL drops the draft", hr.handle("", "BATAL", owner=True, now=T0 + 10) == "Draf karyawan baru dibatalkan.")
check("after BATAL, a form line is a normal message", hr.handle("", "Cabang: Daily Dose GG", owner=True, now=T0 + 20) is None)
hr.handle("", "KARYAWAN BARU", owner=True, now=T0)
check("24 hours of silence drops the draft", hr.handle("", "Cabang: Daily Dose GG", owner=True, now=T0 + 24 * 3600 + 1) is None)
hr.handle("", "KARYAWAN BARU\nNama lengkap: X Y", owner=True, now=T0)
r = hr.handle("", "KARYAWAN BARU", owner=True, now=T0 + 30)
check("KARYAWAN BARU again restarts with an empty draft", r.startswith("Nama lengkap:\n") and hr.load(T0 + 40)["drafts"]["owner"]["raw"] == {})

# Someone else: an employee, then an approver decides

F.reset()
r = hr.handle(BUDI, "karyawan baru", now=T0)
check("an active employee may start", r.startswith("Nama lengkap:"))
hr.handle(BUDI, FILLED, now=T0 + 60)
r = hr.handle(BUDI, "OK", now=T0 + 120)
check("employee OK: not created, sent to the approvers", not F.created and r == "Data sudah diajukan ke approver dengan kode K1. Anda akan dikabari hasilnya di sini.")
check("approvers: the owner and LRMAGENT_HR_NUMBERS, with code and requester",
      F.owner and "Pengajuan karyawan baru K1, diajukan oleh Budi (6281266660002)" in F.owner[-1]
      and "Balas OK K1 untuk membuat akun, atau TOLAK K1 alasan." in F.owner[-1] and any(p == ANA and "K1" in t for p, t in F.wa))
check("an employee cannot approve their own request", hr.handle(BUDI, "OK K1", now=T0 + 130) is None and not F.created)
r = hr.handle(ANA, "OK K1", now=T0 + 180)
check("approver OK K1 creates", len(F.created) == 1 and r.startswith("K1 disetujui. Pendaftaran Andi Wijaya berhasil."))
check("the requester is told", any(p == BUDI and "K1 disetujui" in t for p, t in F.wa))
check("Drive log records who approved", "Disetujui/ditolak oleh: Ana" in list(F.drive.values())[-1][1] and "Diinput oleh: Budi" in list(F.drive.values())[-1][1])
check("a second OK K1 does nothing", "K1 tidak ada" in hr.owner_reply("OK K1", now=T0 + 200) and len(F.created) == 1)

F.reset()
hr.handle(BUDI, "KARYAWAN BARU\n" + FILLED, now=T0)
hr.handle(BUDI, "OK", now=T0 + 60)
r = hr.owner_reply("TOLAK K1 gaji belum disetujui", now=T0 + 120)
check("owner TOLAK K1 through the owner-reply route", r == "K1 ditolak. Pengaju sudah dikabari." and not F.created)
check("TOLAK: requester told the reason", any(p == BUDI and "ditolak. Alasan: gaji belum disetujui" in t for p, t in F.wa))
check("TOLAK: logged with the approver", "Hasil: ditolak: gaji belum disetujui" in list(F.drive.values())[-1][1]
      and "Disetujui/ditolak oleh: Reyner" in list(F.drive.values())[-1][1])

# An unknown number registering itself

F.reset()
r = hr.handle(NEW, "KARYAWAN BARU", now=T0)
check("an unknown number may register itself", r.startswith("Nama lengkap:"))
r = hr.handle(NEW, FILLED.replace("0812-7777-0003", "081299990000"), now=T0 + 60)
check("self: No WA must be the sender's own number", "No WA: harus nomor WhatsApp yang Anda pakai sekarang (6281277770003)." in r)
r = hr.handle(NEW, "apa ini", now=T0 + 90)
check("self: other text gets a hint, not the agent", r.startswith("Kirim data dengan format"))
hr.handle(NEW, "No WA: 081277770003", now=T0 + 120)
r = hr.handle(NEW, "OK", now=T0 + 180)
check("self: OK sends it to the approvers", "K1" in r and not F.created and "Andi Wijaya sendiri (6281277770003)" in F.owner[-1])
r = hr.owner_reply("OK K1", now=T0 + 240)
check("self: approved, the welcome goes to the new employee only", F.created and [p for p, _ in F.wa if p == NEW] == [NEW])
check("self: Drive log says who entered it, without the number",
      "Diinput oleh: Andi Wijaya (mendaftar sendiri)" in list(F.drive.values())[-1][1] and NEW not in list(F.drive.values())[-1][1])

F.reset()
for i in range(3):
    hr.handle(NEW, "KARYAWAN BARU", now=T0 + i)
check("rate limit: the 4th draft in a day is refused", "Batas 3 pendaftaran" in hr.handle(NEW, "KARYAWAN BARU", now=T0 + 10))
check("rate limit: the next day it works again", hr.handle(NEW, "KARYAWAN BARU", now=T0 + 86400).startswith("Nama lengkap:"))
check("approvers have no daily limit", all(hr.handle("", "KARYAWAN BARU", owner=True, now=T0 + i).startswith("Nama lengkap:") for i in range(5)))

# Who is ignored

F.reset()
check("an unknown number's other messages are not handled", hr.handle(NEW, "halo", now=T0) is None)
check("an unknown number cannot approve", hr.handle(NEW, "OK K1", now=T0) is None)
check("no phone and not the owner: ignored", hr.handle("", "KARYAWAN BARU", now=T0) is None)
saved = hr.API_TOKEN
hr.API_TOKEN = ""
check("off without a token", hr.handle("", "KARYAWAN BARU", owner=True, now=T0) is None)
hr.API_TOKEN = saved
F.down = True
r = hr.handle(NEW, "KARYAWAN BARU", now=T0)
check("HRD down at start: short reply", "tidak bisa dihubungi" in r)
F.down = False

# Echoed values cannot carry links or file references

F.reset()
hr.handle("", "KARYAWAN BARU", owner=True, now=T0)
r = hr.handle("", "Cabang: [x](/home/agent/cow/a.txt)", owner=True, now=T0 + 1)
check("echoed text is plain", "[x]" not in r and "](" not in r)

# The Approval Queue's owner-reply route hands K codes over

import lrm_approvals as q  # noqa: E402
check("is_hr_code", q.is_hr_code("OK K3") and q.is_hr_code("tolak k12 alasan") and not q.is_hr_code("OK A12 K3") and not q.is_hr_code("OK A12"))

# A pending K1 from last month keeps its code: the new month's first request gets K2.
import datetime as _dt
_hs = {"counter": {}, "pending": {}}
_k = hr.next_code(_hs, _dt.datetime(2026, 12, 28, tzinfo=_dt.timezone.utc).timestamp())
_hs["pending"][_k] = {}
check("monthly K code skips a pending one", hr.next_code(_hs, _dt.datetime(2027, 1, 2, tzinfo=_dt.timezone.utc).timestamp()) == "K2")
print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)
