// Build site/ first. With Playwright and Chromium installed:
// node benchmarks/notice_portrait.cjs <base-commit> [site-directory]
// Optional CHROME_PATH, STEP (viewport stride), ROUNDS (per-case repeats).
const { chromium } = require('playwright');
const { execFileSync } = require('node:child_process');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const site = path.resolve(process.argv[3] || 'site');
const stride = Number(process.env.STEP || 20);
const rounds = Number(process.env.ROUNDS || 5);
assert.ok(Number.isInteger(stride) && stride > 0 && Number.isInteger(rounds) && rounds > 0);
const original = execFileSync('git', ['show', process.argv[2] + ':static/reader-layout.js']);
const candidate = readFileSync('static/reader-layout.js');
const median = values => values.sort((a, b) => a - b)[Math.floor(values.length / 2)];

async function load(browser, script, lang, theme, width, slow, image) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  if (slow) {
    const session = await page.context().newCDPSession(page);
    await session.send('Emulation.setCPUThrottlingRate', { rate: slow });
  }
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== 'http://local.test') return route.abort();
    if (url.pathname === '/assets/reader-layout.js') {
      return route.fulfill({ body: script, contentType: 'application/javascript' });
    }
    if (url.pathname.endsWith('/neo-life-expanded.jpg')) {
      if (image === 'drop') return route.abort('connectionreset');
      if (image === 'delay') await new Promise(resolve => setTimeout(resolve, 400));
    }
    const file = path.join(site, url.pathname, url.pathname.endsWith('/') ? 'index.html' : '');
    return route.fulfill({ path: file });
  });
  await page.addInitScript(theme => {
    localStorage.setItem('avwire-theme', theme);
    localStorage.setItem('skytical-8bit-unlocked', 'true');
    const raf = window.requestAnimationFrame;
    const bounds = Element.prototype.getBoundingClientRect;
    let reads = 0;
    Element.prototype.getBoundingClientRect = function () { reads++; return bounds.call(this); };
    window.requestAnimationFrame = callback => {
      if (callback.name !== 'fitPortrait') return raf(callback);
      return raf(() => {
        const start = performance.now(), initial = reads;
        callback();
        window.fitStats = { ms: performance.now() - start, reads: reads - initial };
        if (window.clickStart) raf(() => {
          window.clickMs = performance.now() - window.clickStart;
          window.clickStart = null;
        });
      });
    };
    document.addEventListener('click', event => {
      if (event.target.closest('[data-notice-open]')) {
        window.clickStart = performance.now();
        window.clickMs = null;
      }
    }, true);
  }, theme);
  await page.goto('http://local.test/' + lang);
  await page.evaluate(() => document.fonts.ready);
  assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
  return page;
}

async function portrait(page, width, action) {
  if (action === 'open') {
    await page.locator('[data-notice-open]').click();
    await page.waitForFunction(() => window.clickMs != null);
  } else {
    await page.setViewportSize({ width, height: 900 });
  }
  return page.evaluate(async action => {
    if (action === 'resize') {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }
    const note = document.querySelector('.station-note');
    const nodes = [note, ...note.querySelectorAll('h3,figure,img,figcaption,p')];
    return {
      ...window.fitStats, click: window.clickMs,
      geometry: nodes.map(node => {
        const { x, y, width, height } = node.getBoundingClientRect();
        return [x, y, width, height];
      })
    };
  }, action);
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    console.log(browser.version());
    for (const lang of ['', 'en/']) for (const theme of ['light', 'dark', '8bit']) {
      const [before, after] = await Promise.all([original, candidate].map(script =>
        load(browser, script, lang, theme, 320)));
      const widths = new Set([320]);
      for (let w = 320; w <= 720; w += stride) widths.add(w);
      for (const w of [375, 390, 412, 460, 600, 601, 768, 1440]) widths.add(w);
      let oldReads = 0, newReads = 0;
      for (const width of widths) {
        const [a, b] = await Promise.all([before, after].map(page =>
          portrait(page, width, width === 320 ? 'open' : 'resize')));
        assert.deepEqual(b.geometry, a.geometry, JSON.stringify({ lang, theme, width, a, b }));
        oldReads += a.reads;
        newReads += b.reads;
      }
      console.log({ lang, theme, cases: widths.size, oldReads, newReads });
      await before.close();
      await after.close();
    }
    for (const [width, cpu, image] of [[460, 1, 'ok'], [412, 1, 'ok'], [1440, 1, 'ok'],
      [460, 4, 'delay'], [412, 4, 'drop']]) {
      const rows = [[], []];
      for (let i = 0; i < rounds; i++) {
        for (const k of i % 2 ? [1, 0] : [0, 1]) {
          const page = await load(browser, [original, candidate][k], '', 'light', width, cpu, image);
          const row = await portrait(page, width, 'open');
          const loaded = await page.locator('.station-portrait img').evaluate(img =>
            img.decode().then(() => true, () => false));
          assert.equal(loaded, image !== 'drop');
          await page.locator('.notice-close').click();
          const hot = await portrait(page, width, 'open');
          assert.deepEqual(row.geometry, hot.geometry);
          assert.equal(hot.reads, 0);
          rows[k].push({ ...row, hot: hot.click });
          await page.close();
        }
        assert.deepEqual(rows[0][i].geometry, rows[1][i].geometry);
      }
      const stats = rows.map(samples => Object.fromEntries(['ms', 'reads', 'click', 'hot'].map(k =>
        [k, median(samples.map(row => row[k]))])));
      console.log({ width, cpu, image, stats });
    }
  } finally { await browser.close(); }
})();
