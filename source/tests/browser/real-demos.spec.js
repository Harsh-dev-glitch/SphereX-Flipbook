import { test, expect } from '@playwright/test';

// Actual prepared NASA IRSA/AWS SPHEREx products, never test fixtures.
// Opt in only on a preview with the genuine demo cache installed.
for (const [target, count] of [['barnard',2],['epsilon-indi-b',4],['wise-0855',4],['rw-aur',2],['r-dra',4]]) {
  test(`genuine SPHEREx demo renders and steps: ${target}`, async ({page}) => {
    test.skip(process.env.SPHEREX_VERIFY_DEMOS !== '1', 'Requires the genuine downloaded demo cache.');
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('/explore');
    await page.waitForFunction(() => document.body.dataset.appReady === 'true');
    await page.selectOption('#examples', target);
    const response = page.waitForResponse(r => r.url().endsWith('/api/sequences') && r.request().method() === 'POST');
    await page.locator('#search-button').click();
    const res = await response;
    expect(res.status()).toBe(200);
    const payload = await res.json();
    expect(payload.state).toBe('done');
    expect(payload.result.demo_target).toBe(target);
    expect(payload.result.frames).toHaveLength(count);
    expect(payload.result.frames.every(f => f.source_url.includes('/ibe/data/spherex/') && !f.is_mosaic && !f.version.includes('synthetic'))).toBe(true);
    await expect(page.locator('#viewer-state')).toBeHidden();
    await expect(page.locator('#play')).toBeEnabled();
    await expect(page.locator('#frame-counter')).toHaveText(`1 / ${count}`);
    const date = await page.locator('#observation-date').textContent();
    await page.locator('#next').click();
    await expect(page.locator('#frame-counter')).toHaveText(`2 / ${count}`);
    await expect(page.locator('#observation-date')).not.toHaveText(date);
    await expect(page.locator('#sky-viewer canvas').first()).toBeVisible();
    await page.screenshot({path:`reports/real-demo-${target}.png`,fullPage:true});
    expect(errors).toEqual([]);
  });
}
