import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { approvalQueueReply } from '../src/policy.js';

process.env.DATA_DIR = await fs.mkdtemp(path.join(os.tmpdir(), 'wa-queue-'));
process.env.LOG_LEVEL = 'silent';
const { Accounts, LORIUM, useApprovalQueue, useDesignated, useHrRegister } = await import('../src/accounts.js');
useHrRegister(async () => ({ status: 'ignored' }));

const ME = '6280000000001:7@s.whatsapp.net';
const OWNER = '6281111111111';
const GROUP = '120363000000000001@g.us';

useDesignated({ group: () => null, groupAllows: () => false, has: () => false, allows: () => false, listenOnly: () => false, mayReply: () => false });

let calls = [];
let answer = { status: 'success', message: 'A12 sudah di-approve.' };
useApprovalQueue(async (op, body) => { calls.push({ op, ...body }); return answer; });

function setup(agentId = LORIUM) {
  const sock = { user: { id: ME }, sent: [] };
  sock.sendMessage = async (chat, content) => { sock.sent.push({ chat, content }); return { key: { id: `s${sock.sent.length}` } }; };
  sock.readMessages = async () => {};
  sock.sendPresenceUpdate = async () => {};
  const account = new Accounts().get(agentId, true);
  Object.assign(account, { status: 'connected', sock });
  Object.assign(account.settings, { ownerNumbers: [OWNER], batchMs: 0 });
  const handled = [];
  account.handle = async (_sock, msg) => { handled.push(msg); };
  return { account, sock, handled };
}

let n = 0;
const message = (chat, text, extra = {}) => ({ key: { remoteJid: chat, id: `m${n += 1}`, fromMe: false, ...extra }, message: { conversation: text } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

test('approvalQueueReply: OK/TOLAK/TANYA with a code, or OK semua', () => {
  for (const t of ['OK semua', 'ok A12 A13', 'Oke a12', 'TOLAK A14 member hadir', 'tanya A14 kenapa?', 'TOLAK A14', 'OK K3', 'tolak k12 data salah']) assert.equal(approvalQueueReply(t), true, t);
  for (const t of ['ok', 'ok sip', 'tolak semua', 'yes all', 'halo A12', 'okay A12', 'YES K7QP', 'TANYA K3', 'ok K3X']) assert.equal(approvalQueueReply(t), false, t);
});

test("the owner's private chat with Lorium's number: OK A12 goes to the queue, never to the model", async () => {
  calls = [];
  const { account, sock, handled } = setup();
  account.enqueue(sock, message(`${OWNER}@s.whatsapp.net`, 'OK A12'));
  await settle();
  assert.deepEqual(calls, [{ op: 'owner_reply', text: 'OK A12' }]);
  assert.equal(handled.length, 0);
  assert.equal(sock.sent.at(-1).chat, `${OWNER}@s.whatsapp.net`);
  assert.match(sock.sent.at(-1).content.text, /A12 sudah di-approve\./);
});

test('the same text in a group, even from the owner, is not taken as an approval', async () => {
  calls = [];
  const { account, sock, handled } = setup();
  account.enqueue(sock, message(GROUP, 'OK A12', { participant: `${OWNER}@s.whatsapp.net` }));
  await settle();
  assert.deepEqual(calls, []);
  assert.equal(handled.length, 1);
});

test('another number writing OK A12 is not the owner', async () => {
  calls = [];
  const { account, sock, handled } = setup();
  account.enqueue(sock, message('6282222222222@s.whatsapp.net', 'OK A12'));
  await settle();
  assert.deepEqual(calls, []);
  assert.equal(handled.length, 1);
});

test("another agent's number does not run Lorium's queue", async () => {
  calls = [];
  const { account, sock, handled } = setup('cfo');
  account.enqueue(sock, message(`${OWNER}@s.whatsapp.net`, 'OK A12'));
  await settle();
  assert.deepEqual(calls, []);
  assert.equal(handled.length, 1);
});

test("the owner's other messages still reach Lorium", async () => {
  calls = [];
  const { account, sock, handled } = setup();
  account.enqueue(sock, message(`${OWNER}@s.whatsapp.net`, 'ok, nanti saya cek'));
  await settle();
  assert.deepEqual(calls, []);
  assert.equal(handled.length, 1);
});

test('queue off or not a queue reply: the message goes to Lorium as before', async () => {
  calls = [];
  answer = { status: 'off' };
  const { account, sock, handled } = setup();
  account.enqueue(sock, message(`${OWNER}@s.whatsapp.net`, 'OK A12'));
  await settle();
  assert.equal(calls.length, 1);
  assert.equal(handled.length, 1);
  assert.equal(sock.sent.length, 0);
  answer = { status: 'success', message: 'A12 sudah di-approve.' };
});
