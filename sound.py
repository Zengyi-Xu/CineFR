"""WASAPI loopback + utterance segmentation. No microphone fallback."""
from collections import deque
from queue import Empty, Full, Queue
from time import monotonic

import numpy as np
import pyaudiowpatch as pa
import webrtcvad

FRAME = 480  # 30 ms at 16 kHz


def devices():
    with pa.PyAudio() as audio:
        try:
            default = audio.get_default_wasapi_loopback()["index"]
        except (OSError, LookupError, StopIteration):
            default = None
        return sorted([(d["index"], d["name"].replace(" [Loopback]", ""))
                       for d in audio.get_loopback_device_info_generator()],
                      key=lambda d: d[0] != default)


class Phrases:
    def __init__(self, seconds=3.0, preview=None):
        self.preview = preview
        self.preview_frames = {38,76} if seconds<=2.1 else {50} if seconds<=3 else {60,112}
        # In live mode the first result can be provisional. Keep listening for
        # the end of the phrase instead of cutting the word at the preview.
        if preview and seconds<=2.1:
            seconds = 3.
        self.target = round(seconds / .03)
        # A brief grace period is cheaper than splitting off the last syllable.
        self.limit = self.target + (18 if seconds == 3. else 0)
        self.pause = 5 if seconds <= 2.1 else 6 if seconds <= 3 else 8
        self.vad = webrtcvad.Vad(2)
        self.pre = deque(maxlen=6)
        self.hits = deque(maxlen=5)
        self.active = []
        self.quiet = self.count = 0
        self.overlap = False
        self.envelope = 0.

    def push(self, block):
        level = np.sqrt(np.mean(block*block))
        self.envelope = max(self.envelope * .965, float(level))
        pcm = np.clip(block * 32767, -32768, 32767).astype("<i2").tobytes()
        voiced = self.vad.is_speech(pcm, 16000) and level >= .0014
        if not self.active:
            self.pre.append(block)
            self.hits.append(voiced)
            if sum(self.hits) >= 3:
                self.active = list(self.pre)
                self.pre.clear()
                self.count = sum(self.hits)
                self.hits.clear()
            return
        self.active.append(block)
        self.count += int(voiced)
        # WebRTC's trailing hangover often still classifies a quiet pause as speech.
        quiet = not voiced or level < self.envelope * .085
        self.quiet = self.quiet + 1 if quiet else 0
        if self.preview and len(self.active) in self.preview_frames and self.count>=8:
            self.preview(np.concatenate(self.active),self.overlap)
        full = len(self.active) >= self.limit
        pause = self.pause
        if len(self.active) < 48:
            pause = 9
        elif len(self.active) > .8 * self.target:
            pause = 5
        if self.quiet >= pause or full:
            result = (np.concatenate(self.active), self.overlap) if self.count >= 6 else None
            self.overlap = full and self.quiet < 3
            self.active = self.active[-9:] if self.overlap else []
            self.quiet = self.count = 0
            return result


def listen(index, seconds, cancel, ready, meter, submit, preview=None):
    packets = Queue(12)
    def callback(data, size, info, flags):
        try:
            packets.put_nowait(data)
        except Full:
            try:
                packets.get_nowait()
            except Empty:
                pass
            packets.put_nowait(data)
        return None, pa.paContinue

    with pa.PyAudio() as audio:
        dev = audio.get_device_info_by_index(index)
        if not dev.get("isLoopbackDevice"):
            raise RuntimeError("所选输出设备已变更，请刷新设备。")
        rate, channels = int(dev["defaultSampleRate"]), int(dev["maxInputChannels"])
        frames = round(rate * .03)
        times = np.arange(FRAME) * (rate / 16000.)
        positions = np.arange(frames)
        detector = Phrases(seconds,preview)
        stream = audio.open(format=pa.paFloat32, channels=channels, rate=rate, input=True,
                            input_device_index=index, frames_per_buffer=frames,
                            stream_callback=callback)
        last = last_meter = monotonic()
        try:
            ready()
            while not cancel.is_set():
                try:
                    data = packets.get(timeout=.06)
                except Empty:
                    if not stream.is_active():
                        raise RuntimeError("音频设备已断开，请刷新并重新开始。")
                    if monotonic() - last > .18:
                        if detector.active:
                            for _ in range(12):
                                result = detector.push(np.zeros(FRAME, "f"))
                                if result:
                                    submit(*result)
                        meter(0)
                    continue
                last = monotonic()
                block = np.frombuffer(data, dtype="<f4").reshape(-1, channels).mean(axis=1)
                if len(block) != frames:
                    raise RuntimeError("音频帧长度异常，请切换到 48 kHz 或 44.1 kHz 输出。")
                if last - last_meter > .09:
                    meter(min(100, int(np.sqrt(np.mean(block*block))*1100)))
                    last_meter = last
                samples = np.interp(times, positions, block).astype("f")
                result = detector.push(samples)
                if result:
                    submit(*result)
        finally:
            stream.close()
