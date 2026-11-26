const { chromium } = require('playwright');
(async () => {
  const [url, y4m, shot] = process.argv.slice(2);
  const b = await chromium.launch({ args: [
    '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream',
    `--use-file-for-fake-video-capture=${y4m}`, '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
  const ctx = await b.newContext({ viewport: { width: 400, height: 860 }, deviceScaleFactor: 2,
    ignoreHTTPSErrors: true, isMobile: true, hasTouch: true, permissions: ['camera'],
    userAgent: 'Mozilla/5.0 (Linux; Android 14; SM-S911B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36' });
  const p = await ctx.newPage();
  const logs = []; p.on('console', m => logs.push(m.type() + ': ' + m.text())); p.on('pageerror', e => logs.push('PAGEERROR ' + e.message));
  await p.goto(url);
  await p.waitForTimeout(800);
  await p.click('#start-btn');
  await p.waitForTimeout(9000);
  await p.click('#arm');
  await p.waitForTimeout(2500);
  const out = { banner: await p.textContent('#banner'), conn: await p.textContent('#conn'),
    meta: await p.textContent('#meta'), log: await p.textContent('#log'),
    startHidden: await p.$eval('#start', e => e.hidden), startMsg: await p.textContent('#start-msg') };
  await p.screenshot({ path: shot });
  console.log(JSON.stringify(out));
  console.log(logs.filter(l => !l.includes('INFO')).slice(0, 15).join('\n'));
  await b.close();
})();
