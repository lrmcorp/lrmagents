import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs/promises';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { Readable } from 'node:stream';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { DAY_MS, MAX_FILE_BYTES, MAX_FILES, Safe } from '../src/safe.js';

const auth = (s) => crypto.createHash('sha256').update(s).digest('hex');
const base = { salt: 'c2FsdHNhbHRzYWx0c2FsdA==', iter: 600000, iv: 'aXZpdml2aXZpdml2', ct: 'bG9ja2VkYnl0ZXM=' };
const sealed = (text) => ({ iv: 'aXZpdml2aXZpdml2', ct: Buffer.from(text).toString('base64') });
const bytes = (n, fill = 7) => Buffer.alloc(n, fill);
const put = (safe, opts, body) => safe.putFile({ meta: sealed('name'), length: body.length, ...opts }, Readable.from([body]));

async function make() {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'safe-files-'));
  let now = Date.UTC(2026, 0, 1);
  const sent = [];
  const safe = await new Safe({ dir, now: () => now, notifyOwner: async () => {}, deliver: async (m) => sent.push(m), ownerPhone: () => '6281200000000', log: { error() {} } }).load();
  await safe.save({ ...base, auth: auth('p'), armed: true, recipient: { name: 'Sarah', phone: '628110000000' } }, 'https://agent.example');
  await safe.setFileKey(auth('p'), sealed('file key'));
  return { safe, dir, sent, tick: (ms) => { now += ms; } };
}

test('files: every change needs the passphrase key; reading the locked bytes too', async () => {
  const { safe } = await make();
  await assert.rejects(put(safe, { auth: auth('wrong') }, bytes(100)), /Wrong passphrase/);
  await assert.rejects(safe.setFileKey(auth('wrong'), sealed('k')), /Wrong passphrase/);
  const { files } = await put(safe, { auth: auth('p') }, bytes(100));
  const id = files[0].id;
  await assert.rejects(put(safe, { auth: auth('wrong'), id }, bytes(50)), /Wrong passphrase/);
  await assert.rejects(safe.renameFile(auth('wrong'), id, sealed('new')), /Wrong passphrase/);
  await assert.rejects(safe.deleteFile(auth('wrong'), id), /Wrong passphrase/);
  assert.throws(() => safe.ownerFile(auth('wrong'), id), /Wrong passphrase/);
  assert.throws(() => safe.ownerFile(undefined, id), /Wrong passphrase/);
  // The same throttle as the notes: after 10 wrong tries even the right key waits.
  for (let i = 0; i < 10; i++) try { safe.ownerFile(auth(`g${i}`), id); } catch { /* counted */ }
  await assert.rejects(safe.deleteFile(auth('p'), id), /Too many/);
});

test('files: stored one per opaque id under files/, rename, replace and delete', async () => {
  const { safe, dir } = await make();
  const a = (await put(safe, { auth: auth('p') }, bytes(100, 1))).files[0];
  const b = (await put(safe, { auth: auth('p') }, bytes(200, 2))).files[1];
  assert.match(a.id, /^[0-9a-f]{32}$/);
  assert.notEqual(a.id, b.id);
  assert.deepEqual((await fs.readdir(path.join(dir, 'files'))).sort(), [a.id, b.id].sort());
  assert.deepEqual(await fs.readFile(safe.ownerFile(auth('p'), a.id).path), bytes(100, 1));
  const vault = await fs.readFile(path.join(dir, 'vault.json'), 'utf8');
  assert.equal(JSON.parse(vault).files.length, 2);

  await safe.renameFile(auth('p'), a.id, sealed('renamed'));
  assert.equal(safe.open(auth('p')).files[0].meta.ct, sealed('renamed').ct);

  const replaced = (await put(safe, { auth: auth('p'), id: a.id, meta: sealed('v2') }, bytes(300, 3))).files[0];
  assert.equal(replaced.id, a.id);
  assert.equal(replaced.size, 300);
  assert.deepEqual(await fs.readFile(safe.ownerFile(auth('p'), a.id).path), bytes(300, 3));

  await safe.deleteFile(auth('p'), a.id);
  assert.deepEqual(safe.open(auth('p')).files.map((f) => f.id), [b.id]);
  assert.deepEqual(await fs.readdir(path.join(dir, 'files')), [b.id]);
});

test('files: no path tricks, unknown ids refused', async () => {
  const { safe } = await make();
  await put(safe, { auth: auth('p') }, bytes(100));
  for (const id of ['../vault.json', '..%2Fvault.json', 'vault.json', '/etc/passwd', 'A'.repeat(32), '0'.repeat(32), '', null, ['x']]) {
    assert.throws(() => safe.ownerFile(auth('p'), id), /no longer in the vault/, String(id));
    await assert.rejects(safe.renameFile(auth('p'), id, sealed('x')), /no longer in the vault/);
    if (id) await assert.rejects(put(safe, { auth: auth('p'), id }, bytes(40)), /no longer in the vault/);
  }
  assert.equal(safe.open(auth('p')).files.length, 1);
});

test('files: 25 MB per file, 300 MB in all, 200 files; refused before the bytes are read', async () => {
  const { safe } = await make();
  const never = new Readable({ read() { throw new Error('body read'); } });
  await assert.rejects(safe.putFile({ auth: auth('p'), meta: sealed('n'), length: MAX_FILE_BYTES + 1 }, never), /up to 25 MB/);
  await assert.rejects(safe.putFile({ auth: auth('p'), meta: sealed('n'), length: undefined }, never), /missing file size/);
  await assert.rejects(safe.putFile({ auth: auth('p'), meta: null, length: 100 }, never), /missing file details/);
  // A body longer than announced is cut off and nothing is kept.
  await assert.rejects(safe.putFile({ auth: auth('p'), meta: sealed('n'), length: 100 }, Readable.from([bytes(150)])), /larger than announced/);
  await assert.rejects(safe.putFile({ auth: auth('p'), meta: sealed('n'), length: 100 }, Readable.from([bytes(50)])), /cut off/);
  assert.equal(safe.open(auth('p')).files.length, 0);
  assert.deepEqual(await fs.readdir(safe.filesDir), [], 'no temporary files left');

  // Pretend 290 MB are stored (sizes as the server knows them).
  const { files } = await put(safe, { auth: auth('p') }, bytes(100));
  safe.state.files[0].size = 290 * 1024 * 1024;
  await assert.rejects(safe.putFile({ auth: auth('p'), meta: sealed('n'), length: 11 * 1024 * 1024 }, never), /up to 300 MB/);
  // Replacing the big one with a smaller one is fine: its own size no longer counts.
  await put(safe, { auth: auth('p'), id: files[0].id }, bytes(100));

  while (safe.state.files.length < MAX_FILES) safe.state.files.push({ id: crypto.randomBytes(16).toString('hex'), size: 1, at: 0, updatedAt: 0, meta: sealed('x') });
  await assert.rejects(safe.putFile({ auth: auth('p'), meta: sealed('n'), length: 100 }, never), /up to 200 files/);
});

test('files: a broken replace keeps the old content', async () => {
  const { safe } = await make();
  const { files } = await put(safe, { auth: auth('p') }, bytes(100, 1));
  const broken = new Readable({ read() { this.destroy(new Error('connection lost')); } });
  await assert.rejects(safe.putFile({ auth: auth('p'), id: files[0].id, meta: sealed('n'), length: 100 }, broken));
  assert.deepEqual(await fs.readFile(safe.ownerFile(auth('p'), files[0].id).path), bytes(100, 1));
  assert.deepEqual(await fs.readdir(safe.filesDir), [files[0].id]);
});

test('files: a new passphrase must carry the re-locked file key', async () => {
  const { safe } = await make();
  const change = { ...base, auth: auth('p'), newAuth: auth('q'), salt: 'bmV3c2FsdG5ld3NhbHQ=', recipient: { name: 'Sarah', phone: '628110000000' } };
  await assert.rejects(safe.save(change), /new passphrase too/);
  await safe.save({ ...change, fileKey: sealed('file key, new lock') });
  assert.equal(safe.open(auth('q')).fileKey.ct, sealed('file key, new lock').ct);
  await assert.rejects(safe.setFileKey(auth('q'), sealed('other')), /changed in another window/);
});

test('files: deleting the vault deletes its files', async () => {
  const { safe, dir } = await make();
  await put(safe, { auth: auth('p') }, bytes(100));
  await put(safe, { auth: auth('p') }, bytes(100));
  await safe.remove(auth('p'));
  await assert.rejects(fs.stat(path.join(dir, 'files')), /ENOENT/);
  await assert.rejects(fs.stat(path.join(dir, 'vault.json')), /ENOENT/);
});

test('files: once sent, and with a test link, only the link holder gets the locked files', async () => {
  const { safe, sent, tick } = await make();
  const { files } = await put(safe, { auth: auth('p') }, bytes(100, 9));
  const id = files[0].id;
  // Test link: to the owner, with the file list and where to fetch them.
  await safe.test(auth('p'), (d) => JSON.stringify(d));
  const testToken = sent[0].text.match(/open\/([A-Za-z0-9_-]+)/)[1];
  const doc = JSON.parse(sent[0].document.toString());
  assert.equal(doc.files[0].id, id);
  assert.equal(doc.fileKey.ct, sealed('file key').ct);
  assert.equal(doc.filesUrl, `https://agent.example/whatsapp/safe/open/${testToken}/files/`);
  assert.equal(safe.released(testToken).filesUrl, `/whatsapp/safe/open/${testToken}/files/`);
  assert.deepEqual(await fs.readFile(safe.releasedFile(testToken, id).path), bytes(100, 9));
  assert.equal(safe.releasedFile('x'.repeat(testToken.length), id), null);
  assert.equal(safe.releasedFile(testToken, '../vault.json'), null);
  tick(25 * 3_600_000);
  assert.equal(safe.releasedFile(testToken, id), null, 'test link expired');

  // Sent for real after 7 silent days.
  for (let i = 0; i < 4; i++) { tick(2 * DAY_MS); await safe.tick((d) => JSON.stringify(d)); }
  const real = sent.find((m) => m.phone === '628110000000');
  const token = real.text.match(/open\/([A-Za-z0-9_-]+)/)[1];
  assert.equal(JSON.parse(real.document.toString()).files.length, 1);
  assert.ok(safe.releasedFile(token, id));
  assert.equal(safe.releasedFile(token, crypto.randomBytes(16).toString('hex')), null);
});

// The HTTP routes, on a real gateway process with a stand-in console that says "signed in".
test('files over HTTP: same-site only, passphrase key required, the open link needs its token', async (t) => {
  const consoleSrv = http.createServer((req, res) => res.end(JSON.stringify({ authenticated: true, agents: [] })));
  await new Promise((r) => consoleSrv.listen(0, '127.0.0.1', r));
  const dataDir = await fs.mkdtemp(path.join(os.tmpdir(), 'gw-'));
  const port = 20000 + Math.floor(Math.random() * 20000);
  const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
  const gw = spawn(process.execPath, ['src/server.js'], { cwd: root, stdio: 'ignore',
    env: { ...process.env, PORT: String(port), DATA_DIR: dataDir, MEDIA_DIR: path.join(dataDir, 'media'), COWAGENT_URL: `http://127.0.0.1:${consoleSrv.address().port}`, CADDY_HOST: 'localhost' } });
  t.after(() => { gw.kill(); consoleSrv.close(); });
  const at = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 100; i++) { try { await fetch(`${at}/whatsapp/health`); break; } catch { await new Promise((r) => setTimeout(r, 100)); } }
  const json = (op, body, headers = {}) => fetch(`${at}/whatsapp/safe/api/${op}`, { method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(body) });
  const upload = (body, headers) => fetch(`${at}/whatsapp/safe/api/file-put`, { method: 'POST', body, headers: { 'Content-Type': 'application/octet-stream', ...headers } });
  const meta = Buffer.from(JSON.stringify(sealed('name'))).toString('base64');

  assert.equal((await json('save', { ...base, auth: auth('p') })).status, 200);
  assert.equal((await json('file-key', { auth: auth('p'), fileKey: sealed('k') })).status, 200);
  // No custom header / wrong type / other site: refused before anything is read.
  assert.equal((await upload(bytes(100), { 'X-Vault-Meta': meta })).status, 403);
  assert.equal((await fetch(`${at}/whatsapp/safe/api/file-put`, { method: 'POST', body: bytes(100), headers: { 'Content-Type': 'text/plain', 'X-Vault-Auth': auth('p'), 'X-Vault-Meta': meta } })).status, 403);
  assert.equal((await upload(bytes(100), { 'X-Vault-Auth': auth('p'), 'X-Vault-Meta': meta, Origin: 'https://evil.example' })).status, 403);
  assert.equal((await upload(bytes(100), { 'X-Vault-Auth': auth('wrong'), 'X-Vault-Meta': meta })).status, 403);

  const ok = await upload(bytes(100, 5), { 'X-Vault-Auth': auth('p'), 'X-Vault-Meta': meta });
  assert.equal(ok.status, 200);
  const id = (await ok.json()).files[0].id;
  assert.equal((await json('file-get', { auth: auth('wrong'), id })).status, 403);
  const got = await json('file-get', { auth: auth('p'), id });
  assert.equal(got.headers.get('content-type'), 'application/octet-stream');
  assert.deepEqual(Buffer.from(await got.arrayBuffer()), bytes(100, 5));
  assert.equal((await json('file-get', { auth: auth('p'), id: '../vault.json' })).status, 404);
  assert.equal((await json('file-rename', { auth: auth('p'), id, meta: sealed('new') }, { Origin: 'https://evil.example' })).status, 403);
  assert.equal((await json('file-rename', { auth: auth('p'), id, meta: sealed('new') })).status, 200);

  // The sent link's file route: nothing without a live token.
  assert.equal((await fetch(`${at}/whatsapp/safe/open/${'a'.repeat(32)}/files/${id}`)).status, 404);
  assert.equal((await fetch(`${at}/whatsapp/safe/open/${'a'.repeat(32)}/files/..%2F..%2Fvault.json`)).status, 404);

  assert.equal((await json('file-delete', { auth: auth('wrong'), id })).status, 403);
  assert.equal((await json('file-delete', { auth: auth('p'), id })).status, 200);
  await upload(bytes(100), { 'X-Vault-Auth': auth('p'), 'X-Vault-Meta': meta });
  assert.equal((await json('delete', { auth: auth('p') })).status, 200);
  await assert.rejects(fs.stat(path.join(dataDir, '.private-vault', 'files')), /ENOENT/);
});
