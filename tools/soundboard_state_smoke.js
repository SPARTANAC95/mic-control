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
    + '<link rel="stylesheet" href="/studio.css"><div class="app"><div class="rail"></div><main class="main"><div class="scroll">'
    + '<section class="page on" data-page="soundboard"></section></div></main></div><script src="/soundboard.js"></script>';
  const fx = {volume:.7,pitch:0,robot:0,echo:0,reverb:0,drive:0,telephone:false};
  const state = {
    revision:'1', clips:['Bell','Pop'].map((name,i) => ({name,id:String(i+1),start:0,end:1,duration:1,fx})),
    status:{playing:[],recording:false,route:true,mic:true,routeInput:'mic2',controlledInput:'mic2',
      routeId:'initial',routeOutput:'cable2',listening:[]},pendingRecording:false,micFxId:'2',
    devices:{inputs:[{id:'mic1',name:'USB Mic'},{id:'mic2',name:'Studio Mic'}],
      outputs:[{id:'speaker',name:'Speakers'},{id:'cable1',name:'CABLE Input'},{id:'cable2',name:'Virtual cable 2'}]}, listenOutput:'unplugged',listen:true
  };
  let releasePlay, plays=0, stops=0, blockPlay=false, updates=0, polls=0;
  const stopRequests=[], routes=[], recordings=[];
  let endJustBeforeCommand=false;
  let releaseSave, holdSave=false, sequence=0;
  const waveforms=[];
  const envelope=Buffer.alloc(1000);
  for(let i=200;i<800;i++)envelope[i]=Math.round(60+150*Math.abs(Math.sin(i*.12)*Math.cos(i*.013)));
  await page.route('**/*', async route => {
    const req=route.request(), url=new URL(req.url());
    if(url.hostname!=='soundboard.test')return route.abort();
    if(url.pathname==='/')return route.fulfill({contentType:'text/html',body:html});
    if(['/fonts/Lexend.ttf','/fonts/LexendExa.ttf','/soundboard.css','/studio.css','/soundboard.js'].includes(url.pathname))
      return route.fulfill({path:path.join(root,url.pathname)});
    if(url.pathname.endsWith('/import')){
      const name=url.searchParams.get('name').replace(/\.wav$/,'');
      state.clips.push({name,id:String(state.clips.length+1),start:0,end:1,duration:1,fx});
      state.revision='imported-'+state.clips.length;
      return route.fulfill({json:state});
    }
    const data=req.postDataJSON() || {};
    if(endJustBeforeCommand && /\/(play|stop)$/.test(url.pathname)){
      state.status.playing=[];endJustBeforeCommand=false;
    }
    if(!url.pathname.endsWith('/waveform'))state.sequence=++sequence;
    switch(url.pathname.split('/').at(-1)){
      case 'state':break;
      case 'waveform':
        waveforms.push(data.id);
        if(data.id==='2')return route.fulfill({status:400,json:{error:'No decoder'}});
        return route.fulfill({json:{id:data.id,peaks:envelope.toString('base64'),peakDb:-4.2}});
      case 'poll':
        polls++;
        if(data.revision===state.revision){
          const {revision,status,pendingRecording,micFxId}=state;
          return route.fulfill({json:{revision,status,pendingRecording,micFxId,sequence}});
        }
        break;
      case 'route':
        routes.push(data);
        state.status.route=data.on;
        state.status.routeId='route-'+routes.length;
        state.status.routeInput=data.mic?data.input:null;
        state.status.routeOutput=data.on?data.output:null;
        state.status.mic=!!data.mic;
        state.micFxId=null;break;
      case 'record-start':case 'record-stop':case 'record-discard':
        recordings.push(data);
        break;
      case 'listen':state.listenOutput=data.output;state.listen=data.on;break;
      case 'micfx':state.micFxId=data.id;break;
      case 'update':
        updates++;state.revision='edit-'+updates;Object.assign(state.clips.find(c=>c.id===data.id),data);
        if(holdSave){
          const late=structuredClone(state);
          await new Promise(resolve=>releaseSave=resolve);
          return route.fulfill({json:late});
        }
        break;
      case 'stop':
        stops++;stopRequests.push(data);
        state.status.playing=state.status.playing.filter(v=>
          (data.id && data.id!==v.id) || (data.target && (data.target==='preview')!==v.preview));
        break;
      case 'play':
        if(!data.preview)assert.equal(data.expectedRoute,state.status.routeOutput);
        plays++;
        if(blockPlay)await new Promise(resolve=>releasePlay=resolve);
        state.status.playing=[{id:data.id,preview:data.preview}];break;
      default:return route.abort();
    }
    await route.fulfill({json:state});
  });
  const $=s=>page.locator(s);
  const idle=()=>page.waitForFunction(()=>document.querySelector('.page').getAttribute('aria-busy')==='false');
  const blocked=()=>page.evaluate(async()=>{
    await Soundboard.refreshForNavigation();
    return Soundboard.blocksNavigation();
  });
  await page.goto('http://soundboard.test/');
  await $('#sbName').waitFor();
  assert.equal(await $('#sbName').inputValue(),'Pop');
  assert.equal(await $('#sbOutput').inputValue(),'cable2');
  assert.equal(await $('#sbInput').inputValue(),'mic2');
  assert.equal(await $('[data-edit="2"]').textContent(),'Editing');
  assert.equal(await $('.sb-pad.mic-source').count(),1);
  assert.equal(await $('#sbRoute').getAttribute('aria-pressed'),'true');
  await $('#sbWaveNotice').filter({hasText:'Waveform unavailable'}).waitFor();
  assert.equal(await $('#sbCutSilence').isDisabled(),true);
  assert.equal(await $('#sbStart').isEnabled(),true);
  assert.equal(await $('#sbMicFx').isChecked(),true);
  await $('#sbFile').setInputFiles([{name:'bad.txt',mimeType:'text/plain',buffer:Buffer.from('invalid')}]);
  await $('#sbNotice').filter({hasText:'Added 0 sounds.'}).waitFor();
  assert.equal(state.micFxId,'2','Rejected import must leave the live voice untouched');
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
  // Trim against the real positions of a known envelope.
  const saved=()=>page.waitForFunction(()=>document.querySelector('#sbSaveState').textContent==='Saved');
  const stablePad=await $('[data-play="1"]').elementHandle();
  assert.equal(await $('#sbPeak').textContent(),'-4.2 dBFS');
  await $('#sbCutSilence').click();await saved();
  assert.equal(state.clips[0].start,.185);
  assert.equal(state.clips[0].end,.815);
  await $('#sbZoom').click();
  assert.equal(await $('#sbZoom').getAttribute('aria-pressed'),'true');
  await $('#sbIn').press('Shift+ArrowRight');await saved();
  assert.equal(state.clips[0].start,.186);
  assert.equal(await $('#sbIn').getAttribute('aria-valuetext'),'0.186 seconds');
  await $('#sbOut').press('ArrowLeft');await saved();
  assert.equal(state.clips[0].end,.805);
  await $('#sbUndoTrim').click();await saved();
  assert.equal(state.clips[0].end,.815);
  await $('#sbZoom').click();
  await $('#sbWave').scrollIntoViewIfNeeded();
  const rect=await $('#sbWave').boundingBox();
  const point=async x=>page.mouse.move(rect.x+x*rect.width,rect.y+35);
  const count=updates;
  await point(.186);await page.mouse.down();await point(.333);
  assert.equal(updates,count,'Moving a boundary must not issue native updates');
  await page.mouse.up();await saved();
  assert.ok(Math.abs(state.clips[0].start-.333)<.005);
  assert.equal(updates,count+1);
  const length=state.clips[0].end-state.clips[0].start;
  await point(.5);await page.mouse.down();await point(.6);await page.mouse.up();await saved();
  assert.ok(Math.abs(state.clips[0].end-state.clips[0].start-length)<.001);
  assert.ok(Math.abs(state.clips[0].start-.433)<.005);
  await $('#sbFull').click();await saved();
  assert.equal(state.clips[0].start,0);assert.equal(state.clips[0].end,1);
  await point(.73);await page.mouse.down();await point(.26);await page.mouse.up();await saved();
  assert.ok(Math.abs(state.clips[0].start-.26)<.005 && Math.abs(state.clips[0].end-.73)<.005);
  assert.ok(await stablePad.evaluate(el=>el.isConnected),'Edits should reuse existing pad controls');
  await $('#sbStart').fill('0.28');await $('#sbStart').press('Tab');
  await $('#sbEnd').fill('0.29');await $('#sbEnd').press('Tab');
  await page.waitForFunction(()=>document.querySelector('[data-play="1"] small').textContent==='0.01s');
  assert.equal(await $('[data-preset="Clean"]').getAttribute('aria-pressed'),'true');
  await $('[data-preset="Deep"]').click();
  await page.waitForFunction(()=>document.querySelector('#sbSaveState').textContent==='Saved');
  assert.equal(await $('[data-preset="Deep"]').getAttribute('aria-pressed'),'true');
  assert.equal(await $('#sbFx-pitch').inputValue(),'-5');
  state.clips[0].fx.pitch=7;state.clips[1].hotkey=3;state.revision='external';
  await page.waitForFunction(()=>document.querySelector('#sbFx-pitch').value==='7');
  assert.equal(await $('[data-preset="Chipmunk"]').getAttribute('aria-pressed'),'true');
  assert.equal(await $('#sbHotkey option[value="3"]').evaluate(el=>el.disabled),true,'External shortcut missing');
  await $('#sbListen').click();await idle();
  assert.match(await $('#sbListen').textContent(),/Stop preview/);
  assert.equal(await $('[data-play="1"]').getAttribute('aria-pressed'),'true');
  assert.equal(await $('.sb-pad.selected.playing').count(),1);
  assert.equal(await $('.sb-pad.on-air').count(),0);
  await $('#sbSearch').fill('Pop');
  assert.equal(await $('.sb-pad.playing').count(),0);
  assert.equal(await blocked(),true,'Filtering a playing pad hid live audio from the desktop guard');
  await $('#sbSearch').fill('');
  const activePad=await $('[data-edit="1"]').evaluate(el=>getComputedStyle(el).backgroundColor);
  assert.notEqual(activePad,await $('[data-edit="2"]').evaluate(el=>getComputedStyle(el).backgroundColor));
  state.status.playing=[{id:'1',preview:false}];state.status.listening=['1'];
  await $('.sb-pad.on-air').waitFor();
  assert.equal(await $('#sbListen').textContent(),'Monitoring');
  assert.equal(await $('#sbListen').isDisabled(),true);
  assert.equal(await $('#sbSend').getAttribute('aria-pressed'),'true');
  assert.equal(await $('[data-play="1"]').isDisabled(),true);
  await $('#sbModeChat').click();
  assert.equal(await $('[data-play="1"]').isDisabled(),false);
  await $('#sbModePreview').click();
  state.status.listening=[];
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
  blockPlay=false;
  await $('#sbListen').click();await idle();
  holdSave=true;
  const savingLoop=page.waitForRequest('**/api/soundboard/update');
  await $('#sbLoop').check();await savingLoop;
  await page.keyboard.press('Escape');
  await $('#sbNotice').filter({hasText:'All sounds stopped'}).waitFor();
  releaseSave();holdSave=false;await idle();
  assert.equal(await $('.sb-pad.playing').count(),0,'Late autosave relit stopped pad');
  assert.equal(await $('#sbLoop').isChecked(),true);
  // A short sound can finish before Stop arrives. Stop must not toggle
  // it back on, particularly for a clip being sent to chat.
  for (const [target,button] of [['preview','#sbListen'],['chat','#sbSend']]) {
    await $(button).click();await idle();
    const played=plays;
    assert.equal(await $(button).getAttribute('aria-pressed'),'true');
    endJustBeforeCommand=true;
    await $(button).click();await idle();
    assert.equal(plays,played,'Stop on an expired sound must not replay it');
    assert.deepEqual(stopRequests.at(-1),{id:'1',target});
    assert.equal(await $(button).getAttribute('aria-pressed'),'false');
  }
  state.status.playing=[{id:'1',preview:true},{id:'1',preview:false}];
  await $('.sb-pad.on-air').waitFor();
  await $('[data-play="1"]').click();await idle();
  assert.deepEqual(state.status.playing,[{id:'1',preview:false}]);
  await $('#sbModeChat').click();
  await page.keyboard.press('1');await idle();
  assert.deepEqual(state.status.playing,[]);
  assert.deepEqual(stopRequests.at(-1),{id:'1',target:'chat'});
  await $('[data-play="1"]').click();await idle();
  const sent=plays;
  const pad=await $('[data-play="1"]').boundingBox();
  await page.mouse.move(pad.x+pad.width/2,pad.y+pad.height/2);
  await page.mouse.down();
  state.status.playing=[];
  await $('[data-play="1"][aria-pressed=false]').waitFor();
  await page.mouse.up();await idle();
  assert.equal(plays,sent,'A poll while Stop was pressed must not turn it into Send');
  await $('#sbModePreview').click();
  holdSave=true;
  const waitingSave=page.waitForRequest('**/api/soundboard/update');
  await $('#sbLoop').uncheck();await waitingSave;
  await $('#sbListen').click();
  await $('#sbPreview').evaluate(el=>el.value='');
  releaseSave();holdSave=false;await idle();
  assert.match(await $('#sbError').textContent(), /listening device changed/);
  assert.equal(plays,sent,'A queued preview may not follow the changed device');
  await $('#sbPreview').evaluate(el=>el.value='speaker');
  await $('#sbModeChat').click();
  await $('.page').evaluate(el=>{
    const toggle=document.createElement('button');
    toggle.dataset.feature='soundboard';
    document.body.append(toggle);
    el.dataset.enabled='false';
    el.dispatchEvent(new Event('featurechange'));
  });
  assert.equal(await $('.sb-grid').evaluate(el=>el.inert),true);
  assert.equal(await $('.sb-pad').count(),0);
  assert.equal(await $('#sbModePreview').getAttribute('aria-pressed'),'true');
  await $('.page').evaluate(el=>{
    el.dataset.enabled='true';
    el.dispatchEvent(new Event('featurechange'));
  });
  await page.waitForFunction(()=>!document.querySelector('.sb-grid').inert);
  assert.equal(await $('#sbModeChat').getAttribute('aria-pressed'),'false');
  assert.equal(await $('#sbName').inputValue(), 'Clip');
  for(const width of [320,390,760,1001,1101,1320]){
    await page.setViewportSize({width,height:880});
    assert.ok(await $('.scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Overflow at '+width);
  }
  await $('#sbModeChat').click();
  await $('#sbDisconnect').click();
  await idle();
  assert.equal(await $('#sbDisconnect').isVisible(),false);
  assert.equal(await $('#sbModePreview').getAttribute('aria-pressed'),'true');
  assert.equal(await $('#sbMicFx').isDisabled(),true);
  assert.equal(routes.length,1);
  assert.equal(routes[0].on,false,'Disconnect re-enabled audio');
  assert.equal(await $('#sbInput').isDisabled(),true);
  assert.equal(await $('#sbInput').inputValue(),'mic2');
  assert.equal(await $('#sbIncludeMic').isChecked(),false,'A fresh chat session must not keep sending the mic');
  await $('#sbSetup summary').click();
  const refresh=async()=>{await $('#sbDevices').evaluate(el=>el.click());await idle();};
  const hold=async id=>{
    const b=$(id);
    await b.scrollIntoViewIfNeeded();
    const rect=await b.boundingBox();
    await page.mouse.move(rect.x+rect.width/2,rect.y+rect.height/2);await page.mouse.down();
  };
  await $('#sbIncludeMic').check();
  state.status.controlledInput='gone';
  await refresh();
  assert.equal(await $('#sbInput').inputValue(),'','An unrelated mic was silently substituted');
  assert.equal(await $('#sbIncludeMic').isDisabled(),true);
  assert.equal(await $('#sbIncludeMic').isChecked(),false);
  await $('#sbRoute').click();await idle();
  assert.equal(routes[1].on,true);
  assert.equal(routes[1].mic,false);
  assert.equal(routes[1].input,'');
  await hold('#sbRoute');
  state.status.route=false;state.status.routeId='offline';
  await refresh();await page.mouse.up();await idle();
  assert.equal(routes.length,2,'Releasing Disconnect restarted chat');
  state.status.controlledInput='MIC2';
  await refresh();await $('#sbIncludeMic').check();
  await $('#sbRoute').focus();await page.keyboard.down('Space');
  state.status.controlledInput='mic1';
  await refresh();await page.keyboard.up('Space');await idle();
  assert.equal(routes.length,2,'A held press enabled the wrong microphone');
  assert.equal(await $('#sbInput').inputValue(),'mic1');
  assert.equal(await $('#sbIncludeMic').isChecked(),false);
  await $('#sbIncludeMic').check();
  await $('#sbRoute').click();await idle();
  assert.equal(routes[2].input,'mic1');
  assert.equal(routes[2].mic,true);
  assert.equal(routes[2].expectedRouteId,'offline');
  await $('#sbSend').focus();await page.keyboard.down('Space');
  const sentBeforeReconnect=plays;
  state.status.routeId='same-cable-new-session';
  await refresh();await page.keyboard.up('Space');await idle();
  assert.equal(plays,sentBeforeReconnect,'A held press sent a clip to a different call');
  state.status.micMuted=true;
  await refresh();assert.match(await $('#sbActivity').textContent(),/mic muted/i);
  await $('#sbDisconnect').click();await idle();
  assert.equal(routes.at(-1).on,false);
  await $('#sbCapture').selectOption('speaker');
  const begin=()=>{state.pendingRecording=state.status.recording=true;state.status.recordSeconds=1;
    state.status.captureOutput='speaker';state.status.captureId='saved-take';};
  const finish=()=>{state.pendingRecording=state.status.recording=false;state.status.captureId=state.status.captureOutput=null;};
  begin();await refresh();await hold('#sbRecord');
  assert.equal(await blocked(),true,'Mini could hide a recording');
  finish();await refresh();await page.mouse.up();await idle();
  assert.equal(recordings.length,0,'Releasing Stop started a new capture');
  begin();await refresh();await $('#sbRecord').focus();await page.keyboard.down('Space');
  finish();await refresh();await page.keyboard.up('Space');await idle();
  assert.equal(recordings.length,0,'Space release recorded a new capture');
  const outs=state.devices.outputs;
  state.devices.outputs=[outs[1]];await refresh();
  assert.equal(await $('#sbOutput').inputValue(),'','Unplugged cable switched to another endpoint');
  assert.equal(await $('#sbRoute').isDisabled(),true);
  assert.equal(await $('#sbCapture').inputValue(),'','Unplugged capture source switched to Windows default');
  assert.equal(await $('#sbRecord').isDisabled(),true);
  assert.equal(await blocked(),false,'An unavailable capture device trapped an idle user in Studio');
  state.devices.outputs=outs;await refresh();
  assert.equal(await $('#sbCapture').inputValue(),'speaker');
  await $('#sbSetup summary').click();
  const decodedBefore=waveforms.length;
  await $('#sbFile').setInputFiles(['first','second','third'].map(name=>({
    name:name+'.wav',mimeType:'audio/wav',buffer:Buffer.from('mock audio')
  })));
  await $('#sbNotice').filter({hasText:'Added 3 sounds.'}).waitFor();
  await $('#sbPeak').filter({hasText:'-4.2'}).waitFor();
  assert.equal(await $('#sbName').inputValue(),'third');
  assert.deepEqual(waveforms.slice(decodedBefore),['5'],'Only the final selected import needs decoding');
  state.clips.push(...Array.from({length:95},(_,i)=>({
    id:String(i+6),name:'Sample '+i,start:0,end:1,duration:1,fx
  })));
  state.revision='full-board';
  await page.waitForFunction(()=>document.querySelectorAll('.sb-pad').length===100);
  await $('#sbSearch').fill('Sample 9');
  assert.equal(await $('.sb-pad').count(),6);
  await $('#sbSearch').fill('');
  assert.equal(await $('.sb-pad').count(),100);
  const playedBeforeSearch=plays;
  await $('#sbFavorites').focus();
  await page.keyboard.press('/');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'sbSearch');
  await page.keyboard.type('sample 9');
  await page.keyboard.down('Enter');
  await page.keyboard.down('Enter');
  await page.keyboard.up('Enter');
  const focusedPad=()=>page.evaluate(()=>document.activeElement.dataset.play);
  assert.equal(await focusedPad(),'15');
  await page.keyboard.press('ArrowRight');
  assert.equal(await focusedPad(),'96');
  await page.keyboard.press('End');
  assert.equal(await focusedPad(),'100');
  await page.keyboard.press('Home');
  assert.equal(await focusedPad(),'15');
  const columns=await $('#sbPads').evaluate(el=>getComputedStyle(el).gridTemplateColumns.split(' ').length);
  await page.keyboard.press('ArrowDown');
  assert.equal(await focusedPad(),String(95+columns));
  await page.keyboard.press('ArrowUp');
  assert.equal(await focusedPad(),'15');
  assert.equal(plays,playedBeforeSearch,'Navigating a search must not send a clip');
  await page.keyboard.press('/');
  await page.keyboard.press('Backspace');
  assert.equal(await $('.sb-pad').count(),100);
  assert.ok(polls>0);
  state.status.playing=[{id:'1',preview:true}];await refresh();
  await $('.page').evaluate(el=>el.classList.remove('on'));
  assert.equal(await blocked(),true,'A hidden clip was still playing');
  state.status.playing=[];
  assert.equal(await blocked(),false,'A finished hidden clip permanently blocked Mini and Overview');
  const oldPolls=polls;
  assert.equal(await blocked(),false);
  await page.waitForTimeout(2150);
  assert.equal(polls,oldPolls,'Hidden pages should not poll the soundboard');
  assert.deepEqual(errors,[]);
}

(async()=>{
  const browser=await chromium.launch({args:['--mute-audio','--use-fake-device-for-media-stream']});
  try{await check(await browser.newPage());console.log('Soundboard state checks passed.');}
  finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
