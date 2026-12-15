// What happens in Lorium's groups, for the Drive notes LRMagent writes (lrm_drive_notes.py):
// Lorium's scheduled posts (reports), members' messages and Lorium's answers. Display names only,
// never phone numbers; a message from the owner or management carries role 'owner' / 'management'. One JSON line per entry under DATA_DIR/journal/<group>/<day>.jsonl; days
// older than KEEP_DAYS are removed.
import fs from 'node:fs/promises';
import path from 'node:path';

const KEEP_DAYS = 7;
const PHONE = /\+?\d[\d\s().-]{8,}\d/g;
const ROLES = new Set(['owner', 'management']);

const day = (at) => new Date(at + 7 * 3600_000).toISOString().slice(0, 10); // Jakarta date

export class GroupJournal {
  constructor(dir) {
    this.dir = dir;
    this.seen = new Set();
    this.names = new Map(); // group jid -> subject
  }

  async add(group, entry) {
    if (!group.endsWith('@g.us')) return;
    if (entry.id) {
      if (this.seen.has(entry.id)) return;
      this.seen.add(entry.id);
      if (this.seen.size > 5000) this.seen.delete(this.seen.values().next().value);
    }
    const at = entry.at || Date.now();
    const row = { at, kind: entry.kind, who: String(entry.who || '').replace(PHONE, '').trim().slice(0, 60),
      text: String(entry.text || '').replace(PHONE, '[nomor]').slice(0, 4000) };
    if (entry.quoted) row.quoted = true;
    if (ROLES.has(entry.role)) row.role = entry.role;
    if (!row.text.trim()) return;
    const folder = path.join(this.dir, group.replace(/[^\w.@-]/g, '_'));
    await fs.mkdir(folder, { recursive: true });
    await fs.appendFile(path.join(folder, `${day(at)}.jsonl`), `${JSON.stringify(row)}\n`);
  }

  name(group, subject) { if (subject) this.names.set(group, String(subject).slice(0, 120)); }

  // Entries since `since` (ms), per group: [{ jid, name, entries }].
  async read(since) {
    const out = [];
    let groups = [];
    try { groups = await fs.readdir(this.dir); } catch { return out; }
    const cutoff = day(Date.now() - KEEP_DAYS * 86400_000);
    for (const g of groups) {
      const jid = g;
      const entries = [];
      let files = [];
      try { files = (await fs.readdir(path.join(this.dir, g))).sort(); } catch { continue; }
      for (const f of files) {
        if (f.slice(0, 10) < cutoff) { await fs.rm(path.join(this.dir, g, f), { force: true }); continue; }
        if (f.slice(0, 10) < day(since)) continue;
        const text = await fs.readFile(path.join(this.dir, g, f), 'utf8').catch(() => '');
        for (const line of text.split('\n')) {
          if (!line) continue;
          try { const e = JSON.parse(line); if (e.at >= since) entries.push(e); } catch { /* torn line */ }
        }
      }
      if (entries.length) out.push({ jid, name: this.names.get(jid) || jid, entries });
    }
    return out;
  }
}
