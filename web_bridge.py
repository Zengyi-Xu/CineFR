"""CineFR browser bridge. One inference worker, only in-memory, timestamped audio."""
import base64
import ctypes
from dataclasses import dataclass, field
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import re
import threading
import time

import os
import sys
if os.name == "nt":
    try:
        _system32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        for _dll in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            ctypes.WinDLL(os.path.join(_system32, _dll))
    except OSError:
        pass

import av
import numpy as np

from engine import Models, clean_transcript, remove_overlap
from french import normalize_idiom, key
from languages import valid_lang, end_punct, comma_punct
import ollama_mt
import hw_profile
import auto_cards
import story_cards

HOST = "127.0.0.1"
PORT = 17862
ORIGIN = "chrome-extension://aegakdagpdbgpgdkkadafakbmpmjbmad"
RATE = 16000
MAX_BYTES = 2 * 1024 * 1024
MAX_PENDING = RATE * 240
clock = time.monotonic


def decode(data, offset):
    """Decode one self-contained AAC fragment, keeping the original media PTS."""
    if len(data) > MAX_BYTES or data[4:8] not in (b"ftyp", b"moov"):
        raise ValueError("音轨格式不支持")
    init = data.partition(b"moof")[0]
    if any(x in init for x in (b"enca", b"pssh", b"sinf", b"tenc")):
        raise ValueError("跳过受保护的音轨")
    resample = av.AudioResampler(format="flt", layout="mono", rate=RATE)
    output, start, total = [], None, 0
    with av.open(io.BytesIO(data), format="mov", options={
            "enable_drefs": "0", "use_absolute_path": "0", "protocol_whitelist": "file-disabled",
            "max_streams": "1", "probesize": "131072"}) as source:
        if len(source.streams) != 1 or len(source.streams.audio) != 1:
            raise ValueError("需要独立 AAC 音轨")
        stream = source.streams.audio[0]
        if stream.codec_context.name != "aac" or not 1 <= stream.codec_context.channels <= 8:
            raise ValueError("需要 AAC 音轨")
        for frame in source.decode(stream):
            if frame.pts is None:
                raise ValueError("音轨缺少时间戳")
            timestamp = float(frame.pts * frame.time_base) + offset
            if start is None:
                start = timestamp
            if abs(timestamp - start - total/RATE) > .15:
                raise ValueError("片段时间不连续")
            for packet in resample.resample(frame):
                total += packet.samples
                if total > 40 * RATE:
                    raise ValueError("片段过长")
                output.append(packet.to_ndarray().reshape(-1))
        output.extend(p.to_ndarray().reshape(-1) for p in resample.resample(None))
    if not output or not -60 <= start <= 86400:
        raise ValueError("无有效音频")
    return round(start * RATE), np.nan_to_num(np.concatenate(output), copy=False)


def parts(model, samples, context, lang="fr"):
    """Use the extra look-ahead for sentence boundaries and word-level timing."""
    if model.actual != "CUDA":
        from sound import Phrases
        detector = Phrases(6)
        padded = np.pad(samples, (0, 5760))
        last = ""
        for end in range(480, len(padded)+1, 480):
            chunk = detector.push(padded[end-480:end])
            if chunk:
                audio, overlap = chunk
                fr = model.recognize(audio, context, lang=lang)
                if overlap:
                    fr = remove_overlap(last, fr)
                if fr:
                    yield (end-len(audio))/RATE, min(len(samples),end)/RATE, fr
                    last = fr
        return
    if model.gate and not model.gate.accepts(samples):
        return
    peak = np.max(np.abs(samples), initial=0.)
    if peak < .001:
        return
    segments, _ = model.speech.model.transcribe(
        samples * min(.85 / peak, 12.), language=lang, task="transcribe",
        temperature=0., beam_size=4, condition_on_previous_text=False,
        initial_prompt=" ".join(context[-2:])[-165:] or None,
        word_timestamps=True, vad_filter=True, hallucination_silence_threshold=1.4)
    end_marks, comma_marks = end_punct(lang), comma_punct(lang)
    words = []
    for seg in segments:
        if seg.no_speech_prob > .65 and seg.avg_logprob < -.65:
            continue
        for word in seg.words or ():
            if words and (word.end-words[0].start > 10.5 or
                          (word.start-words[-1].end > 1.4 and word.start-words[0].start > 3.2) or
                          (words[-1].word.rstrip().endswith(end_marks) and
                           words[-1].end-words[0].start > 1.25) or
                          (words[-1].word.rstrip().endswith(comma_marks) and
                           words[-1].end-words[0].start > 3.8)):
                yield words[0].start, words[-1].end, "".join(w.word for w in words)
                words = []
            words.append(word)
    if words:
        yield words[0].start, words[-1].end, "".join(w.word for w in words)


@dataclass
class Session:
    current: float = 0.
    touched: float = field(default_factory=clock)
    queue: dict = field(default_factory=dict)
    seen: set = field(default_factory=set)
    rows: list = field(default_factory=list)
    done: list = field(default_factory=list)
    busy: bool = False
    error: str = ""
    story: str = ""
    story_text: str = ""
    lang: str = "fr"
    auto_card: bool = True
    page_title: str = ""
    page_url: str = ""
    page_desc: str = ""
    auto_key: str = ""
    auto_state: str = ""
    auto_label: str = ""
    auto_text: str = ""
    auto_retry_at: float = 0.0

    def _reset_auto(self):
        self.auto_key = self.auto_state = self.auto_label = ""
        self.auto_text = ""
        self.auto_retry_at = 0.0

    def set_meta(self, title, url, desc):
        title, url, desc = str(title or "")[:400], str(url or "")[:600], str(desc or "")[:2500]
        if title != self.page_title or url != self.page_url:
            self._reset_auto()
        self.page_title, self.page_url, self.page_desc = title, url, desc

    def set_auto_card(self, enabled):
        if bool(enabled) != self.auto_card:
            self.auto_card = bool(enabled)
            self._reset_auto()

    def _refresh_story_text(self):
        card = story_cards.load_card(self.story) if self.story else None
        self.story_text = story_cards.prompt_for_language(card, self.lang) if card else ""

    def set_story(self, story_id):
        card = story_cards.load_card(story_id) if story_id else None
        self.story = card["id"] if card else ""
        self._refresh_story_text()

    def set_lang(self, lang):
        if not valid_lang(lang) or lang == self.lang:
            return
        self.lang = lang
        self.queue.clear()
        self.seen.clear()
        self.rows.clear()
        self.done.clear()
        self.error = ""
        self._reset_auto()
        self._refresh_story_text()

    def take(self):
        position = self.current * RATE
        def priority(k):
            if k <= position < k+len(self.queue[k][0]):
                return 0
            return k-position if k > position else 86400*RATE-k
        start = min(self.queue, key=priority)
        # Include a contiguous previous fragment for a seek near a boundary.
        prev = max((k for k in self.queue if k < start), default=None)
        if prev is not None and abs(prev+len(self.queue[prev][0])-start) < 800 and position-prev < 7*RATE:
            start = prev
        audio = self.queue.pop(start)[0]
        while self.queue:
            nxt = min((k for k in self.queue if k > start), default=None)
            if nxt is None or abs(nxt-start-len(audio)) > 800:
                break
            if len(audio)+len(self.queue[nxt][0]) > 18*RATE:
                break
            audio = np.concatenate([audio, self.queue.pop(nxt)[0]])
        return start/RATE, audio

    def snapshot(self, count):
        ready = self.current
        for a,b in sorted(self.done):
            if a <= ready+.09:
                ready = max(ready,b)
        return dict(rows=self.rows[count:] if 0 <= count <= len(self.rows) else self.rows,
                    count=len(self.rows), ready=round(ready-self.current,1),
                    queue=len(self.queue)+int(self.busy), error=self.error)


cv = threading.Condition()
sessions = {}
state = "等待音轨"
engine = None
closing = False
last_activity = 0.0
_other_keys = {}


def _subtitle_idle():
    with cv:
        return (not closing and clock() - last_activity >= 3.0
                and not any(s.busy or s.queue for s in sessions.values()))


def auto_tick():
    with cv:
        if closing:
            return False
        now = clock()
        candidates = [s for s in sessions.values()
                      if s.auto_card and not s.story and s.page_title and now - s.touched < 1800]
        gen_item = None
        for s in candidates:
            meta = {"title": s.page_title, "url": s.page_url, "desc": s.page_desc}
            lang = s.lang
            key, _ = auto_cards.page_key(meta, lang)
            if now < s.auto_retry_at:
                continue
            if s.auto_key == key and s.auto_state in ("matched", "cached", "ready", "other", "working"):
                continue
            if _other_keys.get(key, 0) > now:
                s.auto_key, s.auto_state, s.auto_label, s.auto_text = (
                    key, "other", "非作品/新闻内容，不生成资料卡", "")
                continue
            card = story_cards.match_existing(meta, lang)
            state_v, label_v = "matched", ""
            if card:
                label_v = f"已自动匹配资料卡：{card['label']}"
            else:
                card = auto_cards.load_cached(key, lang)
                if card:
                    state_v, label_v = "cached", f"自动资料卡：{card['label']}"
            if card is not None:
                s.auto_key, s.auto_state, s.auto_label = key, state_v, label_v
                s.auto_text = story_cards.prompt_for_language(card, lang)
                continue
            if gen_item is None and now - last_activity >= 3.0 and not any(x.busy or x.queue for x in sessions.values()):
                gen_item = (s, key, meta, lang)
        if gen_item is None:
            return False
        s, key, meta, lang = gen_item
        s.auto_key, s.auto_state, s.auto_label = key, "working", "空闲时查找资料卡…"
        s.auto_retry_at = clock() + 120.0
        hint_texts = [r[2] for r in sorted(s.rows, key=lambda r: r[0])[-6:]]
    try:
        res = auto_cards.generate_for_page(meta, lang, hint_texts, idle_check=_subtitle_idle)
    except auto_cards.NotIdleError:
        with cv:
            if s.auto_key == key:
                s.auto_key = s.auto_state = ""
                s.auto_retry_at = clock() + 8.0
                s.auto_label = "待空闲时继续生成资料卡"
        return True
    except Exception as exc:
        print("Auto card error:", type(exc).__name__, str(exc)[:160], flush=True)
        with cv:
            if s.auto_key == key:
                s.auto_state = "failed"
                s.auto_retry_at = clock() + 180.0
                s.auto_label = "自动资料卡暂未生成（不影响字幕）"
        return True
    with cv:
        if s.auto_key != key or not s.auto_card or s.story or s.lang != lang:
            return True
        if res.get("status") == "ready" and res.get("card"):
            card = res["card"]
            s.auto_text = story_cards.prompt_for_language(card, lang)
            s.auto_state = "ready"
            s.auto_label = f"已生成资料卡：{card['label']}"
            print(f"Auto card generated: {card['label']} ({card['kind']})", flush=True)
        elif res.get("status") == "other":
            s.auto_text = ""
            s.auto_state = "other"
            s.auto_label = "非作品/新闻内容，不生成资料卡"
            _other_keys[key] = clock() + 1800.0
        else:
            s.auto_state = "failed"
            s.auto_retry_at = clock() + 120.0
            s.auto_label = "自动资料卡暂未生成（不影响字幕）"
        return True


def auto_worker():
    while True:
        if closing:
            return
        worked = auto_tick()
        with cv:
            if closing:
                return
            cv.wait(0.2 if worked else 1.0)


def infer(s, start, audio):
    end = start + len(audio)/RATE
    lang = s.lang
    history = sorted(r for r in s.rows if start-30 < r[1] <= start+.01)
    context = [r[2] for r in history[-6:]] if history and start-history[-1][1] < 8 else []
    with cv:
        prior = [r for r in sorted(s.rows, key=lambda r: r[0]) if start - 60 < r[1] <= start + .05 and r[3]]
    history_pairs = [(r[2], r[3]) for r in prior[-ollama_mt.HISTORY_PAIRS:]]
    had_error = False
    try:
        for a,b,text in parts(engine, audio, context, lang):
            if closing or s.lang != lang:
                return
            a, b = max(start, start+a), min(end,start+b)
            clean = clean_transcript(text, lang)
            fr = normalize_idiom(clean) if lang == "fr" else clean
            if not fr or b <= a or not key(fr):
                continue
            with cv:
                if any(max(a,r[0]) < min(b,r[1])-.12 for r in s.rows):
                    continue
            if engine.gate and not engine.gate.accepts(audio[max(0,round((a-start-.2)*RATE)):round((b-start+.2)*RATE)]):
                continue
            try:
                zh = engine.translate(fr, context, s.story_text if s.story else s.auto_text,
                                      lang=lang, history_pairs=history_pairs)
            except Exception as exc:
                had_error = True
                print(f"Translate error ({lang}): {type(exc).__name__} {str(exc)[:160]}", flush=True)
                zh = ""
            appended = False
            with cv:
                if s.lang == lang and not any(max(a,r[0]) < min(b,r[1])-.12 for r in s.rows):
                    s.rows.append((round(a,3),round(b,3),fr,zh))
                    context.append(fr)
                    appended = True
            if appended and zh:
                history_pairs = (history_pairs + [(fr, zh)])[-ollama_mt.HISTORY_PAIRS:]
        with cv:
            s.error = "部分句子翻译失败，已先显示原文" if had_error else ""
    finally:
        with cv:
            s.done.append((start,end))


def worker():
    global state, engine, last_activity
    last = clock()
    while True:
        with cv:
            if closing:
                break
            for sid in list(sessions):
                if clock()-sessions[sid].touched > 1800:
                    del sessions[sid]
            active = [s for s in sessions.values() if s.queue]
            if active:
                last_activity = clock()
            if not active and (not engine or clock()-last < 300):
                cv.wait(.5)
                continue
            s = max(active, key=lambda item:item.touched) if active else None
            if s and not engine and state == "加载失败":
                cv.wait(1)
                continue
            if s and engine:
                if clock()-min(t for _,t in s.queue.values()) < .55:
                    cv.wait(.1)
                    continue
                start, audio = s.take()
                s.busy = True
        if s is None:
            engine.close()
            engine = None
            state = "等待音轨"
        elif not engine:
            state = "正在加载本机模型"
            try:
                engine = Models("AUTO", enhanced=False, prefer_large=hw_profile.get_profile().prefer_large)
                state = engine.description()
            except Exception as exc:
                state = "加载失败"
                print("Model error:", str(exc)[:240], flush=True)
        else:
            try:
                infer(s, start, audio)
            except Exception as exc:
                print("Inference error:", type(exc).__name__, str(exc)[:160], flush=True)
                s.error = "片段识别失败，请查看服务窗口"
            finally:
                last = clock()
                last_activity = clock()
                s.busy = False
                del audio
    if engine:
        engine.close()


def request(path, d):
    global state
    sid = d.get("sid","")
    if not re.fullmatch("[a-f0-9-]{36}",sid):
        raise ValueError("会话无效")
    pos = float(d.get("time",0))
    if not 0 <= pos <= 86400:
        raise ValueError("时间无效")
    story_id = d.get("story", "")
    if not isinstance(story_id, str):
        raise ValueError("预提示卡无效")
    lang = d.get("lang")
    if lang is not None and not valid_lang(lang):
        raise ValueError("不支持的源语言")
    if path == "/audio":
        data = base64.b64decode(d["data"], validate=True)
        offset = float(d["offset"])
        if not math.isfinite(offset):
            raise ValueError("时间偏移无效")
        fingerprint = (hashlib.sha256(data).digest(), offset)
    with cv:
        if path == "/stop":
            sessions.pop(sid,None)
            return {}
        if sid not in sessions and len(sessions) >= 5:
            raise ValueError("请先关闭其他视频的字幕")
        s = sessions.setdefault(sid,Session())
        if path != "/meta":
            s.current = pos
        s.touched = clock()
        if path == "/meta":
            if not isinstance(d.get("title"), str):
                raise ValueError("页面标题无效")
            s.set_meta(d.get("title"), d.get("url", ""), d.get("desc", ""))
        if isinstance(d.get("autoCard"), bool):
            s.set_auto_card(d["autoCard"])
        if lang is not None:
            s.set_lang(lang)
        if "story" in d and story_id != s.story:
            s.set_story(story_id)
        if path == "/meta":
            return {"autoCard": s.auto_card}
        if path == "/poll":
            return dict(s.snapshot(int(d.get("count",0))), state=state, story=s.story, lang=s.lang,
                        auto_card=s.auto_card, auto_label="" if s.story else s.auto_label,
                        auto_active=bool(s.auto_text and not s.story))
        if fingerprint in s.seen:
            return {}
        if sum(len(x) for x,_ in s.queue.values()) >= MAX_PENDING:
            return {"retry":True}
    start, audio = decode(data,offset)
    with cv:
        if sessions.get(sid) is s:
            s.seen.add(fingerprint)
            if not any(a-.05 <= start/RATE and (start+len(audio))/RATE <= b+.05 for a,b in s.done):
                s.queue[start] = (audio,clock())
            cv.notify()
    return {}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self,*args):
        pass

    def reply(self, result, status=200):
        body = json.dumps(result,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health" and self.headers.get("Host")==f"{HOST}:{PORT}":
            self.reply({"app":"CineFR", "state":state})
        elif self.path == "/stories" and self.headers.get("Host")==f"{HOST}:{PORT}":
            self.reply({"stories": story_cards.list_cards()})
        else:
            self.reply({},403)

    def do_POST(self):
        if (self.headers.get("Host")!=f"{HOST}:{PORT}" or self.headers.get("Origin")!=ORIGIN or
            self.headers.get_content_type()!="application/json" or self.path not in ("/poll","/audio","/stop","/meta")):
            return self.reply({},403)
        try:
            n = int(self.headers.get("Content-Length",0))
            if not 0 < n < 2900000:
                raise ValueError("片段大小超限")
            result = request(self.path, json.loads(self.rfile.read(n)))
        except (av.error.FFmpegError,ValueError,TypeError,OverflowError,KeyError,AttributeError) as e:
            return self.reply({"error": str(e) if type(e) is ValueError else "无法解析音轨"},400)
        self.reply(result)


def main():
    global closing
    try:
        server = ThreadingHTTPServer((HOST,PORT), Handler)
    except OSError:
        print(f"端口 {PORT} 已占用。若 CineFR 服务已启动，直接打开插件即可。")
        return
    thread = threading.Thread(target=worker)
    thread.start()
    threading.Thread(target=auto_worker, daemon=True).start()
    print(f"CineFR 网页字幕已就绪 · {HOST}:{PORT}\n保留此窗口，Ctrl+C 退出。首次收到音轨时加载模型。",flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        with cv:
            closing = True
            cv.notify_all()
        thread.join()


if __name__ == "__main__":
    main()
