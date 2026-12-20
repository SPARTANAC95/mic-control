// Paired recordings are generated in memory. No physical audio or call is opened.
async page=>{
  if(new URL(page.url()).port!=='47827')throw Error('Use the isolated server.');
  const check=(yes,why)=>{if(!yes)throw Error(why);};
  const sent=[];
  page.on('request',req=>{if(req.method()==='POST' && req.postDataBuffer()?.length>4096)sent.push(req.url());});
  await page.click('[data-go=settings]');
  await page.evaluate(()=>{
    window.sinkCalls=[];
    const media=new EventTarget();
    media.getUserMedia=()=>{throw Error('Comparison accessed a microphone');};
    media.enumerateDevices=async()=>[
      {kind:'audiooutput',label:'Headphones (Test)',deviceId:'hp'},
      {kind:'audiooutput',label:'CABLE Input (VB-Audio Virtual Cable)',deviceId:'cable'},
      {kind:'audiooutput',label:'Speakers',deviceId:'speaker'}
    ];
    Object.defineProperty(navigator,'mediaDevices',{value:media});
    Object.defineProperty(AudioContext.prototype,'setSinkId',{value:async function(id){
      sinkCalls.push(id);
      Object.defineProperty(this,'sinkId',{value:id});
    }});
  });
  await page.click('#cableOptions > summary');
  await page.click('#callCheck summary');
  const voice=(delay,amp,seed=31)=>{
    const n=48000*(8+delay), buf=Buffer.alloc(44+n*2);
    buf.write('RIFF');buf.writeUInt32LE(36+n*2,4);buf.write('WAVEfmt ',8);
    buf.writeUInt32LE(16,16);buf.writeUInt16LE(1,20);buf.writeUInt16LE(1,22);
    buf.writeUInt32LE(48000,24);buf.writeUInt32LE(96000,28);buf.writeUInt16LE(2,32);
    buf.writeUInt16LE(16,34);buf.write('data',36);buf.writeUInt32LE(n*2,40);
    let gain=0;
    for(let i=0;i<8*48000;i++){
      if(i%5760===0){seed=(seed*16807)%2147483647;gain=.002+.2*(seed/2147483647)**2;}
      const gap=delay && i>144000 && i<156480;
      buf.writeInt16LE(gap?0:Math.round(32767*amp*gain*Math.sin(i*Math.PI/120)),44+2*(i+delay*48000));
    }
    return {name:delay?'Received.wav':'Local.wav',mimeType:'audio/wav',buffer:buf};
  };
  const choose=async(which,input)=>{
    const select=page.waitForEvent('filechooser');
    await page.click(which);
    await (await select).setFiles(input);
  };
  await choose('#ccLocal',voice(0,1));
  await choose('#ccRemote',voice(1,.5));
  await page.waitForSelector('#ccResult');
  check((await page.innerText('#ccStats')).includes('-6.0 dB'),'Incorrect level change');
  check((await page.innerText('#ccStatus')).includes('Listen near'),'Missing gap');
  check(await page.locator('#ccOutput option').count()===2 && await page.isDisabled('#ccPlay'),'Unsafe output');
  check(await page.isVisible('#ccRange'),'Missing gap selector');
  await page.selectOption('#ccSection','1');
  check(await page.locator('#ccHead').evaluate(el=>parseFloat(el.style.left)>20),'Gap cue did not move');
  await page.selectOption('#ccOutput','hp');
  await page.click('#ccPlay');
  await page.waitForFunction(()=>sinkCalls.length===1 && parseFloat(document.querySelector('#ccHead').style.left)>0);
  await page.click('#ccAfter');
  check(await page.getAttribute('#ccAfter','aria-pressed')==='true','Did not switch');
  check(await page.evaluate(()=>sinkCalls.join()==='hp'),'Changed device to switch versions');
  await page.selectOption('#ccSection','0');
  check((await page.innerText('#ccPlay'))==='Play','Changing range left playback running');
  await page.locator('#callCheck').screenshot({path:'output/call.png'});
  for(const width of [320,375,760,1320]){
    await page.setViewportSize({width,height:840});
    check(await page.locator('#callCheck').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Call check overflow '+width);
  }
  await choose('#ccRemote',voice(1,1,101));
  await page.waitForFunction(()=>document.querySelector('#ccStatus').textContent.includes('No clear match'));
  check(!await page.isVisible('#ccResult'),'Kept invalid comparison');
  await page.click('[data-go=mic]');
  await page.click('[data-go=settings]');
  check(!await page.locator('#callCheck').evaluate(el=>el.open || el.textContent.includes('Received.wav')),'Clips survived leaving Settings');
  check(!sent.length,'Uploaded audio');
}
