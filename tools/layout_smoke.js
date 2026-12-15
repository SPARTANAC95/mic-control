async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const errors=[];
  const sizes=[[320,640],[360,720],[390,844],[510,755],[535,800],[720,450],[760,900],[780,780],[1024,768],[1120,720],[1280,800],[1320,900],[1920,1080]];
  await page.click('[data-go=mic]');
  await page.click('#micBuiltins button:nth-child(2)');
  for(const [width,height] of sizes){
    await page.setViewportSize({width,height});
    for (const name of ['mic','guitar','sound','settings','help','soundboard']) {
      await page.click('[data-go='+name+']');
      await page.evaluate(()=>new Promise(requestAnimationFrame));
      const issues=await page.evaluate(()=>{
        const list=[];
        const s=document.querySelector('#scroll');
        if (s.clientWidth+1<s.scrollWidth) list.push('Scroll width '+s.scrollWidth+'/'+s.clientWidth);
        if(s.clientHeight<86)list.push('height '+s.clientHeight);
        for(const e of document.querySelectorAll('header, .status, .card, .fader, .nav, .head button, .status button, .seg button, .btn')){
          if(!e.offsetWidth) continue;
          if(e.scrollWidth>e.clientWidth+3 && e.className!=='nav' && !e.matches('.card,.fader'))list.push([e.id||e.className,e.scrollWidth-e.clientWidth]);
        }
        return list;
      });
      if(issues.length)errors.push([width,name,issues]);
      if([320,1320].includes(width) && name!=='soundboard')await page.screenshot({path:'output/'+name+width+'.png'});
    }
  }
  if (errors.length) throw Error('Layout issues ' + JSON.stringify(errors));
}
