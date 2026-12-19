(() => {
  "use strict";
  if (!window.MediaSource || !window.SourceBuffer) return;
  const track = new WeakMap(), urls = new WeakMap(), ring = [];
  let bytes = 0, seq = 0, listen = false, target = "", page = "";
  const pageKey = () => location.pathname + "?" + (new URLSearchParams(location.search).get("p") || "1");
  const max = 2 * 1024 * 1024;
  function join(a,b) {
    const c = new Uint8Array(a.length+b.length);
    c.set(a); c.set(b,a.length);
    return c;
  }
  function emit(item) {
    if (listen && item.page === page && (!item.src || item.src === target))
      window.postMessage({cine:"fr.buffer.1", ...item}, location.origin);
  }
  function keep(t, payload, offset) {
    const item = {page:pageKey(), src:urls.get(t.source)||"", id:++seq, offset, payload};
    bytes += payload.length;
    ring.push(item);
    while (bytes > 8*1024*1024 || ring.length > 180) bytes -= ring.shift().payload.length;
    emit(item);
  }
  // The player may split boxes across appendBuffer calls or append several at once.
  function consume(t, input, offset) {
    const block = ArrayBuffer.isView(input)
      ? new Uint8Array(input.buffer,input.byteOffset,input.byteLength) : new Uint8Array(input);
    if (!block.length || block.length > max*3) return;
    const buf = join(t.rest,block), view = new DataView(buf.buffer);
    let i = 0;
    while (i+8 <= buf.length) {
      let n = view.getUint32(i);
      if (n === 1) {
        if (i+16 > buf.length) break;
        n = Number(view.getBigUint64(i+8));
      }
      if (!n) n = buf.length-i;
      if (n < 8 || n > max) {t.rest = new Uint8Array(); t.moof = null; return;}
      if (i+n > buf.length) break;
      const kind = String.fromCharCode(...buf.subarray(i+4,i+8));
      const box = buf.subarray(i,i+n);
      if (kind === "ftyp") {
        t.head = box.slice(); t.init = t.moof = null;
      } else if (kind === "moov") {
        const info = new TextDecoder("latin1").decode(box);
        t.init = /enca|sinf|pssh|tenc|vide/.test(info) || !info.includes("mp4a")
          ? null : join(t.head,box);
      } else if (kind === "pssh") {
        t.init = null;
      } else if (kind === "moof") {
        t.moof = box.slice(); t.offset = offset;
      } else if (kind === "mdat" && t.moof && t.init) {
        if (t.init.length+t.moof.length+n <= max)
          keep(t,join(join(t.init,t.moof),box),t.offset);
        t.moof = null;
      }
      i += n;
    }
    t.rest = buf.slice(i);
  }
  // All calls still go to the original browser methods synchronously.
  const create = URL.createObjectURL, add = MediaSource.prototype.addSourceBuffer;
  const append = SourceBuffer.prototype.appendBuffer;
  URL.createObjectURL = function(obj) {
    const url = create.apply(this,arguments);
    if (obj instanceof MediaSource) urls.set(obj,url);
    return url;
  };
  MediaSource.prototype.addSourceBuffer = function(type) {
    const sb = add.apply(this,arguments);
    if (/^\s*audio\/mp4/i.test(type) || /^\s*video\/mp4\s*;\s*codecs\s*=\s*["']?mp4a/i.test(type)) {
      const t = {source:this,head:new Uint8Array(),rest:new Uint8Array()};
      track.set(sb,t);
      sb.addEventListener("abort", () => { t.rest = new Uint8Array(); t.moof = null; });
    }
    return sb;
  };
  SourceBuffer.prototype.appendBuffer = function(input) {
    const result = append.apply(this,arguments);
    const t = track.get(this);
    if (t && /^(?:\/[a-z]{2}(?:-[a-z]+)?)?\/video\//i.test(location.pathname)) {
      try {consume(t,input,this.timestampOffset);} catch {t.rest = new Uint8Array();}
    }
    return result;
  };
  window.addEventListener("message", e => {
    if (e.source !== window || e.origin !== location.origin || e.data?.cine !== "fr.listen.1") return;
    listen = !!e.data.on;
    target = e.data.src;
    page = pageKey();
    if (listen) ring.forEach(emit);
  });
})();
