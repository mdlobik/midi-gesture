const { chromium } = require('playwright');
(async () => {
  const [url, y4m, shot] = process.argv.slice(2);
  const b = await chromium.launch({ args: [
    '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream',
    `--use-file-for-fake-video-capture=${y4m}`, '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
  const ctx = await b.newContext({ viewport: { width: 400, height: 860 }, deviceScaleFactor: 2,
    isMobile: true, hasTouch: true, permissions: ['camera'] });
  await ctx.addInitScript(() => {
    localStorage.setItem('handfx.area', JSON.stringify({ x0: 0.05, y0: 0.05, x1: 0.95, y1: 0.8 }));
  });
  const p = await ctx.newPage();
  const logs = []; p.on('pageerror', e => logs.push('PAGEERROR ' + e.message));
  await p.goto(url);
  await p.waitForTimeout(500);
  await p.click('#start-btn');
  await p.waitForFunction(() => document.getElementById('start').hidden, null, { timeout: 60000 });
  await p.click('#arm');
  const seen = new Set();
  for (let i = 0; i < 60; i++) {
    seen.add(await p.getAttribute('#banner', 'data-s'));
    if (seen.has('engaged')) break;
    await p.waitForTimeout(250);
  }
  const out = { states: [...seen], conn: await p.textContent('#conn'), meta: await p.textContent('#meta'),
    log: await p.textContent('#log'), errors: logs };
  await p.screenshot({ path: shot });
  console.log(JSON.stringify(out));
  await b.close();
})();
