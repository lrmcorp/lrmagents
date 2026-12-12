// node --test deploy/google/drive-notes.test.mjs
// Loads drive-notes.gs in a vm sandbox with stubbed Apps Script services.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const SOURCE = fs.readFileSync(new URL('./drive-notes.gs', import.meta.url), 'utf8');
const MIN = 60 * 1000;

function sandbox() {
  const props = new Map([['LRM_WEBHOOK_URL', 'https://agent.example/api/lorium/approval-message'], ['LRM_WEBHOOK_TOKEN', 't'.repeat(30)]]);
  const files = new Map();
  const posts = [];
  const mails = [];
  const queries = [];
  const triggers = [];
  const reply = { status: 200, throws: null };
  const file = (f) => ({
    getId: () => f.id, getName: () => f.name, getMimeType: () => f.mime || 'text/plain',
    getLastUpdated: () => new Date(f.modified), getBlob: () => ({ getDataAsString: () => f.text }),
  });
  const ctx = {
    console: { warn() {}, log() {} },
    PropertiesService: { getScriptProperties: () => ({
      getProperties: () => Object.fromEntries(props), getProperty: (k) => (props.has(k) ? props.get(k) : null),
      setProperty: (k, v) => props.set(k, String(v)), deleteProperty: (k) => props.delete(k),
    }) },
    DriveApp: {
      getFolderById: () => ({ searchFiles(q) {
        queries.push(q);
        const since = Date.parse(/modifiedDate > '([^']+)'/.exec(q)[1]);
        const hits = [...files.values()].filter((f) => f.modified > since).map(file);
        return { hasNext: () => hits.length > 0, next: () => hits.shift() };
      } }),
      getFileById: (id) => { if (!files.has(id)) throw new Error('not found'); return file(files.get(id)); },
    },
    UrlFetchApp: { fetch(url, opts) {
      posts.push({ url, opts, body: JSON.parse(opts.payload) });
      if (reply.throws) throw new Error(reply.throws);
      return { getResponseCode: () => reply.status, getContentText: () => (reply.status === 200 ? '{"ok":true}' : 'Bad Gateway') };
    } },
    MailApp: { sendEmail: (to, subject, body) => mails.push({ to, subject, body }) },
    Session: { getEffectiveUser: () => ({ getEmail: () => 'owner@example.com' }) },
    LockService: { getScriptLock: () => ({ tryLock: () => true, releaseLock() {} }) },
    ScriptApp: {
      getOAuthToken: () => 'oauth',
      getProjectTriggers: () => triggers.slice(),
      deleteTrigger: (t) => triggers.splice(triggers.indexOf(t), 1),
      newTrigger: (handler) => ({ timeBased: () => ({ everyMinutes: (n) => ({ create: () => triggers.push({ getHandlerFunction: () => handler, n }) }) }) }),
    },
  };
  vm.createContext(ctx);
  vm.runInContext(SOURCE, ctx);
  vm.runInContext('RUN_EVERY_MINUTES = 1;', ctx);  // the 2-minute pacing follows the wall clock; tests run every call
  const claude = (id, name, text, modified) => files.set(id, { id, name, text, modified });
  return { ctx, props, files, posts, mails, queries, triggers, reply, claude };
}

const review = (code, { tanya = '-', info = null, cabang = '' } = {}) =>
  `KODE: ${code}\n${cabang ? `CABANG: ${cabang}\n` : ''}VERSI\\_FILE\\_LORIUM: ab12cd34\nREKOMENDASI_CLAUDE: TANYA_ADMIN\n`
  + `PERTANYAAN\\_ADMIN\\_WA:\n${tanya}\n${info === null ? '' : `INFO_KE_GRUP_WA: ${info}\n`}RINGKASAN_UNTUK_REYNER: -\n`;

test('parseClaude reads Drive-escaped, multi-line fields like the Python parser', () => {
  const { ctx } = sandbox();
  const out = ctx.parseClaude('**KODE:** a5\nVERSI\\_FILE\\_LORIUM: `AB12cd34`.\nPERTANYAAN\\_ADMIN\\_WA: Mohon cek 1\\. tamu\nbaris dua  \n'
    + 'Catatan: masih pertanyaan\nINFO_KE_GRUP_WA: -\nRINGKASAN_UNTUK_REYNER: ok');
  assert.equal(out.kode, 'A5');
  assert.equal(out.versi, 'ab12cd34');
  assert.equal(out.tanya, 'Mohon cek 1. tamu\nbaris dua\nCatatan: masih pertanyaan');
  assert.equal(out.info, '');
});

test('only files changed since the last run are posted, once', () => {
  const s = sandbox();
  const now = Date.now();
  s.props.set('lastCheck', String(now - MIN));
  s.claude('old', 'A1 - claude', review('A1', { tanya: 'Lama?' }), now - 60 * MIN);
  s.claude('q', 'A2 - claude - v2', review('A2', { tanya: 'Tamu kedua member baru?', cabang: 'Daily Dose SBY' }), now - 10_000);
  s.claude('none', 'A3 - claude', review('A3'), now - 10_000);
  s.claude('other', 'catatan.txt', 'PERTANYAAN_ADMIN_WA: x', now - 10_000);
  s.claude('info', 'A4 - claude', review('A4', { info: 'Kelas pindah ke studio 2.' }), now - 10_000);
  s.ctx.checkClaudeFiles();
  assert.equal(s.queries.length, 1, 'one folder search per run');
  assert.deepEqual(s.posts.map((p) => [p.body.kode, p.body.jenis, p.body.teks]),
    [['A2', 'tanya', 'Tamu kedua member baru?'], ['A4', 'info', 'Kelas pindah ke studio 2.']]);
  const a2 = s.posts[0];
  assert.equal(a2.opts.headers['X-LRM-Token'], 't'.repeat(30));
  assert.equal(a2.opts.muteHttpExceptions, true);
  assert.deepEqual({ ...a2.body, modifiedTime: undefined },
    { kode: 'A2', cabang: 'Daily Dose SBY', jenis: 'tanya', teks: 'Tamu kedua member baru?', fileId: 'q', fileName: 'A2 - claude - v2',
      versiFileLorium: 'ab12cd34', modifiedTime: undefined });
  s.ctx.checkClaudeFiles();
  assert.equal(s.posts.length, 2, 'no repost after success');
  s.files.get('q').modified = Date.now();
  s.ctx.checkClaudeFiles();
  assert.equal(s.posts.length, 3, 'a new file version is posted again');
  assert.equal(s.mails.length, 0);
});

test('a failing post is retried each run, 5 times, then one mail to the owner only', () => {
  const s = sandbox();
  s.props.set('lastCheck', String(Date.now() - MIN));
  s.claude('f', 'A7 - claude', review('A7', { tanya: 'Kenapa?' }), Date.now() - 5000);
  s.reply.status = 502;
  s.ctx.checkClaudeFiles();
  for (let i = 0; i < 7; i += 1) {
    s.props.set('lastCheck', String(Date.now() + 10 * MIN));  // no longer "changed": only the retry list finds it
    s.ctx.checkClaudeFiles();
  }
  assert.equal(s.posts.length, 5);
  assert.equal(s.mails.length, 1);
  assert.equal(s.mails[0].to, 'owner@example.com');
  assert.match(s.mails[0].subject, /A7/);
  assert.match(s.mails[0].body, /HTTP 502/);
  s.reply.status = 200;
  s.files.get('f').modified = Date.now();
  s.props.set('lastCheck', String(Date.now() - MIN));
  s.ctx.checkClaudeFiles();
  assert.equal(s.posts.length, 6, 'a newer version starts again');
  assert.equal(s.mails.length, 1);
});

test('network errors count as failures; a later success marks the version processed', () => {
  const s = sandbox();
  s.props.set('lastCheck', String(Date.now() - MIN));
  s.claude('n', 'A8 - claude', review('A8', { info: 'Catatan.' }), Date.now() - 5000);
  s.reply.throws = 'Address unavailable';
  s.ctx.checkClaudeFiles();
  s.ctx.checkClaudeFiles();
  s.reply.throws = null;
  s.ctx.checkClaudeFiles();
  s.ctx.checkClaudeFiles();
  assert.equal(s.posts.length, 3);
  assert.equal(s.mails.length, 0);
  assert.equal(JSON.parse(s.props.get('claude:n')).m, s.files.get('n').modified);
});

test('nothing is posted without the URL and token properties', () => {
  const s = sandbox();
  s.props.delete('LRM_WEBHOOK_TOKEN');
  s.claude('q', 'A2 - claude', review('A2', { tanya: 'x?' }), Date.now());
  s.ctx.checkClaudeFiles();
  assert.equal(s.posts.length, 0);
});

test('install is idempotent and uninstall removes the trigger', () => {
  const s = sandbox();
  s.ctx.install();
  s.ctx.install();
  assert.equal(s.triggers.length, 1);
  assert.equal(s.triggers[0].getHandlerFunction(), 'checkClaudeFiles');
  assert.equal(s.triggers[0].n, 1);
  assert.ok(s.props.get('lastCheck'));
  s.ctx.uninstall();
  assert.equal(s.triggers.length, 0);
});


test('the work runs on even minutes only (every 2 minutes)', () => {
  const src = SOURCE;
  assert.match(src, /var RUN_EVERY_MINUTES = 2;/);
  assert.match(src, /new Date\(\)\.getMinutes\(\) % RUN_EVERY_MINUTES/);
});
