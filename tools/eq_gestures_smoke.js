// Real pointer and keyboard events in the disposable browser. No audio devices.
async page => {
  if (new URL(page.url()).origin !== 'http://127.0.0.1:47827') throw Error('Use the isolated fixture.');
  const check = (ok,message) => { if (!ok) throw Error(message); };
  const idle = () => page.waitForFunction(() => !actionBusy && !previewPending && !previewTimer &&
    !queuedUi && !pendingWrites && !pingPending && !$('.app').inert);
  const mouse = page.mouse, key = k => page.keyboard.press(k);
  const point = () => page.evaluate(() => {
    const box = canvas.getBoundingClientRect(), p = handles(box.width,box.height).find(p => p.key==='presence');
    return {x:Math.round(box.left+p.x),y:Math.round(box.top+p.y),step:Math.round((box.height/2-PAD)/DBR)};
  });
  const start = async () => {
    const p = await point();
    await mouse.move(p.x,p.y); await mouse.down();
    check(await page.evaluate(() => drag?.key==='presence' && Studio.selected==='presence' &&
      document.activeElement.matches('.band-cell[data-key=presence] input')), 'Graph did not focus the selected band');
    return p;
  };
  const read = () => page.evaluate(() => cur.presence);
  const expect = async (freq,gain,reason) => {
    const p = await read();
    check(p.freq===freq && p.gain===gain,reason+' (got '+p.freq+' Hz, '+p.gain+' dB)');
  };
  const history = () => page.evaluate(() => JSON.stringify([undoStack,redoStack]));
  const set = async (freq,gain) => {
    await page.evaluate(async ([freq,gain]) => {
      Object.assign(cur.presence,{freq,gain}); changed(); await flushPreview();
    },[freq,gain]);
    await idle();
  };
  await idle();
  const saved = await page.evaluate(async () => {
    takeState(await api('/api/revert',{})); go('mic'); await document.fonts.ready;
    window.eqSyncs = 0; addSync(() => window.eqSyncs++);
    return clone(state.applied);
  });
  await page.locator('#curve').scrollIntoViewIfNeeded();
  let previews = 0;
  page.on('request',r => { if (new URL(r.url()).pathname==='/api/preview') previews++; });

  // Small hand movement, motion past a limit and resetting a flat band must leave A/B intact.
  for (const [freq,gain] of [[2123,1.25],[2100,10],[2123,0]]) {
    await set(freq,gain);
    await page.click('#abBtn'); await idle();
    const before = await history();
    previews = 0;
    await page.evaluate(() => { window.eqSyncs = 0; });
    if (gain===0) {
      const {x,y} = await point(); await mouse.dblclick(x,y);
    } else {
      const {x,y} = await start();
      for (let i=0;i<8;i++) await mouse.move(x,y-(gain===10?12:1)-i%2);
      await mouse.up();
    }
    await idle();
    await expect(freq,gain,'An unchanged gesture rounded an exact setting');
    check(!previews && await page.evaluate(() => bypass && !window.eqSyncs && !drag) &&
      await history()===before,'No-op movement rewrote a preview, changed history or cleared bypass');
  }

  await set(2123,1.25);
  // While listening to the original, an abandoned edit must never briefly
  // send the processed sound to a call. Check the engine as well as the UI.
  await page.click('#abBtn'); await idle();
  const abHistory = await history();
  const original = () => page.evaluate(async () => bypass && state.bypass &&
    (await api('/api/state')).bypass);
  check(await original(),'Expected A/B original before an EQ gesture');
  previews = 0;
  for (const reason of ['escape','focus','pointercancel','lostcapture','return']) {
    const p = await start();
    await mouse.move(p.x,p.y-p.step);
    await expect(2123,2.25,'The EQ drag did not move in A/B');
    if (reason==='escape') {
      await page.waitForFunction(() => performance.now()-histAt>300);
      await key('Escape');
    }
    if (reason==='focus') await page.focus('#voiceCheckBtn');
    if (reason==='pointercancel') await page.evaluate(() =>
      canvas.dispatchEvent(new PointerEvent('pointercancel',{pointerId:drag.id})));
    if (reason==='lostcapture') await page.evaluate(() => canvas.releasePointerCapture(drag.id));
    if (reason==='return') await mouse.move(p.x,p.y);
    await mouse.up(); await idle();
    await expect(2123,1.25,'EQ did not reset in A/B after '+reason);
    check(!previews && await original() && await history()===abHistory,
      'Cancelling EQ changed A/B, history or audible preview after '+reason);
  }
  const {x,y,step} = await start();
  await mouse.move(x+1,y-step);
  await expect(2123,2.25,'Vertical drag changed frequency or snapped gain');
  await page.waitForFunction(() => performance.now()-histAt>650);
  await mouse.move(x,y-2*step); await mouse.up();
  await expect(2123,3.25,'A paused drag stopped tracking');
  await idle();
  check(previews===1 && await page.evaluate(async () => {
    const latest = await api('/api/state');
    return !bypass && !latest.bypass && latest.current.presence.gain===3.25;
  }),'A completed EQ drag in A/B should preview the final value once');
  await key('Control+z'); await expect(2123,1.25,'Paused drag split across undo steps');
  const checkpoint = await history();
  for (const reason of ['escape','focus','pointercancel','lostcapture','return']) {
    await start();
    await mouse.move(x+28,y-1);
    const p = await read();
    check(p.freq>2123 && p.gain===1.25,'Horizontal drag snapped exact gain');
    await page.dispatchEvent('#curve','pointerup',{pointerId:9999});
    check(await page.evaluate(() => !!drag),'Another pointer finished the drag');
    if (reason==='escape') await key('Escape');
    if (reason==='focus') await page.focus('#voiceCheckBtn');
    if (reason==='pointercancel') await page.evaluate(() =>
      canvas.dispatchEvent(new PointerEvent('pointercancel',{pointerId:drag.id})));
    if (reason==='lostcapture') await page.evaluate(() => canvas.releasePointerCapture(drag.id));
    if (reason==='return') { await mouse.move(x,y-160); await mouse.move(x,y); }
    else await mouse.move(x+34,y+8);
    await mouse.up();
    await expect(2123,1.25,'Gesture failed to restore after '+reason);
    check(await history()===checkpoint && await page.evaluate(() => !drag),'History or capture leaked after '+reason);
  }
  await key('Control+y'); await expect(2123,3.25,'Cancellation lost redo');
  await start(); await mouse.move(x+12,y-2*step); await key('Control+z');
  await mouse.move(x+38,y); await mouse.up();
  await expect(2123,3.25,'Stale drag overwrote undo');

  // A second Windows click event can arrive after a small drag, even if its pointer moved.
  for (const [a,b] of [[6,6],[6,0],[0,6]]) {
    const {x,y} = await start();
    await mouse.move(x,y-a); await mouse.up();
    await mouse.move(x,y); await mouse.down({clickCount:2});
    await mouse.move(x,y-b); await mouse.up({clickCount:2});
    check((await read()).gain>0,'Two short gestures reset the band');
  }
  const click = await point(); await mouse.dblclick(click.x,click.y);
  await expect(2123,0,'A deliberate double-click failed to reset only gain');
  await key('ArrowUp'); await expect(2123,.5,'Arrow key did not adjust the selected band');
  const edit = await start();
  await mouse.move(edit.x,edit.y-edit.step);
  await key('Control+s'); await idle(); await mouse.up();
  await expect(2123,1.5,'Saving a held EQ drag cancelled the change');
  check(await page.evaluate(() => !drag && state.applied.presence.gain===1.5 && !state.dirty),
    'Applied EQ differed from the visible setting');
  await page.evaluate(async saved => {
    await api('/api/preview',{settings:saved});
    takeState(await api('/api/apply',{expectedSettings:saved}));
  },saved);
}
