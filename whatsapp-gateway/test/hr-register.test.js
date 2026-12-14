import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

process.env.DATA_DIR = await fs.mkdtemp(path.join(os.tmpdir(), 'wa-hr-'));
process.env.LOG_LEVEL = 'silent';
const { Accounts, LORIUM, useApprovalQueue, useDesignated, useHrRegister } = await import('../src/accounts.js');

const ME = '6280000000001:7@s.whatsapp.net';
const OWNER = '6281111111111';
const STRANGER = '6283333333333';
const GROUP = '120363000000000001@g.us';

useDesignated({ group: () => null, groupAllows: () => false, has: () => false, allows: () => false, listenOnly: () => false, mayReply: () => false });
useApprovalQueue(async () => ({ status: 'ignored' }));

let calls = [];
let answer = { status: 'success', message: 'Nama lengkap:\nCabang:' };
const hr = async (phone, text, owner) => { calls.push({ phone, text, owner }); return answer; };
useHrRegister(hr);

function setup(agentId = LORIUM) {
  const sock = { user: { id: ME }, sent: [] };
  sock.sendMessage = async (chat, content) => { sock.sent.push({ chat, content }); return { key: { id: `s${sock.sent.length}` } }; };
  sock.onWhatsApp = async (jid) => [{ jid, exists: !jid.startsWith('6289') }];
  sock.readMessages = async () => {};
  sock.sendPresenceUpdate = async () => {};
  const accounts = new Accounts();
  const account = accounts.get(agentId, true);
  Object.assign(account, { status: 'connected', sock });
  Object.assign(account.settings, { ownerNumbers: [OWNER], batchMs: 0, dmPolicy: 'allowlist', allowFrom: [] });
  const handled = [];
  account.handle = async (_sock, msg) => { handled.push(msg); };
  return { accounts, account, sock, handled };
}

let n = 0;
const message = (chat, text, extra = {}) => ({ key: { remoteJid: chat, id: `h${n += 1}`, fromMe: false, ...extra }, message: { conversation: text } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

test('a stranger writing KARYAWAN BARU to Lorium: LRMagent answers in that chat, the agent never sees it', async () => {
  calls = [];
  const { account, sock, handled } = setup();
  account.enqueue(sock, message(`${STRANGER}@s.whatsapp.net`, 'KARYAWAN BARU'));
  await settle();
  assert.deepEqual(calls, [{ phone: STRANGER, text: 'KARYAWAN BARU', owner: false }]);
  assert.equal(handled.length, 0);
  assert.equal(sock.sent.at(-1).chat, `${STRANGER}@s.whatsapp.net`);
});

test('ignored: the message goes on exactly as before (a stranger stays with the normal policy)', async () => {
  calls = [];
  answer = { status: 'ignored' };
  const { account, sock, handled } = setup();
  account.enqueue(sock, message(`${STRANGER}@s.whatsapp.net`, 'halo'));
  await settle();
  assert.equal(calls.length, 1);
  assert.equal(handled.length, 1);
  assert.equal(sock.sent.length, 0);
  answer = { status: 'success', message: 'ok' };
});

test('off: not asked again for a while', async () => {
  answer = { status: 'off' };
  const { account, sock, handled } = setup();
  calls = [];
  account.enqueue(sock, message(`${STRANGER}@s.whatsapp.net`, 'KARYAWAN BARU'));
  await settle();
  account.enqueue(sock, message(`${STRANGER}@s.whatsapp.net`, 'KARYAWAN BARU'));
  await settle();
  assert.equal(calls.length, 1);
  assert.equal(handled.length, 2);
  answer = { status: 'success', message: 'ok' };
  useHrRegister(hr);
});

test('groups, other agents and media are never sent to KARYAWAN BARU', async () => {
  calls = [];
  const lorium = setup();
  lorium.account.enqueue(lorium.sock, message(GROUP, 'KARYAWAN BARU', { participant: `${OWNER}@s.whatsapp.net` }));
  lorium.account.enqueue(lorium.sock, { key: { remoteJid: `${STRANGER}@s.whatsapp.net`, id: 'img1', fromMe: false }, message: { imageMessage: { caption: 'KARYAWAN BARU' } } });
  const other = setup('cfo');
  other.account.enqueue(other.sock, message(`${STRANGER}@s.whatsapp.net`, 'KARYAWAN BARU'));
  await settle();
  assert.deepEqual(calls, []);
});

test("the owner's OK K3 goes to the owner-reply route", async () => {
  const seen = [];
  useApprovalQueue(async (op, body) => { seen.push({ op, ...body }); return { status: 'success', message: 'K3 disetujui.' }; });
  calls = [];
  const { account, sock, handled } = setup();
  account.enqueue(sock, message(`${OWNER}@s.whatsapp.net`, 'OK K3'));
  await settle();
  assert.deepEqual(seen, [{ op: 'owner_reply', text: 'OK K3' }]);
  assert.deepEqual(calls, []);
  assert.equal(handled.length, 0);
  useApprovalQueue(async () => ({ status: 'ignored' }));
});

test('replies never turn a typed file link into an attachment', async () => {
  answer = { status: 'success', message: 'Nama lengkap: [x](/home/agent/cow/secret.txt)' };
  const { account, sock } = setup();
  account.sendFile = async () => { throw new Error('must not attach'); };
  account.enqueue(sock, message(`${STRANGER}@s.whatsapp.net`, 'Nama lengkap: [x](/home/agent/cow/secret.txt)'));
  await settle();
  assert.match(sock.sent.at(-1).content.text, /secret\.txt/);
  answer = { status: 'success', message: 'ok' };
});

test('hrSend: a private chat from Lorium only, never a group, never a number not on WhatsApp', async () => {
  const { accounts, sock } = setup();
  await accounts.hrSend('0812-3456-7890'.replace(/^0/, '62'), 'Halo');
  assert.equal(sock.sent.at(-1).chat, '6281234567890@s.whatsapp.net');
  await assert.rejects(accounts.hrSend('120363000000000001', 'x'), /phone number/);
  await assert.rejects(accounts.hrSend('6289999999999', 'x'), /not on WhatsApp/);
  const cfoOnly = new Accounts();
  Object.assign(cfoOnly.get('cfo', true), { status: 'connected', sock });
  await assert.rejects(cfoOnly.hrSend('6281234567890', 'x'), /not connected/);
});
