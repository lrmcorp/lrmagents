import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { GroupJournal } from '../src/journal.js';

test('journal keeps names and text, never phone numbers, once per message id', async () => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'journal-'));
  const j = new GroupJournal(dir);
  const g = '120363@g.us';
  j.name(g, 'Daily Dose GG - ADM');
  await j.add(g, { kind: 'report', who: 'Lorium', text: 'Laporan 10:00: 3 komplain' });
  await j.add(g, { id: 'm1', kind: 'member', who: 'Sinta +62 812-3456-7890', text: 'Sudah ditangani, hubungi 081234567890' });
  await j.add(g, { id: 'm1', kind: 'member', who: 'Sinta', text: 'dup' });
  await j.add('6281@s.whatsapp.net', { kind: 'member', who: 'x', text: 'not a group' });
  const [row] = await j.read(Date.now() - 3600_000);
  assert.equal(row.name, 'Daily Dose GG - ADM');
  assert.deepEqual(row.entries.map((e) => [e.kind, e.who, e.text]), [
    ['report', 'Lorium', 'Laporan 10:00: 3 komplain'],
    ['member', 'Sinta', 'Sudah ditangani, hubungi [nomor]'],
  ]);
});

test('journal keeps the owner/management role, drops any other value', async () => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'journal-'));
  const j = new GroupJournal(dir);
  const g = '120364@g.us';
  await j.add(g, { id: 'a', kind: 'member', who: 'Reyner', text: 'Ratih K hangus', role: 'owner' });
  await j.add(g, { id: 'b', kind: 'member', who: 'Budi', text: 'A12 tolak', role: 'management' });
  await j.add(g, { id: 'c', kind: 'member', who: 'Sinta', text: 'batal Ratih ya', role: 'admin' });
  await j.add(g, { id: 'd', kind: 'member', who: 'Sinta', text: 'oke' });
  const [row] = await j.read(Date.now() - 3600_000);
  assert.deepEqual(row.entries.map((e) => e.role), ['owner', 'management', undefined, undefined]);
});
