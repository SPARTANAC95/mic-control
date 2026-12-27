// Local reference take, offline rendering and calibration. The only operations
// that affect the live mic are the bounded measurement and an explicit preview.
const VoiceLab=(()=>{
  'use strict';
  const rate=48000, maxSeconds=20;
  let active=null;
  const waitText='Stay quiet for three seconds. Then follow the cues below or use your own words.';
  // Boundaries are in captured seconds, after the recorder's settling period.
  // These are reading prompts only. Calibration still analyzes the whole take.
  const cues=[
    {end:3,label:'Room',title:'Stay quiet',hint:'Measuring the room. Wait for the first line.'},
    {end:10,label:'Normal',title:'Speak normally',hint:'Use your everyday voice at your usual distance.',
      original:'Brate, je l’ me čuješ kako treba? Evo, pričam kao i svako veče kad smo na Discordu.',
      en:'Hey, can you hear me clearly? This is how I usually sound when we play together.'},
    {end:16,label:'Soft',title:'Speak softly',hint:'Keep the same distance and lower your voice.',
      original:'Sad ću malo tiše, čisto da vidiš čuje li se svaka riječ.',
      en:'I’m speaking quietly now. Can you still hear every word?'},
    {end:maxSeconds,label:'Louder',title:'A little louder',hint:'Finish with a louder phrase. No need to shout.',
      original:'Čekaj, stani! S lijeve strane su, iza zida!',
      en:'Wait, stop! On the left, behind the wall!'}
  ];
  const labels={original:'Original',reference:'Saved sound',current:'Current',variant:'Adaptive',focus:'Neural Focus',classic:'Classic',opus:'Voice chat',custom:'Preset',tuned:'Calibrated'};
  const names=Object.keys(labels);
  const fmt=x=>Number.isFinite(x)?x.toFixed(1):'—';
  const db=x=>x>0?fmt(20*Math.log10(x))+' dBFS':'−∞ dBFS';
  const hh=s=>'0:'+Math.floor(s).toString().padStart(2,'0');
  const describe=v=>v===true?'On':v===false?'Off':typeof v==='number'?fmtDb(v):String(v);
  function monitorStats(s,k) {
    if(!Number.isFinite(s.queueMs)) return '';
    const drop=Number(s.underruns||0), glitches=Number(s.micGlitches||0), clipped=Number(s.clippedFrames||0), invalid=Number(s.invalidFrames||0);
    const clicks=Number(s.suspectedClicks||0), inputClips=Number(s.inputClippedFrames||0);
    const warn=drop||glitches||clipped||invalid||s.resyncs||inputClips||clicks;
    return k('Audio stream',s.rebuffering?'<b class="vl-warn">Refilling buffer</b>':warn?'<b class="vl-warn">Check events below</b>':'<b class="vl-ok">Stable so far</b>')
      + k('Buffer',fmt(s.queueMs)+' ms queued · '+Number(s.resyncs||0)+' resets')
      + (Number.isFinite(s.transferMs)?k('Capture to submit',fmt(s.transferMs)+' ms observed'):'')
      + (Number.isFinite(s.targetMs)?k('Adaptive buffer',fmt(s.targetMs)+' ms target · '+fmt(s.cushionMs)+' ms cushion'):'')
      + (Number.isFinite(s.jitterMs)?k('Timing',fmt(s.jitterMs)+' ms jitter · '+({stable:'Stable',recovering:'Recovering',guarding:'Guarding'}[s.pressure]||'Measuring')):'')
      + k('Input events',inputClips+' clipped frames · '+clicks+' possible clicks')
      + k('Output level',db(s.rms)+' RMS · '+db(s.peak)+' peak')
      + k('Capture gaps',glitches+' events · '+fmt(s.micMissingMs||0)+' ms missing')
      + k('Output events',clipped+' clipped frames · '+invalid+' invalid frames')
      + k('Since start',Number(s.late||0)+' late buffers · '+drop+' underruns');
  }
  function markup(){
    return `<div class="modal-panel vl" role="dialog" aria-modal="true" aria-labelledby="vlTitle">
      <header><div><h3 id="vlTitle">Voice Lab</h3><div id="vlDevice"></div></div>
        <button class="btn" id="vlClose">Close</button></header>
      <div id="vlAlert" role="alert" hidden></div>
      <div class="vl-grid">
        <section class="vl-main">
          <div class="vl-stage">
            <div class="vl-line"><b id="vlCaption">One take, multiple sounds</b><span id="vlClock">0:00 / 0:20</span></div>
            <div class="vl-wave"><canvas id="vlWave" aria-hidden="true"></canvas><i id="vlPlayhead"></i>
              <div id="vlChapters" aria-hidden="true">${cues.map((c,i)=>
                `<span data-length="${c.end-(cues[i-1]?.end||0)} s"`+
                ` style="width:${100*(c.end-(cues[i-1]?.end||0))/maxSeconds}%">${c.label}</span>`).join('')}</div></div>
            <input id="vlSeek" type="range" aria-label="Position in take" min="0" step=".01" max="20" value="0" disabled>
            <div id="vlTransport" hidden><button id="vlPlay" class="btn white">Play</button>
              <button id="vlHome" class="btn" title="Return to the start of speech">Restart</button>
              <label><input type="checkbox" id="vlLoop">Loop</label>
              <label><input type="checkbox" id="vlMatch" checked>Match levels</label></div>
            <div id="vlCueRow" hidden><span>Jump to</span>
              <button class="btn" id="vlQuietSpot" hidden>Quiet words</button>
              <button class="btn" id="vlPeakSpot" hidden>Peak</button>
            </div>
            <div id="vlReview" hidden>
              <div class="vl-review-controls">
                <select class="sel" id="vlSection" aria-label="Playback section"></select>
                <div class="vl-switch" role="group" aria-label="Compare with saved sound">
                  <button id="vlSaved" aria-pressed="false">Saved</button>
                  <button id="vlOther" aria-pressed="false"></button>
                </div>
              </div>
              <small id="vlDifference" role="status"></small>
            </div>
          </div>
          <section id="vlPrep">
            <div class="vl-line">
              <h4 id="vlPrompt" aria-live="polite" aria-atomic="true">20-second microphone check</h4>
              <select id="vlLanguage" class="sel" aria-label="Reading passage" title="Choose a reading passage">
                <option value="original">Original</option><option value="en">English</option>
              </select>
              <span id="vlNext" aria-hidden="true" hidden></span>
            </div>
            <p id="vlGuide">${waitText}</p>
            <div id="vlScript">${cues.slice(1).map(c=>`<div><b>${c.label}</b><span></span></div>`).join('')}</div>
            <div id="vlPrepare">
              <p id="vlNotice" class="vl-warn"></p>
              <button id="vlRecord" class="btn white" aria-describedby="vlGuide vlNotice vlBlocked">Record 20 seconds</button>
              <p id="vlBlocked" hidden></p>
            </div>
            <div id="vlRecording" hidden>
              <button id="vlFinish" class="btn white" disabled>Finish early</button>
              <button id="vlCancel" class="btn">Cancel</button>
              <span id="vlInputPeak"></span>
            </div>
          </section>
          <section id="vlCompare" hidden>
            <div class="vl-line"><h4>Compare sounds</h4><button class="btn" id="vlBlind">Blind test</button></div>
            <div id="vlBlindSetup" hidden><div class="vl-pair"><select class="sel" id="vlA" aria-label="First sound"></select><select class="sel" id="vlB" aria-label="Second sound"></select></div>
              <button class="btn white" id="vlShuffle">Shuffle and hide names</button></div>
            <div id="vlHidden" hidden><div class="vl-pair"><button data-blind="0">A</button><button data-blind="1">B</button></div>
              <p id="vlBlindPeak" class="vl-warn" hidden>At least one sound reached 0 dBFS before playback trim. Listen for clipping.</p>
              <button class="btn white" id="vlReveal">Reveal sounds</button></div>
            <div id="vlNormal">
              <div id="vlTracks">${names.map(key=>`<button data-track="${key}" aria-pressed="false" disabled><b>${labels[key]}</b><small>Waiting</small></button>`).join('')}</div>
              <label class="vl-label" for="vlPreset">Compare a preset</label><select class="sel" id="vlPreset"></select>
              <p id="vlDetail"></p>
              <div id="vlPeaks" hidden>
                <div class="vl-line"><h4>Sample peaks</h4><span>Before playback trim</span></div>
                <div id="vlDryPeak"><span>Original</span><i><b></b></i><strong></strong></div>
                <div id="vlMixPeak"><span></span><i><b></b></i><strong></strong></div>
              </div>
              <button class="btn" id="vlRetry" hidden>Retry rendering</button>
            </div>
            <p id="vlRevealText" role="status"></p>
          </section>
        </section>
        <aside>
          <div id="vlStart">
            <h4>Use a reference take</h4>
            <p>Load a dry recording to compare presets without opening your microphone. A processed file will have effects applied twice.</p>
            <div id="vlReferenceBox" hidden>
              <button class="btn" id="vlReference">Open saved take</button>
              <p>Compare your saved sound with the current mix using the same recording.</p>
            </div>
            <input id="vlFile" type="file" accept="audio/*,.wav,.flac,.m4a,.ogg,.webm" hidden>
            <button class="btn" id="vlImport">Open audio file</button>
            <label class="vl-label"><input id="vlRoom" type="checkbox" checked>First 3 seconds are room tone</label>
            <p>WAV recommended. The first 20 seconds are used. Without room tone, you can compare sounds but calibration stays off.</p>
            <hr>
            <h4>What you'll hear</h4>
            <label class="vl-label" id="vlNativeRow"><input id="vlNative" type="checkbox">Compare Rust Live profiles</label>
            <p>Compare your mic settings with Studio Classic, saved presets and a mono Opus simulation. Rust Live includes Neural Focus with RNNoise.</p>
            <p>Use headphones. The comparison cannot reproduce Discord filters, network loss or another listener’s setup.</p>
          </div>
          <div id="vlResults" hidden>
            <h4>Voice calibration</h4>
            <div id="vlStats"></div>
            <p id="vlAdvice"></p>
            <div id="vlWarnings"></div>
            <div id="vlOptions"></div>
            <div id="vlActions" hidden>
              <button class="btn white" id="vlAudition">Compare checked changes</button>
              <button class="btn" id="vlPreview">Preview on live mic</button>
              <p id="vlPreviewHelp">Preview sends the checked changes to other apps. Use Apply in the mixer to keep them or Revert to undo.</p>
              <div class="vl-profile"><input id="vlName" maxlength="40" aria-label="New calibrated preset" placeholder="Profile name"><button class="btn" id="vlSave">Save preset</button></div>
            </div>
          </div>
          <div id="vlBlindHelp" hidden><h4>Listen without labels</h4><p>Choose A or B while playing. Switch at the same point in the take. Reveal both names when you’ve picked a favourite.</p></div>
        </aside>
      </div>
      <footer><span id="vlStatus" role="status">New takes stay in memory until you close Voice Lab or save a WAV.</span>
        <button id="vlMixExport" class="btn white" hidden title="Export the whole selection at its rendered level, without playback matching">Save selected WAV</button>
        <button id="vlExport" class="btn" hidden>Save original WAV</button>
        <button id="vlReset" class="btn" hidden>New take</button></footer>
    </div>`;
  }
  function open(compareProfiles=false) {
    if(active || !state || actionBusy || $('.modal')) return;
    if(recorder || micOpening || !player.paused || $('#stTest').disabled) return toast('Finish your mic test first.');
    const quick=compareProfiles==='saved-direct';
    if(quick && !state.voiceReference)return toast('No saved take on this PC. Open Voice Lab to compare an audio file.');
    if(quick && (state.live?.active || !micConnected()))return toast('Connect the Windows microphone to compare its sound.');
    if(quick && state.monitor.on)return toast('Turn off Monitor before comparing your voice.');
    if(quick && (bypass || state.voiceMeasuring))return toast('Finish the microphone measurement or bypass first.');
    const appliedOnly=quick && state.live?.protected && state.dirty;
    if(quick && (appliedOnly?state.applied:cur).mute)return toast('Your current mix is muted. Unmute it to compare both sounds.');
    const prior=document.activeElement, modal=document.createElement('div');
    modal.className='modal voice-lab';modal.innerHTML=markup();
    document.body.append(modal);$('.app').inert=true;
    const el=id=>$('#vl'+id,modal), hide=(id,yes=true)=>{el(id).hidden=yes;};
    const script=$$('#vlScript>div',modal), chapters=$$('#vlChapters span',modal);
    function passage(){
      const english=el('Language').value==='en';
      script.forEach((line,i)=>{
        const words=$('span',line);
        words.lang=english?'en':'sr-Latn';
        words.textContent=cues[i+1][english?'en':'original'];
      });
    }
    if(store.get('voicePassage','original')==='en')el('Language').value='en';
    el('Language').onchange=()=>{
      if(capture)return;
      passage();
      store.set('voicePassage',el('Language').value);
    };
    passage();
    function resetCues(recording){
      modal.classList.toggle('vl-reading',recording);
      hide('Language',recording);
      hide('Next');
      for(const row of [...script,...chapters])row.removeAttribute('aria-current');
    }
    function readCue(run,t){
      if(t<run.nextTick)return;
      const stage=cues.findIndex(c=>t<c.end);
      if(stage<0)return;
      const cue=cues[stage];
      if(run.stage!==stage){
        run.stage=stage;
        el('Prompt').textContent=cue.title;
        el('Guide').textContent=cue.hint;
        el('Caption').textContent=stage?'Recording voice':'Room tone';
        chapters.forEach((item,i)=>i===stage?item.setAttribute('aria-current','step'):item.removeAttribute('aria-current'));
        script.forEach((item,i)=>i===stage-1?item.setAttribute('aria-current','step'):item.removeAttribute('aria-current'));
      }
      run.nextTick=Math.floor(t)+1;
      syncProp(el('Next'),'hidden',false);
      el('Next').textContent=(stage===cues.length-1?'Ends in ':'Next in ')+Math.ceil(cue.end-t)+' s';
    }
    const say=text=>{el('Status').textContent=text;};
    const alert=text=>{el('Alert').textContent=text;hide('Alert',!text);if(text) $('.vl',modal).scrollTop=0;};
    const settings=clone(appliedOnly?state.applied:cur), dev=currentDevice(), device=state.deviceId;
    const detached=!!state.apo.detached;
    hide('NativeRow',!state.live?.available);
    hide('ReferenceBox',!state.voiceReference);
    const adaptive=!!state.live?.adaptive, smartGate=adaptive || !!state.live?.smartGate;
    const focusEnabled=adaptive && !!state.live?.focus && settings.denoise?.model==='rnnoise';
    const focusPair=compareProfiles==='focus' || (focusEnabled && compareProfiles!==true);
    // An inactive cable's Adaptive setting must not override the direct input.
    el('Native').checked=!quick && !!state.live?.available && (compareProfiles===true || compareProfiles==='focus' || !!state.live?.active || (detached && smartGate));
    const directGate=!!(state.apo.smartGate && state.apo.smartAvailable && dev?.rate===rate &&
      settings.denoise?.on && settings.denoise.model==='df3' && settings.gate?.on && settings.enabled);
    const usesSmartGate=()=>el('Native').checked ? smartGate && settings.enabled && settings.gate?.on : directGate;
    const compareBoth=()=>el('Native').checked && settings.enabled;
    const compareFocus=()=>compareBoth() && settings.denoise?.on && settings.denoise.model==='rnnoise';
    const profileIds=['current','variant','focus'];
    // Keep the current slot tied to the actual profile for calibration and Opus.
    function renderer(id,profile=settings) {
      if(!el('Native').checked)return 'current';
      if(id==='variant')return adaptive?'standard':'adaptive';
      if(id==='focus')return focusEnabled?'adaptive':'focus';
      if(!adaptive)return 'standard';
      return focusEnabled && profile.enabled && profile.denoise?.on && profile.denoise.model==='rnnoise'?'focus':'adaptive';
    }
    const titles={standard:'Standard',adaptive:'Adaptive',focus:'Neural Focus'};
    const soundLabel=id=>compareBoth() && profileIds.includes(id) ? titles[renderer(id)] : labels[id];
    if(state.live?.protected) {
      el('Preview').textContent='Stage changes';
      el('PreviewHelp').textContent='Protected mode keeps your applied sound live until you choose Apply.';
    }
    const input=detached ? ['guitar','in1'].includes(settings.route)?1:settings.route==='in2'?2:0 : 0;
    el('Notice').textContent=state.live?.active?
      'This records the physical microphone. Rust Live keeps sending audio to the cable. Mute your call and use headphones first.':detached?
      'Mic Control is disconnected. Recording uses the Windows input'+(input?' (Input '+input+')':'')+' and keeps processing disconnected. Use headphones and mute yourself in calls first.':
      'Mute yourself in calls first. Recording temporarily bypasses Mic Control effects in every app. Keep your usual mic gain and distance.';
    const config=Studio.voicePresets(state.presets).filter(p=>!p.fixedLevel||p.name!=='Studio Classic');
    const classic=Studio.voicePresets(state.presets).find(p=>p.fixedLevel&&p.name==='Studio Classic');
    const currentName=appliedOnly?'Applied settings':$('#micCustom [aria-pressed=true], #micBuiltins [aria-pressed=true]')?.textContent || 'Custom sound';
    const selectedPreset=()=>config[Number(el('Preset').value)];
    for(const [i,p] of config.entries()) el('Preset').add(new Option(p.name,String(i)));
    el('Preset').value=String(Math.max(0,config.findIndex(p=>p.fixedLevel&&!p.settings.denoise.on)));
    el('Device').textContent=[dev?.adapter,dev?.name,currentName].filter(Boolean).join('  ·  ');
    let closed=false, capture=null, take=null, room=true, analysis=null, context=null, worker=null, workId=0;
    let version=0, duration=20, selected='original', blind=null, controller=new AbortController();
    let review=null, excerpt=null;
    let loading=false, saving=false, quality=[], peakBars=[], timer=0;
    const tracks=new Map(), jobs=new Map(), calls=new Map(), errors=new Map();
    const trackBtn=id=>$('[data-track="'+id+'"]',modal);
    const presetSound=p=>{
      const out=clone(p.settings);
      if(p.builtin && !p.fixedLevel) {out.gain=settings.gain;out.gate.thresh=settings.gate.thresh;}
      out.enabled=true;return out;
    };
    const issue=()=>{
      if(!dev || device!==state.deviceId || (!detached && !micConnected())) return 'Connect your selected mic in Settings before recording.';
      if (settings.route==='in2' && dev.channels===1) return 'Input 2 is unavailable. Choose a stereo device or switch to Input 1.';
      if(!detached && state.live?.protected) return 'Protected mode keeps processing on. Import a dry recording or turn off protection to record.';
      if(!detached && cur.mute) return 'Unmute the microphone before recording.';
      if(!detached && cur.route==='guitar' && !cur.guitar.mute) return 'Mute Guitar in the bottom bar to isolate your voice.';
      if(state.monitor?.on) return 'Turn off Monitor in the bottom bar before recording.';
      if(!window.AudioWorkletNode) return 'Recording needs Chrome or Edge with AudioWorklet support.';
      return '';
    };
    const ready=()=>{
      const reason=issue();
      syncProp(el('Record'),'disabled',!!reason||loading);
      syncProp(el('Blocked'),'hidden',!reason);
      syncProp(el('Blocked'),'textContent',reason);
      for(const id of ['Import','Reference','Native','Room','Language'])syncProp(el(id),'disabled',loading);
    };
    function rpc(action, data) {
      if (closed) return Promise.reject(Error('Closed.'));
      if(!worker) {
        const w=worker=new Worker('/voice-worker.js');
        w.onmessage=({data:{id,result,error}})=>{
          const cb=calls.get(id);if(!cb)return;
          calls.delete(id);error?cb.reject(Error(error)):cb.resolve(result);
        };
        w.onerror=()=>{if(w===worker) stopWorker('Voice analysis could not start. Reopen Voice Lab.');};
      }
      return new Promise((resolve,reject)=>{
        const id=++workId;
        calls.set(id,{resolve,reject});
        try { worker.postMessage({id,action,room,...data}); }
        catch(e) { calls.delete(id);reject(e); }
      });
    }
    function stopWorker(message='Cancelled.') {
      worker?.terminate();worker=null;
      for(const cb of calls.values()) cb.reject(Error(message));
      calls.clear();
    }
    function inspectPing(r) {
      if(closed)return;
      if(!take && !capture)ready();
      if(capture?.recording && (r.monitor?.on || (detached ? !r.detached : r.muted || r.micConnected===false || r.voiceMeasuring===false)))
        cancel('Input or monitoring changed. Please record again.');
      if(playing && r.monitor?.on) {pause();say('Listening stopped because monitoring turned on.');}
    }
    active={inspectPing,get measuring(){return !!capture?.token;}};
    function audio() {
      if(!context || context.state==='closed'){
        const ac=context=new AudioContext({sampleRate:rate,latencyHint:'interactive',...(quick?{sinkId:{type:'none'}}:{})});
        if(quick)ac.addEventListener('sinkchange',()=>{
          if(!closed && playing && ac.sinkId!==el('Output').value)deviceChange();
        });
      }
      return context;
    }
    const clock=t=>{
      syncProp(el('Clock'),'textContent',hh(t)+' / '+hh(duration));
      el('Playhead').style.left=clamp(t/duration*100,0,100)+'%';
      if(!el('Seek').disabled)el('Seek').value=t;
    };
    function draw() {
      const c=el('Wave'), box=c.getBoundingClientRect(), dpr=Math.min(devicePixelRatio,2);
      if(!box.width)return;
      const w=box.width,h=box.height;
      // Keep one bitmap across recorder ticks. Reset the transform after a resize.
      syncProp(c,'width',Math.round(w*dpr));syncProp(c,'height',Math.round(h*dpr));
      const g=c.getContext('2d');g.setTransform(dpr,0,0,dpr,0,0);g.clearRect(0,0,w,h);
      if(room) {g.fillStyle='#62deca0b';g.fillRect(0,0,w*3/duration,h);}
      if(excerpt) {
        g.fillStyle='#848ffb2e';
        g.fillRect(w*excerpt.start/duration,0,w*(excerpt.end-excerpt.start)/duration,h);
      }
      for(const dip of review?.report?.dips || []) {
        const x=w*dip.first/duration, span=Math.max(2,w*(dip.last-dip.first)/duration);
        g.fillStyle='#f4ad463d';g.fillRect(x,0,span,h);
        g.fillStyle='#ffc171';g.fillRect(x,0,span,3);
      }
      g.strokeStyle='#ccd6fa1a';g.lineWidth=1;g.beginPath();
      for(let i=1;i<duration;i++){const x=i*w/duration;g.moveTo(x,0);g.lineTo(x,i%5===0?h:6);}
      g.moveTo(0,h/2);g.lineTo(w,h/2);g.stroke();
      for(let i=0;i<peakBars.length;i++) {
        const [time,peak]=peakBars[i];
        const amplitude=Math.min(1,Math.sqrt(peak))*h*.43;
        g.fillStyle=peak>=.999?'#ff8293':time<3&&room?'#65dfc9':'#aeb9ff';
        g.fillRect(Math.floor(time*w/duration),h/2-amplitude,Math.max(1,w/600-.35),Math.max(1,amplitude*2));
      }
    }
    const resize=new ResizeObserver(draw);resize.observe(el('Wave'));
    function makeWave(data) {
      peakBars=[];
      const step=Math.max(1,Math.floor(data.length/600));
      for(let i=0;i<data.length;i+=step){
        let peak=0;
        for(let j=i;j<Math.min(i+step,data.length);j++) peak=Math.max(peak,Math.abs(data[j]));
        peakBars.push([i/rate,peak]);
      }
      draw();
    }

    // Get permission before entering measurement bypass. A unique lease restores
    // the exact previous A/B state on success, cancel, unplug or window loss.
    function dropInput(run) {
      clearTimeout(run.limit);
      if(run.node) {
        run.node.port.onmessage=null;run.node.port.postMessage('cancel');
        run.node.port.close();run.node.disconnect();run.node=null;
      }
      run.source?.disconnect();run.source=null;
      if(cancelRecording===run.lost) cancelRecording=null;
      if(!run.keep && run.request===micRequest) releaseMic();
    }
    function cancel(message) {
      const run=capture;if(!run)return;
      run.cancelled=true;run.reason=message;run.cancelOpen?.();
      run.reject?.(Error(message||'Recording cancelled.'));
      dropInput(run);say('Restoring microphone settings…');
    }
    async function record() {
      if(loading || take || capture || closed) return;
      if(issue()){alert(issue());ready();return;}
      Studio.stopTuner();alert('');
      const run=capture={keep:!!(stream?.active || micOpening)};
      retainAudio('lab',true);
      const setup=async (pending, bounded=false)=>{
        let timeout;
        try{
          return await Promise.race([pending,new Promise((resolve,reject)=>{
            run.cancelOpen=()=>resolve(false);
            if(bounded)timeout=setTimeout(()=>reject(Error('Audio setup took too long. Check the microphone and retry.')),6000);
          })]);
        }finally{clearTimeout(timeout);run.cancelOpen=null;}
      };
      room=true;loading=true;ready();
      hide('Start');hide('Prepare');hide('Recording',false);resetCues(true);
      el('Finish').disabled=true;el('Prompt').textContent='Preparing microphone…';
      el('Guide').textContent='Stay quiet while the microphone opens.';
      el('InputPeak').textContent='';el('InputPeak').classList.remove('vl-warn');
      el('Caption').textContent='Opening input';say('Waiting for microphone access.');
      $('.vl',modal).scrollTop=0;
      el('Cancel').focus({preventScroll:true});
      let result, failure='';
      try {
        await flushPreview();
        if(run.cancelled)return;
        const opening=ensureMic();run.request=micRequest;
        const access=await setup(opening);
        if(run.cancelled)return;
        if(!access)throw Error('Check microphone permission and input in Settings.');
        if(run.cancelled)return;
        run.lost=cancelRecording=()=>cancel('Microphone disconnected.');
        const ac=audio();await setup(ac.resume(),true);
        if(run.cancelled)return;
        if(!ac.audioWorklet)throw Error('Recording requires AudioWorklet support. Try opening Studio in Edge or Chrome.');
        if(!ac.labLoaded){
          await setup(ac.audioWorklet.addModule('/voice-capture.js'),true);
          if(!run.cancelled)ac.labLoaded=true;
        }
        if(run.cancelled)return;
        run.source=ac.createMediaStreamSource(stream);
        run.node=new AudioWorkletNode(ac,'voice-capture',{numberOfInputs:1,numberOfOutputs:0});
        run.source.connect(run.node);
        if(detached){
          const before=await api('/api/state');
          if(!before.apo.detached || before.deviceId!==device || before.monitor?.on)
            throw Error('Your device or processing changed. Reopen Voice Lab.');
        }else{
          const lease=await api('/api/voice/begin',{duration:maxSeconds,deviceId:device});
          run.token=lease.token;
          if(!run.token)throw Error('Voice Lab could not confirm measurement mode.');
          bypass=state.bypass=true;syncAll();
        }
        if(run.cancelled)return;
        run.recording=true;
        // The recorder discards its settling period. Wait for the first audio
        // timestamp before counting down the three seconds of room noise.
        el('Prompt').textContent='Stay quiet';
        el('Caption').textContent='Room tone';
        say(state.live?.active?'Recording the raw mic. Rust Live is still active.':detached?'Mic Control stays disconnected.':'Original input is active for other apps.');
        result=await new Promise((resolve,reject)=>{
          run.reject=reject;
          run.limit=setTimeout(()=>reject(Error('Audio clock stalled. Check the device and retry.')),25500);
          run.node.onprocessorerror=()=>reject(Error('The recorder stopped. Try again.'));
          run.node.port.onmessage=({data})=>{
            if(run.cancelled)return;
            if(data.error){reject(Error(data.error));return;}
            if(data.samples){resolve(data.samples);return;}
            const t=data.time;
            readCue(run,t);
            if(t>=3 && data.peak>(run.highest || 0)){
              run.highest=data.peak;
              const peak=el('InputPeak');
              peak.classList.toggle('vl-warn',data.peak>=.944);
              peak.textContent=data.peak>=.99996?'Full scale · lower mic gain':'Input peak '+db(data.peak);
            }
            if(t>=6 && !run.finishAllowed){run.finishAllowed=true;el('Finish').disabled=false;}
            clock(t);peakBars.push([t,data.peak]);draw();
          };
          run.node.port.postMessage({arm:true,input});
        });
      } catch(e){failure=e.message;}
      finally {
        run.recording=false;dropInput(run);
        if(detached && result && !closed) {
          try {
            const after=await api('/api/state');
            if(!after.apo.detached || after.deviceId!==device || after.monitor?.on) failure='The input changed during the take. Please try again.';
          } catch {failure='Could not confirm the selected input. Please try again.';}
        }
        if(run.token) {
          try {
            const resp=await api('/api/voice/end',{token:run.token});
            bypass=state.bypass=resp.bypass;
            state.latency=resp.latency;state.guitarLatency=resp.guitarLatency;
            if(!resp.restored) failure='Measurement was interrupted. Check the live mic state and try again.';
          } catch {
            failure='Could not confirm microphone restoration. Check A/B before unmuting in your call. The engine has a 30-second timeout.';
            toast(failure,9000);
          }
        }
        capture=null;loading=false;resetCues(false);syncAll();
        if(!closed){
          if(result && !run.cancelled && !failure) startTake(result,input?'Input '+input:'Microphone');
          else {
            reset();alert(run.reason||failure||'');
            (el('Record').disabled?el('Close'):el('Record')).focus({preventScroll:!!(run.reason||failure)});
          }
        }
        retainAudio('lab',!!take && !closed);
        run.done?.();
      }
    }
    // A local import never opens a mic or changes the system path.
    async function importFile(file) {
      if(!file || loading || take || closed)return;
      const generation=version;
      alert('');loading=true;ready();say('Reading the reference audio…');
      try{
        if(file.size>32*1024*1024)throw Error('Choose a short audio file under 32 MB.');
        const data=await file.arrayBuffer();if(closed || version!==generation)return;
        const decoded=await new OfflineAudioContext(1,1,rate).decodeAudioData(data);
        if(closed || version!==generation)return;
        if(decoded.numberOfChannels>2) throw Error('Choose a mono or stereo recording.');
        const count=Math.min(decoded.length,rate*maxSeconds), left=decoded.getChannelData(0);
        room=el('Room').checked;
        if(count<(room?6:0.5)*rate) throw Error(room?'Use six seconds or more, or uncheck the room tone option.':'Choose a clip of at least half a second.');
        const mono=left.slice(0,count);
        if(decoded.numberOfChannels===2){
          const right=decoded.getChannelData(1);
          // Common interface recordings contain a mic on one input and a silent second input.
          let a=0,b=0;
          for(let i=0;i<count;i++){a+=left[i]**2;b+=right[i]**2;}
          if(a<b*.0001) mono.set(right.subarray(0,count));
          else if(b>=a*.0001) for(let i=0;i<count;i++) mono[i]=(mono[i]+right[i])*.5;
        }
        startTake(mono,file.name+(decoded.duration>20.01?' · first 20 s':''));
      } catch(e){
        if(!closed){alert(e.name==='EncodingError'?'This file could not be decoded. Export a WAV and try again.':e.message);say('No audio loaded.');}
      } finally {loading=false;el('File').value='';ready();}
    }
    async function openReference(){
      if(!state.voiceReference || loading || take || closed)return;
      const generation=version;
      alert('');loading=true;ready();say('Opening your saved take on this PC.');
      try{
        const signal=AbortSignal.any([controller.signal,AbortSignal.timeout(10000)]);
        const res=await fetch('/api/voice/reference',{method:'POST',headers:{'X-Mic-Control':'1'},signal});
        if(!res.ok)throw Error((await res.json().catch(()=>({}))).error||'Saved take unavailable.');
        const bytes=await res.arrayBuffer();
        if(closed || version!==generation)return;
        const count=bytes.byteLength/8;
        if(!Number.isInteger(count) || count<.4*rate || count>22*rate)throw Error('Incomplete saved take.');
        const samples=new Float32Array(bytes,0,count), saved=new Float32Array(bytes,count*4,count);
        if(!samples.every(v=>Number.isFinite(v)&&Math.abs(v)<=8) ||
           !saved.every(v=>Number.isFinite(v)&&Math.abs(v)<=1) || !saved.some(v=>Math.abs(v)>.00001))
          throw Error('Saved take contains unusable audio.');
        room=el('Room').checked && count>=6*rate;
        if(quick)await preparePair(samples,saved);
        else startTake(samples,'Dry recording',saved);
      }catch(e){
        if(!closed && version===generation){
          if(quick){take=null;tracks.clear();hide('QuickRetry',false);el('Caption').textContent='Comparison unavailable';}
          alert(e.message);say('No audio loaded.');
        }
      }finally{loading=false;if(!closed)ready();}
    }
    el('Reference').onclick=openReference;
    el('Record').onclick=record;
    el('Finish').onclick=()=>{el('Finish').disabled=true;capture?.node?.port.postMessage('finish');};
    el('Cancel').onclick=()=>cancel('');
    el('Import').onclick=()=>el('File').click();
    el('File').onchange=()=>importFile(el('File').files[0]);


    // Direct A/B is deliberately narrower than the full lab. Render just one
    // candidate, match only this pair. Opening the comparison needs no mic access or bypass.
    let sinkRequest=0;
    const namedHeadphones=d=>d.kind==='audiooutput' && d.deviceId && d.label &&
      !['default','communications'].includes(d.deviceId) &&
      !/cable|virtual|voicemeeter|loopback|sonar|stereo mix|soundboard|audio relay|vb-audio/i.test(d.label) &&
      (/\b(headphones?|headsets?|earphones?|earbuds?|airpods|audeze maxwell)\b/i.test(d.label));
    async function devices(){
      try{return await navigator.mediaDevices.enumerateDevices();}
      catch{return [];}
    }
    async function revealOutputs(){
      const media=navigator.mediaDevices, button=el('RevealOutputs');
      if(button.disabled || closed)return;
      pause();
      button.disabled=true;
      const picker=!!media?.selectAudioOutput;
      try {
        let target;
        if(picker){
          target=await media.selectAudioOutput();
          if(closed)return;
          if(!namedHeadphones(target))throw Error('Select a named headphone output. Speakers and virtual cables are excluded.');
        }else{
          // Only on an explicit click. Some WebView2 profiles hide output names
          // until mic access is granted. Stop immediately even if the panel closed.
          const grant=await media.getUserMedia({audio:true});
          grant.getTracks().forEach(track=>track.stop());
          if(closed)return;
        }
        await refreshHeadphones(target?.deviceId);
        if(closed)return;
        if(!el('Output').options[1])throw Error('Headphones are still hidden. Check audio permissions and reconnect your headphones, then refresh.');
        if(el('Output').value)alert('');
      }catch(e){
        if(!closed)alert(e.name==='NotAllowedError'?
          'Permission was declined. Check the audio permissions for Mic Control, then refresh.':e.message || 'Could not list headphones.');
      }finally{button.disabled=false;}
    }
    async function refreshHeadphones(preferred){
      const seq=++sinkRequest, menu=el('Output'), previous=menu.value;
      const all=await devices(), list=all.filter(namedHeadphones);
      if(closed || seq!==sinkRequest)return;
      const picker=!!navigator.mediaDevices?.selectAudioOutput;
      const hidden=!list.length && !all.some(d=>d.kind==='audiooutput' && d.label && d.deviceId);
      const reveal=hidden && (picker || !!navigator.mediaDevices?.getUserMedia);
      hide('RevealOutputs',!reveal);
      el('RevealOutputs').textContent=picker?'Choose headphones':'Allow brief mic access';
      menu.replaceChildren(new Option(list.length?'Choose headphones':'No named headphones',''));
      for(const d of list)menu.add(new Option(d.label,d.deviceId));
      if(preferred && list.some(d=>d.deviceId===preferred))menu.value=preferred;
      else if(previous && list.some(d=>d.deviceId===previous))menu.value=previous;
      else if(!previous){
        const m=state.monitor;
        const label=m.outputs?.find(o=>o.id===m.output)?.name?.toLowerCase();
        const matches=label?list.filter(d=>d.label.toLowerCase()===label || d.label.toLowerCase().startsWith(label+' ')):[];
        if(matches.length===1)menu.value=matches[0].deviceId;
      }
      el('OutputHelp').textContent=reveal ? (picker?'Choose your headphones to reveal the output.':
        'Device names are hidden. Allow brief mic access to reveal them. The mic closes immediately without recording.') :
        !list.length?'Connect headphones, then refresh. Speakers and virtual cables are excluded.' :
        menu.value?'':'Choose headphones for this comparison. Your Windows output stays unchanged.';
      hide('OutputHelp',!el('OutputHelp').textContent);
    }
    function openQuick(){
      modal.classList.add('vl-quick');
      el('Title').textContent='Compare your voice';
      el('Caption').textContent='Preparing your saved take';
      el('Device').textContent=[dev?.name,settings.enabled?currentName:'Effects off',directGate?'Smart Gate':''].filter(Boolean).join(' \u00b7 ');
      hide('Prep');hide('Start');hide('Chapters');
      el('Clock').textContent='';
      el('Saved').setAttribute('aria-keyshortcuts','A');
      el('Other').setAttribute('aria-keyshortcuts','B');
      $('.vl-stage',modal).insertAdjacentHTML('afterend',
        '<div class="vl-outputs"><label for="vlOutput">Headphones</label><select class="sel" id="vlOutput"></select>'+
        '<button class="btn" id="vlRefresh">Refresh</button></div><small id="vlOutputHelp" hidden></small>'+
        '<button class="btn" id="vlRevealOutputs" hidden></button>');
      el('RevealOutputs').onclick=revealOutputs;
      el('Status').insertAdjacentHTML('afterend','<button class="btn" id="vlQuickRetry" hidden>Retry</button>');
      el('Refresh').onclick=()=>{pause();refreshHeadphones();};
      el('Output').onchange=()=>{
        pause();
        if(take)alert('');
        el('OutputHelp').textContent='Choose headphones for this comparison. Your Windows output stays unchanged.';
        hide('OutputHelp',!!el('Output').value);
      };
      el('QuickRetry').onclick=()=>{hide('QuickRetry');openReference();};
      refreshHeadphones();
      openReference();
    }
    async function preparePair(samples,saved){
      if(!samples.some(x=>Math.abs(x)>.00001))throw Error('The saved microphone recording is silent.');
      take=samples;
      duration=samples.length/rate;offset=room?3:0;selected='reference';
      makeWave(saved);clock(offset);
      el('Caption').textContent='Rendering the current mix';
      say('Comparing the same recording through your Windows microphone settings.');
      const result=await render(settings,controller.signal,'current');
      if(closed)return;
      putTrack('reference',saved,'Saved sound');
      putTrack('current',result.data,'Current mix',result.warnings);
      const pair=[...tracks.values()];
      if(!result.data.some(x=>Math.abs(x)>.00001))throw Error('The current mix is silent. Check the gate and input gain.');
      const gains=await rpc('match',{versions:pair.map(t=>t.data),room});
      if(closed)return;
      pair.forEach((t,i)=>{t.gain=Math.min(gains[i],t.limit);});
      el('Seek').max=duration;el('Seek').disabled=false;
      hide('Transport',false);display();el('Play').focus({preventScroll:true});
    }

    function quickStatus(){
      const warnings=tracks.get('current')?.warnings;
      if(warnings?.length)return say(warnings.join(' '));
      if(el('Match').checked)say('Press A or B to switch at the same point. Levels are matched for playback only.');
      else say('A and B use their original levels with peak protection. Your live mic stays unchanged.');
    }

    // Synchronized local preview. All variants use a shared clock. A bounded
    // gain ramp switches sources without re-opening a device or replaying the take.
    let playing=false, output=null, offset=0, anchor=0, playRequest=0;
    const nodes=new Set();
    const begin=()=>excerpt?.start ?? (room?3:0);
    const finish=()=>excerpt?.end ?? duration;
    function position(){
      if(!playing)return offset;
      const pos=offset+context.currentTime-anchor, start=begin(), end=finish();
      return pos>=end && output?.node.loop?start+(pos-start)%(end-start):Math.min(end,pos);
    }
    function gainFor(t){return el('Match').checked?t.gain:t.safeGain;}
    function fadeOut(item,when){
      if(!item||item.ending)return;
      item.ending=true;
      const p=item.gain.gain;
      if(p.cancelAndHoldAtTime)p.cancelAndHoldAtTime(when);
      else {const level=p.value;p.cancelScheduledValues(when);p.setValueAtTime(level,when);}
      p.linearRampToValueAtTime(0,when+.012);
      try{item.node.stop(when+.014);}catch{}
    }
    function pause(end=false) {
      ++playRequest;cancelAnimationFrame(timer);
      if(playing)offset=end?begin():position();
      playing=false;
      if(context)for(const item of nodes)fadeOut(item,context.currentTime);
      output=null;clock(offset);el('Play').textContent='Play';
    }
    function tick(){
      if(!playing)return;
      const at=position();clock(at);
      if(at>=finish() && !el('Loop').checked){pause(true);return;}
      timer=requestAnimationFrame(tick);
    }
    // Fade the edges of the listening copy only, including every loop boundary.
    // Keep the untrimmed render for measurements, whole-take playback and WAVs.
    function playbackBuffer(track) {
      if(!excerpt) {
        if(!track.buffer) {
          track.buffer=context.createBuffer(1,track.data.length,rate);
          track.buffer.copyToChannel(track.data,0);
        }
        return track.buffer;
      }
      const first=Math.round(excerpt.start*rate), last=Math.round(excerpt.end*rate);
      if(track.clip?.first===first && track.clip.last===last)return track.clip.buffer;
      const buffer=context.createBuffer(1,last-first,rate), data=buffer.getChannelData(0);
      data.set(track.data.subarray(first,last));
      const fade=Math.min(Math.round(.008*rate),Math.floor(data.length/2));
      for(let i=0;i<fade;i++){data[i]*=i/fade;data[data.length-1-i]*=i/fade;}
      track.clip={first,last,buffer};
      return buffer;
    }
    function switchSource(start) {
      if(!tracks.has(selected))return;
      // Both quick-compare versions stay on the same audio clock. A/B only
      // changes gain, so no device opens or samples restart on a switch.
      const ids=quick?['reference','current']:[selected];
      const sources=ids.map(id=>{
        const node=context.createBufferSource(),gain=context.createGain();
        node.buffer=playbackBuffer(tracks.get(id));node.loop=el('Loop').checked;
        node.loopStart=begin()-(excerpt?.start??0);node.loopEnd=node.buffer.duration;
        node.connect(gain).connect(context.destination);
        const item={node,gain,id};
        node.onended=()=>{
          nodes.delete(item);node.disconnect();gain.disconnect();
          if(output===item && !item.ending)pause(true);
        };
        return item;
      });
      const origin=excerpt?.start??0, now=context.currentTime;
      for(const item of nodes)fadeOut(item,now);
      offset=start>=finish()?begin():Math.max(origin,start);anchor=now;
      for(const item of sources){
        const {node,gain,id}=item;
        nodes.add(item);
        if(id===selected)output=item;
        gain.gain.setValueAtTime(0,now);
        gain.gain.linearRampToValueAtTime(id===selected?gainFor(tracks.get(id)):0,now+.012);
        node.start(now,offset-origin);
      }
    }
    async function play() {
      if(playing){pause();return;}
      if(!tracks.has(selected) || closed)return;
      alert('');
      const id=++playRequest;
      try {
        const sink=quick?el('Output').value:state.monitor.output;
        if(quick && !sink)throw Error('Choose headphones before playing the saved recording.');
        const ac=audio();
        await ac.resume();
        if(id!==playRequest || closed)return;
        const latest=await api('/api/state');
        if(id!==playRequest || closed)return;
        if(latest.monitor.on)throw Error('Turn off Monitor before listening.');
        if(quick){
          const list=(await devices()).filter(namedHeadphones);
          if(id!==playRequest || closed)return;
          const target=list.find(d=>d.deviceId===sink && d.label===el('Output').selectedOptions[0]?.text);
          if(!ac.setSinkId || !target)throw Error('Check your headphones and refresh the list.');
          if(relayPlayback(target,latest.monitor.outputs))throw Error(relayNotice);
          await ac.setSinkId(sink);
          if(id!==playRequest || closed)return;
          if(ac.sinkId!==sink || el('Output').value!==sink || state.monitor.on)
            throw Error('Headphones unavailable. Check the selected output.');
        }else{
          if(latest.monitor.output!==sink)throw Error('The selected output changed. Check Settings.');
          await routePlayer(ac,latest.monitor);
          if(id!==playRequest || closed)return;
          if(sink!==state.monitor.output || state.monitor.on)throw Error('The output changed. Check Settings.');
        }
        switchSource(offset);playing=true;el('Play').textContent='Pause';tick();
      }catch(e){if(!closed && id===playRequest){pause();alert(e.message);}}
    }
    function updateGain(){
      if(!playing || !output || !tracks.has(selected))return;
      const now=context.currentTime;
      for(const item of nodes)if(!item.ending){
        const p=item.gain.gain;
        if(p.cancelAndHoldAtTime)p.cancelAndHoldAtTime(now);
        else {const level=p.value;p.cancelScheduledValues(now);p.setValueAtTime(level,now);}
        p.linearRampToValueAtTime(item.id===selected?gainFor(tracks.get(selected)):0,now+.012);
      }
    }
    function seek(s) {
      if(excerpt && (s<excerpt.start || s>=excerpt.end)) {
        excerpt=null;el('Section').value='all';el('Home').title='Return to the start of speech';draw();
      }
      offset=s;
      if(playing)switchSource(s);
      clock(offset);
    }
    el('Play').onclick=play;
    el('Seek').oninput=()=>seek(+el('Seek').value);
    el('Home').onclick=()=>seek(begin());
    el('Loop').onchange=()=>{if(playing)switchSource(position());};
    el('Match').onchange=()=>{updateGain();display();};
    function deviceChange(){
      if(quick)refreshHeadphones();
      if(playing || take){pause();if(!loading)say('Audio devices changed. Check the output before pressing Play.');}
    }
    navigator.mediaDevices?.addEventListener?.('devicechange',deviceChange);
    function pick(id){
      if(!tracks.has(id))return;
      if(selected!==id && playing){
        if(quick){selected=id;updateGain();}
        else {const at=position();selected=id;switchSource(at);}
      }
      selected=id;display();
    }
    for(const b of $$('[data-track]',modal)) b.onclick=()=>pick(b.dataset.track);
    for(const b of $$('[data-blind]',modal)) b.onclick=()=>pick(blind[+b.dataset.blind]);

    function setSection(next, restart) {
      const at=position();
      excerpt=next;
      el('Section').value=next?.key || 'all';
      el('Home').title=next?'Restart this section':'Return to the start of speech';
      draw();seek(restart?begin():at);
    }
    el('Section').onchange=()=>setSection(review?.sections.get(el('Section').value) || null,true);
    el('Saved').onclick=()=>pick('reference');
    el('Other').onclick=()=>{if(review)pick(review.id);};

    function showReview() {
      const saved=tracks.get('reference');
      const id=selected!=='reference'?selected:tracks.has(review?.id)?review.id:'current';
      const track=tracks.get(id);
      if(!saved || blind || !track) {
        if(review) {
          review=null;hide('Review');el('Section').replaceChildren();el('Difference').textContent='';
          if(excerpt)setSection(null,false);else draw();
        }
        return;
      }
      el('Saved').setAttribute('aria-pressed',String(selected==='reference'));
      el('Other').setAttribute('aria-pressed',String(selected===id));
      if(review?.track===track)return;
      // Quiet and loud cues belong to the saved sound. Dips are pair-specific.
      const pair=review={id,track,sections:new Map()};
      if(excerpt?.first!==undefined)setSection(null,false);
      const menu=el('Section'), status=el('Difference'), label=soundLabel(id);
      el('Other').textContent=label;el('Other').title=track.name;
      menu.replaceChildren(new Option(room?'All speech':'Full take','all'));
      status.className='';status.textContent='Comparing with saved sound…';
      menu.disabled=true;hide('Review',false);draw();
      track.review ??= rpc('review',{samples:saved.data,processed:track.data});
      track.review.then(result=>{
        if(closed || review!==pair)return;
        pair.report=result;
        function add(key,text,range) {
          pair.sections.set(key,{...range,key});
          menu.add(new Option(text,key));
        }
        for(const [key,title] of [['quiet','Quiet'],['loud','Loud']]) {
          const r=result[key];
          if(r)add(key,title+' · '+fmt(r.start)+'–'+fmt(r.end)+' s',r);
        }
        result.dips.forEach((dip,i)=>add('dip'+i,'Dip at '+dip.first.toFixed(2)+' s · −'+Math.round(dip.loss)+' dB',dip));
        menu.disabled=!pair.sections.size;
        menu.value=excerpt?.key || 'all';
        const n=result.dips.length;
        status.className=result.identical?'vl-ok':n?'vl-warn':'';
        const shift=result.gain===null?'':fmtDb(Math.abs(result.gain)<.05?0:result.gain)+' typical · ';
        status.textContent=result.identical?label+' matches the saved sound sample for sample.':
          label+' vs saved · '+shift+(n?n+' possible dip'+(n===1?'':'s')+' in amber':
          result.gain===null?'Too little clear audio to compare':'No sustained dips detected');
        draw();
      }).catch(()=>{
        if(closed || review!==pair)return;
        if(excerpt)setSection(null,false);
        status.textContent='Section analysis unavailable. You can still switch sounds.';
      });
    }

    // Always show the untouched renders here. Playback matching and the
    // estimated input peak in the boost suggestion answer different questions.
    function showPeaks() {
      const original=tracks.get('original');
      const key=selected==='original'?'current':selected, other=tracks.get(key);
      hide('Peaks',!other || !original);
      if(!other || !original)return;
      const row=(id,item,label)=>{
        const holder=el(id);
        const value=item.peak ? 20*Math.log10(item.peak) : -120;
        syncProp($('span',holder),'textContent',label);
        syncProp($('strong',holder),'textContent',db(item.peak));
        syncProp($('b',holder).style,'width',clamp((value+60)*100/60,0,100).toFixed(2)+'%');
        holder.classList.toggle('near',value>=-.5);
      };
      row('DryPeak',original,'Original');
      row('MixPeak',other,soundLabel(key));
    }
    function showCues() {
      const show=analysis?.valid && !tracks.has('reference') && !blind;
      const quiet=show && analysis.quietAt!=null;
      const peak=show && analysis.peakCue;
      hide('CueRow',!quiet && !peak);
      for(const [id,label,time,visible] of [['QuietSpot','Quiet words',analysis?.quietAt,quiet],['PeakSpot','Peak',analysis?.peakAt,peak]]){
        hide(id,!visible);
        if(visible)syncProp(el(id),'textContent',label+' · '+time.toFixed(1)+' s');
      }
    }
    const jumpTo=time=>{
      if(!Number.isFinite(time) || !take || blind)return;
      seek(Math.max(begin(), time-.45));
      el('Play').focus({preventScroll:true});
    };
    el('QuietSpot').onclick=()=>jumpTo(analysis?.quietAt);
    el('PeakSpot').onclick=()=>jumpTo(analysis?.peakAt);
    function display() {
      if(!take || closed)return;
      const track=tracks.get(selected);
      showReview();
      if(quick){
        el('Caption').textContent=selected==='reference'?'A  /  Saved sound':'B  /  Current mix';
        quickStatus();return;
      }
      showPeaks();showCues();
      const visibleList=names.filter(id=>tracks.has(id));
      for (const id of names) {
        const btn=trackBtn(id), item=tracks.get(id);
        btn.hidden=(id==='reference' && !item) || (id==='variant' && !compareBoth()) || (id==='focus' && !compareFocus());
        $('b',btn).textContent=soundLabel(id);
        btn.disabled=!item;
        btn.setAttribute('aria-pressed',String(id===selected));
        const sub=jobs.has(id)?'Rendering…':errors.has(id)?'Unavailable':item?item.name:id==='tuned'?'Choose changes':'Waiting';
        $('small',btn).textContent=sub;btn.title=errors.get(id)||sub;
      }
      el('Tracks').dataset.count=String(names.filter(id=>!trackBtn(id).hidden).length);
      const isProfile=compareBoth() && profileIds.includes(selected);
      el('Caption').textContent=blind?'Blind comparison':isProfile ?
        soundLabel(selected)+' \u00b7 '+track.name : (track?.name||soundLabel(selected));
      hide('MixExport',!!blind || selected==='original' || !track);
      el('MixExport').title='Export '+soundLabel(selected)+' as a full 24-bit WAV at the rendered level';
      hide('Normal',!!blind);hide('Hidden',!blind);
      hide('Results',!!blind);hide('BlindHelp',!blind);
      // An encoder may have returned its samples a few milliseconds before the
      // worker finishes the matching trim. Blind trials need the complete set.
      el('Blind').disabled=visibleList.length<2 || !!jobs.size || visibleList.some(id=>!tracks.get(id).metric);
      el('Blind').textContent=blind?'Exit blind test':el('BlindSetup').hidden?'Blind test':'Cancel';
      if(blind) {
        // The same notice for A and B preserves the blind comparison.
        hide('BlindPeak',!blind.some(id=>tracks.get(id)?.peak>=1));
        for(const b of $$('[data-blind]',modal)) b.setAttribute('aria-pressed',String(blind[+b.dataset.blind]===selected));
      }
      if(!el('BlindSetup').hidden) {
        for(const key of ['A','B']) {
          const sel=el(key), prior=sel.value;sel.replaceChildren();
          for (const id of visibleList) sel.add(new Option(soundLabel(id)+' · '+tracks.get(id).name,id));
          sel.value=visibleList.includes(prior)?prior:key==='A'?selected:visibleList.find(id=>id!==el('A').value);
        }
      }
      const trim=track?gainFor(track):1;
      el('Detail').textContent=[selected==='opus'?'Opus simulates voice compression only. Discord filters and the network can change the result.':'',
        ...(track?.warnings||[]), (el('Match').checked?'Playback trim ':'Peak protection ')+fmtDb(20*Math.log10(trim))+'.'].filter(Boolean).join(' ');
      hide('Retry',!errors.size);
      if(errors.size)el('Retry').textContent='Retry '+[...errors.keys()].map(k=>soundLabel(k)).join(', ');
      if(!saving && !blind) say(errors.size ? [...errors.values()][0] : jobs.size ? 'Rendering locally. Ready tracks are available now.' :
        tracks.has('reference') ? 'Your saved take stays on this PC. Level matching only affects playback.' :
        'Use headphones. Space plays or pauses. The take is cleared when you close.');
    }
    el('Blind').onclick=()=>{
      el('RevealText').textContent='';
      if(blind){blind=null;display();return;}
      el('BlindSetup').hidden=!el('BlindSetup').hidden;
      if(!el('BlindSetup').hidden){el('A').replaceChildren();el('B').replaceChildren();}
      display();
      if(!el('BlindSetup').hidden && tracks.has('reference') && tracks.has('current') && !focusPair){
        el('A').value='reference';el('B').value='current';
      } else if(!el('BlindSetup').hidden && compareBoth()) {
        const pair=focusPair && compareFocus() ?
          ['adaptive','focus'].map(name=>profileIds.find(id=>renderer(id)===name)) :
          ['current','variant'];
        if(pair.every(id=>tracks.has(id))){
          el('A').value=pair[0];el('B').value=pair[1];
        }
      }
    };
    el('Shuffle').onclick=()=>{
      const ids=[el('A').value,el('B').value];
      if(ids[0]===ids[1] || !ids.every(id=>tracks.has(id))){el('RevealText').textContent='Pick two different sounds.';return;}
      blind=crypto.getRandomValues(new Uint8Array(1))[0]&1?ids:ids.reverse();
      hide('BlindSetup');el('RevealText').textContent='';
      el('Match').checked=true;updateGain();pick(blind[0]);
      say('Switch with A and B. Level matching is on.');
      $('[data-blind="0"]',modal).focus({preventScroll:true});
    };
    el('Reveal').onclick=()=>{
      el('RevealText').textContent=blind.map((id,i)=>(i?'B':'A')+' — '+soundLabel(id)+' · '+tracks.get(id).name).join('     ');
      blind=null;display();el('Blind').focus({preventScroll:true});
    };
    function rematch() {
      if(closed || !take || quick)return;
      const set=[...tracks.values()].filter(t=>t.metric);
      const gains=VoiceAnalysis.playbackGains(set.map(t=>t.metric));
      set.forEach((t,i)=>{t.gain=Math.min(t.safeGain*4,Math.max(.0001,gains[i]||t.safeGain),t.limit);});
      updateGain();display();
    }
    function putTrack(id,data,name,warnings=[]) {
      if(!(data instanceof Float32Array) || data.length!==take.length) throw Error('Incomplete comparison track.');
      let peak=0;
      for(const x of data)peak=Math.max(peak,Math.abs(x));
      if(!Number.isFinite(peak)||peak>32)throw Error('This track has invalid levels. Check the input gain.');
      const limit=peak?Math.min(4,.89125/peak):1;
      const safeGain=Math.min(1,limit);
      const track={name,data,warnings,limit,safeGain,gain:safeGain,peak};
      tracks.set(id,track);
      errors.delete(id);
      if(!quick)rpc('track',{samples:data,first:id==='original'}).then(metric=>{
        if(closed || tracks.get(id)!==track)return;
        track.metric=metric;rematch();
      }).catch(e=>{if(!closed && tracks.get(id)===track)say(e.message);});
    }
    const b64=obj=>btoa(Array.from(new TextEncoder().encode(JSON.stringify(obj)),c=>String.fromCharCode(c)).join(''));
    function backoff(delay,signal) {
      return new Promise((resolve,reject)=>{
        signal.throwIfAborted();
        const cancel=()=>{clearTimeout(timer);reject(signal.reason);};
        const timer=setTimeout(()=>{signal.removeEventListener('abort',cancel);resolve();},delay);
        signal.addEventListener('abort',cancel,{once:true});
      });
    }
    async function render(profile, signal, id) {
      const deadline=AbortSignal.any([signal,AbortSignal.timeout(27000)]);
      const request={method:'POST',body:take,signal:deadline,
        headers:{'Content-Type':'application/octet-stream','X-Mic-Control':'1','X-Voice-Settings':b64(profile),
          'X-Mic-Engine':el('Native').checked?'rust':'standard',
          'X-Mic-Profile':renderer(id,profile)}};
      // After closing a take the previous renderers can still own both slots.
      // A 429 before the upload finishes can also appear as a connection reset.
      const delays=[200,450,900,1300,1500];
      let res;
      for(let attempt=0;;attempt++){
        deadline.throwIfAborted();
        try{
          res=await fetch('/api/voice/render',request);
          if(res.status!==429 || attempt===delays.length)break;
          await res.body?.cancel();
        }catch(e){
          if(deadline.aborted || !(e instanceof TypeError) || attempt===delays.length)throw e;
        }
        await backoff(delays[attempt],deadline);
      }
      if(!res.ok)throw Error((await res.json().catch(()=>({}))).error||'Effects could not be rendered.');
      const info=res.headers.get('X-Voice-Warnings');
      const warnings=info?JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(info),c=>c.charCodeAt(0)))):[];
      return {data:new Float32Array(await res.arrayBuffer()),warnings};
    }
    // No unbounded render fan-out. The native worker has a hard deadline too.
    let pending=[],busy=0;
    function pump(){
      while(busy<2 && pending.length){
        const {task,resolve,reject,signal}=pending.shift();
        if(signal.aborted){reject(Error('Cancelled.'));continue;}
        busy++;
        task().then(resolve,reject).finally(()=>{busy--;pump();});
      }
    }
    function schedule(task,signal,item){
      return new Promise((resolve,reject)=>{pending.push({task,resolve,reject,signal,item});pump();});
    }
    function forget(id){
      if(selected===id)pick('original');
      // A rapid preset selection can supersede work still waiting for a slot.
      // Keep running renders bounded by pump(), and never start a stale one.
      const item=jobs.get(id);
      if(item){
        const i=pending.findIndex(job=>job.item===item);
        if(i>=0)pending.splice(i,1)[0].reject(Error('Superseded.'));
      }
      jobs.delete(id);errors.delete(id);
      if(tracks.delete(id))rematch();
    }
    async function build(id,profile,name,listen=false) {
      if(!take || closed)return;
      forget(id);
      const item={}, signal=controller.signal;
      jobs.set(id,item);display();
      try{
        const result=id==='opus' ? {data:await rpc('opus',{samples:tracks.get('current').data})} :
          await schedule(()=>render(profile,signal,id),signal,item);
        if(closed || jobs.get(id)!==item)return;
        putTrack(id,result.data,name,result.warnings);
        if(id==='current'){
          build('opus',null,soundLabel('current')+' \u00b7 32 kbps');
          rpc('quality',{samples:take,processed:result.data,settings,room}).then(w=>{
            if(tracks.get('current')?.data===result.data){quality=w;warn();}
          }).catch(()=>{});
        }
        if(listen && !blind)pick(id);
      }catch(e){if(!closed && jobs.get(id)===item)errors.set(id,soundLabel(id)+' — '+e.message);}
      finally {if(jobs.get(id)===item){jobs.delete(id);display();}}
    }
    function custom(listen=false){
      const p=selectedPreset();
      if(p)build('custom',presetSound(p),p.name,listen);
    }
    el('Preset').onchange=()=>{hide('BlindSetup');custom(true);};
    el('Retry').onclick=()=>{
      for(const key of [...errors.keys()]) {
        if(profileIds.includes(key))build(key,settings,currentName);
        if(key==='classic' && classic)build(key,presetSound(classic),'Studio Classic');
        if(key==='custom')custom();
        if(key==='opus')build(key,null,soundLabel('current')+' \u00b7 32 kbps');
        if(key==='tuned')audition();
      }
    };
    function warn(){
      const box=el('Warnings');
      const warnings=[...new Set([...(analysis?.warnings||[]),...quality])].filter(w=>w!==analysis?.guidance);
      const expanded=$('details',box)?.open;
      box.replaceChildren();
      const tips=warnings.filter(w=>!quality.includes(w));
      for(const text of new Set(quality)){
        const p=document.createElement('p');p.className='vl-warn';p.textContent=text;box.append(p);
      }
      if(tips.length){
        const details=document.createElement('details'), toggle=document.createElement('summary');
        toggle.textContent='Listening tips ('+tips.length+')';details.append(toggle);details.open=!!expanded;
        for(const text of tips){const p=document.createElement('p');p.textContent=text;details.append(p);}
        box.append(details);
      }
    }
    function suggestions() {
      const s=clone(settings);
      for(const check of $$('[data-choice]:checked',modal)){
        const rec=analysis.recommendations[+check.dataset.choice];
        setPath(s,rec.path,rec.value);
      }
      if(s.denoise.on && !settings.denoise.on && s.denoise.model!=='df3') s.denoise.strength='light';
      const useGate=analysis.recommendations.some((rec,i)=>rec.path==='gate.thresh' && $('[data-choice="'+i+'"]',modal)?.checked);
      if(useGate){
        const threshold=Math.round(analysis.gate+s.gain-analysis.gain);
        if(threshold>=-80 && threshold<=-10){
          s.gate.on=true;s.gate.thresh=threshold;
        }else s.gate.thresh=settings.gate.thresh;
      }
      return s;
    }
    function optionsChanged() {
      forget('tuned');el('RevealText').textContent='';
      const next=suggestions(), changed=toneKey(next)!==toneKey(settings);
      for(const id of ['Preview','Audition','Save']) el(id).disabled=!changed||saving;
      el('Preview').disabled ||= detached && !state.live?.active;
      for(const [i,rec] of analysis.recommendations.entries()) {
        const check=$('[data-choice="'+i+'"]',modal);
        const gate=rec.path==='gate.thresh';
        const val=gate?Math.round(rec.value+next.gain-analysis.gain):rec.value;
        const unavailable=gate && (val < -80 || val > -10);
        if(unavailable)check.checked=false;
        check.disabled=unavailable;
        $('[data-value="'+i+'"]',modal).textContent=unavailable ? 'Select the suggested input gain first' :
          describe(getPath(settings,rec.path))+' → '+describe(val);
      }
      display();
    }
    function calibration(a) {
      analysis=a;
      el('Stats').innerHTML=a.valid?[
        ['Raw speech',fmt(a.speech)+' dBFS'],['Room',fmt(a.noise)+' dBFS'],['Voice above room',fmt(a.snr)+' dB'],
        ['Voice detected',fmt(a.voicedSeconds)+' s']
      ].map(([k,v])=>`<span>${k}</span><b>${v}</b>`).join(''):'';
      el('Advice').classList.toggle('vl-warn',!a.trusted);
      el('Advice').textContent=!a.valid?a.reason:!a.trusted?a.guidance:!settings.enabled?'Turn on All effects in the mixer to calibrate.':
        a.optionalTrim?'Your loudest peak limits the suggested input gain. Compare the processed sound before trimming.':
        a.recommendations.length?'Choose what to compare. Your live microphone stays unchanged.':'No change suggested for this take.';
      warn();showCues();
      if(!a.trusted || !a.recommendations.length || !settings.enabled)return;
      el('Options').innerHTML=a.recommendations.map((r,i)=>`<label><input type="checkbox" data-choice="${i}" ${r.selected?'checked':''}><span><strong>${esc(r.title)}</strong><b data-value="${i}"></b><small>${esc(r.reason)}</small></span></label>`).join('');
      if(detached && !state.live?.active){
        hide('Preview');
        $('p',el('Actions')).textContent='You can save a profile while disconnected. Reconnect in Settings to use it on your live mic.';
      }
      hide('Actions',false);optionsChanged();
    }
    el('Options').onchange=optionsChanged;
    function audition(){build('tuned',suggestions(),'Checked changes',true);}
    el('Audition').onclick=audition;
    el('Preview').onclick=async()=>{
      if(saving || !analysis?.trusted || closed)return;
      const proposed=suggestions();
      saving=true;el('Preview').disabled=true;
      try {
        const latest=await api('/api/state');
        if(closed)return;
        if((!latest.apo.micConnected && !latest.live?.active) || latest.deviceId!==device || latest.voiceMeasuring || latest.bypass || latest.monitor.on)
          throw Error('Check your selected mic. End A/B and monitoring before previewing live.');
        if(toneKey(cur)!==toneKey(settings)||toneKey(latest.current)!==toneKey(settings)||!latest.current.enabled ||
            latest.current.route!==settings.route || latest.current.mute!==cur.mute || soundKey(suggestions())!==soundKey(proposed))
          throw Error('Your active sound changed during this comparison. Reopen Voice Lab to use the new settings.');
        const before=clone(cur);
        await close();
        cur={...proposed,route:before.route,guitar:before.guitar,mute:before.mute,enabled:before.enabled};
        changed();toast(latest.live?.protected?'Changes staged. Choose Apply to hear them.':'Previewing the checked changes. Apply to keep them or Revert to undo.',6000);
      } catch(e) {if(!closed)alert(e.message);}
      finally {saving=false;el('Preview').disabled=false;}
    };
    el('Save').onclick=async()=>{
      if(saving||!analysis?.trusted||closed)return;
      const name=el('Name').value.trim();
      if(!name){el('Name').focus();return;}
      if(Studio.voicePresets(state.presets).some(p=>p.name===name)){alert('That name is in use. Pick another name.');return;}
      saving=true;el('Save').disabled=true;alert('');
      try {
        const s=await api('/api/presets/save',{name,kind:'mic',settings:suggestions(),createOnly:true});
        state.presets=s.presets;syncAll();
        if(!closed){say('Saved “'+name+'”. Your live mic is unchanged.');el('Name').value='';}
      } catch(e){if(!closed)alert(e.message);}
      finally {saving=false;el('Save').disabled=false;}
    };
    el('Export').onclick=()=>exportAudio('original');
    el('MixExport').onclick=()=>exportAudio(selected);
    async function exportAudio(id){
      const item=tracks.get(id), raw=id==='original', button=el(raw?'Export':'MixExport');
      if(!item || closed || button.disabled || (!raw && blind))return;
      button.disabled=true;
      try{
        const wav=await rpc(raw?'wav':'processedWav',{samples:item.data});
        if(closed || tracks.get(id)!==item || (!raw && (blind || selected!==id)))return;
        const a=document.createElement('a');
        const label=soundLabel(id).replace(/[^a-z0-9]+/gi,'-');
        a.download=raw?'Voice-reference.wav':'Mic-Control-'+label+'.wav';
        const url=URL.createObjectURL(new Blob([wav],{type:'audio/wav'}));
        a.href=url;a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
        say(raw?'Original WAV download started.':'24-bit WAV download started. Playback gain is excluded.');
      }catch(e){if(!closed && tracks.get(id)===item)alert(e.message);}
      finally{button.disabled=false;}
    }
    function startTake(samples,name,saved=null){
      let peak=0;
      for(const x of samples)peak=Math.max(peak,Math.abs(x));
      if(!Number.isFinite(peak)||peak>8||peak<.00001){reset();alert('No usable audio detected. Check the input and record again.');return;}
      el('Device').textContent=[dev?.adapter,dev?.name,currentName,el('Native').checked?'Rust Live':'',usesSmartGate()?'Smart Gate':''].filter(Boolean).join('  ·  ');
      take=samples;duration=samples.length/rate;offset=room?3:0;selected='original';
      el('Seek').max=duration;el('Seek').disabled=false;hide('Chapters');
      hide('Prep');hide('Start');hide('Compare',false);hide('Transport',false);
      hide('Export',false);hide('Reset',false);hide('Results',false);
      makeWave(take);clock(offset);
      const mark=version;
      putTrack('original',samples,name);
      if(saved){
        putTrack('reference',saved,'Saved recording');
        selected='reference';
      }
      el('Advice').textContent='Measuring speech and room noise…';
      $('h4',el('Results')).textContent=compareBoth()?'Calibration \u00b7 '+soundLabel('current'):'Voice calibration';
      const analysisSettings={...settings,levelTarget:state.levelTarget,smartGate:usesSmartGate()};
      if(room) rpc('analyze',{samples,settings:analysisSettings}).then(a=>{
        if(!closed && version===mark)calibration(a);
      }).catch(e=>{if(!closed && version===mark)el('Advice').textContent=e.message;});
      else el('Advice').textContent='Comparison only. Record three quiet seconds before speaking to measure room noise and calibrate.';
      build('current',settings,settings.enabled?currentName:'Effects off');
      if(compareFocus() && focusPair)build('focus',settings,currentName);
      if(compareBoth())build('variant',settings,currentName);
      if(compareFocus() && !focusPair)build('focus',settings,currentName);
      if(classic)build('classic',presetSound(classic),'Studio Classic');
      else errors.set('classic','Studio Classic is unavailable.');
      custom();display();el('Play').focus({preventScroll:true});
    }
    function reset() {
      retainAudio('lab',false);
      ++version;controller.abort();controller=new AbortController();
      pause();stopWorker();jobs.clear();errors.clear();tracks.clear();
      review=null;excerpt=null;hide('Review');el('Section').replaceChildren();el('Difference').textContent='';
      el('Home').title='Return to the start of speech';
      take=null;room=true;duration=maxSeconds;analysis=null;quality=[];peakBars=[];blind=null;offset=0;selected='original';
      el('Seek').max=duration;el('Seek').disabled=true;el('Match').checked=true;
      el('Prompt').textContent='20-second microphone check';el('Guide').textContent=waitText;
      el('Caption').textContent='One take, multiple sounds';
      for(const id of ['Options','Warnings','Stats','Advice','RevealText'])el(id).replaceChildren();
      for(const id of ['Recording','Transport','Compare','Results','Actions','Reset','Export','MixExport','BlindSetup','Hidden','BlindHelp','CueRow','Peaks'])hide(id);
      el('Advice').classList.remove('vl-warn');
      for(const id of ['Start','Prepare','Prep','Chapters','Normal'])hide(id,false);
      say('New takes stay in memory until you close Voice Lab or save a WAV.');
      alert('');clock(0);draw();ready();
    }
    el('Reset').onclick=()=>{if(!saving){reset();el('Import').focus();}};
    function key(e){
      e.stopPropagation();
      if(e.key==='Escape'){e.preventDefault();close();return;}
      if(e.key==='Tab'){
        const choices=$$('button:not(:disabled),input:not(:disabled),select:not(:disabled)',modal).filter(b=>b.offsetWidth);
        if(!choices.length)return;
        const index=choices.indexOf(document.activeElement);
        if(index<0 || (!e.shiftKey && index===choices.length-1) || (e.shiftKey && index===0)){
          e.preventDefault();(e.shiftKey?choices.at(-1):choices[0]).focus();
        }
      }
      if(!take || loading || e.target.closest('input,select,textarea') || e.ctrlKey || e.altKey || e.metaKey || e.repeat)return;
      if(quick && ['KeyA','KeyB'].includes(e.code)){e.preventDefault();pick(e.code==='KeyA'?'reference':'current');}
      if(blind && ['KeyA','KeyB'].includes(e.code)){e.preventDefault();pick(blind[e.code==='KeyA'?0:1]);}
      if(e.code==='Space' && !e.target.closest('button:not(#vlPlay)')){e.preventDefault();play();}
    }
    const hidden=()=>{if(document.hidden){pause();if(capture)cancel('Recording cancelled when the window was hidden.');}};
    function pagehide(){
      if(capture?.token) fetch('/api/voice/end',{method:'POST',headers:{'Content-Type':'application/json','X-Mic-Control':'1'},body:JSON.stringify({token:capture.token}),keepalive:true}).catch(()=>{});
      close();
    }
    async function close(){
      if(closed)return;
      closed=true;version++;pause();controller.abort();stopWorker();resize.disconnect();
      navigator.mediaDevices?.removeEventListener?.('devicechange',deviceChange);
      document.removeEventListener('visibilitychange',hidden);window.removeEventListener('pagehide',pagehide);
      if(capture){
        const run=capture;
        const ended=new Promise(resolve=>run.done=resolve);
        cancel('');await ended;
      }
      for(const item of nodes){item.node.onended=null;item.node.disconnect();item.gain.disconnect();}
      nodes.clear();context?.close().catch(()=>{});context=null;
      jobs.clear();tracks.clear();take=null;active=null;
      retainAudio('lab',false);
      document.removeEventListener('keydown',key,true);
      modal.remove();$('.app').inert=actionBusy;prior?.focus({preventScroll:true});
      ping();
    }
    document.addEventListener('keydown',key,true);
    window.addEventListener('pagehide',pagehide);
    document.addEventListener('visibilitychange',hidden);
    el('Close').onclick=close;ready();el('Close').focus();
    if(quick)openQuick();
  }
  return {open,openSavedAB:()=>open('saved-direct'),monitorStats,onPing:r=>active?.inspectPing(r),get measuring(){return !!active?.measuring;}};
})();
