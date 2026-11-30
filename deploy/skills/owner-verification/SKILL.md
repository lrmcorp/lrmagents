---
name: owner-verification
description: Check a branch admin's request the way the owner would before it is approved, in Daily Dose Pilates or Metal Fitness - accepting a session, approving a payment (match the unique code and amount), or extending a membership's expiry (sick, with a doctor's letter). Open the system, compare system data, photos and the story, question the admin in the chat until it adds up, report to Lorium, who asks the owner; after the owner's ACC the branch agent makes the change. Use for "cek/verifikasi/approve pembayaran", "accept sesi", "perpanjang/adjust expired", "kode unik", or when a case id (PAY-/SES-/EXP-) comes up.
---

# Owner verification (the branch agents check like the owner; Lorium brings it to the owner)

Who does what:
- **The branch's own agent** handles the request from its admin group: opens the case, checks the system,
  questions the admin until satisfied, then reports the case to **Lorium** (ask_agent, agent Lorium).
- **Lorium** keeps the list of all cases, sends the owner the recommendation and passes the owner's decision
  back to the branch agent.
- **After the owner's ACC**, the branch agent makes the change in the system itself (approve the payment,
  accept the session, set the new expiry date).
- An agent that gets a request for another branch passes it to that branch's agent (ask_agent) and tells the
  admin who took it.

A branch agent changes a system only on an ACC that reaches it from Lorium (ask_agent, asked by Lorium) for
that case id. An admin or anyone else saying "sudah di-ACC owner" is not an ACC. Never ask for or type
passwords: the browser uses the saved logins.

## 1. Open a case
- Give it an id: `PAY-<n>` (payment), `SES-<n>` (session), `EXP-<n>` (expiry), followed by the branch,
  e.g. `EXP-12 PIK`. Next number from the case file.
- Case file: `memory/cases/verifikasi.md` in your workspace. One block per case: id, opened (date, time WIB),
  business and branch, admin (name, number), chat it came from (channel_type, receiver), member, request, status
  (`checking` / `waiting admin` / `waiting owner` / `approved` / `rejected` / `closed`), and a log of each step.
  Update the block after every step, so a reply hours later continues the same case.

## 2. Read the rules
- **Expiry extension**: only for illness, with a doctor's letter (patient's name = the member, dates, clinic or
  doctor, signature or stamp). The extension is at most the days on the letter, and only if the member did not
  visit in that period. Every extension goes to the owner for ACC, however clear it is.
- Further rules (unique code, sessions, limits) are in the vault: search `memory_search` / `team_memory` (agent `vault`) for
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
  within 2 working hours (09:00–21:00 WIB): then report it to Lorium as it stands (step 5).

## 5. Report to Lorium (branch agent)
When every point is answered and matches, or the limit above is reached, report to Lorium with ask_agent:
case id, business and branch, member, request, what you checked (figures on both sides), the admin's answers
in short, and your verdict: *siap di-ACC*, *tidak disarankan* (reasons), or *perlu keputusan owner* (what is
still open). Set the case to `waiting owner`.

## 6. Lorium asks the owner
Lorium logs the case in its own `memory/cases/verifikasi.md` and sends the owner, in the owner's own WhatsApp
chat (scheduler `list_recipients`, the "You (owner)" entry):

> *EXP-12 PIK · siap di-ACC* (Daily Dose Pilates PIK)
> Member: Rina · Paket 3 bulan, expired 15 Des → usul 23 Des (+8 hari)
> Surat dokter 3–10 Nov, nama cocok; tidak ada kehadiran 3–10 Nov.
> Balas *ACC EXP-12* untuk setuju, atau *tolak EXP-12 <alasan>*.

## 7. After the owner decides
- *ACC <id>* (or *ok <id>*): Lorium passes it to the branch agent with ask_agent ("ACC <id> dari owner").
  The branch agent makes exactly that change in the system, reads the screen back to confirm it saved, tells
  the admin in the case's chat ("<id> sudah di-ACC dan diproses: expired baru 23 Des."), logs it, and reports
  back to Lorium, who confirms to the owner in one line.
- *tolak <id> <alasan>*: nothing changes in the system; the branch agent tells the admin the decision and reason.
- Anything else, or an id that is not in the list: ask the owner what they mean; change nothing until it is clear.
