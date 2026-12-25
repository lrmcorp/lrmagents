// One WhatsApp Web (Baileys) session per agent. Session keys and settings live
// under DATA_DIR/<agentId>/, so links survive restarts and redeploys.

import fs from 'node:fs/promises';
import { constants as fsConstants } from 'node:fs';
import path from 'node:path';
import pino from 'pino';
import QRCode from 'qrcode';
import makeWASocket, {
  Browsers,
  DisconnectReason,
  downloadContentFromMessage,
  fetchLatestBaileysVersion,
  makeCacheableSignalKeyStore,
  useMultiFileAuthState,
} from 'baileys';
import { approvalQueue, ask, decideApproval, hrRegister, speak } from './cowagent.js';
import { notePrompt, relayPrompt } from './designated.js';
import { GroupJournal } from './journal.js';
import { MonitorLog } from './monitor.js';
import { GroupHistory, PairingBook, RateLimiter, approvalQueueReply, approvalReply, bareJid, batchable, buildMentionPayload, chunks, decide, deliveryKey, digits, extractLocalFiles, isOwnChat, isSelfChat, mediaKind, mentionsIn, messageText, normalizeSettings, phoneOf, privateFile, quotedApprovalCode, senderPhone, toWhatsApp } from './policy.js';

const DATA_DIR = process.env.DATA_DIR || '/data';
export const journal = new GroupJournal(path.join(DATA_DIR, 'journal'));
// Shared with the agent container (read-only there) so its vision and
// transcribe_audio tools can open what people send.
const MEDIA_DIR = process.env.MEDIA_DIR || '/media/whatsapp';
const MEDIA_MAX_BYTES = 20 * 1024 * 1024;
// A media message's url and directPath are written by the sender: fetch only a WhatsApp path from
// WhatsApp's media host (never the url field, which could point inside the Docker network), and stop
// reading once the size cap is passed (fileLength is also the sender's claim).
const MEDIA_HOST = 'mmg.whatsapp.net';
const DIRECT_PATH = /^\/(?!\/)[\w\-./?=&%~]+$/;
export async function downloadMedia(part, kind, download = downloadContentFromMessage) {
  const directPath = String(part?.directPath || '');
  if (!part?.mediaKey || !DIRECT_PATH.test(directPath)) throw new Error('media has no WhatsApp path');
  const stream = await download({ mediaKey: part.mediaKey, directPath }, kind, { host: MEDIA_HOST });
  const parts = [];
  let size = 0;
  for await (const chunk of stream) {
    size += chunk.length;
    if (size > MEDIA_MAX_BYTES) {
      stream.destroy?.();
      throw new Error('media too large');
    }
    parts.push(chunk);
  }
  return Buffer.concat(parts);
}
const MEDIA_KEEP_MS = 7 * 24 * 60 * 60 * 1000;
const EXT = { 'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp', 'audio/ogg': 'ogg', 'audio/mpeg': 'mp3', 'audio/mp4': 'm4a', 'audio/aac': 'aac', 'audio/wav': 'wav',
  'application/pdf': 'pdf', 'text/plain': 'txt', 'text/csv': 'csv', 'application/msword': 'doc', 'application/vnd.ms-excel': 'xls',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'xlsx',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation': 'pptx' };
const UNSUPPORTED_REPLY = 'I can read text, photos, voice notes and documents, but not this kind of message. Please type your question.';
const ERROR_REPLY = 'Sorry, something went wrong on my side. Please try again in a moment.';
const log = pino({ level: process.env.LOG_LEVEL || 'info' });
const quiet = pino({ level: 'silent' });
const SAFE_ID = /^[A-Za-z0-9_-]{1,64}$/;
// A QR login that nobody scans is stopped after this long (OpenClaw uses 3 min).
const QR_LOGIN_TTL_MS = 3 * 60 * 1000;
// After this many quick reconnects the link is reported as down ('error') and
// retried every few minutes instead, until it comes back or is unlinked.
const MAX_RECONNECTS = 12;
const SLOW_RETRY_MS = 5 * 60 * 1000;
const KNOWN_CHATS_MAX = 5000;
// The agent's workspace, mounted read-only at the same path, so files it links
// in a reply (generated images, documents) can be attached.
const FILE_ROOTS = [(process.env.WORKSPACE_DIR || '/home/agent/cow').replace(/\/?$/, '/')];
const FILE_MAX_BYTES = 16 * 1024 * 1024;
const MIME = { '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif',
  '.pdf': 'application/pdf', '.csv': 'text/csv', '.txt': 'text/plain', '.md': 'text/markdown', '.json': 'application/json',
  '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  '.zip': 'application/zip', '.mp3': 'audio/mpeg', '.mp4': 'video/mp4', '.html': 'text/html' };
const DELIVERY_DEDUPE_MS = 60 * 60 * 1000;
// Short enough that membership changes show up soon, long enough to absorb retries and the form.
const GROUP_META_TTL_MS = 60 * 1000;

// WhatsApp refuses an outdated web client ("Connection Failure", 405); Baileys' own list lags behind.
// Sources in order: WA_VERSION (e.g. 2.3000.1056554060, pinned by hand), WhatsApp Web's sw.js,
// WPPConnect's tracked version, then Baileys' list.
let waVersion;
async function webVersion() {
  const pinned = String(process.env.WA_VERSION || '').match(/^(\d+)\.(\d+)\.(\d+)$/);
  if (pinned) return pinned.slice(1).map(Number);
  const res = await fetch('https://web.whatsapp.com/sw.js', { headers: { 'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36' }, signal: AbortSignal.timeout(15_000) });
  const rev = (await res.text()).match(/client_revision\\?"\s*:\s*(\d+)/);
  if (!rev) throw new Error('no client_revision in sw.js');
  return [2, 3000, Number(rev[1])];
}
// WPPConnect tracks the version WhatsApp Web currently serves ("2.3000.1056554060-alpha").
async function trackedVersion() {
  const res = await fetch('https://raw.githubusercontent.com/wppconnect-team/wa-version/main/versions.json', { signal: AbortSignal.timeout(15_000) });
  const m = String((await res.json())?.currentVersion || '').match(/^(\d+)\.(\d+)\.(\d+)/);
  if (!m) throw new Error('no currentVersion');
  return m.slice(1).map(Number);
}
async function version() {
  if (!waVersion) {
    for (const source of [webVersion, trackedVersion, async () => (await fetchLatestBaileysVersion()).version]) {
      try { waVersion = await source(); break; } catch { /* next source */ }
    }
    log.info({ version: waVersion?.join('.') || 'bundled' }, 'whatsapp web version');
  }
  return waVersion; // undefined: Baileys falls back to its bundled version
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Called with the agent id when the owner writes to a linked number (the private vault
// counts that as the owner being around).
let ownerHook = null;
export function onOwnerMessage(fn) { ownerHook = fn; }
// Designated contacts (src/designated.js), set by the server.
let directory = null;
let relayHook = null;
export function useDesignated(d) { directory = d; }
export const LORIUM = process.env.LORIUM_AGENT || 'default';
const managementNumbers = () => String(process.env.LRMAGENT_MANAGEMENT_NUMBERS || '').split(',')
  .map((n) => digits(n).replace(/^0/, '62')).filter(Boolean);
let queueCall = approvalQueue;
export function useApprovalQueue(fn) { queueCall = fn; }
let hrCall = hrRegister;
let hrOffUntil = 0;
export function useHrRegister(fn) { hrCall = fn; hrOffUntil = 0; }
let approvalsHeld = false;

class Account {
  constructor(agentId) {
    this.agentId = agentId;
    this.batches = new Map();
    this.lidPhone = new Map(); // LID chat -> phone number, to recognise the owner's numbers
    this.groupInFlight = new Map(); // group -> { owner, at } of the request the agent is answering now
    this.dir = path.join(DATA_DIR, agentId);
    this.authDir = path.join(this.dir, 'auth');
    this.status = 'unlinked'; // unlinked | starting | qr | connected | reconnecting | logged_out
    this.qr = '';
    this.me = null;
    this.error = '';
    this.sock = null;
    this.starting = null; // in-flight open(), shared by every caller
    this.linking = null; // in-flight console link
    this.settings = normalizeSettings();
    this.pairing = new PairingBook();
    this.limiter = new RateLimiter();
    this.history = new GroupHistory();
    this.sentIds = new Set(); // ids we sent, so self-chat replies don't loop
    this.retry = 0;
    this.stopped = false;
    this.queues = new Map(); // chat jid -> promise chain, one answer at a time per chat
    this.seen = new Set(); // inbound ids already handled; WhatsApp can redeliver
    this.qrTimer = null;
    this.retryTimer = null;
    this.knownChats = new Set(); // chats that wrote to this agent: the only ones it may message first
    this.monitor = new MonitorLog(this.dir);
  }

  get monitoring() { return this.settings.mode === 'monitor'; }

  // Monitor-only: record a chat message (customer or staff on the branch phone), send nothing.
  async observe(msg) {
    const chat = msg.key?.remoteJid || '';
    if (!chat || /@(g\.us|broadcast|newsletter)$/.test(chat) || chat === 'status@broadcast' || !msg.message) return;
    const kind = mediaKind(msg.message);
    let text = messageText(msg.message);
    if (kind) text = `[${{ image: 'photo', audio: 'voice note', document: 'document', video: 'video', sticker: 'sticker' }[kind] || kind}]${text ? ` ${text}` : ''}`;
    if (!text) return;
    const fromMe = Boolean(msg.key.fromMe);
    if (chat.endsWith('@lid') && !fromMe) {
      const p = senderPhone(msg.key);
      if (p) this.lidPhone.set(chat, p);
    }
    const phone = phoneOf(chat) || (fromMe ? '' : senderPhone(msg.key)) || this.lidPhone.get(chat) || '';
    const ts = Number(msg.messageTimestamp || 0) * 1000 || Date.now();
    await this.monitor.record({ ts, chat, phone, name: fromMe ? '' : String(msg.pushName || '').slice(0, 80), fromMe, text: text.slice(0, 2000) });
  }

  async loadKnownChats() {
    try {
      this.knownChats = new Set(JSON.parse(await fs.readFile(path.join(this.dir, 'known-chats.json'), 'utf8')));
    } catch {
      this.knownChats = new Set();
    }
  }

  async rememberChat(chat) {
    if (this.knownChats.has(chat)) return;
    this.knownChats.add(chat);
    while (this.knownChats.size > KNOWN_CHATS_MAX) this.knownChats.delete(this.knownChats.values().next().value);
    await fs.mkdir(this.dir, { recursive: true });
    await fs.writeFile(path.join(this.dir, 'known-chats.json'), JSON.stringify([...this.knownChats]));
  }

  async loadSettings() {
    try {
      this.settings = normalizeSettings(JSON.parse(await fs.readFile(path.join(this.dir, 'settings.json'), 'utf8')));
    } catch {
      this.settings = normalizeSettings();
    }
  }

  async saveSettings(next) {
    this.settings = normalizeSettings({ ...this.settings, ...next });
    await fs.mkdir(this.dir, { recursive: true });
    await fs.writeFile(path.join(this.dir, 'settings.json'), JSON.stringify(this.settings, null, 2));
    return this.settings;
  }

  async hasSession() {
    try {
      await fs.access(path.join(this.authDir, 'creds.json'));
      return true;
    } catch {
      return false;
    }
  }

  view() {
    return {
      agentId: this.agentId,
      status: this.status,
      phone: this.me ? phoneOf(this.me.id) : '',
      name: this.me?.name || '',
      error: this.error,
      settings: this.settings,
      pending: this.pairing.list(),
    };
  }

  // One socket at a time: a start already under way is joined, not repeated.
  start() {
    if (!this.starting) this.starting = this.open().finally(() => { this.starting = null; });
    return this.starting;
  }

  // The socket that is live now; a reply after a long agent call must not use a replaced one.
  live(sock) {
    return this.sock || sock;
  }

  async open() {
    this.stopped = false;
    this.status = this.retry ? 'reconnecting' : 'starting';
    this.error = '';
    await fs.mkdir(this.authDir, { recursive: true });
    const { state, saveCreds } = await useMultiFileAuthState(this.authDir);
    const sock = makeWASocket({
      version: await version(),
      auth: { creds: state.creds, keys: makeCacheableSignalKeyStore(state.keys, quiet) },
      logger: quiet,
      browser: Browsers.ubuntu('LRMagent'),
      markOnlineOnConnect: false, // keeps the phone's own notifications working
      syncFullHistory: false,
      shouldSyncHistoryMessage: () => false,
      generateHighQualityLinkPreview: false,
    });
    const previous = this.sock;
    this.sock = sock;
    if (previous && previous !== sock) {
      try { previous.end(undefined); } catch { /* already closed */ }
    }
    sock.ev.on('creds.update', (creds) => {
      // A disk error here must not crash the gateway (an unhandled rejection ends the process).
      if (sock === this.sock) Promise.resolve(saveCreds(creds)).catch((e) => log.error({ agent: this.agentId, err: e.message }, 'could not save WhatsApp keys'));
    });
    sock.ev.on('connection.update', (update) => {
      this.onConnection(sock, update).catch((e) => log.error({ agent: this.agentId, err: e.message }, 'connection update failed'));
    });
    // A monitor-only number never sends: messages, read receipts and "typing" are refused
    // right at the connection, whatever asks for them.
    for (const name of ['sendMessage', 'readMessages', 'sendPresenceUpdate', 'sendReceipt', 'sendReceipts']) {
      const raw = typeof sock[name] === 'function' ? sock[name].bind(sock) : null;
      if (!raw) continue;
      sock[name] = (...args) => {
        if (!this.monitoring) return raw(...args);
        if (name === 'sendMessage') return Promise.reject(Object.assign(new Error('this number is monitor-only: it never sends'), { status: 403 }));
        return Promise.resolve();
      };
    }
    sock.ev.on('messages.upsert', ({ messages, type }) => {
      if (sock !== this.sock) return;
      if (this.monitoring) {
        // the customers' messages and the staff's replies from the branch phone
        if (type === 'notify' || type === 'append') for (const msg of messages) this.observe(msg).catch((e) => log.warn({ err: e.message }, 'monitor record failed'));
        return;
      }
      if (type !== 'notify') return;
      for (const msg of messages) this.enqueue(sock, msg);
    });
    for (const event of ['contacts.upsert', 'contacts.update']) {
      sock.ev.on(event, (list) => { if (sock === this.sock && this.monitoring) this.monitor.contacts(list).catch(() => {}); });
    }
  }

  async onConnection(sock, { connection, lastDisconnect, qr }) {
    if (sock !== this.sock) return;
    if (qr) {
      this.qr = await QRCode.toDataURL(qr, { margin: 1, width: 280 });
      this.status = 'qr';
      if (!this.qrTimer) {
        this.qrTimer = setTimeout(() => {
          this.qrTimer = null;
          if (this.status !== 'qr') return;
          this.stop();
          this.status = 'unlinked';
          this.qr = '';
          this.error = 'The QR code expired before it was scanned. Click Link to try again.';
        }, QR_LOGIN_TTL_MS);
      }
    }
    if (connection === 'open') {
      clearTimeout(this.qrTimer);
      this.qrTimer = null;
      this.status = 'connected';
      this.qr = '';
      this.retry = 0;
      this.me = sock.user;
      log.info({ agent: this.agentId }, 'whatsapp connected');
    }
    if (connection === 'close') {
      const code = lastDisconnect?.error?.output?.statusCode;
      this.qr = '';
      if (this.stopped) return;
      if (code === DisconnectReason.loggedOut) {
        log.warn({ agent: this.agentId }, 'whatsapp logged out from the phone');
        await this.wipe();
        this.status = 'logged_out';
        return;
      }
      // A QR that rotated out unscanned closes the socket too; the timer above owns that case.
      if (this.status === 'unlinked') return;
      if (code === 405) waVersion = undefined; // refused client version: look it up again before the retry
      this.scheduleRetry(`${lastDisconnect?.error?.message || 'connection closed'}${code ? ` (${code})` : ''}`);
    }
  }

  // Back off 2s growing x1.8 to 30s with jitter (OpenClaw's curve). After
  // MAX_RECONNECTS the link is reported as down ('error', which the health check
  // alerts on) but still retried every 5 minutes, so it heals on its own.
  scheduleRetry(reason) {
    if (this.stopped) return;
    this.retry += 1;
    let wait;
    if (this.retry > MAX_RECONNECTS) {
      this.status = 'error';
      this.error = `WhatsApp is not connecting (${reason}). Retrying every 5 minutes; you can also unlink and link again.`;
      wait = SLOW_RETRY_MS;
    } else {
      this.status = 'reconnecting';
      this.error = reason;
      const base = Math.min(30_000, 2000 * 1.8 ** (this.retry - 1));
      wait = Math.round(base * (0.75 + Math.random() * 0.5));
    }
    log.info({ agent: this.agentId, reason, wait }, 'whatsapp reconnect scheduled');
    clearTimeout(this.retryTimer);
    const sock = this.sock;
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      if (!this.stopped && sock === this.sock) this.start().catch((e) => this.fail(e));
    }, wait);
  }

  fail(error) {
    log.error({ agent: this.agentId, err: error.message }, 'whatsapp start failed');
    this.scheduleRetry(error.message);
  }

  flushBatch(sock, chat) {
    const pending = this.batches.get(chat);
    if (!pending) return;
    clearTimeout(pending.timer);
    this.batches.delete(chat);
    const last = pending.msgs[pending.msgs.length - 1];
    if (pending.msgs.length === 1) return this.enqueue(sock, { ...last, batched: true });
    for (const m of pending.msgs.slice(0, -1)) this.seen.add(m.key.id);
    // The newest message carries the joined text; the reply quotes it.
    const text = pending.msgs.map((m) => messageText(m.message)).join('\n');
    this.enqueue(sock, { ...last, message: { conversation: text }, batched: true });
  }

  // The owner: the linked number's own chat, or one of the owner's own numbers.
  isOwner(chat, sock = this.sock) {
    if (!chat || chat.endsWith('@g.us')) return false;
    if (sock?.user && isOwnChat(chat, [sock.user.id, sock.user.lid])) return true;
    const phone = phoneOf(chat) || this.lidPhone.get(chat);
    return Boolean(phone) && this.settings.ownerNumbers.includes(phone);
  }

  // A group sender's standing for the journal: 'owner' (one of the owner's numbers), 'management'
  // (LRMAGENT_MANAGEMENT_NUMBERS) or ''. Their decisions in a branch group are final.
  groupRole(key, sock = this.sock) {
    const phone = senderPhone(key) || this.lidPhone.get(key?.participant) || '';
    if (!phone) return '';
    if (this.isOwner(`${phone}@s.whatsapp.net`, sock)) return 'owner';
    return managementNumbers().includes(phone) ? 'management' : '';
  }

  // Only Lorium's number, only the owner's own private chat, never a group or another number.
  approvalQueueText(sock, msg, fromOwner) {
    if (this.agentId !== LORIUM || !fromOwner || !msg.message || msg.batched || msg.approvalChecked) return false;
    if ((msg.key?.remoteJid || '').endsWith('@g.us') || this.sentIds.has(msg.key?.id) || this.seen.has(msg.key?.id)) return false;
    return approvalQueueReply(messageText(msg.message));
  }

  // KARYAWAN BARU: private texts to Lorium's number, with the sender's phone (owner: may be ''). LRMagent
  // decides who may use it; anything it does not answer is handled exactly as before.
  hrSender(sock, msg, fromOwner) {
    if (this.agentId !== LORIUM || !msg.message || msg.batched || msg.hrChecked || Date.now() < hrOffUntil) return null;
    const chat = msg.key?.remoteJid || '';
    if (!/@(s\.whatsapp\.net|lid)$/.test(chat) || this.sentIds.has(msg.key?.id) || this.seen.has(msg.key?.id)) return null;
    if (!fromOwner && msg.key?.fromMe) return null;
    const text = messageText(msg.message);
    if (!text.trim() || mediaKind(msg.message)) return null;
    const phone = senderPhone(msg.key) || this.lidPhone.get(chat) || '';
    return fromOwner || phone ? { phone, text } : null;
  }

  enqueue(sock, msg) {
    const chat = msg.key?.remoteJid || '';
    if (chat.endsWith('@lid') && !msg.key?.fromMe) {
      const phone = senderPhone(msg.key);
      if (phone) this.lidPhone.set(chat, phone);
    }
    if (ownerHook && msg.message && !msg.batched && !msg.approvalChecked && !this.sentIds.has(msg.key?.id)
        && (isSelfChat(msg.key, [sock.user?.id, sock.user?.lid]) || (!msg.key?.fromMe && this.isOwner(chat, sock)))) {
      Promise.resolve().then(() => ownerHook(this.agentId)).catch((e) => log.warn({ err: e.message }, 'owner hook failed'));
    }
    const fromOwner = isSelfChat(msg.key, [sock.user?.id, sock.user?.lid]) || (!msg.key?.fromMe && this.isOwner(chat, sock));
    if (this.approvalQueueText(sock, msg, fromOwner)) {
      // Lorium's Approval Queue: the owner's OK / TOLAK / TANYA, decided by LRMagent's rules, never by the model.
      queueCall('owner_reply', { text: messageText(msg.message) })
        .then((r) => {
          if (r?.status !== 'success' || !r.message) return this.enqueue(sock, Object.assign(msg, { approvalChecked: true }));
          this.seen.add(msg.key.id);
          return this.send(sock, chat, r.message);
        })
        .catch((e) => { log.error({ err: e.message }, 'approval queue reply failed'); this.enqueue(sock, Object.assign(msg, { approvalChecked: true })); });
      return;
    }
    const hr = this.hrSender(sock, msg, fromOwner);
    if (hr) {
      hrCall(hr.phone, hr.text, fromOwner)
        .then((r) => {
          if (r?.status === 'off') hrOffUntil = Date.now() + 10 * 60_000;
          if (r?.status !== 'success' || !r.message) return this.enqueue(sock, Object.assign(msg, { hrChecked: true }));
          this.seen.add(msg.key.id);
          // Its text may echo what a stranger typed: never turn it into file attachments.
          return this.send(sock, chat, r.message, undefined, undefined, { files: false });
        })
        .catch((e) => { log.error({ err: e.message }, 'karyawan baru failed'); this.enqueue(sock, Object.assign(msg, { hrChecked: true })); });
      return;
    }
    // Several quick texts in a row become one request, so the agent answers the whole thought.
    if (this.settings.batchMs && !msg.batched && !msg.approvalChecked && msg.message && !this.sentIds.has(msg.key?.id) && batchable(msg.message)
        && !approvalReply(messageText(msg.message)) && !chat.endsWith('@g.us')) {
      const pending = this.batches.get(chat) || { msgs: [] };
      clearTimeout(pending.timer);
      pending.msgs.push(msg);
      pending.timer = setTimeout(() => this.flushBatch(sock, chat), this.settings.batchMs);
      this.batches.set(chat, pending);
      return;
    }
    // Media or anything else first sends the waiting texts, in order.
    if (!msg.batched && this.batches.has(chat)) this.flushBatch(sock, chat);
    // An approval answer must not wait behind the very task that is waiting for it.
    const reply = msg.message && fromOwner && !this.sentIds.has(msg.key.id)
      ? approvalReply(messageText(msg.message)) : null;
    if (reply && !this.seen.has(msg.key.id) && !msg.approvalChecked) {
      // Only a code that is actually waiting is taken as an answer; anything else
      // ("no clue") goes to the agent as a normal message.
      decideApproval(reply.code, reply.decision, reply.all)
        .then((r) => {
          if (r?.status === 'choose') { this.seen.add(msg.key.id); return this.send(sock, chat, r.message); }
          if (r?.status !== 'success') return this.enqueue(sock, Object.assign(msg, { approvalChecked: true }));
          this.seen.add(msg.key.id);
          return this.send(sock, chat, r.message || (reply.decision === 'approve' ? `✅ Approved ${reply.code}. It will go ahead now.` : `🚫 Refused ${reply.code}. It will not do that.`));
        })
        .catch((e) => { log.error({ err: e.message }, 'approval reply failed'); this.enqueue(sock, Object.assign(msg, { approvalChecked: true })); });
      return;
    }
    const previous = this.queues.get(chat) || Promise.resolve();
    const next = previous.then(() => this.handle(sock, msg)).catch((e) => log.error({ err: e.message }, 'handle failed'));
    this.queues.set(chat, next);
    next.finally(() => {
      if (this.queues.get(chat) === next) this.queues.delete(chat);
    });
  }

  async handle(sock, msg) {
    if (!msg.message || this.sentIds.has(msg.key.id) || this.seen.has(msg.key.id)) return;
    this.seen.add(msg.key.id);
    if (this.seen.size > 5000) this.seen.delete(this.seen.values().next().value);
    const myJids = [sock.user?.id, sock.user?.lid].filter(Boolean);
    const selfChat = isSelfChat(msg.key, myJids);
    const chat = msg.key.remoteJid;
    // A designated contact writing back: the agent stays silent and Lorium hears it.
    const fromPhone = chat.endsWith('@g.us') ? '' : (senderPhone(msg.key) || this.lidPhone.get(chat) || '');
    if (!msg.key.fromMe && !selfChat && fromPhone && directory?.listenOnly(fromPhone) && !this.isOwner(chat, sock)) {
      if (this.limiter.check(chat) !== 'ok') return;
      await relayHook?.(this, sock, msg, fromPhone);
      return;
    }
    // A designated contact set to "Agent may reply" talks with the agent like an approved contact.
    const settings = fromPhone && directory?.mayReply(fromPhone, this.agentId) && !this.settings.allowFrom.includes(fromPhone)
      ? { ...this.settings, allowFrom: [...this.settings.allowFrom, fromPhone] } : this.settings;
    const groupTrusted = chat.endsWith('@g.us') && Boolean(directory?.groupAllows(chat, this.agentId));
    // Lorium's groups: every member message is noted for the Drive notes (Lorium's behaviour is unchanged).
    if (groupTrusted && this.agentId === LORIUM && !msg.key.fromMe) {
      const kind = mediaKind(msg.message);
      const said = messageText(msg.message) || (kind ? `[${kind === 'image' ? 'foto' : kind === 'audio' ? 'voice note' : 'file'}]` : '');
      if (!journal.names.has(chat)) sock.groupMetadata(chat).then((m) => journal.name(chat, m?.subject)).catch(() => {});
      const role = this.groupRole(msg.key, sock);
      journal.add(chat, { id: msg.key.id, kind: 'member', who: msg.pushName || 'Anggota', text: said, ...(role && { role }) }).catch(() => {});
    }
    const verdict = decide({ key: msg.key, message: msg.message, settings, myJids, selfChat, groupTrusted });

    if (verdict.action === 'ignore') {
      // Remember group talk the agent wasn't asked about, for context when it is.
      // Only approved members: text from others never reaches the agent.
      if (verdict.reason === 'not-addressed' && (this.settings.dmPolicy === 'open' || this.settings.allowFrom.includes(senderPhone(msg.key)))) {
        this.history.add(chat, msg.pushName, messageText(msg.message));
      }
      return;
    }
    if (verdict.action === 'pairing') {
      const { code, fresh } = this.pairing.request(verdict.phone);
      if (fresh && code) {
        await this.send(sock, chat, `Hi! This assistant is private. Ask its owner to approve pairing code *${code}* in the LRMagent console (WhatsApp page). The code expires in 1 hour.`);
      }
      return;
    }
    // The owner's own chats are never throttled.
    if (!selfChat && !this.isOwner(chat, sock)) {
      const rate = this.limiter.check(chat);
      if (rate === 'drop') return;
      if (rate === 'warn') {
        await this.send(sock, chat, 'You are sending messages faster than I can answer. Please wait a minute and try again.', msg);
        return;
      }
    }
    await this.rememberChat(chat).catch(() => {});
    await sock.readMessages([msg.key]).catch(() => {});
    if (verdict.action === 'unsupported') {
      await this.send(sock, chat, UNSUPPORTED_REPLY, msg);
      return;
    }

    // 👀 while working on it, like OpenClaw; cleared when the answer is sent.
    await sock.sendMessage(chat, { react: { text: '👀', key: msg.key } }).catch(() => {});
    const unreact = () => this.live(sock).sendMessage(chat, { react: { text: '', key: msg.key } }).catch(() => {});
    await sock.sendPresenceUpdate('composing', chat).catch(() => {});
    const typing = setInterval(() => this.live(sock).sendPresenceUpdate('composing', chat).catch(() => {}), 10_000);
    try {
      let prompt = verdict.text;
      if (verdict.media) {
        const file = await this.saveMedia(sock, msg);
        const name = documentName(msg.message);
        const note = verdict.media === 'image'
          ? `[The user sent a photo, saved at ${file}. Look at it with the vision tool before answering.]`
          : verdict.media === 'document'
            ? `[The user sent a document${name ? ` "${name}"` : ''}, saved at ${file}. Read it before answering: the read tool opens PDFs and text files; for Word, Excel or PowerPoint use a short Python script.]`
            : `[The user sent a voice note, saved at ${file}. Transcribe it with transcribe_audio, then reply to what they said.]`;
        prompt = verdict.text ? `${note}\n${verdict.text}` : note;
      }
      if (chat.endsWith('@g.us')) {
        const earlier = this.history.take(chat);
        // The display name is the sender's own choice: no brackets or line breaks, and the role comes from the number.
        const role = this.groupRole(msg.key, sock);
        const name = String(msg.pushName || '').replace(/[\[\]\r\n]+/g, ' ').trim().slice(0, 60);
        const who = name || role ? `[${name || 'Someone'}${role ? ` (${role})` : ''} asks:]\n` : '';
        // The request being answered: the owner's own may ask other agents (isOwnerChat with group).
        this.groupInFlight.set(chat, { owner: role === 'owner', at: Date.now() });
        // An admin answering Lorium's Approval Queue message by replying to it: the quoted code is the case.
        const code = this.agentId === LORIUM ? quotedApprovalCode(msg.message, myJids) : '';
        const about = code ? `[Reply to Lorium's message about ${code}]\n` : '';
        prompt = [earlier, `${who}${about}${prompt}`].filter(Boolean).join('\n\n');
      }
      let reply;
      try {
        reply = await ask({ agentId: this.agentId, conversationId: `whatsapp:${this.agentId}:${chat}`, text: prompt });
      } finally {
        this.groupInFlight.delete(chat);
      }
      clearInterval(typing);
      if (this.agentId === LORIUM && approvalsHeld) {
        approvalsHeld = false;
        queueCall('resume').catch(() => {});
      }
      await this.send(sock, chat, reply, msg);
      if (groupTrusted && this.agentId === LORIUM) journal.add(chat, { kind: 'reply', who: 'Lorium', text: reply }).catch(() => {});
      unreact();
      if (verdict.media === 'audio' && this.settings.voiceReplies) await this.sendVoice(sock, chat, reply);
    } catch (error) {
      clearInterval(typing);
      unreact();
      log.error({ agent: this.agentId, err: error.message }, 'agent call failed');
      const reason = error.reason || (error.name === 'TimeoutError' ? 'The agent took too long to answer and the request was stopped.' : '');
      const own = this.isOwner(chat, sock);
      // Lorium's model is down (credit, key, timeout): the Approval Queue holds and tells the owner once.
      if (this.agentId === LORIUM && reason && !approvalsHeld) {
        approvalsHeld = true;
        queueCall('hold', { reason }).catch(() => {});
      }
      // The owner sees why; contacts get the polite line and the owner is told (at most every 30 minutes).
      await this.send(sock, chat, own && reason ? `⚠️ ${reason}` : ERROR_REPLY, msg);
      if (!own && reason && sock.user?.id && Date.now() - (this.lastFailureNotice || 0) > 30 * 60_000) {
        this.lastFailureNotice = Date.now();
        const who = chat.endsWith('@g.us') ? 'a group chat' : `+${phoneOf(chat)}`;
        await this.send(sock, `${bareJid(sock.user.id)}@s.whatsapp.net`,
          `⚠️ LRMagent (${this.agentId}) couldn't answer ${who}: ${reason}`).catch(() => {});
      }
    } finally {
      await this.live(sock).sendPresenceUpdate('paused', chat).catch(() => {});
    }
  }

  // The answer as a voice note too. Best effort: without text-to-speech the text reply stands alone.
  async sendVoice(sock, chat, text) {
    if (this.monitoring) return;
    try {
      const audio = await speak(stripMarkdown(text).slice(0, 1500));
      if (!audio) return;
      const sent = await this.live(sock).sendMessage(chat, { audio, ptt: true, mimetype: 'audio/ogg; codecs=opus' });
      if (sent?.key?.id) this.sentIds.add(sent.key.id);
    } catch (error) {
      log.warn({ agent: this.agentId, err: error.message }, 'voice reply skipped');
    }
  }

  async saveMedia(sock, msg) {
    const kind = mediaKind(msg.message);
    const partOf = (m) => {
      const unwrapped = m.message?.ephemeralMessage?.message ?? m.message?.viewOnceMessage?.message
        ?? m.message?.viewOnceMessageV2?.message ?? m.message;
      return (unwrapped?.documentWithCaptionMessage?.message ?? unwrapped)?.[`${kind}Message`] ?? {};
    };
    const part = partOf(msg);
    if (Number(part.fileLength || 0) > MEDIA_MAX_BYTES) throw new Error('media too large');
    let buffer;
    try {
      buffer = await downloadMedia(part, kind);
    } catch (error) {
      // Expired media: WhatsApp re-uploads it on request and gives a new path.
      if (![404, 410].includes(error?.output?.statusCode)) throw error;
      buffer = await downloadMedia(partOf(await sock.updateMediaMessage(msg)), kind);
    }
    const dir = path.join(MEDIA_DIR, this.agentId);
    await fs.mkdir(dir, { recursive: true });
    await this.pruneMedia(dir);
    const fromName = /\.([A-Za-z0-9]{1,5})$/.exec(String(part.fileName || ''))?.[1]?.toLowerCase();
    const ext = EXT[String(part.mimetype || '').split(';')[0]] || fromName || (kind === 'image' ? 'jpg' : kind === 'document' ? 'bin' : 'ogg');
    const file = path.join(dir, `${new Date().toISOString().slice(0, 10)}-${String(msg.key.id).replace(/[^A-Za-z0-9]/g, '')}.${ext}`);
    await fs.writeFile(file, buffer, { mode: 0o644 });
    return file;
  }

  async pruneMedia(dir) {
    const cutoff = Date.now() - MEDIA_KEEP_MS;
    for (const name of await fs.readdir(dir).catch(() => [])) {
      const file = path.join(dir, name);
      const stat = await fs.stat(file).catch(() => null);
      if (stat?.isFile() && stat.mtimeMs < cutoff) await fs.rm(file, { force: true });
    }
  }

  async sendFile(sock, chat, file) {
    if (this.monitoring) return;
    let handle;
    try {
      // Open first, then check where the open file really is: a path checked and reopened by name can
      // be swapped for a symlink in between (the sandbox can write in the workspace).
      handle = await fs.open(file.path, fsConstants.O_RDONLY | fsConstants.O_NOFOLLOW);
      const real = await fs.realpath(`/proc/self/fd/${handle.fd}`);
      if (!FILE_ROOTS.some((root) => real.startsWith(root))) throw new Error('outside the workspace');
      if (privateFile(real, FILE_ROOTS)) throw new Error('a private workspace file');
      // Sora's workspace is the owner's private space: never sent to a WhatsApp chat.
      if (/\/agents\/personal(\/|$)/.test(real)) throw new Error("the owner's private space");
      const stat = await handle.stat();
      if (!stat.isFile() || stat.size > FILE_MAX_BYTES) throw new Error('missing or larger than 16 MB');
      const data = await handle.readFile();
      const ext = path.extname(real).toLowerCase();
      const content = file.image
        ? { image: data, caption: file.caption || undefined }
        : { document: data, fileName: file.name, mimetype: MIME[ext] || 'application/octet-stream', caption: file.caption && file.caption !== file.name ? file.caption : undefined };
      const sent = await this.live(sock).sendMessage(chat, content);
      if (sent?.key?.id) this.sentIds.add(sent.key.id);
    } catch (error) {
      log.warn({ agent: this.agentId, file: file.name, err: error.message }, 'attachment not sent');
      await this.live(sock).sendMessage(chat, { text: `(Could not attach ${file.name}.)` }).catch(() => {});
    } finally {
      await handle?.close().catch(() => {});
    }
  }

  async send(sock, chat, text, quoted, mentions, { files: attach = true } = {}) {
    if (this.monitoring) throw Object.assign(new Error('this number is monitor-only: it never sends'), { status: 403 });
    const { text: body, files } = attach ? extractLocalFiles(text, FILE_ROOTS) : { text, files: [] };
    const parts = chunks(toWhatsApp(body));
    let lastId = '';
    for (let i = 0; i < parts.length; i += 1) {
      // A short human-like pause between parts; bursts of instant messages are
      // the pattern WhatsApp flags most readily.
      if (i) await sleep(800 + Math.random() * 700);
      const content = { text: parts[i] };
      // A tag renders only in the part that shows its @token.
      const tags = mentionsIn(parts[i], mentions);
      if (tags.length) content.mentions = tags;
      let sent;
      try {
        sent = await this.live(sock).sendMessage(chat, content, i === 0 && quoted ? { quoted } : undefined);
      } catch (error) {
        throw Object.assign(error, { partial: i > 0 });
      }
      if (sent?.key?.id) {
        lastId = sent.key.id;
        this.sentIds.add(sent.key.id);
        if (this.sentIds.size > 2000) this.sentIds.delete(this.sentIds.values().next().value);
      }
    }
    for (const file of files) {
      await sleep(600 + Math.random() * 600);
      await this.sendFile(sock, chat, file);
    }
    return lastId;
  }

  async stop() {
    this.stopped = true;
    clearTimeout(this.retryTimer);
    this.retryTimer = null;
    clearTimeout(this.qrTimer);
    this.qrTimer = null;
    const sock = this.sock;
    this.sock = null;
    try {
      sock?.end(undefined);
    } catch {
      // already closed
    }
  }

  async wipe() {
    await fs.rm(this.authDir, { recursive: true, force: true });
    this.me = null;
  }

  async unlink() {
    const sock = this.sock;
    this.stopped = true;
    try {
      await sock?.logout();
    } catch {
      // the phone may already have removed the device
    }
    await this.stop();
    await this.wipe();
    this.status = 'unlinked';
    this.qr = '';
  }
}

export class Accounts {
  constructor() {
    relayHook = (account, sock, msg, phone) => this.relay(account, sock, msg, phone);
    this.byAgent = new Map();
    this.deliveries = new Map(); // idempotency key -> time, so a retried reminder is not sent twice
    this.groupMetaCache = new Map(); // agent + group jid -> { at, meta: Promise }
  }

  // Each linked number for the agents' whatsapp tool: status, owner numbers, mode.
  internalStatus() {
    return [...this.byAgent.values()].map((a) => ({
      agent: a.agentId, status: a.status, phone: a.sock?.user ? phoneOf(`${bareJid(a.sock.user.id)}@s.whatsapp.net`) : '',
      ownerNumbers: a.settings.ownerNumbers, approved: a.settings.allowFrom.length, mode: a.settings.mode,
    }));
  }

  // The owner's chat. With `group`, also a group while the agent answers a request the owner sent there
  // (for at most 30 minutes): only for asking other agents, as everyone in the group reads the answer.
  isOwnerChat(agentId, chat, group = false) {
    const account = this.byAgent.get(agentId);
    if (!account?.sock?.user) return false;
    if (group && String(chat).endsWith('@g.us')) {
      const last = account.groupInFlight.get(chat);
      return Boolean(last?.owner) && Date.now() - last.at < 30 * 60_000;
    }
    return account.isOwner(chat, account.sock);
  }


  get(agentId, create = false) {
    if (!SAFE_ID.test(agentId)) throw new Error('invalid agent id');
    let account = this.byAgent.get(agentId);
    if (!account && create) {
      account = new Account(agentId);
      this.byAgent.set(agentId, account);
    }
    return account;
  }

  // Reconnect every agent that was linked before the restart.
  async restore() {
    await fs.mkdir(DATA_DIR, { recursive: true });
    for (const entry of await fs.readdir(DATA_DIR, { withFileTypes: true })) {
      if (!entry.isDirectory() || !SAFE_ID.test(entry.name)) continue;
      const account = this.get(entry.name, true);
      await account.loadSettings();
      await account.loadKnownChats();
      if (await account.hasSession()) account.start().catch((e) => account.fail(e));
    }
  }

  async view(agentId) {
    const account = this.get(agentId);
    if (account) return account.view();
    const fresh = new Account(agentId);
    await fresh.loadSettings();
    return fresh.view();
  }

  link(agentId) {
    const account = this.get(agentId, true);
    // A double click or a second tab joins the link already under way.
    if (!account.linking) account.linking = this.openLink(account).finally(() => { account.linking = null; });
    return account.linking;
  }

  async openLink(account) {
    await account.loadSettings();
    await account.loadKnownChats();
    await account.starting?.catch(() => {});
    if (['connected', 'qr', 'starting', 'reconnecting'].includes(account.status) && account.sock) return account.view();
    await account.stop();
    account.retry = 0;
    await account.start();
    return account.view();
  }

  qr(agentId) {
    return this.get(agentId)?.qr || '';
  }

  async unlink(agentId) {
    const account = this.get(agentId);
    if (account) await account.unlink();
  }

  async saveSettings(agentId, settings) {
    const account = this.get(agentId, true);
    await account.loadSettings();
    return account.saveSettings(settings);
  }

  async approve(agentId, code) {
    const account = this.get(agentId);
    const phone = account?.pairing.approve(code);
    if (!phone) return '';
    await account.saveSettings({ allowFrom: [...account.settings.allowFrom, phone] });
    if (account.sock && account.status === 'connected') {
      await account.send(account.sock, `${phone}@s.whatsapp.net`, 'You are approved. Send your message again and I will answer.').catch(() => {});
    }
    return phone;
  }

  // A message to the owner (their own "Message yourself" chat), from this agent's
  // number or, when that one is not linked, from any linked number that is not monitor-only.
  async notifyOwner(agentId, text) {
    const accounts = [agentId ? this.get(agentId) : null, ...this.byAgent.values()].filter((a) => a && a.status === 'connected' && a.sock?.user && !a.monitoring);
    const account = accounts[0];
    if (!account) throw Object.assign(new Error('no WhatsApp number is linked'), { status: 503 });
    // To the owner's own phone when one is set (they may not watch the linked phone), else "Message yourself".
    const mine = account.settings.ownerNumbers[0];
    await this.deliver(account.agentId, mine ? `${mine}@s.whatsapp.net` : `${bareJid(account.sock.user.id)}@s.whatsapp.net`, text);
  }

  // A message the agent sends on its own (report, reminder): only to the owner, designated contacts,
  // ticked groups and approved people who talk with it. The key de-duplicates scheduler retries.
  // asAgent: the agent asking (it may send through another agent's number); the contact or
  // Map requested E.164 numbers to the JIDs this group uses (phone or LID) and build the
  // cc line + mention list. Numbers that are not members are skipped, not fatal.
  async groupMentions(account, chat, numbers, text) {
    const nums = [...new Set((numbers || []).map((n) => digits(n)).filter((n) => n.length >= 6))];
    if (!nums.length) return { text, mentions: [], mentioned: [], skipped: [] };
    let participants;
    try {
      participants = (await this.groupMeta(account, chat))?.participants || [];
    } catch (error) {
      log.warn({ agent: account.agentId, err: error.message }, 'group metadata for mentions failed');
      // The report still goes out, untagged; the caller learns why nobody was tagged.
      return { text, mentions: [], mentioned: [], skipped: nums.map((number) => ({ number, reason: 'group member list unavailable' })) };
    }
    const members = participants.map((p) => p.id).filter(Boolean);
    // number -> the exact JID the group addresses that member by (phone number or LID).
    const byNumber = new Map();
    for (const p of participants) {
      const id = String(p.id || '');
      const pn = phoneOf(id) || digits(p.phoneNumber || p.jid || '') || (id.endsWith('@lid') ? account.lidPhone.get(id) : '') || '';
      if (pn && !byNumber.has(pn)) byNumber.set(pn, id);
    }
    const wanted = nums.map((number) => ({ number, jids: [byNumber.get(number), `${number}@s.whatsapp.net`].filter(Boolean) }));
    return buildMentionPayload(text, wanted, members);
  }

  // A group's metadata through a short cache; a failed fetch is not kept, so the next call retries.
  groupMeta(account, jid) {
    const key = `${account.agentId}\n${jid}`;
    const now = Date.now();
    const hit = this.groupMetaCache.get(key);
    if (hit && now - hit.at < GROUP_META_TTL_MS) return hit.meta;
    for (const [k, v] of this.groupMetaCache) if (now - v.at >= GROUP_META_TTL_MS) this.groupMetaCache.delete(k);
    const meta = Promise.resolve().then(() => account.sock.groupMetadata(jid));
    this.groupMetaCache.set(key, { at: now, meta });
    meta.catch(() => { if (this.groupMetaCache.get(key)?.meta === meta) this.groupMetaCache.delete(key); });
    return meta;
  }

  // group must be set for that agent. Without it (scheduled deliveries) any designated one counts.
  async deliver(agentId, chat, text, asAgent = '', mentions = []) {
    const account = this.get(agentId);
    if (!account || account.status !== 'connected' || !account.sock) throw Object.assign(new Error('WhatsApp is not connected for this agent'), { status: 503 });
    if (!/@(s\.whatsapp\.net|g\.us|lid)$/.test(chat)) throw Object.assign(new Error('not a WhatsApp chat id'), { status: 400 });
    const own = [account.sock.user?.id, account.sock.user?.lid].some((jid) => jid && bareJid(jid) === bareJid(chat));
    const phone = phoneOf(chat) || account.lidPhone.get(chat) || '';
    const designated = asAgent ? Boolean(directory?.allows(phone, asAgent)) : Boolean(directory?.has(phone));
    // Approved people who have talked with this agent may get what they asked it for
    // (a reminder set in their chat). Anyone else only if designated by the owner.
    const followUp = Boolean(phone) && account.settings.allowFrom.includes(phone) && account.knownChats.has(chat);
    const group = chat.endsWith('@g.us') && (asAgent ? Boolean(directory?.groupAllows(chat, asAgent)) : Boolean(directory?.group(chat)));
    if (chat.endsWith('@g.us') && !group) {
      throw Object.assign(new Error(`agents may only post in groups the owner ticked for them on the WhatsApp page; this group is not one${asAgent ? ` for '${asAgent}'` : ''}`), { status: 403 });
    }
    if (!own && !account.isOwner(chat, account.sock) && !designated && !followUp && !group) {
      throw Object.assign(new Error(`agents may only message the owner, their own contacts, and approved people who talk with them; +${phone || chat} is none of these${asAgent ? ` for '${asAgent}'` : ''}. `
        + 'The owner can add it under that agent\'s Contacts on the WhatsApp page.'), { status: 403 });
    }
    if (!text.trim()) return;
    const key = deliveryKey(agentId, chat, text, chat.endsWith('@g.us') ? mentions : []);
    const now = Date.now();
    for (const [k, at] of this.deliveries) if (now - at > DELIVERY_DEDUPE_MS) this.deliveries.delete(k);
    if (this.deliveries.has(key)) return { deduped: true }; // already sent (or being sent) within the hour
    this.deliveries.set(key, now);
    // Tagging real people only makes sense in a group; a personal chat gets plain text.
    const tag = chat.endsWith('@g.us') && mentions?.length ? await this.groupMentions(account, chat, mentions, text) : null;
    try {
      const messageId = await account.send(account.sock, chat, tag ? tag.text : text, undefined, tag?.mentions);
      if (designated) await directory.sent(phone, agentId, text);
      if (chat.endsWith('@g.us') && (agentId === LORIUM || asAgent === LORIUM)) {
        if (!journal.names.has(chat)) this.groupMeta(account, chat).then((m) => journal.name(chat, m?.subject)).catch(() => {});
        journal.add(chat, { kind: 'report', who: 'Lorium', text }).catch(() => {});
      }
      return { messageId, mentioned: tag?.mentioned || [], skipped: tag?.skipped || [] };
    } catch (error) {
      // Nothing went out yet: let the scheduler retry. A partial send is not retried.
      if (!error.partial) this.deliveries.delete(key);
      throw error;
    }
  }

  // KARYAWAN BARU only: a private message from Lorium's number to any WhatsApp number (the new employee's
  // login, the requester's result, an approver's request). Never a group; no file attachments.
  async hrSend(phone, text) {
    const account = this.get(LORIUM);
    if (!account || account.status !== 'connected' || !account.sock) throw Object.assign(new Error('Lorium\'s WhatsApp is not connected'), { status: 503 });
    const number = digits(phone);
    if (!/^62\d{8,13}$/.test(number)) throw Object.assign(new Error('not an Indonesian phone number'), { status: 400 });
    if (!text.trim()) throw Object.assign(new Error('empty text'), { status: 400 });
    const chat = `${number}@s.whatsapp.net`;
    if (typeof account.sock.onWhatsApp === 'function') {
      const [found] = await account.sock.onWhatsApp(chat).catch(() => [null]);
      if (found && !found.exists) throw Object.assign(new Error('this number is not on WhatsApp'), { status: 404 });
    }
    return { messageId: await account.send(account.sock, chat, text, undefined, undefined, { files: false }) };
  }

  // A designated contact wrote back to some agent's number. Nothing goes back to them:
  // Lorium gets the message (with what was last sent to them) and tells the owner.
  async relay(account, sock, msg, phone) {
    const contact = directory.get(phone);
    let text = messageText(msg.message);
    const kind = mediaKind(msg.message);
    if (kind) {
      try {
        const file = await account.saveMedia(sock, msg);
        text = `[They sent ${kind === 'image' ? 'a photo' : kind === 'audio' ? 'a voice note (transcribe it with transcribe_audio)' : 'a file'}, saved at ${file}.]${text ? `\n${text}` : ''}`;
      } catch (e) {
        text = `[They sent ${kind === 'audio' ? 'a voice note' : `a ${kind}`} that could not be saved.]${text ? `\n${text}` : ''}`;
      }
    }
    if (!text.trim()) return;
    const who = `${contact?.name || 'Contact'} (+${phone})`;
    log.info({ agent: account.agentId, phone: `…${phone.slice(-4)}` }, 'designated contact replied; relayed to Lorium');
    // The agent whose number they wrote to learns the answer too (and never replies).
    const told = account.agentId === LORIUM ? null
      : ask({ agentId: account.agentId, conversationId: `whatsapp:${account.agentId}:${msg.key.remoteJid}`, text: notePrompt({ contact, phone, text }) })
        .catch((e) => log.warn({ agent: account.agentId, err: e.message }, 'could not tell the agent about the reply'));
    let note;
    try {
      note = await ask({ agentId: LORIUM, conversationId: `whatsapp-relay:${phone}`,
        text: relayPrompt({ contact, phone, agent: account.agentId, last: directory.lastSent(phone), text }) });
    } catch (e) {
      log.error({ err: e.message }, 'relay to Lorium failed');
      note = `📩 *Reply from ${who}*\n- To agent ${account.agentId}'s number\n- ${text.slice(0, 1500)}\n- (Lorium could not read it: ${e.reason || 'error'})`;
    }
    await this.notifyOwner(LORIUM, note).catch((e) => log.error({ err: e.message }, 'relay note to the owner failed'));
    await told;
  }

  // Every group the linked numbers are in (for the WhatsApp page's Groups card).
  async listGroups() {
    const out = new Map();
    for (const account of this.byAgent.values()) {
      if (account.status !== 'connected' || !account.sock?.groupFetchAllParticipating) continue;
      try {
        const groups = await account.sock.groupFetchAllParticipating();
        for (const g of Object.values(groups || {})) {
          const row = out.get(g.id) || { jid: g.id, name: g.subject || g.id, members: (g.participants || []).length, agents: [] };
          if (row.name === g.id && g.subject) row.name = g.subject; // another number may see its name
          row.agents.push(account.agentId);
          out.set(g.id, row);
        }
      } catch (e) {
        log.warn({ agent: account.agentId, err: e.message }, 'could not list groups');
      }
    }
    return [...out.values()].sort((a, b) => a.name.localeCompare(b.name));
  }

  // A group's members (number + name) for the Tasks form's Mention field. Numbers that cannot
  // be resolved from the metadata (a LID with no phone on record) are left out; the owner can
  // still add such a number by hand, and the send-time mapping will try it.
  async groupMembers(jid) {
    // Only groups the owner ticked; the form has no reason to read any other group's members.
    if (!directory?.group(jid)) return null;
    for (const account of this.byAgent.values()) {
      if (account.status !== 'connected' || !account.sock || account.monitoring) continue;
      let meta;
      try { meta = await this.groupMeta(account, jid); } catch { continue; }
      if (!meta?.participants) continue;
      const out = [];
      for (const p of meta.participants) {
        const id = String(p.id || '');
        const number = phoneOf(id) || digits(p.phoneNumber || p.jid || '') || (id.endsWith('@lid') ? account.lidPhone.get(id) : '') || '';
        if (number) out.push({ number, name: p.notify || p.name || '', admin: p.admin || '' });
      }
      return out.sort((a, b) => (a.name || a.number).localeCompare(b.name || b.number));
    }
    return null;
  }

  // For diagnose: whether an agent can work in its groups. Its mode, who may reach it, the groups its number
  // is in and, for each, whether the owner ticked it for the agent and which members it would answer.
  async setupReport(agentId) {
    const account = this.get(agentId);
    if (!account) throw Object.assign(new Error('no WhatsApp number is linked for this agent'), { status: 404 });
    const s = account.settings;
    const out = { agent: agentId, status: account.status, groupPolicy: s.groupPolicy, dmPolicy: s.dmPolicy,
      allowFrom: s.allowFrom, ownerNumbers: s.ownerNumbers ?? [], groups: [] };
    if (account.status !== 'connected' || !account.sock?.groupFetchAllParticipating) return out;
    const allowed = new Set([...s.allowFrom, ...(s.ownerNumbers ?? [])]);
    const groups = await account.sock.groupFetchAllParticipating();
    for (const g of Object.values(groups || {})) {
      const members = [];
      for (const p of g.participants || []) {
        const id = String(p.id || '');
        const number = phoneOf(id) || digits(p.phoneNumber || p.jid || '') || (id.endsWith('@lid') ? account.lidPhone.get(id) : '') || '';
        members.push({ number, name: p.notify || p.name || '', admin: p.admin || '', allowed: Boolean(number) && allowed.has(number) });
      }
      out.groups.push({ jid: g.id, name: g.subject || g.id, ticked: Boolean(directory?.group(g.id)),
        tickedForAgent: Boolean(directory?.groupAllows(g.id, agentId)), members });
    }
    out.groups.sort((a, b) => a.name.localeCompare(b.name));
    return out;
  }

  // The monitor report of a branch number (src/monitor.js).
  async monitorReport(agentId, from, to) {
    const account = this.get(agentId);
    if (!account) throw Object.assign(new Error('no WhatsApp number is linked for this agent'), { status: 404 });
    if (!account.monitoring) throw Object.assign(new Error("this agent's number is not set to Monitor only (WhatsApp page)"), { status: 400 });
    account.monitor.prune().catch(() => {});
    return account.monitor.report(from, to);
  }

  // Whether a number has WhatsApp, asked through this agent's linked number.
  async hasWhatsApp(agentId, phone) {
    const account = this.byAgent.get(agentId);
    if (!account?.sock?.user || account.status !== 'connected') return null;
    const [hit] = await account.sock.onWhatsApp(`${phone}@s.whatsapp.net`).catch(() => [null]);
    return Boolean(hit?.exists);
  }

  // The private vault's delivery: a message and the locked file to the person the owner
  // chose. Only the private vault calls this (never the agents), so it may start a chat.
  async safeDeliver(agentId, { phone, text, document, fileName }) {
    const account = this.byAgent.get(agentId);
    if (!account?.sock?.user || account.status !== 'connected') throw Object.assign(new Error("Lorium's WhatsApp is not connected"), { status: 503 });
    if (account.monitoring) throw Object.assign(new Error('this number is monitor-only: it never sends'), { status: 403 });
    const chat = `${phone}@s.whatsapp.net`;
    for (const content of [{ text }, { document, fileName, mimetype: 'text/html' }]) {
      const sent = await account.sock.sendMessage(chat, content);
      if (sent?.key?.id) account.sentIds.add(sent.key.id);
      await sleep(900);
    }
  }

  async shutdown() {
    await Promise.all([...this.byAgent.values()].map((a) => a.stop()));
  }
}

function documentName(message) {
  const m = message?.documentWithCaptionMessage?.message ?? message ?? {};
  return String(m.documentMessage?.fileName || '').slice(0, 120);
}

function stripMarkdown(text) {
  return String(text || '').replace(/```[\s\S]*?```/g, ' ').replace(/[*_~`#>]/g, '').replace(/\[([^\]]+)\]\([^)]+\)/g, '$1').replace(/[ \t]+\n/g, '\n').trim();
}
