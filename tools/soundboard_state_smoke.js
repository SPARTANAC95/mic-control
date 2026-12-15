// Run with: node tools/soundboard_state_smoke.js (requires Playwright).
// Chromium loads local UI assets only. Every API is stubbed, including audio.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const root = path.resolve(__dirname, '..');

async function check(page) {
  page.setDefaultTimeout(4500);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const css = fs.readFileSync(path.join(root, 'index.html'), 'utf8').match(/<style>[\s\S]+?<\/style>/)[0];
  const html = '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/soundboard.css">' + css
    + '<div class="app"><div class="rail"></div><main class="main"><div class="scroll">'
    + '<section class="page on" data-page="soundboard"></section></div></main></div><script src="/soundboard.js"></script>';
  const fx = {volume:.7,pitch:0,robot:0,echo:0,reverb:0,drive:0,telephone:false};
  const state = {
    clips:['Bell','Pop'].map((name,i) => ({name,id:String(i+1),start:0,end:1,duration:1,fx})),
    status:{playing:[],recording:false,route:true,mic:true},pendingRecording:false,micFxId:'2',
    devices:{inputs:[],outputs:[{id:'speaker',name:'Speakers'}]}, listenOutput:'unplugged',listen:true
  };
  let releasePlay, plays=0, stops=0, blockPlay=false;
  await page.route('**/*', async route => {
    const req=route.request(), url=new URL(req.url());
    if(url.hostname!=='soundboard.test')return route.abort();
    if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(['/fonts/Lexend.ttf','/fonts/LexendExa.ttf','/soundboard.css','/soundboard.js'].includes(url.pathname))
      return route.fulfill({path:path.join(root,url.pathname)});
    const data=req.postDataJSON() || {};
    switch(url.pathname.split('/').at(-1)){
      case 'state':break;
      case 'listen':state.listenOutput=data.output;state.listen=data.on;break;
      case 'micfx':state.micFxId=data.id;break;
      case 'update':Object.assign(state.clips.find(c=>c.id===data.id),data);break;
      case 'stop':stops++;state.status.playing=[];break;
      case 'play':
        plays++;
        if(blockPlay)await new Promise(resolve=>releasePlay=resolve);
        state.status.playing=[{id:data.id,preview:data.preview}];break;
      default:return route.abort();
    }
    await route.fulfill({json:state});
  });
  const $=s=>page.locator(s);
  const idle=()=>page.waitForFunction(()=>document.querySelector('.page').getAttribute('aria-busy')==='false');
  await page.goto('http://soundboard.test/');
  await $('#sbName').waitFor();
  assert.equal(await $('#sbName').inputValue(),'Pop');
  assert.equal(await $('#sbMicFx').isChecked(),true);
  await $('[data-edit="2"]').click();await idle();
  assert.equal(state.micFxId,'2','Reselecting the same pad should preserve live mic effects');
  await $('[data-edit="1"]').click();await idle();
  assert.equal(state.micFxId,null);
  assert.equal(await $('#sbMicFx').isChecked(),false);
  assert.equal(await $('#sbPreview').inputValue(),'');
  await $('#sbListen').click();await idle();
  assert.equal(plays,0,'Unplugged headphones must not play through speakers');
  assert.match(await $('#sbError').textContent(),/Hear through/);
  await $('#sbPreview').selectOption('speaker');await idle();
  await $('#sbName').fill('   ');await $('#sbName').press('Tab');
  await page.waitForFunction(()=>document.querySelector('#sbSaveState').textContent==='Saved');
  assert.equal(await $('#sbName').inputValue(),'Clip');
  assert.equal(state.clips[0].name,'Clip');
  await $('#sbStart').fill('0.28');await $('#sbStart').press('Tab');
  await $('#sbEnd').fill('0.29');await $('#sbEnd').press('Tab');
  await page.waitForFunction(()=>document.querySelector('[data-play="1"] small').textContent==='0.01s');
  assert.equal(await $('[data-preset="Clean"]').getAttribute('aria-pressed'),'true');
  await $('[data-preset="Deep"]').click();
  await page.waitForFunction(()=>document.querySelector('#sbSaveState').textContent==='Saved');
  assert.equal(await $('[data-preset="Deep"]').getAttribute('aria-pressed'),'true');
  assert.equal(await $('#sbFx-pitch').inputValue(),'-5');
  state.clips[0].fx.pitch=7;
  await page.waitForFunction(()=>document.querySelector('#sbFx-pitch').value==='7');
  assert.equal(await $('[data-preset="Chipmunk"]').getAttribute('aria-pressed'),'true');
  await $('#sbListen').click();await idle();
  assert.match(await $('#sbListen').textContent(),/Stop preview/);
  assert.equal(await $('#sbClipStop').isEnabled(),true);
  await $('#sbClipStop').click();await idle();
  assert.equal(await $('#sbClipStop').isDisabled(),true);
  blockPlay=true;
  const started=page.waitForRequest('**/api/soundboard/play');
  await $('#sbListen').click();await started;
  await page.keyboard.press('Escape');
  await $('#sbNotice').filter({hasText:'All sounds stopped'}).waitFor();
  assert.equal(stops,2);
  assert.ok(releasePlay);
  releasePlay();await idle();
  assert.equal(stops,3,'The delayed play must also be stopped');
  assert.deepEqual(state.status.playing,[]);
  assert.equal(await $('.sb-pad.playing').count(),0);
  for(const width of [320,390,760,1320]){
    await page.setViewportSize({width,height:880});
    assert.ok(await $('.scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Overflow at '+width);
  }
  assert.deepEqual(errors,[]);
}

(async()=>{
  const browser=await chromium.launch({args:['--mute-audio']});
  try{await check(await browser.newPage());console.log('Soundboard state checks passed.');}
  finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
