"""Integration test. Feed a local WAV through segmentation without playing sound."""
import sys
import wave
import numpy as np

import session
from engine import BASE, read_sample
from main import QApplication, Control, QTimer
from sound import Phrases
from time import monotonic


def simulated_capture(index, seconds, cancel, ready, meter, submit, preview=None):
    ready()
    vad = Phrases(seconds,preview)
    audio = np.pad(read_sample(), (480*10, 480*25))
    start = monotonic()
    for i in range(0,len(audio)-479,480):
        if cancel.wait(max(0, start+i/16000-monotonic())):
            return
        segment = vad.push(audio[i:i+480])
        if segment:
            print("segment seconds", len(segment[0])/16000)
            submit(*segment)
    cancel.wait(60)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = Control()
    for field in [window.backend,window.enhanced,window.speed]:
        field.blockSignals(True)
    window.backend.setCurrentIndex(0)
    window.enhanced.setChecked(True)
    window.speed.setCurrentIndex(1)
    for field in [window.backend,window.enhanced,window.speed]:
        field.blockSignals(False)
    window.show()
    complete = []
    drafts = []
    attempts = []

    def on_line(t0, t1, fr, zh, elapsed):
        print("caption",fr,zh,round(elapsed,3),flush=True)
        complete.append((len(attempts),fr,zh))
        if len(attempts)==2 and t1>4:
            QTimer.singleShot(400,window.session.stop)

    def done():
        if len(attempts)==1 and complete and not window.problem:
            attempts.append(True)
            session.listen = simulated_capture
            QTimer.singleShot(150,lambda: window.toggle(False))
        else:
            print(window.state.text(),window.log.toPlainText(),flush=True)
            window.dirty=False  # Only the built-in test waveform was used.
            QTimer.singleShot(200,window.close)

    def on_preview(end,fr,zh):
        latency=monotonic()-window.session.zero
        drafts.append((latency,fr,zh))
        print("draft",round(latency,3),fr,zh,flush=True)
    window.session.preview.connect(on_preview)
    window.session.line.connect(on_line)
    window.session.finished.connect(done)
    window.session.error.connect(print)
    attempts.append(True)
    startup = monotonic()
    window.session.status.connect(lambda msg: print(round(monotonic()-startup,2),msg,flush=True))
    def prepared(name):
        print("ready",round(monotonic()-startup,2),name,flush=True)
        window.test.click()
    window.session.ready.connect(prepared)
    window.warm_on_open()
    QTimer.singleShot(180000,window.close)
    app.exec()
    model=window.session.model
    try:
        assert model.mt_name.startswith("Hy-MT3")
        model.wait_ready()
        print(model.description(),model.mt.backend,flush=True)
        assert drafts and any(zh for _,fr,zh in drafts), drafts
        assert model.asr_name=="Whisper Turbo" and model.corrector is not None
        for n in [1,2]:
            assert any(i==n and "Paris" in fr and "巴黎" in zh and "两张" in zh for i,fr,zh in complete), complete
        scene="La nuit, il va faire peur au fermier du coin. Pour ça, il a fait un trou dans le mur."
        zh=model.translate(scene)
        print(scene,zh,flush=True)
        assert all(w in zh for w in ("农","墙","洞")),zh
        with wave.open(str(BASE/"test_scene.wav")) as f:
            audio=np.pad(np.frombuffer(f.readframes(f.getnframes()),dtype="<i2").astype("f")/32768,
                         (480*10,480*25))
        detector = Phrases(3.)
        captions = []
        for i in range(0,len(audio)-479,480):
            r=detector.push(audio[i:i+480])
            if r:
                t=monotonic()
                fr=model.recognize(r[0])
                zh=model.translate(fr, captions[-1][0] if captions else "")
                print("scene",len(r[0])/16000,fr,zh,round(monotonic()-t,3),flush=True)
                captions.append((fr,zh))
        assert len(captions)==2, captions
        # "au fermier" and "aux fermiers" are homophones in isolation.
        assert any(w in captions[0][0] for w in ("fermier du coin","fermiers du coin")) and "农" in captions[0][1], captions
        assert "墙" in captions[1][1] and "洞" in captions[1][1], captions
        with wave.open(str(BASE/"test_dialogue.wav")) as f:
            audio=np.pad(np.frombuffer(f.readframes(f.getnframes()),dtype="<i2").astype("f")/32768,
                         (480*10,480*25))
        detector=Phrases(2.1,lambda *_: None)
        history=[]
        for i in range(0,len(audio)-479,480):
            r=detector.push(audio[i:i+480])
            if r:
                fr=model.recognize(r[0],history)
                zh=model.translate(fr,history)
                print("dialogue",fr,zh,flush=True)
                history.append(fr)
                if len(history)==1:
                    assert "tête de turc" in fr.lower() and "受气包" in zh, (fr,zh)
        assert len(history)==6
        if model.actual=="CUDA":
            assert model.full is not None,model.review_error
    finally:
        window.session.close()
