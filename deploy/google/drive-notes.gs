// LRMagent → Google Drive: writes Lorium's notes into the "AI" folder of HR Group.
// Deploy as a web app from the account that owns the folder: Execute as "Me", access "Anyone".
// Set the script property SECRET (Project Settings → Script properties) to the same value as the
// GitHub secret LRMAGENT_DRIVE_SECRET. It only creates or rewrites text files inside FOLDER_ID.
const FOLDER_ID = '18ZtqKQ3WzE_OXoZsr3ZXnAfvulbb3zzC';

function doPost(e) {
  let body;
  try { body = JSON.parse(e.postData.contents); } catch (err) { return reply({ ok: false, error: 'bad request' }); }
  const secret = PropertiesService.getScriptProperties().getProperty('SECRET');
  if (!secret || body.secret !== secret) return reply({ ok: false, error: 'forbidden' });
  if (body.action !== 'write') return reply({ ok: false, error: 'unknown action' });
  const folder = DriveApp.getFolderById(FOLDER_ID);
  const name = String(body.name || '').slice(0, 200);
  const content = String(body.content || '');
  let file = null;
  if (body.fileId) {
    try { file = DriveApp.getFileById(body.fileId); } catch (err) { file = null; }
    if (file && !inFolder(file, folder)) return reply({ ok: false, error: 'not in the folder' });
  }
  if (file) file.setContent(content);
  else file = folder.createFile(name, content, MimeType.PLAIN_TEXT);
  return reply({ ok: true, fileId: file.getId(), url: file.getUrl() });
}

function inFolder(file, folder) {
  const parents = file.getParents();
  while (parents.hasNext()) if (parents.next().getId() === folder.getId()) return true;
  return false;
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

// Claude's reviews → LRMagent within about a minute.
// A time trigger lists AI/Approvals/Claude for files changed since the last run and, for each file with a
// PERTANYAAN_ADMIN_WA or INFO_KE_GRUP_WA, calls LRMagent's /api/lorium/approval-message. LRMagent reads the
// file again from Drive itself and sends the text to the branch admin group; the posted text is only a hint.
// Script properties: LRM_WEBHOOK_URL (https://agent.hasseedev.com/api/lorium/approval-message) and
// LRM_WEBHOOK_TOKEN (the GitHub secret LRMAGENT_APPROVAL_WEBHOOK_TOKEN). Run install() once, uninstall() to stop.
//
// Claude file format, one "<KODE> - claude[ - vN]" text file or Google Doc per code (fields LRMagent reads):
//   KODE, CABANG (optional), VERSI_FILE_LORIUM, REKOMENDASI_CLAUDE, SETUJU_DENGAN_LORIUM, TEMUAN,
//   PERTANYAAN_ADMIN_WA (a question for the branch admin group; the case waits for the answer),
//   INFO_KE_GRUP_WA (a note for the branch admin group; sent once, the case does not change),
//   RINGKASAN_UNTUK_REYNER, DITINJAU. A field runs over several lines until the next field line.
const CLAUDE_FOLDER_ID = '1XsqQNUgLuAwgEeaHqQ266cE4Ockbg336';
const CLAUDE_HANDLER = 'checkClaudeFiles';
const CLAUDE_NAME = /^\s*(A\d{1,4})\s*-\s*claude(?:\s*-\s*v\s*(\d+))?\s*(?:\.(?:txt|md))?\s*$/i;
const CLAUDE_KEYS = {
  KODE: 'kode', CABANG: 'cabang', VERSI_FILE_LORIUM: 'versi', REKOMENDASI_CLAUDE: 'rec', SETUJU_DENGAN_LORIUM: 'agree',
  TEMUAN: 'findings', PERTANYAAN_ADMIN_WA: 'tanya', INFO_KE_GRUP_WA: 'info', RINGKASAN_UNTUK_REYNER: 'summary', DITINJAU: 'reviewedAt',
};
const CLAUDE_MULTI = ['findings', 'tanya', 'info'];
const CLAUDE_EMPTY = /^[\s\-.()]*(kosong|tidak ada|tdk ada|none|n\/?a|nihil)?[\s\-.()]*$/i;
var RUN_EVERY_MINUTES = 2;  // the trigger fires every minute (Apps Script has no 2-minute option); work is done every 2
const MAX_ATTEMPTS = 5;
const OVERLAP_MS = 2 * 60 * 1000;      // re-list a little before the last run: Drive search can lag
const KEEP_MS = 45 * 24 * 3600 * 1000;  // forget files not touched for 45 days
const FILE_PREFIX = 'claude:';          // script property per file: {m: sent version, p: pending version, n: tries}

function install() {
  uninstall();
  // Apps Script offers 1, 5, 10, 15 or 30 minutes; the handler skips odd minutes, so it works every 2.
  ScriptApp.newTrigger(CLAUDE_HANDLER).timeBased().everyMinutes(1).create();
  const props = PropertiesService.getScriptProperties();
  if (!props.getProperty('lastCheck')) props.setProperty('lastCheck', String(Date.now()));
  if (!props.getProperty('LRM_WEBHOOK_URL') || !props.getProperty('LRM_WEBHOOK_TOKEN')) {
    console.warn('Set LRM_WEBHOOK_URL and LRM_WEBHOOK_TOKEN in Script properties, or nothing is sent.');
  }
}

function uninstall() {
  for (const t of ScriptApp.getProjectTriggers()) {
    if (t.getHandlerFunction() === CLAUDE_HANDLER) ScriptApp.deleteTrigger(t);
  }
}

// The fields of a Claude file, read like LRMagent's parse_claude: Drive's markdown escapes ("VERSI\_FILE"),
// bold markers and trailing spaces are tolerated; lines outside a known field are dropped.
function parseClaude(text) {
  const clean = String(text || '').replace(/\\([\\`*_{}\[\]()#+\-.!|>~])/g, '$1').replace(/\r/g, '');
  const raw = {};
  let key = null;
  for (const line of clean.split('\n')) {
    const m = /^[\s*_#>]*([A-Za-z][A-Za-z_ ]{2,30}?)[\s*_]*:[\s*_]*(.*)$/.exec(line);
    const name = m ? m[1].trim().replace(/[\s_]+/g, '_').toUpperCase() : '';
    if (CLAUDE_KEYS[name]) {
      key = CLAUDE_KEYS[name];
      raw[key] = [m[2].trim().replace(/^[*_]+|[*_]+$/g, '').trim()];
    } else if (CLAUDE_MULTI.indexOf(key) >= 0) {
      raw[key].push(line.trim());
    }
  }
  const out = {};
  for (const k of Object.keys(raw)) {
    const value = CLAUDE_MULTI.indexOf(k) >= 0 ? raw[k].join('\n').trim() : raw[k][0];
    out[k] = CLAUDE_EMPTY.test(value) ? '' : value;
  }
  out.kode = (out.kode || '').replace(/^[\s.]+|[\s.]+$/g, '').toUpperCase();
  out.versi = ((out.versi || '').split(/\s+/)[0] || '').replace(/^[`'".,]+|[`'".,]+$/g, '').toLowerCase();
  return out;
}

function readClaudeText(file) {
  if (file.getMimeType() === 'application/vnd.google-apps.document') {
    const url = 'https://www.googleapis.com/drive/v3/files/' + encodeURIComponent(file.getId()) + '/export?mimeType=text%2Fplain';
    return UrlFetchApp.fetch(url, { headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() } }).getContentText('UTF-8');
  }
  return file.getBlob().getDataAsString('UTF-8');
}

// The trigger: one folder search per run, then only the changed files (and earlier failures) are read.
function checkClaudeFiles() {
  if (RUN_EVERY_MINUTES > 1 && new Date().getMinutes() % RUN_EVERY_MINUTES) return;  // keeps daily trigger time well under 90 minutes
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return;  // the previous run is still going
  try {
    const props = PropertiesService.getScriptProperties();
    const all = props.getProperties();
    const url = all.LRM_WEBHOOK_URL;
    const token = all.LRM_WEBHOOK_TOKEN;
    if (!url || !token) return;
    const started = Date.now();
    const since = new Date(Number(all.lastCheck || started - 5 * 60 * 1000) - OVERLAP_MS);
    const candidates = {};
    const query = "modifiedDate > '" + since.toISOString().replace(/\.\d{3}Z$/, 'Z') + "' and trashed = false";
    const found = DriveApp.getFolderById(CLAUDE_FOLDER_ID).searchFiles(query);
    while (found.hasNext()) {
      const f = found.next();
      candidates[f.getId()] = f;
    }
    for (const key of Object.keys(all)) {
      if (key.indexOf(FILE_PREFIX) !== 0) continue;
      const id = key.slice(FILE_PREFIX.length);
      const st = JSON.parse(all[key]);
      if (Date.now() - Math.max(st.m || 0, st.p || 0) > KEEP_MS) { props.deleteProperty(key); continue; }
      if (st.p && st.p !== st.m && st.n < MAX_ATTEMPTS && !candidates[id]) {
        try { candidates[id] = DriveApp.getFileById(id); } catch (err) { props.deleteProperty(key); }
      }
    }
    for (const id of Object.keys(candidates)) processClaudeFile(candidates[id], props, url, token);
    props.setProperty('lastCheck', String(started));
  } finally {
    lock.releaseLock();
  }
}

function processClaudeFile(file, props, url, token) {
  const name = file.getName();
  const named = CLAUDE_NAME.exec(name);
  if (!named) return;
  const key = FILE_PREFIX + file.getId();
  const modified = file.getLastUpdated().getTime();
  const saved = props.getProperty(key);
  const st = saved ? JSON.parse(saved) : { m: 0, p: 0, n: 0 };
  if (st.m === modified) return;
  if (st.p !== modified) { st.p = modified; st.n = 0; }
  if (st.n >= MAX_ATTEMPTS) return;
  let kode = named[1].toUpperCase();
  let failure = '';
  try {
    const fields = parseClaude(readClaudeText(file));
    const jenis = fields.tanya ? 'tanya' : fields.info ? 'info' : '';
    if (!jenis) {
      props.setProperty(key, JSON.stringify({ m: modified, p: 0, n: 0 }));
      return;
    }
    kode = fields.kode || kode;
    const body = {
      kode: kode, cabang: fields.cabang || '', jenis: jenis, teks: fields[jenis], fileId: file.getId(), fileName: name,
      versiFileLorium: fields.versi || '', modifiedTime: new Date(modified).toISOString(),
    };
    const res = UrlFetchApp.fetch(url, {
      method: 'post', contentType: 'application/json', payload: JSON.stringify(body),
      headers: { 'X-LRM-Token': token }, muteHttpExceptions: true,
    });
    const status = res.getResponseCode();
    if (status < 200 || status >= 300) failure = 'HTTP ' + status + ' ' + String(res.getContentText() || '').slice(0, 120);
  } catch (err) {
    failure = String((err && err.message) || err).slice(0, 160) || 'unknown error';
  }
  if (!failure) {
    props.setProperty(key, JSON.stringify({ m: modified, p: 0, n: 0 }));
    return;
  }
  st.n += 1;
  props.setProperty(key, JSON.stringify(st));
  if (st.n >= MAX_ATTEMPTS) {
    MailApp.sendEmail(Session.getEffectiveUser().getEmail(), 'LRMagent: pesan Claude ' + kode + ' tidak terkirim',
      'File "' + name + '" (' + kode + ') tidak sampai ke LRMagent setelah ' + MAX_ATTEMPTS + ' percobaan.\n' +
      'Terakhir: ' + failure + '\n\n' +
      'Versi file ini tidak dicoba lagi lewat Apps Script. LRMagent tetap membaca folder Claude tiap 5 menit.');
  }
}
