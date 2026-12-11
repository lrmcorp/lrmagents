import { expect } from 'e2e';
import { test } from '@e2e-dev/web';
import { healthy } from '../helpers';

test('WhatsApp page: a contact for one agent, then for every agent', async ({ app, browser }) => {
  await app.open('/whatsapp/#agent=default');
  await expect(browser.locator('#a-name')).toContainText('Lorium');
  await browser.locator('#t-groups').click();
  await expect(browser.locator('#groups')).toBeVisible();
  await browser.locator('#t-contacts').click();
  await expect(browser.locator('#designated')).toBeVisible();
  // Kept to this agent: untick "Every agent".
  await browser.locator('#d-add [name=name]').fill('Budi');
  await browser.locator('#d-add [name=phone]').fill('+62 811 0000 0001');
  await browser.locator('[name=every]').click();
  await browser.locator('#d-add button').click();
  await expect(browser.locator('#d-list')).toContainText('Only this agent');
  await browser.evaluate(() => { location.hash = 'agent=lrm-cfo'; });
  await expect(browser.locator('#d-list')).toContainText('None yet');
  // Opened to every agent from Lorium's list.
  await browser.evaluate(() => { location.hash = 'agent=default'; });
  await browser.locator('[data-scope="contact"]').click();
  await browser.locator('#scope-form [value=all]').click();
  await browser.locator('#scope-form button[type=submit]').click();
  await browser.evaluate(() => { location.hash = 'agent=lrm-cfo'; });
  await expect(browser.locator('#d-list')).toContainText('Budi');
  await expect(browser.locator('#d-list')).toContainText('Every agent');
  // Removed everywhere: from CFO, then from Lorium.
  await browser.evaluate(() => { window.confirm = () => true; });
  await browser.locator('[data-dremove="6281100000001"]').click();
  await expect(browser.locator('#d-list')).toContainText('None yet');
  await browser.evaluate(() => { location.hash = 'agent=default'; });
  await browser.locator('[data-dremove="6281100000001"]').click();
  await expect(browser.locator('#d-list')).toContainText('None yet');
  await healthy(browser);
});

test('WhatsApp page: an agent\'s settings open and close', async ({ app, browser }) => {
  await app.open('/whatsapp/');
  await browser.locator('#a-settings').click();
  await expect(browser.locator('#set-dlg')).toBeVisible();
  await browser.locator('#set-form [value=monitor]').click();
  await expect(browser.locator('#set-form [name=dmPolicy]')).toBeHidden();
  await browser.locator('#set-cancel').click();
  await expect(browser.locator('#set-dlg')).toBeHidden();
  await healthy(browser);
});

test('Private vault: create, save, lock and unlock', async ({ app, browser }) => {
  await app.open('/whatsapp/safe/');
  await expect(browser.locator('#create:not([hidden]), #unlock:not([hidden])').first()).toBeVisible();
  if (await browser.locator('#create:not([hidden])').count()) {
    await browser.locator('#c-pass').fill('correct horse battery staple');
    await browser.locator('#c-pass2').fill('correct horse battery staple');
    await browser.locator('#c-go').click();
  } else {
    await browser.locator('#u-pass').fill('correct horse battery staple');
    await browser.locator('#u-go').click();
  }
  await expect(browser.locator('#editor')).toBeVisible({ timeout: 30000 });
  await browser.locator('#notes').fill('Box key in the blue drawer.');
  await browser.locator('#save').click();
  await expect(browser.locator('#saved-note')).toContainText('Saved');
  await browser.locator('#lock').click();
  await browser.locator('#u-pass').fill('correct horse battery staple');
  await browser.locator('#u-go').click();
  await expect(browser.locator('#notes')).toHaveValue('Box key in the blue drawer.', { timeout: 30000 });
  await healthy(browser);
});

test('Private vault: files are added, filtered, renamed, downloaded and deleted', async ({ app, browser }) => {
  await app.open('/whatsapp/safe/');
  await expect(browser.locator('#create:not([hidden]), #unlock:not([hidden])').first()).toBeVisible();
  if (await browser.locator('#create:not([hidden])').count()) {
    await browser.locator('#c-pass').fill('correct horse battery staple');
    await browser.locator('#c-pass2').fill('correct horse battery staple');
    await browser.locator('#c-go').click();
  } else {
    await browser.locator('#u-pass').fill('correct horse battery staple');
    await browser.locator('#u-go').click();
  }
  await expect(browser.locator('#f-list')).toBeVisible({ timeout: 30000 });
  await browser.evaluate(() => { window.confirm = () => true; });
  // Two at once from the picker, one dropped on the box.
  await browser.locator('#f-input').setInputFiles(['tests/fixtures/house-deed.txt', 'tests/fixtures/insurance.txt']);
  await expect(browser.locator('#f-list')).toContainText('insurance.txt', { timeout: 30000 });
  await expect(browser.locator('#f-list')).toContainText('house-deed.txt');
  await browser.evaluate(() => {
    const dt = new DataTransfer();
    dt.items.add(new File(['Where the spare key is.'], 'spare-key.txt', { type: 'text/plain' }));
    document.querySelector('#f-drop')!.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true }));
  });
  await expect(browser.locator('#f-list')).toContainText('spare-key.txt', { timeout: 30000 });

  await browser.locator('#f-filter').fill('deed');
  await expect(browser.locator('#f-list')).not.toContainText('insurance.txt');
  await browser.locator('#f-filter').fill('');

  // Rename with the keyboard: Enter saves.
  await browser.locator('[aria-label="Rename insurance.txt"]').click();
  await browser.locator('.rename input').fill('car insurance.txt');
  await browser.locator('.rename input').press('Enter');
  await expect(browser.locator('#f-list')).toContainText('car insurance.txt');

  // The download is the original text, unlocked in the browser.
  await browser.evaluate(() => {
    const make = URL.createObjectURL;
    URL.createObjectURL = (b: Blob) => { b.text().then((t) => { (window as any).__download = t; }); return make(b); };
  });
  await browser.locator('[aria-label="Download house-deed.txt"]').click();
  await expect.poll(() => browser.evaluate(() => (window as any).__download)).toBe('Deed of the house, scanned.\n');

  // Replace keeps the name and swaps the content.
  await browser.locator('[aria-label="Replace house-deed.txt"]').click();
  await browser.locator('#f-replace').setInputFiles(['tests/fixtures/insurance.txt']);
  await expect(browser.locator('.toast')).toContainText('File replaced', { timeout: 30000 });
  await browser.evaluate(() => { (window as any).__download = undefined; });
  await browser.locator('[aria-label="Download house-deed.txt"]').click();
  await expect.poll(() => browser.evaluate(() => (window as any).__download)).toBe('Insurance policy 2026.\n');

  // Still there after locking and unlocking.
  await browser.locator('#lock').click();
  await browser.locator('#u-pass').fill('correct horse battery staple');
  await browser.locator('#u-go').click();
  await expect(browser.locator('#f-list')).toContainText('car insurance.txt', { timeout: 30000 });
  await healthy(browser);

  for (const name of ['car insurance.txt', 'house-deed.txt', 'spare-key.txt']) {
    await browser.locator(`[aria-label="Delete ${name}"]`).click();
    await expect(browser.locator('#f-list')).not.toContainText(name);
  }
  await expect(browser.locator('#f-list')).toContainText('No files yet');
  await healthy(browser);
});
