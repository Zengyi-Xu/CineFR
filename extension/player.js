(() => {
  "use strict";
  const key = () => location.pathname + "?" + (new URLSearchParams(location.search).get("p") || "1");
  const find = () => [...document.querySelectorAll("video")].sort((a,b) =>
    b.clientWidth*b.clientHeight - a.clientWidth*a.clientHeight)[0];
  const send = async m => {
    try {return await chrome.runtime.sendMessage(m) || {offline:true};}
    catch {return {offline:true};}
  };
  const LANG_CODES = ["fr","en","es","pt","it","ru","ja","ko"];
  const validLang = c => LANG_CODES.includes(c);
  let live, mode = "both", raised = false, story = "", lang = "fr", autoCard = true, fontSize = 24;
  try {
    const saved = Number(localStorage.getItem("cinefr.fontSize"));
    if (saved >= 14 && saved <= 48) fontSize = Math.round(saved);
    const savedLang = localStorage.getItem("cinefr.lang");
    if (validLang(savedLang)) lang = savedLang;
    autoCard = localStorage.getItem("cinefr.autoCard") !== "0";
  } catch {}
  const host = document.createElement("div");
  host.style.cssText = "position:absolute;left:0;width:100%;z-index:2147483645;pointer-events:none;container-type:inline-size;";
  const root = host.attachShadow({mode:"open"});
  root.innerHTML = '<style>:host{all:initial}section{display:flex;flex-direction:column;align-items:center;max-width:94%;margin:auto;text-align:center;font:600 var(--sub-size,24px)/1.25 "Segoe UI","Microsoft YaHei",sans-serif;color:#fff;text-shadow:0 1px 3px #000}.line{box-sizing:border-box;max-width:100%;border-radius:.35em;background:#080d16dc;padding:.2em .55em .25em;overflow-wrap:anywhere}.line[hidden]{display:none}.fr,b{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;line-height:1.25}b{color:#ffe7a3;font-size:1em}.fr:empty,b:empty{display:none}</style><section id="stack"></section>';
  const stack = root.getElementById("stack");
  const lineEl = document.createElement("div");
  lineEl.className = "line";
  lineEl.hidden = true;
  lineEl.innerHTML = '<span class="fr"></span><b></b>';
  stack.appendChild(lineEl);
  const frEl = lineEl.querySelector(".fr"), zhEl = lineEl.querySelector("b");
  function setFontSize(value) {
    const size = Math.round(Number(value));
    if (!Number.isFinite(size)) return;
    fontSize = Math.min(48, Math.max(14, size));
    host.style.setProperty("--sub-size", fontSize + "px");
    try { localStorage.setItem("cinefr.fontSize", String(fontSize)); } catch {}
  }
  setFontSize(fontSize);
  function currentRow(s,t) {
    const rows = s.rows;
    let lo = 0, hi = rows.length;
    while (lo < hi) {
      const mid = (lo+hi)>>1;
      if (rows[mid][0] <= t) lo = mid+1;
      else hi = mid;
    }
    for (let i = lo-1; i >= 0; i--) {
      const row = rows[i];
      if (row[1] > t) return row;
      if (t - row[1] > 30) break;
    }
    return null;
  }
  function clearLines() {
    lineEl.hidden = true;
  }
  function syncLine(row) {
    if (!row) {lineEl.hidden = true; return;}
    const frText = mode === "zh" && row[3] ? "" : row[2];
    const zhText = mode === "src" ? "" : (row[3] || "");
    if (frEl.textContent !== frText) frEl.textContent = frText;
    if (zhEl.textContent !== zhText) zhEl.textContent = zhText;
    if (lineEl.hidden) lineEl.hidden = false;
  }
  function render(s) {
    if (s !== live) return;
    const v = s.video;
    const t = v.currentTime;
    if (v.seeking || v.ended || !v.isConnected) { clearLines(); return; }
    const parent = v.closest(".bpx-player-video-wrap, .bpx-player-video-area") || v.parentElement;
    if (host.parentElement !== parent) parent.appendChild(host);
    host.style.bottom = raised ? "20%" : "8%";
    syncLine(currentRow(s,t));
  }
  function animate(s) {
    if (s !== live) return;
    if (!s.video.paused || s.video.currentTime !== s.position) render(s);
    s.position = s.video.currentTime;
    requestAnimationFrame(() => animate(s));
  }
  function listen(s,on) {
    window.postMessage({cine:"fr.listen.1",on,src:s.src}, location.origin);
  }
  function pageMeta() {
    const p = new URLSearchParams(location.search).get("p");
    const metaDesc = document.querySelector('meta[name="description"]')?.content || "";
    const descNode = document.querySelector(".desc-info-text, #v_desc");
    const extra = descNode ? descNode.textContent || "" : "";
    return {title: document.title || "", url: location.pathname + (p ? "?p=" + p : ""), desc: (metaDesc + "\n" + extra).slice(0, 2400)};
  }
  function pushMeta(s) {
    send({kind:"meta", sid:s.sid, time:s.video.currentTime, ...pageMeta(), lang:s.lang, autoCard:s.autoCard});
  }
  function stop() {
    const s = live;
    if (!s) return;
    live = null;
    clearLines();
    host.remove();
    clearInterval(s.timer);
    s.events.abort();
    listen(s,false);
    send({kind:"stop",sid:s.sid});
  }
  function attach(s,v) {
    s.events?.abort();
    s.events = new AbortController();
    s.video = v;
    s.src = v.currentSrc || v.src;
    for (const name of ["seeking","seeked","pause","ended","timeupdate"])
      v.addEventListener(name, () => render(s), {signal:s.events.signal});
    listen(s,true);
  }
  function start(v,pause,storyId,langCode) {
    if (typeof storyId === "string") story = storyId;
    if (validLang(langCode)) {
      lang = langCode;
      try { localStorage.setItem("cinefr.lang", lang); } catch {}
    }
    if (pause) v.pause();
    if (live) return;
    const s = live = {video:v, page:key(), sid:crypto.randomUUID(), rows:[], count:0,
      pending:[], seen:new Set(), accepted:0, since:Date.now(), online:null, status:{}, story, lang, autoCard, lastTitle:document.title};
    attach(s,v);
    s.timer = setInterval(() => poll(s),650);
    poll(s);
    pushMeta(s);
    animate(s);
  }
  async function poll(s) {
    if (s !== live || s.polling) return;
    if (s.page !== key()) return stop();
    const v = s.video.isConnected ? s.video : find();
    if (!v) {host.remove(); return;}
    if (v !== s.video || (v.currentSrc || v.src) !== s.src) attach(s,v);
    s.polling = true;
    const res = await send({kind:"poll",sid:s.sid,time:v.currentTime,count:s.count,story:s.story,lang:s.lang,autoCard:s.autoCard});
    s.polling = false;
    if (s !== live) return;
    const reconnect = s.online === false;
    s.online = !res.offline;
    if (!s.online) return;
    if (document.title !== s.lastTitle) { s.lastTitle = document.title; pushMeta(s); }
    if (typeof res.story === "string" && res.story !== s.story) { s.story = res.story; story = res.story; }
    if (res.error && !res.state) {s.warning = res.error; return;}
    if (reconnect && res.count === 0) {
      s.seen.clear(); s.pending.length = 0; s.accepted = 0;
      listen(s,true);
    }
    if (res.count < s.count) s.rows = [];
    if (res.rows.length || res.count !== s.count) {
      s.rows.push(...res.rows);
      s.rows.sort((a,b) => a[0]-b[0]);
      s.count = res.count;
      render(s);
    }
    s.status = res;
    pump(s);
  }
  window.addEventListener("message", e => {
    const s = live, d = e.data;
    if (!s || e.origin !== location.origin || e.source !== window || d?.cine !== "fr.buffer.1" ||
        s.page !== d.page || (d.src && d.src !== s.src) || !Number.isSafeInteger(d.id) ||
        !Number.isFinite(d.offset) || !(d.payload instanceof Uint8Array) ||
        !d.payload.length || d.payload.length > 2097152 || s.seen.has(d.id)) return;
    if (s.pending.length > 180 || s.seen.size > 20000) {s.warning = "缓存队列已满"; return;}
    s.seen.add(d.id);
    s.pending.push(d);
    pump(s);
  });
  function base64(data) {
    let raw = "";
    for (let i=0;i<data.length;i+=24576)
      raw += String.fromCharCode(...data.subarray(i,i+24576));
    return btoa(raw);
  }
  async function pump(s) {
    if (!s.online || s.sending || !s.pending.length) return;
    s.sending = true;
    while (s === live && s.pending.length && s.online) {
      const item = s.pending[0];
      const res = await send({kind:"audio",sid:s.sid,time:s.video.currentTime,
        data:base64(item.payload),offset:item.offset,story:s.story,lang:s.lang});
      if (res.offline) {s.online = false; break;}
      if (res.retry) break;
      s.pending.shift();
      s.warning = res.error || "";
      if (!res.error) s.accepted++;
    }
    s.sending = false;
  }
  function time(t) {
    const ms = Math.max(0,Math.round(t*1000));
    return new Date(ms).toISOString().slice(11,23).replace(".",",");
  }
  function exportSrt(s) {
    return s.rows.map(([a,b,f,z],i) => [i+1,time(a)+" --> "+time(Math.min(b,s.rows[i+1]?.[0]??b)),f,z]
      .filter(Boolean).join("\r\n")).join("\r\n\r\n");
  }
  function describe(v) {
    const s = live;
    if (!s) return {mode,raised,story,lang,autoCard,fontSize,canStart:!!v, label:v?"准备就绪":"等待播放器加载"};
    const r = s.status;
    const label = s.online === false ? "请先启动 CineFR-Web.cmd" :
      s.warning || r.error || (s.online === null ? "正在连接本机…" :
      !s.accepted ? (Date.now()-s.since > 8000 ? "未收到独立音轨，请播放几秒或刷新后重试" : "等待播放器缓冲音频…") :
      r.state === "加载失败" ? "模型加载失败，请重启服务" :
      r.state?.startsWith("正在") ? r.state :
      r.queue || s.pending.length ? "正在提前听译" :
      r.ready > 0 ? "已跟上视频缓冲" : "等待下一段缓冲");
    return {on:true,label,mode,raised,fontSize,story:s.story,lang:s.lang,autoCard:s.autoCard,
      autoLabel:s.story ? "" : (r.auto_label || ""),count:s.count,ready:r.ready||0,paused:s.video.paused,
      engine:r.state || "",received:s.accepted,offline:s.online===false};
  }
  chrome.runtime.onMessage.addListener((m,_,reply) => {
    if (!/^(?:\/[a-z]{2}(?:-[a-z]+)?)?\/video\//i.test(location.pathname)) return;
    if (live && live.page !== key()) stop();
    const v = find();
    if (m.op === "start" && v) start(v,m.pause,m.story,m.lang);
    if (m.op === "stop") stop();
    if (m.op === "story") {
      story = typeof m.story === "string" ? m.story : "";
      if (live) live.story = story;
    }
    if (m.op === "autoCard") {
      autoCard = !!m.autoCard;
      try { localStorage.setItem("cinefr.autoCard", autoCard ? "1" : "0"); } catch {}
      if (live) { live.autoCard = autoCard; pushMeta(live); }
      return reply(describe(find()));
    }
    if (m.op === "lang") {
      lang = validLang(m.lang) ? m.lang : lang;
      try { localStorage.setItem("cinefr.lang", lang); } catch {}
      if (typeof m.story === "string") story = m.story;
      if (live) {
        const sv = live.video, wasPaused = sv.paused;
        stop();
        start(sv, wasPaused, story, lang);
      }
      return reply(describe(find()));
    }
    if (m.op === "style") {
      mode = m.mode; raised = m.raised;
      if (m.fontSize !== undefined) setFontSize(m.fontSize);
      if (live) render(live);
      return reply(describe(find()));
    }
    if (m.op === "export" && live) return reply({srt:exportSrt(live)});
    reply(describe(v));
  });
  window.addEventListener("pagehide", stop);
})();
