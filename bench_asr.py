"""Measure warmed ASR on identical 16 kHz segments. Never reads system audio."""
from pathlib import Path
from time import perf_counter
import wave
import sys
import statistics
import numpy as np
from engine import BASE, clean_transcript, SpeechGate
from cuda_asr import CudaSpeech, cuda_name
from sound import Phrases


def clips():
    detector = SpeechGate()
    for fname in ("test_scene.wav","test_fr.wav","test_dialogue.wav"):
        with wave.open(str(BASE / fname)) as w:
            audio=np.pad(np.frombuffer(w.readframes(w.getnframes()),dtype="<i2").astype("f")/32768,(480*10,480*25))
        phrases=Phrases(3.)
        for i in range(0,len(audio)-479,480):
            segment=phrases.push(audio[i:i+480])
            if segment and detector.accepts(segment[0]):
                a=segment[0]
                yield fname, a*min(.85/np.max(np.abs(a)),12.)


def run(variant, beams=1):
    import gc
    tests=list(clips())
    start=perf_counter()
    if variant=="intel":
        import openvino_genai as genai
        pipe=genai.WhisperPipeline(str(BASE/"models/turbo"),"GPU",CACHE_DIR=str(BASE/"cache/GPU"))
        def decode(audio,ctx):
            opts={"initial_prompt":" ".join(ctx[-2:])[-165:]} if ctx else {}
            r=pipe.generate(audio.tolist(),language="<|fr|>",task="transcribe",
                            return_timestamps=False,max_new_tokens=80,num_beams=beams,**opts)
            return r.texts[0] if r.texts else ""
    else:
        print(cuda_name(),flush=True)
        pipe=CudaSpeech(variant)
        def decode(audio,ctx):
            return pipe.decode(audio,ctx,beams)
    print("load",variant,round(perf_counter()-start,3),flush=True)
    decode(tests[0][1],[])
    times=[]
    for rep in range(2):
        previous=""
        ctx=[]
        for name,a in tests:
            if name!=previous:
                ctx=[]
                previous=name
            t=perf_counter()
            fr=clean_transcript(decode(a,ctx))
            ms=round((perf_counter()-t)*1000)
            times.append(ms)
            if not rep:
                print(ms,fr,flush=True)
            ctx.append(fr)
    print(variant,beams,len(times),"median_ms",statistics.median(times),"mean_ms",round(statistics.mean(times),1),flush=True)
    del pipe
    gc.collect()


if __name__=="__main__":
    run(sys.argv[1],int(sys.argv[2]) if len(sys.argv)>2 else 1)
