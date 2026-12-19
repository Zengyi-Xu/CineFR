from queue import Queue, Empty, Full
from concurrent.futures import Future
from threading import Thread, Event, Lock
from time import monotonic

from PySide6.QtCore import QObject, Signal
from engine import Models, read_sample, remove_overlap
from sound import listen
from french import Dialogue, key, normalize_idiom


class Session(QObject):
    status = Signal(str)
    level = Signal(int)
    partial = Signal(float,str)
    preview = Signal(float,str,str)
    ready = Signal(str)
    line = Signal(float, float, str, str, float)
    revised = Signal(float, str, str, float)
    error = Signal(str)
    finished = Signal()
    started = Signal(str)

    def __init__(self):
        super().__init__()
        self.model = None
        self.worker = None
        self.cancel = Event()
        self.last_fr_end = -1.
        self.zero = monotonic()
        self.init_lock = Lock()
        self.warmer = None
        self.closed = Event()

    def ensure(self, device, enhanced):
        with self.init_lock:
            if self.model is None or self.model.device != device or self.model.enhanced != enhanced:
                if self.model:
                    self.model.close()
                    self.model = None
                self.model = Models(device,self.status.emit,enhanced=enhanced,background=True)
            return self.model

    def prepare(self, device, enhanced):
        """Warm up without opening an audio stream. A click can reuse ASR immediately."""
        def warm():
            try:
                model = self.ensure(device,enhanced)
                if self.closed.is_set():
                    return
                model.mt_load.result()
                if self.model is model and not self.closed.is_set():
                    self.status.emit("识别和翻译已就绪 · " + model.description())
                model.wait_ready()
                if self.model is model and not self.closed.is_set():
                    self.ready.emit(model.description())
            except Exception as exc:
                if not self.closed.is_set():
                    self.ready.emit(f"预热失败 · {str(exc)[:130]}")
        if self.warmer and self.warmer.is_alive():
            return
        self.warmer = Thread(target=warm)
        self.warmer.start()

    def start(self, device, index, seconds, sample, enhanced=True):
        self.cancel = Event()
        self.last_fr_end = -1.
        self.worker = Thread(target=self.run, args=(device,index,seconds,sample,enhanced))
        self.worker.start()

    def stop(self):
        self.cancel.set()

    def close(self):
        self.closed.set()
        if self.warmer:
            self.warmer.join()
        if self.model is not None:
            self.model.close()
            self.model = None

    def obsolete(self, end, after=3.0):
        return end < self.last_fr_end or monotonic() - self.zero - end > after

    def run(self, device, index, seconds, sample, enhanced):
        capture = None
        translator = None
        reviewer = None
        pending = Queue(3)
        previews = Queue(1)
        latest_final = [-1.]
        recognized = Queue(2)
        reviews = Queue(1)
        history = Dialogue()
        cancel = self.cancel
        review_on = Event()
        translation_lock = Lock()
        demo_done = Event()

        def review_worker():
            while not cancel.is_set():
                try:
                    end, fr, context, second, t = reviews.get(timeout=.1)
                except Empty:
                    continue
                try:
                    alternate = second.result(timeout=5)
                    window = getattr(self.model, "review_window", 3.0)
                    if cancel.is_set() or (not sample and (self.obsolete(end, window) or monotonic()-t>window)):
                        continue
                    corrected = self.model.correct(fr, alternate, context)
                    if corrected == fr or cancel.is_set():
                        continue
                    if not sample and (not recognized.empty() or monotonic()-t>window):
                        continue
                    with translation_lock:
                        zh = self.model.translate(corrected, context)
                    if zh and not cancel.is_set():
                        history.revise(end,corrected)
                        self.revised.emit(end,corrected,zh,monotonic()-t)
                except Exception as exc:
                    review_on.clear()
                    self.status.emit(f"二次纠错已暂停，继续实时听译 · {str(exc)[:100]}")
                finally:
                    if sample:
                        demo_done.set()

        def draft(audio, overlaps):
            if not pending.empty() or not recognized.empty() or not previews.empty():
                return
            previews.put_nowait((monotonic()-self.zero,audio,overlaps))

        def submit(audio, overlaps):
            end = monotonic() - self.zero
            latest_final[0] = end
            try:
                pending.put_nowait((end, audio, overlaps))
            except Full:
                try:
                    pending.get_nowait()
                except Empty:
                    pass
                pending.put_nowait((end, audio, False))
                self.status.emit("处理速度偏慢，已跳至近期对白")

        def translate():
            try:
                while not cancel.is_set():
                    try:
                        start,end,fr,t,context,second,is_preview = recognized.get(timeout=.05)
                    except Empty:
                        continue
                    if is_preview and (end <= latest_final[0] or not recognized.empty()):
                        continue
                    with translation_lock:
                        zh = self.model.translate(fr,context)
                    if not cancel.is_set():
                        if is_preview:
                            if end>latest_final[0] and end>=self.last_fr_end:
                                self.preview.emit(end,fr,zh)
                            continue
                        self.line.emit(start, end, fr, zh, monotonic()-t)
                        if second is not None and review_on.is_set() and not reviews.full():
                            reviews.put_nowait((end,fr,context,second,t))
                        elif sample:
                            demo_done.set()
                    if sample:
                        return
            except Exception as e:
                self.error.emit(f"翻译失败 · {e}")
                cancel.set()

        def on_audio():
            try:
                def opened():
                    self.started.emit(self.model.description() if self.model else "已接收音频 · 识别预热中")
                listen(index, seconds, cancel, opened, self.level.emit, submit, draft)
            except Exception as e:
                self.error.emit(f"无法采集播放声音 · {e}")
                cancel.set()

        try:
            self.zero = monotonic()
            if not sample:
                capture = Thread(target=on_audio)
                capture.start()
            self.ensure(device,enhanced)
            if cancel.is_set():
                return
            if enhanced:
                review_on.set()
                reviewer = Thread(target=review_worker)
                reviewer.start()
            translator = Thread(target=translate)
            translator.start()
            if sample:
                self.status.emit("正在识别内置法语样本 · " + self.model.name)
                samples = read_sample()
                pending.put((len(samples)/16000, samples, False))
            else:
                self.started.emit(self.model.description())
            previous, last_end = "", -100.
            while not cancel.is_set():
                try:
                    end, audio, overlaps = pending.get(timeout=.025)
                    is_preview = False
                except Empty:
                    try:
                        end,audio,overlaps = previews.get_nowait()
                        is_preview = True
                    except Empty:
                        continue
                    if end<=latest_final[0] or self.obsolete(end):
                        continue
                t = monotonic()
                start = max(0.,end-len(audio)/16000)
                context = history.before(start)
                fr = self.model.recognize(audio,context,preview=is_preview)
                if overlaps:
                    fr = remove_overlap(previous, fr)
                fr = normalize_idiom(fr)
                if is_preview:
                    if (fr and not cancel.is_set() and end>latest_final[0] and
                            not self.obsolete(end) and pending.empty() and recognized.empty()):
                        self.last_fr_end = end
                        self.preview.emit(end,fr,"")
                        if self.model.mt_load.done():
                            recognized.put_nowait((start,end,fr,t,context,None,True))
                    continue
                if fr and end - last_end < 1.1 and fr.casefold() == previous.casefold() and len(fr)>16:
                    continue
                previous, last_end = fr, end
                if cancel.is_set():
                    break
                if fr:
                    history.remember(end,fr)
                    self.last_fr_end = end
                    self.partial.emit(end,fr)
                    second = Future() if (review_on.is_set() and len(key(fr).split())>=3
                                          and self.model.corrector is not None and not reviews.full()
                                          and pending.empty() and recognized.empty()) else None
                    if recognized.full():
                        try:
                            recognized.get_nowait()
                        except Empty:
                            pass
                    recognized.put_nowait((start,end,fr,t,context,second,False))
                    if second is not None:
                        try:
                            alt = self.model.recognize(audio,second=True)
                            if overlaps and context:
                                alt = remove_overlap(context[-1],alt)
                            second.set_result(alt)
                        except Exception:
                            second.set_result("")
                if sample:
                    if not fr:
                        self.error.emit("测试样本没有识别出法语。")
                    else:
                        translator.join()
                        if not cancel.is_set():
                            demo_done.wait(8)
                    break
        except Exception as e:
            self.error.emit(f"{type(e).__name__} · {e}")
        finally:
            cancel.set()
            if capture:
                capture.join()
            if translator:
                translator.join()
            if reviewer:
                reviewer.join()
            self.finished.emit()


def stamp(sec):
    ms = max(0, round(sec * 1000))
    return f"{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}"


def srt(rows):
    subtitles = []
    for i, (start, end, fr, zh) in enumerate(rows):
        if i + 1 < len(rows):
            end = min(end, rows[i+1][0])
        subtitles.append(f"{i+1}\n{stamp(start)} --> {stamp(max(start+.01,end))}\n{fr}\n{zh}".rstrip())
    return "\n\n".join(subtitles) + "\n"
