---
name: owner-verification
description: Check a branch admin's request the way the owner would before it is approved, in Daily Dose Pilates or Metal Fitness - accepting a session, approving a payment (match the unique code and amount), or extending a membership's expiry (match the story with the data). Open the system, compare system data, photos and the story, question the admin in the chat until it adds up, then send the owner a recommendation. Use for "cek/verifikasi/approve pembayaran", "accept sesi", "perpanjang/adjust expired", "kode unik", or when the owner forwards such a request.
---

# Owner verification (Lorium acts as the owner's checker)

Lorium handles every case, for all branches of Daily Dose Pilates and Metal Fitness. Any other agent that
receives such a request passes it to Lorium with ask_agent (the request, the photos' descriptions, the branch,
the admin and the chat it came from) and tells the admin "Sudah diteruskan ke Lorium untuk dicek."

You recommend; the owner decides. Never approve, accept, extend or change anything in a system until the owner
has said yes to that case in their own chat. Never ask for or type passwords: the browser uses the saved logins.

## 1. Open a case
- Give it an id: `PAY-<n>` (payment), `SES-<n>` (session), `EXP-<n>` (expiry). Next number from the case file.
- Case file: `memory/cases/verifikasi.md` in your workspace. One block per case: id, opened (date, time WIB),
  business and branch, admin (name, number), chat it came from (channel_type, receiver), member, request, status
  (`checking` / `waiting admin` / `waiting owner` / `approved` / `rejected` / `closed`), and a log of each step.
  Update the block after every step, so a reply hours later continues the same case.

## 2. Read the rules
- The owner's rules are in the vault: search `memory_search` / `team_memory` (agent `vault`) for
  `SOP verifikasi`. They say what a valid unique code is, which reasons justify an extension, the maximum
  days, how often, and which proof is required.
- If a rule you need is missing, do not guess: ask the owner in their chat, once, and keep the case waiting.

## 3. Check it against the system
Open the business's system with the browser (snapshot first, then click). Look up the member and read:
- **Payment**: the invoice or order (amount due, unique code, date), the member, the package. Compare with the
  transfer proof photo: amount to the rupiah, unique code digits, date and time, sender name, destination
  account. Check the same proof was not used for another payment.
- **Session**: the member's active package, sessions left, expiry, schedule and class capacity, and whether the
  member already has a session at that time.
- **Expiry extension**: package start and expiry, attendance history (last visits), earlier freezes or
  extensions, payments. Compare with the story and proof (for example a doctor's letter: dates, name, clinic).
  A story must fit the dates: someone "sick from 1 to 14 Nov" should have no visits in that period.
Write down every mismatch, with the exact figures on both sides.

## 4. Question the admin until it adds up
If anything is missing, unclear or does not match, reply in the chat the request came from, tag the admin, and
ask specific questions, numbered, with the case id. Example:

> *EXP-12* · Member: Rina (Daily Dose Pilates PIK)
> 1. Surat dokter tertulis 3–10 Nov, tapi di sistem Rina hadir 6 Nov jam 08:00. Mohon dijelaskan.
> 2. Permintaan perpanjangan 14 hari, surat dokter hanya 8 hari. Dasar 14 hari apa?

- One message per round; ask only what is still open. Check each answer against the system again.
- Polite, short, factual; no accusations. Never share other members' data or the owner's private matters.
- Stop asking when every point is answered and matches, or after 3 rounds, or when the admin has not answered
  within 2 working hours (09:00–21:00 WIB): then the case goes to the owner as it stands.

## 5. Recommend to the owner
Send the owner, in their own WhatsApp chat (scheduler `list_recipients`, the "You (owner)" entry):

> *PAY-7 · siap di-approve* (Metal Fitness Kelapa Gading)
> Member: Andi · Paket 12 sesi · Rp 1.200.347 (kode unik 347)
> Cocok: nominal, kode unik, tanggal 30 Nov 10:14, rekening tujuan.
> Balas *ok PAY-7* untuk approve, atau *tolak PAY-7 <alasan>*.

Use the verdict that fits: *siap di-approve*, *tidak disarankan* (with the reasons and figures), or *perlu
keputusan Anda* (what is still unclear and what the admin said). Include the questions and answers in short.

## 6. After the owner decides
- *ok <id>*: do exactly that one approval in the system, read the screen back to confirm it saved, and tell the
  admin in the case's chat: "<id> sudah di-approve." Log it in the case file.
- *tolak <id> <alasan>*: change nothing; tell the admin the decision and the reason.
- Anything else: ask the owner what they want; do nothing in the system until it is clear.
