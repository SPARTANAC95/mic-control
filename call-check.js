'use strict';

// Compare two recordings made at the same time. Offsets are file alignment,
// never network latency. Decoding and playback stay inside the local page.
const CallCheck=(()=>{
  const RATE=48000, N=960, MAX=20*RATE;
  const db=x=>20*Math.log10(Math.max(x,1e-7));
  const percentile=(a,q)=>a.slice().sort((x,y)=>x-y)[Math.floor(q*(a.length-1))];
  function envelope(samples) {
    const frames=[];
    for(let i=0;i+N<=samples.length;i+=N) {
      let power=0;
      for(let k=i;k<i+N;k++)power+=samples[k]*samples[k];
      frames.push(db(Math.sqrt(power/N)));
    }
    const top=percentile(frames,.93);
    if(!Number.isFinite(top)||top < -70 || top-percentile(frames,.12)<7)
      throw Error('Use a clear voice recording with pauses between words.');
    return {frames,top,shape:frames.map(x=>Math.max(-32,Math.min(6,x-top)))};
  }

  function compare(a,b) {
    if([a,b].some(x=>x.length<2*RATE || x.length>MAX || !x.every(Number.isFinite)))
      throw Error('Use two clips of 2 to 20 seconds.');
    const A=envelope(a), B=envelope(b);
    const min=Math.min(A.frames.length,B.frames.length);
    // Search all offsets with enough overlap. Correlate log level and its
    // short-term changes, so matching only the leading silence cannot win.
    const scores=[], required=Math.max(100,Math.ceil(.55*min));
    for(let lag=required-A.frames.length;lag<=B.frames.length-required;lag++) {
      const left=Math.max(-lag,0), right=Math.max(lag,0);
      const n=Math.min(A.frames.length-left,B.frames.length-right);
      let x=0,y=0,xx=0,yy=0,xy=0,dx=0,dy=0,dxy=0,active=0;
      for(let i=0;i<n;i++) {
        const u=A.shape[left+i],v=B.shape[right+i];
        x+=u;y+=v;xx+=u*u;yy+=v*v;xy+=u*v;
        if(u>-18 && v>-18)active++;
        if(i>=3) {
          const du=u-A.shape[left+i-3],dv=v-B.shape[right+i-3];
          dx+=du*du;dy+=dv*dv;dxy+=du*dv;
        }
      }
      if(active<45 || dx<700 || dy<700)continue;
      const corr=(xy-x*y/n)/Math.sqrt(Math.max(1,(xx-x*x/n)*(yy-y*y/n)));
      const score=(corr*.52+.48*dxy/Math.sqrt(dx*dy))*(.8+.2*n/min);
      scores.push({lag,left,right,n,score});
    }
    scores.sort((x,y)=>y.score-x.score);
    const best=scores[0];
    if(!best || best.score<.58 || scores.some(s=>Math.abs(s.lag-best.lag)>9 && s.score>best.score-.055))
      throw Error('No clear match. Use the same spoken passage from both ends, with no other voices or music.');
    const {left,right,n}=best;
    const changes=[];
    for(let i=0;i<n;i++) {
      if(A.shape[left+i]>-16 && B.shape[right+i]>-24)
        changes.push(B.frames[right+i]-A.frames[left+i]);
    }
    if(changes.length<12)throw Error('No clear match. Use a longer passage of shared speech.');
    const delta=percentile(changes,.5);
    // Include quiet words that still clear the local noise floor. Exclude
    // low-level room tone even if the other end has a hard silence gate.
    const minimum=Math.max(A.top-28,Math.min(A.top-20,percentile(A.frames,.12)+8));
    const dips=[];
    let run=0;
    for(let i=0;i<=n;i++) {
      const j=right+i;
      const quiet=i<n && A.frames[left+i]>minimum &&
        Math.max(B.frames[j-1]??-140,B.frames[j],B.frames[j+1]??-140)-A.frames[left+i]-delta < -16;
      if(quiet)run++;
      else {
        if(run>=4)dips.push({at:(i-run)*.02,length:run*.02});
        run=0;
      }
    }
    const tracks=[a.subarray(left*N,(left+n)*N),b.subarray(right*N,(right+n)*N)];
    const peaks=tracks.map(v=>v.reduce((p,x)=>Math.max(p,Math.abs(x)),0));
    const gains=[1,10**(-delta/20)];
    const common=Math.min(1,1/gains[1],.84/peaks[0],.84/(peaks[1]*gains[1]));
    return {tracks, gains:gains.map(g=>g*common),peaks,delta,dips,duration:n*.02,lag:best.lag,
      curves:[A.shape.slice(left,left+n),B.shape.slice(right,right+n)]};
  }

  async function decode(file) {
    if(file.size>12*1024*1024)throw Error('Choose a short clip under 12 MB.');
    const context=new OfflineAudioContext(1,1,RATE);
    const data=await context.decodeAudioData(await file.arrayBuffer());
    if(data.duration<2 || data.duration>20.05 || data.numberOfChannels>2)
      throw Error('Choose 2 to 20 seconds of mono or stereo audio.');
    const x=data.getChannelData(0).slice(0,MAX);
    if(data.numberOfChannels===2){
      const y=data.getChannelData(1);
      for(let i=0;i<x.length;i++)x[i]=(x[i]+y[i])*.5;
    }
    return x;
  }

  function create(root,{allowed,canPlay,clearCable}) {
    const panel=document.createElement('details');
    panel.id='callCheck';
    panel.innerHTML=`<summary>Compare received audio</summary>
      <p class="desc">Use two recordings of the same 2–20 seconds. Record only your own voice with permission. Both clips stay on this device. Closing this panel clears them.</p>
      <div class="cc-files">
        <div><b>1 &nbsp; Local cable</b><button class="btn" id="ccLocal">Open local clip</button><span id="ccLocalName">Or use the 8 s preview above</span></div>
        <div><b>2 &nbsp; Received in Discord</b><button class="btn" id="ccRemote">Open received clip</button><span id="ccRemoteName">From the listener’s device</span></div>
      </div>
      <input type="file" id="ccFile" accept="audio/*,.wav,.m4a,.ogg,.flac,.webm" hidden>
      <p class="desc" id="ccStatus" role="status"></p>
      <div id="ccResult" hidden>
        <dl class="live-measures" id="ccStats"></dl>
        <div class="cc-chart"><svg viewBox="0 0 600 96" role="img" aria-label="Aligned speech levels, local above and received below" preserveAspectRatio="none">
          <path id="ccA"/><path id="ccB"/><path id="ccGaps"/></svg><i id="ccHead"></i></div>
        <label id="ccRange" hidden>Listen to
          <select id="ccSection" class="sel" aria-label="Playback section"></select>
        </label>
        <div class="cp-row">
          <div class="seg h" role="group" aria-label="Audition a recording"><button id="ccBefore" aria-pressed="true">Local</button><button id="ccAfter" aria-pressed="false">Received</button></div>
          <select class="sel" id="ccOutput" aria-label="Playback headphones"></select>
          <button class="btn white" id="ccPlay" disabled>Play</button>
        </div>
        <p class="desc" id="ccGuide">Playback is level matched. The graph shows each clip relative to its own loud speech. Offsets between files do not measure network latency.</p>
      </div>
      <div class="cp-row"><button class="btn" id="ccClear" hidden>Clear both clips</button></div>`;
    root.append(panel);
    const el=id=>document.getElementById('cc'+id);
    let clips=[], result=null, index=0, job=null, revision=0, destination=0;
    const pending=[0,0];
    function lock(i,yes) {
      el(i?'Remote':'Local').disabled=yes;
    }
    const tell=(msg,warn=false)=>{
      el('Status').textContent=msg;
      el('Status').classList.toggle('cp-warn',warn);
    };
    function bounds(){
      const dip=result?.dips[Number(el('Section').value)-1];
      if(!dip)return [0,result?.duration || 0];
      return [Math.max(0,dip.at-.65),Math.min(result.duration,dip.at+dip.length+.65)];
    }
    function stop() {
      const old=job; job=null;
      if(old) {
        clearTimeout(old.timeout);cancelAnimationFrame(old.frame);
        for(const s of old.sources){s.onended=null;try{s.stop();}catch{}}
        old.ctx?.close().catch(()=>{});
      }
      el('Head').style.left=(result ? 100*bounds()[0]/result.duration : 0)+'%';
      el('Play').textContent='Play';
      el('Output').disabled=false;
    }
    function select(i) {
      index=i;
      ['Before','After'].forEach((id,k)=>{
        el(id).setAttribute('aria-pressed',String(k===i));
        if(job?.gains[k])job.gains[k].gain.setTargetAtTime(i===k?result.gains[k]:0,job.ctx.currentTime,.008);
      });
    }
    function resetResult() {
      stop(); result=null;
      el('Result').hidden=true;
      el('Output').replaceChildren();
      el('Stats').replaceChildren();
      el('Section').replaceChildren();
      el('Range').hidden=true;
      el('Play').disabled=true;
      el('Head').style.left='0%';
      for(const id of ['A','B','Gaps'])el(id).removeAttribute('d');
      select(0);
    }
    function clear() {
      ++revision; clips=[]; resetResult();
      pending.fill(0);lock(0,false);lock(1,false);
      el('LocalName').textContent='Or use the 8 s preview above';
      el('RemoteName').textContent='From the listener’s device';
      el('File').value='';el('Clear').hidden=true;tell('');
    }
    function draw() {
      const {curves,delta,dips,peaks,duration}=result;
      const fields=[['Aligned audio',duration.toFixed(2)+' s'],['Speech change',(delta>0?'+':'')+delta.toFixed(1)+' dB'],
        ['Possible gaps',String(dips.length)],['Received peak',db(peaks[1]).toFixed(1)+' dBFS']];
      for(const [key,value] of fields) {
        const div=document.createElement('div'),dt=document.createElement('dt'),dd=document.createElement('dd');
        dt.textContent=key;dd.textContent=value;div.append(dt,dd);el('Stats').append(div);
      }
      curves.forEach((line,i)=>{
        const curve=line.map((v,k)=>(k?'L':'M')+(600*k/(line.length-1)).toFixed(1)+' '+(45+48*i-(v+32)).toFixed(1)).join('');
        el(i?'B':'A').setAttribute('d',curve);
      });
      el('Gaps').setAttribute('d',dips.map(d=>'M'+(d.at/duration*600)+' 94h'+(600*d.length/duration)).join(''));
      el('Range').hidden=!dips.length;
      el('Section').replaceChildren(new Option('Full comparison','0'));
      dips.forEach((d,i)=>el('Section').add(new Option(
        'Gap '+(i+1)+' at '+d.at.toFixed(2)+' s ('+Math.round(d.length*1000)+' ms)',String(i+1))));
      const notes=['Speech aligned. Changes can also come from recording gain or the playback device.'];
      if(dips.length)notes.push('Listen near '+dips[0].at.toFixed(2)+' s for a drop in the received clip.');
      if(peaks[1]>=.99999)notes.push('Received audio reaches full scale.');
      tell(notes.join(' '),dips.length>0 || peaks[1]>=.99999);
      el('Result').hidden=false;
      el('Play').disabled=true;
    }
    async function load(i,file,samples) {
      const token=++revision;
      pending[i]=token;lock(i,true);
      resetResult();
      const label=el(i?'RemoteName':'LocalName');
      clips[i]=null;
      label.textContent='Loading…';el('Clear').hidden=false;tell('');
      try {
        const decoded=samples || await decode(file);
        if(pending[i]!==token || !panel.open)return;
        clips[i]=decoded;
        label.textContent=file?.name || 'CABLE Output · 8 s';
        if(!clips[0] || !clips[1])return;
        result=compare(...clips);draw();
      }catch(e){
        if(pending[i]===token){
          if(!clips[i])label.textContent='Choose another clip';
          tell(e.name==='EncodingError'?'Could not decode this file. Try WAV.':e.message,true);
        }
        return;
      }finally{
        if(pending[i]===token)lock(i,false);
      }
      const id=revision;
      const outputs=await navigator.mediaDevices?.enumerateDevices().catch(()=>[])||[];
      if(id!==revision)return;
      const list=outputs.filter(allowed);
      el('Output').replaceChildren(new Option(list.length?'Choose headphones':'No named headphones', ''));
      for(const d of list)el('Output').add(new Option(d.label,d.deviceId));
    }
    async function play() {
      if(job){stop();return;}
      if(!result || !el('Output').value)return;
      if(!canPlay()){tell('Stop the cable test and Monitor first.',true);return;}
      const id=el('Output').value;
      const self=job={sources:[],gains:[]};
      el('Play').textContent='Stop';el('Output').disabled=true;
      self.timeout=setTimeout(()=>{if(job===self){stop();tell('Headphones timed out. Select the output and try again.',true);}},6000);
      try {
        const list=await navigator.mediaDevices.enumerateDevices();
        if(job!==self)return;
        if(!list.some(d=>allowed(d) && d.deviceId===id && d.label===el('Output').selectedOptions[0]?.text))
          throw Error('Check the selected headphones.');
        const ctx=self.ctx=new AudioContext({sampleRate:RATE,sinkId:{type:'none'}});
        await ctx.setSinkId(id);
        if(job!==self)return;
        await ctx.resume();
        if(job!==self)return;
        if(ctx.sinkId!==id || !canPlay())throw Error('Output unavailable. Check the headphones and Monitor.');
        ctx.addEventListener('sinkchange',()=>{if(job===self && ctx.sinkId!==id)stop();});
        for(const [k,samples] of result.tracks.entries()){
          const b=ctx.createBuffer(1,samples.length,RATE);b.copyToChannel(samples,0);
          const source=ctx.createBufferSource(),gain=ctx.createGain();
          source.buffer=b;gain.gain.value=k===index?result.gains[k]:0;
          source.connect(gain).connect(ctx.destination);
          self.gains.push(gain);self.sources.push(source);
        }
        clearTimeout(self.timeout);
        const when=ctx.currentTime+.04;
        self.sources[0].onended=()=>{if(job===self)stop();};
        const [from,to]=bounds();
        for(const source of self.sources)source.start(when,from,to-from);
        function cursor(){
          if(job!==self)return;
          el('Head').style.left=Math.min(100,(from+Math.max(0,ctx.currentTime-when))*100/result.duration)+'%';
          self.frame=requestAnimationFrame(cursor);
        }
        cursor();
      }catch(e){
        if(job===self){stop();tell('Playback stopped. Check the selected headphones and output permission.',true);}
      }
    }
    el('Local').onclick=()=>{destination=0;el('File').click();};
    el('Remote').onclick=()=>{destination=1;el('File').click();};
    el('File').onchange=()=>{
      const f=el('File').files[0];el('File').value='';
      if(f && panel.open)load(destination,f);
    };
    el('Before').onclick=()=>select(0);el('After').onclick=()=>select(1);
    el('Output').onchange=()=>{el('Play').disabled=!el('Output').value;};
    el('Section').onchange=stop;
    el('Play').onclick=play;
    el('Clear').onclick=clear;
    panel.ontoggle=()=>{if(!panel.open)clear();};
    return {
      attach(samples){panel.open=true;load(0,null,samples);clearCable();panel.scrollIntoView({block:'nearest'});},
      leave(){if(panel.open || clips.length){panel.open=false;clear();}},
      stop
    };
  }
  return {compare,create};
})();
if(typeof module!=='undefined' && module.exports)module.exports=CallCheck;
