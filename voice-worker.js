'use strict';
importScripts('/voice-analysis.js');
const rate=48000;

// A real Opus round trip. Decode each 20 ms packet off the UI thread. Keep a
// little extra silence at the end for codec lookahead. No microphone is used.
async function opus(samples) {
  const cfg = {codec:'opus', sampleRate:rate,numberOfChannels:1,bitrate:32000};
  if (!self.AudioEncoder || !self.AudioDecoder || !(await AudioEncoder.isConfigSupported(cfg)).supported)
    throw Error('Opus comparison needs WebCodecs. Try the Studio launcher in Chrome or Edge.');
  const out = new Float32Array(samples.length + 5760);
  let n=0, failed;
  const error=e=>{failed=e;};
  const decoder = new AudioDecoder({error,output:frame=>{
    try {
      if (n+frame.numberOfFrames>out.length) throw Error('Invalid Opus length.');
      frame.copyTo(out.subarray(n,n+frame.numberOfFrames),{planeIndex:0,format:'f32-planar'});
      n+=frame.numberOfFrames;
    } catch(e) {error(e);}
    finally {frame.close();}
  }});
  const encoder = new AudioEncoder({error,output:chunk=>{
    if (!failed) try { decoder.decode(chunk); } catch(e) { error(e); }
  }});
  try {
    decoder.configure({codec:'opus',sampleRate:rate,numberOfChannels:1});
    encoder.configure(cfg);
    for(let i=0; i<samples.length+1920; i+=960) {
      const data = new Float32Array(960);
      if(i<samples.length) data.set(samples.subarray(i,i+960));
      const block = new AudioData({data,timestamp:Math.round(i*1e6/rate),sampleRate:rate,format:'f32',numberOfFrames:960,numberOfChannels:1});
      try { encoder.encode(block); } finally { block.close(); }
      // Flushing mid-take inserts a padded packet at each boundary.
      // Yield instead to keep one continuous codec stream and one delay.
      if (i && i % (960*64) === 0) await new Promise(resolve=>setTimeout(resolve,0));
      if (failed) throw failed;
    }
    await encoder.flush();
    await decoder.flush();
    if (failed) throw failed;
    if (n<samples.length) throw Error('The Opus decoder returned an incomplete clip.');
    // Align the codec delay against the strongest speech window instead of
    // assuming every platform handles Opus pre-skip identically.
    let best=0, offset=0, power=0;
    for(let i=0;i<samples.length-2400;i+=2400){
      let p=0;
      for(let j=i;j<i+2400;j+=4) p+=samples[j]*samples[j];
      if (p>power) {power=p;offset=i;}
    }
    let delay=0;
    if(power>1e-8) for(let d=0;d<=Math.min(n-samples.length,960);++d){
      let dot=0,energy=0;
      for(let j=offset;j<offset+2400;j+=4) {
        const v=out[j+d];dot+=samples[j]*v;energy+=v*v;
      }
      const score=dot/Math.sqrt(energy*power+1e-20);
      if(score>best){best=score;delay=d;}
    }
    return out.slice(delay,delay+samples.length);
  } finally {
    if(encoder.state!=='closed') encoder.close();
    if(decoder.state!=='closed') decoder.close();
  }
}

function encodeWav(data, pcm24=false) {
  // IEEE float mono preserves the original samples, including very quiet room tone.
  const width=pcm24?3:4, size=data.length*width;
  const bytes=new ArrayBuffer(44+size), v=new DataView(bytes);
  const tag=(i,t)=>{for(const c of t)v.setUint8(i++,c.charCodeAt(0));};
  tag(0,'RIFF');v.setUint32(4,36+size,true);tag(8,'WAVE');tag(12,'fmt ');
  v.setUint32(16,16,true);v.setUint16(20,pcm24?1:3,true);v.setUint16(22,1,true);v.setUint32(24,rate,true);
  v.setUint32(28,rate*width,true);v.setUint16(32,width,true);v.setUint16(34,width*8,true);
  tag(36,'data');v.setUint32(40,size,true);
  if(!pcm24){new Float32Array(bytes,44).set(data);return bytes;}
  // PCM24, round nearest with ties to even. Do not apply listening gain.
  for(let i=0,j=44;i<data.length;i++,j+=3){
    const sample=data[i];
    if(!Number.isFinite(sample) || Math.abs(sample)>1)
      throw Error('This sound exceeds WAV headroom. Reduce the output level and try again.');
    const scaled=sample*8388608, floor=Math.floor(scaled);
    const rounded=scaled-floor===.5 ? floor+(floor&1) : Math.round(scaled);
    const value=Math.min(8388607,rounded);
    v.setUint8(j,value);v.setUint8(j+1,value>>8);v.setUint8(j+2,value>>16);
  }
  return bytes;
}
let matcher = null;
self.onmessage=async ({data:{id,action,samples,settings,processed,versions,room,first}})=>{
  try {
    let result;
    switch(action) {
      case 'analyze': result=VoiceAnalysis.analyze(samples,settings,rate); break;
      case 'review': result=VoiceAnalysis.reviewSaved(samples,processed,rate,room); break;
      case 'quality': result=VoiceAnalysis.analyzeProcessed(samples,processed,settings,rate,room); break;
      case 'match': result=VoiceAnalysis.comparisonGains(versions,rate,room); break;
      case 'track':
        if(first)matcher=VoiceAnalysis.createMatcher(rate,room);
        if(!matcher)throw Error('Reopen the take to match playback levels.');
        result=matcher(samples);
        break;
      case 'opus': result=await opus(samples); break;
      case 'wav': result=encodeWav(samples);break;
      case 'processedWav': result=encodeWav(samples,true);break;
      default: throw Error('Unknown operation.');
    }
    const transfer=result instanceof ArrayBuffer?[result]:result instanceof Float32Array?[result.buffer]:[];
    self.postMessage({id,result},transfer);
  } catch(e){self.postMessage({id,error:e.message||String(e)});}
};
