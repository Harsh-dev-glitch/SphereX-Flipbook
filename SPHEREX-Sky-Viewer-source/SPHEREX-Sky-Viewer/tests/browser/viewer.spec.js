import { test, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import fs from 'node:fs';
const fixture=()=>JSON.parse(fs.readFileSync('reports/test-fixtures/sequence.json','utf8'));
async function ready(page){await page.goto('/explore');await page.waitForFunction(()=>document.body.dataset.appReady==='true');}
async function intercept(page,count=3){
 const s=fixture();s.frames=s.frames.slice(0,count);s.status=count>1?'ready':count===1?'single_epoch':'no_data';
 await page.route('**/api/sequences',r=>r.fulfill({json:{state:'done',result:s}}));
 await page.route('**/api/frames/*.fits',r=>{const id=r.request().url().split('/').at(-1);r.fulfill({contentType:'application/fits',body:fs.readFileSync('reports/test-fixtures/'+id)});});
 return s;
}
async function load(page){await page.locator('#ra').fill('150.1');await page.locator('#dec').fill('2.2');await page.getByRole('button',{name:'Load SPHEREx images'}).click();}

test('minimal homepage uses actual local image/font and navigates',async({page})=>{
 const errors=[];page.on('pageerror',e=>errors.push(e.message));await page.goto('/');await expect(page.getByRole('heading',{name:'Explore the Sky'})).toBeVisible();
 expect(await page.locator('.brand').evaluate(e=>getComputedStyle(e).fontFamily)).toContain('JetBrains Mono');expect(await page.locator('.landing-image').evaluate(e=>e.naturalWidth)).toBe(2000);
 await expect(page.locator('.landing-footer')).toHaveCount(0);
 expect(await page.locator('.landing-image').evaluate(e=>getComputedStyle(e).transform)).toBe('matrix(-1, 0, 0, 1, 0, 0)');
 expect(await page.locator('.landing-header').evaluate(e=>getComputedStyle(e).transform)).toBe('none');
 await page.evaluate(()=>document.fonts.ready);
 const brand=await page.locator('.landing-header .brand').boundingBox(),copy=await page.locator('.landing-copy').boundingBox(),heading=await page.locator('.landing-copy h1').boundingBox();
 expect(brand.y).toBeLessThan(135);expect(Math.abs(brand.x-heading.x)).toBeLessThan(1);expect(copy.y+copy.height/2).toBeGreaterThan(315);expect(copy.y+copy.height/2).toBeLessThan(495);
 const arrow=await page.locator('.explore-arrow').boundingBox();expect(Math.abs(arrow.width-arrow.height)).toBeLessThan(1);expect(Math.abs(arrow.x-heading.x)).toBeLessThan(1);
 await page.screenshot({path:'reports/home-desktop.png',fullPage:true});await page.getByRole('link',{name:'Enter the SPHEREx Sky Explorer'}).click();await expect(page.locator('#ra')).toBeVisible();expect(errors).toEqual([]);
});
for(const width of [320,390,768,1440])test(`responsive layout ${width}px`,async({page})=>{
 await page.setViewportSize({width,height:850});await page.goto('/');await page.evaluate(()=>document.fonts.ready);
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
 expect(await page.locator('.landing-image').evaluate(e=>e.naturalWidth)).toBe(2000);
 const copy=await page.locator('.landing-copy').boundingBox();expect(copy.x+copy.width).toBeLessThanOrEqual(width);expect(copy.y).toBeGreaterThan(150);
 await page.screenshot({path:`reports/home-${width}.png`,fullPage:true});
 await ready(page);expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
 await page.locator('#advanced>summary').click();expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
 await page.locator('#advanced>summary').click();await page.screenshot({path:`reports/control-room-${width}.png`,fullPage:true});
});
test('all five presets populate coordinates without unnecessary retrieval',async({page})=>{
 await ready(page);expect(await page.locator('#examples option').count()).toBe(6);for(const value of ['barnard','epsilon-indi-b','wise-0855','rw-aur','r-dra']){await page.selectOption('#examples',value);expect(await page.locator('#ra').inputValue()).not.toBe('');expect(await page.locator('#dec').inputValue()).not.toBe('');}expect(await page.locator('#fov').inputValue()).toBe('6');
});
test('invalid coordinates are rejected before archive calls',async({page})=>{
 let calls=0;await page.route('**/api/sequences',r=>{calls++;r.fulfill({json:{}});});await ready(page);await page.locator('#ra').fill('360');await page.locator('#dec').fill('0');await page.locator('#search-button').click();await expect(page.locator('#message')).toContainText('less than 360');expect(calls).toBe(0);
});
test('real Aladin engine renders FITS and playback/step/speed/timeline work on labeled synthetic fixture',async({page})=>{
 const errors=[];page.on('pageerror',e=>errors.push(e.message));await intercept(page);await ready(page);await load(page);await expect(page.locator('#viewer-state')).toBeHidden();
 await expect(page.getByRole('button',{name:'Play time sequence'})).toBeEnabled();await expect(page.locator('#frame-counter')).toHaveText('1 / 3');await expect(page.locator('#sky-viewer canvas').first()).toBeVisible();
 await page.locator('#next').click();await expect(page.locator('#frame-counter')).toHaveText('2 / 3');await page.locator('#previous').click();await expect(page.locator('#frame-counter')).toHaveText('1 / 3');
 await page.selectOption('#speed','2');await page.locator('#play').click();await expect(page.locator('#play-label')).toHaveText('Pause');await expect(page.locator('#frame-counter')).not.toHaveText('1 / 3');await page.locator('#play').click();await expect(page.locator('#play-label')).toHaveText('Play');
 await page.locator('#timeline').fill('2');await expect(page.locator('#frame-counter')).toHaveText('3 / 3');await page.locator('#recenter').click();
 await page.screenshot({path:'reports/synthetic-fixture-aladin.png',fullPage:true});expect(errors).toEqual([]);
});
test('one epoch disables the time player',async({page})=>{await intercept(page,1);await ready(page);await load(page);await expect(page.locator('#viewer-state')).toBeHidden();await expect(page.locator('#play')).toBeDisabled();await expect(page.locator('#timeline')).toBeDisabled();});
test('archive outage is shown as an error and not fake frames',async({page})=>{await page.route('**/api/sequences',r=>r.fulfill({json:{state:'error',error:'IRSA temporarily unavailable'}}));await ready(page);await load(page);await expect(page.locator('#message')).toContainText('temporarily unavailable');await expect(page.locator('#play')).toBeDisabled();});
test('102 channel selection and coordinate-link sharing',async({page})=>{await ready(page);await page.locator('#advanced>summary').click();expect(await page.locator('#channel option').count()).toBe(17);await page.selectOption('#detector','6');expect(await page.locator('#channel option').count()).toBe(17);await page.locator('#ra').fill('133.79512917');await page.locator('#dec').fill('-7.24514722');await page.locator('#share').click();await expect(page.locator('#share-output')).toBeVisible();expect(await page.locator('#share-output').inputValue()).toContain('detector=6');});
test('accessibility check home and empty Control Room',async({page})=>{for(const path of ['/','/explore']){await page.goto(path);if(path==='/explore')await page.waitForFunction(()=>document.body.dataset.appReady==='true');const result=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();expect(result.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)}))).toEqual([]);}});

test('beginner guide has clear steps, graphics and wide-field limits', async ({page}) => {
 await ready(page);
 await page.locator('#quick-guide>summary').click();
 await expect(page.locator('.guide-steps li')).toHaveCount(3);
 await expect(page.locator('#quick-guide')).toContainText('30 arcmin');
 await expect(page.locator('#quick-guide svg')).toBeVisible();
 await page.locator('#advanced>summary').click();
 await expect(page.locator('label').filter({has:page.locator('#fov')})).toContainText('Sky area');
 await expect(page.locator('#fov')).toBeVisible();
 await expect(page.locator('label').filter({has:page.locator('#channel')})).toContainText('Infrared colour');
 await expect(page.locator('#channel')).toBeVisible();
 await expect(page.locator('#gaia')).toBeHidden();
 await expect(page.locator('#wise')).toBeHidden();
 for (const width of [320,390,768,1440]) {
  await page.setViewportSize({width,height:850});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
 }
});
test('above 30 arcmin is explained before starting an archive job',async ({page}) => {
 let calls=0;await page.route('**/api/sequences',r=>{calls++;return r.fulfill({json:{}});});
 await page.goto('/explore?ra=150&dec=2&fov_arcmin=40');
 await page.waitForFunction(()=>document.body.dataset.appReady==='true');
 await expect(page.locator('#message')).toContainText('1 to 30 arcmin');
 expect(calls).toBe(0);
});
