// The guide must be safe to explore, including shortcuts forwarded by WebView.
async page => {
  if(new URL(page.url()).origin!=='http://127.0.0.1:47827')throw Error('Use the isolated test server.');
  const check=(ok,label)=>{ if(!ok)throw Error(label); };
  const now=()=>page.evaluate(()=>JSON.stringify(cur));
  const goTo=screen=>page.evaluate(screen=>go(screen),screen);
  const key=name=>page.keyboard.press(name);
  const focus=sel=>page.evaluate(sel=>document.activeElement.matches(sel),sel);
  const idle=()=>page.waitForFunction(()=>!!state && !actionBusy && !$('.app').inert && !pendingWrites && !previewTimer);
  const writes=[];
  await page.addInitScript(()=>{
    window.captureRequests=0;
    navigator.mediaDevices.getUserMedia=async()=>{window.captureRequests++;throw Error('Capture disabled');};
    window.chrome??={};
    window.hostMessages=[];
    window.chrome.webview={postMessage:m=>window.hostMessages.push(m),addEventListener(){}};
  });
  await page.reload();await idle();
  // The optional soundboard warms up registered global hotkeys on page load.
  // Count all POSTs after initialization, including any caused by shortcuts.
  page.on('request',r=>{
    if(r.method()==='POST')writes.push(new URL(r.url()).pathname);
  });
  const mix=await now();
  await goTo('home');await key('F1');
  check(await focus('#keyMap summary') && await page.isVisible('#keyMap[open] .guideKeys'),'F1 did not open shortcuts');
  check(await page.isVisible('#keyMap [data-native-key]'),'Desktop shortcuts missing');
  await key('/');
  check(await focus('#helpSearch'),'Help search did not receive focus');
  await page.fill('#helpSearch','écho');
  await key('Enter');
  check(await page.evaluate(()=>document.activeElement.matches('#guideTopics details[open] summary') &&
      document.activeElement.innerText.includes('echo')),'Search did not find the relevant topic');
  await key('/');await page.fill('#helpSearch','nowherezz');
  check(await page.isVisible('#helpEmpty'),'Empty search has no recovery');
  await key('Escape');
  check(!await page.inputValue('#helpSearch') && !await page.isVisible('#helpEmpty'),'Escape failed to restore the guide');
  await page.fill('#helpSearch','quiet');await key('F1');
  check(!await page.inputValue('#helpSearch') && await focus('#keyMap summary'),'F1 stayed hidden under a search');
  await page.click('#helpRouteAction');
  check(await focus('#deviceSel'),'Device shortcut did not lead to input selection');
  for(const width of [1280,925,760,671,600,390,320]){
    await page.setViewportSize({width,height:width<500?520:700});
    check(await page.evaluate(()=>$('#settingsNav').scrollWidth<=$('#settingsNav').clientWidth+1),
      'A Settings shortcut is clipped at '+width);
    for(const [dest,selector] of Object.entries({mic:'#deviceSel',shortcuts:'#hkBtn',backup:'#backupBtn',
      tools:'#gOnTg',cable:'#cableOptions summary',plugins:'#techOptions summary'})){
      await page.click('#settingsNav [data-jump="'+dest+'"]');
      const visible=await page.evaluate(selector=>{
        const e=document.activeElement,box=e.getBoundingClientRect(),view=$('#scroll').getBoundingClientRect();
        const nav=$('#settingsNav');
        const top=getComputedStyle(nav).position==='sticky'?nav.getBoundingClientRect().bottom:view.top;
        return e.matches(selector) && box.width>0 && box.top>=top-1 && box.bottom<=view.bottom+1;
      },selector);
      check(visible,'Focus lost or hidden on '+dest+' at '+width);
    }
  }
  await page.setViewportSize({width:1160,height:820});
  await goTo('home');await page.focus('#deskGain');await key('Control+g');
  await page.fill('#exactInput','19.25');await key('Escape');
  check(await now()===mix,'Opening the gain editor modified audio');
  await page.evaluate(()=>{state.hotkeys={mute:'ctrl+g',tray:true,ok:true};renderHotkey();});
  await key('Control+g');
  check(!await page.isVisible('#exactInput'),'Registered mute opened gain editor');
  check(await page.locator('#deskGain').evaluate(el=>!el.title.includes('Ctrl+G') &&
    !el.hasAttribute('aria-keyshortcuts') && el.getAttribute('aria-label').includes(el.textContent)),
    'Home advertised a reserved shortcut or hid its gain from screen readers');
  await key('F1');
  check(await page.isVisible('#keyReserved') && (await page.innerText('#keyReserved')).includes('Ctrl + G'),
    'Help recommended a reserved key');
  check(await page.evaluate(()=>{
    const recall=$('#snapA .recall'),replace=$('#snapB .replace');
    state.hotkeys.mute='alt+a';renderHotkey();
    if(recall.title.includes('Alt+A'))return false;
    state.hotkeys.mute='alt+shift+b';renderHotkey();
    return recall.title.includes('Alt+A') && !replace.title.includes('Alt+Shift+B');
  }),'Changing the global shortcut left a conflicting snapshot hint');
  await page.evaluate(()=>{state.hotkeys.mute='ctrl+k';renderHotkey();});
  check((await page.getAttribute('#snapB .replace','title')).includes('Alt+Shift+B'),'Snapshot hint did not return');
  check(await page.locator('#deskGain').evaluate(el=>el.title.includes('Ctrl+G') &&
    el.getAttribute('aria-keyshortcuts')==='Control+g'),'Gain shortcut did not return when available');
  await key('Control+k');
  check(!await page.isVisible('#findAction kbd') && !await page.isVisible('.action-finder'),'Conflicting finder shortcut remained available');
  await page.evaluate(()=>{state.hotkeys.ok=false;renderHotkey();go('mic');});
  await page.locator('.band-cell[data-key=presence] input').first().focus();
  await key('Control+k');
  check(await page.isVisible('.action-finder'),'Finder was unavailable from a slider');
  await key('Escape');
  await page.evaluate(()=>{state.hotkeys={mute:'ctrl+shift+m',tray:true,ok:true};});
  await key('Control+Shift+m');
  check(!await page.evaluate(()=>window.hostMessages.includes('nav-mini')),'Reserved key opened Mini');
  await page.evaluate(()=>{state.hotkeys.tray=false;});
  for(const [button,tab] of [['1','overview'],['2','studio'],['3','lab'],['Shift+m','mini']]){
    await key('Control+'+button);
    check(await page.evaluate(tab=>window.hostMessages.includes('nav-'+tab),tab),'Missing host navigation to '+tab);
  }
  for(const [id,panel] of [['level','.level-dialog'],['check','.voice-check'],['lab','.voice-lab']]){
    await goTo('help');
    await page.click('#helpShortcuts [data-guide="'+id+'"]');
    await page.waitForSelector(panel);
    await key('Escape');await idle();
  }
  check(await now()===mix,'Help or shortcuts changed the mix');
  check(!await page.evaluate(()=>window.captureRequests),'Opening Help started a recording');
  check(!writes.length,'Opening a guide sent changes: '+writes.join(', '));
}
