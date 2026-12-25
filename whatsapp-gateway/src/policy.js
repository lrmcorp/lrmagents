// Pure decisions for the gateway: who may talk to an agent, what text to send,
// and how to split replies. No I/O here, so it is unit tested directly.

import crypto from 'node:crypto';

// WhatsApp caps a text at 65k characters, but long walls read badly on a phone.
export const MAX_CHUNK = 3500;
const PAIRING_TTL_MS = 60 * 60 * 1000;
// Unanswered pairing requests per account; more are ignored until one expires.
const MAX_PENDING = 3;
const PAIRING_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'; // no 0/O/1/I

export const DEFAULT_SETTINGS = Object.freeze({
  // 'pairing': unknown senders get a code the owner approves in the console.
  // 'allowlist': only listed numbers. 'open': anyone. 'disabled': nobody.
  dmPolicy: 'pairing',
  allowFrom: [],
  ownerNumbers: [],
  // 'mention': answer in groups only when the linked number is @mentioned or
  // replied to, and only from allowed senders. 'off': ignore groups.
  groupPolicy: 'off',
});

// "6281234567890:7@s.whatsapp.net" -> "6281234567890"; works for LIDs too.
export function bareJid(jid) {
  return String(jid ?? '').split('@')[0].split(':')[0];
}

// "Message yourself": a message I sent into the chat whose address is my own
// number or my own LID. remoteJidAlt is deliberately not used: for messages I
// send, Baileys fills it with the sender's number (mine), not the chat's.
export function isSelfChat(key, myJids) {
  if (!key?.fromMe) return false;
  return isOwnChat(key.remoteJid, myJids);
}

// The account's own "Message yourself" chat: only the number's owner writes there.
export function isOwnChat(chat, myJids) {
  chat = String(chat ?? '');
  if (!chat) return false;
  return myJids.filter(Boolean).some((jid) => bareJid(jid) === bareJid(chat) && String(jid).endsWith('@lid') === chat.endsWith('@lid'));
}

export function digits(value) {
  return String(value ?? '').replace(/\D/g, '');
}

export function normalizeSettings(raw = {}) {
  const pick = (value, options, fallback) => (options.includes(value) ? value : fallback);
  return {
    // 'reply': the agent answers chats. 'monitor': a branch number LRMagent only reads (src/monitor.js); it never sends.
    mode: raw.mode === 'monitor' ? 'monitor' : 'reply',
    dmPolicy: pick(raw.dmPolicy, ['pairing', 'allowlist', 'open', 'disabled'], DEFAULT_SETTINGS.dmPolicy),
    allowFrom: [...new Set((raw.allowFrom ?? []).map(digits).filter((n) => n.length >= 6))],
    // The owner's own phones besides the linked one: treated like "Message yourself".
    ownerNumbers: [...new Set((raw.ownerNumbers ?? []).map(digits).filter((n) => n.length >= 6))],
    groupPolicy: pick(raw.groupPolicy, ['mention', 'off'], DEFAULT_SETTINGS.groupPolicy),
    // Quick messages in a row are answered together, after this much quiet (0: each on its own).
    batchMs: [0, 2500, 5000].includes(Number(raw.batchMs)) ? Number(raw.batchMs) : 2500,
    // Answer a voice note with a voice note too (needs text-to-speech set up in the console).
    voiceReplies: raw.voiceReplies === true,
  };
}

// "6281234567890:12@s.whatsapp.net" -> "6281234567890"; LIDs and groups -> ''.
export function phoneOf(jid) {
  if (!jid || !/@s\.whatsapp\.net$/.test(jid)) return '';
  return digits(jid.split('@')[0].split(':')[0]);
}

// The sender's phone number, using the alternate address Baileys 7 gives when
// WhatsApp addresses the chat by LID instead of phone number.
export function senderPhone(key) {
  const isGroup = String(key?.remoteJid ?? '').endsWith('@g.us');
  const candidates = isGroup
    ? [key.participant, key.participantAlt]
    : [key?.remoteJid, key?.remoteJidAlt, key?.participantAlt];
  for (const jid of candidates) {
    const phone = phoneOf(jid);
    if (phone) return phone;
  }
  return '';
}

export function messageText(message) {
  const m = message ?? {};
  const inner = m.ephemeralMessage?.message ?? m.viewOnceMessage?.message ?? m.viewOnceMessageV2?.message
    ?? m.documentWithCaptionMessage?.message;
  if (inner) return messageText(inner);
  return (
    m.conversation ??
    m.extendedTextMessage?.text ??
    m.imageMessage?.caption ??
    m.videoMessage?.caption ??
    m.documentMessage?.caption ??
    ''
  ).trim();
}

export function contextInfo(message) {
  const m = message ?? {};
  for (const part of Object.values(m)) {
    if (part && typeof part === 'object' && part.contextInfo) return part.contextInfo;
  }
  return undefined;
}

function unwrap(message) {
  const m = message ?? {};
  const inner = m.ephemeralMessage?.message ?? m.viewOnceMessage?.message ?? m.viewOnceMessageV2?.message
    ?? m.documentWithCaptionMessage?.message;
  return inner ? unwrap(inner) : m;
}

// 'image' | 'audio' (voice notes included) | 'video' | 'document' | 'sticker' | ''
export function mediaKind(message) {
  const m = unwrap(message);
  if (m.imageMessage) return 'image';
  if (m.audioMessage) return 'audio';
  if (m.videoMessage) return 'video';
  if (m.documentMessage) return 'document';
  if (m.stickerMessage) return 'sticker';
  return '';
}

export function hasMedia(message) {
  return Boolean(mediaKind(message));
}

// Photos go to the vision tool, voice notes to transcribe_audio and documents
// (PDF, Word, Excel, text) to the read tool; other media only through its caption.
const READABLE_MEDIA = new Set(['image', 'audio', 'document']);

function answer(text, message) {
  const kind = mediaKind(message);
  const media = READABLE_MEDIA.has(kind) ? kind : '';
  if (!text && !media) return kind ? { action: 'unsupported' } : { action: 'ignore', reason: 'empty' };
  return { action: 'answer', text, media };
}

// Was the linked account @mentioned, or is this a reply to one of its messages?
export function addressesMe(message, myJids) {
  const ctx = contextInfo(message);
  if (!ctx) return false;
  const mine = new Set(myJids.filter(Boolean).map((j) => j.split('@')[0].split(':')[0]));
  const bare = (jid) => String(jid ?? '').split('@')[0].split(':')[0];
  if ((ctx.mentionedJid ?? []).some((jid) => mine.has(bare(jid)))) return true;
  return Boolean(ctx.participant && mine.has(bare(ctx.participant)));
}

// The approval code of Lorium's own message ("A12: ...") that this message replies to, or ''.
export function quotedApprovalCode(message, myJids) {
  const ctx = contextInfo(message);
  if (!ctx?.quotedMessage || !ctx.participant) return '';
  const mine = new Set(myJids.filter(Boolean).map(bareJid));
  if (!mine.has(bareJid(ctx.participant))) return '';
  const m = /^\s*(A\d{1,4})\s*[:\-]/i.exec(messageText(ctx.quotedMessage));  // "A12: ..." or "A12 - Nama - batal"
  return m ? m[1].toUpperCase() : '';
}

export function removeMentions(text, myJids) {
  let out = text;
  for (const jid of myJids.filter(Boolean)) out = out.replaceAll(`@${jid.split('@')[0].split(':')[0]}`, '');
  return out.trim();
}

// WhatsApp caps how many tags one message may carry before it reads as spam.
export const MAX_MENTIONS = 10;

// A participant JID, reduced for membership comparison. Phone-number and LID addressing are
// kept apart: a number's phone JID must not match a LID participant, or the tag will not show.
function memberKey(jid) {
  const s = String(jid ?? '');
  return `${bareJid(s)}@${s.endsWith('@lid') ? 'lid' : 'pn'}`;
}

// The @token WhatsApp needs in the text for a mentioned JID: its user part (phone or LID).
export function mentionToken(jid) {
  return bareJid(String(jid ?? ''));
}

// The mentioned JIDs whose @token appears in this piece of text, so each chunk of a long
// message carries the tags it shows.
export function mentionsIn(text, mentions) {
  const body = String(text ?? '');
  return (mentions || []).filter((jid) => tokenPattern(mentionToken(jid)).test(body));
}

function tokenPattern(token) {
  return new RegExp(`@${token.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?!\\d)`);
}

// Build the mention metadata for a group send. `wanted` is a list of { number, jids } where jids
// are the candidate JIDs the caller resolved for that number (its phone JID, and its LID when the
// group uses LID addressing); `members` is the group's participant JIDs. Returns the text with a
// trailing "cc @<token> …" line (the JID's user part: the phone, or the LID for a LID member), the
// JIDs for Baileys' `mentions`, the numbers tagged, and the ones skipped with a reason. A number
// that is not in the group is skipped, never fatal, so the message still goes out.
export function buildMentionPayload(text, wanted, members, { label = 'cc', max = MAX_MENTIONS } = {}) {
  const memberSet = new Set((members || []).map(memberKey));
  const body = String(text ?? '');
  const mentions = [];
  const mentioned = [];
  const skipped = [];
  const tokens = [];
  const seen = new Set();
  for (const entry of wanted || []) {
    const number = digits(entry?.number);
    if (number.length < 6) { skipped.push({ number: String(entry?.number ?? ''), reason: 'not a valid number' }); continue; }
    if (seen.has(number)) continue;
    seen.add(number);
    if (mentioned.length >= max) { skipped.push({ number, reason: `over the ${max}-mention limit` }); continue; }
    const jid = (entry.jids || []).find((j) => memberSet.has(memberKey(j)));
    if (!jid) { skipped.push({ number, reason: 'not in this group' }); continue; }
    mentions.push(jid);
    mentioned.push(number);
    // WhatsApp renders a tag only when the text carries @<user part of the mentioned JID>.
    const token = mentionToken(jid);
    if (!tokenPattern(token).test(body)) tokens.push(token);
  }
  const out = tokens.length ? `${body.replace(/\s+$/, '')}\n\n${label} ${tokens.map((t) => `@${t}`).join(' ')}` : body;
  return { text: out, mentions, mentioned, skipped };
}

// Idempotency key for an agent-initiated send. The tag list is part of it, so the same text
// sent again with different people tagged is a new message, not a duplicate.
export function deliveryKey(agentId, chat, text, mentions = []) {
  const tags = [...new Set((mentions || []).map(digits).filter(Boolean))].sort();
  const base = `${agentId}\n${chat}\n${text}`;
  return crypto.createHash('sha256').update(tags.length ? `${base}\n${tags.join(',')}` : base).digest('hex');
}

// Decide what to do with one inbound message.
//   { action: 'ignore', reason }
//   { action: 'answer', text }
//   { action: 'pairing', phone }   -> send or reuse a pairing code
//   { action: 'unsupported' }      -> media without a caption
// groupTrusted: the owner ticked this group for this agent on the WhatsApp page, so any member may address it.
export function decide({ key, message, settings, myJids, selfChat, groupTrusted = false }) {
  const remote = String(key?.remoteJid ?? '');
  if (!remote || remote === 'status@broadcast' || remote.endsWith('@newsletter') || remote.endsWith('@broadcast')) {
    return { action: 'ignore', reason: 'broadcast' };
  }
  const isGroup = remote.endsWith('@g.us');
  const text = messageText(message);

  // "Message yourself" on the linked phone is the owner talking to the agent.
  if (selfChat) return answer(text, message);
  if (key?.fromMe) return { action: 'ignore', reason: 'from-me' };

  const phone = senderPhone(key);
  const allowed = phone && (settings.allowFrom.includes(phone) || (settings.ownerNumbers ?? []).includes(phone));

  if (isGroup) {
    if (settings.groupPolicy !== 'mention') return { action: 'ignore', reason: 'groups-off' };
    if (!addressesMe(message, myJids)) return { action: 'ignore', reason: 'not-addressed' };
    if (!allowed && !groupTrusted && settings.dmPolicy !== 'open') return { action: 'ignore', reason: 'group-sender-not-allowed' };
    return answer(removeMentions(text, myJids), message);
  }

  if (settings.dmPolicy === 'disabled') return { action: 'ignore', reason: 'dm-disabled' };
  if (!allowed && settings.dmPolicy !== 'open') {
    if (settings.dmPolicy === 'pairing' && phone) return { action: 'pairing', phone };
    return { action: 'ignore', reason: 'not-allowed' };
  }
  return answer(text, message);
}

// WhatsApp formatting differs from Markdown: *bold*, _italic_, ~strike~, and no
// headings or link syntax. Code blocks and inline code are left alone.
export function toWhatsApp(markdown) {
  return String(markdown ?? '')
    .split(/(```[\s\S]*?```|`[^`\n]+`)/)
    .map((part, i) => {
      if (i % 2) return part;
      return part
        .replace(/^#{1,6}\s+(.+)$/gm, '*$1*')
        .replace(/\*\*(.+?)\*\*/g, '*$1*')
        .replace(/__(.+?)__/g, '_$1_')
        .replace(/~~(.+?)~~/g, '~$1~')
        .replace(/!?\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '$1 ($2)')
        .replace(/^(\s*)[-*]\s+/gm, '$1• ');
    })
    .join('');
}

export function chunks(text, size = MAX_CHUNK) {
  const out = [];
  let rest = String(text ?? '').trim();
  while (rest.length > size) {
    let cut = rest.lastIndexOf('\n\n', size);
    if (cut < size / 2) cut = rest.lastIndexOf('\n', size);
    if (cut < size / 2) cut = rest.lastIndexOf(' ', size);
    if (cut < size / 2) cut = size;
    out.push(rest.slice(0, cut).trimEnd());
    rest = rest.slice(cut).trimStart();
  }
  if (rest) out.push(rest);
  return out;
}

// Pending pairing requests: phone -> { code, expires }. One live code per phone,
// so a sender who keeps messaging does not mint new codes.
export class PairingBook {
  constructor(now = () => Date.now()) {
    this.now = now;
    this.pending = new Map();
  }

  request(phone) {
    this.prune();
    const existing = this.pending.get(phone);
    if (existing) return { code: existing.code, fresh: false };
    if (this.pending.size >= MAX_PENDING) return { code: '', fresh: false };
    let code = '';
    for (let i = 0; i < 8; i += 1) code += PAIRING_ALPHABET[crypto.randomInt(PAIRING_ALPHABET.length)];
    this.pending.set(phone, { code, expires: this.now() + PAIRING_TTL_MS });
    return { code, fresh: true };
  }

  approve(code) {
    this.prune();
    const wanted = String(code ?? '').trim().toUpperCase();
    for (const [phone, entry] of this.pending) {
      if (entry.code === wanted) {
        this.pending.delete(phone);
        return phone;
      }
    }
    return '';
  }

  list() {
    this.prune();
    return [...this.pending].map(([phone, { code, expires }]) => ({ phone, code, expires }));
  }

  prune() {
    const now = this.now();
    for (const [phone, entry] of this.pending) if (entry.expires <= now) this.pending.delete(phone);
  }
}

// Sliding-window limits per sender, plus one for the whole account. A sender who
// goes over is told once, then ignored until the window frees up: it protects
// the number from bursts WhatsApp reads as spam, and the model bill from abuse.
export class RateLimiter {
  constructor({ perSender = 8, perAccount = 40, windowMs = 60_000 } = {}, now = () => Date.now()) {
    this.limits = { perSender, perAccount, windowMs };
    this.now = now;
    this.hits = new Map(); // key -> timestamps
    this.warned = new Set();
  }

  #count(key) {
    const cutoff = this.now() - this.limits.windowMs;
    const list = (this.hits.get(key) || []).filter((t) => t > cutoff);
    this.hits.set(key, list);
    return list;
  }

  // 'ok' | 'warn' (first refusal: tell the sender) | 'drop'
  check(sender) {
    const mine = this.#count(sender);
    const all = this.#count('*');
    if (mine.length >= this.limits.perSender || all.length >= this.limits.perAccount) {
      if (this.warned.has(sender)) return 'drop';
      this.warned.add(sender);
      return 'warn';
    }
    this.warned.delete(sender);
    const t = this.now();
    mine.push(t);
    all.push(t);
    return 'ok';
  }
}

// Group messages the agent was not asked about, kept so that when someone does
// @mention it, it sees what the conversation was about (OpenClaw does the same).
export class GroupHistory {
  constructor({ limit = 20, maxChars = 4000, ttlMs = 6 * 60 * 60 * 1000 } = {}, now = () => Date.now()) {
    Object.assign(this, { limit, maxChars, ttlMs, now });
    this.groups = new Map(); // group jid -> [{ who, text, at }]
  }

  add(group, who, text) {
    const clean = String(text ?? '').trim();
    if (!clean) return;
    const list = (this.groups.get(group) || []).filter((e) => e.at > this.now() - this.ttlMs);
    list.push({ who: String(who || 'someone').slice(0, 40), text: clean.slice(0, 500), at: this.now() });
    this.groups.set(group, list.slice(-this.limit));
  }

  // The buffered lines as a context block (newest kept within maxChars), then cleared.
  take(group) {
    const list = (this.groups.get(group) || []).filter((e) => e.at > this.now() - this.ttlMs);
    this.groups.delete(group);
    const lines = [];
    let size = 0;
    for (const e of list.reverse()) {
      const line = `- ${e.who}: ${e.text}`;
      if (size + line.length > this.maxChars) break;
      lines.unshift(line);
      size += line.length;
    }
    return lines.length ? `[Recent messages in this group, oldest first:\n${lines.join('\n')}]` : '';
  }
}

// Local files the agent linked in a reply (generated images, documents it sent):
// Markdown links whose target is a path under one of `roots`. Returns the text
// without those links and the files to attach. Web links are left in the text.
const IMAGE_EXT = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif']);
// Workspace files never sent as attachments, whoever asks: secrets, settings, agents' memory and chat notes,
// scheduled tasks. A reply's link is text the model wrote, and a chat can talk the model into any link.
const PRIVATE_DIR = new Set(['memory', 'scheduler', 'sessions', 'auth', 'logins', 'browser-profile']);
const PRIVATE_NAME = /^(MEMORY|USER|AGENT|AGENTS|RULE|RULES|SOUL|IDENTITY)\.md$|^(mcp|config|tasks|credentials|token|tokens)\.json$|\.(env|pem|key|p12|sqlite3?|db)$/i;
export function privateFile(real, roots) {
  const root = roots.find((r) => real.startsWith(r));
  if (!root) return true;
  const parts = real.slice(root.length).split('/').filter(Boolean);
  return parts.some((p) => p.startsWith('.') || PRIVATE_DIR.has(p.toLowerCase())) || PRIVATE_NAME.test(parts.at(-1) || '');
}

export function extractLocalFiles(text, roots) {
  const files = [];
  const seen = new Set();
  const out = String(text ?? '').replace(/(!?)\[([^\]\n]*)\]\(<?(\/[^)\s>]+)>?\)/g, (match, bang, label, target) => {
    let file = target;
    try { file = decodeURI(target); } catch { /* keep as written */ }
    if (file.split('/').includes('..') || !roots.some((root) => file.startsWith(root))) return match;
    if (!seen.has(file)) {
      seen.add(file);
      const ext = file.slice(file.lastIndexOf('.')).toLowerCase();
      files.push({ path: file, name: file.split('/').pop(), caption: label.trim(), image: IMAGE_EXT.has(ext) });
    }
    return '';
  });
  return { text: out.replace(/\n{3,}/g, '\n\n').trim(), files };
}

// "yes" / "no" (English or Indonesian) answers a single waiting request; "YES CODE" picks one.
// Only clear words count: "ok" or "lanjut" in a conversation must not approve anything.
const YES = /^(yes|y|approve|allow|ya|iya|setuju)$/i;
const NO = /^(no|n|nope|deny|refuse|reject|tidak|nggak|gak|enggak|jangan|tolak)$/i;
export function approvalReply(text) {
  const t = String(text ?? '').trim().replace(/[.!👍✅❌]+$/u, '').trim();
  const every = /^(\S+)\s+(all|semua)$/i.exec(t);
  if (every && (YES.test(every[1]) || NO.test(every[1]))) return { decision: YES.test(every[1]) ? 'approve' : 'deny', code: '', all: true };
  const m = /^(\S+)(?:\s+([A-Za-z0-9]{4,6}))?$/.exec(t);
  if (!m || !(YES.test(m[1]) || NO.test(m[1]))) return null;
  return { decision: YES.test(m[1]) ? 'approve' : 'deny', code: m[2] ? m[2].toUpperCase() : '' };
}

// The owner's answer to Lorium's Approval Queue: "OK semua", "OK A12 A13", "TOLAK A14 alasan",
// "TANYA A14 pertanyaan". Starts with OK/TOLAK/TANYA and names a code (or OK semua); LRMagent
// parses the rest and asks back when it is unclear. "tolak semua" stays the vault's "no all".
// "OK K3" / "TOLAK K3 alasan" decides a KARYAWAN BARU registration.
export function approvalQueueReply(text) {
  const t = String(text ?? '').trim();
  if (/^tutup\s+(semua\b|\d)/i.test(t)) return true; // closing points on the ">48 jam" list
  if (/^(ok|oke|tolak)\s+K\d{1,4}\b/i.test(t)) return true;
  return /^(ok|oke|tolak|tanya)\b/i.test(t) && (/\bA\d{1,4}\b/i.test(t) || /^(ok|oke)\s+semua\b/i.test(t));
}

// Plain text only (no media): messages that may be joined with the next few when
// someone sends their request in pieces.
export function batchable(message) {
  const m = unwrap(message);
  return Boolean((m.conversation || m.extendedTextMessage?.text) && !mediaKind(message));
}
