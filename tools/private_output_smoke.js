// Simulated routes only. Never play a clip, open the mic or select a real sink.
async page=>{
  if(new URL(page.url()).origin!=='http://127.0.0.1:47827')throw Error('Use the isolated server.');
  const check=(ok,reason)=>{if(!ok)throw Error(reason);};
  const writes=[];
  page.on('request',r=>{
    const path=new URL(r.url()).pathname;
    if(r.method()==='POST' && path!=='/api/soundboard/warmup')writes.push(path);
  });
  await page.waitForFunction(()=>state && !actionBusy && !pendingWrites && !$('.app').inert);
  await page.evaluate(async()=>{
    const verify=(ok,reason)=>{if(!ok)throw Error(reason);};
    const hp={id:'win-hp',name:'Headphones (USB)',default:true};
    const vb={id:'win-virtual',name:'CABLE Input (VB-Audio Virtual Cable)'};
    const disguised={id:'win-alias',name:'Office',relay:true};
    const render=(deviceId,label,groupId)=>({kind:'audiooutput',deviceId,label,groupId});
    const local=render('hp',hp.name,'local'), cable=render('vb',vb.name,'chat');
    const safe=render('default','Default - '+hp.name,'local');
    const broadcast=render('default','Default - '+vb.name,'chat');
    const defaults={output:'default',outputs:[hp,vb,disguised]};
    const explicit={output:hp.id,outputs:defaults.outputs};
    const empty={output:'default',outputs:[]};
    const appBlocked={output:'default',outputs:[{...hp,default:false},{...vb,default:true}]};
    const requests=[];
    let endpoints=[], enumerations=0;
    Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{
      async enumerateDevices(){++enumerations;return endpoints;},
      async getUserMedia(){throw Error('Checking an output must not access the mic.');}
    }});
    const choose=async(monitor,list,allow,expected,ignore=false)=>{
      endpoints=list;requests.length=0;
      const sink={sinkId:'',async setSinkId(id){requests.push(id);if(!ignore)this.sinkId=id;}};
      let message='';
      try {await routePlayer(sink,monitor);} catch(e){message=e.message;}
      if(allow){
        verify(!message,'Local playback refused: '+message);
        verify(sink.sinkId===expected && requests.length===(expected?1:0),'Unexpected output selected');
      }else{
        verify(message.includes('Settings'),'Unsafe route had no recovery: '+message);
        verify(ignore || requests.length===0,'A blocked output reached the sink selector');
      }
    };
    // Either source can learn of a changed default first. Never use a secret fallback.
    await choose(defaults,[broadcast,cable,local],false);
    await choose(appBlocked,[safe,local,cable],false);
    await choose(defaults,[render('default','Default - Office')],false);
    await choose(defaults,[render('default','Default - Unknown','chat'),cable],false);
    await choose({...defaults,output:disguised.id},[render('alias','Office')],false);
    await choose(explicit,[render('fake',hp.name+' (Loopback)')],false);
    await choose(explicit,[local,{...local,deviceId:'duplicate'}],false);
    await choose(explicit,[local],false,'',true);
    await choose(defaults,[],false);
    await choose(empty,[],false);
    await choose(empty,[safe],true,'');
    await choose({output:'default',outputs:[hp]},[],true,'');
    await choose(defaults,[safe,local,cable],true,'hp');
    await choose({...appBlocked,output:hp.id},[broadcast,local,cable],true,'hp');
    await choose(explicit,[render('a',hp.name+' (abcd:1234)')],true,'a');
    for(const name of ['CABLE In 16ch','CABLE-A Input','VB-CABLE','Line 1 (Virtual Audio Cable)',
                       'Voicemeeter AUX Input','Loopback','Stereo Mix','AudioRelay']){
      await choose(empty,[render('default','Default - '+name)],false);
    }
    for(const name of ['Speakers','Headset (Virtual Surround)','SteelSeries Sonar - Gaming']){
      await choose(empty,[render('default','Default - '+name,'ok'),render('ok',name,'ok')],true,'ok');
    }
    const before=enumerations;
    go('home');
    Object.assign(state.monitor,appBlocked,{on:false});
    renderMonitor();
    for(let i=0;i<20;i++)renderMonitor();
    verify(enumerations===before,'A status refresh requested browser devices');
  });
  await page.setViewportSize({width:390,height:680});
  check(await page.innerText('#stMonitor span')==='Choose output','Unsafe Monitor offered');
  await page.click('#stTest');
  check(await page.evaluate(()=>!recorder && !micOpening && !stream && !cancelTest && page==='settings' &&
    document.activeElement===$('#outSel')),'Test started capture with a blocked output');
  await page.evaluate(()=>go('mic'));
  await page.focus('#stMonitor');
  await page.keyboard.down('Space');
  await page.evaluate(()=>{
    for(const o of state.monitor.outputs)o.default=!o.default;
    renderMonitor();
  });
  await page.keyboard.up('Space');
  await page.evaluate(()=>{
    for(const o of state.monitor.outputs)o.default=!o.default;
    renderMonitor();
  });
  await page.click('#stMonitor');
  check(await page.evaluate(()=>page==='settings' && document.activeElement===$('#outSel')),'Missing output shortcut');
  check(await page.evaluate(()=>Array.from($('#outSel').options,o=>o.disabled).join(',')==='true,false,true'),
    'Blocked output can still be selected');
  check((await page.innerText('#outputHint')).includes('loopback'),'No actionable output explanation');
  check(await page.evaluate(()=>$('#setPhones').scrollWidth<=$('#setPhones').clientWidth+1),'Narrow settings overflow');
  check(!writes.length,'Visiting output settings changed audio.');
}
