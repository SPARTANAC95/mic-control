async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated test server.');
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  await page.waitForFunction(()=>!pingPending && !previewPending && !previewTimer);
  await page.evaluate(()=>{
    const initial=clone(state);
    Object.defineProperty(navigator, 'clipboard', {value:{writeText:async text=>{window.copiedReport=text;}}});
    initial.current=clone(initial.applied);
    initial.dirty=initial.bypass=initial.monitor.on=false;
    const passed={blocks:800, audioCpuPct:7.3,p99Ms:1.5,maxMs:2.03,missedDeadlines:0,clipped:0,invalid:0};
    const timed={perf:{...passed,overBudget:0},stats:{micGlitches:0,underruns:0,overruns:0,late:1,transferMs:27.2}};
    const reference={medianWallMs:953.5,medianWorkerCpuMs:835.1,peakDbfs:-7.24,rmsDbfs:-33.5,repeatable:true};
    window.fakePerf=initial;
    window.testCalls=[];
    api=async (path,body)=>{
      if(path.startsWith('/api/ping'))return {revision:initial.revision,live:clone(initial.live)};
      if(path==='/api/state')return clone(initial);
      if(path!=='/api/live/check')throw Error('Unexpected test request '+path);
      testCalls.push(body.test);
      const c=body.test==='load'?{kind:'load',busy:true,seconds:1}:
        body.test==='soak'?{kind:'soak',result:{loaded:{...passed,blocks:180000,overBudget:0,repeats:0,dropouts:0,crackles:1},loadWorkers:4}}:
        body.test==='devices'?{kind:'devices',result:{baseline:timed,loaded:timed,loadWorkers:16}}:
        body.test==='compare'?{kind:'compare',result:{runsPerWorker:3,voices:{voiceLab:reference,rustLive:reference},comparison:{exactMatch:true}}}:
        {cancelled:true};
      initial.live.check=c;
      return clone(c);
    };
    window.testLoadResult={kind:'load',result:{baseline:passed,loaded:{...passed,maxMs:3.01},loadWorkers:12,sameOutput:true}};
    Object.assign(initial.live,{active:false,available:true,running:false,check:{},lastSession:{}});
    takeState(clone(initial));
    go('settings');
  });
  await page.click('#cableOptions > summary');
  await page.click('#perfLab summary');
  await page.click('#perfLoad');
  await page.waitForSelector('#perfCancel:visible');
  check(await page.isDisabled('#perfCompare'),'Allowed simultaneous tests');
  await page.click('#perfCancel');
  await page.click('#perfSoak');
  await page.waitForSelector('#perfReport:visible');
  check((await page.innerText('#perfReport')).includes('180000') && (await page.innerText('#perfNote')).includes('4 load threads'),'Missing continuous test report');
  await page.click('#perfDevices');
  await page.waitForSelector('#perfReport:visible');
  check((await page.innerText('#perfReport')).includes('27.2 ms'),'No device timing results');
  await page.click('#perfCompare');
  await page.waitForSelector('#perfReport:visible');
  check((await page.innerText('#perfReport')).includes('953.5 ms'),'No offline results');
  await page.evaluate(()=>{
    const l=fakePerf.live;
    l.check=testLoadResult;
    l.lastSession={blocks:800,elapsedSec:8,crackles:2,dropouts:1,repeats:3,clipRuns:0,overBudget:0,late:4,
      reason:'PRIVATE',events:[{time:'20:03:19',counts:{crackles:2,repeats:3,PRIVATE:12}},{time:'20:03:09',counts:{dropouts:1}}]};
    LiveEngine.onPing(clone(l));
  });
  check((await page.innerText('#perfReport')).includes('3.01 ms'),'No stress results');
  check((await page.innerText('#perfSession')).includes('Last session') && (await page.innerText('#perfHint')).includes('Possible voice artifacts'),'Session lost');
  await page.click('#signalHistory summary');
  const events = await page.innerText('#signalRows');
  check(events.includes('20:03:19') && events.includes('Possible repeats × 3') &&
    events.indexOf('20:03:19')<events.indexOf('20:03:09'),'Missing or unordered session events');
  await page.click('#copySession');
  check(await page.evaluate(()=>copiedReport.includes('20:03:19') && copiedReport.includes('Possible repeats') &&
    !/PRIVATE|Focusrite|Maxwell|Analogue/i.test(copiedReport)), 'Unsafe or missing report');
  await page.screenshot({path:'output/performance.png'});
  for(const width of [320,390,720,1320]){
    await page.setViewportSize({width,height:800});
    check(await page.evaluate(()=>['#scroll','#perfReport','#liveEngine','#perfLab'].every(id=>{
      const n=document.querySelector(id);return n.scrollWidth<=n.clientWidth+2;
    })),'Overflow at '+width);
  }
  await page.evaluate(()=>{
    const l=fakePerf.live;
    Object.assign(l,{active:true,running:true,status:l.lastSession,error:null,pending:false});
    LiveEngine.onPing(clone(l));
  });
  check(await page.isDisabled('#perfLoad') && await page.isDisabled('#perfSoak') && await page.isDisabled('#perfDevices') && await page.isDisabled('#perfCompare'),'Load offered while sending live audio');
  check(await page.evaluate(()=>testCalls.join()==='load,cancel,soak,devices,compare'),'Wrong test controls');
}