const base = "http://127.0.0.1:17862";
chrome.runtime.onMessage.addListener((m, sender, respond) => {
  if (sender.id !== chrome.runtime.id) return;
  if (m.kind === "stories") {
    fetch(base + "/stories", {cache:"no-store", redirect:"error", credentials:"omit",
                              signal:AbortSignal.timeout(8000)})
      .then(async r => {
        const result = await r.json();
        respond(r.ok ? {stories: result.stories || []} : {stories: [], offline: true});
      }).catch(() => respond({stories: [], offline: true}));
    return true;
  }
  if (!["poll","audio","stop","meta"].includes(m.kind) ||
      !sender.tab || sender.frameId !== 0) return;
  const {sid, time, count, offset, data, story, lang, title, url, desc, autoCard} = m;
  fetch(base + "/" + m.kind, {
    method: "POST", cache:"no-store", redirect:"error", credentials:"omit",
    headers:{"Content-Type":"application/json"},
    body: JSON.stringify({sid,time,count,offset,data,story,lang,title,url,desc,autoCard}),
    signal: AbortSignal.timeout(8000)
  }).then(async r => {
    const result = await r.json();
    respond(r.ok ? result : {error: result.error || "本机服务拒绝了连接"});
  }).catch(() => respond({offline:true}));
  return true;
});
