// Exercise real browser input and preview state only in the disposable fixture.
async page => {
  if (new URL(page.url()).origin !== 'http://127.0.0.1:47827') throw Error('Use the isolated server.');
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const idle = () => page.waitForFunction(() => !actionBusy && !previewTimer && !previewPending && !pingPending && !$('.app').inert);
  const dial = page.locator('#boostDial .dial');
  const key = k => page.keyboard.press(k);
  const expectGain = async (expected, message) => {
    const actual = await dial.evaluate(el => [cur.gain, +el.getAttribute('aria-valuenow'), el.getAttribute('aria-valuetext'), el.querySelector('.val').textContent]);
    check(actual[0] === expected && actual[1] === expected && actual[2] === actual[3] &&
      parseFloat(actual[2].replace('−','-')) === expected, message + ' (expected ' + expected + ', got ' + actual.join(', ') + ')');
  };
  const wheel = options => dial.evaluate((el,options) => {
    const e = new WheelEvent('wheel',{bubbles:true,cancelable:true,deltaY:-100,...options});
    el.dispatchEvent(e);
    return e.defaultPrevented;
  },options);
  const type = async text => {
    await page.fill('#exactInput',text);
    await page.press('#exactInput','Enter');
    await page.waitForSelector('.numberSheet',{state:'detached'});
  };
  await idle();
  await page.evaluate(async () => {
    takeState(await api('/api/revert',{}));
    go('mic');
    cur.gain = 0;
    changed();
  });
  await idle();
  await dial.scrollIntoViewIfNeeded();
  const box = await dial.boundingBox();
  const x = Math.round(box.x + box.width * .89), y = Math.round(box.y + box.height / 2);
  const mouse = page.mouse;
  const start = async () => { await mouse.move(x,y); await mouse.down(); };
  check(await dial.evaluate(el => el.getAttribute('aria-label') && el.getAttribute('role') === 'slider' &&
    el.getAttribute('aria-orientation') === 'vertical' && +el.getAttribute('aria-valuemin') === -12 &&
    +el.getAttribute('aria-valuemax') === 24 && el.getAttribute('aria-keyshortcuts')?.includes('Shift+ArrowUp')),
    'Missing gain slider semantics or precision shortcuts');
  await page.focus('#voiceCheckBtn');
  check(!await wheel({}),'An unfocused dial prevented scrolling');
  await mouse.click(x,y);
  await expectGain(0,'Hover scrolling or clicking the ring jumped the gain');
  for (const modifier of [{ctrlKey:true},{altKey:true},{metaKey:true},{shiftKey:true},{deltaX:130}])
    check(!await wheel(modifier),'Dial consumed a modified or horizontal wheel event');
  await wheel({deltaY:-1});
  await expectGain(0,'A tiny movement adjusted gain');
  const top = await page.evaluate(() => $('#scroll').scrollTop);
  await mouse.wheel(0,-120);
  await page.waitForFunction(() => cur.gain === .5);
  check(await page.evaluate(() => $('#scroll').scrollTop) === top,'Wheel moved the page and the dial together');
  await wheel({deltaMode:1,deltaY:3});
  await expectGain(0,'Line scrolling did not produce one step');
  await key('Home'); await key('ArrowLeft'); await expectGain(-12,'Gain minimum');
  await key('End'); await key('ArrowRight'); await expectGain(24,'Gain maximum');
  await key('PageDown'); await expectGain(19,'Keyboard page step');
  await mouse.dblclick(x,y);
  await expectGain(0,'Ring reset');
  await key('Control+z'); await expectGain(19,'Reset undo merged with another action');
  await dial.locator('.val').click();
  await type('1.25 dB');
  await expectGain(1.25,'Precise gain entry');
  await key('ArrowUp'); await expectGain(1.75,'Arrow changed fractional calibration');
  await key('Control+ArrowDown'); await expectGain(1.25,'Shortcut doubled or lost');
  await key('Enter'); await key('Escape');
  check(await dial.evaluate(el => document.activeElement === el),'Typing did not restore focus');

  // Hearing the original mic is a deliberate choice. Cancelling even a
  // paused drag must leave the signal alone, not briefly preview the mix.
  const history = () => page.evaluate(() => JSON.stringify([undoStack,redoStack]));
  let previews = 0;
  page.on('request',r => { if (new URL(r.url()).pathname === '/api/preview') previews++; });
  await idle();
  await key('Control+b'); await idle();
  const stillOriginal = () => page.evaluate(async () => bypass && state.bypass && (await api('/api/state')).bypass);
  check(await stillOriginal(),'Could not start A/B original');
  const beforeOriginal = await history();
  previews = 0;
  for (const reason of ['Escape','blur','return','pointercancel','lostpointercapture']) {
    await dial.evaluate(el => el.addEventListener('pointerdown',e => window.wheelPointer=e.pointerId,{once:true}));
    await start(); await mouse.move(x,y-8);
    await expectGain(2.25,'A/B drag did not update the dial');
    if (reason === 'Escape') await key('Escape');
    if (reason === 'blur') {
      await page.waitForFunction(() => performance.now()-histAt > 700);
      await page.focus('#voiceCheckBtn');
    }
    if (reason === 'return') await mouse.move(x,y);
    if (reason === 'pointercancel') await dial.evaluate(el =>
      el.dispatchEvent(new PointerEvent('pointercancel',{pointerId:window.wheelPointer})));
    if (reason === 'lostpointercapture') await dial.evaluate(el => el.releasePointerCapture(window.wheelPointer));
    await mouse.move(x,reason === 'return' ? y : y-10); await mouse.up(); await idle();
    await expectGain(1.25,'A/B gain after '+reason);
    check(await stillOriginal() && !previews && await history()===beforeOriginal,
      'Cancelled gain changed the original mic or history after '+reason+' ('+previews+' previews)');
  }

  await start();
  await mouse.move(x,y-16,{steps:4});
  await expectGain(3.25,'Vertical drag');
  await page.waitForFunction(() => performance.now() - histAt > 650);
  check(!previews && await stillOriginal() && await page.textContent('#saveState')==='Release to preview',
    'Held A/B drag must keep original audio and explain when processing resumes');
  await page.keyboard.down('Shift');
  await mouse.move(x,y-32,{steps:4});
  await page.keyboard.up('Shift');
  await expectGain(3.75,'Switching to fine control jumped the gain');
  await mouse.up();
  await idle();
  check(previews===1 && await page.evaluate(async () => {
    const fresh = await api('/api/state');
    return !bypass && !fresh.bypass && fresh.current.gain===3.75;
  }),'Releasing an A/B drag should preview the final value once');
  await key('Control+z'); await expectGain(1.25,'A paused drag created more than one undo step');
  await key('Control+y'); await expectGain(3.75,'Drag redo');
  await start();
  await mouse.move(x,y+4); await mouse.up();
  await expectGain(3.25,'Small drag');
  await key('Control+z'); await expectGain(3.75,'Separate drags merged');

  const beforeCancel = await history();
  for (const reason of ['Escape','blur','pointercancel','lostpointercapture']) {
    await dial.evaluate(el => el.addEventListener('pointerdown',e => window.wheelPointer=e.pointerId,{once:true}));
    await start();
    await mouse.move(x,y-8);
    await dial.dispatchEvent('pointerup',{pointerId:99999,isPrimary:true});
    await mouse.move(x,y-16);
    await expectGain(5.75,'A different pointer ended the drag');
    if (reason === 'Escape') await key('Escape');
    else if (reason === 'blur') await page.focus('#voiceCheckBtn');
    else if (reason === 'pointercancel') await dial.evaluate(el => el.dispatchEvent(new PointerEvent('pointercancel',{pointerId:window.wheelPointer})));
    else await dial.evaluate(el => el.releasePointerCapture(window.wheelPointer));
    await mouse.move(x,y-24); await mouse.up();
    await expectGain(3.75,'Did not cancel after ' + reason);
    check(await history() === beforeCancel,'Cancel changed undo or redo after ' + reason);
    check(!await page.locator('.numberSheet,.dial.dragging').count(),'Stale drag after ' + reason);
  }
  await start(); await mouse.move(x,y-20); await mouse.move(x,y); await mouse.up();
  check(await history() === beforeCancel,'Returning to the start changed history');
  await key('Control+y'); await expectGain(3.25,'Redo unavailable after cancellation');
  await key('Control+z');
  await start();
  await mouse.move(x,y-8);
  await key('Control+z');
  await mouse.move(x,y+28); await mouse.up();
  await expectGain(3.75,'An old drag overwrote undo');

  await start(); await mouse.move(x,y-8);
  const threshold = await page.evaluate(() => {
    cur.gate.thresh = cur.gate.thresh === -41 ? -42 : -41;
    changed();
    return cur.gate.thresh;
  });
  await key('Escape'); await mouse.up();
  await expectGain(3.75,'Cancel did not restore gain alongside an unrelated edit');
  check(await page.evaluate(() => cur.gate.thresh) === threshold,'Cancel erased a competing gate edit');
  await start(); await mouse.move(x,y-8);
  await page.evaluate(() => { cur.gain = 4.25; changed(); });
  await mouse.move(x,y+20); await key('Escape'); await mouse.up();
  await expectGain(4.25,'A stale drag overwrote a newer gain edit');

  await key('Shift+ArrowUp'); await expectGain(4.35,'Fine key step');
  await key('Shift+ArrowLeft'); await expectGain(4.25,'Reverse fine key step');
  await page.keyboard.down('Shift'); await start(); await mouse.move(x,y-4);
  await expectGain(4.35,'Fine drag lost a fractional calibration');
  await page.keyboard.up('Shift'); await mouse.move(x,y-8); await mouse.up();
  await expectGain(4.85,'Ending fine control jumped the gain');
  await key('Control+z'); await expectGain(4.25,'Modifier change split the drag');

  // Windows can send a double-click even after small drags.
  for (const [first,second] of [[8,8],[8,0],[0,8]]) {
    await start(); await mouse.move(x,y-first); await mouse.up();
    await mouse.move(x,y); await mouse.down({clickCount:2});
    await mouse.move(x,y-second); await mouse.up({clickCount:2});
    await expectGain(4.25+(first+second)/8,'A second click reset a drag');
    if (second) await key('Control+z');
    if (first) await key('Control+z');
    await expectGain(4.25,'Repeated gesture undo');
  }

  await page.keyboard.type('-3,75');
  check(await page.inputValue('#exactInput')==='-3,75','Direct typing lost its first character');
  await expectGain(4.25,'Typed gain changed before confirmation');
  await key('Escape'); await expectGain(4.25,'Cancelling direct entry changed gain');
  await page.keyboard.type('18.75'); await key('Enter');
  await expectGain(18.75,'Direct numeric entry');
  await start(); await mouse.move(x,y-64); await expectGain(24,'Drag past maximum');
  await mouse.move(x,y); await mouse.up();
  await expectGain(18.75,'Returning across the limit lost the starting point');

  const saved = await page.evaluate(() => clone(state.applied));
  await idle(); await key('Control+b'); await idle();
  check(await stillOriginal(),'Could not start A/B before saving');
  previews = 0;
  await start(); await mouse.move(x,y-8);
  await key('Control+s'); await idle(); await mouse.up();
  await expectGain(19.75,'Ctrl+S cancelled a held drag');
  check(previews===1 && await page.evaluate(async () => {
    const fresh = await api('/api/state');
    return !bypass && !fresh.bypass && fresh.applied.gain===19.75;
  }),'Ctrl+S should commit a held A/B drag once');
  const restore = page.locator('#boostDial .dial-saved');
  check(await page.evaluate(() => state.applied.gain===19.75 && !state.dirty) && await restore.isHidden(),
    'Saved gain did not match the visible value');
  await dial.focus(); await key('ArrowUp');
  await page.evaluate(() => { cur.gate.thresh = -38; changed(); });
  check(await restore.isVisible() && (await restore.textContent()).trim()==='+19.75','Missing saved reference');
  await restore.evaluate(button => {
    button.dispatchEvent(new PointerEvent('pointerdown',{isPrimary:true,button:0}));
    state.applied.gain = 17; syncAll();
    button.dispatchEvent(new MouseEvent('click',{detail:1}));
    state.applied.gain = 19.75; syncAll();
  });
  await expectGain(20.25,'A stale click restored a replacement reference');
  await restore.click(); await expectGain(19.75,'Restore saved gain');
  check(await restore.isHidden() && await dial.evaluate(el => document.activeElement===el && cur.gate.thresh===-38),
    'Restoring gain lost focus or another setting');
  await key('Control+z'); await expectGain(20.25,'Restoring gain was not independently undoable');

  await page.emulateMedia({reducedMotion:'no-preference'});
  await page.focus('#voiceCheckBtn');
  const duplicateWrites = await dial.evaluate(el => {
    cur.gain = 23.75; changed();
    const observer = new MutationObserver(() => {});
    observer.observe(el,{subtree:true,attributes:true,childList:true,characterData:true});
    syncAll(); syncAll();
    const writes = observer.takeRecords().length;
    observer.disconnect();
    return writes;
  });
  check(!duplicateWrites,'Repeated sync rewrote an unchanged dial');
  await expectGain(23.75,'Animation exposed a gain that was never requested');
  // Gain alone should leave the EQ surface alone. Verify the absence of actual
  // layout reads, not a wall-clock limit that varies with the renderer.
  const work = await page.evaluate(() => {
    const test = ['clientWidth','clientHeight','offsetParent'];
    const existing = cur.gain;
    const tooltip = new MutationObserver(()=>{});
    const curve = $('#curve');
    const firstKey = chartKey;
    let reads = 0;
    try {
      tooltip.observe($('#latChip'),{attributes:true,attributeFilter:['title']});
      for (const prop of test) {
        const getter = Object.getOwnPropertyDescriptor(
          prop==='offsetParent'?HTMLElement.prototype:Element.prototype, prop).get;
        Object.defineProperty(curve,prop,{configurable:true,get(){reads++; return getter.call(this);}});
      }
      for (let n=0;n<12;n++) { cur.gain = n/2; syncAll(); }
      const gainReads = reads, tooltipWrites = tooltip.takeRecords().length;
      const before = cur.bass.gain;
      cur.bass.gain = before===5 ? 6 : 5;
      syncAll();
      const repainted = reads>gainReads && chartKey!==firstKey;
      cur.bass.gain = before;
      return {gainReads,tooltipWrites,repainted};
    } finally {
      tooltip.disconnect();
      for (const prop of test) delete curve[prop];
      cur.gain=existing;
      syncAll();
    }
  });
  check(!work.gainReads && !work.tooltipWrites && work.repainted,'EQ update isolation failed '+JSON.stringify(work));
  // A sidebar or a panel changing width may not fire a window resize.
  const initialWidth = await page.evaluate(()=>$('#curve').width);
  await page.evaluate(()=>{ $('#curve').style.width='76%'; syncAll(); });
  await page.waitForFunction(w=>$('#curve').width<w &&
    $('#curve').width===Math.round($('#curve').clientWidth*devicePixelRatio),initialWidth);
  await page.evaluate(()=>{ $('#curve').style.removeProperty('width'); syncAll(); });
  await page.waitForFunction(w=>$('#curve').width===w,initialWidth);
  await page.emulateMedia({reducedMotion:'reduce'});
  for (const [width,height] of [[1320,900],[1101,1050],[923,592],[390,720],[320,640]]) {
    await page.setViewportSize({width,height});
    await dial.scrollIntoViewIfNeeded();
    const fits = await dial.evaluate(el => {
      const box = el.getBoundingClientRect(), label = el.querySelector('.val').getBoundingClientRect();
      const panel = $('#inputPanel').getBoundingClientRect();
      const [less,more] = $$('#inputPanel [data-boost]').map(b => b.getBoundingClientRect());
      return panel.left <= less.left && less.right <= box.left && box.right <= more.left && more.right <= panel.right &&
        label.width < box.width * .62 &&
        label.height < box.height * .4 && $('#scroll').scrollWidth <= $('#scroll').clientWidth + 1;
    });
    check(fits,'Gain overflows at ' + width + 'x' + height);
  }
  await idle();
  await page.evaluate(async () => {
    takeState(await api('/api/revert',{}));
    if (cur.route!=='guitar') await mixer({guitarOn:true});
    go('guitar');
  });
  await idle();
  const guitar = page.locator('#gBoostDial .dial');
  await guitar.focus();
  const original = await page.evaluate(() => state.applied.guitar.gain);
  const entered = original===13.35 ? 11.25 : 13.25;
  await page.keyboard.type(String(entered)); await key('Enter'); await key('Shift+ArrowUp');
  check(await guitar.evaluate((el,gain) => cur.guitar.gain===gain && +el.getAttribute('aria-valuenow')===gain,
    entered+.1),'Guitar gain precision');
  await page.locator('#gBoostDial .dial-saved').click();
  check(await page.evaluate(() => cur.guitar.gain)===original,'Guitar restore missed the saved reference');
  await expectGain(19.75,'Guitar edits changed microphone gain');
  await idle();
  await page.evaluate(async saved => {
    takeState(await api('/api/revert',{}));
    if (saved.route!=='guitar') await mixer({guitarOn:false});
    await api('/api/preview',{settings:saved});
    takeState(await api('/api/apply',{expectedSettings:saved}));
    go('mic');
  },saved);
}
