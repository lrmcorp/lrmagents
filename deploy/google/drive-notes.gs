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
