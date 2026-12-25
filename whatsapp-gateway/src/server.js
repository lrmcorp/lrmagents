// HTTP front for the gateway, served at /whatsapp/ on the agent domain.
// Everything except /whatsapp/health requires a signed-in console session.

import fs from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Accounts, LORIUM, journal, onOwnerMessage, useDesignated } from './accounts.js';
import { Designated } from './designated.js';
import { Safe, normalizePhone } from './safe.js';
import crypto from 'node:crypto';
import { createReadStream } from 'node:fs';
import dns from 'node:dns/promises';
import net from 'node:net';
import { consoleUser, listAgents } from './cowagent.js';

const PORT = Number(process.env.PORT || 8080);
const PAGE = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'public', 'index.html');
const accounts = new Accounts();
const PUBLIC = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'public');

// Private vault (src/safe.js): kept in this container only, out of the agents' reach.
const SAFE_AGENT = LORIUM;
const designated = await new Designated(process.env.DATA_DIR || '/data').load();
useDesignated(designated);
const OPENER = await fs.readFile(path.join(PUBLIC, 'safe-open.html'), 'utf8');
const openerPage = (data) => OPENER.replace('__SAFE_DATA__', () => JSON.stringify(data).replace(/</g, '\\u003c'));
const safe = await new Safe({
  dir: path.join(process.env.DATA_DIR || '/data', '.private-vault'),
  notifyOwner: (text) => accounts.notifyOwner(SAFE_AGENT, text),
  deliver: (msg) => accounts.safeDeliver(SAFE_AGENT, msg),
  ownerPhone: () => {
    const row = accounts.internalStatus().find((a) => a.agent === SAFE_AGENT);
    return row?.ownerNumbers?.[0] || row?.phone || '';
  },
  log: { error: (o, m) => console.error(m, o) },
}).load();
onOwnerMessage((agentId) => (agentId === SAFE_AGENT ? safe.seen('WhatsApp') : null));
setInterval(() => safe.tick(openerPage), Number(process.env.SAFE_TICK_MS || 5 * 60 * 1000)).unref();

// Console use counts for the private vault only through Caddy (checked by its address) from a public
// client that is not this server, so an agent cannot fake the owner being around.
const SERVER_IPS = new Set(String(process.env.SERVER_PUBLIC_IP || '').split(',').map((x) => x.trim()).filter(Boolean));
let caddyIps = { at: 0, ips: null };
async function caddyAddresses() {
  if (Date.now() - caddyIps.at < 600_000) return caddyIps.ips;
  try {
    caddyIps = { at: Date.now(), ips: new Set((await dns.lookup(process.env.CADDY_HOST || 'caddy', { all: true })).map((a) => a.address)) };
  } catch {
    caddyIps = { at: Date.now(), ips: null }; // unknown: see below
  }
  return caddyIps.ips;
}
const bare = (ip) => String(ip || '').replace(/^::ffff:/, '');
function privateIp(ip) {
  if (!net.isIP(ip)) return true;
  return /^(10\.|127\.|169\.254\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|0\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.)/.test(ip)
    || ip === '::1' || /^f[cd]/i.test(ip) || /^fe80/i.test(ip);
}
async function fromOwnersBrowser(req) {
  const ips = await caddyAddresses();
  const peer = bare(req.socket.remoteAddress);
  const client = bare(String(req.headers['x-forwarded-for'] || '').split(',')[0].trim());
  if (ips === null) {
    // Caddy can't be looked up: rather count the visit than risk sending the vault by mistake.
    console.warn('private vault: could not look up Caddy; console visit counted');
    return Boolean(client);
  }
  const ok = ips.has(peer) && Boolean(client) && !privateIp(client) && !SERVER_IPS.has(client);
  if (!ok) console.warn(`private vault: console visit not counted (via ${ips.has(peer) ? 'Caddy' : 'not Caddy'}, client ${client ? (privateIp(client) || SERVER_IPS.has(client) ? 'this server or private' : 'public') : 'none'})`);
  return ok;
}

// Lorium's WhatsApp down for a day: tell the owner on any other linked number (the private
// vault and its warnings can't go out until it is relinked).
// Any number that was linked and stops answering (logged out on the phone, unlinked, stuck reconnecting)
// is reported to the owner through another number after LINK_DOWN_ALERT_MS (10 minutes), and again when
// it is back. Kept on disk: redeploys restart the gateway often, and a number logged out while the
// gateway was down must still be noticed.
const DOWN_FILE = path.join(process.env.DATA_DIR || '/data', '.links-down.json');
const DOWN_AFTER = Number(process.env.LINK_DOWN_ALERT_MS || 10 * 60 * 1000);
let links = {};
try { links = JSON.parse(await fs.readFile(DOWN_FILE, 'utf8')); } catch { /* none yet */ }
const saveLinks = () => fs.writeFile(DOWN_FILE, JSON.stringify(links)).catch(() => {});
const nameOf = async (id) => (await listAgents('').catch(() => [])).find((a) => a.id === id)?.name || (id === LORIUM ? 'Lorium' : id);
async function watchLinks() {
  let changed = false;
  for (const a of accounts.internalStatus()) {
    const was = links[a.agent];
    if (a.status === 'connected') {
      if (!was || was.since) {
        if (was?.told) {
          await accounts.notifyOwner(a.agent, `✅ *${await nameOf(a.agent)}* is connected to WhatsApp again.`).catch(() => {});
        }
        links[a.agent] = { since: 0, told: false };
        changed = true;
      }
      continue;
    }
    if (!was) continue; // never linked: nothing to report
    if (!was.since) { was.since = Date.now(); changed = true; }
    if (!was.told && Date.now() - was.since >= DOWN_AFTER) {
      const name = await nameOf(a.agent);
      const why = { logged_out: 'logged out on the phone', unlinked: 'not linked', error: 'not connecting' }[a.status] || a.status;
      try {
        await accounts.notifyOwner('', `⚠️ *${name}'s WhatsApp is disconnected* (${why}) since ${new Date(was.since).toLocaleString('id-ID', { timeZone: 'Asia/Jakarta' })} WIB.\n- Its reports and replies can't be sent.\n- Link it again on the console's WhatsApp page.`);
        was.told = true;
        changed = true;
      } catch {
        console.warn(`${a.agent} is disconnected and no other number could tell the owner`);
      }
    }
  }
  if (changed) await saveLinks();
}
setInterval(() => watchLinks().catch(() => {}), 60 * 1000).unref();

const siteOf = (req) => `${String(req.headers['x-forwarded-proto'] || 'https').split(',')[0]}://${req.headers['x-forwarded-host'] || req.headers.host}`;
const INTERNAL_TOKEN = process.env.COWAGENT_API_TOKEN || '';

// Container-to-container calls (scheduled messages from LRMagent) carry the
// shared API token and never pass through Caddy, which adds X-Forwarded-For.
function internalCaller(req) {
  if (!INTERNAL_TOKEN || req.headers['x-forwarded-for']) return false;
  const given = Buffer.from(String(req.headers.authorization || '').replace(/^Bearer\s+/i, ''));
  const want = Buffer.from(INTERNAL_TOKEN);
  return given.length === want.length && crypto.timingSafeEqual(given, want);
}

// The locked bytes of a vault file, as they are on disk.
async function sendLocked(res, file, extra = {}) {
  const stream = createReadStream(file.path);
  await new Promise((resolve, reject) => { stream.once('open', resolve); stream.once('error', reject); });
  res.writeHead(200, {
    'Content-Type': 'application/octet-stream', 'Content-Length': file.size, 'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'same-origin', ...extra,
  });
  stream.pipe(res);
}

function send(res, status, body, type = 'application/json; charset=utf-8') {
  const data = typeof body === 'string' || Buffer.isBuffer(body) ? body : JSON.stringify(body);
  res.writeHead(status, {
    'Content-Type': type,
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'same-origin',
    // The console's WhatsApp and vault pages are never shown inside another site's frame.
    'X-Frame-Options': 'SAMEORIGIN',
    'Content-Security-Policy': "frame-ancestors 'self'",
  });
  res.end(data);
}

async function readJson(req, limit = 64 * 1024) {
  let size = 0;
  const parts = [];
  for await (const part of req) {
    size += part.length;
    if (size > limit) throw Object.assign(new Error('body too large'), { status: 413 });
    parts.push(part);
  }
  try {
    return parts.length ? JSON.parse(Buffer.concat(parts).toString('utf8')) : {};
  } catch {
    throw Object.assign(new Error('invalid JSON'), { status: 400 });
  }
}

// Writes must come from this site's own page: JSON only, and a same-host Origin
// when the browser sends one.
// A JSON (or, for vault uploads, octet-stream with a custom header) body cannot be sent
// cross-site without a preflight, which this server never answers.
function sameSite(req, type = 'application/json') {
  if (!String(req.headers['content-type'] || '').startsWith(type)) return false;
  const origin = req.headers.origin;
  if (!origin) return true;
  try {
    return new URL(origin).host === (req.headers['x-forwarded-host'] || req.headers.host);
  } catch {
    return false;
  }
}

async function route(req, res) {
  const url = new URL(req.url, 'http://gateway');
  const cookie = req.headers.cookie || '';

  if (url.pathname === '/whatsapp/health') {
    const views = await Promise.all([...accounts.byAgent.keys()].map((id) => accounts.view(id)));
    const body = { ok: true, connected: views.filter((v) => v.status === 'connected').length };
    // Per-agent link states only for callers inside the Docker network (the
    // health check runs there); the public answer stays minimal.
    if (!req.headers['x-forwarded-for']) {
      body.accounts = views.map((v) => ({ agent: v.agentId, status: v.status, phone: v.phone ? `…${v.phone.slice(-4)}` : '' }));
    }
    return send(res, 200, body);
  }
  if (url.pathname === '/whatsapp/internal/send') {
    if (req.method !== 'POST') return send(res, 405, { error: 'method not allowed' });
    if (!internalCaller(req)) return send(res, 403, { error: 'internal endpoint' });
    const body = await readJson(req);
    try {
      const mentions = Array.isArray(body.mentions) ? body.mentions.map((n) => String(n)) : [];
      const result = await accounts.deliver(String(body.agentId || ''), String(body.chat || ''), String(body.text || ''), String(body.asAgent || ''), mentions);
      return send(res, 200, { ok: true, ...(result || {}) });
    } catch (error) {
      return send(res, error.status || 503, { error: error.message });
    }
  }
  if (url.pathname === '/whatsapp/internal/hr-send') {
    if (req.method !== 'POST') return send(res, 405, { error: 'method not allowed' });
    if (!internalCaller(req)) return send(res, 403, { error: 'internal endpoint' });
    const body = await readJson(req);
    try {
      return send(res, 200, { ok: true, ...(await accounts.hrSend(String(body.phone || ''), String(body.text || '').slice(0, 4000))) });
    } catch (error) {
      return send(res, error.status || 503, { error: error.message });
    }
  }
  if (url.pathname === '/whatsapp/internal/notify-owner') {
    if (req.method !== 'POST') return send(res, 405, { error: 'method not allowed' });
    if (!internalCaller(req)) return send(res, 403, { error: 'internal endpoint' });
    const body = await readJson(req);
    try {
      await accounts.notifyOwner(String(body.agentId || ''), String(body.text || ''));
      return send(res, 200, { ok: true });
    } catch (error) {
      return send(res, error.status || 503, { error: error.message });
    }
  }
  // For LRMagent's whatsapp tool (owner only on that side): linked numbers and owner numbers.
  if (url.pathname === '/whatsapp/internal/status') {
    if (!internalCaller(req)) return send(res, 403, { error: 'internal endpoint' });
    return send(res, 200, { accounts: accounts.internalStatus(), designated: designated.contacts, groups: designated.groups });
  }
  // An agent's WhatsApp setup (mode, allowed numbers, groups and their members), for diagnose.
  if (url.pathname === '/whatsapp/internal/setup') {
    if (!internalCaller(req)) return send(res, 403, { error: 'internal endpoint' });
    try {
      return send(res, 200, await accounts.setupReport(String(url.searchParams.get('agent') || '')));
    } catch (error) {
      return send(res, error.status || 500, { error: error.message });
    }
  }
  // Lorium's group journal (reports, members' messages, answers) for the Drive notes.
  if (url.pathname === '/whatsapp/internal/journal') {
    if (!internalCaller(req)) return send(res, 403, { error: 'internal endpoint' });
    const hours = Math.min(72, Math.max(1, Number(url.searchParams.get('hours') || 36)));
    return send(res, 200, { groups: await journal.read(Date.now() - hours * 3600_000) });
  }
  // A branch number's monitor report, for its agent's chat_monitor tool.
  if (url.pathname === '/whatsapp/internal/monitor') {
    if (!internalCaller(req)) return send(res, 403, { error: 'internal endpoint' });
    const day = /^\d{4}-\d{2}-\d{2}$/;
    const from = String(url.searchParams.get('from') || ''); const to = String(url.searchParams.get('to') || from);
    if (!day.test(from) || !day.test(to)) return send(res, 400, { error: 'from and to are YYYY-MM-DD' });
    try {
      return send(res, 200, await accounts.monitorReport(String(url.searchParams.get('agent') || ''), from, to));
    } catch (error) {
      return send(res, error.status || 500, { error: error.message });
    }
  }
  // For the teammates tool: only the owner's own chat may use the paid plans.
  if (url.pathname === '/whatsapp/internal/owner') {
    if (!internalCaller(req)) return send(res, 403, { error: 'internal endpoint' });
    return send(res, 200, { owner: accounts.isOwnerChat(String(url.searchParams.get('agent') || ''), String(url.searchParams.get('chat') || ''), url.searchParams.get('group') === '1') });
  }
  // The link Lorium sends to the chosen person: public, but it only shows the locked
  // vault, and only once it has been sent.
  const opened = url.pathname.match(/^\/whatsapp\/safe\/open\/([A-Za-z0-9_-]{20,64})$/);
  if (opened && req.method === 'GET') {
    const data = safe.released(opened[1]);
    if (!data) return send(res, 404, 'This link is not active.', 'text/plain; charset=utf-8');
    res.setHeader('X-Robots-Tag', 'noindex');
    return send(res, 200, openerPage(data), 'text/html; charset=utf-8');
  }
  // A file in it, for the same link holder. Any origin may fetch it (the bytes are locked and
  // the link is the secret), so the page attached to the WhatsApp message can fetch it too.
  const openedFile = url.pathname.match(/^\/whatsapp\/safe\/open\/([A-Za-z0-9_-]{20,64})\/files\/([0-9a-f]{32})$/);
  if (openedFile && req.method === 'GET') {
    const file = safe.releasedFile(openedFile[1], openedFile[2]);
    if (!file) return send(res, 404, 'This link is not active.', 'text/plain; charset=utf-8');
    return sendLocked(res, file, { 'Access-Control-Allow-Origin': '*', 'X-Robots-Tag': 'noindex' });
  }
  if (url.pathname === '/whatsapp') {
    res.writeHead(308, { Location: '/whatsapp/' });
    return res.end();
  }

  if (!(await consoleUser(cookie))) {
    if (url.pathname === '/whatsapp/') {
      res.writeHead(302, { Location: '/' });
      return res.end();
    }
    return send(res, 401, { error: 'Sign in to the LRMagent console first.' });
  }

  if (url.pathname === '/whatsapp/' && req.method === 'GET') {
    return send(res, 200, await fs.readFile(PAGE), 'text/html; charset=utf-8');
  }

  if (url.pathname === '/whatsapp/safe') {
    res.writeHead(308, { Location: '/whatsapp/safe/' });
    return res.end();
  }
  if (url.pathname === '/whatsapp/safe/' && req.method === 'GET') {
    return send(res, 200, await fs.readFile(path.join(PUBLIC, 'safe.html')), 'text/html; charset=utf-8');
  }
  if (url.pathname.startsWith('/whatsapp/safe/api/')) {
    const op = url.pathname.slice('/whatsapp/safe/api/'.length);
    if (op === 'status' && req.method === 'GET') {
      return send(res, 200, { ...safe.view(), lorium: (await accounts.view(SAFE_AGENT)).status });
    }
    if (req.method !== 'POST') return send(res, 405, { error: 'method not allowed' });
    // Add or replace a file: the locked bytes are the body, streamed to disk.
    if (op === 'file-put') {
      if (!sameSite(req, 'application/octet-stream') || !req.headers['x-vault-auth']) return send(res, 403, { error: 'cross-site request refused' });
      try {
        const meta = JSON.parse(Buffer.from(String(req.headers['x-vault-meta'] || ''), 'base64').toString('utf8') || 'null');
        return send(res, 200, await safe.putFile({ auth: String(req.headers['x-vault-auth']), id: req.headers['x-vault-id'] || null, meta, length: req.headers['content-length'] }, req));
      } catch (error) {
        // Refused before the body was read: drop the connection rather than read up to 25 MB.
        if (!req.complete) res.setHeader('Connection', 'close');
        return send(res, error.status || 500, { error: error.status ? error.message : 'internal error' });
      }
    }
    if (!sameSite(req)) return send(res, 403, { error: 'cross-site request refused' });
    const body = await readJson(req, 3 * 1024 * 1024);
    try {
      if (op === 'seen') {
        const counted = await fromOwnersBrowser(req);
        if (counted) await safe.seen('console');
        return send(res, 200, { ok: true, counted });
      }
      if (op === 'test') return send(res, 200, await safe.test(body.auth, openerPage));
      if (op === 'open') return send(res, 200, safe.open(body.auth));
      if (op === 'check-number') {
        const phone = normalizePhone(body.phone);
        if (!phone) return send(res, 200, { ok: false, why: 'Use the full number with country code, e.g. 62812…' });
        const has = await accounts.hasWhatsApp(SAFE_AGENT, phone);
        return send(res, 200, { ok: has !== false, phone, why: has === false ? 'This number is not on WhatsApp.' : has === null ? "Lorium's WhatsApp is not connected, so the number could not be checked." : '' });
      }
      if (op === 'save') return send(res, 200, await safe.save(body, siteOf(req)));
      if (op === 'delete') { await safe.remove(body.auth); return send(res, 200, { ok: true }); }
      if (op === 'file-key') return send(res, 200, await safe.setFileKey(body.auth, body.fileKey));
      if (op === 'file-get') return await sendLocked(res, safe.ownerFile(body.auth, body.id));
      if (op === 'file-rename') return send(res, 200, await safe.renameFile(body.auth, body.id, body.meta));
      if (op === 'file-delete') return send(res, 200, await safe.deleteFile(body.auth, body.id));
    } catch (error) {
      return send(res, error.status || 500, { error: error.status ? error.message : 'internal error' });
    }
    return send(res, 404, { error: 'not found' });
  }

  if (url.pathname === '/whatsapp/api/groups') {
    if (req.method === 'GET') return send(res, 200, { groups: await accounts.listGroups(), designated: designated.groups });
    if (req.method !== 'POST' || !sameSite(req)) return send(res, 403, { error: 'refused' });
    const body = await readJson(req);
    return send(res, 200, { designated: await designated.setGroups(body.groups) });
  }
  // A group's members, for the Tasks form's Mention field (signed-in console only).
  if (url.pathname === '/whatsapp/api/groups/members' && req.method === 'GET') {
    const jid = String(url.searchParams.get('jid') || '');
    if (!/@g\.us$/.test(jid)) return send(res, 400, { error: 'jid must be a WhatsApp group' });
    if (!designated.group(jid)) return send(res, 404, { error: 'not a group ticked on the WhatsApp page' });
    return send(res, 200, { members: (await accounts.groupMembers(jid)) || [] });
  }
  if (url.pathname === '/whatsapp/api/designated') {
    if (req.method === 'GET') return send(res, 200, { contacts: designated.contacts });
    if (req.method !== 'POST' || !sameSite(req)) return send(res, 403, { error: 'refused' });
    const body = await readJson(req);
    return send(res, 200, { contacts: await designated.set(body.contacts) });
  }

  if (url.pathname === '/whatsapp/api/agents' && req.method === 'GET') {
    const agents = await listAgents(cookie);
    const rows = await Promise.all(agents.map(async (a) => ({ ...a, whatsapp: await accounts.view(a.id) })));
    return send(res, 200, { agents: rows });
  }

  const match = url.pathname.match(/^\/whatsapp\/api\/agents\/([A-Za-z0-9_-]{1,64})\/(link|qr|unlink|settings|approve)$/);
  if (!match) return send(res, 404, { error: 'not found' });
  const [, agentId, action] = match;
  const known = (await listAgents(cookie)).some((a) => a.id === agentId);
  if (!known) return send(res, 404, { error: 'unknown agent' });

  if (action === 'qr' && req.method === 'GET') {
    const view = await accounts.view(agentId);
    return send(res, 200, { status: view.status, phone: view.phone, error: view.error, qr: accounts.qr(agentId) });
  }
  if (req.method !== 'POST' && req.method !== 'PUT') return send(res, 405, { error: 'method not allowed' });
  if (!sameSite(req)) return send(res, 403, { error: 'cross-site request refused' });
  const body = await readJson(req);

  if (action === 'link') return send(res, 200, await accounts.link(agentId));
  if (action === 'unlink') {
    await accounts.unlink(agentId);
    return send(res, 200, await accounts.view(agentId));
  }
  if (action === 'settings') return send(res, 200, { settings: await accounts.saveSettings(agentId, body) });
  if (action === 'approve') {
    const phone = await accounts.approve(agentId, body.code);
    return phone ? send(res, 200, { approved: phone }) : send(res, 404, { error: 'No pending request with that code.' });
  }
  return send(res, 404, { error: 'not found' });
}

const server = http.createServer((req, res) => {
  route(req, res).catch((error) => {
    console.error(error);
    if (!res.headersSent) send(res, error.status || 500, { error: error.status ? error.message : 'internal error' });
  });
});

await accounts.restore();
server.listen(PORT, () => console.log(`whatsapp-gateway listening on :${PORT}/whatsapp/`));

for (const signal of ['SIGTERM', 'SIGINT']) {
  process.on(signal, async () => {
    server.close();
    await accounts.shutdown();
    process.exit(0);
  });
}
