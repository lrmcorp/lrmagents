import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

// Keep any stray write away from /data.
process.env.DATA_DIR = await fs.mkdtemp(path.join(os.tmpdir(), 'wa-accounts-'));
process.env.LOG_LEVEL = 'silent';
process.env.LRMAGENT_MANAGEMENT_NUMBERS = '6283333333333, 081244445555';
const { Accounts, journal, useDesignated } = await import('../src/accounts.js');

const GROUP = '120363000000000001@g.us';
const OTHER = '120363000000000002@g.us';
const ME = '6280000000001:7@s.whatsapp.net';

useDesignated({
  group: (jid) => (jid === GROUP ? { jid, agents: [] } : null),
  groupAllows: (jid) => jid === GROUP,
  has: () => false,
  allows: () => false,
  listenOnly: () => false,
  mayReply: () => false,
});

function fakeSock({ participants = [], metaFails = false } = {}) {
  const sock = { user: { id: ME }, sent: [], metaCalls: 0 };
  sock.sendMessage = async (chat, content) => {
    sock.sent.push({ chat, content });
    return { key: { id: `m${sock.sent.length}${Math.random()}` } };
  };
  sock.groupMetadata = async () => {
    sock.metaCalls += 1;
    if (metaFails) throw new Error('rate-overlimit');
    return { participants };
  };
  return sock;
}

function setup(agentId, sock, settings = {}) {
  const accounts = new Accounts();
  const account = accounts.get(agentId, true);
  account.status = 'connected';
  account.sock = sock;
  Object.assign(account.settings, settings);
  return { accounts, account };
}

const MEMBERS = [{ id: '6281111111111@s.whatsapp.net' }, { id: '55501@lid', phoneNumber: '64210000001@s.whatsapp.net' }];

test('deliver: tags phone and LID members, LID by its own token', async () => {
  const sock = fakeSock({ participants: MEMBERS });
  const { accounts } = setup('a1', sock);
  const r = await accounts.deliver('a1', GROUP, 'Report', '', ['+6281111111111', '64210000001', '6289999999999']);
  assert.deepEqual(r.mentioned, ['6281111111111', '64210000001']);
  assert.deepEqual(r.skipped, [{ number: '6289999999999', reason: 'not in this group' }]);
  assert.equal(sock.sent[0].content.text, 'Report\n\ncc @6281111111111 @55501');
  assert.deepEqual(sock.sent[0].content.mentions, ['6281111111111@s.whatsapp.net', '55501@lid']);
});

test('deliver: metadata failure still sends, every number skipped as unavailable', async () => {
  const sock = fakeSock({ metaFails: true });
  const { accounts } = setup('a2', sock);
  const r = await accounts.deliver('a2', GROUP, 'Report', '', ['6281111111111', '6282222222222']);
  assert.equal(sock.sent.length, 1);
  assert.equal(sock.sent[0].content.text, 'Report');
  assert.equal(sock.sent[0].content.mentions, undefined);
  assert.deepEqual(r.skipped, [
    { number: '6281111111111', reason: 'group member list unavailable' },
    { number: '6282222222222', reason: 'group member list unavailable' },
  ]);
});

test('deliver: same text with a different tag list is not deduped; metadata is cached', async () => {
  const sock = fakeSock({ participants: MEMBERS });
  const { accounts } = setup('a3', sock);
  await accounts.deliver('a3', GROUP, 'Daily', '', ['6281111111111']);
  assert.deepEqual(await accounts.deliver('a3', GROUP, 'Daily', '', ['6281111111111']), { deduped: true });
  const third = await accounts.deliver('a3', GROUP, 'Daily', '', ['64210000001']);
  assert.deepEqual(third.mentioned, ['64210000001']);
  assert.equal(sock.sent.length, 2);
  assert.equal(sock.metaCalls, 1);
});

test('deliver: an @token near the top of a long text is tagged on that chunk', async () => {
  const sock = fakeSock({ participants: MEMBERS });
  const { accounts } = setup('a4', sock);
  const long = `@6281111111111 please read.\n\n${'Line of the report.\n'.repeat(260)}`;
  await accounts.deliver('a4', GROUP, long, '', ['6281111111111', '64210000001']);
  assert.ok(sock.sent.length >= 2);
  assert.deepEqual(sock.sent[0].content.mentions, ['6281111111111@s.whatsapp.net']);
  const last = sock.sent[sock.sent.length - 1].content;
  assert.match(last.text, /cc @55501$/);
  assert.deepEqual(last.mentions, ['55501@lid']);
});

test('deliver: groups the owner did not tick are refused; plain sends unchanged', async () => {
  const sock = fakeSock({ participants: MEMBERS });
  const { accounts } = setup('a5', sock);
  await assert.rejects(accounts.deliver('a5', OTHER, 'x'), /groups the owner ticked/);
  await accounts.deliver('a5', GROUP, 'No tags');
  assert.deepEqual(sock.sent[0].content, { text: 'No tags' });
  assert.equal(sock.metaCalls, 0);
});

test('send: uses the account socket that is live now', async () => {
  const old = fakeSock();
  const now = fakeSock();
  const { account } = setup('a6', now);
  await account.send(old, '6281111111111@s.whatsapp.net', 'late reply');
  assert.equal(old.sent.length, 0);
  assert.equal(now.sent[0].content.text, 'late reply');
});

test('notifyOwner without an agent id falls back to a linked number', async () => {
  const sock = fakeSock();
  const { accounts } = setup('a7', sock);
  await accounts.notifyOwner('', 'hello owner');
  assert.equal(sock.sent[0].chat, '6280000000001@s.whatsapp.net');
  assert.equal(sock.sent[0].content.text, 'hello owner');
});

test('groupMembers: ticked groups only, monitor-only numbers skipped', async () => {
  const sock = fakeSock({ participants: MEMBERS });
  const { accounts, account } = setup('a8', sock);
  assert.equal(await accounts.groupMembers(OTHER), null);
  assert.equal(sock.metaCalls, 0);
  const members = await accounts.groupMembers(GROUP);
  assert.deepEqual(members.map((m) => m.number).sort(), ['6281111111111', '64210000001']);
  account.settings.mode = 'monitor';
  accounts.groupMetaCache.clear();
  assert.equal(await accounts.groupMembers(GROUP), null);
  assert.equal(sock.metaCalls, 1);
});

test('start: concurrent calls share one open', async () => {
  const { account } = setup('a9', fakeSock());
  let opens = 0;
  account.open = async () => { opens += 1; await new Promise((r) => setTimeout(r, 20)); };
  await Promise.all([account.start(), account.start()]);
  assert.equal(opens, 1);
  await account.start();
  assert.equal(opens, 2);
});

test('link: a double click opens one socket', async () => {
  const accounts = new Accounts();
  const account = accounts.get('a10', true);
  let opens = 0;
  account.open = async () => { opens += 1; await new Promise((r) => setTimeout(r, 20)); account.sock = fakeSock(); account.status = 'qr'; };
  await Promise.all([accounts.link('a10'), accounts.link('a10')]);
  assert.equal(opens, 1);
  await accounts.link('a10');
  assert.equal(opens, 1);
});

test('groupRole: owner numbers and LRMAGENT_MANAGEMENT_NUMBERS, nobody else', () => {
  const { account } = setup('a11', fakeSock(), { ownerNumbers: ['6281111111111'] });
  const key = (participant, participantAlt) => ({ remoteJid: GROUP, participant, participantAlt });
  assert.equal(account.groupRole(key('6281111111111@s.whatsapp.net')), 'owner');
  assert.equal(account.groupRole(key('777@lid', '6283333333333@s.whatsapp.net')), 'management');
  assert.equal(account.groupRole(key('6281244445555@s.whatsapp.net')), 'management');
  assert.equal(account.groupRole(key('6289999999999@s.whatsapp.net')), '');
  assert.equal(account.groupRole(key('888@lid')), '');
});

test('a Lorium group message from the owner is journaled with role owner, no number', async () => {
  const sock = fakeSock();
  const { account } = setup('default', sock, { ownerNumbers: ['6281111111111'] });
  const msg = (id, participant, text) => ({ key: { id, remoteJid: GROUP, participant, fromMe: false }, pushName: 'Reyner', message: { conversation: text } });
  await account.handle(sock, msg('o1', '6281111111111@s.whatsapp.net', 'Ratih K hangus'));
  await account.handle(sock, msg('o2', '6289999999999@s.whatsapp.net', 'batal Ratih ya'));
  await new Promise((r) => setTimeout(r, 30));
  const row = (await journal.read(Date.now() - 60_000)).find((g) => g.jid === GROUP);
  const mine = row.entries.filter((e) => ['Ratih K hangus', 'batal Ratih ya'].includes(e.text));
  assert.deepEqual(mine.map((e) => e.role), ['owner', undefined]);
  assert.ok(!JSON.stringify(row).includes('6281111111111'));
});

test('isOwnerChat: a group counts as the owner\'s only while the agent answers the owner\'s own request', async () => {
  const sock = fakeSock();
  const { accounts, account } = setup('default', sock, { ownerNumbers: ['64210000001'] });
  const msg = (id, participant, participantAlt) => ({ key: { id, remoteJid: GROUP, participant, participantAlt, fromMe: false }, pushName: 'x', message: { conversation: 'hi' } });
  // A message arriving in the group, even the owner's, grants nothing by itself.
  account.enqueue(sock, msg('g1', '55501@lid', '64210000001@s.whatsapp.net'));
  assert.equal(accounts.isOwnerChat('default', GROUP, true), false);
  account.groupInFlight.set(GROUP, { owner: false, at: Date.now() });
  assert.equal(accounts.isOwnerChat('default', GROUP, true), false);
  account.groupInFlight.set(GROUP, { owner: true, at: Date.now() });
  assert.equal(accounts.isOwnerChat('default', GROUP, true), true);
  assert.equal(accounts.isOwnerChat('default', GROUP), false);
  account.groupInFlight.get(GROUP).at -= 31 * 60_000;
  assert.equal(accounts.isOwnerChat('default', GROUP, true), false);
});

test('downloadMedia: only a WhatsApp path, never the sender\'s url, and a streamed size cap', async () => {
  const { downloadMedia } = await import('../src/accounts.js');
  const calls = [];
  const fake = async (part, kind, opts) => { calls.push({ part, opts }); return (async function* () { yield Buffer.alloc(10); })(); };
  const key = Buffer.alloc(32);
  await assert.rejects(downloadMedia({ mediaKey: key, url: 'http://cowagent:9899/x' }, 'image', fake), /WhatsApp path/);
  await assert.rejects(downloadMedia({ mediaKey: key, directPath: '//evil.example/x' }, 'image', fake), /WhatsApp path/);
  await assert.rejects(downloadMedia({ mediaKey: key, directPath: '.evil.example/x' }, 'image', fake), /WhatsApp path/);
  const ok = await downloadMedia({ mediaKey: key, directPath: '/v/t62.7118-24/1.enc?ccb=11-4&oh=a&_nc_sid=5e03e0', url: 'http://cowagent/x' }, 'image', fake);
  assert.equal(ok.length, 10);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].part.url, undefined);
  assert.equal(calls[0].opts.host, 'mmg.whatsapp.net');
  const huge = async () => (async function* () { for (;;) yield Buffer.alloc(1024 * 1024); })();
  await assert.rejects(downloadMedia({ mediaKey: key, directPath: '/v/x.enc' }, 'image', huge), /too large/);
});
