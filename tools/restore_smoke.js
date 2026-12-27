// Exercise restore, conflict guards, and undo in a disposable test library.
async page=>{
  if(new URL(page.url()).origin!=='http://127.0.0.1:47827')throw Error('Use an isolated fixture.');
  const check=(ok,label)=>{if(!ok)throw Error(label);};
  const idle=()=>page.waitForFunction(()=>!!state && !actionBusy && !previewPending && !previewTimer &&
    !pendingWrites && !pingPending && !$('.app').inert);
  const send=(path,body)=>page.evaluate(({path,body})=>api(path,body),{path,body});
  const read=()=>send('/api/state');
  const mine='Restored <guest>', add='New preset & second', update='Preset update check';
  const data={app:'Mic Control',applied:{gain:11.25,mute:false},presets:{[mine]:{gain:7},[add]:{gain:9}}};
  const incoming=async()=>{
    await page.evaluate(()=>go('settings'));
    await page.locator('#restoreFile').setInputFiles({name:'Guest <review>.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(data))});
    await page.waitForSelector('.backupSheet');
  };
  const find=(s,name)=>s.presets.find(p=>p.name===name)?.settings?.gain;
  const applyPlan=async()=>{await page.click('#restoreConfirm');await idle();};
  await idle();const start=await read();
  const original=await page.evaluate(async()=>{
    await api('/api/revert',{});
    takeState(await api('/api/mixer',{micMute:true}));
    return clone(cur);
  });
  try{
    await send('/api/presets/save',{name:mine,settings:{gain:3},createOnly:true});
    await incoming();
    check(!await page.isChecked('#restoreReplace') && await page.isChecked('#restoreNew') &&
      await page.isChecked('#restoreMix'),'Restore default would replace saved presets');
    await page.locator('.backupSheet summary').last().click();
    check((await page.innerText('.backupSheet')).includes(mine),'Colliding name was not shown as plain text');
    await page.keyboard.press('Escape');await idle();
    let result=await read();
    check(!find(result,add) && find(result,mine)===3 && result.current.gain===original.gain,'Cancel changed settings');
    await page.setViewportSize({width:320,height:482});await incoming();
    check(await page.evaluate(()=>{const el=$('.backupSheet');return el.scrollWidth<=el.clientWidth+1;}),'Sheet clipped at 320');
    await page.uncheck('#restoreMix');await applyPlan();
    result=await read();
    check(find(result,add)===9 && find(result,mine)===3 && result.current.gain===original.gain && result.current.mute,
      'Adding presets changed the mix or existing presets');
    await page.setViewportSize({width:1320,height:900});await incoming();
    await page.check('#restoreReplace');
    await send('/api/presets/save',{name:mine,settings:{gain:5}});
    await applyPlan();
    result=await read();
    check(find(result,mine)===5 && result.current.gain===original.gain,'Restore silently overwrote another window');
    await incoming();await page.check('#restoreReplace');await applyPlan();
    result=await read();
    check(find(result,mine)===7 && result.current.gain===11.25 && result.applied.gain===original.gain &&
      result.current.mute && result.applied.mute,'Restored sound changed hardware or saved the preview');
    await page.click('#undoBtn');await idle();
    check((await read()).current.gain===original.gain,'Undo did not restore the previous preview');

    await page.evaluate(async name=>{
      takeState(await api('/api/presets/save',{name,settings:{gain:17.5},createOnly:true}));go('mic');
    },update);
    await page.getByRole('button',{name:'Update preset '+update,exact:true}).press('Enter');await idle();
    check(find(await read(),update)===original.gain,'Preset did not update');
    await page.click('#toast button');await idle();
    check(find(await read(),update)===17.5,'Undo did not restore the old preset');
    // An older window cannot overwrite a same-name preset created after its snapshot.
    await page.evaluate(()=>{state.presets=state.presets.filter(p=>p.name!=='Preset update check');syncAll();});
    await page.fill('#micPresetName',update);await page.click('#micSave');await idle();
    check(find(await read(),update)===17.5,'New preset overwrote a preexisting version');
    await page.fill('#micPresetName','');
  }finally{
    await page.evaluate(async({names,start})=>{
      for(const name of names)await api('/api/presets/delete',{name});
      await api('/api/revert',{});
      takeState(await api('/api/mixer',{micMute:start.current.mute}));
      if(start.dirty)await api('/api/preview',{settings:start.current});
    },{names:[mine,add,update],start});
  }
}
