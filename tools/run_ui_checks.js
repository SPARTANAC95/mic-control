// Runs the Playwright CLI scenarios on a disposable Mic Control instance.
// From the repo root: node tools/run_ui_checks.js
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { chromium } = require('playwright');

async function main() {
  // Keep the existing screenshots, settings, and user recordings out of this run.
  const out = path.resolve(__dirname, '../output/ui-checks');
  fs.mkdirSync(path.join(out, 'output/playwright'), { recursive: true });
  process.chdir(out);
  const server = spawn(process.env.PYTHON || 'python', ['-u', path.join(__dirname, 'ui_fixture.py')], {
    windowsHide: true, stdio: ['pipe', 'pipe', 'inherit']
  });
  const stopped = once(server, 'exit');
  let browser;
  try {
    const ready = await Promise.race([once(server.stdout, 'data'), stopped]);
    if (String(ready[0]).trim() !== 'READY') throw Error('Test server did not start. Check port 47827.');
    browser = await chromium.launch({ args: ['--mute-audio', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] });
    for (const file of ['guitar_opt_in_smoke','optional_tools_smoke', 'direct_gate_smoke', 'direct_ab_smoke', 'quiet_voice_smoke', 'voice_history_smoke', 'focus_smoke', 'adaptive_smoke', 'workspace_smoke', 'layout_smoke', 'ui_smoke', 'studio_smoke', 'studio_pro_smoke', 'selection_smoke', 'voice_check_smoke', 'audio_smoke',
                        'soundboard_smoke', 'soundboard_easy_smoke', 'soundboard_monitor_smoke', 'voice_lab_smoke', 'live_smoke', 'cable_preview_smoke', 'call_check_smoke', 'performance_smoke', 'reliability_smoke','saved_take_smoke']) {
      const page = await browser.newPage({viewport: {width: 1320, height: 900}, reducedMotion: 'reduce'});
      const errors = [];
      page.on('pageerror', e => errors.push(e.message));
      page.setDefaultTimeout(12000);
      console.log('Checking ' + file);
      try {
        await page.goto('http://127.0.0.1:47827/');
        await page.waitForFunction(() => !document.querySelector('.app').inert);
        const usesGuitar = ['workspace_smoke','layout_smoke','ui_smoke','studio_pro_smoke','selection_smoke'].includes(file);
        if (usesGuitar) await page.evaluate(() => mixer({guitarOn:true}));
        // These local files are also standalone Playwright CLI "run-code" inputs.
        const source = fs.readFileSync(path.join(__dirname, file + '.js'), 'utf8');
        const scenario = new Function('return (\n' + source + '\n)')();
        await scenario(page);
        // Remaining full-workspace scenarios exercise both opt-in pages.
        if (file==='optional_tools_smoke') await page.evaluate(async () => {
          for(const feature of ['sound','soundboard']) await api('/api/feature',{feature,on:true});
        });
        if (usesGuitar) await page.evaluate(() => mixer({guitarOn:false}));
        if (errors.length) throw Error(errors.join('\n'));
      } catch (e) {
        await page.screenshot({path: 'output/' + file + '-error.png'});
        throw e;
      } finally { await page.close(); }
    }
    console.log('All isolated UI scenarios passed.');
  } finally {
    server.stdin.end();
    if (browser) await browser.close();
    await stopped;
  }
}
main().catch(e => { console.error(e); process.exitCode = 1; });
