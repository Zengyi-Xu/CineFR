/* Development smoke test in a fresh headless Edge profile, with local synthesized dialogue. */
const {chromium} = require("playwright-core");
const fs = require("node:fs"), path = require("node:path"), os = require("node:os");
const {execFileSync} = require("node:child_process");
const assert = require("node:assert/strict");
const {once} = require("node:events");
const http = require("node:http");
const app = "aegakdagpdbgpgdkkadafakbmpmjbmad";
const temp = fs.mkdtempSync(path.join(os.tmpdir(),"CineFR-test-"));
const ext = path.join(temp,"extension");
const sleep = ms => new Promise(r=>setTimeout(r,ms));
async function main(){
  const clips = execFileSync(".venv\\Scripts\\python.exe",["-c",
    'from test_bridge import fixture; import json,base64; i,x=fixture(); print(json.dumps([base64.b64encode(y).decode() for y in [i,*x]]))']).toString();
  const site = http.createServer((req,res) => {
    res.writeHead(200,{"Content-Type":"text/html"});
    res.end('<body style="background:#333"><div style="position:relative;width:820px;height:460px"><video muted style="width:100%;height:100%"></video></div></body>');
  }).listen(0,"127.0.0.1");
  await once(site,"listening");
  let ctx;
  try{
    fs.cpSync("extension",ext,{recursive:true});
    const manifest = require(path.join(ext,"manifest.json"));
    const live = process.argv.includes("--bili");
    if(!live) for(const script of manifest.content_scripts) script.matches = ["http://127.0.0.1/*"];
    fs.writeFileSync(path.join(ext,"manifest.json"),JSON.stringify(manifest));
    ctx = await chromium.launchPersistentContext(path.join(temp,"profile"),{
      channel:"msedge",headless:true,args:["--mute-audio","--disable-extensions-except="+ext,"--load-extension="+ext],
      ignoreDefaultArgs:["--disable-extensions"]
    });
    const page = ctx.pages()[0];
    page.on("pageerror",e=>console.log("page",e.message));
    if(!live) page.on("console",e=>console.log(e.text().slice(0,150)));
    const url = live ? "https://www.bilibili.com/video/BV1Qyj36fEsa/?p=5" :
      "http://127.0.0.1:"+site.address().port+"/video/test?p=5";
    const pageResult = await page.goto(url,{waitUntil:"domcontentloaded",timeout:30000});
    console.log("page status",pageResult.status());
    console.log("edge",ctx.browser()?.version());
    const sw = ctx.serviceWorkers()[0] || await ctx.waitForEvent("serviceworker",{timeout:6000});
    console.log(sw.url());
    assert.equal(sw.url(),"chrome-extension://"+app+"/bridge.js");
    const ask = op=>sw.evaluate(async op=>{
      const [tab] = await chrome.tabs.query({active:true,lastFocusedWindow:true});
      return chrome.tabs.sendMessage(tab.id,{op,pause:true});
    },op);
    if(live){
      await sleep(6000);
      console.log("title",await page.title());
      if(!pageResult.ok()) return;
      console.log("path",new URL(page.url()).pathname);
      await page.waitForSelector("video",{timeout:15000});
      await page.evaluate(()=>{const v=document.querySelector("video"); v.muted=true; v.play().catch(()=>{});});
      if(process.argv.includes("--seek")){
        await page.waitForFunction(()=>document.querySelector("video")?.duration>85);
        await page.evaluate(()=>{document.querySelector("video").currentTime=81;});
      }
      await page.waitForFunction(()=>document.querySelector("video")?.buffered.length,
        null,{timeout:18000}).catch(()=>{});
      await sleep(1200);
      console.log("player",await page.evaluate(()=>[...document.querySelectorAll("video")].map(v=>[
        v.currentSrc.split(":")[0],v.clientWidth,v.duration,v.currentTime,v.buffered.length?v.buffered.end(0):0,v.error?.code
      ])));
      console.log("start",await ask("start"));
      try {
        for(let i=0;i<12;i++){
          await sleep(2000);
          const status=await ask("read");
          console.log(status.label,status.ready,status.received,status.count);
          if(status.ready>=5 && status.count>=2) break;
          if(i>3 && !status.received) break;
        }
        const {srt} = await ask("export");
        console.log("first cues",srt.split("\r\n\r\n").slice(0,7).map(c=>c.split("\r\n").filter((_,i)=>i===1||i===3)));
        const stamp = srt.match(/(\d\d):(\d\d):(\d\d),(\d{3})/);
        if(stamp){
          const at=stamp.slice(1).map(Number).reduce((t,n,i)=>t+n*[3600,60,1,.001][i],.15);
          await page.evaluate(t=>{document.querySelector("video").currentTime=t;},at);
          await sleep(800);
          const overlay=await page.evaluate(()=>[document.querySelector("video").currentTime,
            ...Array.from(document.querySelectorAll('div[style*="2147483645"]')).map(e=>[e.offsetWidth,e.offsetHeight,getComputedStyle(e.parentElement).position])]);
          console.log("player overlay",overlay);
          assert.ok(overlay.length===2 && overlay[1][1]>0);
        }
      } finally { await ask("stop"); }
      return;
    }
    const info = await page.evaluate(async chunks=>{
      const v = document.querySelector("video");
      const media = new MediaSource();
      const wait = (o,t)=>new Promise(r=>o.addEventListener(t,r,{once:true}));
      v.src = URL.createObjectURL(media);
      await wait(media,"sourceopen");
      const sb = media.addSourceBuffer('audio/mp4; codecs="mp4a.40.2"');
      for(const b64 of chunks){
        const b = Uint8Array.from(atob(b64),c=>c.charCodeAt(0));
        for (const slice of [b.subarray(0,25),b.subarray(25)]) {
          sb.appendBuffer(slice);
          await wait(sb,"updateend");
          if(v.error) throw Error(v.error.message);
        }
      }
      media.endOfStream();
      return [v.buffered.start(0),v.buffered.end(0),v.paused];
    },JSON.parse(clips));
    console.log("buffer",info);
    assert.equal((await ask("read")).on,undefined);
    console.log("start",await ask("start"));
    let last, status;
    for (let i=0; i<65; i++){
      await sleep(750);
      status = await ask("read");
      if (last!==status.label) console.log(status);
      last = status.label;
      if (status.count && status.ready>12) break;
      if (i>6 && (!status.received || status.offline)) break;
    }
    console.log("final",status);
    const {srt} = await ask("export");
    console.log(srt);
    assert.ok(status.count>=3 && status.paused);
    assert.match(srt,/[\u4e00-\u9fff]/);
    const toSeconds = value => value.split(/[:,]/).reduce((sum,n,i)=>sum+Number(n)*[3600,60,1,.001][i],0);
    const cues = srt.trim().split(/\r?\n\r?\n/).map(block=>{
      const [,range,src,zh] = block.split(/\r?\n/);
      const [a,b] = range.split(" --> ").map(toSeconds);
      return {t:(a+b)/2,src,zh:zh||""};
    }).filter(c=>c.src && c.zh);
    for (const {t,src,zh} of cues.slice(0,3)) {
      await page.evaluate(t=>{document.querySelector("video").currentTime=t;},t);
      await page.waitForFunction(expectSrc=>{
        const hostEl=document.querySelector("video + div");
        if(!hostEl || !hostEl.shadowRoot) return false;
        const vis=[...hostEl.shadowRoot.querySelectorAll(".line")].filter(l=>!l.hidden);
        return vis.length===1 && vis[0].querySelector(".fr").textContent===expectSrc;
      },src,{timeout:6000});
      const root = page.locator("video + div");
      assert.equal(await root.count(),1);
      const info = await root.evaluate(e=>({
        lines: [...e.shadowRoot.querySelectorAll(".line")].filter(l=>!l.hidden).map(l=>({
          src:l.querySelector(".fr").textContent,
          zh:l.querySelector("b").textContent,
          who:l.querySelector(".who") ? l.querySelector(".who").textContent : null,
          clamp:getComputedStyle(l.querySelector(".fr")).webkitLineClamp,
          fontSize:getComputedStyle(e.shadowRoot.querySelector("section")).fontSize,
          transition:getComputedStyle(l).transitionDuration,
        })),
      }));
      console.log("overlay",t.toFixed(2),JSON.stringify(info));
      assert.equal(info.lines.length,1);
      assert.equal(info.lines[0].src,src);
      assert.equal(info.lines[0].zh,zh);
      assert.equal(info.lines[0].who,null);
      assert.equal(info.lines[0].clamp,"2");
      assert.ok(info.lines[0].fontSize.endsWith("px") && parseFloat(info.lines[0].fontSize)>=14);
      assert.ok(info.lines[0].transition==="0s" || info.lines[0].transition==="");
    }
    await ask("stop");
    assert.equal(await page.locator("video + div").count(),0);
    console.log("PASS");
  } finally {
    if(ctx) await ctx.close();
    site.close();
    fs.rmSync(temp,{recursive:true,force:true,maxRetries:3});
  }
}
main().catch(e=>{ console.error(e.message);process.exitCode=1; });
