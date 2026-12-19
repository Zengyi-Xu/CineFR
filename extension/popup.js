const $ = id => document.getElementById(id);
const LANG_INFO = {
  fr:["法语","法"], en:["英语","英"], es:["西班牙语","西"], pt:["葡萄牙语","葡"],
  it:["意大利语","意"], ru:["俄语","俄"], ja:["日语","日"], ko:["韩语","韩"]
};
let chosenLang = "fr";
try {
  const saved = localStorage.getItem("cinefr.lang");
  if (LANG_INFO[saved]) chosenLang = saved;
} catch {}
let tab, chosenStory = "", storyLoaded = false, storyLoading = false, storySynced = false, langSynced = false;
let allStories = [];

function applyLangLabels() {
  const [name, short] = LANG_INFO[chosenLang] || LANG_INFO.fr;
  $("langTitle").textContent = name + " → 中文";
  $("modeBoth").textContent = short + "中双语";
  $("modeSrc").textContent = "仅" + name;
  if ($("sourceLang").value !== chosenLang) $("sourceLang").value = chosenLang;
}

function renderStories() {
  const select = $("story");
  const prev = chosenStory || select.value;
  select.replaceChildren(new Option("不使用（自动）", ""));
  for (const card of allStories) {
    if (!card.lang || card.lang === chosenLang) select.add(new Option(card.name, card.id));
  }
  const found = [...select.options].some(option => option.value === prev);
  chosenStory = found ? prev : "";
  select.value = chosenStory;
}

async function loadStories() {
  if (storyLoading) return;
  storyLoading = true;
  try {
    const r = await chrome.runtime.sendMessage({kind:"stories"});
    if (!r || !Array.isArray(r.stories)) throw new Error();
    allStories = r.stories;
    storyLoaded = true;
    $("story").disabled = false;
    renderStories();
  } catch {
    // Keep the control clickable; update() retries while the popup stays open.
  } finally {
    storyLoading = false;
  }
}

async function update(op = "read",opts = {}) {
  if (!storyLoaded) loadStories();
  try {
    const r = await chrome.tabs.sendMessage(tab,{op,...opts});
    if (!r) throw new Error();
    if (op === "export") {
      const a = document.createElement("a");
      a.download = "CineFR-" + Date.now() + ".srt";
      a.href = URL.createObjectURL(new Blob(["\uFEFF",r.srt],{type:"text/plain;charset=utf-8"}));
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href),2000);
      return;
    }
    $("setup").hidden = !!r.on;
    $("active").hidden = $("metrics").hidden = !r.on;
    $("go").disabled = $("warm").disabled = !r.canStart;
    $("label").textContent = r.label;
    $("led").className = r.on && r.received && !r.offline ? "ok" : "";
    $("count").textContent = r.count;
    $("chunks").textContent = r.received;
    $("ready").textContent = r.ready;
    $("mode").value = r.mode;
    $("raised").checked = r.raised;
    if (typeof r.autoCard === "boolean") $("autoCard").checked = r.autoCard;
    $("autoInfo").textContent = r.on ? (r.autoLabel || "") : "";
    if (typeof r.fontSize === "number" && document.activeElement !== $("fontSize")) $("fontSize").value = r.fontSize;
    $("fontSizeValue").textContent = $("fontSize").value;
    if (!storySynced) {
      chosenStory = r.story || "";
      storySynced = true;
    }
    if (!langSynced) {
      if (LANG_INFO[r.lang]) chosenLang = r.lang;
      langSynced = true;
      try { localStorage.setItem("cinefr.lang", chosenLang); } catch {}
    }
    renderStories();
    applyLangLabels();
    $("save").disabled = !r.count;
    $("engine").textContent = r.engine || "仅在本机处理 · 无需麦克风";
    $("tip").textContent = !r.on ? "先运行 CineFR-Web.cmd。首次使用建议暂停预译，等有几秒字幕后手动播放。" :
      r.offline ? "双击项目目录中的启动脚本，保持服务窗口打开。插件会自动重连。" :
      r.paused ? "已暂停。看到预译进度后，点播放器继续。若音轨始终为 0，请先播放几秒。" :
      "字幕随视频进度切换。换语言会重开当前会话；换集、刷新或停止前请先导出需要保留的字幕。";
  } catch {
    $("label").textContent = "未连接到 B 站播放器";
    $("tip").textContent = "请打开 www.bilibili.com 的视频页。刚安装或更新过扩展，请先刷新视频页。";
    $("setup").hidden = $("active").hidden = $("metrics").hidden = true;
    renderStories();
    applyLangLabels();
  }
}
applyLangLabels();
$("warm").onclick = () => update("start",{pause:true,story:$("story").value,lang:chosenLang});
$("go").onclick = () => update("start",{pause:false,story:$("story").value,lang:chosenLang});
$("stop").onclick = () => update("stop");
$("save").onclick = () => update("export");
const styleOpts = () => ({mode:$("mode").value,raised:$("raised").checked,fontSize:Number($("fontSize").value)});
$("mode").onchange = $("raised").onchange = () => update("style",styleOpts());
$("fontSize").oninput = () => {$("fontSizeValue").textContent = $("fontSize").value; update("style",styleOpts());};
$("autoCard").onchange = () => update("autoCard",{autoCard:$("autoCard").checked});
$("story").onchange = () => {
  chosenStory = $("story").value;
  storySynced = true;
  update("story",{story:chosenStory});
};
$("sourceLang").onchange = () => {
  const next = $("sourceLang").value;
  if (LANG_INFO[next]) chosenLang = next;
  langSynced = true;
  try { localStorage.setItem("cinefr.lang", chosenLang); } catch {}
  applyLangLabels();
  renderStories();
  update("lang",{lang:chosenLang,story:$("story").value});
};
chrome.tabs.query({active:true,currentWindow:true}).then(([v]) => {
  tab = v.id;
  loadStories();
  update();
  setInterval(() => update(),900);
});
