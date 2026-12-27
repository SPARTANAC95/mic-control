// Exercise theme changes on the isolated editor, with no live streams or PC settings.
async page=>{
  if(new URL(page.url()).origin!=='http://127.0.0.1:47827')throw Error('Use the isolated fixture.');
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const settled=()=>page.evaluate(async()=>{
    await document.fonts.ready;
    await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  });
  const visit=async name=>{
    await page.evaluate(name=>go(name),name);
    await settled();
    check(await page.evaluate(()=>$('#scroll').scrollWidth<=$('#scroll').clientWidth+1),'Overflow on '+name);
  };
  const selected=async selector=>{
    const visible=await page.locator(selector).first().evaluate(b=>{
      const style=getComputedStyle(b);
      return b.offsetWidth>0 && style.forcedColorAdjust==='none' &&
        style.color!==style.backgroundColor && style.backgroundColor!=='rgba(0, 0, 0, 0)';
    });
    check(visible,'Selection hidden by forced colors on '+selector);
  };
  const focus=async selector=>{
    await page.keyboard.press('Tab');
    const visible=await page.locator(selector).first().evaluate(b=>{
      b.focus();
      const style=getComputedStyle(b);
      return b.matches(':focus-visible') && parseFloat(style.outlineWidth)>=2 &&
        style.outlineStyle!=='none' && style.outlineColor!==style.backgroundColor;
    });
    check(visible,'Missing focus ring on '+selector);
  };
  const toggle=async selector=>{
    const visible=await page.locator(selector).evaluate(b=>{
      const body=getComputedStyle(b), knob=getComputedStyle(b,'::after');
      return body.forcedColorAdjust==='none' && parseFloat(body.borderTopWidth)>0 &&
        body.backgroundColor!==knob.backgroundColor && b.offsetWidth>=32;
    });
    check(visible,'Switch missing on '+selector);
  };
  const sliders=selector=>page.evaluate(s=>[...document.querySelectorAll(s)]
    .filter(input=>input.offsetWidth && getComputedStyle(input).forcedColorAdjust==='none').length,selector);
  let previousInk;
  for(const colorScheme of ['light','dark']){
    await page.emulateMedia({forcedColors:'active',colorScheme});
    if(!previousInk){
      await page.reload();
      await page.waitForFunction(()=>!document.querySelector('.app').inert);
    }
    await visit('mic');
    const ink=await page.evaluate(()=>{
      const c=$('#curve'),color=getComputedStyle(c).color;
      // An unchanged canvas keeps the previous theme even after CSS updates.
      const rgb=color.match(/\d+/g).map(Number);
      const pixels=c.getContext('2d').getImageData(0,0,c.width,c.height).data;
      let count=0;
      for(let i=0;i<pixels.length;i+=4)
        if(pixels[i+3]===255 && rgb[0]===pixels[i] && rgb[1]===pixels[i+1] && rgb[2]===pixels[i+2])count++;
      return count>150 && color;
    });
    check(ink && ink!==previousInk,'EQ graph did not follow the '+colorScheme+' contrast palette');
    previousInk=ink;
    await toggle('#fineTg');
    await toggle('[data-switch=enabled]');
    check(await sliders('.band-cell input[type=range]')===5,'Missing band controls');
    check(await sliders('#lowcutCtl input[type=range]')>0,'Missing processing slider');
    check(await page.evaluate(()=>{
      const track=getComputedStyle($('.meterPair b')), fill=getComputedStyle($('#leftBar'));
      return track.outlineStyle==='solid' && track.backgroundColor!==fill.backgroundColor;
    }),'Missing meter track or fill');
    await selected('#routeSeg [aria-pressed=true]');
    await focus('#routeSeg [aria-pressed=true]');
    await focus('#fineTg');
    await visit('home');
    await selected('#deskFilters [aria-pressed=true]');
    await selected('.rail [aria-current=page]');
    await focus('#deskFilters [aria-pressed=true]');
    await visit('settings');
    await toggle('#autoTg');
    check(await sliders('#monVolCtl input')===1,'Missing monitor volume slider');
  }
  await page.emulateMedia({forcedColors:'none'});
  await visit('mic');
  check(await page.evaluate(()=>getComputedStyle($('#fineTg')).forcedColorAdjust==='auto' &&
    getComputedStyle($('#curve')).color!==getComputedStyle($('#curve')).backgroundColor && !curveInk),
    'Ordinary theme did not return');
}
