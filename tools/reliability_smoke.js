async page => {
  if(new URL(page.url()).port!=='47827') throw Error('Use the isolated server.');
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  await page.waitForFunction(()=>!pingPending && !previewPending && !previewTimer);
  await page.evaluate(()=>{
    const data=clone(state);
    data.current=clone(data.applied);
    data.dirty=data.bypass=data.monitor.on=data.current.mute=data.applied.mute=false;
    data.current.enabled=data.applied.enabled=true;
    data.apo.detached=true;
    const t={blocks:700,elapsedSec:7,recentCpuPct:7.2,peakCpuPct:12.8,peak:0.16,underruns:0,
      queueMs:14,targetMs:23,transferMs:27.2,assemblyMs:3,latencyMs:32,cableFrames:336000,
      micGlitches:0,clippedFrames:0,overruns:0,dropouts:0,crackles:0,repeats:0,clipRuns:0,events:[]};
    window.engineSim=data.live={active:true,available:true,protected:false,smartGate:false,pending:false,
      mutePending:false,error:null,running:true,recoveries:0,pulse:{link:'quiet',pathMs:62.2,alert:{}},
      status:t,game:{active:false,seconds:0}};
    window.fastPolls=0;
    api=async(path,body)=>{
      if(path.startsWith('/api/ping'))return {revision:data.revision,live:clone(data.live)};
      if(path==='/api/state')return clone(data);
      if(path==='/api/live/status'){fastPolls++;return clone(data.live);}
      if(path==='/api/live/game'){
        const active=body.action==='begin';
        return data.live.game={active,blocks:active?150:700,late:2,seconds:active?2:7,peakCpuPct:12.8,maxPathMs:62.2,
          dropouts:0,overBudget:0,cableFrames:336000,signalPackets:651,interruptions:0};
      }
      throw Error('Unexpected audio request '+path);
    };
    takeState(clone(data));LiveEngine.open();
  });
  await page.waitForSelector('#liveHealth');
  check((await page.innerText('#stLive')).includes('quiet'),'Reported speech on silence');
  await page.evaluate(()=>{
    engineSim.pulse.link='signal';
    engineSim.pulse.trend=Array.from({length:60},(_,k)=>[59-k,60+Math.sin(k)*4+(k===44?13:0),7+Math.cos(k)*1.5+(k===44?18:0),k===44?1:0]);
    Object.assign(engineSim.status,{clipRuns:0,renderReserveMs:5,lowPadding:2});
  });
  await page.waitForFunction(()=>fastPolls>0 && document.querySelector('#stLive').innerText.includes('Cable signal'));
  check((await page.innerText('#linkStats')).includes('62.2 ms'),'Missing path estimate');
  check(await page.isVisible('#healthPlot') && (await page.innerText('#healthState')).includes('Extra buffering'),'Missing reserve feedback');
  check((await page.getAttribute('#healthDelay','d')).includes('L'),'Missing delay history');
  await page.click('#gameAction');
  await page.waitForSelector('#gameAction[aria-pressed=true]');
  await page.evaluate(()=>{engineSim.pulse.alert={crackles:3,underruns:2};});
  await page.waitForSelector('#linkAlert');
  check((await page.innerText('#healthState')).includes('Queue interrupted'),'Wrong event diagnosis');
  await page.locator('#liveHealth').screenshot({path:'output/health-detail.png'});
  await page.setViewportSize({width:320,height:820});
  check(await page.locator('#liveHealth').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Live graph overflow');
  await page.setViewportSize({width:1320,height:900});
  check((await page.innerText('#linkAlert')).includes('crackles \u00d7 3'),'Missing warning');
  await page.evaluate(()=>document.querySelector('#liveEngine').scrollIntoView({block:'start'}));
  await page.screenshot({path:'output/health.png'});
  await page.click('#gameAction');
  await page.waitForSelector('#gameAction[aria-pressed=false]');
  check((await page.innerText('#gameHint')).includes('Cable signal confirmed'),'Missing report');
  check((await page.innerText('#gameStats')).includes('Late writes') &&
    (await page.innerText('#gameHint')).includes('covered by the buffer'),'Hidden timing warnings');
  await page.evaluate(()=>{engineSim.pulse={link:'stale'};LiveEngine.onPing(clone(engineSim));});
  check(!await page.isVisible('#healthPlot'),'Kept stale health trend');
  check(!(await page.innerText('#stLive')).includes('Cable signal') && await page.isDisabled('#gameAction'),'Stale signal');
  await page.evaluate(()=>{
    Object.assign(engineSim,{running:false,reconnectSec:12,error:'Waiting for the same device.',pulse:{}});
    LiveEngine.onPing(clone(engineSim));
  });
  check((await page.innerText('#stLive')).includes('12 s'),'Reconnect countdown missing');
  for(const width of [320,390,720,1101,1320]){
    await page.setViewportSize({width,height:810});
    check(await page.evaluate(()=>['#scroll','#liveEngine','#gameCheck','#liveHealth','.status'].every(id=>{
      const e=document.querySelector(id);return e.scrollWidth<=e.clientWidth+2;
    })),'Health display overflow at '+width);
  }
  await page.evaluate(()=>{
    Object.assign(engineSim,{active:false,status:{},lastSession:engineSim.status,error:null,reconnectSec:null});
    LiveEngine.onPing(clone(engineSim));
  });
  check(await page.isVisible('#gameStats') && !await page.isVisible('#liveHealth'),'Game report lost after Stop');
  check(await page.isEnabled('#perfExtended'),'Extended test unavailable');
}